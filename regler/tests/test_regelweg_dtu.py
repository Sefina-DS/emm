"""Regelweg je DTU: Entweder regelt sie selbst (ein Eintrag beim Regler) oder der Regler sendet an jeden Wechselrichter; nie beides."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.betrieb import folger_erzeuger                                 # noqa: E402
from emm.hersteller.hoymiles import zaehler                             # noqa: E402
from emm.kern import anlage, einspeisung, netzleistung, speicherorte    # noqa: E402
from emm.oberflaeche import gui                                         # noqa: E402

IP = "192.0.2.20"
WR = {"schluessel": "opendtu:1", "seriennr": "111111111111", "name": "Dach", "modell": "HMS-800-2T", "art": "opendtu", "ip": IP, "nennleistung_w": 800,
      "regelbar": True, "eingaenge": [{"nr": 1, "belegt": True, "module": 2, "modul_wp": 400, "neigung_grad": 30, "azimut_grad": 180, "verschattung_prozent": 0}]}


class Regelweg(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.daten, "konfig"))
        anlage._speichere(self.daten, {"version": 1, "standort": {"breite": None, "laenge": None}, "akku": {"kapazitaet_kwh": 0}, "wechselrichter": [WR], "netzzaehler": {"quelle": None}})

    def tearDown(self):
        shutil.rmtree(self.daten, ignore_errors=True)

    def folger(self):
        with mock.patch.object(folger_erzeuger, "_treiber", lambda ordner=None: {"opendtu": None}):
            return [w["name"] for w, _ in folger_erzeuger.eintraege(self.daten)]

    def test_ueber_die_dtu_sendet_der_regler_nichts(self):
        self.assertEqual(netzleistung.weg(self.daten, IP), "einzeln")
        self.assertEqual(self.folger(), ["Dach"])
        netzleistung.weg_setzen(self.daten, IP, "gateway")
        self.assertEqual(self.folger(), [])

    def test_eine_gefuehrte_dtu_ist_nie_einzeln(self):
        os.makedirs(os.path.join(self.daten, "konfig"), exist_ok=True)
        with open(os.path.join(self.daten, "konfig", "dtu_fuehrung.json"), "w", encoding="utf-8") as f:
            json.dump({IP: {"url": "x", "serials": [], "nummer": 1, "t": 0}}, f)
        netzleistung.weg_setzen(self.daten, IP, "einzeln")
        self.assertEqual(netzleistung.weg(self.daten, IP), "gateway")

    def test_tabelle_hat_einen_eintrag_mit_grund(self):
        netzleistung.weg_setzen(self.daten, IP, "gateway")
        z = [x for x in gui._regler_zeilen(self.daten) if x.get("gateway") == IP]
        self.assertEqual(len(z), 1)
        self.assertFalse(z[0]["waehlbar"])
        self.assertIn("Anmeldung", z[0]["text"])

    def test_dtu_regler_ausschalten_erst_nach_bestaetigung(self):
        stand, gesendet = {"enabled": True, "inverters": [], "target_power_consumption": 0}, []

        def anfrage(ip, pfad, zugang, koerper=None):
            if koerper is None:
                return dict(stand)
            gesendet.append(koerper)
            return {"type": "success"}

        self.assertTrue(zaehler.beenden(IP, ("admin", "x"), False, anfrage)["vorschau"])
        self.assertEqual(gesendet, [])
        self.assertTrue(zaehler.beenden(IP, ("admin", "x"), True, anfrage)["ok"])
        self.assertEqual(gesendet, [{"enabled": False, "inverters": [], "target_power_consumption": 0}])

    def test_speicher_regel_setzen_behalten_entfernen(self):
        einspeisung.speichern(self.daten, {}, 75, {"wert_w": 1500, "voll_prozent": 95})
        einspeisung.speichern(self.daten, {}, 100)
        self.assertEqual(einspeisung.lesen(self.daten)["solange_speicher_platz"], {"wert_w": 1500, "voll_prozent": 95})
        einspeisung.speichern(self.daten, {}, 100, False)
        self.assertNotIn("solange_speicher_platz", einspeisung.lesen(self.daten))
        with self.assertRaises(ValueError):
            einspeisung.speichern(self.daten, {}, 100, {"wert_w": None, "voll_prozent": 95})

if __name__ == "__main__":
    unittest.main()
