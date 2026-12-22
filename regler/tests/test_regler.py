"""Tests für Rollenauswahl, Wechsel, Notzustand und Wächter (Simulation, es wird nichts gesendet)."""
import dataclasses
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import konfig, sim, waechter                      # noqa: E402
from emm.kern.geraete import Aktion, Rolle                      # noqa: E402
from emm.kern.regler import Regler                              # noqa: E402
from emm.kern.rollen import Zustand                             # noqa: E402


def aufbau(cfg_kw=None, **faehigkeiten):
    cfg = dataclasses.replace(konfig.standard_konfig(), **(cfg_kw or {}))
    geraete = sim.referenzanlage(cfg, **faehigkeiten)
    meldungen = []
    return cfg, geraete, Regler(cfg, geraete, melder=meldungen.append), meldungen


def rollen(geraete):
    return {n: g.rolle for n, g in geraete.items()}


class Auswahl(unittest.TestCase):
    def test_nur_hybrid_geeignet(self):
        cfg, g, r, _ = aufbau()
        sim.lauf(r, 0, 50)
        self.assertEqual(r.manager.zustand, Zustand.START)                  # beobachten, noch keine Rollen
        self.assertTrue(all(x is None for x in rollen(g).values()))
        sim.lauf(r, 60, 100)
        self.assertEqual(r.manager.haupt, "hybrid")
        self.assertEqual(rollen(g), {"hybrid": Rolle.HAUPT, "pro": Rolle.FOLGER, "mic": Rolle.FOLGER})

    def test_nur_pro_geeignet(self):
        cfg, g, r, _ = aufbau(hybrid_akku=False, pro_akku=True, pro_netz=True)
        sim.lauf(r, 0, 100)
        self.assertEqual(r.manager.haupt, "pro")

    def test_beide_geeignet_auto_nimmt_den_groesseren(self):
        cfg, g, r, _ = aufbau(pro_akku=True, pro_netz=True)
        sim.lauf(r, 0, 100)
        self.assertEqual(r.manager.haupt, "pro")

    def test_beide_geeignet_fest_hybrid(self):
        cfg, g, r, _ = aufbau({"haupt_regler": "hybrid"}, pro_akku=True, pro_netz=True)
        sim.lauf(r, 0, 100)
        self.assertEqual(r.manager.haupt, "hybrid")
        self.assertEqual(g["pro"].rolle, Rolle.FOLGER)

    def test_nur_akku_ohne_netzmessung_reicht_nicht(self):
        cfg, g, r, _ = aufbau(hybrid_netz=False)
        sim.lauf(r, 0, 100)
        self.assertEqual(r.manager.zustand, Zustand.NOTZUSTAND)

    def test_mic_wird_nie_hauptregler(self):
        cfg, g, r, _ = aufbau(hybrid_akku=False)
        g["mic"].m.akku_vorhanden = True
        g["mic"].m.netzmessung_vorhanden = True
        g["mic"].m.soc = 90
        sim.lauf(r, 0, 100)
        self.assertNotEqual(r.manager.haupt, "mic")
        self.assertEqual(r.manager.zustand, Zustand.NOTZUSTAND)


class Notzustand(unittest.TestCase):
    def test_kein_geeigneter_hauptregler_alle_fahren_herunter(self):
        cfg, g, r, meld = aufbau(hybrid_akku=False)
        sim.lauf(r, 0, 200)
        self.assertEqual(r.manager.zustand, Zustand.NOTZUSTAND)
        for n, x in g.items():
            self.assertTrue(x.heruntergefahren, n)
            self.assertEqual(x.rolle, Rolle.FOLGER, n)
            self.assertGreaterEqual(len([l for l in x.log if l[1] == "herunter"]), 10, "in jedem Takt erneuert (PRO fällt sonst nach 5 s frei)")
        self.assertTrue(any("NOTZUSTAND" in m for m in meld))

    def test_fest_gewaehlter_aber_ungeeigneter_hauptregler(self):
        cfg, g, r, _ = aufbau({"haupt_regler": "pro"})
        sim.lauf(r, 0, 200)
        self.assertEqual(r.manager.zustand, Zustand.NOTZUSTAND)
        self.assertTrue(all(x.heruntergefahren for x in g.values()))

    def test_erholung_aus_dem_notzustand(self):
        cfg, g, r, _ = aufbau(hybrid_akku=False)
        sim.lauf(r, 0, 200)
        g["hybrid"].m.akku_vorhanden = True
        g["hybrid"].m.soc = 80
        sim.lauf(r, 210, 300)
        self.assertEqual(r.manager.zustand, Zustand.NORMAL)
        self.assertEqual(r.manager.haupt, "hybrid")
        self.assertEqual(g["pro"].rolle, Rolle.FOLGER)
        self.assertFalse(g["pro"].heruntergefahren)


