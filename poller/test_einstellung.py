import os, sys, types, unittest

for _name in ("fcntl", "termios"):          # nur unter Linux vorhanden; der Test sendet nichts
    sys.modules.setdefault(_name, types.ModuleType(_name))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rs485_einstellung as e


class Args:
    def __init__(self, min_soc=None, netzladen=None, laden_bis=None):
        self.min_soc, self.netzladen, self.laden_bis = min_soc, netzladen, laden_bis


class TestEinstellung(unittest.TestCase):
    def test_gelesenes_zerlegen(self):
        self.assertEqual(e.gelesen_zerlegen([6400, 22]), (25, 0, 22))
        self.assertEqual(e.gelesen_zerlegen([6657, 20]), (26, 1, 20))
        self.assertEqual(e.gelesen_zerlegen([11008, 22]), (43, 0, 22))

    def test_grenzen(self):
        for soc in (9, 101, -1):
            with self.assertRaises(ValueError):
                e.wert_min_soc(soc)
        for p in (9, 101):
            with self.assertRaises(ValueError):
                e.wert_laden_bis(p)
        with self.assertRaises(ValueError):
            e.wert_netzladen(2)
        self.assertEqual(e.wert_min_soc(25), 25)
        self.assertEqual(e.wert_laden_bis(22), 22)

    def test_rahmen_nur_schreibregister(self):
        self.assertEqual(e.schreib_rahmen(0x0061, 25)[:6].hex(), "010600610019")
        self.assertEqual(e.schreib_rahmen(0x0062, 0)[:6].hex(), "010600620000")
        self.assertEqual(e.schreib_rahmen(0x0063, 22)[:6].hex(), "010600630016")
        r = e.schreib_rahmen(0x0061, 25)
        self.assertEqual(r[-2:], e.crc16(r[:-2]).to_bytes(2, "little"))
        for verboten in (0x0093, 0x0094, 0x0024, 0x008B, 0x001F, 0x0060, 0x0064):   # Leseadressen und andere Register
            with self.assertRaises(ValueError):
                e.schreib_rahmen(verboten, 1)

    def test_genau_ein_wunsch(self):
        self.assertEqual(e.auswahl(Args(min_soc=26))[:2], (0x0061, 26))
        self.assertEqual(e.auswahl(Args(netzladen=1))[:2], (0x0062, 1))
        self.assertEqual(e.auswahl(Args(laden_bis=20))[:2], (0x0063, 20))
        for a in (Args(), Args(min_soc=26, netzladen=0), Args(min_soc=26, laden_bis=22)):
            with self.assertRaises(ValueError):
                e.auswahl(a)
        with self.assertRaises(ValueError):
            e.auswahl(Args(min_soc=5))


if __name__ == "__main__":
    unittest.main()
