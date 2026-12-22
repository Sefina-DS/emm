"""Einrichten aus einem Fund (Schritt 4c): Wechselrichter (Dongle und RS485), Shelly als Erzeuger, als Last und als Zähler. Es wird nichts an ein Gerät gesendet,
kein Ausgang geschaltet, eine Last kommt ohne Freigabe, ein Zähler wird nicht von selbst Netzzähler; Fehler rollen alles zurück."""
import http.server
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import anlage, geraeteregister as gr, lasten, netzzaehler        # noqa: E402
from emm.oberflaeche import gui                                                  # noqa: E402

EIN = [{"nr": 1, "belegt": True, "module": 4, "modul_wp": 400, "neigung_grad": 30, "azimut_grad": 180, "verschattung_prozent": 0}]
HYB = {"schluessel": "H1", "seriennr": "H1", "name": "Hybrid", "modell": "X3", "art": "hybrid", "ip": "192.0.2.1", "eingaenge": EIN, "transport": {"art": "rs485", "aktiv": True}}
EM3 = {"ip": "192.0.2.71", "mac": "AABBCC", "kennung": "shelly-aabbcc", "modell": "SHEM-3", "gen": 1, "unterstuetzt": False, "ausgaenge": [], "komponenten": [], "profil_modell": None}
PLUG = {"ip": "192.0.2.72", "mac": "DDEEFF", "kennung": "shellyplus1pm-ddeeff", "modell": "SNSW-001P16EU", "gen": 2, "unterstuetzt": True, "ausgaenge": [{"id": 0}],
        "komponenten": [{"komponente": "switch:0", "profil": "shelly-switch-pm"}], "profil_modell": {"name": "Shelly Plus 1PM", "geprueft": True}}
OLD1 = {"ip": "192.0.2.73", "mac": "112233", "kennung": "shelly-112233", "modell": "SHSW-1", "gen": 1, "unterstuetzt": False, "ausgaenge": [], "komponenten": [], "profil_modell": None}
DONGLE = {"ip": "192.0.2.9", "seriennr": "SN9", "modell": "X3-Hybrid G4", "art": "hybrid", "nennleistung_w": 8000}


def lies(pfad):
    with open(pfad, "rb") as f:
        return f.read()


