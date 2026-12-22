"""Der Abfrager darf aus dem Zähler-Profil genau dieselben Anfragen bilden wie aus dem eingebauten Satz (und nur lesende)."""
import os, sys, tempfile, unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
import rs485_poller as rp                                          # noqa: E402

PROFIL = os.environ.get("ZAEHLER_PROFIL", os.path.join(HIER, "..", "geraeteschicht", "profile", "chint-dtsu666.toml"))
PRO_PROFIL = os.environ.get("PRO_PROFIL", os.path.join(HIER, "..", "geraeteschicht", "profile", "solax-x3-hyb-g4-pro.toml"))
MIC_PROFIL = os.environ.get("MIC_PROFIL", os.path.join(HIER, "..", "geraeteschicht", "profile", "solax-x3-mic-g2.toml"))
HYBRID_PROFIL = os.environ.get("HYBRID_PROFIL", os.path.join(HIER, "..", "geraeteschicht", "profile", "solax-x3-hybrid-g4.toml"))


class PollerProfil(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(PROFIL), "Profil nicht vorhanden")
    def test_gleiche_anfragen_wie_der_eingebaute_satz(self):
        aus_profil = rp.saetze_aus_profil(PROFIL)
        self.assertEqual(aus_profil, rp.SAETZE["zaehler"])
        for (fc, adr, n), (fc2, adr2, n2) in zip(aus_profil, rp.SAETZE["zaehler"]):
            self.assertEqual(rp.anfrage(1, fc, adr, n), rp.anfrage(1, fc2, adr2, n2))      # Telegramm Byte für Byte gleich

    @unittest.skipUnless(os.path.exists(PRO_PROFIL), "PRO-Profil nicht vorhanden")
    def test_pro_gleiche_anfragen_wie_der_eingebaute_satz(self):
        aus_profil = rp.saetze_aus_profil(PRO_PROFIL)
        self.assertEqual(aus_profil, rp.SAETZE["pro"])                       # gleiche Blöcke in gleicher Reihenfolge
        for (fc, adr, n), (fc2, adr2, n2) in zip(aus_profil, rp.SAETZE["pro"]):
            self.assertEqual(rp.anfrage(1, fc, adr, n), rp.anfrage(1, fc2, adr2, n2))

    @unittest.skipUnless(os.path.exists(MIC_PROFIL), "MIC-Profil nicht vorhanden")
    def test_mic_gleiche_anfragen_wie_der_eingebaute_satz(self):
        aus_profil = rp.saetze_aus_profil(MIC_PROFIL)
        self.assertEqual(aus_profil, rp.SAETZE["mic"])
        for (fc, adr, n), (fc2, adr2, n2) in zip(aus_profil, rp.SAETZE["mic"]):
            self.assertEqual(rp.anfrage(1, fc, adr, n), rp.anfrage(1, fc2, adr2, n2))

    @unittest.skipUnless(os.path.exists(HYBRID_PROFIL), "Hybrid-Profil nicht vorhanden")
    def test_hybrid_gleiche_anfragen_wie_der_eingebaute_satz(self):
        aus_profil = rp.saetze_aus_profil(HYBRID_PROFIL)
        self.assertEqual(aus_profil, rp.SAETZE["hybrid"])
        for (fc, adr, n), (fc2, adr2, n2) in zip(aus_profil, rp.SAETZE["hybrid"]):
            self.assertEqual(rp.anfrage(1, fc, adr, n), rp.anfrage(1, fc2, adr2, n2))

    def test_einstellungsbloecke_haben_intervall_60s_und_stehen_im_eingebauten_satz(self):
        for profil, satz in ((HYBRID_PROFIL, "hybrid"), (PRO_PROFIL, "pro")):
            iv = rp.intervalle_aus_profil(profil)
            self.assertEqual(sorted(iv), sorted(rp.EINSTELLUNGS_BLOECKE))
            self.assertTrue(all(v == 60.0 for v in iv.values()))
            for b in rp.EINSTELLUNGS_BLOECKE:
                self.assertIn(b, rp.SAETZE[satz])
        self.assertEqual(rp.intervalle_aus_profil(MIC_PROFIL), {})

    def _profil(self, text):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, True))
        pfad = os.path.join(d, "p.toml")
        open(pfad, "w", encoding="utf-8").write(text)
        return pfad

    def test_schreibende_fc_wird_abgelehnt(self):
        with self.assertRaises(ValueError):
            rp.saetze_aus_profil(self._profil('[profil]\nnur_fc = [3, 4, 16]\n[[block]]\nfc = 16\nstart = 0\nanzahl = 6\n'))
        with self.assertRaises(ValueError):                 # Block mit FC, die das Profil selbst nicht erlaubt
            rp.saetze_aus_profil(self._profil('[profil]\nnur_fc = [4]\n[[block]]\nfc = 3\nstart = 0\nanzahl = 1\n'))

    def test_schreiben_abschnitt_und_leeres_profil_werden_abgelehnt(self):
        with self.assertRaises(ValueError):
            rp.saetze_aus_profil(self._profil('[profil]\nnur_fc = [4]\n[schreiben]\nx = 1\n[[block]]\nfc = 4\nstart = 0\nanzahl = 1\n'))
        with self.assertRaises(ValueError):
            rp.saetze_aus_profil(self._profil('[profil]\nnur_fc = [4]\n'))


if __name__ == "__main__":
    unittest.main()
