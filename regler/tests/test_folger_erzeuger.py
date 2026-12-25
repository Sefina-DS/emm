"""OpenDTU begrenzen und als Folger des Reglers führen: gegen eine nachgebildete OpenDTU, ohne Geräte."""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.betrieb import folger_erzeuger as fe                     # noqa: E402
from emm.hersteller.hoymiles import schreibweg                    # noqa: E402
from emm.kern import konfig, zugaenge                             # noqa: E402
from emm.kern.geraete import Messung, Rolle                       # noqa: E402
from emm.kern.regelung import FolgerRegelung                      # noqa: E402

S = "opendtu-wr:TEST0001"


class Dtu:
    """Nachgebildete Antworten der OpenDTU: nimmt die Grenze an und meldet sie nach einer Abfrage als gesetzt."""

    def __init__(self, ergebnis="Ok"):
        self.befehle, self.grenze, self.offen, self.ergebnis = [], 100, 0, ergebnis
        self.regelt_selbst = None                   # None: schlichte OpenDTU ohne eigenen Regler
        self.fw = 10109

    def __call__(self, ip, pfad, zugang, daten=None, timeout=8.0):
        if pfad.startswith("/api/devinfo/status"):
            return {"valid_data": True, "fw_build_version": self.fw}
        if pfad == "/api/powerlimiter/status":
            if self.regelt_selbst is None:
                raise schreibweg.OpenDtuFehler("Antwort 404 der OpenDTU")
            return {"enabled": self.regelt_selbst}
        if daten is not None:
            self.befehle.append(daten)
            self.grenze, self.offen = daten["limit_value"], 1
            return {"type": "success"}
        status = "Pending" if self.offen else self.ergebnis
        self.offen = max(0, self.offen - 1)
        return {"TEST0001": {"limit_relative": self.grenze if status == "Ok" else 100, "limit_set_status": status}}


