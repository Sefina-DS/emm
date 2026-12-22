import json
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import netzspannung as ns
from emm.hersteller.solax import rs485quellen as rq


def _zeile(t, ua, ub, uc, uab, ubc, uca):
    fl = [uab, ubc, uca, ua, ub, uc] + [0.0] * 29
    regs = []
    for x in fl:
        regs += list(struct.unpack(">HH", struct.pack(">f", x * 10)))
    return json.dumps({"t": "2026-12-05T12:00:00", "ts": t, "dev": "zaehler", "fc": 4, "addr": 8192, "n": 70, "regs": regs}) + "\n"


class Spannung(unittest.TestCase):
    def test_symmetrisch_ist_null(self):
        self.assertAlmostEqual(ns.unsymmetrie_prozent(400, 400, 400), 0.0, places=3)

    def test_unsymmetrie_wie_in_der_auswertung(self):
        # Spannungen zwischen den Leitern 2026-12-05 18:31: 379 / 387 / 395 V, rund 2,3 %
        self.assertAlmostEqual(ns.unsymmetrie_prozent(379.0, 387.0, 395.0), 2.35, delta=0.1)

    def test_kennzahlen_inkrementell_und_fehlwerte(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "poll"))
            pfad = os.path.join(d, "poll", "zaehler_2026-12-05.jsonl")
            t0 = 1796468400.0
            with open(pfad, "w") as f:
                f.write(_zeile(t0, 224, 214, 232, 379, 387, 395))
                f.write(_zeile(t0 + 1, 222, 200, 230, 380, 385, 394))
                f.write(_zeile(t0 + 2, 5, 5, 5, 5, 5, 5))             # Fehllesung wird verworfen
                f.write('{"t": "x", "ts": 1.0, "addr": 8192, "regs": [1')   # halbe Zeile ohne Zeilenende
            leser = ns.SpannungsLeser(d, "2026-12-05").aktualisieren()
            k = leser.kennzahlen()
            self.assertEqual(k["punkte"], 2)
            self.assertAlmostEqual(k["phasen"][1]["min_v"], 200.0, places=1)
            self.assertAlmostEqual(k["phasen"][1]["max_v"], 214.0, places=1)
            self.assertEqual(k["phasen"][1]["unter_207_v"], 1)
            self.assertAlmostEqual(k["phasen"][0]["mittel_v"], 223.0, places=1)
            with open(pfad, "a") as f:
                f.write("}\n")                                         # macht die halbe Zeile ungültig, nichts bricht
                f.write(_zeile(t0 + 3, 226, 216, 234, 382, 389, 397))
            leser.aktualisieren()
            self.assertEqual(leser.kennzahlen()["punkte"], 3)
            v = leser.verlauf()
            self.assertEqual(len(v[0]), 10)

    def test_ohne_daten(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(ns.SpannungsLeser(d, "2026-12-05").aktualisieren().kennzahlen())


def _staende_zeile(t, werte):
    regs = []
    for x in werte:
        regs += list(struct.unpack(">HH", struct.pack(">f", x)))
    return json.dumps({"t": "2026-12-05T12:00:00", "ts": t, "dev": "zaehler", "fc": 4, "addr": 4126, "n": 12, "regs": regs}) + "\n"


class Staende(unittest.TestCase):
    def test_dekodierung(self):
        regs = []
        for x in (177.712, 54.79, 108.812, 34.167, 197.77, 14916.332):
            regs += list(struct.unpack(">HH", struct.pack(">f", x)))
        w = rq.zaehler_staende(regs)
        self.assertAlmostEqual(w["bezug_gesamt_kwh"], 177.712, places=2)
        self.assertEqual(len(w["bezug_phase_kwh"]), 3)
        self.assertAlmostEqual(w["einspeisung_gesamt_kwh"], 14916.33, places=1)

    def test_unsinn_und_kurz(self):
        self.assertIsNone(rq.zaehler_staende([0] * 6))
        self.assertIsNone(rq.zaehler_staende(list(struct.unpack(">HH", struct.pack(">f", -5.0))) + [0] * 10))

    def test_tagesunterschied(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "poll"))
            with open(os.path.join(d, "poll", "zaehler_2026-12-05.jsonl"), "w") as f:
                f.write(_staende_zeile(1000.0, [100.0, 10.0, 20.0, 30.0, 60.0, 500.0]))
                f.write(_staende_zeile(2000.0, [101.5, 10.5, 21.0, 30.5, 62.0, 500.25]))
            st = ns.SpannungsLeser(d, "2026-12-05").aktualisieren().zaehlerstaende()
            self.assertEqual(st["bezug_kwh"], 1.5)
            self.assertEqual(st["einspeisung_kwh"], 0.25)
            self.assertEqual(st["bezug_phase_kwh"], [0.5, 1.0, 0.5])


if __name__ == "__main__":
    unittest.main()
