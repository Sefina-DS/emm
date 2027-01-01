"""Statistik je Gruppe: aus den Werten der Übersicht mitschreiben, Summen und Kurve bilden."""
import datetime
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import gruppenstatistik as gs      # noqa: E402

ANTWORT = {"fluss": {"pv": 100, "haus": 400, "lasten": None, "netz": -900, "akku": 0, "soc": 50}, "vorhanden": {"lasten": False},
           "gruppen": [{"id": "g1", "hat_solar": True, "solar": 0, "w": 500, "hat_lasten": True, "lasten": 100, "netz": 600, "hat_akku": False},
                       {"id": "g2", "hat_solar": False, "solar": None, "w": None, "hat_lasten": False, "lasten": None, "netz": None, "hat_akku": False}]}


class Statistik(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.t = datetime.datetime(2027, 1, 2, 12, 0).timestamp()

    def schreibe(self, *zeiten):
        for s in zeiten:
            gs.schreiben(self.d, self.t + s, gs.probe(ANTWORT))

    def test_ohne_gruppen_nichts(self):
        self.assertIsNone(gs.probe({"fluss": {}}))

    def test_summen_je_gruppe(self):
        self.schreibe(*range(0, 3601, 60))                    # eine Stunde
        tage, seit = gs.tage(self.d, "g1")
        self.assertEqual(tage["2027-01-02"], {"produktion": 0.0, "haus": 0.6, "lasten": 0.1, "einspeisung": 0.0, "bezug": 0.6})
        self.assertEqual(seit, round(self.t))
        self.assertEqual(gs.tage(self.d, "haus")[0]["2027-01-02"]["bezug"], 0.9)

    def test_unbekannt_bleibt_unbekannt_und_pausen_zaehlen_nicht(self):
        self.schreibe(0, 30, 3600)
        self.assertEqual(gs.tage(self.d, "g2")[0]["2027-01-02"], {"produktion": 0.0, "haus": None, "lasten": 0.0, "einspeisung": None, "bezug": None})
        self.assertEqual(gs.tage(self.d, "haus")[0]["2027-01-02"]["bezug"], 0.03)       # 30 s + höchstens 90 s

    def test_kurve(self):
        self.schreibe(0, 30, 130)
        k = gs.kurve(self.d, "2027-01-02", "g1")
        self.assertEqual([z[1:] for z in k["daten"]], [[0, 500, -600, None, None, 100]] * 2)
        self.assertTrue(gs.kurve(self.d, "2027-01-03", "g1")["fehler"])


if __name__ == "__main__":
    unittest.main()