class Basis(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.dtu = Dtu()
        alt = schreibweg._anfrage
        schreibweg._anfrage = self.dtu
        self.addCleanup(setattr, schreibweg, "_anfrage", alt)
        schreibweg._gestartet.clear()
        self.t = 1000.0

    def anmelden(self):
        zugaenge.setzen(schreibweg.zugang_schluessel("192.0.2.5"), "admin", "nur-fuer-den-test", zugaenge.pfad_fuer(self.d))

    def k(self, regelbar=True):
        g = {"schluessel": S, "ip": "192.0.2.5", "serial": "TEST0001", "name": "Dach", "regelbar": regelbar}
        return types.SimpleNamespace(geraet=g, geraete={S: g}, daten=self.d, von="test", jetzt=lambda: self.t, schlaf=lambda s: None)


class Schreibweg(Basis):
    def auftrag(self, p, dauer=180, **kw):
        return schreibweg.auftrag("einstellung", {"grenze_prozent": p, "dauer_s": dauer}, self.k(**kw))

    def test_grenze_ist_relativ_nicht_dauerhaft_und_wird_geprueft(self):
        self.anmelden()
        self.assertTrue(self.auftrag(40)["ok"])
        self.assertEqual(self.dtu.befehle, [{"serial": "TEST0001", "limit_type": 1, "limit_value": 40}])
        self.assertEqual(schreibweg.stand(self.d)[S]["prozent"], 40)

    def test_ohne_freigabe_oder_anmeldung_geht_nichts_raus(self):
        self.assertIn("Anmeldung", self.auftrag(40)["fehler"])
        self.anmelden()
        self.assertIn("freigegeben", self.auftrag(40, regelbar=False)["fehler"])
        self.assertEqual(self.dtu.befehle, [])

    def test_abgewiesen_ist_ein_fehler(self):
        self.anmelden()
        self.dtu.ergebnis = "Failure"
        self.assertFalse(self.auftrag(40)["ok"])

    def test_regelt_die_dtu_selbst_haelt_sich_emm_heraus(self):
        self.anmelden()
        self.dtu.regelt_selbst = True
        self.assertIn("DTU regelt selbst", self.auftrag(40)["fehler"])
        self.assertEqual(self.dtu.befehle, [])
        self.dtu.regelt_selbst = False
        self.assertTrue(self.auftrag(40)["ok"])

    def test_misslungenes_aufheben_wird_nicht_jede_runde_versucht(self):
        self.anmelden()
        schreibweg._gestartet.add(self.d)
        self.auftrag(40, dauer=60)
        self.dtu.ergebnis = "Failure"
        self.t += 61
        schreibweg.nachlauf(self.k())
        schreibweg.nachlauf(self.k())
        self.assertEqual(len(self.dtu.befehle), 2)
        self.t += 61
        schreibweg.nachlauf(self.k())
        self.assertEqual(len(self.dtu.befehle), 3)

    def test_firmware_ohne_voruebergehende_grenze_bekommt_keinen_befehl(self):
        self.anmelden()
        self.dtu.fw = 20004
        self.assertIn("2.0.4", self.auftrag(40)["fehler"])
        self.assertEqual(self.dtu.befehle, [])

    def test_nach_der_dauer_wieder_voll(self):
        self.anmelden()
        schreibweg._gestartet.add(self.d)
        self.auftrag(40, dauer=60)
        schreibweg.nachlauf(self.k())
        self.assertEqual(len(self.dtu.befehle), 1)
        self.t += 61
        schreibweg.nachlauf(self.k())
        self.assertEqual(self.dtu.befehle[-1]["limit_value"], 100)
        self.assertEqual(schreibweg.stand(self.d), {})


class Folger(Basis):
    def geraet(self):
        self.befehle = []

        def senden(schluessel, prozent, dauer_s):
            self.befehle.append((prozent, dauer_s))
            return {"ok": True}

        g = konfig.GeraetKonfig(S, "erzeuger", 800.0, False, None, 0, 100, prozent=True, totzeit_s=30.0)
        f = fe.ErzeugerFolger(g, self.d, "opendtu", senden=senden, jetzt=lambda: self.t, im_hintergrund=False)
        f.rolle_setzen(Rolle.FOLGER, self.t)
        return f

    def test_ohne_begrenzung_wird_nichts_geschickt(self):
        f = self.geraet()
        f.freigeben(self.t)
        f.halten_schritt(self.t + 100)
        f.stoppen()
        self.assertEqual(self.befehle, [])

    def test_begrenzen_erneuern_aufheben(self):
        f = self.geraet()
        f.vorgabe_setzen(50.4, self.t)
        f.halten_schritt(self.t + 20)
        self.assertEqual(self.befehle, [(50, fe.DAUER_S)])
        f.halten_schritt(self.t + 61)                               # erneuern, bevor die Dauer abläuft
        self.t += 80
        f.freigeben(self.t)
        self.assertEqual(self.befehle, [(50, fe.DAUER_S), (50, fe.DAUER_S), (100, None)])

    def test_mindestabstand_und_beenden(self):
        f = self.geraet()
        f.vorgabe_setzen(50, self.t)
        f.vorgabe_setzen(20, self.t + 5)                            # zu früh: wird nachgeholt
        self.assertEqual(len(self.befehle), 1)
        f.halten_schritt(self.t + 16)
        self.assertEqual(self.befehle[-1][0], 20)
        f.stoppen()                                                 # beim Ende sofort aufheben
        self.assertEqual(self.befehle[-1][0], 100)

    def test_regelung_begrenzt_den_erzeuger_in_prozent(self):
        cfg = konfig.ReglerKonfig(einspeise_grenze_w=2000, einspeise_puffer_w=0, geraete=(
            konfig.GeraetKonfig("hybrid", "hybrid", 8000, True, 15, -2000, 2000),
            konfig.GeraetKonfig(S, "erzeuger", 800.0, False, None, 0, 100, prozent=True, totzeit_s=30.0)))
        mess = {"hybrid": Messung(zeit=self.t, netz_w=2400.0), S: Messung(zeit=self.t, ac_w=800.0)}
        akt = FolgerRegelung(cfg).schritt(self.t, mess, "hybrid", {"hybrid": Rolle.HAUPT, S: Rolle.FOLGER})
        self.assertEqual([(a.art, a.geraet, a.wert) for a in akt], [("vorgabe", S, 50.0)])

    def test_mehrere_wechselrichter_je_nach_nennleistung(self):
        namen = [("a", 400.0), ("b", 800.0), ("c", 2000.0)]
        cfg = konfig.ReglerKonfig(einspeise_grenze_w=0, einspeise_puffer_w=0, geraete=(konfig.GeraetKonfig("hybrid", "hybrid", 8000, True, 15, -2000, 2000),)
                                  + tuple(konfig.GeraetKonfig(n, "erzeuger", w, False, None, 0, 100, prozent=True) for n, w in namen))
        mess = dict({"hybrid": Messung(zeit=self.t, netz_w=1600.0)}, **{n: Messung(zeit=self.t, ac_w=w) for n, w in namen})
        rollen = dict({"hybrid": Rolle.HAUPT}, **{n: Rolle.FOLGER for n, _ in namen})
        akt = {a.geraet: a.wert for a in FolgerRegelung(cfg).schritt(self.t, mess, "hybrid", rollen)}
        self.assertEqual(akt, {"a": 50.0, "b": 50.0, "c": 50.0})      # 1600 W von 3200 W: jeder zur Hälfte

    def test_stummer_wechselrichter_bekommt_keine_befehle(self):
        g = self.geraet()
        g.messen(self.t)                                             # keine Aufzeichnung: nicht erreichbar
        g.vorgabe_setzen(50, self.t)
        self.assertEqual(self.befehle, [])

    def test_werte_aus_der_aufzeichnung_und_veraltet(self):
        os.makedirs(os.path.join(self.d, "poll"))
        import datetime
        t = 1_800_000_000.0
        with open(os.path.join(self.d, "poll", "opendtu_%s.jsonl" % datetime.date.fromtimestamp(t).isoformat()), "w", encoding="utf-8") as f:
            f.write(json.dumps({"ts": t, "erzeuger": [{"schluessel": S, "w": 321.0, "erreichbar": True}]}) + "\n")
        g = self.geraet()
        self.assertEqual(g.messen(t + 5).ac_w, 321.0)
        self.assertFalse(g.messen(t + 120).erreichbar)


if __name__ == "__main__":
    unittest.main()
