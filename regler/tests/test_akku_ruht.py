"""Ein ruhender Akku (BMS verbunden, 0 V, Ladestand am Minimum) bleibt erkannt; ohne BMS gibt es keinen."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import treiberregister      # noqa: E402


class AkkuRuht(unittest.TestCase):
    def test_erkennung(self):
        for art in ("hybrid", "pro"):
            t = treiberregister.treiber_fuer(art)
            self.assertTrue(t.akku_da([4845, 0, 0, 1, 17, 0, 0, 0, 87]), art)
            self.assertTrue(t.akku_da([0, 0, 0, 1, 17, 2, 0, 2, 25]), art)
            self.assertFalse(t.akku_da([0, 0, 0, 0, 0, 0, 0, 0, 0]), art)
            self.assertEqual(t.akku_werte([0, 0, 0, 1, 17, 2, 0, 2, 25]), (25, 0))


if __name__ == "__main__":
    unittest.main()
