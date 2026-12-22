"""Nennleistung und Kennung aus den Geräteprofilen (Register wie am 2026-12-06 über die Dongles gelesen)."""
import os
import sys
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))
from emm.kern import geraeteprofil as gp                      # noqa: E402

PROFILE = os.path.join(HIER, "..", "..", "geraeteschicht", "profile")


def _p(name):
    return gp.lade_profil(os.path.join(PROFILE, name + ".toml"))


class Nennleistung(unittest.TestCase):
    def test_hybrid_und_pro_in_watt(self):
        self.assertEqual(gp.dekodiere(_p("solax-x3-hybrid-g4"), 3, 0x00BA, [8000]), {"nennleistung_w": 8000.0})
        self.assertEqual(gp.dekodiere(_p("solax-x3-hyb-g4-pro"), 3, 0x00BA, [15000]), {"nennleistung_w": 15000.0})

    def test_mic_maschinentyp_wie_gelesen(self):
        m = gp.dekodiere(_p("solax-x3-mic-g2"), 3, 0x034E, [0x0103])        # hohes Byte 1 = Safety, niedriges 3 = 5-kW-MIC
        self.assertEqual(m, {"maschinentyp": 3.0, "nennleistung_w": 5000.0})

    def test_mic_tabelle(self):
        p = _p("solax-x3-mic-g2")
        for typ, w in ((1, 3000), (2, 4000), (3, 5000), (4, 6000), (5, 8000), (6, 10000), (7, 12000), (8, 15000), (22, 5000), (23, 6000), (24, 8000), (28, 10000)):
            self.assertEqual(gp.dekodiere(p, 3, 0x034E, [typ])["nennleistung_w"], float(w), typ)

    def test_unbekannter_typ_wird_nicht_geraten(self):
        for typ in (0, 9, 10, 99, 255):                                    # 9 und 10 sind PRO-Typen: kein MIC
            m = gp.dekodiere(_p("solax-x3-mic-g2"), 3, 0x034E, [typ])
            self.assertEqual(m, {"maschinentyp": float(typ)}, typ)

    def test_kennungsbloecke_sind_nur_lesend_und_ohne_felder(self):
        for n, start in (("solax-x3-hybrid-g4", 0), ("solax-x3-hyb-g4-pro", 0), ("solax-x3-mic-g2", 0x300)):
            b = gp.finde_block(_p(n), 3, start)
            self.assertEqual((b["anzahl"], b.get("feld", [])), (21, []))   # die Seriennummer wird nur roh aufgezeichnet, nicht ausgewertet


if __name__ == "__main__":
    unittest.main()
