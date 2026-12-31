"""Ein Gateway wird in einem Schritt eingebunden: Anmeldung erst prüfen, dann speichern, dann alle Geräte dahinter übernehmen."""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import anlage, geraeteregister, lasten, zugaenge          # noqa: E402
from emm.kern import treiberregister                                    # noqa: E402
from emm.oberflaeche import gui                                         # noqa: E402

DTU = {"art": "opendtu", "ip": "192.0.2.20", "typ": "OpenDTU", "erkannt": True,
       "wechselrichter": [{"seriennr": "111111111111", "name": "Dach", "modell": "HMS-800-2T", "eingaenge": 2, "nennleistung_w": 800},
                          {"seriennr": "222222222222", "name": "Garage", "modell": "HMS-800-2T", "eingaenge": 2, "nennleistung_w": 800}]}
KEY = "http-geraet:192.0.2.20"


class Einbinden(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.daten, "konfig"))
        anlage._speichere(self.daten, {"version": 1, "standort": {"breite": None, "laenge": None}, "akku": {"kapazitaet_kwh": 0}, "wechselrichter": [], "netzzaehler": {"quelle": None}})
        lasten._speichere(self.daten, {"version": 1, "lasten": []})
        geraeteregister.funde_eintragen(self.daten, geraeteregister.funde_http(DTU))

    def tearDown(self):
        shutil.rmtree(self.daten, ignore_errors=True)

    def namen(self):
        return sorted(w["name"] for w in anlage.lade(self.daten)["wechselrichter"])

    def anmeldung(self, ergebnis):
        dienst = mock.Mock()
        dienst.zugang_pruefen.return_value = {"anmeldung": ergebnis, "hinweis": "abgelehnt" if ergebnis != "ok" else "ok"}
        return mock.patch.object(treiberregister, "dienst", lambda name: dienst)

    def test_alle_wechselrichter_mit_namen_und_leistung_der_dtu(self):
        r = gui._einbinden(self.daten, {"schluessel": KEY})
        self.assertEqual(r["neu"], 2)
        self.assertEqual(self.namen(), ["Dach", "Garage"])
        self.assertEqual({w["nennleistung_w"] for w in anlage.lade(self.daten)["wechselrichter"]}, {800})
        self.assertEqual(gui._einbinden(self.daten, {"schluessel": KEY})["neu"], 0)

    def test_falsches_passwort_speichert_und_bindet_nichts(self):
        with self.anmeldung("abgelehnt"), self.assertRaises(zugaenge.ZugangFehler):
            gui._einbinden(self.daten, {"schluessel": KEY, "benutzer": "admin", "passwort": "falsch"})
        self.assertEqual(self.namen(), [])
        self.assertFalse(zugaenge.gesetzt(KEY, zugaenge.pfad_fuer(self.daten))["gesetzt"])

    def test_richtiges_passwort_wird_gespeichert(self):
        with self.anmeldung("ok"):
            gui._einbinden(self.daten, {"schluessel": KEY, "benutzer": "admin", "passwort": "geheim-test"})
        self.assertTrue(zugaenge.gesetzt(KEY, zugaenge.pfad_fuer(self.daten))["gesetzt"])
        self.assertEqual(len(self.namen()), 2)

    def test_nur_gateways(self):
        with self.assertRaises(geraeteregister.RegisterFehler):
            gui._einbinden(self.daten, {"schluessel": "opendtu-wr:111111111111"})


    def test_dtu_werte_aus_der_letzten_zeile(self):
        import json, time
        from emm.kern import speicherorte
        p = speicherorte.datei(self.daten, "opendtu", gui._tag())
        os.makedirs(os.path.dirname(p), exist_ok=True)
        jetzt = time.time()
        with open(p, "w", encoding="utf-8") as f:
            f.write(json.dumps({"ts": jetzt, "erzeuger": [{"name": "Dach", "w": 312.4, "heute_wh": 1420, "erreichbar": True, "eingaenge": [{"w": 160}]}]}) + "\n")
        w = gui._dtu_werte(self.daten, jetzt + 1)["Dach"]
        self.assertEqual((w["w"], w["heute_wh"], w["eingaenge"][0]["w"]), (312.4, 1420, 160))
        self.assertEqual(gui._dtu_werte(self.daten, jetzt + 600), {})          # veraltete Werte werden nicht gezeigt


class AuchDirekt(unittest.TestCase):
    """Ein Gerät, das die Cloud und das Netz zeigen (gleiche Seriennummer), zählt beim direkten Zugang."""

    def test_nur_der_cloud_eintrag_ist_markiert(self):
        daten = tempfile.mkdtemp()
        try:
            geraeteregister.funde_eintragen(daten, geraeteregister.funde_cloud("anker", "Anker", [
                {"sn": "SNZAEHLER", "art": "zaehler", "name": "Smart Meter", "modell": "AE1X0"}, {"sn": "SNSPEICHER", "art": "speicher", "name": "Speicher", "modell": "X"}]))
            geraeteregister.funde_eintragen(daten, [geraeteregister.fund_modbus_zaehler({"ip": "192.0.2.30", "seriennr": "SNZAEHLER", "typ": "Smart Meter", "angebot": ["netzzaehler"]})])
            g = {x["schluessel"]: x["auch_direkt"] for x in geraeteregister.geraete(daten)}
            self.assertEqual({k for k, v in g.items() if v}, {"cloud:anker:SNZAEHLER"})
        finally:
            shutil.rmtree(daten, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
