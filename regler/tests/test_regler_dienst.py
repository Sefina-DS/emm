"""Dienst `emm-regler` (Release-Plan R3.1/R3.2): aus und an, Freigabe bei Fehlern, Wächter, Einstellung, Status, Migration 1. Alles mit Attrappen, nichts wird gesendet."""
import json
import os
import shutil
import tempfile
import unittest

from emm.betrieb import regler_dienst as rd
from emm.kern import konfig, waechter
from emm.kern.geraete import Aktion, Messung, Rolle

T0 = 1_800_000_000.0


class Geraet:
    """Attrappe eines Reglergeräts: zeichnet alle Schreibaufrufe auf."""

    def __init__(self, name, ereignisse):
        self.name, self.e = name, ereignisse

    def messen(self, jetzt):
        return Messung(zeit=jetzt)

    def freigeben(self, jetzt): self.e.append(("freigeben", self.name))
    def stoppen(self): self.e.append(("stoppen", self.name))
    def halten_schritt(self, jetzt): self.e.append(("halten", self.name))
    def rolle_setzen(self, rolle, jetzt): self.e.append(("rolle", self.name, rolle))
    def vorgabe_setzen(self, w, jetzt): self.e.append(("vorgabe", self.name, w))
    def herunterfahren(self, jetzt): self.e.append(("herunter", self.name))


