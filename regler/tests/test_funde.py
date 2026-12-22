"""Funde im Geräteregister (Schritt 4a/4b): Typ und Generation, Eintragen ohne Dubletten, Nachführen bei IP-Wechsel, nicht eingerichtet = nicht schaltbar,
Entfernen, Einhängen der drei Suchen. Nichts davon schreibt an ein Gerät."""
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import adapter, anlage, geraeteregister as gr, lasten       # noqa: E402
from emm.oberflaeche import gui                                           # noqa: E402

def lies(pfad):
    with open(pfad, "rb") as f:
        return f.read()


EIN = [{"nr": 1, "belegt": True, "module": 4, "modul_wp": 400, "neigung_grad": 30, "azimut_grad": 180, "verschattung_prozent": 0}]
HYB = {"schluessel": "H1", "seriennr": "H1", "name": "Hybrid", "modell": "X3", "art": "hybrid", "ip": "192.0.2.1", "eingaenge": EIN, "transport": {"art": "rs485", "aktiv": True}}

DREI_EM_GEN1 = {"ip": "192.0.2.71", "mac": "AABBCC", "kennung": "shelly-aabbcc", "modell": "SHEM-3", "gen": 1, "fw": "1.14", "schutz": False,
                "unterstuetzt": False, "ausgaenge": [], "komponenten": [], "profil_modell": None}
PLUG_GEN2 = {"ip": "192.0.2.72", "mac": "DDEEFF", "kennung": "shellyplus1pm-ddeeff", "modell": "SNSW-001P16EU", "gen": 2, "fw": "1.4", "schutz": False,
             "unterstuetzt": True, "ausgaenge": [{"id": 0}], "komponenten": [{"komponente": "switch:0", "profil": "shelly-switch-pm"}],
             "profil_modell": {"name": "Shelly Plus 1PM", "geprueft": True}}
UNBEKANNT_GEN1 = {"ip": "192.0.2.73", "mac": "112233", "kennung": "shelly-112233", "modell": "SHSW-1", "gen": 1, "fw": None, "schutz": False,
                  "unterstuetzt": False, "ausgaenge": [], "komponenten": [], "profil_modell": None}
SENSOR_GEN2 = {"ip": "192.0.2.74", "mac": "445566", "kennung": "shellyht-445566", "modell": "SNSN-0013A", "gen": 2, "fw": None, "schutz": False,
               "unterstuetzt": False, "ausgaenge": [], "komponenten": [], "profil_modell": None}
DONGLE = {"ip": "192.0.2.9", "seriennr": "SN9", "modell": "X3-Hybrid G4", "art": "hybrid", "nennleistung_w": 8000}