class Ausfall(unittest.TestCase):
    def test_ausfall_des_hauptreglers_ersatz_automatisch(self):
        cfg, g, r, _ = aufbau(pro_akku=True, pro_netz=True)
        sim.lauf(r, 0, 700)
        self.assertEqual(r.manager.haupt, "pro")
        g["pro"].m.fehler = True
        akt = sim.lauf(r, 710, 800)
        self.assertEqual(r.manager.haupt, "hybrid")
        folge = [(a.geraet, a.wert) for t, a in akt if a.art == "rolle"]
        self.assertEqual(folge[:2], [("pro", Rolle.FOLGER), ("hybrid", Rolle.HAUPT)], "erst der alte wird Folger, dann der neue Hauptregler")
        self.assertEqual(r.manager.zustand, Zustand.NORMAL)

    def test_ausfall_ohne_ersatz_notzustand(self):
        cfg, g, r, _ = aufbau()
        sim.lauf(r, 0, 100)
        g["hybrid"].erreichbar = False
        sim.lauf(r, 110, 200)
        self.assertEqual(r.manager.zustand, Zustand.NOTZUSTAND)
        self.assertTrue(g["pro"].heruntergefahren and g["mic"].heruntergefahren)

    def test_kurzer_aussetzer_loest_keinen_wechsel_aus(self):
        cfg, g, r, meld = aufbau(pro_akku=True, pro_netz=True, **{})
        sim.lauf(r, 0, 700)
        n0 = len(meld)
        g["pro"].m.fehler = True
        sim.lauf(r, 710, 720)                      # 20 s, kürzer als die Wartezeit von 30 s
        g["pro"].m.fehler = False
        sim.lauf(r, 730, 900)
        self.assertEqual(r.manager.haupt, "pro")
        self.assertEqual(len(meld), n0, "keine neue Meldung (kein Wechsel)")


class Wechsel(unittest.TestCase):
    def _aufstieg_vorbereiten(self):
        cfg, g, r, meld = aufbau()
        sim.lauf(r, 0, 100)
        self.assertEqual(r.manager.haupt, "hybrid")
        g["pro"].m.akku_vorhanden = True
        g["pro"].m.soc = 60
        g["pro"].m.netzmessung_vorhanden = True
        g["pro"].m.netz_w = 0.0
        return cfg, g, r, meld

    def test_aufstieg_nur_nach_bestaetigung(self):
        cfg, g, r, meld = self._aufstieg_vorbereiten()
        sim.lauf(r, 110, 900)
        self.assertEqual(r.manager.haupt, "hybrid")
        self.assertEqual(r.manager.zustand, Zustand.WARTET)
        self.assertEqual(g["hybrid"].rolle, Rolle.HAUPT)
        r.manager.bestaetige()
        akt = sim.lauf(r, 910, 920)
        self.assertEqual(r.manager.haupt, "pro")
        folge = [(a.geraet, a.wert) for t, a in akt if a.art == "rolle"]
        self.assertEqual(folge[:2], [("hybrid", Rolle.FOLGER), ("pro", Rolle.HAUPT)])
        self.assertEqual(r.manager.zustand, Zustand.PRUEFUNG)
        sim.lauf(r, 930, 1000)
        self.assertEqual(r.manager.zustand, Zustand.NORMAL)
        self.assertEqual(rollen(g), {"hybrid": Rolle.FOLGER, "pro": Rolle.HAUPT, "mic": Rolle.FOLGER})

    def test_wechsel_ohne_bestaetigung_wenn_konfiguriert(self):
        cfg, g, r, _ = aufbau({"wechsel_bestaetigen": False})
        sim.lauf(r, 0, 100)
        g["pro"].m.akku_vorhanden = True
        g["pro"].m.soc = 60
        g["pro"].m.netzmessung_vorhanden = True
        g["pro"].m.netz_w = 0.0
        sim.lauf(r, 110, 900)
        self.assertEqual(r.manager.haupt, "pro")

    def test_schwingen_nach_dem_wechsel_fuehrt_zum_rueckfall(self):
        cfg, g, r, meld = self._aufstieg_vorbereiten()
        sim.lauf(r, 110, 900)
        r.manager.bestaetige()
        zeit = [910.0]

        def vor(t):
            if r.manager.zustand == Zustand.PRUEFUNG:
                g["pro"].m.netz_w = 500.0 if int((t - 910) / 10) % 2 == 0 else -500.0
        sim.lauf(r, 910, 1000, vor=vor)
        self.assertEqual(r.manager.haupt, "hybrid")
        self.assertEqual(g["hybrid"].rolle, Rolle.HAUPT)
        self.assertEqual(g["pro"].rolle, Rolle.FOLGER)
        self.assertTrue(any("Rückfall" in m for m in meld))
        g["pro"].m.netz_w = 0.0
        sim.lauf(r, 1010, 4000)                    # PRO ist geeignet, aber gesperrt: kein neuer Versuch innerhalb der Sperrzeit
        self.assertEqual(r.manager.haupt, "hybrid")

    def test_neustart_gleiche_wahl(self):
        cfg, g, r, _ = aufbau(pro_akku=True, pro_netz=True)
        sim.lauf(r, 0, 200)
        erste = r.manager.haupt
        r2 = Regler(cfg, g, melder=lambda t: None)
        sim.lauf(r2, 1000, 1100)
        self.assertEqual(r2.manager.haupt, erste)


