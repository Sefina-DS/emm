"""Die Schreib-Whitelist im Geräteprofil muss exakt die eingebauten Standardwerte ergeben; ohne oder mit kaputter Datei gelten die eingebauten Werte."""
import json
import os
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))
from emm.kern import schreiblimit as sl                       # noqa: E402


class _Suche:
    def __init__(self, ordner):
        self.ordner = ordner

    def __enter__(self):
        self.alt = (list(sl._PROFIL_SUCHE), dict(sl._profil_cache))
        sl._PROFIL_SUCHE[:] = self.ordner
        sl._profil_cache.clear()

    def __exit__(self, *a):
        sl._PROFIL_SUCHE[:] = self.alt[0]
        sl._profil_cache.clear()
        sl._profil_cache.update(self.alt[1])
        return False


class Schreibprofil(unittest.TestCase):
    def setUp(self):
        sl._profil_cache.clear()

    def test_profil_ergibt_genau_die_eingebauten_werte(self):
        for g in sl.GERAETE:
            aus = sl._standard_aus_profil(g)
            self.assertIsNotNone(aus, "Whitelist-Datei für %s nicht gefunden (Suche: %s)" % (g, sl._PROFIL_SUCHE))
            self.assertEqual(aus, sl.STANDARD[g], g)
            self.assertEqual(sl.standard_datei(g), {"version": sl.VERSION, "geraet": g, "hinweis": sl.STANDARD[g]["hinweis"],
                                                    "register": sl.STANDARD[g]["register"]})

    def test_lesende_profile_haben_keinen_schreibabschnitt(self):
        import tomllib
        pfad = os.path.join(HIER, "..", "..", "geraeteschicht", "profile")
        for n in ("solax-x3-hybrid-g4", "solax-x3-hyb-g4-pro", "solax-x3-mic-g2", "chint-dtsu666"):
            with open(os.path.join(pfad, n + ".toml"), "rb") as f:
                self.assertNotIn("schreiben", tomllib.load(f), n)

    def test_ohne_datei_gelten_eingebaute_werte(self):
        with _Suche(["/gibt/es/nicht"]):
            for g in sl.GERAETE:
                self.assertIsNone(sl._standard_aus_profil(g))
                self.assertEqual(sl.standard(g), sl.STANDARD[g])

    def test_kaputte_datei_wird_nicht_benutzt(self):
        schlecht = ['[schreiben]\ngeraet = "pro"\nhinweis = "x"\n',                      # keine Register
                    '[schreiben]\ngeraet = "mic"\nhinweis = "x"\n[[schreiben.register]]\nadresse = "0x1800"\nart = "dauer"\nerlaubt = true\n',   # max_pro_minute fehlt
                    'das ist kein toml [[[', '[schreiben]\ngeraet = "hybrid"\nhinweis = "x"\n[[schreiben.register]]\nadresse = "0x0024"\nart = "egal"\nerlaubt = true\n']
        for g, text in zip(("pro", "mic", "hybrid", "hybrid"), schlecht):
            with tempfile.TemporaryDirectory() as d:
                with open(os.path.join(d, sl.PROFIL_DATEI[g]), "w", encoding="utf-8") as f:
                    f.write(text)
                with _Suche([d]):
                    self.assertIsNone(sl._standard_aus_profil(g), text)
                    self.assertEqual(sl.standard(g), sl.STANDARD[g])

    def test_falsches_geraet_in_der_datei(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, sl.PROFIL_DATEI["pro"]), "w", encoding="utf-8") as f:
                f.write('[schreiben]\ngeraet = "mic"\nhinweis = "x"\n[[schreiben.register]]\nadresse = "0x1800"\nart = "dauer"\nerlaubt = true\nmax_pro_minute = 5\n')
            with _Suche([d]):
                self.assertIsNone(sl._standard_aus_profil("pro"))

    def test_anlegen_und_ergaenze_wie_bisher(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(sorted(sl.anlegen(d)), sorted(sl.GERAETE))
            for g in sl.GERAETE:
                with open(sl._pfad_konfig(d, g), encoding="utf-8") as f:
                    self.assertEqual(json.load(f), sl.standard_datei(g))
            self.assertEqual(sl.ergaenze(d), {})


if __name__ == "__main__":
    unittest.main()
