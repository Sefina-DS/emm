"""Zwei gemessene Erzeuger gleicher Bauart zeigen je ihren eigenen Wert, nicht die Summe."""
import unittest

from emm.kern import wiedergabe as w


class JeName(unittest.TestCase):
    def test_einzelwerte_und_summe(self):
        roh = [(100.0, {"Dach": 268.0, "Turm": 120.0}), (101.0, {"Dach": 270.0, "Turm": -130.0})]
        vz = {"Dach": "positiv", "Turm": "betrag"}
        je = w.erzeuger_je_name(roh, vz)
        self.assertEqual(je["Dach"], [(100.0, 268.0), (101.0, 270.0)])
        self.assertEqual(je["Turm"], [(100.0, 120.0), (101.0, 130.0)])
        self.assertEqual(w.erzeuger_summe(roh, vz)[-1][1], 400.0)

    def test_negatives_vorzeichen_und_keine_negative_erzeugung(self):
        je = w.erzeuger_je_name([(1.0, {"A": -50.0}), (2.0, {"A": 5.0})], {"A": "negativ"})
        self.assertEqual(je["A"], [(1.0, 50.0), (2.0, 0.0)])


if __name__ == "__main__":
    unittest.main()