class FundBauer(unittest.TestCase):
    def test_gen1_zaehler_ist_erkannt_und_bietet_netzzaehler(self):
        f = gr.fund_shelly(DREI_EM_GEN1)
        self.assertEqual((f["typ"], f["generation"], f["erkannt"], f["unterstuetzt"], f["angebot"]), ("Shelly 3EM", 1, True, True, ["netzzaehler"]))
        self.assertIsNone(f["grund"])

    def test_gen2_stecker_bietet_last_und_erzeuger(self):
        f = gr.fund_shelly(PLUG_GEN2)
        self.assertEqual((f["typ"], f["generation"], f["angebot"]), ("Shelly Plus 1PM", 2, ["erzeuger", "last"]))

    def test_unbekanntes_gen1_ist_nicht_erkannt_mit_grund(self):
        f = gr.fund_shelly(dict(UNBEKANNT_GEN1, modell="SHXX-9"))
        self.assertEqual((f["erkannt"], f["unterstuetzt"], f["angebot"]), (False, False, []))
        self.assertIn("Generation 1", f["grund"])
        self.assertEqual(f["name"], "SHXX-9")                              # ohne Typ steht das Modell der Meldung da

    def test_bekannte_modellkennung_bekommt_den_anzeigenamen(self):
        f = gr.fund_shelly(UNBEKANNT_GEN1)                                 # SHSW-1: Gen 1, wird (noch) nicht unterstützt, hat aber einen Namen
        self.assertEqual((f["typ"], f["name"], f["erkannt"], f["unterstuetzt"]), ("Shelly 1", "Shelly 1", True, False))
        self.assertIn("Generation 1", f["grund"])
        g2 = dict(PLUG_GEN2, modell="SNPL-00112EU", profil_modell=None)
        self.assertEqual(gr.fund_shelly(g2)["typ"], "Shelly Plus Plug S")

    def test_gen2_ohne_schalter_hat_grund(self):
        f = gr.fund_shelly(SENSOR_GEN2)
        self.assertFalse(f["unterstuetzt"])
        self.assertIn("kein Schalter", f["grund"])

    def test_dongle_und_rs485(self):
        f = gr.fund_dongle(DONGLE)
        self.assertEqual((f["schluessel"], f["weg"], f["adresse"], f["angebot"]), ("SN9", "modbus-tcp", "192.0.2.9", ["wechselrichter", "akku", "netzzaehler"]))
        r = gr.fund_rs485({"seriennr": "SN9", "art": "hybrid", "modell": "X3", "baud": 19200, "adresse": 1}, "ADA1")
        self.assertEqual((r["weg"], r["adresse"], r["angaben"]["baud"]), ("rs485", "ADA1", 19200))
        self.assertIsNone(gr.fund_rs485({"art": "hybrid"}, "ADA1"))        # ohne Seriennummer kein eindeutiger Fund


