"""Wechselrichter ohne vorübergehende Grenze: abschalten nur, wenn nötig, selten, und nach einem Neustart weitermachen."""
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.hersteller.hoymiles import abschaltung as ab, schreibweg   # noqa: E402
from emm.kern import einspeisung, zugaenge                          # noqa: E402

S = "opendtu-wr:TEST0001"


class Dtu:
    def __init__(self, fw=20004, grenze=100):
        self.fw, self.grenze, self.befehle = fw, grenze, []

    def __call__(self, ip, pfad, zugang, daten=None, timeout=8.0):
        if pfad.startswith("/api/devinfo/status"):
            return {"valid_data": True, "fw_build_version": self.fw}
        if daten is not None:
            self.befehle.append((daten["limit_value"], daten["limit_type"]))
            self.grenze = daten["limit_value"]
            return {"type": "success"}
        return {"TEST0001": {"limit_relative": self.grenze, "limit_set_status": "Ok"}}


class Abschaltung(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        zugaenge.setzen("http-geraet:192.0.2.5", "admin", "nur-fuer-den-test", zugaenge.pfad_fuer(self.d))
        einspeisung.speichern(self.d, {}, 0)
        self.t = time.mktime((2026, 12, 24, 10, 0, 0, 0, 0, -1))
        self.bezug = -500.0
        self.neu(Dtu())
        ab._firmware.clear()

    def neu(self, dtu):
        self.dtu = dtu
        alt = schreibweg._anfrage
        schreibweg._anfrage = dtu
        self.addCleanup(setattr, schreibweg, "_anfrage", alt)

    def lauf(self, sekunden=0, regelbar=True):
        self.t += sekunden
        g = {"ip": "192.0.2.5", "serial": "TEST0001", "name": "Dach", "regelbar": regelbar, "nennleistung_w": 800}
        ab.schritt(types.SimpleNamespace(geraete={S: g}, daten=self.d, jetzt=lambda: self.t, schlaf=lambda s: None), netz=lambda d, t: self.bezug)

    def aus(self):
        self.lauf()
        self.lauf(301)

    def test_erst_nach_minuten_ueber_der_grenze_und_dauerhaft(self):
        self.lauf()
        self.lauf(200)
        self.assertEqual(self.dtu.befehle, [])
        self.lauf(101)
        self.assertEqual(self.dtu.befehle, [(0, 3)])
        self.assertIn("abgeschaltet", ab.text(self.d, S))

    def test_wieder_an_erst_bei_bedarf_und_nach_mindestzeit(self):
        self.aus()
        self.bezug = 600.0
        self.lauf(10)
        self.lauf(400)                                                # Bedarf lange genug, aber noch keine 15 Minuten aus
        self.assertEqual(len(self.dtu.befehle), 1)
        self.lauf(500)
        self.assertEqual(self.dtu.befehle[-1], (100, 3))
        self.assertEqual(ab.text(self.d, S), "")

    def test_hoechstens_dreimal_am_tag(self):
        for _ in range(6):
            self.bezug = -500.0
            self.lauf(10)
            self.lauf(301)
            self.bezug = 900.0
            self.lauf(1000)
            self.lauf(301)
        self.assertEqual([b[0] for b in self.dtu.befehle], [0, 100, 0, 100, 0])
        self.assertIn("Heute nicht mehr an", ab.text(self.d, S))

    def test_gute_firmware_und_ohne_netzwert_nichts(self):
        self.neu(Dtu(fw=10109))
        self.aus()
        self.assertEqual(self.dtu.befehle, [])
        ab._firmware.clear()
        self.neu(Dtu())
        self.bezug = None
        self.aus()
        self.assertEqual(self.dtu.befehle, [])

    def test_nach_neustart_weiter_und_ohne_grenze_wieder_an(self):
        self.neu(Dtu(grenze=0))                                       # EMM weiß nichts davon: übernehmen
        self.bezug = 0.0
        self.lauf()
        self.assertIn("abgeschaltet", ab.text(self.d, S))
        einspeisung.speichern(self.d, {}, None)
        self.lauf(5)
        self.assertEqual(self.dtu.befehle, [(100, 3)])

    def test_freigabe_entzogen_schaltet_wieder_ein(self):
        self.aus()
        self.lauf(5, regelbar=False)
        self.assertEqual(self.dtu.befehle[-1], (100, 3))
        self.assertEqual(ab.stand(self.d), {})

    def test_netzwert_aus_der_aufzeichnung(self):
        os.makedirs(os.path.join(self.d, "poll"))
        import datetime
        with open(os.path.join(self.d, "poll", "zaehler_%s.jsonl" % datetime.date.fromtimestamp(self.t).isoformat()), "w", encoding="utf-8") as f:
            f.write(json.dumps({"t": datetime.datetime.fromtimestamp(self.t).isoformat(timespec="seconds"), "ts": self.t, "dev": "zaehler", "quelle": "shelly", "netz_w": 420.0}) + "\n")
        self.assertEqual(ab.netz_bezug(self.d, self.t + 3), 420.0)
        self.assertIsNone(ab.netz_bezug(self.d, self.t + 90))


if __name__ == "__main__":
    unittest.main()
