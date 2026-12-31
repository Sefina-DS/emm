"""Die Übersicht zeigt nur Knoten, die es in der Anlage gibt."""
import json
import os
import shutil
import tempfile
import unittest

from emm.kern import geraeteregister
from emm.oberflaeche import gui


class Vorhanden(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(os.path.join(self.d, "konfig"))

    def schreibe(self, name, inhalt):
        with open(os.path.join(self.d, "konfig", name), "w", encoding="utf-8") as f:
            json.dump(inhalt, f)

    def test_leere_anlage_hat_nichts(self):
        self.schreibe("anlage.json", {"version": 1, "wechselrichter": []})
        self.assertEqual(gui.vorhanden(self.d), {"solar": False, "akku": False, "lasten": False})
        self.assertEqual(gui.jetzt(self.d)["vorhanden"]["solar"], False)

    def test_erzeuger_und_akku_hinter_gateway(self):
        self.schreibe("anlage.json", {"version": 1, "wechselrichter": [{"schluessel": "x", "name": "Dach", "art": "opendtu"}]})
        self.assertEqual(gui.vorhanden(self.d), {"solar": True, "akku": False, "lasten": False})
        self.assertTrue(gui.vorhanden(self.d, [{"name": "A"}])["akku"])


if __name__ == "__main__":
    unittest.main()
