"""Die Karten „Einstellungen der Wechselrichter“ zeigen nur Geräte, die noch in der Anlage stehen."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import anlage                    # noqa: E402
from emm.oberflaeche import gui                # noqa: E402


class NurVorhandene(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(os.path.join(self.d, "konfig"))
        for g in ("hybrid", "pro", "hybrid5"):
            with open(os.path.join(self.d, "konfig", "einstellungen_%s.json" % g), "w", encoding="utf-8") as f:
                json.dump({"geprueft": 0, "register": {}}, f)

    def anlage(self, *wr):
        anlage._speichere(self.d, {"version": 1, "wechselrichter": [{"schluessel": "S%d" % i, "art": art, "transport": {"adresse": adr}} for i, (art, adr) in enumerate(wr)]})

    def test_entferntes_geraet_verschwindet(self):
        self.anlage(("hybrid", 1))
        self.assertEqual(list(gui.geraete_einstellungen(self.d)["geraete"]), ["hybrid"])

    def test_zwei_gleiche_an_einer_leitung(self):
        self.anlage(("hybrid", 1), ("hybrid", 5))
        self.assertEqual(sorted(gui.geraete_einstellungen(self.d)["geraete"]), ["hybrid", "hybrid5"])

    def test_ohne_wechselrichter_keine_karte(self):
        self.anlage()
        self.assertEqual(gui.geraete_einstellungen(self.d)["geraete"], {})


if __name__ == "__main__":
    unittest.main()