class Einrichten(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "konfig"))
        anlage._speichere(self.d, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "akku": {"kapazitaet_kwh": 22.0}, "wechselrichter": [dict(HYB)],
                                   "netzzaehler": {"quelle": "wr:H1"}})
        lasten._speichere(self.d, {"version": 1, "lasten": []})
        gr.aufbauen(self.d)
        gr.funde_eintragen(self.d, [gr.fund_shelly(EM3), gr.fund_shelly(PLUG), gr.fund_shelly(OLD1), gr.fund_dongle(DONGLE),
                                    gr.fund_rs485({"seriennr": "SN7", "art": "pro", "modell": "X3-PRO", "baud": 19200, "adresse": 1, "nennleistung_w": 5000}, "ADA1")])
        # Einrichten darf nie eine Netzverbindung aufbauen
        p = mock.patch.object(socket, "create_connection", side_effect=AssertionError("Netzverbindung beim Einrichten"))
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def z(self, k, f):
        return gr.zustand(self.d, k, f)

    def test_wechselrichter_ueber_dongle(self):
        r = gr.einrichten(self.d, "SN9", "wechselrichter", name="Zweiter")
        w = next(x for x in anlage.lade(self.d)["wechselrichter"] if x["schluessel"] == "SN9")
        self.assertEqual((w["name"], w["transport"]["art"], w["transport"]["host"], w["nennleistung_w"], w["nennleistung_quelle"]), ("Zweiter", "modbus-tcp", "192.0.2.9", 8000, "Dongle"))
        self.assertEqual(r["schluessel"], "SN9")
        self.assertEqual(self.z("SN9", "wechselrichter"), "aktiv")
        self.assertTrue(gr.geraete(self.d)[[g["schluessel"] for g in gr.geraete(self.d)].index("SN9")]["eingerichtet"])
        self.assertEqual(anlage.lade(self.d)["netzzaehler"]["quelle"], "wr:H1")      # Netzzähler unverändert

    def test_wechselrichter_ueber_rs485(self):
        gr.einrichten(self.d, "SN7", "wechselrichter")
        w = next(x for x in anlage.lade(self.d)["wechselrichter"] if x["schluessel"] == "SN7")
        self.assertEqual((w["transport"]["art"], w["transport"]["adapter"], w["transport"]["baud"], w["nennleistung_quelle"]), ("rs485", "ADA1", 19200, "RS485"))
        self.assertIsNone(w["ip"])

    def test_zaehler_wird_eingerichtet_aber_nicht_netzzaehler(self):
        r = gr.einrichten(self.d, "shelly-aabbcc", "netzzaehler", name="Haus-Zähler")
        self.assertEqual(r["schluessel"], "shelly-zaehler:192.0.2.71")
        a = anlage.lade(self.d)
        self.assertEqual(a["shelly_zaehler"][0]["ip"], "192.0.2.71")
        self.assertEqual(a["shelly_zaehler"][0]["name"], "Haus-Zähler")
        self.assertEqual(a["netzzaehler"]["quelle"], "wr:H1")                          # bleibt, bis bestätigt
        ansicht = {g["schluessel"]: g for g in gr.geraete(self.d)}
        self.assertNotIn("shelly-aabbcc", ansicht)                                      # der Fund ist in den Zähler-Eintrag übergegangen
        z = ansicht["shelly-zaehler:192.0.2.71"]
        self.assertEqual((z["eingerichtet"], z["fund"]["typ"], z["fund"]["generation"]), (True, "Shelly 3EM", 1))
        self.assertEqual(self.z("shelly-zaehler:192.0.2.71", "netzzaehler"), "inaktiv")
        kand = [k["id"] for k in netzzaehler.kandidaten(self.d, anlage.lade(self.d), [])]
        self.assertIn("shelly:192.0.2.71", kand)                                        # steht als wählbarer Zähler da
        # danach bewusst zum Netzzähler machen (mit Hinweis), der bisherige wird inaktiv
        self.assertIn("bisherige Netzzähler wird inaktiv", gr.hinweis(self.d, "shelly-zaehler:192.0.2.71", "netzzaehler", True))
        gr.schalten(self.d, "shelly-zaehler:192.0.2.71", "netzzaehler", True)
        self.assertEqual(anlage.lade(self.d)["netzzaehler"]["quelle"], "shelly:192.0.2.71")
        self.assertEqual(self.z("H1", "netzzaehler"), "inaktiv")

    def test_last_ohne_freigabe_und_rollenausschluss(self):
        gr.einrichten(self.d, "shellyplus1pm-ddeeff", "last", name="Boiler")
        x = lasten.lade(self.d)["lasten"][0]
        self.assertEqual((x["schluessel"], x["name"], x["ip"], x["nennleistung_w"]), ("shellyplus1pm-ddeeff#0", "Boiler", "192.0.2.72", None))
        self.assertNotIn("freigabe", x)
        self.assertEqual(self.z("shellyplus1pm-ddeeff", "last"), "aktiv")
        with self.assertRaises(gr.RegisterFehler) as e:
            gr.einrichten(self.d, "shellyplus1pm-ddeeff", "erzeuger")
        self.assertIn("Last oder Erzeuger", str(e.exception))
        with self.assertRaises(gr.RegisterFehler):                                       # schon eingerichtet
            gr.einrichten(self.d, "shellyplus1pm-ddeeff", "last")

    def test_erzeuger_mit_nennleistung(self):
        gr.einrichten(self.d, "shellyplus1pm-ddeeff", "erzeuger", name="Balkon", nennleistung_w=800)
        w = next(x for x in anlage.lade(self.d)["wechselrichter"] if x["art"] == "shelly")
        self.assertEqual((w["schluessel"], w["abfrage"], w["nennleistung_w"], w["ip"], w["kennung"]), ("shellyplus1pm-ddeeff#switch:0", "/rpc/Switch.GetStatus?id=0", 800, "192.0.2.72", "shellyplus1pm-ddeeff"))
        self.assertEqual(self.z("shellyplus1pm-ddeeff", "erzeuger"), "aktiv")
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, "shellyplus1pm-ddeeff", "last")

    def test_nicht_unterstuetzt_unbekannt_und_ohne_fund(self):
        with self.assertRaises(gr.RegisterFehler) as e:
            gr.einrichten(self.d, "shelly-112233", "last")
        self.assertIn("nicht", str(e.exception))
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, "shelly-aabbcc", "last")                              # bietet nur Netzzähler
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, "gibtsnicht", "last")
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, "H1", "wechselrichter")                               # eingerichtet, kein Fund
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, "shelly-aabbcc", "haushaltszaehler")

    def test_ct_netzmessung_gehoert_zum_wechselrichter(self):
        with self.assertRaises(gr.RegisterFehler) as e:
            gr.einrichten(self.d, "SN9", "netzzaehler")
        self.assertIn("zuerst den Wechselrichter", str(e.exception))

    def test_fehler_rollt_zurueck(self):
        a = anlage.lade(self.d); a["shelly_zaehler"] = [{"ip": "192.0.2.99", "name": "Haus-Zähler"}]; anlage._speichere(self.d, a)
        vor = [lies(os.path.join(self.d, "konfig", n)) for n in ("anlage.json", "lasten.json", "geraete.json")]
        with self.assertRaises(anlage.AnlageFehler):                                     # Name schon vergeben
            gr.einrichten(self.d, "shelly-aabbcc", "netzzaehler", name="Haus-Zähler")
        nach = [lies(os.path.join(self.d, "konfig", n)) for n in ("anlage.json", "lasten.json", "geraete.json")]
        self.assertEqual(vor, nach)
        with self.assertRaises(anlage.AnlageFehler):                                     # Name des Wechselrichters schon vergeben
            gr.einrichten(self.d, "SN9", "wechselrichter", name="Hybrid")
        self.assertEqual(self.z("SN9", "wechselrichter"), "inaktiv")

    def test_zaehler_zweimal_oder_mit_falscher_ip(self):
        gr.einrichten(self.d, "shelly-aabbcc", "netzzaehler")
        with self.assertRaises(anlage.AnlageFehler):
            anlage.shelly_zaehler_hinzufuegen(self.d, "192.0.2.71")
        with self.assertRaises(anlage.AnlageFehler):
            anlage.shelly_zaehler_hinzufuegen(self.d, "kein-ip")

    def test_gesicherte_last_wird_nicht_neu_eingerichtet(self):
        gr.einrichten(self.d, "shellyplus1pm-ddeeff", "last")
        gr.schalten(self.d, "shellyplus1pm-ddeeff", "last", False)
        with self.assertRaises(gr.RegisterFehler) as e:
            gr.einrichten(self.d, "shellyplus1pm-ddeeff", "last")
        self.assertIn("schon eingerichtet", str(e.exception))