class FundRegister(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "konfig"))
        anlage._speichere(self.d, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "akku": {"kapazitaet_kwh": 22.0}, "wechselrichter": [dict(HYB)],
                                   "netzzaehler": {"quelle": "wr:H1"}})
        lasten._speichere(self.d, {"version": 1, "lasten": []})

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def ansicht(self):
        return {g["schluessel"]: g for g in gr.geraete(self.d)}

    def test_eintragen_wiederholt_ohne_dubletten_und_ip_wechsel_fuehrt_nach(self):
        gr.funde_eintragen(self.d, [gr.fund_shelly(PLUG_GEN2), gr.fund_shelly(DREI_EM_GEN1)])
        erste = self.ansicht()["shellyplus1pm-ddeeff"]["fund"]["gefunden"]
        umgezogen = dict(PLUG_GEN2, ip="192.0.2.99")
        gr.funde_eintragen(self.d, [gr.fund_shelly(umgezogen)])
        a = self.ansicht()
        self.assertEqual(sorted(a), ["shelly-aabbcc", "shellyplus1pm-ddeeff"])
        self.assertEqual(a["shellyplus1pm-ddeeff"]["fund"]["adresse"], "192.0.2.99")
        self.assertEqual(a["shellyplus1pm-ddeeff"]["fund"]["gefunden"], erste)      # „gefunden“ bleibt das erste Mal

    def test_dasselbe_geraet_ueber_zwei_wege_behaelt_beide_wege(self):
        gr.funde_eintragen(self.d, [gr.fund_dongle(DONGLE)])
        gr.funde_eintragen(self.d, [gr.fund_rs485({"seriennr": "SN9", "art": "hybrid", "modell": "X3", "baud": 19200, "adresse": 1}, "ADA1")])
        a = self.ansicht()
        self.assertEqual([k for k in a if k == "SN9"], ["SN9"])                                  # ein Gerät, nicht zwei
        self.assertEqual([(w["weg"], w["adresse"]) for w in a["SN9"]["wege"]], [("modbus-tcp", "192.0.2.9"), ("rs485", "ADA1")])
        gr.funde_eintragen(self.d, [gr.fund_dongle(dict(DONGLE, ip="192.0.2.19"))])               # IP-Wechsel auf demselben Weg ersetzt die Adresse
        w = {x["weg"]: x["adresse"] for x in self.ansicht()["SN9"]["wege"]}
        self.assertEqual(w, {"modbus-tcp": "192.0.2.19", "rs485": "ADA1"})

    def test_name_folgt_dem_besser_erkannten_typ_aber_nicht_dem_eigenen_namen(self):
        alt = gr.fund_shelly(dict(UNBEKANNT_GEN1, modell="SHSW-1", kennung="x1"))
        alt.update({"typ": None, "erkannt": False, "name": "SHSW-1"})       # so stand der Fund in beta.9
        gr.funde_eintragen(self.d, [alt])
        gr.funde_eintragen(self.d, [gr.fund_shelly(dict(UNBEKANNT_GEN1, kennung="x1"))])
        self.assertEqual(self.ansicht()["x1"]["name"], "Shelly 1")
        reg = gr.lade(self.d); reg["geraete"]["x1"]["name"] = "Mein Name"; gr._speichere(self.d, reg)
        gr.funde_eintragen(self.d, [gr.fund_shelly(dict(UNBEKANNT_GEN1, kennung="x1"))])
        self.assertEqual(self.ansicht()["x1"]["name"], "Mein Name")

    def test_fund_ist_nicht_eingerichtet_und_nicht_schaltbar(self):
        gr.funde_eintragen(self.d, [gr.fund_shelly(PLUG_GEN2)])
        g = self.ansicht()["shellyplus1pm-ddeeff"]
        self.assertFalse(g["eingerichtet"])
        self.assertTrue(all(f["eingerichtet"] is False and f["zustand"] == "inaktiv" for f in g["funktionen"]))
        for f in ("last", "erzeuger"):
            with self.assertRaises(gr.RegisterFehler):
                gr.schalten(self.d, "shellyplus1pm-ddeeff", f, True)
            with self.assertRaises(gr.RegisterFehler):
                gr.hinweis(self.d, "shellyplus1pm-ddeeff", f, True)

    def test_fund_aendert_die_konfigurationsdateien_nicht(self):
        vor = [lies(os.path.join(self.d, "konfig", n)) for n in ("anlage.json", "lasten.json")]
        gr.funde_eintragen(self.d, [gr.fund_shelly(PLUG_GEN2), gr.fund_dongle(DONGLE)])
        nach = [lies(os.path.join(self.d, "konfig", n)) for n in ("anlage.json", "lasten.json")]
        self.assertEqual(vor, nach)

    def test_entfernen_nur_nicht_eingerichtet_und_findet_wieder(self):
        gr.funde_eintragen(self.d, [gr.fund_shelly(PLUG_GEN2)])
        gr.entfernen(self.d, "shellyplus1pm-ddeeff")
        self.assertNotIn("shellyplus1pm-ddeeff", self.ansicht())
        gr.funde_eintragen(self.d, [gr.fund_shelly(PLUG_GEN2)])             # spätere Suche findet es wieder
        self.assertIn("shellyplus1pm-ddeeff", self.ansicht())
        gr.aufbauen(self.d)
        with self.assertRaises(gr.RegisterFehler):                          # eingerichtetes Gerät (steht in der Anlage)
            gr.entfernen(self.d, "H1")
        with self.assertRaises(gr.RegisterFehler):
            gr.entfernen(self.d, "gibtsnicht")

    def test_geraet_in_der_anlage_oder_mit_aktiver_funktion_wird_nicht_entfernt(self):
        gr.aufbauen(self.d)
        anlage_h = dict(HYB, schluessel="P1", seriennr="P1", name="PRO", art="pro")
        a = anlage.lade(self.d); a["wechselrichter"].append(anlage_h); anlage._speichere(self.d, a)
        gr.aufbauen(self.d)
        with self.assertRaises(gr.RegisterFehler):
            gr.entfernen(self.d, "P1")                                      # aktiv und in der Anlage

    def test_deaktiviertes_geraet_nur_in_der_sicherung_laesst_sich_entfernen(self):
        gr.aufbauen(self.d)
        anlage_h = dict(HYB, schluessel="P1", seriennr="P1", name="PRO", art="pro")
        a = anlage.lade(self.d); a["wechselrichter"].append(anlage_h); anlage._speichere(self.d, a)
        gr.aufbauen(self.d)
        gr.schalten(self.d, "P1", "wechselrichter", False)                  # jetzt nur noch in der Sicherung
        gr.entfernen(self.d, "P1")
        self.assertNotIn("P1", gr.lade(self.d)["geraete"])

    def test_zaehler_mit_bekannter_ip_wird_zusammengefuehrt(self):
        a = anlage.lade(self.d); a["shelly_zaehler"] = [{"ip": "192.0.2.71", "name": "Netzzähler"}]; anlage._speichere(self.d, a)
        gr.aufbauen(self.d)
        gr.funde_eintragen(self.d, [gr.fund_shelly(DREI_EM_GEN1)])
        ansicht = self.ansicht()
        self.assertIn("shelly-zaehler:192.0.2.71", ansicht)
        self.assertNotIn("shelly-aabbcc", ansicht)                          # kein zweiter Eintrag für denselben Zähler
        self.assertEqual(ansicht["shelly-zaehler:192.0.2.71"]["fund"]["typ"], "Shelly 3EM")
        self.assertTrue(ansicht["shelly-zaehler:192.0.2.71"]["eingerichtet"])
        gr.schalten(self.d, "shelly-zaehler:192.0.2.71", "netzzaehler", True)      # eingerichteter Zähler lässt sich wählen
        self.assertEqual(anlage.lade(self.d)["netzzaehler"]["quelle"], "shelly:192.0.2.71")

    def test_fund_vor_dem_aufbau_verliert_die_kapazitaet_nicht(self):
        d2 = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d2, "konfig"))
            anlage._speichere(d2, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "akku": {"kapazitaet_kwh": 22.0}, "wechselrichter": [dict(HYB)]})
            lasten._speichere(d2, {"version": 1, "lasten": []})
            gr.funde_eintragen(d2, [gr.fund_dongle(DONGLE)])                # Fund zuerst (anderes Gerät)
            gr.aufbauen(d2)
            self.assertEqual(gr.akku_paket(d2)["kapazitaet_kwh"], 22.0)
            self.assertEqual([a["schluessel"] for a in gr.akku_paket(d2)["akkus"]], ["H1"])   # Fund ohne Einrichtung steht nicht im Akkupaket
        finally:
            shutil.rmtree(d2, ignore_errors=True)

    def test_ansicht_nennt_typ_generation_und_grund(self):
        gr.funde_eintragen(self.d, [gr.fund_shelly(UNBEKANNT_GEN1)])
        f = self.ansicht()["shelly-112233"]["fund"]
        self.assertEqual((f["erkannt"], f["typ"], f["generation"], f["unterstuetzt"]), (True, "Shelly 1", 1, False))   # bekannter Name, aber Gen 1 wird nicht unterstützt
        self.assertIn("Generation 1", f["grund"])


