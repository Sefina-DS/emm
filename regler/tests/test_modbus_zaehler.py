"""Modbus-Zähler (EM24): Suche, Fund im Register, Einrichten, Rolle „Erzeugungszähler“ mit Verweis auf einen Erzeuger; nur gegen einen simulierten Zähler."""
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from emm.kern import anlage, geraeteregister as gr, lasten, modbus_suche      # noqa: E402
from emm.oberflaeche import gui                                               # noqa: E402
from modbus_attrappe import Attrappe, em24_register                           # noqa: E402

EIN = [{"nr": 1, "belegt": True, "module": 4, "modul_wp": 400, "neigung_grad": 30, "azimut_grad": 180, "verschattung_prozent": 0}]
HYB = {"schluessel": "H1", "seriennr": "H1", "name": "Hybrid", "modell": "X3", "art": "hybrid", "ip": "192.0.2.1", "eingaenge": EIN, "transport": {"art": "rs485", "aktiv": True}}
PROBE = {"typ": "Carlo Gavazzi EM24", "modell": "EM24DINAV23XE1PFA", "seriennr": "BX00000000001", "firmware": "1.0.30", "unit": 1, "port": 502, "ip": "192.0.2.50"}
KEY = "modbus-zaehler:BX00000000001"


def warte_suche():
    for _ in range(200):
        if not modbus_suche.suche_status()["laeuft"]:
            return
        time.sleep(0.05)
    raise AssertionError("Suche endet nicht")


class Basis(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "konfig"))
        anlage._speichere(self.d, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "akku": {"kapazitaet_kwh": 22.0}, "wechselrichter": [dict(HYB)],
                                   "netzzaehler": {"quelle": "wr:H1"}})
        lasten._speichere(self.d, {"version": 1, "lasten": []})

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def ansicht(self):
        return {g["schluessel"]: g for g in gr.geraete(gr.aufbauen(self.d) and self.d)}


class Suche(Basis):
    def setUp(self):
        super().setUp()
        self.a = Attrappe(em24_register())
        self._port = modbus_suche.PORT
        modbus_suche.PORT = self.a.port                               # die Attrappe lauscht nicht auf 502

    def tearDown(self):
        modbus_suche.PORT = self._port
        self.a.stop()
        super().tearDown()

    def test_suche_findet_den_zaehler_und_traegt_ihn_als_fund_ein(self):
        self.assertTrue(modbus_suche.suche_starten(self.d, "127.0.0.1/32"))
        warte_suche()
        s = modbus_suche.suche_status()
        self.assertEqual((s["fehler"], len(s["ergebnis"]), s["offene_ports"]), (None, 1, 1))
        self.assertEqual((s["ergebnis"][0]["seriennr"], s["ergebnis"][0]["ip"]), ("BX00000000001", "127.0.0.1"))
        f = gr.lade(self.d)["geraete"][KEY]["fund"]
        self.assertEqual((f["weg"], f["adresse"], f["typ"], f["unterstuetzt"], f["angebot"]), ("modbus-tcp", "127.0.0.1", "Carlo Gavazzi EM24", True, ["netzzaehler", "erzeuger"]))
        self.assertEqual(self.a.schreibversuche, 0)
        self.assertEqual(anlage.lade(self.d).get("modbus_zaehler"), None)       # nur gefunden, nichts eingerichtet

    def test_offener_port_ohne_bekanntes_geraet_wird_nur_aufgezaehlt(self):
        self.a.stop()
        self.a = Attrappe({0: 1})
        modbus_suche.PORT = self.a.port
        modbus_suche.suche_starten(self.d, "127.0.0.1/32")
        warte_suche()
        s = modbus_suche.suche_status()
        self.assertEqual((len(s["ergebnis"]), len(s["unbekannt"]), s["offene_ports"]), (0, 1, 1))
        (k, g), = gr.lade(self.d)["geraete"].items()
        self.assertEqual(k, "modbus-geraet:127.0.0.1")
        self.assertEqual(g["angebot"], [])
        self.assertFalse(gr.ansicht(self.d)[k]["fund"]["unterstuetzt"] if hasattr(gr, "ansicht") else False)
        gr.entfernen(self.d, k)                                                  # Unbekanntes lässt sich aus der Liste nehmen
        self.assertEqual(gr.lade(self.d)["geraete"], {})

    def test_unbekanntes_modbus_geraet_mit_bekannter_adresse_wird_ausgeblendet(self):
        gr.funde_eintragen(self.d, [{"schluessel": "shelly1pmg4-aa", "art": "shelly", "weg": "http", "adresse": "127.0.0.1", "name": "Shelly 1PM Gen4", "modell": "S4SW-001P16EU",
                                      "typ": "Shelly 1PM Gen4", "generation": 4, "erkannt": True, "angebot": ["last"], "unterstuetzt": True, "grund": None, "angaben": {}}])
        self.a.stop()
        self.a = Attrappe({0: 1})
        modbus_suche.PORT = self.a.port
        modbus_suche.suche_starten(self.d, "127.0.0.1/32")
        warte_suche()
        s = modbus_suche.suche_status()
        self.assertEqual((len(s["unbekannt"]), s["offene_ports"]), (0, 1))
        self.assertEqual(list(gr.lade(self.d)["geraete"]), ["shelly1pmg4-aa"])
        gr.funde_eintragen(self.d, [gr.fund_modbus_zaehler({"ip": "127.0.0.1", "unbekannt": True})])      # auch direkt nicht noch einmal
        self.assertEqual(list(gr.lade(self.d)["geraete"]), ["shelly1pmg4-aa"])

    def test_ungueltiges_netz_und_fehlerhafte_probe(self):
        with self.assertRaises(modbus_suche.SucheFehler):
            modbus_suche.suche_starten(self.d, "kein netz")
        def kaputt(host, port):
            raise RuntimeError("Probe kaputt")
        modbus_suche.PROBEN.insert(0, kaputt)
        try:
            modbus_suche.suche_starten(self.d, "127.0.0.1/32")
            warte_suche()
            self.assertEqual(len(modbus_suche.suche_status()["ergebnis"]), 1)  # die nächste Probe findet ihn trotzdem
        finally:
            modbus_suche.PROBEN.remove(kaputt)


