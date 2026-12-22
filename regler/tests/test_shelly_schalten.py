"""Shelly-Kommunikator, Phase S4: Art `schalten` (Switch.Set) mit Whitelist, Schaltlimit, Rücklesen, Protokoll. Alles mit Attrappen, nichts geht an ein echtes Gerät."""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.betrieb import kommunikator_http as kh                 # noqa: E402
from emm.hersteller.shelly import lesen, schreibweg             # noqa: E402
from emm.transport.http_rpc import HttpFehler                   # noqa: E402


class Geraete:
    """Attrappe für zwei Shelly-Ausgänge; merkt sich jede Anfrage."""

    def __init__(self, folgt=True):
        self.anfragen, self.zustand, self.folgt = [], {}, folgt

    def __call__(self, ip, pfad, timeout):
        self.anfragen.append((ip, pfad))
        if pfad.startswith("/rpc/Switch.Set?"):
            q = dict(p.split("=") for p in pfad.split("?")[1].split("&"))
            alt = self.zustand.get((ip, q["id"]), False)
            if self.folgt:
                self.zustand[(ip, q["id"])] = q["on"] == "true"
            return {"was_on": alt}
        if pfad.startswith("/rpc/Switch.GetStatus"):
            return {"output": self.zustand.get((ip, pfad.split("=")[1]), False), "apower": 1.0, "voltage": 230.0, "current": 0.0}
        return {"apower": 5.0, "voltage": 230.0, "aenergy": {"total": 1.0}}

    def sets(self):
        return [p for _, p in self.anfragen if p.startswith("/rpc/Switch.Set")]


LISTE = [{"schluessel": "last:Heizung", "name": "Heizung", "ip": "192.0.2.10", "art": "last", "ausgang": 0, "phase": "L1"},
         {"schluessel": "last:Boiler", "name": "Boiler", "ip": "192.0.2.11", "art": "last", "ausgang": 1, "phase": "L2"},
         {"schluessel": "erzeuger:Solar", "name": "Solar", "ip": "192.0.2.12", "art": "erzeuger", "abfrage": "/rpc/PM1.GetStatus?id=0"}]


class Modul:
    def __init__(self, liste):
        self.liste = liste
        self.pfad, self.eintrag, self.zeile = lesen.pfad, lesen.eintrag, lesen.zeile

    def geraete(self, quellen):
        return [dict(g) for g in self.liste]


def _kom(abfrage, schreiben=True, uhr=None, **extra):
    out, lauf, daten = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
    cfg = kh.konfig_aus_dict(dict({"transport": "http-rpc", "treiber": "shelly", "out": out, "lauf": lauf, "daten": daten, "schreiben": schreiben, "timeout_s": 1.0}, **extra))
    kom = kh.HttpKommunikator(cfg, abfrage=abfrage, modul=Modul(LISTE)) if uhr is None else kh.HttpKommunikator(cfg, abfrage=abfrage, modul=Modul(LISTE), jetzt=uhr)
    for u in ("auftraege", "antworten", "schreiben"):
        os.makedirs(os.path.join(lauf, u), exist_ok=True)
    kom.runde()
    return kom, lauf, daten


def _senden(kom, lauf, kennung, ordner="schreiben", mtime=None, **a):
    a.setdefault("von", "test")
    pfad = os.path.join(lauf, ordner, kennung + ".json")
    with open(pfad, "w") as f:
        json.dump(a, f)
    if mtime is not None:
        os.utime(pfad, (mtime, mtime))                                                    # Dateizeit passend zur Attrappen-Uhr (sonst läuft die Frist ab)
    kom.auftraege_abarbeiten()
    with open(os.path.join(lauf, "antworten", kennung + ".json")) as f:
        return json.load(f)


def _protokoll(daten):
    ordner = os.path.join(daten, "bericht")
    zeilen = []
    for n in sorted(os.listdir(ordner)) if os.path.isdir(ordner) else []:
        if n.startswith("schalten_"):
            with open(os.path.join(ordner, n), encoding="utf-8") as f:
                zeilen += [json.loads(l) for l in f]
    return zeilen


