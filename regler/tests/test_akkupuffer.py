"""Akkupuffer (Schattenrechnung): Platz für die Mittagsspitze."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import akkupuffer as ap                           # noqa: E402


def tag(spitze_w, morgen_w=3000.0):
    """Viertelstunden ab 7 Uhr: 4 h Morgen, 3 h Spitze, 3 h Nachmittag."""
    leistung = [morgen_w] * 16 + [spitze_w] * 12 + [3000.0] * 12
    return [(7 + i / 4.0, 900.0, w) for i, w in enumerate(leistung)]


CFG = ap.Konfig(kapazitaet_kwh=22.0, einspeise_grenze_w=20000.0, entladen_erlaubt=True)


class Puffer(unittest.TestCase):
    def test_wintertag_wird_nicht_angeruehrt(self):
        e = ap.plane(tag(5000.0), 76, 400, CFG)
        self.assertEqual((e["zustand"], e["akku_w"], e["ohne_kwh"]), ("frei", None, 0.0))

    def test_voller_akku_wird_vor_der_spitze_entladen_und_bringt_gewinn(self):
        e = ap.plane(tag(28000.0), 90, 400, CFG)
        self.assertEqual(e["zustand"], "entladen")
        self.assertLess(e["akku_w"], 0)
        self.assertGreater(e["fehlt_kwh"], 5)
        self.assertLess(e["mit_kwh"], e["ohne_kwh"] - 5)

    def test_nie_unter_die_reserve(self):
        z, w, _ = ap.entscheide(tag(28000.0), 30, 400, CFG)
        self.assertNotEqual(z, "entladen")

    def test_entladen_haelt_die_grenze(self):
        z, w, _ = ap.entscheide(tag(30000.0, morgen_w=18000.0), 100, 400, CFG)
        self.assertEqual(z, "entladen")
        self.assertLessEqual(18000 - 400 - w, 20000 - CFG.puffer_w)

    def test_platz_reicht_aber_wuerde_vorher_voll(self):
        z, w, _ = ap.entscheide(tag(26000.0, morgen_w=6000.0), 40, 400, CFG)
        self.assertEqual((z, w), ("halten", 0))

    def test_in_der_spitze_nur_den_teil_ueber_der_grenze(self):
        z, w, _ = ap.entscheide(tag(24000.0)[16:], 40, 400, CFG)
        self.assertEqual((z, w), ("laden", 24000 - 400 - 19000))

    def test_ohne_freigabe_wird_nie_entladen(self):
        cfg = ap.Konfig(kapazitaet_kwh=22.0, einspeise_grenze_w=20000.0)
        e = ap.plane(tag(28000.0), 90, 400, cfg)
        self.assertNotEqual(e["zustand"], "entladen")
        self.assertIn("nicht erlaubt", e["text"])
        self.assertGreater(e["mit_kwh"], ap.plane(tag(28000.0), 90, 400, CFG)["mit_kwh"])

    def test_eigene_reserve_gilt(self):
        cfg = ap.Konfig(kapazitaet_kwh=22.0, einspeise_grenze_w=20000.0, entladen_erlaubt=True, reserve_soc=80)
        self.assertNotEqual(ap.entscheide(tag(28000.0), 80, 400, cfg)[0], "entladen")
        self.assertEqual(ap.entscheide(tag(28000.0), 90, 400, cfg)[0], "entladen")

    def test_regeln_speichern_und_lesen(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(ap.lade(d), {"entladen_erlaubt": False, "reserve_soc": 30})
            ap.speichern(d, True, "40")
            self.assertEqual(ap.lade(d), {"entladen_erlaubt": True, "reserve_soc": 40})
            for erlaubt, reserve in ((True, 5), (True, 95), (True, ""), (True, 30.5), ("ja", 30), (True, None)):
                with self.assertRaises(ValueError):
                    ap.speichern(d, erlaubt, reserve)
            self.assertEqual(ap.lade(d)["reserve_soc"], 40)
            with open(os.path.join(d, "konfig", ap.DATEI), "w", encoding="utf-8") as f:
                f.write("kaputt")
            self.assertFalse(ap.lade(d)["entladen_erlaubt"])

    def test_ohne_prognose(self):
        self.assertFalse(ap.rechne(None, 1.0, 0, 50, 400, 100)["gerechnet"])


if __name__ == "__main__":
    unittest.main()