class GatewayEntfernen(Basis):
    def eintragen(self):
        probe = dict(PROBE, teilgeraete=[{"unit": 101, "typ": "pvinverter", "name": "PV", "beschreibung": "PV-Wechselrichter", "angebot": ["erzeuger"]},
                                         {"unit": 50, "typ": "acload", "name": "Last", "beschreibung": "AC-Last", "angebot": []}], treiber="victron-gx")
        gr.funde_eintragen(self.d, gr.funde_modbus(probe))
        gr.aufbauen(self.d)

    def test_entfernt_das_gateway_mit_allem_dahinter(self):
        self.eintragen()
        a = anlage.lade(self.d)                                              # bekannter Zähler, aber nicht der gewählte Netzzähler
        a["modbus_zaehler"] = [{"ip": "192.0.2.50", "port": 502, "unit": 31, "seriennr": "BX00000000001", "name": "GX", "treiber": "victron-gx"}]
        anlage._speichere(self.d, a)
        self.assertTrue(anlage.lade(self.d).get("modbus_zaehler"))
        gr.entfernen(self.d, KEY)
        self.assertFalse([k for k in gr.lade(self.d)["geraete"] if k == KEY or k.startswith("gateway:")])
        self.assertFalse(anlage.lade(self.d).get("modbus_zaehler"))
        self.assertEqual(anlage.lade(self.d)["netzzaehler"]["quelle"], "wr:H1")

    def test_aktive_funktion_dahinter_verhindert_das_entfernen(self):
        self.eintragen()
        gr.einrichten(self.d, "gateway:BX00000000001:101:pvinverter", "erzeuger", name="Dach", nennleistung_w=800)
        with self.assertRaisesRegex(gr.RegisterFehler, "Erst ausbinden"):
            gr.entfernen(self.d, KEY)
        self.assertIn(KEY, gr.lade(self.d)["geraete"])


