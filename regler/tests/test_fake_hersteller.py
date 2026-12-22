"""D5, Abnahme von P4 Schritt 2d: Ein erfundener Hersteller meldet sich nur über ein Profil und einen Treiber an. Der Kern kennt ihn nicht und nutzt ihn trotzdem
(Bauartenliste, AC-Leistung aus der Aufzeichnung, PV-Stundenmittel der Prognose). Die Hersteller-Pakete selbst bleiben unberührt."""
import datetime
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.kern import prognose, profilsuche, treiberregister as tr, wiedergabe        # noqa: E402
from emm.kern.treiber_schnittstelle import ProfilTreiber                              # noqa: E402

PROFIL = """[profil]
name = "fake-wr"
art = "wechselrichter"
protokoll = "modbus-rtu"
nur_fc = [4]

[[block]]
name = "leistung"
fc = 4
start = 0x0500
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
  faktor = 1.0
  status = "plausibel"
"""


class FakeTreiber(ProfilTreiber):
    """Alles, was ein neuer Hersteller braucht: Bauart, Profil und zwei kleine Fähigkeiten."""

    def ac_block_start(self):
        return 0x0500

    def leistung_w(self, zeile, name):
        m = self.dekodiere_zeile(zeile, nur=(name,))
        return float(m[name]) if m and name in m else None


class FakeHerstellerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.profile = os.path.join(self.tmp, "profile")
        os.makedirs(self.profile)
        with open(os.path.join(self.profile, "fake-wr.toml"), "w", encoding="utf-8") as f:
            f.write(PROFIL)
        self.suche = list(profilsuche.SUCHE)
        profilsuche.SUCHE[:] = [self.profile]
        self.treiber = FakeTreiber("fake", "fake-wr.toml", "Fake AG")
        tr.registriere(self.treiber)
        self.daten = os.path.join(self.tmp, "daten")
        os.makedirs(os.path.join(self.daten, "konfig"))
        os.makedirs(os.path.join(self.daten, "poll"))
        with open(os.path.join(self.daten, "konfig", "anlage.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "wechselrichter": [{"art": "hybrid", "name": "H"}, {"art": "fake", "name": "F"}]}, f)

    def tearDown(self):
        tr.abmelden("fake")
        profilsuche.SUCHE[:] = self.suche

    def _zeile(self, t, ac, pv):
        return json.dumps({"t": t, "ts": datetime.datetime.fromisoformat(t).timestamp(), "dev": "fake", "fc": 4, "addr": 0x0500, "n": 2, "regs": [ac, pv]})

    def test_bauart_erscheint_in_der_liste(self):
        self.assertEqual(wiedergabe.ac_arten(self.daten), ["fake"])

    def test_ac_leistung_aus_der_aufzeichnung(self):
        zeilen = [self._zeile("2026-12-18T10:00:00", 1200, 1300), self._zeile("2026-12-18T10:00:10", 1400, 1500), '{"addr": 1280, "kaputt"']
        erg = wiedergabe._ac_aus_poller(zeilen, "fake")
        self.assertEqual([w for _, w in erg], [1200.0, 1400.0])

    def test_prognose_nutzt_pv_des_fremden_herstellers(self):
        tag = "2026-12-18"
        with open(os.path.join(self.daten, "poll", "fake_%s.jsonl" % tag), "w") as f:
            f.write(self._zeile("%sT11:10:00" % tag, 900, 1000) + "\n")
            f.write(self._zeile("%sT11:40:00" % tag, 900, 2000) + "\n")
        g = prognose.gemessen_je_stunde(self.daten, tag)
        self.assertEqual(g["fake"][11], 1500.0)
        self.assertIsNone(g["fake"][3])

    def test_namen_und_rollen_kommen_aus_dem_treiber(self):
        from emm.kern import adapter, modell
        self.treiber.kurzname = "Fake"
        self.treiber.standard_rollen = ("erzeuger", "speicher")
        self.assertEqual(adapter.KURZ.get("fake"), "Fake")
        self.assertEqual(adapter.ART_ZU_PROFIL.get("fake"), "fake-wr")
        self.assertEqual(adapter.art_zu_profil_name("fake-wr"), "fake")
        self.assertEqual(modell.rollen_von("fake", {"art": "fake"}), ("erzeuger", "speicher"))
        self.assertEqual(adapter.KURZ.get("gibt-es-nicht", "Gerät"), "Gerät")

    def _summen(self, daten, fake_w=2000.0):
        from emm.kern.geraete import Messung
        from emm.oberflaeche import gui
        m = Messung(zeit=0.0, soc=50.0, bat_w=0.0, netz_w=0.0, ac_w=1000.0, pv_w=1000.0)
        p = gui._punkt_geraete(m, {"fake": fake_w}, 0.0)
        online = {"hybrid": True, "fake": True, "zaehler": True}
        gui._summen_ueber_rollen(daten, p, m, online, "extern", {"fake": fake_w}, 0.0, None)
        return p

    def test_summen_der_gui_enthalten_den_fake_hersteller(self):
        self.treiber.standard_rollen = ("erzeuger",)
        p = self._summen(self.daten)
        self.assertEqual(p["pv"], 3000)                            # Hybrid 1000 + Fake 2000
        self.assertEqual(p["haus"], 3000)

    def test_summen_ohne_standardrolle_und_mit_in_summen_false(self):
        self.treiber.standard_rollen = ("erzeuger",)
        with open(os.path.join(self.daten, "konfig", "anlage.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "wechselrichter": [{"art": "hybrid", "name": "H"}, {"art": "fake", "name": "F", "in_summen": False}]}, f)
        p = self._summen(self.daten)
        self.assertEqual(p["pv"], 1000)                            # Fake bleibt sichtbar, zählt aber nicht

    def test_ohne_treiber_keine_bauart(self):
        tr.abmelden("fake")
        self.assertEqual(wiedergabe.ac_arten(self.daten), [])


if __name__ == "__main__":
    unittest.main()