class SuchenTragenEin(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "konfig"))

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def schluessel(self):
        return sorted(gr.lade(self.d)["geraete"])

    def test_shelly_suche(self):
        lasten._funde_melden(self.d, [PLUG_GEN2, DREI_EM_GEN1])
        self.assertEqual(self.schluessel(), ["shelly-aabbcc", "shellyplus1pm-ddeeff"])

    def test_dongle_suche(self):
        anlage._funde_melden(self.d, [DONGLE])
        self.assertEqual(self.schluessel(), ["SN9"])
        anlage._funde_melden(None, [DONGLE])                               # ohne Datenordner: nichts, kein Fehler

    def test_rs485_suche(self):
        adapter._fund_melden(self.d, {"seriennr": "SN7", "art": "hybrid", "modell": "X3", "baud": 19200}, "ADA1")
        adapter._fund_melden(self.d, {"art": "hybrid"}, "ADA1")            # ohne Seriennummer: kein Eintrag
        adapter._fund_melden(self.d, None, "ADA1")
        self.assertEqual(self.schluessel(), ["SN7"])

    def test_fehler_beim_eintragen_stoert_die_suche_nicht(self):
        datei = os.path.join(self.d, "keinordner")
        open(datei, "w").close()                                            # „Datenordner“ ist eine Datei: Schreiben scheitert
        lasten._funde_melden(datei, [PLUG_GEN2])
        anlage._funde_melden(datei, [DONGLE])
        adapter._fund_melden(datei, {"seriennr": "S", "art": "hybrid"}, "A")

    def test_dongle_suche_laeuft_mit_datenordner_durch(self):
        # `_suche_lauf` ohne erreichbaren Dongle: keine Funde, aber der Ablauf endet sauber und rührt das Register nicht an
        anlage._suche_lauf("127.0.0.1/32", self.d)
        self.assertEqual(self.schluessel(), [])