class Erzeuger(Basis):
    def eintragen(self):
        gr.funde_eintragen(self.d, [gr.fund_modbus_zaehler(PROBE)])

    def wr(self):
        return [w for w in anlage.lade(self.d)["wechselrichter"] if w.get("art") == "modbus-zaehler"]

    def test_fund_bietet_netzzaehler_und_erzeuger_an(self):
        self.eintragen()
        a = self.ansicht()[KEY]
        self.assertFalse(a["eingerichtet"])
        self.assertEqual(sorted((f["funktion"], f["zustand"]) for f in a["funktionen"]), [("erzeuger", "inaktiv"), ("netzzaehler", "inaktiv")])

    @staticmethod
    def fkt(ansicht, name):
        return next(f["zustand"] for f in ansicht["funktionen"] if f["funktion"] == name)

    def test_einrichten_legt_den_erzeuger_wie_ein_shelly_plug_an(self):
        self.eintragen()
        r = gr.einrichten(self.d, KEY, "erzeuger", name="Growatt", nennleistung_w=8000)
        self.assertEqual(r["schluessel"], KEY)
        (e,) = self.wr()
        self.assertEqual((e["schluessel"], e["name"], e["ip"], e["port"], e["unit"], e["vorzeichen"], e["nennleistung_w"]), (KEY, "Growatt", "192.0.2.50", 502, 1, "auto", 8000))
        self.assertEqual(e["eingaenge"], [{"nr": 1, "belegt": True, "module": None, "modul_wp": None, "neigung_grad": None, "azimut_grad": None, "verschattung_prozent": 0}])
        a = self.ansicht()[KEY]
        self.assertEqual((a["eingerichtet"], self.fkt(a, "erzeuger")), (True, "aktiv"))
        self.assertEqual(anlage.lade(self.d)["netzzaehler"]["quelle"], "wr:H1")        # der Netzzähler bleibt unberührt
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, KEY, "erzeuger")                                      # nicht zweimal

    def test_standardname_und_doppelter_name(self):
        self.eintragen()
        gr.einrichten(self.d, KEY, "erzeuger")
        self.assertEqual(self.wr()[0]["name"], "Carlo Gavazzi EM24 (Erzeuger)")
        gr.schalten(self.d, KEY, "erzeuger", False)
        d = anlage.lade(self.d)
        d["wechselrichter"].append(dict(HYB, schluessel="H2", seriennr="H2", name="Neu"))
        anlage._speichere(self.d, d)
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, KEY, "erzeuger", name="Neu")                          # inaktiv, aber gesichert: gilt als eingerichtet

    def test_name_schon_vergeben_laesst_dateien_unveraendert(self):
        self.eintragen()
        vorher, reg_vorher = anlage.lade(self.d), gr.lade(self.d)
        with self.assertRaises(anlage.AnlageFehler):
            gr.einrichten(self.d, KEY, "erzeuger", name="Hybrid")
        self.assertEqual((anlage.lade(self.d), gr.lade(self.d)), (vorher, reg_vorher))

    def test_deaktivieren_sichert_und_aktivieren_stellt_wieder_her(self):
        self.eintragen()
        gr.einrichten(self.d, KEY, "erzeuger", name="Growatt")
        d = anlage.lade(self.d)
        for w in d["wechselrichter"]:
            if w["schluessel"] == KEY:
                w["eingaenge"][0].update(module=10, modul_wp=400, neigung_grad=30, azimut_grad=180)
        anlage._speichere(self.d, d)
        self.assertIn("Summen", gr.hinweis(self.d, KEY, "erzeuger", False))
        gr.schalten(self.d, KEY, "erzeuger", False)
        self.assertEqual(self.wr(), [])
        self.assertEqual(self.fkt(self.ansicht()[KEY], "erzeuger"), "inaktiv")
        self.assertTrue(self.ansicht()[KEY]["eingerichtet"])                           # bleibt stehen (gesichert)
        gr.schalten(self.d, KEY, "erzeuger", True)
        (e,) = self.wr()
        self.assertEqual((e["name"], e["eingaenge"][0]["module"]), ("Growatt", 10))    # Platten und Name sind zurück

    def test_zaehler_laesst_sich_entfernen_und_wird_wieder_gefunden(self):
        self.eintragen()
        gr.einrichten(self.d, KEY, "erzeuger", name="Growatt")
        with self.assertRaises(gr.RegisterFehler):
            gr.entfernen(self.d, KEY)                                                    # solange er aktiv ist, nicht
        gr.schalten(self.d, KEY, "erzeuger", False)
        gr.entfernen(self.d, KEY)
        self.assertNotIn(KEY, gr.lade(self.d)["geraete"])
        self.assertEqual(self.wr(), [])
        self.eintragen()                                                                 # eine spätere Suche findet ihn wieder
        self.assertFalse(self.ansicht()[KEY]["eingerichtet"])

    def test_zaehler_entfernen_ueber_den_wechselrichter_eintrag(self):
        self.eintragen()
        gr.einrichten(self.d, KEY, "erzeuger", name="Growatt")
        anlage.entfernen(self.d, KEY)                                                    # wie im Gerätefenster
        gr.aufbauen(self.d)
        self.assertEqual(self.wr(), [])
        a = self.ansicht()[KEY]
        self.assertEqual((a["eingerichtet"], self.fkt(a, "erzeuger")), (False, "inaktiv"))
        gr.entfernen(self.d, KEY)
        self.assertNotIn(KEY, gr.lade(self.d)["geraete"])

    def test_summen_zaehlen_den_erzeuger_als_erzeuger(self):
        from emm.kern import modell
        self.eintragen()
        gr.einrichten(self.d, KEY, "erzeuger")
        e = self.wr()[0]
        self.assertEqual(modell.rollen_von(e["art"], e), ("erzeuger",))
        self.assertEqual(anlage.zusammenfassung(self.d)["unvollstaendig"], ["Carlo Gavazzi EM24 (Erzeuger), Eingang 1"])       # Platten fehlen noch

    def test_gespeicherte_leistung_zaehlt_die_platten_des_erzeugers(self):
        self.eintragen()
        gr.einrichten(self.d, KEY, "erzeuger")
        anlage.eingaenge_speichern(self.d, KEY, "Growatt", [{"belegt": True, "module": 20, "modul_wp": 400, "neigung_grad": 30, "azimut_grad": 180}])
        self.assertEqual(anlage.zusammenfassung(self.d)["kwp"], 1.6 + 8.0)             # Hybrid (4 x 400 Wp) und Erzeuger (20 x 400 Wp)

    def test_vorzeichen_einstellbar_ohne_abschalten(self):
        from emm.kern import erzeuger
        self.eintragen()
        gr.einrichten(self.d, KEY, "erzeuger")
        erzeuger.einstellen(self.d, KEY, vorzeichen="negativ")
        self.assertEqual(self.wr()[0]["vorzeichen"], "negativ")
        with self.assertRaises(anlage.AnlageFehler):
            erzeuger.einstellen(self.d, KEY, abschalten=True)                          # reines Messgerät

    def test_alte_rolle_wird_zum_erzeuger_umgestellt(self):
        d = anlage.lade(self.d)
        d["modbus_zaehler"] = [{"ip": "192.0.2.50", "port": 502, "unit": 1, "name": "Growat", "modell": "Carlo Gavazzi EM24", "seriennr": "BX00000000001",
                                "rolle": "erzeugung", "misst": "eigen:" + KEY, "richtung": 1},
                               {"ip": "192.0.2.51", "port": 502, "unit": 1, "name": "Anderer", "seriennr": "BX2", "rolle": "erzeugung", "misst": "H1", "richtung": 1}]
        anlage._speichere(self.d, d)
        gr.aufbauen(self.d)
        neu = anlage.lade(self.d)
        self.assertNotIn("modbus_zaehler", neu)
        (e,) = [w for w in neu["wechselrichter"] if w.get("art") == "modbus-zaehler"]
        self.assertEqual((e["schluessel"], e["name"], e["ip"], e["vorzeichen"]), (KEY, "Growat", "192.0.2.50", "auto"))
        self.assertEqual(self.fkt(self.ansicht()[KEY], "erzeuger"), "aktiv")
        vorher = json.dumps(anlage.lade(self.d), sort_keys=True)
        gr.aufbauen(self.d)                                                             # zweiter Lauf: keine Wirkung
        self.assertEqual(json.dumps(anlage.lade(self.d), sort_keys=True), vorher)

    def test_altes_register_mit_der_rolle_als_angebot_bleibt_lesbar(self):
        self.eintragen()
        reg = gr.lade(self.d)
        reg["geraete"][KEY]["angebot"] = ["erzeugungszaehler"]
        gr._speichere(self.d, reg)
        gr.aufbauen(self.d)
        self.assertEqual(gr.lade(self.d)["geraete"][KEY]["angebot"], ["netzzaehler", "erzeuger"])


