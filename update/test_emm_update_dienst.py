"""Der Dienst emm-update: Anforderungen, Quelle, Automatik, Sperren (Release-Plan R1.8). Mit Attrappen, kein System wird verändert."""
import os
import shutil
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
import emm_update as eu                                              # noqa: E402
import emm_update_dienst as ed                                       # noqa: E402
from emm.betrieb import aktualisierung as akt                        # noqa: E402

T0 = 1_800_000_000.0                                                 # 2027-01-15 08:00 UTC; die Fenstertests setzen eigene Zeiten


class Basis(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)
        self.z = os.path.join(self.w, "z")
        os.makedirs(os.path.join(self.z, "bereit"))
        self.ep = os.path.join(self.w, "aktualisierung.json")
        self.pfade = eu.Pfade(os.path.join(self.w, "sys"))
        os.makedirs(os.path.join(self.pfade.opt, "emm"))
        with open(os.path.join(self.pfade.opt, "emm", "VERSION"), "w") as f:
            f.write("0.1.0\n")
        self.aufrufe = []
        self.zeit = [T0]
        self.sperre_text = [None]

    def archiv(self, v, summe=True):
        pfad = os.path.join(self.z, "bereit", "emm-%s.tar.gz" % v)
        with open(pfad, "wb") as f:
            f.write(b"x")
        if summe:
            with open(pfad + ".sha256", "w") as f:
                f.write("abc123  emm-%s.tar.gz\n" % v)
        return pfad

    def dienst(self):
        def einspielen(archiv, **kw):
            self.aufrufe.append(("einspielen", os.path.basename(archiv), kw.get("summe")))
            r = {"ergebnis": "ok", "nach": "x", "zeit": "z"}
            r.update(self.einspielen_antwort if hasattr(self, "einspielen_antwort") else {})
            return r

        def zurueck(p, sc, ausgabe=None, **kw):
            self.aufrufe.append(("zurueck",))
            return os.path.join(p.releases, "20261219-0.0.9")
        return ed.Dienst(self.z, self.ep, pfade=self.pfade, sc=object(), jetzt=lambda: self.zeit[0], einspielen=einspielen, zurueckrollen=zurueck,
                         sperre=lambda: self.sperre_text[0])

    def anfordern(self, art, e=None):
        akt._schreibe(akt._pfade(self.z)["dienst"], {"ts": self.zeit[0]})
        akt.anfordern(art, e or akt.lade(self.ep), self.z, jetzt=self.zeit[0])


class Quellen(Basis):
    def test_neueste_erlaubte_version(self):
        for v in ("0.1.0", "0.2.0", "0.3.0-beta.1", "0.3.0-dev", "kaputt"):
            self.archiv(v)
        q = ed.Quelle(os.path.join(self.z, "bereit"))
        self.assertEqual(q.pruefen("stable")["version"], "0.2.0")
        self.assertEqual(q.pruefen("beta")["version"], "0.3.0-beta.1")
        self.assertEqual(q.pruefen("beta")["summe"], "abc123")
        self.assertIsNone(ed.Quelle(os.path.join(self.w, "leer")).pruefen("stable"))


class Anforderungen(Basis):
    def test_pruefen_schreibt_verfuegbar_und_loescht_es_wieder(self):
        self.archiv("0.2.0")
        d = self.dienst()
        self.anfordern("pruefen")
        d.durchlauf()
        v = akt._lies(akt._pfade(self.z)["verfuegbar"], None)
        self.assertEqual((v["version"], v["kanal"]), ("0.2.0", "stable"))
        os.remove(os.path.join(self.z, "bereit", "emm-0.2.0.tar.gz"))
        self.anfordern("pruefen")
        d.durchlauf()
        self.assertIsNone(akt._lies(akt._pfade(self.z)["verfuegbar"], None))
        self.assertTrue(akt.zustand(self.z, T0)["dienst_lebt"])

    def test_einspielen_ruft_updater_mit_pruefsumme_und_raeumt_auf(self):
        self.archiv("0.2.0")
        d = self.dienst()
        self.anfordern("pruefen")
        d.durchlauf()
        self.anfordern("einspielen")
        d.durchlauf()
        self.assertEqual(self.aufrufe, [("einspielen", "emm-0.2.0.tar.gz", "abc123")])
        self.assertIsNone(akt._lies(akt._pfade(self.z)["verfuegbar"], None))              # nach Erfolg nicht mehr „verfügbar“
        self.assertIsNone(akt._lies(akt._pfade(self.z)["lauf"], None))

    def test_fehlschlag_laesst_verfuegbar_stehen(self):
        self.archiv("0.2.0")
        d = self.dienst()
        self.einspielen_antwort = {"ergebnis": "zurueckgerollt"}
        self.anfordern("pruefen")
        d.durchlauf()
        self.anfordern("einspielen")
        d.durchlauf()
        self.assertIsNotNone(akt._lies(akt._pfade(self.z)["verfuegbar"], None))

    def test_sperre_verhindert_einspielen_und_zurueckrollen(self):
        self.archiv("0.2.0")
        d = self.dienst()
        self.anfordern("pruefen")
        d.durchlauf()
        self.sperre_text[0] = "Eine Lastanalyse läuft"
        self.anfordern("einspielen")
        d.durchlauf()
        self.anfordern("zurueckrollen")
        d.durchlauf()
        self.assertEqual(self.aufrufe, [])
        st = akt._lies(akt._pfade(self.z)["status"], None)
        self.assertEqual(st["ergebnis"], "abgelehnt")
        self.assertIn("Gesperrt", st["fehler"])

    def test_veraltete_anforderung_wird_abgelehnt(self):
        self.archiv("0.2.0")
        d = self.dienst()
        self.anfordern("pruefen")
        d.durchlauf()
        self.anfordern("einspielen")
        self.archiv("0.3.0")
        self.anfordern("pruefen") if False else None
        akt._schreibe(akt._pfade(self.z)["verfuegbar"], {"version": "0.3.0", "archiv": self.archiv("0.3.0")})
        d.durchlauf()
        self.assertEqual(self.aufrufe, [])

    def test_zurueckrollen_schreibt_status(self):
        d = self.dienst()
        self.anfordern("zurueckrollen")
        d.durchlauf()
        self.assertEqual(self.aufrufe, [("zurueck",)])
        st = akt._lies(akt._pfade(self.z)["status"], None)
        self.assertEqual((st["ergebnis"], st["art"]), ("ok", "zurueckrollen"))

    def test_selbst_neu_beendet_die_schleife(self):
        self.archiv("0.2.0")
        d = self.dienst()
        self.einspielen_antwort = {"selbst_neu": True}
        self.anfordern("pruefen")
        d.durchlauf()
        self.anfordern("einspielen")
        d.durchlauf()
        self.assertTrue(d.beenden)