class WaechterTests(unittest.TestCase):
    def setUp(self):
        self.cfg = konfig.standard_konfig()
        self.ist = {"hybrid": Rolle.HAUPT, "pro": Rolle.FOLGER, "mic": Rolle.FOLGER}

    def test_zwei_hauptregler_verboten(self):
        self.assertTrue(waechter.pruefe([Aktion("rolle", "pro", Rolle.HAUPT)], self.cfg, self.ist))

    def test_reihenfolge_alt_folger_dann_neu_haupt_ist_erlaubt(self):
        self.assertFalse(waechter.pruefe([Aktion("rolle", "hybrid", Rolle.FOLGER), Aktion("rolle", "pro", Rolle.HAUPT)], self.cfg, self.ist))

    def test_vorgabe_nur_an_folger_im_erlaubten_bereich(self):
        self.assertTrue(waechter.pruefe([Aktion("vorgabe", "hybrid", 0)], self.cfg, self.ist))
        self.assertTrue(waechter.pruefe([Aktion("vorgabe", "pro", -6000)], self.cfg, self.ist))
        self.assertTrue(waechter.pruefe([Aktion("vorgabe", "pro", 100)], self.cfg, self.ist))
        self.assertFalse(waechter.pruefe([Aktion("vorgabe", "pro", -1000)], self.cfg, self.ist))
        self.assertFalse(waechter.pruefe([Aktion("vorgabe", "mic", 50)], self.cfg, self.ist))

    def test_herunter_nie_am_hauptregler(self):
        self.assertTrue(waechter.pruefe([Aktion("herunter", "hybrid")], self.cfg, self.ist))
        self.assertFalse(waechter.pruefe([Aktion("herunter", "pro")], self.cfg, self.ist))

    def test_mic_darf_nicht_hauptregler_werden(self):
        self.assertTrue(waechter.pruefe([Aktion("rolle", "mic", Rolle.HAUPT)], self.cfg, {"hybrid": Rolle.FOLGER, "pro": Rolle.FOLGER, "mic": Rolle.FOLGER}))

    def test_regelverstoss_wird_nicht_ausgefuehrt(self):
        cfg, g, r, _ = aufbau()
        r.manager.schritt = lambda jetzt, m: [Aktion("rolle", "hybrid", Rolle.HAUPT), Aktion("rolle", "pro", Rolle.HAUPT)]
        with self.assertRaises(waechter.WaechterFehler):
            r.takt(0.0)
        self.assertTrue(all(not x.log for x in g.values()))


class KonfigTests(unittest.TestCase):
    def test_laden_ueberschreibt_vorgaben(self):
        with tempfile.TemporaryDirectory() as d:
            pfad = os.path.join(d, "regler.toml")
            with open(pfad, "w", encoding="utf-8") as f:
                f.write('[regler]\nhaupt_regler = "hybrid"\nstabilitaet_s = 300\nunbekannt = 1\n')
            cfg = konfig.laden(pfad)
        self.assertEqual(cfg.haupt_regler, "hybrid")
        self.assertEqual(cfg.stabilitaet_s, 300)
        self.assertEqual(cfg.pruefzeit_s, 60)                         # Vorgabe bleibt
        self.assertEqual([g.name for g in cfg.geraete], ["hybrid", "pro", "mic"])

    def test_vorgabewerte(self):
        cfg = konfig.standard_konfig()
        self.assertEqual(cfg.haupt_regler, "auto")
        self.assertEqual((cfg.start_stabilitaet_s, cfg.stabilitaet_s, cfg.pruefzeit_s), (60, 600, 60))
        self.assertTrue(cfg.wechsel_bestaetigen)
        self.assertFalse(cfg.geraet("mic").kann_hauptregler)
        self.assertIsNone(cfg.geraet("mic").rueckfall_s)


if __name__ == "__main__":
    unittest.main(verbosity=2)
