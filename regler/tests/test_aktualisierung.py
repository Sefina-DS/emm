"""Aktualisierung: Einstellungen, Zeitfenster, Hinweis für die Leiste, Anforderungen (Release-Plan R1.8)."""
import json
import os
import re
import shutil
import tempfile
import unittest

from emm.betrieb import aktualisierung as akt
from emm import version
from emm.oberflaeche import gui

T0 = 1_800_000_000.0


class Basis(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)
        self.z = os.path.join(self.w, "z")
        self.ep = os.path.join(self.w, "aktualisierung.json")
        self.p = akt._pfade(self.z)

    def schreibe(self, name, d):
        akt._schreibe(self.p[name], d)

    def lebt(self, t=T0):
        self.schreibe("dienst", {"ts": t})


class Einstellungen(Basis):
    def test_vorgabe_ist_nur_melden(self):
        self.assertEqual(akt.lade(self.ep), {"modus": "melden", "kanal": "stable", "fenster_von": "03:00", "fenster_bis": "05:00"})

    def test_alter_pfad_wird_gelesen_solange_der_neue_fehlt(self):
        neu, alt = os.path.join(self.w, "neu.json"), os.path.join(self.w, "alt.json")
        akt._schreibe(alt, {"kanal": "beta"})
        vorher = (akt.PFAD, akt.PFAD_ALT)
        akt.PFAD, akt.PFAD_ALT = neu, alt
        self.addCleanup(lambda: setattr(akt, "PFAD", vorher[0]) or setattr(akt, "PFAD_ALT", vorher[1]))
        self.assertEqual(akt.lade()["kanal"], "beta")                          # nur der alte Pfad vorhanden
        akt._schreibe(neu, {"kanal": "stable"})
        self.assertEqual(akt.lade()["kanal"], "stable")                        # der neue gilt, sobald er existiert

    def test_speichern_teilweise_und_ungueltig(self):
        e, f = akt.speichern({"modus": "auto_beta", "fenster_von": "22:30"}, self.ep)
        self.assertEqual((f, e["modus"], e["fenster_von"], e["kanal"]), ([], "auto_beta", "22:30", "stable"))
        self.assertEqual(akt.lade(self.ep)["modus"], "auto_beta")
        for schlecht in ({"modus": "immer"}, {"kanal": "dev"}, {"fenster_bis": "25:00"}, {"fenster_von": "3:00"}, {"unbekannt": 1}, {"modus": None}):
            e2, f2 = akt.speichern(schlecht, self.ep)
            self.assertTrue(f2, schlecht)
            self.assertEqual(akt.lade(self.ep)["modus"], "auto_beta")                    # nichts überschrieben
        self.assertTrue(akt.speichern("x", self.ep)[1])

    def test_kaputte_datei_gibt_vorgabe(self):
        with open(self.ep, "w") as f:
            f.write('{"modus": "kaputt", "kanal": "beta"}')
        e = akt.lade(self.ep)
        self.assertEqual((e["modus"], e["kanal"]), ("melden", "beta"))

    def test_kanal_wirksam(self):
        e = akt.lade(self.ep)
        for modus, kanal, soll in (("aus", "beta", None), ("melden", "beta", "beta"), ("melden", "stable", "stable"), ("auto_stable", "beta", "stable"), ("auto_beta", "stable", "beta")):
            self.assertEqual(akt.kanal_wirksam(dict(e, modus=modus, kanal=kanal)), soll)

    def test_zeitfenster(self):
        import time
        def um(h, m):
            return time.mktime((2026, 12, 19, h, m, 0, 0, 0, -1))
        e = {"fenster_von": "03:00", "fenster_bis": "05:00"}
        self.assertTrue(akt.im_fenster(e, um(3, 0)) and akt.im_fenster(e, um(4, 59)))
        self.assertFalse(akt.im_fenster(e, um(2, 59)) or akt.im_fenster(e, um(5, 0)))
        n = {"fenster_von": "22:00", "fenster_bis": "02:00"}                         # über Mitternacht
        self.assertTrue(akt.im_fenster(n, um(23, 0)) and akt.im_fenster(n, um(1, 0)))
        self.assertFalse(akt.im_fenster(n, um(12, 0)))
        self.assertTrue(akt.im_fenster({"fenster_von": "00:00", "fenster_bis": "00:00"}, um(12, 0)))


