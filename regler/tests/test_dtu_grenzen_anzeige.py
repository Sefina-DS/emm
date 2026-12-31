"""Limit je Wechselrichter an der OpenDTU: Aufzeichnung (`hoymiles/lesen.py`) und Anzeige im Solar-Fenster (`gui._dtu_grenzen`)."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from emm.hersteller.hoymiles import lesen          # noqa: E402
from emm.kern import speicherorte                   # noqa: E402
from emm.oberflaeche import gui                     # noqa: E402

G = {"schluessel": "opendtu:1", "name": "Dach", "serial": "1"}


def antwort(reachable=True, limit=128.0, prozent=8):
    return {"inverters": [{"serial": "1", "reachable": reachable, "limit_absolute": limit, "limit_relative": prozent,
                           "AC": {"0": {"Power": {"v": 116}}}, "DC": {"0": {"Power": {"v": 30}}, "1": {"Power": {"v": 31}}}}]}


class Grenzen(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "poll"))

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def schreiben(self, t, eintrag):
        pfad = speicherorte.datei(self.d, "opendtu", gui._tag())
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(json.dumps(lesen.zeile([], [eintrag], t)) + "\n")

    def test_eintrag_mit_limit(self):
        e = lesen.eintrag(G, antwort())
        self.assertEqual((e["limit_w"], e["limit_prozent"]), (128.0, 8))

    def test_kein_limit_wenn_unbekannt_oder_nicht_erreichbar(self):
        self.assertNotIn("limit_w", lesen.eintrag(G, antwort(limit=-1, prozent=-1)))
        self.assertNotIn("limit_w", lesen.eintrag(G, antwort(reachable=False)))

    def test_anzeige_nur_mit_frischer_zeile(self):
        t = time.time()
        self.schreiben(t, lesen.eintrag(G, antwort()))
        self.assertEqual(gui._dtu_grenzen(self.d, t), {"Dach": {"limit_w": 128.0, "limit_prozent": 8, "eingaenge_w": [30, 31]}})
        self.assertEqual(gui._dtu_grenzen(self.d, t + 300), {})

    def test_ohne_datei_leer(self):
        self.assertEqual(gui._dtu_grenzen(self.d), {})


if __name__ == "__main__":
    unittest.main()