class FundeGui(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.daten, "konfig"))
        anlage._speichere(self.daten, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "akku": {"kapazitaet_kwh": 22.0}, "wechselrichter": [dict(HYB)]})
        lasten._speichere(self.daten, {"version": 1, "lasten": []})
        gr.funde_eintragen(self.daten, [gr.fund_shelly(PLUG_GEN2), gr.fund_shelly(UNBEKANNT_GEN1)])
        gui.Handler.daten = self.daten
        gui.Handler.anmeldung = False
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gui.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.basis = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.daten, ignore_errors=True)

    def get(self, pfad):
        with urllib.request.urlopen(self.basis + pfad, timeout=5) as r:
            return json.loads(r.read())

    def post(self, pfad, d):
        r = urllib.request.Request(self.basis + pfad, data=json.dumps(d).encode(), headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(r, timeout=5) as a:
                return a.status, json.loads(a.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_liste_zeigt_funde_mit_angaben(self):
        g = {x["schluessel"]: x for x in self.get("/api/geraete")["geraete"]}
        self.assertFalse(g["shellyplus1pm-ddeeff"]["eingerichtet"])
        self.assertEqual((g["shelly-112233"]["fund"]["typ"], g["shelly-112233"]["fund"]["unterstuetzt"]), ("Shelly 1", False))
        self.assertTrue(g["H1"]["eingerichtet"])

    def test_entfernen_braucht_bestaetigung_und_gilt_nur_fuer_funde(self):
        self.assertEqual(self.post("/api/geraete/entfernen", {"schluessel": "shelly-112233"})[0], 400)
        self.assertEqual(self.post("/api/geraete/entfernen", {"schluessel": "shelly-112233", "bestaetigt": "ja"})[0], 400)
        self.assertEqual(self.post("/api/geraete/entfernen", {"schluessel": "H1", "bestaetigt": True})[0], 400)       # eingerichtet
        self.assertEqual(self.post("/api/geraete/entfernen", {"schluessel": "shelly-112233", "bestaetigt": True})[0], 200)
        self.assertNotIn("shelly-112233", {x["schluessel"] for x in self.get("/api/geraete")["geraete"]})

    def test_schalten_eines_fundes_wird_abgelehnt(self):
        code, r = self.post("/api/geraete/schalten", {"schluessel": "shellyplus1pm-ddeeff", "funktion": "last", "aktiv": True, "bestaetigt": True})
        self.assertEqual(code, 400)
        self.assertIn("noch nicht eingerichtet", r["fehler"])

    def test_seite_hat_filter_gruppen_und_zeigt_in_der_karte_nur_eingerichtete(self):
        with urllib.request.urlopen(self.basis + "/einstellungen", timeout=5) as r:
            seite = r.read().decode("utf-8")
        for text in ('id="h-filter"', "Nicht einrichtbar oder Typ unbekannt", "Alle \" + nein.length + \" ausblenden", "Als gesehen markieren", "/api/geraete/fund_status", "noch nicht eingerichtet: unter", "Gleiches Gerät, mehrere Wege"):
            self.assertIn(text, seite)

    def test_seite_kennt_entfernen_und_fundangaben(self):
        with urllib.request.urlopen(self.basis + "/einstellungen", timeout=5) as r:
            seite = r.read().decode("utf-8")
        for text in ("/api/geraete/entfernen", "nicht eingerichtet", "nicht erkannt", "gefunden: "):
            self.assertIn(text, seite)


if __name__ == "__main__":
    unittest.main()
