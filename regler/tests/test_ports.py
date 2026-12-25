"""Portübersicht: nur von außen erreichbare Ports, EMMs eigene benannt, Fremdes nicht als EMM ausgegeben."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.kern import ports    # noqa: E402

KOPF = "  sl  local_address rem_address   st\n"


class Ports(unittest.TestCase):
    def test_liste(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "konfig"))
        with open(os.path.join(d, "konfig", "dtu_fuehrung.json"), "w", encoding="utf-8") as f:
            json.dump({"192.0.2.5": {"nummer": 1}}, f)
        z = lambda ip, port, st="0A": "   0: %s:%04X 00000000:0000 %s\n" % (ip, port, st)
        with open(os.path.join(d, "tcp"), "w", encoding="ascii") as f:
            f.write(KOPF + z("00000000", 80) + z("00000000", 18801) + z("0100007F", 25) + z("00000000", 22) + z("00000000", 9999) + z("00000000", 5000, "01"))
        e = {(x["protokoll"], x["port"]): x for x in ports.liste(d, 80, tunnel_port=40000, proc=d)}
        self.assertEqual(sorted(e), [("TCP", 22), ("TCP", 80), ("TCP", 4712), ("TCP", 9999), ("TCP", 18801), ("UDP", 5353), ("UDP", 40000)])
        self.assertTrue(e[("TCP", 18801)]["offen"] and "dtu-01" in e[("TCP", 18801)]["wofuer"])
        self.assertFalse(e[("TCP", 4712)]["offen"])
        self.assertIn("nicht von EMM", e[("TCP", 9999)]["wofuer"])


if __name__ == "__main__":
    unittest.main()