class Gui(Basis):
    def setUp(self):
        super().setUp()
        gr.funde_eintragen(self.d, [gr.fund_modbus_zaehler(PROBE)])
        gui.Handler.daten = self.d
        gui.Handler.anmeldung = False
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gui.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.basis_url = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def post(self, pfad, d):
        r = urllib.request.Request(self.basis_url + pfad, data=json.dumps(d).encode(), headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(r, timeout=5) as a:
                return a.status, json.loads(a.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_einrichten_und_schalten_ueber_die_routen(self):
        self.assertEqual(self.post("/api/geraete/einrichten", {"schluessel": KEY, "funktion": "erzeuger", "name": "Growatt"})[0], 200)
        self.assertEqual(self.post("/api/geraete/schalten", {"schluessel": KEY, "funktion": "erzeuger", "aktiv": False})[0], 400)        # ohne Bestätigung
        c, r = self.post("/api/geraete/schalten", {"schluessel": KEY, "funktion": "erzeuger", "aktiv": False, "bestaetigt": True})
        self.assertEqual((c, r["geaendert"]), (200, ["erzeuger"]))

    def test_netzzaehler_ueber_die_routen_mit_bestaetigung(self):
        self.assertEqual(self.post("/api/geraete/einrichten", {"schluessel": KEY, "funktion": "netzzaehler", "name": "Hauszähler"})[0], 200)
        self.assertEqual(self.post("/api/geraete/schalten", {"schluessel": KEY, "funktion": "netzzaehler", "aktiv": True})[0], 400)       # ohne Bestätigung
        c, r = self.post("/api/geraete/schalten", {"schluessel": KEY, "funktion": "netzzaehler", "aktiv": True, "bestaetigt": True})
        self.assertEqual((c, r["geaendert"]), (200, ["netzzaehler"]))
        self.assertEqual(anlage.lade(self.d)["netzzaehler"]["quelle"], "modbus:BX00000000001")
        c, r = self.post("/api/geraete/einrichten", {"schluessel": KEY, "funktion": "erzeuger"})
        self.assertEqual(c, 400)                                                                              # Netzzähler oder Erzeuger, nie beides

    def test_einstellungen_zeigen_den_erzeuger_mit_platten(self):
        self.post("/api/geraete/einrichten", {"schluessel": KEY, "funktion": "erzeuger", "name": "Growatt"})
        with urllib.request.urlopen(self.basis_url + "/api/einstellungen", timeout=5) as x:
            e = json.loads(x.read())
        w = [w for w in e["anlage"]["wechselrichter"] if w["art"] == "modbus-zaehler"][0]
        self.assertEqual((w["name"], len(w["eingaenge"])), ("Growatt", 1))
        c, r = self.post("/api/einstellungen/wr_speichern", {"schluessel": KEY, "name": "Growatt", "eingaenge": [
            {"belegt": True, "module": 20, "modul_wp": 400, "neigung_grad": 30, "azimut_grad": 180, "verschattung_prozent": 0}]})
        self.assertEqual(c, 200)
        self.assertEqual(anlage.zusammenfassung(self.d)["kwp"], 9.6)

    def test_suche_starten_ueber_die_route_und_ungueltiges_netz(self):
        c, r = self.post("/api/einstellungen/modbus_suchen", {"netz": "kein netz"})
        self.assertEqual(c, 400)
        a = Attrappe(em24_register())
        port = modbus_suche.PORT
        modbus_suche.PORT = a.port
        try:
            c, r = self.post("/api/einstellungen/modbus_suchen", {"netz": "127.0.0.1/32"})
            self.assertEqual((c, r["ok"]), (200, True))
            warte_suche()
            with urllib.request.urlopen(self.basis_url + "/api/einstellungen", timeout=5) as x:
                e = json.loads(x.read())
            self.assertEqual(len(e["modbus_suche"]["ergebnis"]), 1)
        finally:
            modbus_suche.PORT = port
            a.stop()

    def test_seite_kennt_die_modbus_suche_und_den_zaehler_als_erzeuger(self):
        with urllib.request.urlopen(self.basis_url + "/einstellungen", timeout=5) as r:
            seite = r.read().decode("utf-8")
        for text in ("/api/geraete/suche_starten", "modbus-zaehler", "Modbus TCP"):
            self.assertIn(text, seite)
        self.assertNotIn("Erzeugungszähler", seite)


class Netzzaehler(Basis):
    """Der Modbus-Zähler als Netzzähler: derselbe Zähler misst Erzeuger oder Netz, nie beides."""

    eintragen = Erzeuger.eintragen
    wr = Erzeuger.wr
    fkt = staticmethod(Erzeuger.fkt)

    def test_einrichten_als_netzzaehler_nimmt_ihn_nur_in_die_liste_auf(self):
        self.eintragen()
        gr.einrichten(self.d, KEY, "netzzaehler", name="Hauszähler")
        a = anlage.lade(self.d)
        (z,) = a["modbus_zaehler"]
        self.assertEqual((z["ip"], z["port"], z["unit"], z["name"], z["seriennr"]), ("192.0.2.50", 502, 1, "Hauszähler", "BX00000000001"))
        self.assertEqual(a["netzzaehler"]["quelle"], "wr:H1")                          # nicht gewählt, bis er aktiviert wird
        self.assertEqual(self.wr(), [])                                                # kein Erzeuger-Eintrag
        v = self.ansicht()[KEY]
        self.assertTrue(v["eingerichtet"])
        self.assertEqual(self.fkt(v, "netzzaehler"), "inaktiv")

    def test_aktivieren_waehlt_ihn_und_der_kandidat_erscheint(self):
        from emm.kern import netzzaehler
        self.eintragen()
        gr.einrichten(self.d, KEY, "netzzaehler")
        gr.schalten(self.d, KEY, "netzzaehler", True)
        a = anlage.lade(self.d)
        self.assertEqual(a["netzzaehler"]["quelle"], "modbus:BX00000000001")
        ids = [k["id"] for k in netzzaehler.kandidaten(self.d, a, [])]
        self.assertIn("modbus:BX00000000001", ids)
        self.assertEqual(self.fkt(self.ansicht()[KEY], "netzzaehler"), "aktiv")

    def test_ein_zaehler_misst_erzeuger_oder_netz_nie_beides(self):
        self.eintragen()
        gr.einrichten(self.d, KEY, "netzzaehler")
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, KEY, "erzeuger")
        gr.schalten(self.d, KEY, "netzzaehler", True)
        gr.schalten(self.d, KEY, "netzzaehler", False)
        gr.entfernen(self.d, KEY)
        self.assertNotIn("modbus_zaehler", anlage.lade(self.d))
        self.eintragen()
        gr.einrichten(self.d, KEY, "erzeuger")
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, KEY, "netzzaehler")

    def test_entfernen_hebt_die_auswahl_auf(self):
        self.eintragen()
        gr.einrichten(self.d, KEY, "netzzaehler")
        gr.schalten(self.d, KEY, "netzzaehler", True)
        with self.assertRaises(gr.RegisterFehler):
            gr.entfernen(self.d, KEY)                                                  # aktiv: erst deaktivieren
        anlage.zaehler_entfernen(self.d, "modbus", KEY)
        self.assertNotIn("netzzaehler", anlage.lade(self.d))

    def test_netzzaehler_zeile_wird_aufgezeichnet_und_gelesen(self):
        import json, os, tempfile
        from emm.hersteller.gavazzi import lesen
        self.eintragen()
        gr.einrichten(self.d, KEY, "netzzaehler")
        gr.schalten(self.d, KEY, "netzzaehler", True)
        liste = lesen.geraete({"anlage": os.path.join(self.d, "konfig", "anlage.json")})
        self.assertEqual([(g["art"], g["ip"]) for g in liste], [("netzzaehler", "192.0.2.50")])
        e = lesen.eintrag(liste[0], {"w": 250.0, "l": [80.0, 85.0, 85.0], "v": [230.0] * 3, "i": [1.0] * 3, "pf": 1.0, "f": 50.0, "bezug_wh": 5000, "einsp_wh": 100})
        z = lesen.netz_zeile(e, 1_700_000_000.0)
        self.assertEqual((z["dev"], z["quelle"], z["netz_w"], z["bezug_wh"]), ("zaehler", "modbus", 250.0, 5000))
        self.assertEqual(lesen.netz_zeile(lesen.eintrag(liste[0], None, "OSError"), 1.0)["fehler"], "OSError")


if __name__ == "__main__":
    unittest.main()
