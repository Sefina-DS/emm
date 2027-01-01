"""Werte, mit denen die Felder beim Akku vorausgefüllt werden."""
import datetime
import json
import os
import tempfile
import time
import unittest

from emm.kern import akkuwerte, speicherorte
from emm.kern import geraeteregister as gr


class AkkuVorgaben(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.daten = tmp.name

    def schreibe(self, zeilen):
        pfad = speicherorte.datei(self.daten, "hybrid", datetime.date.today().isoformat())
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(pfad, "w", encoding="utf-8") as f:
            for fc, addr, regs in zeilen:
                f.write(json.dumps({"ts": time.time(), "dev": "hybrid", "fc": fc, "addr": addr, "regs": regs}) + "\n")

    def test_gelesene_werte(self):
        self.schreibe([(3, 0x90, [300]), (4, 0x26, [22300])])
        self.assertEqual(akkuwerte.geraete_vorgaben(self.daten, "hybrid"), {"ladestrom_a": 30.0, "kapazitaet_kwh": 22.3})

    def test_null_oder_nichts_bleibt_leer(self):
        self.assertEqual(akkuwerte.geraete_vorgaben(self.daten, "hybrid"), {})
        self.schreibe([(4, 0x26, [0])])
        self.assertEqual(akkuwerte.geraete_vorgaben(self.daten, "hybrid"), {})


if __name__ == "__main__":
    unittest.main()
