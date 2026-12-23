import datetime
import unittest

from emm.kern import ladedeckel as ld
from emm.kern import sonne


def _t(stunde, minute=0):
    return datetime.datetime(2026, 7, 25, stunde, minute, tzinfo=sonne.ORTSZEIT).timestamp()


def _prognose(werte_je_stunde):
    """Prognose für einen Tag: {Stunde: Watt}; der Wert zur Stunde h gilt für h-1 bis h."""
    zeiten = sorted(werte_je_stunde)
    return {"zeiten": [_t(h) for h in zeiten], "gesamt_w": [float(werte_je_stunde[h]) for h in zeiten]}


# Sommertag mit Spitze: 26 kW um die Mittagszeit
SOMMER = _prognose({6: 1000, 7: 3000, 8: 6000, 9: 10000, 10: 15000, 11: 20000, 12: 24000, 13: 26000, 14: 26000, 15: 22000, 16: 16000, 17: 9000, 18: 4000, 19: 1000})
WINTER = _prognose({9: 500, 10: 1500, 11: 2500, 12: 3000, 13: 3000, 14: 2000, 15: 1000, 16: 300})


def rechne(*a):
    """Mit der Einspeisegrenze der Beispielanlage."""
    return ld.rechne(*a, cfg=ld.Konfig(einspeise_grenze_w=20250.0))


class LadedeckelTests(unittest.TestCase):
    def test_sommer_spitze_hat_ueberschuss_und_ein_fenster_vor_der_spitze_hilft(self):
        r = rechne(SOMMER, 1.0, _t(7), 30.0, 400.0, _t(19, 30))
        self.assertTrue(r["gerechnet"])
        self.assertGreater(r["ohne"]["ueber_kwh"], 1.0)
        e = r["empfehlung"]
        self.assertIsNotNone(e)
        self.assertGreaterEqual(e["gewinn_kwh"], 0.3)
        self.assertLess(e["ueber_kwh"], r["ohne"]["ueber_kwh"])
        self.assertLessEqual(e["bis_h"], 14.0)                    # nie IN der Spitze deckeln, dort muss der Akku mit voller Leistung aufnehmen
        self.assertGreaterEqual(e["soc_ende"], r["ohne"]["soc_ende"] - 3.0)
        self.assertIn("Schattenrechnung", r["text"])
        self.assertNotIn(", Ein", r["text"])                      # Satzende bleibt ein Punkt

    def test_deckel_in_der_spitze_ist_schlechter(self):
        cfg = ld.Konfig(einspeise_grenze_w=20250.0, kapazitaet_kwh=80.0)                    # genug Platz, damit der Akku in der Spitze noch nicht voll ist
        sch = ld._schritte(SOMMER, 1.0, _t(7), _t(19, 30), cfg.schritt_s)
        ohne = ld.simuliere(sch, 20.0, 400.0, cfg)[0]
        in_spitze = ld.simuliere(sch, 20.0, 400.0, cfg, deckel_a=5, fenster=(12.0, 14.0))[0]
        self.assertGreater(in_spitze, ohne)                      # ein Deckel in der Spitze nimmt dort weniger auf
        cfg2 = ld.Konfig(einspeise_grenze_w=20250.0, kapazitaet_kwh=22.0)
        sch2 = ld._schritte(SOMMER, 1.0, _t(7), _t(19, 30), cfg2.schritt_s)
        vor = ld.simuliere(sch2, 30.0, 400.0, cfg2, deckel_a=0, fenster=(8.0, 12.0))[0]
        self.assertLess(vor, ld.simuliere(sch2, 30.0, 400.0, cfg2)[0])    # vor der Spitze hält er Platz frei

    def test_deckel_nur_im_fenster_aktiv(self):
        vor = rechne(SOMMER, 1.0, _t(7), 30.0, 400.0, _t(19, 30))
        e = vor["empfehlung"]
        if e["von_h"] > 7.1:
            self.assertEqual(vor["jetzt_a"], 300)
            self.assertFalse(vor["jetzt_ist_deckel"])
        mitten = rechne(SOMMER, 1.0, _t(int(e["von_h"]), 30), 30.0, 400.0, _t(19, 30))
        if mitten["empfehlung"] is not None and mitten["empfehlung"]["von_h"] <= int(e["von_h"]) + 0.5 < mitten["empfehlung"]["bis_h"]:
            self.assertTrue(mitten["jetzt_ist_deckel"])
            self.assertEqual(mitten["jetzt_a"], mitten["empfehlung"]["a"])

    def test_winter_kein_deckel(self):
        r = rechne(WINTER, 1.0, _t(8), 20.0, 400.0, _t(16, 30))
        self.assertEqual(r["ohne"]["ueber_kwh"], 0.0)
        self.assertIsNone(r["empfehlung"])
        self.assertEqual(r["jetzt_a"], 300)
        self.assertFalse(r["jetzt_ist_deckel"])

    def test_ohne_daten_wird_nicht_gerechnet(self):
        self.assertFalse(rechne(None, 1.0, _t(8), 20.0, 400.0, _t(16))["gerechnet"])
        self.assertFalse(rechne(SOMMER, None, _t(8), 20.0, 400.0, _t(16))["gerechnet"])
        self.assertFalse(rechne(SOMMER, 1.0, _t(20), 20.0, 400.0, _t(19))["gerechnet"])      # nach Sonnenuntergang

    def test_simulation_bleibt_in_den_grenzen(self):
        cfg = ld.Konfig(einspeise_grenze_w=20250.0)
        sch = ld._schritte(SOMMER, 1.0, _t(7), _t(19, 30), cfg.schritt_s)
        mit = ld.simuliere(sch, 30.0, 400.0, cfg, deckel_a=5, fenster=(8.0, 10.0))
        self.assertGreaterEqual(mit[1], 0.0)
        self.assertLessEqual(mit[1], 100.0)

    def test_voller_akku_ist_nicht_hilfreich_zu_deckeln(self):
        r = rechne(SOMMER, 1.0, _t(9), 100.0, 400.0, _t(19, 30))
        self.assertIsNone(r["empfehlung"])                      # voller Akku: ein Deckel ändert den Überschuss nicht

    def test_faktor_senkt_den_ueberschuss(self):
        voll = rechne(SOMMER, 1.0, _t(7), 30.0, 400.0, _t(19, 30))["ohne"]["ueber_kwh"]
        halb = rechne(SOMMER, 0.5, _t(7), 30.0, 400.0, _t(19, 30))["ohne"]["ueber_kwh"]
        self.assertLess(halb, voll)

    def test_rechenzeit(self):
        import time
        t0 = time.time()
        rechne(SOMMER, 1.0, _t(7), 30.0, 400.0, _t(19, 30))
        self.assertLess(time.time() - t0, 1.5)


if __name__ == "__main__":
    unittest.main()