class Automatik(Basis):
    def setUp(self):
        super().setUp()
        import time
        self.nachts = time.mktime((2026, 12, 19, 3, 30, 0, 0, 0, -1))
        self.tags = time.mktime((2026, 12, 19, 12, 0, 0, 0, 0, -1))

    def test_modus_melden_spielt_nie_ein(self):
        self.archiv("0.2.0")
        self.zeit[0] = self.nachts
        d = self.dienst()
        d.durchlauf()
        self.assertEqual(self.aufrufe, [])
        self.assertIsNotNone(akt._lies(akt._pfade(self.z)["verfuegbar"], None))           # gefunden wird trotzdem

    def test_modus_aus_prueft_nicht(self):
        self.archiv("0.2.0")
        akt.speichern({"modus": "aus"}, self.ep)
        self.zeit[0] = self.nachts
        d = self.dienst()
        d.durchlauf()
        self.assertIsNone(akt._lies(akt._pfade(self.z)["verfuegbar"], None))

    def test_auto_nur_im_fenster_und_ohne_sperre(self):
        self.archiv("0.2.0")
        akt.speichern({"modus": "auto_stable"}, self.ep)
        d = self.dienst()
        self.zeit[0] = self.tags
        d.durchlauf()
        self.assertEqual(self.aufrufe, [])                                                # außerhalb des Fensters
        self.zeit[0] = self.nachts
        self.sperre_text[0] = "Lastanalyse"
        d.durchlauf()
        self.assertEqual(self.aufrufe, [])
        self.sperre_text[0] = None
        d.durchlauf()
        self.assertEqual(len(self.aufrufe), 1)

    def test_auto_stable_nimmt_kein_beta(self):
        self.archiv("0.2.0-beta.1")
        akt.speichern({"modus": "auto_stable"}, self.ep)
        self.zeit[0] = self.nachts
        self.dienst().durchlauf()
        self.assertEqual(self.aufrufe, [])
        akt.speichern({"modus": "auto_beta"}, self.ep)
        d = self.dienst()
        d.durchlauf()
        self.assertEqual(len(self.aufrufe), 1)

    def test_nicht_neuere_version_wird_nicht_eingespielt(self):
        self.archiv("0.1.0")
        akt.speichern({"modus": "auto_stable"}, self.ep)
        self.zeit[0] = self.nachts
        self.dienst().durchlauf()
        self.assertEqual(self.aufrufe, [])


class Sperrdateien(Basis):
    def test_frische_sperre_zaehlt_alte_nicht(self):
        d = os.path.join(self.w, "sperre")
        akt._schreibe(os.path.join(d, "analyse.json"), {"grund": "Lastanalyse", "ts": T0 - 10})
        self.assertEqual(ed.sperrgrund(d, T0), "Lastanalyse")
        self.assertIsNone(ed.sperrgrund(d, T0 + 1000))
        self.assertIsNone(ed.sperrgrund(os.path.join(self.w, "nichts"), T0))


class ZugaengeOrdner(unittest.TestCase):
    def test_wird_angelegt_wenn_der_datenordner_da_ist(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(ed.zugaenge_ordner(d, "gibt-es-nicht"))
            self.assertTrue(os.path.isdir(os.path.join(d, "zugaenge")))
            self.assertFalse(ed.zugaenge_ordner(os.path.join(d, "fehlt")))


if __name__ == "__main__":
    unittest.main()
