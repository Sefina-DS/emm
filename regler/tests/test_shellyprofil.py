"""Shelly-Profile: Erkennung an den Komponenten und Messwerte aus echten und dokumentierten Antworten."""
import os
import sys
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))
from emm.kern import erkennung                   # noqa: E402
from emm.hersteller.shelly import shellyprofil

PROFILE = os.path.join(HIER, "..", "..", "geraeteschicht", "profile")

# Echte Antwort eines Shelly 1PM Gen4 (Referenzanlage, 2026-12-06, gekürzt auf die relevanten Komponenten)
EINPM_G4 = {"ble": {}, "input:0": {"id": 0, "state": False}, "switch:0": {
    "id": 0, "source": "loopback", "output": False, "apower": 0.0, "voltage": 220.2, "freq": 49.9, "current": 0.0,
    "aenergy": {"total": 390483.809, "by_minute": [0.0, 0.0, 0.0]}, "ret_aenergy": {"total": 0.0}, "temperature": {"tC": 24.0, "tF": 75.1}}, "wifi": {}}
# Nach der Herstellerdokumentation (nicht am Gerät geprüft)
PM_MINI = {"pm1:0": {"id": 0, "voltage": 230.1, "current": 0.5, "apower": -120.5, "freq": 50.0, "aenergy": {"total": 10.0}, "ret_aenergy": {"total": 55.5}}, "wifi": {}}
PRO3EM = {"em:0": {"id": 0, "a_act_power": 100.0, "b_act_power": -20.0, "c_act_power": 5.0, "total_act_power": 85.0, "a_voltage": 230.0, "b_voltage": 231.0, "c_voltage": 229.0, "a_freq": 50.0}}
OHNE_MESSUNG = {"switch:0": {"id": 0, "output": True}, "input:0": {"id": 0}}


class ShellyProfil(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = shellyprofil.lade_profile(PROFILE)

    def test_profile_geladen_und_gueltig(self):
        self.assertEqual(set(self.profile), {"shelly-switch-pm", "shelly-pm1", "shelly-em3"})

    def test_modbus_erkennung_ignoriert_shelly_profile(self):
        self.assertNotIn("shelly-switch-pm", erkennung.lade_profile(PROFILE))
        self.assertEqual(len(erkennung.lade_profile(PROFILE)), 4)

    def test_1pm_gen4_erkannt_und_gemessen(self):
        k = shellyprofil.komponenten(self.profile, EINPM_G4)
        self.assertEqual([(x["profil"], x["komponente"], x["id"]) for x in k], [("shelly-switch-pm", "switch:0", 0)])
        m = shellyprofil.messwerte(self.profile["shelly-switch-pm"], EINPM_G4["switch:0"])
        self.assertEqual((m["leistung_w"], m["spannung_v"], m["frequenz_hz"], m["an"], m["temperatur_c"]), (0.0, 220.2, 49.9, False, 24.0))
        self.assertAlmostEqual(m["bezug_wh"], 390483.809)
        self.assertEqual(m["rueckspeisung_wh"], 0.0)
        info = shellyprofil.modell_info(self.profile["shelly-switch-pm"], "S4SW-001P16EU")
        self.assertEqual(info, {"name": "Shelly 1PM Gen4", "geprueft": True})

    def test_pm_mini_und_3em(self):
        self.assertEqual(shellyprofil.komponenten(self.profile, PM_MINI)[0]["profil"], "shelly-pm1")
        m = shellyprofil.messwerte(self.profile["shelly-pm1"], PM_MINI["pm1:0"])
        self.assertEqual((m["leistung_w"], m["rueckspeisung_wh"]), (-120.5, 55.5))
        self.assertEqual(shellyprofil.komponenten(self.profile, PRO3EM)[0]["profil"], "shelly-em3")
        m = shellyprofil.messwerte(self.profile["shelly-em3"], PRO3EM["em:0"])
        self.assertEqual((m["leistung_w"], m["leistung_l2_w"], m["spannung_l3_v"]), (85.0, -20.0, 229.0))
        self.assertFalse(shellyprofil.modell_info(self.profile["shelly-pm1"], "SNPM-001PCEU16")["geprueft"])      # nicht am Gerät geprüft
        self.assertIsNone(shellyprofil.modell_info(self.profile["shelly-pm1"], "UNBEKANNT"))

    def test_schalter_ohne_messung_hat_kein_profil(self):
        self.assertEqual(shellyprofil.komponenten(self.profile, OHNE_MESSUNG), [])
        self.assertEqual(shellyprofil.komponenten(self.profile, None), [])
        self.assertEqual(shellyprofil.komponenten(self.profile, {"switch:x": {"apower": 1}}), [])

    def test_nur_lesende_abfragen_zulaessig(self):
        schlecht = {"profil": {"name": "x", "protokoll": "shelly-rpc-http"}, "erkennung": {"komponente": "switch", "pflichtfeld": "apower"},
                    "komponente": [{"abfrage": "Switch.Set", "feld": [{"messpunkt": "a", "pfad": "b"}]}]}
        with self.assertRaises(ValueError):
            shellyprofil.pruefe(schlecht)


if __name__ == "__main__":
    unittest.main()
