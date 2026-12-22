"""Shelly als Erzeuger in der Anlage (Balkonkraftwerk): Kandidaten aus der Suche, Übernahme, Messwert."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))
from emm.kern import anlage, erzeuger, lasten     # noqa: E402
from emm.hersteller.shelly import shellyprofil

PROFILE = os.path.join(HIER, "..", "..", "geraeteschicht", "profile")


def _suche(*geraete):
    return {"laeuft": False, "ergebnis": list(geraete)}


MINI = {"ip": "192.0.2.150", "kennung": "shellypmminig3-aabbcc", "modell": "S3PM-001PCEU16", "ausgaenge": [],
        "komponenten": [{"profil": "shelly-pm1", "komponente": "pm1:0", "id": 0, "typ": "pm1"}], "profil_modell": {"name": "Shelly PM Mini Gen3", "geprueft": False}}
OFEN = {"ip": "192.0.2.111", "kennung": "shelly1pmg4-112233445566", "modell": "S4SW-001P16EU", "ausgaenge": [{"id": 0}],
        "komponenten": [{"profil": "shelly-switch-pm", "komponente": "switch:0", "id": 0, "typ": "switch"}], "profil_modell": {"name": "Shelly 1PM Gen4", "geprueft": True}}
DREI_EM = {"ip": "192.0.2.160", "kennung": "shellypro3em-1", "modell": "SPEM-003CEBEU", "ausgaenge": [],
           "komponenten": [{"profil": "shelly-em3", "komponente": "em:0", "id": 0, "typ": "em"}], "profil_modell": None}


class Erzeuger(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.d = self.t.name
        os.makedirs(os.path.join(self.d, "konfig"))
        with open(os.path.join(self.d, "konfig", "lasten.json"), "w") as f:
            json.dump({"version": 1, "lasten": [{"schluessel": OFEN["kennung"] + "#0", "kennung": OFEN["kennung"], "name": "Ofen"}]}, f)
        p = mock.patch.object(lasten, "suche_status", lambda daten: _suche(MINI, OFEN, DREI_EM))
        p.start()
        self.addCleanup(p.stop)

    def test_kandidaten_ohne_lasten_und_ohne_zaehler(self):
        k = erzeuger.kandidaten(self.d)
        self.assertEqual([x["kennung"] for x in k], [MINI["kennung"], OFEN["kennung"]])        # 3EM: kein Erzeugerprofil
        self.assertFalse([x for x in k if x["kennung"] == MINI["kennung"]][0]["ist_last"])
        self.assertTrue([x for x in k if x["kennung"] == OFEN["kennung"]][0]["ist_last"])

    def test_uebernehmen_legt_eintrag_mit_eingang_an(self):
        erzeuger.uebernehmen(self.d, MINI["kennung"], "pm1:0", None, "800")
        w = anlage.lade(self.d)["wechselrichter"][0]
        self.assertEqual((w["art"], w["name"], w["nennleistung_w"], w["ip"], w["abfrage"], w["vorzeichen"]),
                         ("shelly", "Shelly PM Mini Gen3 (Erzeuger)", 800, "192.0.2.150", "/rpc/PM1.GetStatus?id=0", "auto"))
        self.assertEqual(len(w["eingaenge"]), 1)
        z = anlage.zusammenfassung(self.d)
        self.assertEqual(z["wr_nennleistung_w"], 800)
        self.assertEqual(z["unvollstaendig"], ["Shelly PM Mini Gen3 (Erzeuger), Eingang 1"])      # Module und Ausrichtung fehlen noch
        anlage.eingaenge_speichern(self.d, w["schluessel"], w["name"], [{"belegt": True, "module": 2, "modul_wp": 410, "neigung_grad": 90, "azimut_grad": 180}])
        self.assertEqual(anlage.zusammenfassung(self.d)["kwp"], 0.82)
        with self.assertRaises(anlage.AnlageFehler):
            erzeuger.uebernehmen(self.d, MINI["kennung"], "pm1:0")                  # doppelt

    def test_unbekannte_werden_abgelehnt(self):
        with self.assertRaises(anlage.AnlageFehler):
            erzeuger.uebernehmen(self.d, "gibtsnicht", "pm1:0")
        with self.assertRaises(anlage.AnlageFehler):
            erzeuger.uebernehmen(self.d, MINI["kennung"], "pm1:0", None, "5")       # Nennleistung unter 10 W

    def test_messen_betrag_und_ausfall(self):
        erzeuger.uebernehmen(self.d, MINI["kennung"], "pm1:0")
        w = anlage.lade(self.d)["wechselrichter"][0]
        profile = shellyprofil.lade_profile(PROFILE)
        antwort = {"id": 0, "voltage": 230.5, "current": 0.5, "apower": -120.46, "freq": 50.0, "aenergy": {"total": 1000.0}, "ret_aenergy": {"total": 50.0}}
        with mock.patch.object(erzeuger, "_hole", lambda ip, abfrage, timeout=1.5: antwort):
            m = erzeuger.messen(w, profile)
        self.assertEqual((m["erreichbar"], m["leistung_w"], m["spannung_v"], m["energie_wh"]), (True, 120.5, 230.5, 1000.0))
        def kaputt(ip, abfrage, timeout=1.5):
            raise OSError("weg")
        with mock.patch.object(erzeuger, "_hole", kaputt):
            self.assertFalse(erzeuger.messen(w, profile)["erreichbar"])

    def test_last_darf_nicht_erzeuger_sein(self):
        with self.assertRaises(anlage.AnlageFehler):
            erzeuger.uebernehmen(self.d, OFEN["kennung"], "switch:0", "Toaster", "800")

    def test_automatisches_vorzeichen(self):
        from emm.kern import wiedergabe
        self.assertEqual(wiedergabe.auto_vorzeichen([-300.0, -500.0, 3.0]), "negativ")
        self.assertEqual(wiedergabe.auto_vorzeichen([300.0, 500.0, -3.0]), "positiv")
        self.assertEqual(wiedergabe.auto_vorzeichen([0.5, -2.0]), "betrag")

    def test_abschalt_haken_und_entscheidung(self):
        from emm.kern import erzeuger_aus
        erzeuger.uebernehmen(self.d, MINI["kennung"], "pm1:0", "Messer")
        w = anlage.lade(self.d)["wechselrichter"][0]
        with self.assertRaises(anlage.AnlageFehler):
            erzeuger.einstellen(self.d, w["schluessel"], abschalten=True)
        e = {"name": "S", "abschalten": True, "abfrage": "/rpc/Switch.GetStatus?id=0"}
        z = erzeuger_aus.neuer_zustand()
        self.assertEqual(erzeuger_aus.entscheide(z, 0, 20000, 20250, [e])[1], [])
        self.assertEqual(erzeuger_aus.entscheide(z, 61, 20000, 20250, [e])[1], ["S"])
        self.assertEqual(erzeuger_aus.entscheide(z, 90, 20000, 20250, [e])[1], [])        # fertig, kein zweites Mal
        z = erzeuger_aus.neuer_zustand()
        erzeuger_aus.entscheide(z, 0, 20000, 20250, [e])
        self.assertEqual(erzeuger_aus.entscheide(z, 30, 100, 20250, [e])[1], [])          # Einspeisung wieder unter der Grenze: Zeit beginnt neu
        self.assertIsNone(z["seit"])

    def test_vorzeichen_einstellbar(self):
        from emm.kern import wiedergabe
        self.assertEqual([wiedergabe.erzeuger_w(-120.0, v) for v in ("betrag", "positiv", "negativ")], [120.0, 0.0, 120.0])
        self.assertEqual([wiedergabe.erzeuger_w(800.0, v) for v in ("betrag", "positiv", "negativ")], [800.0, 800.0, 0.0])
        self.assertIsNone(wiedergabe.erzeuger_w(None, "betrag"))
        erzeuger.uebernehmen(self.d, MINI["kennung"], "pm1:0", "Toaster")
        w = anlage.lade(self.d)["wechselrichter"][0]
        self.assertEqual(wiedergabe.erzeuger_vorzeichen(self.d), {"Toaster": "auto"})
        erzeuger.einstellen(self.d, w["schluessel"], "positiv")
        self.assertEqual(wiedergabe.erzeuger_vorzeichen(self.d), {"Toaster": "positiv"})
        with self.assertRaises(anlage.AnlageFehler):
            erzeuger.einstellen(self.d, w["schluessel"], "komisch")
        with self.assertRaises(anlage.AnlageFehler):
            erzeuger.einstellen(self.d, "fehlt", "positiv")

    def test_erzeugung_aus_der_aufzeichnung_und_im_fluss(self):
        from emm.oberflaeche import gui
        from emm.kern import wiedergabe
        zeilen = [json.dumps({"ts": 1000.0, "erzeuger": [{"name": "Toaster", "w": 800.0}, {"name": "Anderer", "w": 5.0}]}),
                  json.dumps({"ts": 1010.0, "erzeuger": [{"name": "Toaster", "w": None}]}),
                  json.dumps({"ts": 1020.0, "lasten": []}), "kein json"]
        roh = wiedergabe._erzeuger_roh_aus_zeilen(zeilen, {"Toaster"})
        self.assertEqual(wiedergabe.erzeuger_summe(roh, {"Toaster": "positiv"}), [(1000.0, 800.0)])
        self.assertEqual(wiedergabe.erzeuger_summe(roh, {"Toaster": "negativ"}), [(1000.0, 0.0)])
        self.assertEqual(wiedergabe.erzeuger_summe(roh, {"Toaster": "auto"}), [(1000.0, 800.0)])
        class M:
            netz_w = -100.0
            ac_w = 300.0
            pv_w = 400.0
            bat_w = 0.0
            soc = 50.0
        p = gui._punkt(M(), 0.0, 0.0, 800.0)
        self.assertEqual((p["pv"], p["shelly"], p["haus"]), (1200, 800, 1200))               # Haus = 300 (Hybrid) + 800 (Shelly) + 100 (Netzbezug)
        self.assertEqual(gui._punkt(M(), 0.0, 0.0)["pv"], 400)


if __name__ == "__main__":
    unittest.main()
