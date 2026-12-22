import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.hersteller.solax import rs485quellen as rq


def _regs(floats):
    regs = []
    for x in floats:
        regs += list(struct.unpack(">HH", struct.pack(">f", x)))
    return regs


class ZaehlerWerte(unittest.TestCase):
    def test_dekodierung_mit_skalen_und_vorzeichen(self):
        # Rohwerte aus dem Abfrager (2026-12-05 18:31): U 0,1 V, I 0,001 A, P/Q/S 0,1, PF 0,001, f 0,01 Hz; Zähler meldet Einspeisung negativ
        fl = [3799, 3848, 3943, 2249, 2138, 2305, 903, 777, 741, -140, -66, -53, -20, -4882, -1855, -1472, -1554,
              5377, 2025, 1650, 1701, -14, -21, -26, 2, 2646, 2642, 2684, 0, 0, 0, 0, 0, 0, 4997]
        w = rq.zaehler_werte(_regs(fl))
        self.assertEqual(w["u_leiter_v"], [224.9, 213.8, 230.5])
        self.assertEqual(w["i_a"], [0.903, 0.777, 0.741])
        self.assertEqual(w["p_w"], [14.0, 6.6, 5.3, 2.0])          # Anzeige: Einspeisung positiv
        self.assertAlmostEqual(w["q_var"][0], -488.2)
        self.assertEqual(w["f_hz"], 49.97)

    def test_bezug_wird_negativ(self):
        fl = [0] * 35
        fl[9] = 3000.0                                              # Zähler: +300 W = Bezug
        self.assertEqual(rq.zaehler_werte(_regs(fl))["p_w"][0], -300.0)

    def test_zu_kurzer_block(self):
        self.assertIsNone(rq.zaehler_werte([0] * 20))
        self.assertIsNone(rq.zaehler_werte(None))


if __name__ == "__main__":
    unittest.main()
