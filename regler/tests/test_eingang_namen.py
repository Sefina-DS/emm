"""Freiwillige Namen je Solar-Eingang."""
import tempfile
import unittest

from emm.kern import anlage
from emm.oberflaeche import gui


def _eingang(**mehr):
    return dict({"belegt": True, "module": 10, "modul_wp": 400, "neigung_grad": 30, "azimut_grad": 180}, **mehr)


class EingangNamen(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.daten = tmp.name
        anlage._speichere(self.daten, dict(anlage._leer(), wechselrichter=[{"schluessel": "S1", "seriennr": "S1", "name": "Dachgerät", "art": "mic", "eingaenge": []}]))

    def lesen(self):
        return anlage.lade(self.daten)["wechselrichter"][0]

    def test_speichern_und_behalten(self):
        anlage.eingaenge_speichern(self.daten, "S1", "Dachgerät", [_eingang(name=" Dach West "), _eingang()])
        anlage.eingaenge_speichern(self.daten, "S1", "Dachgerät", [_eingang(), _eingang()])        # ohne Angabe bleibt der Name
        self.assertEqual([e.get("name") for e in self.lesen()["eingaenge"]], ["Dach West", None])
        anlage.eingaenge_speichern(self.daten, "S1", "Dachgerät", [_eingang(name=""), _eingang()])
        self.assertIsNone(self.lesen()["eingaenge"][0].get("name"))

    def test_anzeige(self):
        anlage.eingaenge_speichern(self.daten, "S1", "Dachgerät", [_eingang(name="Dach West"), _eingang()])
        self.assertEqual(gui._eingang_namen(self.daten, self.lesen(), {"eingaenge_w": [120, 80]}), [{"name": "Dach West", "w": 120}, {"name": "Eingang 2", "w": 80}])
        self.assertEqual(gui._eingang_namen(self.daten, {"art": "mic", "eingaenge": [_eingang(nr=1)]}, {}), [])


if __name__ == "__main__":
    unittest.main()
