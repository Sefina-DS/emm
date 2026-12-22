"""Tests der Folger-Regelung gegen das Anlagenmodell (Simulation, es wird nichts gesendet)."""
import dataclasses
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import konfig, sim                      # noqa: E402
from emm.kern.regler import Regler                    # noqa: E402
from emm.kern.rollen import Zustand                   # noqa: E402


def lauf(anlage, regler, von, bis, takt=5.0, vor=None):
    t = von
    verlauf = []
    while t <= bis:
        if vor:
            vor(t)
        while anlage.t < t:
            anlage.schritt()
        regler.takt(t)
        verlauf.append((t, anlage.einspeisung))
        t += takt
    return verlauf


def aufbau(**kw):
    cfg = dataclasses.replace(konfig.standard_konfig(), start_stabilitaet_s=0)
    g = sim.referenzanlage(cfg)
    a = sim.Anlage(g, **kw)
    return cfg, g, a, Regler(cfg, g, melder=lambda t: None)


class Folgerregelung(unittest.TestCase):
    def test_unter_der_grenze_wird_nichts_begrenzt(self):
        cfg, g, a, r = aufbau(pv_pro=12000, pv_mic=4000, last=1000)
        lauf(a, r, 0, 300)
        self.assertIsNone(g["pro"].vorgabe)
        self.assertIsNone(g["mic"].vorgabe)
        self.assertEqual(r.regelung.cap, {})

    def test_ueber_der_grenze_wird_begrenzt_und_haelt_sie(self):
        cfg, g, a, r = aufbau(pv_pro=15000, pv_mic=5000, last=0)       # 20 kW Erzeugung, nichts verbraucht, Akku voll
        v = lauf(a, r, 0, 400)
        spaet = [e for t, e in v if t >= 60]
        self.assertLessEqual(max(spaet), cfg.einspeise_grenze_w)
        self.assertGreater(min(spaet), cfg.einspeise_grenze_w - cfg.einspeise_puffer_w - 2500)   # nicht unnötig weit abgeregelt
        self.assertIsNotNone(g["mic"].vorgabe)                           # PRO ist über 5 kW nicht begrenzbar, MIC nimmt zurück

    def test_pro_wird_begrenzt_wenn_ausdrueckbar(self):
        cfg, g, a, r = aufbau(pv_pro=5500, pv_mic=0, last=0)
        cfg2 = dataclasses.replace(cfg, einspeise_grenze_w=3000, einspeise_puffer_w=200)
        r2 = Regler(cfg2, g, melder=lambda t: None)
        v = lauf(a, r2, 0, 400)
        self.assertIsNotNone(g["pro"].vorgabe)
        self.assertLessEqual(g["pro"].vorgabe, 0)
        self.assertLessEqual(max(e for t, e in v if t >= 80), 3000)

    def test_freigabe_wenn_last_steigt(self):
        cfg, g, a, r = aufbau(pv_pro=15000, pv_mic=5000, last=0)
        lauf(a, r, 0, 200)
        self.assertTrue(r.regelung.cap)
        a.last = 6000
        lauf(a, r, 205, 600)
        self.assertEqual(r.regelung.cap, {})                             # wieder frei
        self.assertIsNone(g["mic"].vorgabe)

    def test_akku_nimmt_ueberschuss_dann_keine_begrenzung(self):
        cfg, g, a, r = aufbau(pv_pro=15000, pv_mic=5000, last=0, hybrid_aufnahme_w=3000)
        lauf(a, r, 0, 300)
        self.assertEqual(r.regelung.cap, {})

    def test_notzustand_setzt_regelung_zurueck(self):
        cfg, g, a, r = aufbau(pv_pro=15000, pv_mic=5000, last=0)
        lauf(a, r, 0, 100)
        self.assertTrue(r.regelung.cap)
        g["hybrid"].erreichbar = False
        lauf(a, r, 105, 200)
        self.assertEqual(r.manager.zustand, Zustand.NOTZUSTAND)
        self.assertEqual(r.regelung.cap, {})

    def test_keine_schwingung(self):
        cfg, g, a, r = aufbau(pv_pro=15000, pv_mic=5000, last=0)
        lauf(a, r, 0, 300)
        n = len(g["mic"].log)
        lauf(a, r, 305, 700)
        self.assertLessEqual(len(g["mic"].log) - n, 3)                  # eingeschwungen, kaum noch Eingriffe


if __name__ == "__main__":
    unittest.main()
