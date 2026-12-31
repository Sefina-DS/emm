"""Der Gesamt-Ladestand in der Tageskurve ist wie in der Übersicht nach Größe gewichtet."""
import unittest

from emm.kern import energie


class SocGesamt(unittest.TestCase):
    AKKUS = [{"name": "A", "soc": 80.0, "w": 0}, {"name": "B", "soc": 20.0, "w": 0}]

    def test_nach_groesse_gewichtet(self):
        self.assertEqual(energie._soc_gesamt(self.AKKUS, {"A": 3.0, "B": 1.0}, 50.0), 65.0)

    def test_ohne_alle_groessen_bleibt_der_mittelwert(self):
        self.assertEqual(energie._soc_gesamt(self.AKKUS, {"A": 3.0}, 50.0), 50.0)
        self.assertIsNone(energie._soc_gesamt(self.AKKUS, {"A": 3.0, "B": 1.0}, None))


if __name__ == "__main__":
    unittest.main()
