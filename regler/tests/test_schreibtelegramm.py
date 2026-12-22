"""Die Regeltelegramme aus dem Geräteprofil müssen Byte für Byte die festen Telegramme ergeben (und dieselben Eingaben ablehnen)."""
import os
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))
from emm.hersteller.solax import telegramme      # noqa: E402
from emm.kern import schreiblimit, schreibtelegramm


def _gleich(test, profil_fn, fest_fn, *args, **kw):
    try:
        soll = fest_fn(*args, **kw)
    except ValueError:
        with test.assertRaises(ValueError, msg=str((args, kw))):
            profil_fn(*args, **kw)
        return
    test.assertEqual(profil_fn(*args, **kw), soll, str((args, kw)))


class Schreibtelegramm(unittest.TestCase):
    def setUp(self):
        schreiblimit._profil_cache.clear()

    def test_beschreibungen_gefunden(self):
        for g in schreiblimit.GERAETE:
            self.assertIsNotNone(telegramme._profil_telegramm(g), "Telegrammbeschreibung für %s nicht gefunden" % g)

    def test_hybrid_und_pro_ganzer_bereich(self):
        for adr in (0, 1, 2, 247):
            for p in range(-6000, 6001):
                for an in (True, False):
                    _gleich(self, telegramme.hybrid_telegramm, telegramme._hybrid_telegramm_fest, adr, p, an)
                    if abs(p) < 5200 or p in (30, 5999):
                        _gleich(self, telegramme.pro_telegramm, telegramme._pro_telegramm_fest, adr, p, an)

    def test_mic_ganzer_bereich(self):
        for adr in (0, 1, 247):
            for i in range(-50, 1100):
                _gleich(self, telegramme.mic_telegramm, telegramme._mic_telegramm_fest, adr, i / 10.0)
            for pct in (0, 100, 100.0, 99.9996, 0.0004, 100.0004, 100.0005, -0.0001, "12.5", 33, True):
                _gleich(self, telegramme.mic_telegramm, telegramme._mic_telegramm_fest, adr, pct)

    def test_grenzen_wie_bisher(self):
        for f, p in ((telegramme.hybrid_telegramm, 2001), (telegramme.hybrid_telegramm, -2001), (telegramme.pro_telegramm, -5001), (telegramme.pro_telegramm, 1),
                     (telegramme.pro_telegramm, 31), (telegramme.mic_telegramm, 101), (telegramme.mic_telegramm, -1)):
            with self.assertRaises(ValueError, msg=str(p)):
                f(1, p)
        telegramme.pro_telegramm(1, 30)
        telegramme.pro_telegramm(1, -5000)
        telegramme.hybrid_telegramm(1, 2000)

    def test_nur_fc16_und_vorlage_geprueft(self):
        gut = {"name": "x", "fc": 16, "start": 1, "vorlage": ["an", "wert_lw"], "bereiche": [[0, 1]]}
        schreibtelegramm.pruefe(gut)
        for aend in ({"fc": 6}, {"fc": 5}, {"start": 70000}, {"vorlage": []}, {"vorlage": ["an"]}, {"vorlage": ["an", "wert_lw", "boese"]},
                     {"vorlage": ["wert_lw", 70000]}, {"bereiche": []}, {"bereiche": [[5, 1]]}, {"wert_faktor": 0}, {"name": 5}):
            t = dict(gut, **aend)
            with self.assertRaises(ValueError, msg=str(aend)):
                schreibtelegramm.pruefe(t)

    def test_rueckfall_ohne_und_mit_kaputter_datei(self):
        alt = (list(schreiblimit._PROFIL_SUCHE), dict(schreiblimit._profil_cache))
        try:
            schreiblimit._PROFIL_SUCHE[:] = ["/gibt/es/nicht"]
            schreiblimit._profil_cache.clear()
            self.assertEqual(telegramme.hybrid_telegramm(1, -300), telegramme._hybrid_telegramm_fest(1, -300))
            self.assertEqual(telegramme.mic_telegramm(1, 55), telegramme._mic_telegramm_fest(1, 55))
            with tempfile.TemporaryDirectory() as d:
                with open(os.path.join(d, schreiblimit.PROFIL_DATEI["pro"]), "w", encoding="utf-8") as f:
                    f.write('[schreiben]\ngeraet = "pro"\nhinweis = "x"\n[[schreiben.telegramm]]\nname = "fernsteuerung"\nfc = 6\nstart = 124\n'
                            'vorlage = ["an", "wert_lw"]\nbereiche = [[-5000, 5000]]\n')
                schreiblimit._PROFIL_SUCHE[:] = [d]
                schreiblimit._profil_cache.clear()
                self.assertEqual(telegramme.pro_telegramm(1, -777), telegramme._pro_telegramm_fest(1, -777))     # FC6 in der Beschreibung: verworfen
                with self.assertRaises(ValueError):
                    telegramme.pro_telegramm(1, 1000)                                                       # die festen Grenzen gelten weiter
        finally:
            schreiblimit._PROFIL_SUCHE[:] = alt[0]
            schreiblimit._profil_cache.clear()
            schreiblimit._profil_cache.update(alt[1])

    def test_telegramm_passt_zur_whitelist(self):
        """Das Startregister jedes Telegramms steht als erlaubtes Register in der Whitelist derselben Datei."""
        for g in schreiblimit.GERAETE:
            ab = schreiblimit.schreibabschnitt(g)
            erlaubt = {schreiblimit._adr(r["adresse"]) for r in ab["register"] if r["erlaubt"]}
            for t in ab["telegramm"]:
                self.assertIn(t["start"], erlaubt, "%s %s" % (g, t["name"]))
            self.assertIn(schreiblimit._adr(ab["uhr"]["limit_schluessel"]), erlaubt)
            self.assertIn(schreiblimit._adr(ab["entsperren"]["limit_schluessel"]), erlaubt)


if __name__ == "__main__":
    unittest.main()