class Basis(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.e, self.meldungen, self.t = [], [], [T0]
        self.cfg = konfig.standard_konfig()

    def bauen(self, cfg, daten):
        return {g.name: Geraet(g.name, self.e) for g in cfg.geraete}

    def lauf(self, bauen=None):
        return rd.Lauf(self.d, bauen or self.bauen, cfg_fn=lambda: self.cfg, jetzt=lambda: self.t[0], melder=self.meldungen.append)

    def schreiben(self, aktionen):
        return [x for x in self.e if x[0] in ("rolle", "vorgabe", "herunter")]


class Einstellung(Basis):
    def test_vorgabe_ist_aus_auch_bei_ungueltiger_datei(self):
        self.assertEqual(rd.lade(self.d), {"an": False})
        os.makedirs(os.path.join(self.d, "konfig"))
        for inhalt in ("kaputt", '{"an": "ja"}', "[]", '{"an": 1}'):
            with open(rd.einstellung_pfad(self.d), "w") as f:
                f.write(inhalt)
            self.assertEqual(rd.lade(self.d), {"an": False}, inhalt)

    def test_speichern_nur_bool(self):
        self.assertEqual(rd.speichern(self.d, True), {"an": True})
        self.assertEqual(rd.lade(self.d), {"an": True})
        for schlecht in ("an", 1, None):
            with self.assertRaises(rd.ReglerDienstFehler):
                rd.speichern(self.d, schlecht)
        self.assertEqual(rd.lade(self.d), {"an": True})


class Aus(Basis):
    def test_aus_sendet_nichts_und_baut_keine_geraete(self):
        gebaut = []
        l = self.lauf(lambda c, d: gebaut.append(1) or {})
        s = l.durchlauf()
        self.assertEqual((s["dienst"], s["an"], gebaut, self.e), ("aus", False, [], []))
        self.assertEqual(rd.status_lesen(self.d, T0 + 5)["dienst"], "aus")

    def test_status_alter_und_lebt(self):
        self.lauf().durchlauf()
        self.assertTrue(rd.status_lesen(self.d, T0 + 30)["lebt"])
        self.assertFalse(rd.status_lesen(self.d, T0 + 90)["lebt"])
        self.assertIsNone(rd.status_lesen(os.path.join(self.d, "gibtsnicht")))


class An(Basis):
    def test_an_baut_geraete_und_haelt(self):
        rd.speichern(self.d, True)
        l = self.lauf()
        s = l.durchlauf()
        self.assertEqual(s["dienst"], "an")
        self.assertEqual(sorted(s["geraete"]), sorted(g.name for g in self.cfg.geraete))
        self.assertTrue(any(x[0] == "halten" for x in self.e))

    def test_umschalten_auf_aus_gibt_alles_frei(self):
        rd.speichern(self.d, True)
        l = self.lauf()
        l.durchlauf()
        self.e.clear()
        rd.speichern(self.d, False)
        self.t[0] += 5
        s = l.durchlauf()
        self.assertEqual(s["dienst"], "aus")
        namen = sorted(g.name for g in self.cfg.geraete)
        self.assertEqual(sorted(x[1] for x in self.e if x[0] == "freigeben"), namen)
        self.assertEqual(sorted(x[1] for x in self.e if x[0] == "stoppen"), namen)
        self.assertEqual(l.geraete, {})

    def test_waechterfehler_gibt_frei_und_macht_pause(self):
        rd.speichern(self.d, True)
        l = self.lauf()
        l.durchlauf()
        self.e.clear()

        def boese(*a, **k):
            raise waechter.WaechterFehler("Beispielverstoß")
        l.regler.takt = boese
        s = l.durchlauf()
        self.assertEqual(s["dienst"], "fehler")
        self.assertIn("Wächter: Beispielverstoß", s["fehler"])
        self.assertTrue([x for x in self.e if x[0] == "freigeben"])
        self.assertEqual(l.geraete, {})
        self.t[0] += 5
        s = l.durchlauf()                                          # Pause: nichts wird gebaut oder gesendet
        self.assertEqual((s["dienst"], l.geraete), ("pause", {}))
        self.t[0] += rd.PAUSE_NACH_FEHLER_S
        self.assertEqual(l.durchlauf()["dienst"], "an")           # danach neuer Versuch

    def test_fehlender_kommunikator_ist_ein_fehler_ohne_schreiben(self):
        rd.speichern(self.d, True)

        def ohne(cfg, daten):
            raise ValueError("Kein Kommunikator mit Schreibfreigabe für hybrid (modus=auftrag)")
        s = self.lauf(ohne).durchlauf()
        self.assertEqual(s["dienst"], "fehler")
        self.assertIn("Kein Kommunikator", s["fehler"])
        self.assertEqual(self.schreiben(None), [])

    def test_protokoll_nur_bei_aktionen(self):
        rd.speichern(self.d, True)
        l = self.lauf()
        l.durchlauf()
        l._protokoll(T0, [Aktion("meldung", None, "", "")])
        self.assertFalse([f for f in os.listdir(os.path.join(self.d, "bericht")) if f.startswith("regler_2")])
        l._protokoll(T0, [Aktion("rolle", "hybrid", Rolle.HAUPT), Aktion("meldung", None, "Test")])
        datei = [f for f in os.listdir(os.path.join(self.d, "bericht")) if f.startswith("regler_2")][0]
        with open(os.path.join(self.d, "bericht", datei), encoding="utf-8") as f:
            zeile = json.loads(f.readline())
        self.assertEqual([a["art"] for a in zeile["aktionen"]], ["rolle", "meldung"])
        self.assertEqual(zeile["aktionen"][0]["wert"], "hauptregler")


class Migration(unittest.TestCase):
    def test_schatten_unit_wird_entfernt_und_ist_wiederholbar(self):
        from emm.migration import m0001_schattenbetrieb_entfernt as m
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        for n in m.UNITS + ("emm-gui.service",):
            with open(os.path.join(d, n), "w") as f:
                f.write("[Unit]\n")
        aufrufe = []
        lauf = lambda *a: aufrufe.append(a)
        self.assertEqual(m.schritt("/x", "/y", lauf, d, ausgabe=lambda t: None), list(m.UNITS))
        self.assertEqual(sorted(os.listdir(d)), ["emm-gui.service"])
        self.assertIn(("systemctl", "disable", "--now", "emm-schatten.timer"), aufrufe)
        self.assertIn(("systemctl", "daemon-reload"), aufrufe)
        aufrufe.clear()
        self.assertEqual(m.schritt("/x", "/y", lauf, d, ausgabe=lambda t: None), [])              # zweiter Lauf: nichts mehr zu tun
        self.assertEqual(aufrufe, [])


class Oberflaeche(unittest.TestCase):
    """Die API der Oberfläche: Einschalten nur mit ausdrücklicher Bestätigung, Ausschalten immer."""

    def setUp(self):
        import http.server
        import threading
        import urllib.request
        from emm.oberflaeche import gui
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        vorher = getattr(gui.Handler, "daten", None)
        gui.Handler.daten = self.d
        gui.Handler.anmeldung = False
        self.addCleanup(lambda: setattr(gui.Handler, "daten", vorher))
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gui.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.urllib = urllib.request

    def anfrage(self, pfad, daten=None):
        import urllib.error
        req = self.urllib.Request(self.url + pfad, data=None if daten is None else json.dumps(daten).encode(), headers={"Content-Type": "application/json"})
        try:
            with self.urllib.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_vorgabe_aus_einschalten_braucht_bestaetigung(self):
        self.assertEqual(self.anfrage("/api/regler")[1]["einstellung"], {"an": False})
        code, _ = self.anfrage("/api/regler/schalten", {"an": True})
        self.assertEqual(code, 400)
        self.assertEqual(rd.lade(self.d), {"an": False})
        code, _ = self.anfrage("/api/regler/schalten", {"an": True, "bestaetigt": False})
        self.assertEqual(code, 400)
        self.assertEqual(self.anfrage("/api/regler/schalten", {"an": True, "bestaetigt": True})[0], 200)
        self.assertEqual(rd.lade(self.d), {"an": True})
        self.assertEqual(self.anfrage("/api/regler/schalten", {"an": False})[0], 200)       # Ausschalten braucht keine Bestätigung
        self.assertEqual(rd.lade(self.d), {"an": False})
        self.assertEqual(self.anfrage("/api/regler/schalten", {"an": "ja", "bestaetigt": True})[0], 400)

    def test_seite_hat_den_reiter(self):
        from emm.oberflaeche import gui
        with open(gui.SEITE_EINSTELLUNGEN, encoding="utf-8") as f:
            t = f.read()
        for x in ('id="reiter-regler"', 'id="panel-regler"', 'id="r-an"', 'id="r-aus"'):
            self.assertIn(x, t)


if __name__ == "__main__":
    unittest.main()
