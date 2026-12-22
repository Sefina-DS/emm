"""Detailansicht des Netzzählers (`/api/zaehler`) bei einem Shelly-Zähler: gleiche Form wie beim CHINT-Zähler (Einspeisung positiv), fehlende Werte bleiben leer."""
import datetime
import json
import os
import tempfile
import time
import unittest

from emm.oberflaeche import gui


def _daten(zeilen):
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "konfig"))
    os.makedirs(os.path.join(d, "poll"))
    with open(os.path.join(d, "konfig", "anlage.json"), "w", encoding="utf-8") as f:
        json.dump({"version": 1, "wechselrichter": [], "shelly_zaehler": [{"ip": "192.0.2.71", "name": "Netzzähler"}], "netzzaehler": {"quelle": "shelly:192.0.2.71"}}, f)
    jetzt = time.time()
    pfad = os.path.join(d, "poll", "zaehler_%s.jsonl" % datetime.date.today().isoformat())
    with open(pfad, "w", encoding="utf-8") as f:
        for i, z in enumerate(zeilen):
            t = jetzt - (len(zeilen) - i) * 3.0
            z = dict({"t": datetime.datetime.fromtimestamp(t).isoformat(timespec="seconds"), "ts": round(t, 3), "dev": "zaehler", "quelle": "shelly"}, **z)
            f.write(json.dumps(z) + "\n")
    return d


GEN1 = {"netz_w": 744.1, "l": [467.8, 177.6, 98.7], "v": [226.2, 227.3, 227.1], "i": [3.26, 1.14, 1.33], "pf": [0.63, 0.68, 0.33], "bezug_wh": 17600000.0, "einsp_wh": 20579237.7}


class ZaehlerShelly(unittest.TestCase):
    def test_bezug_wird_zur_negativen_leistung(self):
        r = gui.zaehler(_daten([GEN1]))
        p = r["werte"]["p_w"]
        self.assertEqual(len(p), 4)
        self.assertAlmostEqual(p[3], -744.1)                      # Bezug: wie beim CHINT-Zähler negativ
        self.assertAlmostEqual(p[0], -467.8)
        self.assertEqual(r["werte"]["u_leiter_v"], [226.2, 227.3, 227.1])
        self.assertEqual(r["werte"]["i_a"], [3.26, 1.14, 1.33])

    def test_gen1_ohne_frequenz(self):
        r = gui.zaehler(_daten([GEN1]))
        self.assertIsNone(r["werte"]["f_hz"])

    def test_gen2_mit_frequenz(self):
        r = gui.zaehler(_daten([dict(GEN1, f=50.02)]))
        self.assertEqual(r["werte"]["f_hz"], 50.02)

    def test_zaehlerstaende_in_kwh(self):
        r = gui.zaehler(_daten([GEN1]))
        self.assertAlmostEqual(r["staende"]["bezug_gesamt_kwh"], 17600.0)
        self.assertAlmostEqual(r["staende"]["einspeisung_gesamt_kwh"], 20579.2377)

    def test_ohne_staende_und_strom_bleibt_es_leer_statt_falsch(self):
        z = {"netz_w": -300.0, "l": [-100.0, -100.0, -100.0], "v": [230.0, 230.0, 230.0]}
        r = gui.zaehler(_daten([z]))
        self.assertIsNone(r["werte"]["i_a"])                      # nicht aus Leistung und Spannung erfunden
        self.assertNotIn("staende", r)
        self.assertAlmostEqual(r["werte"]["p_w"][3], 300.0)       # Einspeisung positiv

    def test_letzte_zeile_mit_fehler_nimmt_den_letzten_gueltigen_wert(self):
        r = gui.zaehler(_daten([GEN1, {"fehler": "URLError"}]))
        self.assertIn("werte", r)
        self.assertGreater(r["alter_s"], 0)

    def test_nur_fehlerzeilen_geben_eine_meldung(self):
        r = gui.zaehler(_daten([{"fehler": "URLError"}, {"fehler": "URLError"}]))
        self.assertNotIn("werte", r)
        self.assertIn("fehler", r)

    def test_unvollstaendige_phasen_werden_uebersprungen(self):
        r = gui.zaehler(_daten([GEN1, {"netz_w": 5.0, "l": [1.0, None, 3.0], "v": [1, 2, 3]}]))
        self.assertAlmostEqual(r["werte"]["p_w"][3], -744.1)       # davor liegender gültiger Block

    def test_chint_zeilen_bleiben_unveraendert(self):
        d = _daten([])
        pfad = os.path.join(d, "poll", "zaehler_%s.jsonl" % datetime.date.today().isoformat())
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "addr": 99, "regs": [0]}) + "\n")
        r = gui.zaehler(d)
        self.assertIn("fehler", r)                                 # keine Shelly-Zeile und kein gültiger CHINT-Block


if __name__ == "__main__":
    unittest.main()