class Hinweis(Basis):
    def h(self, e=None, aktuell="0.1.0", t=T0):
        e = dict(akt.lade(self.ep), **(e or {}))
        return akt.hinweis(e, akt.zustand(self.z, t), aktuell, t)

    def test_nichts_los(self):
        self.assertIsNone(self.h())

    def test_neue_version_wird_gemeldet(self):
        self.schreibe("verfuegbar", {"version": "0.2.0"})
        h = self.h()
        self.assertEqual((h["stufe"], h["version"]), ("info", "0.2.0"))
        self.assertIn("einspielen", h["aktionen"])
        self.assertIn("0.2.0", h["text"])

    def test_kanal_und_modus(self):
        self.schreibe("verfuegbar", {"version": "0.2.0-beta.1"})
        self.assertIsNone(self.h({"kanal": "stable"}))                                # Beta auf Stable-Kanal: nichts
        self.assertIsNotNone(self.h({"kanal": "beta"}))
        self.assertIsNone(self.h({"modus": "aus", "kanal": "beta"}))
        self.assertIsNone(self.h({"modus": "auto_stable"}))                           # auto_stable nimmt kein Beta
        self.assertIn("automatisch", self.h({"modus": "auto_beta"})["text"])
        self.schreibe("verfuegbar", {"version": "0.1.0"})
        self.assertIsNone(self.h())                                                   # nicht neuer
        self.schreibe("verfuegbar", {"version": "kaputt"})
        self.assertIsNone(self.h())

    def test_erinnern(self):
        self.schreibe("verfuegbar", {"version": "0.2.0"})
        self.lebt()
        akt.erinnern(24, self.z, T0)
        self.assertIsNone(self.h(t=T0 + 3600))
        self.assertIsNotNone(self.h(t=T0 + 25 * 3600))
        self.schreibe("verfuegbar", {"version": "0.3.0"})                             # eine noch neuere Version meldet sich sofort wieder
        self.assertIsNotNone(self.h(t=T0 + 3600))
        with self.assertRaises(akt.AktualisierungFehler):
            akt.erinnern(5, self.z, T0)

    def test_lauf_und_fehler_haben_vorrang(self):
        self.schreibe("verfuegbar", {"version": "0.2.0"})
        self.schreibe("status", {"zeit": "20261219-030000", "ergebnis": "zurueckgerollt", "nach": "0.2.0"})
        h = self.h()
        self.assertEqual(h["stufe"], "fehler")
        self.assertIn("alte Stand", h["text"])
        self.schreibe("lauf", {"laeuft": True, "seit": T0, "ts": T0})
        self.assertEqual(self.h()["stufe"], "info")
        self.assertEqual(self.h()["aktionen"], [])
        self.schreibe("lauf", {"laeuft": True, "seit": T0 - 7200, "ts": T0 - 7200})   # alter Lauf (Dienst gestorben): kein Dauerhinweis
        self.assertEqual(self.h()["stufe"], "fehler")

    def test_quittieren_blendet_fehler_aus(self):
        self.schreibe("status", {"zeit": "20261219-030000", "ergebnis": "rueckweg_fehlgeschlagen", "nach": "0.2.0"})
        self.assertIn("Rückweg ebenfalls", self.h()["text"])
        akt.quittieren(self.z)
        self.assertIsNone(self.h())
        self.schreibe("status", {"zeit": "20261220-030000", "ergebnis": "zurueckgerollt", "nach": "0.3.0"})
        self.assertIsNotNone(self.h())                                                # ein neuer Fehler meldet sich wieder
        self.schreibe("status", {"zeit": "x", "ergebnis": "ok", "nach": "0.2.0"})
        self.assertIsNone(self.h())
        with self.assertRaises(akt.AktualisierungFehler):
            shutil.rmtree(self.z)
            akt.quittieren(self.z)