class EinrichtenGui(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.daten, "konfig"))
        anlage._speichere(self.daten, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "akku": {"kapazitaet_kwh": 22.0}, "wechselrichter": [dict(HYB)]})
        lasten._speichere(self.daten, {"version": 1, "lasten": []})
        gr.funde_eintragen(self.daten, [gr.fund_shelly(EM3), gr.fund_shelly(OLD1)])
        gui.Handler.daten = self.daten
        gui.Handler.anmeldung = False
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gui.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.basis = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.daten, ignore_errors=True)

    def post(self, pfad, d):
        r = urllib.request.Request(self.basis + pfad, data=json.dumps(d).encode(), headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(r, timeout=5) as a:
                return a.status, json.loads(a.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_zaehler_einrichten_ueber_die_schnittstelle(self):
        code, r = self.post("/api/geraete/einrichten", {"schluessel": "shelly-aabbcc", "funktion": "netzzaehler", "name": "Netz Haus"})
        self.assertEqual((code, r["ok"], r["schluessel"]), (200, True, "shelly-zaehler:192.0.2.71"))
        self.assertEqual(anlage.lade(self.daten)["shelly_zaehler"][0]["name"], "Netz Haus")
        self.assertNotIn("netzzaehler", anlage.lade(self.daten))

    def test_seite_hat_fenster_und_keine_alten_suchkarten(self):
        with urllib.request.urlopen(self.basis + "/einstellungen", timeout=5) as r:
            seite = r.read().decode("utf-8")
        for text in ('id="hinzufenster"', "/api/geraete/einrichten", "/api/geraete/suche_starten", "/api/geraete/suchauswahl", "Geräte suchen", "Als "):
            self.assertIn(text, seite)
        for text in ("Shellys im Netz (WLAN)", "/api/lasten/suchen", "/api/einstellungen/adapter_suchen"):          # die Einzelknöpfe gibt es nicht mehr (eine Suche für alles)
            self.assertNotIn(text, seite)
        for text in ('id="ez-suchen"', 'id="l-suchen"', 'id="suchen"', "Shellys im Netz suchen</h2>", "Shelly als Erzeuger hinzufügen"):
            self.assertNotIn(text, seite)

    def test_adapter_erkennen_traegt_ein_ohne_zu_senden(self):
        from emm.kern import adapter
        g = {"seriennr": "SN5", "art": "pro", "modell": "X3-PRO", "baud": 9600, "adresse": 1}
        with mock.patch.object(adapter, "gefundenes_geraet", return_value=g):
            self.assertEqual(gr.adapter_erkennen(self.daten, "ADA5"), "SN5")
        with mock.patch.object(adapter, "gefundenes_geraet", return_value=None):
            with self.assertRaises(gr.RegisterFehler):
                gr.adapter_erkennen(self.daten, "ADA5")
        f = {x["schluessel"]: x for x in gr.geraete(self.daten)}["SN5"]["fund"]
        self.assertEqual((f["weg"], f["adresse"]), ("rs485", "ADA5"))

    def test_fehler_wird_400(self):
        self.assertEqual(self.post("/api/geraete/einrichten", {"schluessel": "shelly-112233", "funktion": "last"})[0], 400)
        self.assertEqual(self.post("/api/geraete/einrichten", {"schluessel": "nix", "funktion": "last"})[0], 400)


if __name__ == "__main__":
    unittest.main()
