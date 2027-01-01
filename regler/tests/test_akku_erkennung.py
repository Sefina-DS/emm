"""Der Akku wird nur angeboten, wenn das Gerät einen meldet."""
import datetime
import json
import os
import tempfile
import time
import unittest

from emm.kern import akkuwerte, anlage, speicherorte
from emm.kern import geraeteregister as gr

DA, WEG = [2000, 0, 0, 1, 0, 0, 0, 0, 80], [0, 0, 0, 0, 0, 0, 0, 0, 0]


class AkkuErkennung(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.daten = tmp.name
        akkuwerte._erkannt.clear()
        anlage._speichere(self.daten, dict(anlage._leer(), wechselrichter=[{"schluessel": "H1", "seriennr": "H1", "name": "Hybrid", "art": "hybrid", "eingaenge": []},
                                                                           {"schluessel": "P1", "seriennr": "P1", "name": "PRO", "art": "pro", "eingaenge": []}]))
        gr.aufbauen(self.daten)

    def messungen(self, art, regs, n=12):
        akkuwerte._erkannt.clear()
        pfad = speicherorte.datei(self.daten, art, datetime.date.today().isoformat())
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(pfad, "w", encoding="utf-8") as f:
            for i in range(n):
                f.write(json.dumps({"ts": time.time() - (n - i) * 10, "dev": art, "fc": 4, "addr": 0x14, "regs": regs}) + "\n")

    def teile(self, k):
        return [t["teil"] for t in gr.teile(self.daten, k)]

    def test_ohne_daten_wie_bisher(self):
        self.assertIn("akku", self.teile("H1"))
        self.assertNotIn("akku", self.teile("P1"))

    def test_abgeklemmt(self):
        self.messungen("hybrid", WEG)
        self.assertNotIn("akku", self.teile("H1"))
        self.assertEqual(gr.akku_paket(self.daten)["akkus"], [])
        self.messungen("hybrid", DA)                                   # wieder angeklemmt: die Einstellung ist noch da
        self.assertIn("akku", self.teile("H1"))

    def test_werte_fuer_die_zeile(self):
        self.messungen("hybrid", [2000, 0, 65036, 1, 0, 0, 0, 0, 27])
        gr.teil_setzen(self.daten, "H1", "akku", True)
        self.assertEqual(akkuwerte.wechselrichter_werte(self.daten), [{"name": "Hybrid", "soc": 27, "w": -500, "online": True}])

    def test_kurz_weg_bleibt(self):
        self.messungen("hybrid", WEG, n=2)
        self.assertIn("akku", self.teile("H1"))

    def test_pro_mit_akku_angeboten_aber_nicht_eingebunden(self):
        self.messungen("pro", DA)
        akku = next(t for t in gr.teile(self.daten, "P1") if t["teil"] == "akku")
        self.assertFalse(akku["an"])


if __name__ == "__main__":
    unittest.main()