class Anforderungen(Basis):
    def setUp(self):
        super().setUp()
        self.e = akt.lade(self.ep)

    def test_dienst_muss_leben(self):
        with self.assertRaises(akt.AktualisierungFehler) as c:
            akt.anfordern("pruefen", self.e, self.z, jetzt=T0)
        self.assertIn("läuft nicht", str(c.exception))
        self.lebt(T0 - 1000)
        with self.assertRaises(akt.AktualisierungFehler):
            akt.anfordern("pruefen", self.e, self.z, jetzt=T0)                        # Lebenszeichen zu alt

    def test_pruefen_und_abholen(self):
        self.lebt()
        akt.anfordern("pruefen", self.e, self.z, jetzt=T0)
        self.assertEqual(akt.anforderung_nehmen(self.z)["art"], "pruefen")
        self.assertIsNone(akt.anforderung_nehmen(self.z))                             # nur einmal
        with self.assertRaises(akt.AktualisierungFehler):
            akt.anfordern("pruefen", dict(self.e, modus="aus"), self.z, jetzt=T0)
        with self.assertRaises(akt.AktualisierungFehler):
            akt.anfordern("loeschen", self.e, self.z, jetzt=T0)

    def test_einspielen_braucht_bekannte_version_und_keine_sperre(self):
        self.lebt()
        with self.assertRaises(akt.AktualisierungFehler):
            akt.anfordern("einspielen", self.e, self.z, jetzt=T0)
        self.schreibe("verfuegbar", {"version": "0.2.0"})
        with self.assertRaises(akt.AktualisierungFehler) as c:
            akt.anfordern("einspielen", self.e, self.z, gesperrt="Eine Lastanalyse läuft", jetzt=T0)
        self.assertIn("Lastanalyse", str(c.exception))
        with self.assertRaises(akt.AktualisierungFehler):
            akt.anfordern("zurueckrollen", self.e, self.z, gesperrt="Eine Lastanalyse läuft", jetzt=T0)
        akt.anfordern("einspielen", self.e, self.z, jetzt=T0)
        self.assertEqual(akt.anforderung_nehmen(self.z)["version"], "0.2.0")

    def test_waehrend_eines_laufs_nichts_neues(self):
        self.lebt()
        self.schreibe("lauf", {"laeuft": True, "seit": T0, "ts": T0})
        with self.assertRaises(akt.AktualisierungFehler):
            akt.anfordern("pruefen", self.e, self.z, jetzt=T0 + 5)


class Oberflaeche(unittest.TestCase):
    def test_seiten_binden_die_leiste_ein_und_skript_ist_da(self):
        ordner = os.path.dirname(gui.__file__)
        for seite in ("stromfluss_seite.html", "geraete_seite.html", "informationen_seite.html", "einstellungen_seite.html"):
            with open(os.path.join(ordner, seite), encoding="utf-8") as f:
                self.assertIn('<script src="/leiste.js"></script>', f.read(), seite)
        self.assertTrue(os.path.isfile(gui.LEISTE_JS))

    def test_einstellungsseite_hat_den_reiter_und_alle_modi(self):
        with open(gui.SEITE_EINSTELLUNGEN, encoding="utf-8") as f:
            t = f.read()
        self.assertIn('id="reiter-aktualisierung"', t)
        for m in akt.MODI:
            self.assertIn('name="a-modus" value="%s"' % m, t)

    def test_sperre_bei_lastanalyse(self):
        self.assertIsNone(gui._aktualisierung_sperre()) if not gui.lasten.analyse_status().get("laeuft") else None


if __name__ == "__main__":
    unittest.main()
