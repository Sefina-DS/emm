import json
import os
import shutil
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HIER, os.path.join(HIER, "..", "regler")]

from emm_update_dienst import http_dienste_einschalten, lastautomatik_einschalten, modbus_dienst_einschalten   # noqa: E402


class Einschalten(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(self.d + "/konfig")
        self.befehle = []

    def schreibe(self, name, d):
        with open(self.d + "/konfig/" + name, "w") as f:
            json.dump(d, f)

    def run_(self, b):
        self.befehle.append(b[1])
        return 3 if b[1] == "is-active" else 0

    def test_http_dienst_fuer_eingerichteten_stick(self):
        o = os.path.join(self.d, "komm")
        self.assertEqual(http_dienste_einschalten(self.d, o, self.run_), [])
        self.schreibe("anlage.json", {"wechselrichter": [{"art": "http-stick"}]})
        self.assertEqual(http_dienste_einschalten(self.d, o, self.run_), ["stick-http-01"])
        self.assertIn("enable", self.befehle)
        with open(os.path.join(o, "stick-http-01.toml")) as f:
            t = f.read()
        self.assertIn('treiber = "growatt"', t)
        self.assertIn("schreiben = true", t)

    def test_modbus_dienst_fuer_eingebundenen_zaehler(self):
        o = os.path.join(self.d, "komm")
        self.schreibe("anlage.json", {"wechselrichter": []})
        self.assertEqual(modbus_dienst_einschalten(self.d, o, self.run_), [])
        self.schreibe("anlage.json", {"wechselrichter": [], "modbus_zaehler": [{"ip": "192.0.2.9"}]})
        self.assertEqual(modbus_dienst_einschalten(self.d, o, self.run_), ["em24-tcp-01"])
        with open(os.path.join(o, "em24-tcp-01.toml")) as f:
            self.assertIn('transport = "modbus-tcp"', f.read())

    def test_nur_mit_lasten_und_eingeschaltet(self):
        self.assertFalse(lastautomatik_einschalten(self.d, self.run_))
        self.schreibe("lasttreiber.json", {"aktiv": True})
        self.assertFalse(lastautomatik_einschalten(self.d, self.run_))
        self.schreibe("lasten.json", {"lasten": [{"schluessel": "a#0"}]})
        self.assertTrue(lastautomatik_einschalten(self.d, self.run_))
        self.assertEqual(self.befehle, ["is-active", "enable"])


if __name__ == "__main__":
    unittest.main()
