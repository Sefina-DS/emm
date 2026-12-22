"""Treiber-Schnittstelle und Register (P4 Schritt 2d, D1): ein Fake-Hersteller meldet sich an, ohne dass der Kern ihn kennt."""
import os
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))

from emm.kern import profilsuche, treiber_schnittstelle as ts, treiberregister as tr      # noqa: E402

PROFIL = """[profil]
name = "fake-wr"
art = "wechselrichter"
protokoll = "modbus-rtu"
nur_fc = [4]

[[block]]
name = "leistung"
fc = 4
start = 0x0100
anzahl = 2
kodierung = "uint16"

  [[block.feld]]
  messpunkt = "ac_w"
  index = 0
  faktor = 1.0
  status = "plausibel"

  [[block.feld]]
  messpunkt = "pv_w"
  index = 1
  faktor = 10.0
  status = "plausibel"
"""


class RegisterTest(unittest.TestCase):
    def setUp(self):
        self.alt = dict(tr._treiber)
        self.suche = list(profilsuche.SUCHE)

    def tearDown(self):
        tr._treiber.clear()
        tr._treiber.update(self.alt)
        profilsuche.SUCHE[:] = self.suche

    def test_anmelden_und_finden(self):
        t = ts.Messtreiber()
        t.art = "fake"
        tr.registriere(t)
        self.assertIs(tr.treiber_fuer("fake"), t)
        self.assertIn("fake", tr.alle())
        self.assertIsNone(tr.treiber_fuer("gibt-es-nicht"))

    def test_doppelte_bauart_ist_ein_fehler(self):
        a, b = ts.Messtreiber(), ts.Messtreiber()
        a.art = b.art = "fake"
        tr.registriere(a)
        tr.registriere(a)                                  # dieselbe Instanz nochmal: kein Fehler
        with self.assertRaises(ValueError):
            tr.registriere(b)

    def test_ohne_bauart_abgelehnt(self):
        with self.assertRaises(ValueError):
            tr.registriere(ts.Messtreiber())

    def test_basisklasse_dekodiert_nichts(self):
        with self.assertRaises(NotImplementedError):
            ts.Messtreiber().dekodiere_zeile({})
        self.assertIsNone(ts.Messtreiber().runde_zu_messung({}, 8000))

    def test_profiltreiber_dekodiert_rohzeile(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "fake-wr.toml"), "w", encoding="utf-8") as f:
                f.write(PROFIL)
            profilsuche.SUCHE[:] = [d]
            t = ts.ProfilTreiber("fake", "fake-wr.toml", hersteller="Test", online_schwelle_s=20.0)
            tr.registriere(t)
            self.assertEqual(t.messpunkte, frozenset({"ac_w", "pv_w"}))
            self.assertTrue(tr.hat_messpunkt("fake", "ac_w"))
            self.assertFalse(tr.hat_messpunkt("fake", "akku_soc_pct"))
            self.assertEqual(t.online_schwelle_s, 20.0)
            m = t.dekodiere_zeile({"fc": 4, "addr": 0x0100, "regs": [1234, 56]})
            self.assertEqual(m["ac_w"], 1234)
            self.assertEqual(m["pv_w"], 560)
            self.assertEqual(t.dekodiere_zeile({"fc": 4, "addr": 0x0200, "regs": [1, 2]}), None)     # fremder Block
            self.assertIsNone(t.dekodiere_zeile({"fc": 4, "addr": 0x0100}))                          # keine Register

    def test_profil_fehlt(self):
        profilsuche.SUCHE[:] = ["/gibt/es/nicht"]
        t = ts.ProfilTreiber("fake", "fake-wr.toml")
        self.assertIsNone(t.profil())
        self.assertEqual(t.messpunkte, frozenset())
        self.assertIsNone(t.dekodiere_zeile({"fc": 4, "addr": 0x0100, "regs": [1, 2]}))

    def test_hersteller_laden_stuerzt_nicht_ab(self):
        tr.lade_hersteller(nur_einmal=False)               # findet die Pakete unter emm.hersteller, auch ohne TREIBER


if __name__ == "__main__":
    unittest.main()
