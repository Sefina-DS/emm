import datetime
import json
import os
import tempfile
import time
import unittest

from emm.kern import lasten


def _schreibe(daten, ts, p1, p2, p3):
    tag = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    os.makedirs(os.path.join(daten, "poll"), exist_ok=True)
    regs = [2212, 26, p1 & 0xFFFF, 5000, 2246, 19, p2 & 0xFFFF, 4998, 2114, 10, p3 & 0xFFFF, 5001]
    with open(os.path.join(daten, "poll", "hybrid_%s.jsonl" % tag), "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": "x", "ts": ts, "dev": "hybrid", "fc": 4, "addr": 0x006A, "n": 12, "regs": regs}) + "\n")


class TestHybridPhasenAusDatei(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        lasten._hy.update(daten=self.d, ts=None, ab=0.0)

    def test_liest_phasen_mit_vorzeichen(self):
        _schreibe(self.d, time.time() - 3, 537, -343, 112)
        self.assertEqual(lasten._hybrid_phasen(), [537, -343, 112])

    def test_jede_zeile_nur_einmal(self):
        _schreibe(self.d, time.time() - 3, 100, 200, 300)
        self.assertIsNotNone(lasten._hybrid_phasen())
        self.assertIsNone(lasten._hybrid_phasen())
        _schreibe(self.d, time.time() - 1, 110, 210, 310)
        self.assertEqual(lasten._hybrid_phasen(), [110, 210, 310])

    def test_alte_zeile_gilt_nicht(self):
        _schreibe(self.d, time.time() - 60, 1, 2, 3)
        self.assertIsNone(lasten._hybrid_phasen())

    def test_vor_dem_einschwingen_gemessen_gilt_nicht(self):
        jetzt = time.time()
        _schreibe(self.d, jetzt - 2, 1, 2, 3)
        lasten._hy["ab"] = jetzt - 1
        self.assertIsNone(lasten._hybrid_phasen())
        _schreibe(self.d, jetzt, 4, 5, 6)
        self.assertEqual(lasten._hybrid_phasen(), [4, 5, 6])

    def test_ohne_datei_oder_datenordner(self):
        self.assertIsNone(lasten._hybrid_phasen())
        lasten._hy["daten"] = None
        self.assertIsNone(lasten._hybrid_phasen())

    def test_kein_netzwerkzugriff_im_modul(self):
        quelle = open(lasten.__file__, encoding="utf-8").read()
        self.assertNotIn("HYBRID_ADRESSE", quelle)
        self.assertNotIn("192.0.2.212", quelle)
        self.assertNotIn("create_connection(HYBRID", quelle)


if __name__ == "__main__":
    unittest.main()