class Schalten(unittest.TestCase):
    def test_einschalten_mit_auto_aus_und_ausschalten(self):
        g = Geraete()
        kom, lauf, daten = _kom(g)
        a = _senden(kom, lauf, "e1", geraet="last:Heizung", art="schalten", parameter={"an": True, "auto_aus_s": 120})
        self.assertTrue(a["ok"], a)
        self.assertEqual(g.sets(), ["/rpc/Switch.Set?id=0&on=true&toggle_after=120"])
        self.assertTrue(g.zustand[("192.0.2.10", "0")])
        a = _senden(kom, lauf, "e2", geraet="last:Heizung", art="schalten", parameter={"an": False})
        self.assertTrue(a["ok"], a)
        self.assertEqual(g.sets()[-1], "/rpc/Switch.Set?id=0&on=false")
        z = _protokoll(daten)
        self.assertEqual([(x["last"], x["an"], x["ok"]) for x in z], [("Heizung", True, True), ("Heizung", False, True)])
        self.assertNotIn("192.0.2", json.dumps(z))                                        # nie die Adresse ins Protokoll

    def test_gerät_auch_ueber_adresse_und_ausgang(self):
        g = Geraete()
        kom, lauf, _ = _kom(g)
        self.assertTrue(_senden(kom, lauf, "x1", geraet="192.0.2.11#1", art="schalten", parameter={"an": True})["ok"])
        self.assertEqual(g.sets(), ["/rpc/Switch.Set?id=1&on=true"])
        self.assertFalse(_senden(kom, lauf, "x2", geraet="192.0.2.99#0", art="schalten", parameter={"an": True})["ok"])

    def test_ohne_freigabe_nichts(self):
        g = Geraete()
        kom, lauf, _ = _kom(g, schreiben=False)
        a = _senden(kom, lauf, "n1", geraet="last:Heizung", art="schalten", parameter={"an": True})
        self.assertFalse(a["ok"])
        self.assertEqual(g.sets(), [])

    def test_nur_im_schreiben_ordner(self):
        g = Geraete()
        kom, lauf, _ = _kom(g)
        a = _senden(kom, lauf, "o1", ordner="auftraege", geraet="last:Heizung", art="schalten", parameter={"an": True})
        self.assertFalse(a["ok"])
        self.assertEqual(g.sets(), [])

    def test_erzeuger_und_fremdes_wird_nie_geschaltet(self):
        g = Geraete()
        kom, lauf, _ = _kom(g)
        for i, geraet in enumerate(("erzeuger:Solar", "192.0.2.12#0", "last:Gibtsnicht", None, 5)):
            self.assertFalse(_senden(kom, lauf, "f%d" % i, geraet=geraet, art="schalten", parameter={"an": True})["ok"], geraet)
        self.assertEqual(g.sets(), [])

    def test_ungueltige_parameter(self):
        g = Geraete()
        kom, lauf, _ = _kom(g)
        for i, p in enumerate(({}, {"an": "true"}, {"an": 1}, {"an": True, "auto_aus_s": 0}, {"an": True, "auto_aus_s": 86401}, {"an": True, "auto_aus_s": 1.5},
                               {"an": True, "auto_aus_s": True}, {"an": True, "auto_aus_s": "60"}, {"an": False, "auto_aus_s": 60}, None)):
            self.assertFalse(_senden(kom, lauf, "p%d" % i, geraet="last:Heizung", art="schalten", parameter=p)["ok"], p)
        self.assertEqual(g.sets(), [])

    def test_andere_schreibende_arten_bleiben_abgelehnt(self):
        g = Geraete()
        kom, lauf, _ = _kom(g)
        for i, art in enumerate(("regel", "uhr_stellen", "einstellung")):
            self.assertFalse(_senden(kom, lauf, "s%d" % i, geraet="last:Heizung", art=art, parameter={"an": True})["ok"])
        self.assertEqual(g.sets(), [])

    def test_zustand_stimmt_nicht_ist_fehler(self):
        g = Geraete(folgt=False)
        kom, lauf, daten = _kom(g)
        a = _senden(kom, lauf, "z1", geraet="last:Heizung", art="schalten", parameter={"an": True})
        self.assertFalse(a["ok"])
        self.assertFalse(_protokoll(daten)[-1]["ok"])

    def test_geraet_nicht_erreichbar(self):
        def tot(ip, pfad, t):
            if pfad.startswith("/rpc/Switch.Set"):
                raise HttpFehler("TimeoutError", "Zeitüberschreitung")
            return {"output": False, "apower": 0, "voltage": 230}
        kom, lauf, daten = _kom(tot)
        a = _senden(kom, lauf, "t1", geraet="last:Heizung", art="schalten", parameter={"an": True})
        self.assertFalse(a["ok"])
        self.assertIn("Zeit", a["fehler"])
        self.assertFalse(_protokoll(daten)[-1]["ok"])

    def test_schaltlimit_pro_last_und_minute(self):
        schreibweg._zeiten.clear()
        g = Geraete()
        t = [time.time()]                                                                 # nahe an der Dateizeit, sonst läuft die Frist ab
        kom, lauf, _ = _kom(g, uhr=lambda: t[0])
        ok = 0
        for i in range(schreibweg.MAX_PRO_MINUTE + 5):
            ok += bool(_senden(kom, lauf, "l%d" % i, geraet="last:Heizung", art="schalten", parameter={"an": i % 2 == 0})["ok"])
        self.assertEqual(ok, schreibweg.MAX_PRO_MINUTE)
        self.assertEqual(len(g.sets()), schreibweg.MAX_PRO_MINUTE)
        self.assertTrue(_senden(kom, lauf, "l-andere", geraet="last:Boiler", art="schalten", parameter={"an": True})["ok"])        # andere Last unberührt
        t[0] += 61
        self.assertTrue(_senden(kom, lauf, "l-spaeter", mtime=t[0], geraet="last:Heizung", art="schalten", parameter={"an": True})["ok"])        # nach einer Minute wieder frei

    def test_lesen_erlaubt_weiterhin_kein_schalten(self):
        g = Geraete()
        kom, lauf, _ = _kom(g)
        a = _senden(kom, lauf, "r1", ordner="auftraege", geraet="last:Heizung", art="lesen", parameter={"pfad": "/rpc/Switch.Set?id=0&on=true"})
        self.assertFalse(a["ok"])
        self.assertEqual(g.sets(), [])

    def test_status_zeigt_freigabe(self):
        kom, lauf, _ = _kom(Geraete())
        kom.status_schreiben(erzwingen=True)
        with open(os.path.join(lauf, "status.json")) as f:
            self.assertTrue(json.load(f)["schreiben_erlaubt"])
        kom2, lauf2, _ = _kom(Geraete(), schreiben=False)
        kom2.status_schreiben(erzwingen=True)
        with open(os.path.join(lauf2, "status.json")) as f:
            self.assertFalse(json.load(f)["schreiben_erlaubt"])


if __name__ == "__main__":
    unittest.main()
