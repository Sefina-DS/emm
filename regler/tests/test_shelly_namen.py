"""Im Shelly vergebene Namen (Gerät und Ausgang) werden bei der Suche gelesen und beim Einrichten vorgeschlagen."""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.kern import geraeteregister as gr, lasten          # noqa: E402

FUND = {"kennung": "shellyplus-aa", "ip": "192.0.2.31", "mac": "AA", "modell": "S4SW-001P16EU", "gen": 4, "unterstuetzt": True, "name": "Technikraum L1",
        "komponenten": [], "ausgaenge": [{"id": 0, "name": "Ladesteuerung L1"}]}


class Namen(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(os.path.join(self.d, "konfig"))

    def test_liste_zeigt_den_geraetenamen_und_die_last_heisst_wie_der_ausgang(self):
        gr.funde_eintragen(self.d, [gr.fund_shelly(FUND)])
        g = gr.geraete(self.d)[0]
        self.assertEqual(g["name"], "Technikraum L1")
        gr.einrichten(self.d, g["schluessel"], "last")
        self.assertEqual(lasten.lade(self.d)["lasten"][0]["name"], "Ladesteuerung L1")

    def test_vorschlag(self):
        self.assertIsNone(lasten.namensvorschlag({"ausgaenge": [{"id": 0}]}, 0))
        zwei = {"geraetename": "Pro 3", "ausgaenge": [{"id": 0}, {"id": 1, "name": "Ofen"}]}
        self.assertEqual((lasten.namensvorschlag(zwei, 0), lasten.namensvorschlag(zwei, 1)), ("Pro 3 1", "Ofen"))


if __name__ == "__main__":
    unittest.main()
