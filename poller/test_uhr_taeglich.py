import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "regler"))
import uhr_taeglich as ut
import rs485_uhr as ru
from emm.kern import schreiblimit


class Taeglich(unittest.TestCase):
    def test_abweichung_hybrid(self):
        jetzt = datetime.datetime(2026, 12, 6, 6, 37, 0)
        self.assertEqual(ut.hybrid_abweichung_s([58, 36, 6, 6, 12, 26], jetzt), -2.0)
        self.assertEqual(ut.hybrid_abweichung_s([0, 37, 7, 6, 12, 26], jetzt), 3600.0)

    def test_unsinnige_uhr(self):
        jetzt = datetime.datetime(2026, 12, 6, 6, 37, 0)
        self.assertIsNone(ut.hybrid_abweichung_s([0, 0, 0, 0, 0, 0], jetzt))       # Monat 0
        self.assertIsNone(ut.hybrid_abweichung_s(None, jetzt))
        self.assertIsNone(ut.hybrid_abweichung_s([1, 2], jetzt))

    def test_wann_gestellt_wird(self):
        self.assertFalse(ut.soll_stellen("hybrid", 1.0))
        self.assertFalse(ut.soll_stellen("hybrid", -5.0))
        self.assertTrue(ut.soll_stellen("hybrid", 6.0))
        self.assertTrue(ut.soll_stellen("hybrid", None))        # nicht lesbar: lieber stellen
        self.assertTrue(ut.soll_stellen("pro", None))
        self.assertTrue(ut.soll_stellen("mic", None))

    def test_ohne_go_wird_nichts_gesendet(self):
        erg = ut.stelle("pro", "/dev/gibtsnicht", 19200, "/nirgends", "/nirgends/schreiblimit.py", go=False)
        self.assertIn("plan", erg)
        self.assertNotIn("ergebnis", erg)

    def test_hybrid_telegramm_wie_datahub(self):
        # DataHub-Mitschnitt 2026-11-29 11:23:09: FC16 auf 0x0000, 6 Register (9 s, 23 min, 11 h, 29. 11. 26)
        ziel = datetime.datetime(2026, 11, 29, 11, 23, 9)
        self.assertEqual(ru.uhr_rahmen("hybrid", ziel).hex(), "0110000000060c00090017000b001d000b001a6970")
        self.assertEqual(ru.entsperr_rahmen("hybrid").hex(), "010600001ad482f5")

    def test_hybrid_im_schreiblimit(self):
        reg = {e["adresse"]: e for e in schreiblimit.STANDARD["hybrid"]["register"]}
        self.assertTrue(reg["0x0000"]["erlaubt"])
        self.assertEqual(reg["0x10000"]["min"], 6868)
        self.assertEqual(reg["0x0000"]["max_pro_tag"], 6)


if __name__ == "__main__":
    unittest.main()
