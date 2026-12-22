"""Tests der Lasten-Verwaltung (Stufe 1) gegen einen simulierten Shelly auf 127.0.0.1: Suchen, Übernehmen, Anzeigen, Namen, IP-Nachführung.
Wichtig: Es darf nie ein Schaltbefehl (Switch.Set) gesendet werden, und die Oberfläche hat keinen Weg zu den Wechselrichtern."""
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.oberflaeche import gui                                   # noqa: E402
from emm.kern import lasten

ANFRAGEN = []
ZUSTAND = {"an_bis": 0.0, "leistung": 1300.0}


class Schein(http.server.BaseHTTPRequestHandler):
    """Simulierter Shelly 1PM Gen4 (ein Ausgang) oder Gen1."""
    gen = 4

    def do_GET(self):
        ANFRAGEN.append(self.path)
        p = self.path.split("?")[0]
        if p == "/shelly":
            if self.gen >= 2:
                self._j({"id": "shelly1pmg4-aabbccddeeff", "mac": "AABBCCDDEEFF", "model": "S4SW-001P16EU", "gen": self.gen,
                         "ver": "1.7.0", "auth_en": False})
            else:
                self._j({"type": "SHSW-1PM", "mac": "112233445566", "auth": False, "fw": "1.14.0"})
        elif p == "/rpc/Switch.GetStatus" and self.path.endswith("id=0"):
            an = time.time() < ZUSTAND["an_bis"]
            if ZUSTAND.get("ohne_messung"):
                self._j({"id": 0, "output": an, "temperature": {"tC": 27.0}})
                return
            self._j({"id": 0, "output": an, "apower": ZUSTAND["leistung"] if an else 0.0, "voltage": 229.1,
                     "current": (ZUSTAND["leistung"] / 229.1) if an else 0.0, "aenergy": {"total": 1234.5}, "temperature": {"tC": 27.0}})
        elif p == "/rpc/Switch.SetConfig":
            ZUSTAND["name_shelly"] = self.path
            self._j({"restart_required": False})
        elif p == "/rpc/Switch.Set":
            q = dict(x.split("=") for x in self.path.split("?")[1].split("&"))
            if q.get("on") == "true":
                ZUSTAND["an_bis"] = time.time() + (float(q["toggle_after"]) if "toggle_after" in q else 1e9)
            else:
                ZUSTAND["an_bis"] = 0.0
            self._j({"was_on": False})
        else:
            self.send_response(404)
            self.end_headers()

    def _j(self, d):
        b = json.dumps(d).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


def starte(gen=4):
    h = type("H", (Schein,), {"gen": gen})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def warte_suche():
    for _ in range(100):
        with lasten._such_lock:
            if not lasten._such["laeuft"]:
                return
        time.sleep(0.05)
    raise AssertionError("Suche endet nicht")


class TestLasten(unittest.TestCase):
    def setUp(self):
        ANFRAGEN.clear()
        ZUSTAND.update({"an_bis": 0.0, "leistung": 1300.0, "ohne_messung": False})
        self.daten = tempfile.mkdtemp()
        self.srv = starte(4)
        lasten.PORT = self.srv.server_address[1]
        lasten._such.update({"laeuft": False, "ergebnis": [], "fehler": None})
        lasten._live.update({"t": 0.0, "v": None})

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.daten, ignore_errors=True)

    def suche(self):
        self.assertTrue(lasten.suche_starten(self.daten, "127.0.0.1/32"))
        warte_suche()
        return lasten.suche_status(self.daten)

    def test_suchnetz_nimmt_die_echte_netzmaske(self):
        # /proc/net/route: Standardroute über 192.0.2.1, eigenes Netz 192.0.2.0/22 (Maske FFFFFC00, little-endian 00FCFFFF)
        kopf = "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
        r = kopf + "eth0\t00000000\t01020C0A\t0003\t0\t0\t0\t00000000\t0\t0\t0\neth0\t00000000\t00000000\t0001\t0\t0\t0\t00000000\t0\t0\t0\n"
        self.assertIsNone(lasten._netz_aus_routen("192.0.4.135", r))                      # nur Standardroute: unbekannt
        r22 = kopf + "eth0\t00040CC0\t00000000\t0001\t0\t0\t0\t00FCFFFF\t0\t0\t0\n"      # 192.12.4.0/22
        self.assertEqual(lasten._netz_aus_routen("192.12.7.135", r22), 22)
        self.assertIsNone(lasten._netz_aus_routen("192.12.8.1", r22))                       # außerhalb
        r24 = kopf + "eth0\t00000CC0\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"
        self.assertEqual(lasten._netz_aus_routen("192.12.0.9", r24), 24)
        r16 = kopf + "eth0\t00000CC0\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
        self.assertEqual(lasten._netz_aus_routen("192.12.7.9", r16), 16)                    # wird in eigenes_netz auf /22 begrenzt

    def test_suche_traegt_den_fund_ins_geraeteregister_ein(self):
        from emm.kern import anlage, geraeteregister
        self.suche()
        reg = geraeteregister.lade(self.daten)["geraete"]
        self.assertEqual(list(reg), ["shelly1pmg4-aabbccddeeff"])
        f = reg["shelly1pmg4-aabbccddeeff"]["fund"]
        self.assertEqual((f["weg"], f["adresse"], f["generation"], f["unterstuetzt"]), ("http", "127.0.0.1", 4, True))
        self.assertIn("last", f["angebot"])
        self.assertEqual(lasten.lade(self.daten)["lasten"], [])                 # nur gefunden, nicht übernommen
        # aus dem Fund einrichten: wie das bisherige Übernehmen, Freigabe aus
        geraeteregister.einrichten(self.daten, "shelly1pmg4-aabbccddeeff", "last", name="Fundlast")
        x = lasten.lade(self.daten)["lasten"][0]
        self.assertEqual((x["schluessel"], x["name"], x["ip"]), ("shelly1pmg4-aabbccddeeff#0", "Fundlast", "127.0.0.1"))

    def test_suche_findet_den_shelly(self):
        s = self.suche()
        self.assertEqual(len(s["ergebnis"]), 1)
        g = s["ergebnis"][0]
        self.assertEqual(g["kennung"], "shelly1pmg4-aabbccddeeff")
        self.assertTrue(g["unterstuetzt"])
        self.assertEqual(g["ausgaenge"][0]["schluessel"], "shelly1pmg4-aabbccddeeff#0")
        self.assertFalse(g["ausgaenge"][0]["uebernommen"])

    def test_kein_schaltbefehl(self):
        self.suche()
        lasten.uebernehmen(self.daten, "shelly1pmg4-aabbccddeeff", 0, "Test")
        lasten.live(self.daten, max_alter=0)
        self.assertTrue(ANFRAGEN)
        self.assertFalse([a for a in ANFRAGEN if "Switch.Set" in a or "Switch.Toggle" in a or "Shelly.Reboot" in a or "Set" in a.split("?")[0]])

    def test_uebernehmen_speichert_und_zeigt_live(self):
        self.suche()
        k = lasten.uebernehmen(self.daten, "shelly1pmg4-aabbccddeeff", 0, "  Nachtspeicher   Flur L1 ")
        self.assertEqual(k, "shelly1pmg4-aabbccddeeff#0")
        d = json.load(open(os.path.join(self.daten, "konfig", "lasten.json"), encoding="utf-8"))
        self.assertEqual(d["lasten"][0]["name"], "Nachtspeicher Flur L1")
        self.assertEqual(d["lasten"][0]["ip"], "127.0.0.1")
        live = lasten.live(self.daten, max_alter=0)
        self.assertTrue(live[0]["erreichbar"])
        self.assertEqual(live[0]["spannung_v"], 229.1)
        self.assertTrue(lasten.suche_status(self.daten)["ergebnis"][0]["ausgaenge"][0]["uebernommen"])

    def test_fehlerfaelle(self):
        with self.assertRaises(lasten.LastenFehler):
            lasten.uebernehmen(self.daten, "unbekannt", 0, "x")            # nicht im Suchergebnis
        self.suche()
        lasten.uebernehmen(self.daten, "shelly1pmg4-aabbccddeeff", 0, "A")
        with self.assertRaises(lasten.LastenFehler):
            lasten.uebernehmen(self.daten, "shelly1pmg4-aabbccddeeff", 0, "B")   # doppelt
        with self.assertRaises(lasten.LastenFehler):
            lasten.uebernehmen(self.daten, "shelly1pmg4-aabbccddeeff", 7, "B")   # kein Ausgang
        for schlecht in ("", "   ", "x" * 41, "<b>", "a\x01b"):
            with self.assertRaises(lasten.LastenFehler):
                lasten.umbenennen(self.daten, "shelly1pmg4-aabbccddeeff#0", schlecht)

    def test_umbenennen_entfernen(self):
        self.suche()
        s = lasten.uebernehmen(self.daten, "shelly1pmg4-aabbccddeeff", 0, "A")
        lasten.umbenennen(self.daten, s, "Neu")
        self.assertEqual(lasten.lade(self.daten)["lasten"][0]["name"], "Neu")
        lasten.entfernen(self.daten, s)
        self.assertEqual(lasten.lade(self.daten)["lasten"], [])
        with self.assertRaises(lasten.LastenFehler):
            lasten.entfernen(self.daten, s)

    def test_ip_wird_nachgefuehrt(self):
        self.suche()
        s = lasten.uebernehmen(self.daten, "shelly1pmg4-aabbccddeeff", 0, "A")
        d = lasten.lade(self.daten)
        d["lasten"][0]["ip"] = "192.0.2.99"
        lasten._speichere(self.daten, d)
        self.suche()
        self.assertEqual(lasten.lade(self.daten)["lasten"][0]["ip"], "127.0.0.1")

    def test_ungueltiges_netz(self):
        with self.assertRaises(lasten.LastenFehler):
            lasten.suche_starten(self.daten, "kein netz")

    def test_gen1_wird_nicht_unterstuetzt(self):
        self.srv.shutdown()
        self.srv = starte(1)
        lasten.PORT = self.srv.server_address[1]
        s = self.suche()
        self.assertFalse(s["ergebnis"][0]["unterstuetzt"])
        with self.assertRaises(lasten.LastenFehler):
            lasten.uebernehmen(self.daten, s["ergebnis"][0]["kennung"], 0, "x")

    def test_defekte_datei_wird_ignoriert(self):
        os.makedirs(os.path.join(self.daten, "konfig"), exist_ok=True)
        with open(os.path.join(self.daten, "konfig", "lasten.json"), "w") as f:
            f.write("{kaputt")
        self.assertEqual(lasten.lade(self.daten)["lasten"], [])


class TestTagessummen(unittest.TestCase):
    def test_summen_und_lasten(self):
        import types
        # 1 Stunde im 10-s-Takt: PV Hybrid 1000 W, PRO 2000 W, MIC 1000 W, Hybrid-AC 500 W, Netz +1500 W (Einspeisung), Akku +500 W (Laden)
        m = lambda netz: types.SimpleNamespace(erreichbar=True, pv_w=1000.0, ac_w=500.0, netz_w=netz, bat_w=500.0, soc=50)
        t0 = 1_800_000_000.0
        v = types.SimpleNamespace(hybrid=[(t0 + i * 10, m(1500.0 if i < 180 else -1000.0)) for i in range(361)],
                                  ac={"pro": [(t0 + i * 30, 2000.0) for i in range(121)], "mic": [(t0 + i * 30, 1000.0) for i in range(121)]})
        s = gui._summen(v)
        self.assertAlmostEqual(s["produktion"], 4.0, delta=0.01)                 # 4000 W eine Stunde
        self.assertAlmostEqual(s["einspeisung"], 1.5 * 0.5, delta=0.02)          # erste halbe Stunde 1,5 kW
        self.assertAlmostEqual(s["bezug"], 1.0 * 0.5, delta=0.02)                # zweite halbe Stunde 1 kW Bezug
        self.assertAlmostEqual(s["akku_laden"], 0.5, delta=0.01)
        # Lücken zählen nicht mit: zwei Messungen im Abstand von 1 h bringen höchstens 30 s
        v2 = types.SimpleNamespace(hybrid=[(t0, m(1000.0)), (t0 + 3600, m(1000.0))], ac={})
        self.assertLess(gui._summen(v2)["einspeisung"], 0.02)                    # nicht 1,0 kWh
        # Besondere Lasten aus dem Protokoll
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, "bericht"))
            with open(os.path.join(d, "bericht", "last_schatten_2026-12-02.jsonl"), "w", encoding="utf-8") as f:
                for i in range(61):                                               # eine Stunde je Minute 1300 W
                    f.write(json.dumps({"t": t0 + i * 60, "p_lasten_real_w": 1300}) + "\n")
            r = gui._lasten_summe(d, "2026-12-02")
            self.assertAlmostEqual(r["kwh"], 1.3, delta=0.01)
            self.assertEqual(r["minuten"], 60)
            self.assertEqual(gui._lasten_summe(d, "1999-01-01"), {"kwh": None, "minuten": None, "je_last": []})
            with open(os.path.join(d, "bericht", "last_schatten_2026-12-03.jsonl"), "w", encoding="utf-8") as f:
                for i in range(61):
                    f.write(json.dumps({"t": t0 + i * 60, "p_lasten_real_w": 1800, "lasten_w": {"Ofen L1": 1300, "Radiator": 500}}) + "\n")
            r = gui._lasten_summe(d, "2026-12-03")
            self.assertEqual([(x["name"], x["kwh"]) for x in r["je_last"]], [("Ofen L1", 1.3), ("Radiator", 0.5)])
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestNameUndGruppen(unittest.TestCase):
    def setUp(self):
        ANFRAGEN.clear()
        ZUSTAND.pop("name_shelly", None)
        ZUSTAND.update({"an_bis": 0.0, "leistung": 1300.0, "ohne_messung": False})
        self.daten = tempfile.mkdtemp()
        self.srv = starte(4)
        lasten.PORT = self.srv.server_address[1]
        lasten._such.update({"laeuft": False, "ergebnis": [], "fehler": None})
        lasten.suche_starten(self.daten, "127.0.0.1/32")
        warte_suche()
        self.k = lasten.uebernehmen(self.daten, "shelly1pmg4-aabbccddeeff", 0, "Ofen L1")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.daten, ignore_errors=True)

    def test_name_nur_lokal_ohne_wunsch(self):
        lasten.umbenennen(self.daten, self.k, "Ofen Stufe 1")
        self.assertNotIn("name_shelly", ZUSTAND)
        self.assertEqual(lasten.lade(self.daten)["lasten"][0]["name"], "Ofen Stufe 1")

    def test_name_auf_shelly_auf_wunsch(self):
        lasten.umbenennen(self.daten, self.k, "Ofen Stufe 1", auf_shelly=True)
        self.assertIn("Switch.SetConfig", ZUSTAND["name_shelly"])
        self.assertIn("Ofen%20Stufe%201", ZUSTAND["name_shelly"])
        self.assertFalse([a for a in ANFRAGEN if "Switch.Set?" in a or "Switch.Toggle" in a])      # kein Schaltbefehl

    def test_name_shelly_nicht_erreichbar_bleibt_lokal(self):
        self.srv.shutdown(); self.srv.server_close()
        with self.assertRaises(lasten.LastenFehler):
            lasten.umbenennen(self.daten, self.k, "Neu", auf_shelly=True)
        self.assertEqual(lasten.lade(self.daten)["lasten"][0]["name"], "Neu")
        self.srv = starte(4)

    def test_gruppen(self):
        lasten.gruppe_zuweisen(self.daten, [self.k], "Nachtspeicherofen")
        self.assertEqual(lasten.lade(self.daten)["lasten"][0]["gruppe"], "Nachtspeicherofen")
        lasten.gruppe_umbenennen(self.daten, "Nachtspeicherofen", "Ofen Flur")
        self.assertEqual(lasten.lade(self.daten)["lasten"][0]["gruppe"], "Ofen Flur")
        with self.assertRaises(lasten.LastenFehler):
            lasten.gruppe_zuweisen(self.daten, [self.k], "<x>")
        with self.assertRaises(lasten.LastenFehler):
            lasten.gruppe_zuweisen(self.daten, ["gibtsnicht#0"], "A")
        lasten.gruppe_zuweisen(self.daten, [self.k], "")
        self.assertNotIn("gruppe", lasten.lade(self.daten)["lasten"][0])


class TestAnalyse(unittest.TestCase):
    """Analyse: kurz einschalten, Leistung und Phase messen. Schnelle Zeiten, simulierter Shelly, simulierter Netzzähler je Phase."""

    def setUp(self):
        ANFRAGEN.clear()
        ZUSTAND.update({"an_bis": 0.0, "leistung": 1300.0, "ohne_messung": False})
        self.daten = tempfile.mkdtemp()
        self.srv = starte(4)
        lasten.PORT = self.srv.server_address[1]
        lasten._such.update({"laeuft": False, "ergebnis": [], "fehler": None})
        lasten._live.update({"t": 0.0, "v": None})
        self.alt = {k: getattr(lasten, k) for k in ("ANALYSE_AN_S", "ANALYSE_VOR_S", "ANALYSE_NACH_S", "ANALYSE_RUHE_S", "ANALYSE_TAKT_S",
                                                     "ANALYSE_EINSCHWING_S", "ANALYSE_TIMER_S", "ANALYSE_TRIGGER_S", "_zaehler_reihe", "_hybrid_phasen", "CAPTURE_ORDNER")}
        lasten.ANALYSE_AN_S, lasten.ANALYSE_VOR_S, lasten.ANALYSE_NACH_S, lasten.ANALYSE_RUHE_S = 3.0, 0.6, 0.3, 0.2
        lasten.ANALYSE_TAKT_S, lasten.ANALYSE_EINSCHWING_S = 0.1, 1.0
        lasten.ANALYSE_TIMER_S, lasten.ANALYSE_TRIGGER_S = 1, 0.2
        lasten.CAPTURE_ORDNER = os.path.join(self.daten, "keiner")
        self.phase = 2                               # welche Phase der simulierte Heizstab belastet (Index 1 bis 3)

        def reihe(daten, t_ein):                     # Netzzähler: vor dem Einschalten Ruhe, danach die Last auf einer Phase
            p = [0, 0, 0]
            p[self.phase - 1] = ZUSTAND["leistung"] - 10
            return [(t_ein - 2, [0, 0, 0]), (t_ein - 1, [0, 0, 0]), (t_ein + 1.5, p), (t_ein + 2.0, p)]
        lasten._zaehler_reihe = reihe
        lasten._hybrid_phasen = lambda: None
        lasten.suche_starten(self.daten, "127.0.0.1/32")
        warte_suche()
        self.schl = lasten.uebernehmen(self.daten, "shelly1pmg4-aabbccddeeff", 0, "Ofen")
        with lasten._ana_lock:
            lasten._ana.update({"laeuft": False, "abbruch": False, "ergebnisse": {}, "fehler": None})

    def tearDown(self):
        for k, v in self.alt.items():
            setattr(lasten, k, v)
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.daten, ignore_errors=True)

    def warte(self, s=30):
        for _ in range(int(s * 20)):
            if not lasten.analyse_status()["laeuft"]:
                return lasten.analyse_status()
            time.sleep(0.05)
        raise AssertionError("Analyse endet nicht")

    def test_misst_leistung_und_phase(self):
        lasten.analyse_starten(self.daten, [self.schl])
        a = self.warte()
        e = a["ergebnisse"][self.schl]
        self.assertTrue(e["ok"], e)
        self.assertAlmostEqual(e["nennleistung_w"], 1300, delta=2)
        self.assertEqual(e["phase"], 2)
        l = lasten.lade(self.daten)["lasten"][0]
        self.assertEqual((l["nennleistung_w"], l["phase"]), (1300, 2))
        self.assertEqual(l["messung"]["quelle"], "Analyse-Knopf")
        self.assertFalse(time.time() < ZUSTAND["an_bis"])                          # am Ende aus
        sets = [x for x in ANFRAGEN if "Switch.Set" in x]
        trig = [x for x in sets if "on=true" in x and "toggle_after=1" in x]            # Auto-Aus im Gerät, immer wieder nachgetriggert
        self.assertGreaterEqual(len(trig), 5)
        self.assertEqual(e["nachtriggern"]["ok"], True)
        self.assertEqual(l["messung"]["nachtriggern"]["triggers"], len(trig))
        self.assertTrue(any("on=false" in x for x in sets))                          # zur Sicherheit am Ende (Gerät war schon selbst aus)

    def test_ausfall_des_nachtriggerns_wird_gemeldet(self):
        orig = lasten._schalten
        zaehler = {"n": 0}
        def schalten(ip, ausgang, an, auto_aus_s=None):
            if an:
                zaehler["n"] += 1
                if zaehler["n"] > 2:
                    raise OSError("Netz weg")
            return orig(ip, ausgang, an, auto_aus_s)
        lasten._schalten = schalten
        try:
            lasten.analyse_starten(self.daten, [self.schl])
            e = self.warte()["ergebnisse"][self.schl]
        finally:
            lasten._schalten = orig
        self.assertFalse(e["ok"])
        self.assertIn("Nachtriggern", e["meldung"])
        self.assertFalse(time.time() < ZUSTAND["an_bis"])

    def test_geraet_ohne_leistungsmessung_wird_ueber_den_netzzaehler_geschaetzt(self):
        ZUSTAND["ohne_messung"] = True
        lasten.analyse_starten(self.daten, [self.schl])
        e = self.warte()["ergebnisse"][self.schl]
        self.assertTrue(e["ok"], e)
        self.assertAlmostEqual(e["nennleistung_w"], 1290, delta=30)
        self.assertEqual(e["phase"], 2)
        l = lasten.lade(self.daten)["lasten"][0]
        self.assertIn("Netzzähler", l["messung"]["leistung_quelle"])
        self.assertTrue(e["nachtriggern"]["ok"])

    def test_ohne_leistungsmessung_und_ohne_zaehler_wird_um_handeingabe_gebeten(self):
        ZUSTAND["ohne_messung"] = True
        lasten._zaehler_reihe = lambda daten, t_ein: []
        lasten.analyse_starten(self.daten, [self.schl])
        e = self.warte()["ergebnisse"][self.schl]
        self.assertFalse(e["ok"])
        self.assertIn("von Hand eintragen", e["meldung"])
        self.assertFalse(time.time() < ZUSTAND["an_bis"])

    def test_akku_gleicht_aus_dann_zeigt_es_der_wechselrichter(self):
        ZUSTAND["ohne_messung"] = True
        lasten._zaehler_reihe = lambda daten, t_ein: [(t_ein + x, [0, 0, 0]) for x in (-2, -1, 1.5, 2.0)]

        def wechselrichter():
            return [0, ZUSTAND["leistung"] - 10 if time.time() < ZUSTAND["an_bis"] else 0, 0]
        lasten._hybrid_phasen = wechselrichter
        lasten.analyse_starten(self.daten, [self.schl])
        e = self.warte()["ergebnisse"][self.schl]
        self.assertTrue(e["ok"], e)
        self.assertEqual((e["phase"], e["phasen_quelle"]), (2, "Wechselrichter"))
        self.assertIn("Wechselrichter", lasten.lade(self.daten)["lasten"][0]["messung"]["leistung_quelle"])

    def test_nennleistung_von_hand(self):
        lasten.nennleistung_setzen(self.daten, self.schl, 2000)
        l = lasten.lade(self.daten)["lasten"][0]
        self.assertEqual(l["nennleistung_w"], 2000)
        self.assertEqual(l["messung"]["quelle"], "von Hand eingetragen")
        for w in (0, 5, 20000, "viel", None, True):
            with self.assertRaises(lasten.LastenFehler):
                lasten.nennleistung_setzen(self.daten, self.schl, w)
        with self.assertRaises(lasten.LastenFehler):
            lasten.nennleistung_setzen(self.daten, "gibt-es-nicht#0", 1000)

    def test_gesperrter_ofen_wird_nicht_eingetragen(self):
        ZUSTAND["leistung"] = 0.0
        lasten.analyse_starten(self.daten, [self.schl])
        e = self.warte()["ergebnisse"][self.schl]
        self.assertFalse(e["ok"])
        self.assertIn("Keine Leistung", e["meldung"])
        self.assertIsNone(lasten.lade(self.daten)["lasten"][0]["nennleistung_w"])

    def test_grenze_schaltet_ab(self):
        ZUSTAND["leistung"] = 4000.0
        lasten.analyse_starten(self.daten, [self.schl])
        e = self.warte()["ergebnisse"][self.schl]
        self.assertIn("Grenze", e["meldung"])
        self.assertFalse(time.time() < ZUSTAND["an_bis"])

    def test_startet_nicht_wenn_eine_last_an_ist(self):
        ZUSTAND["an_bis"] = time.time() + 60
        with self.assertRaises(lasten.LastenFehler):
            lasten.analyse_starten(self.daten, [self.schl])
        self.assertFalse(lasten.analyse_status()["laeuft"])

    def test_abbrechen_schaltet_aus(self):
        lasten.ANALYSE_AN_S = 10.0
        lasten.analyse_starten(self.daten, [self.schl])
        time.sleep(1.6)
        self.assertTrue(time.time() < ZUSTAND["an_bis"])
        self.assertTrue(lasten.analyse_abbrechen())
        self.warte()
        self.assertFalse(time.time() < ZUSTAND["an_bis"])

    def test_nur_eine_analyse_gleichzeitig(self):
        lasten.analyse_starten(self.daten, [self.schl])
        with self.assertRaises(lasten.LastenFehler):
            lasten.analyse_starten(self.daten, [self.schl])
        self.warte()

    def test_unbekannte_last(self):
        with self.assertRaises(lasten.LastenFehler):
            lasten.analyse_starten(self.daten, ["gibt-es-nicht#0"])
        with self.assertRaises(lasten.LastenFehler):
            lasten.analyse_starten(self.daten, [])

    def test_phase_aus_deltas(self):
        f = lasten._phase_aus_deltas
        self.assertEqual(f([1290, 3, 1], 1300), 1)
        self.assertEqual(f([0, -5, 1280], 1300), 3)
        self.assertIsNone(f([650, 640, 0], 1300))        # zwei Phasen steigen: nicht eindeutig
        self.assertIsNone(f([100, 0, 0], 1300))          # zu klein
        self.assertIsNone(f([0, 0, 0], 0))

    def test_phase_aus_dem_zaehlermitschnitt(self):
        import struct
        ordner = os.path.join(self.daten, "capture")
        os.makedirs(ordner)
        t_ein = 1000.0
        zeilen = []
        for i in range(-10, 5):
            t = t_ein + i * 0.77
            # Zähler antwortet mit 70 Registern; Wirkleistung L1 L2 L3 an Float-Index 10, 11, 12 (0,1 W), L3 steigt nach dem Einschalten
            daten = bytearray(140)
            p3 = 5000.0 if i >= 0 else 0.0                              # 500 W auf Phase 3
            for idx, v in ((10, 0.0), (11, 0.0), (12, p3)):
                daten[idx * 4:idx * 4 + 4] = struct.pack(">f", v)
            zeilen.append({"t": t - 0.05, "type": "frame", "dir": "req", "hex": "010420000046" + "0000"})
            zeilen.append({"t": t, "type": "frame", "dir": "resp", "hex": (bytes([1, 4, 140]) + bytes(daten) + b"\x00\x00").hex()})
        with open(os.path.join(ordner, "zaehler_20261130_21.jsonl"), "w") as f:
            f.write("\n".join(json.dumps(z) for z in zeilen))
        self.assertEqual(lasten._zaehler_phasen_sprung(t_ein, 1300, ordner), 3)
        self.assertIsNone(lasten._zaehler_phasen_sprung(t_ein + 500, 1300, ordner))   # kein Material im Zeitfenster

    def test_phase_aus_dem_zaehlerabfrager(self):
        import struct
        ordner = os.path.join(self.daten, "capture")                # existiert nicht, der Zähler kommt nur aus poll/
        poll = os.path.join(self.daten, "poll")
        os.makedirs(poll)
        t_ein = 1000.0
        zeilen = []
        for i in range(-10, 5):
            t = t_ein + i * 1.0
            floats = [0.0] * 35
            floats[12] = 5000.0 if i >= 0 else 0.0                  # 500 W auf Phase 3 nach dem Einschalten
            regs = []
            for x in floats:
                b = struct.pack(">f", x)
                regs += [b[0] << 8 | b[1], b[2] << 8 | b[3]]
            zeilen.append({"t": "2026-12-05T10:00:00", "ts": t, "dev": "zaehler", "fc": 4, "addr": 8192, "n": 70, "regs": regs})
        with open(os.path.join(poll, "zaehler_2026-12-05.jsonl"), "w") as f:
            f.write("\n".join(json.dumps(z) for z in zeilen))
        self.assertEqual(lasten._zaehler_phasen_sprung(t_ein, 1300, ordner), 3)
        self.assertIsNone(lasten._zaehler_phasen_sprung(t_ein + 500, 1300, ordner))


class TestHand(unittest.TestCase):
    """Handschaltung: Einschalten immer mit Auto-Aus im Gerät, Ausschalten immer möglich, Grenzen, keine Schaltung während der Analyse."""

    def setUp(self):
        ANFRAGEN.clear()
        ZUSTAND.update({"an_bis": 0.0, "leistung": 1300.0, "ohne_messung": False})
        self.daten = tempfile.mkdtemp()
        self.srv = starte(4)
        lasten.PORT = self.srv.server_address[1]
        lasten._such.update({"laeuft": False, "ergebnis": [], "fehler": None})
        lasten._live.update({"t": 0.0, "v": None})
        lasten._hand.clear()
        with lasten._ana_lock:
            lasten._ana.update({"laeuft": False, "abbruch": False, "ergebnisse": {}, "fehler": None})
        lasten.suche_starten(self.daten, "127.0.0.1/32")
        warte_suche()
        self.schl = lasten.uebernehmen(self.daten, "shelly1pmg4-aabbccddeeff", 0, "Ofen")
        d = lasten.lade(self.daten)
        d["lasten"][0]["nennleistung_w"] = 1300
        lasten._speichere(self.daten, d)
        self.max_alt = lasten.MAX_GESAMT_W

    def tearDown(self):
        lasten.MAX_GESAMT_W = self.max_alt
        with lasten._ana_lock:
            lasten._ana["laeuft"] = False
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.daten, ignore_errors=True)

    def test_einschalten_mit_auto_aus_und_restzeit(self):
        self.assertEqual(lasten.handschalten(self.daten, [self.schl], True, 15), {self.schl: "ok"})
        self.assertTrue(any("on=true" in a and "toggle_after=900" in a for a in ANFRAGEN if "Switch.Set" in a))
        l = lasten.live(self.daten, max_alter=0)[0]
        self.assertTrue(l["an"])
        self.assertAlmostEqual(l["hand_rest_s"], 900, delta=5)

    def test_ausschalten(self):
        lasten.handschalten(self.daten, [self.schl], True, 30)
        self.assertEqual(lasten.handschalten(self.daten, [self.schl], False), {self.schl: "ok"})
        self.assertTrue(any("on=false" in a and "toggle_after" not in a for a in ANFRAGEN if "Switch.Set" in a))
        l = lasten.live(self.daten, max_alter=0)[0]
        self.assertFalse(l["an"])
        self.assertNotIn("hand_rest_s", l)

    def test_ungueltige_dauer(self):
        for m in (0, 721, -5, "abc", None):
            with self.assertRaises(lasten.LastenFehler):
                lasten.handschalten(self.daten, [self.schl], True, m)
        self.assertFalse([a for a in ANFRAGEN if "Switch.Set" in a])             # es wurde nichts geschaltet

    def test_ungueltige_anfragen(self):
        for s in ([], None, "x", ["unbekannt#0"], [1], ["a"] * 11):
            with self.assertRaises(lasten.LastenFehler):
                lasten.handschalten(self.daten, s, True, 15)

    def test_gesamtgrenze(self):
        lasten.MAX_GESAMT_W = 1000.0
        with self.assertRaises(lasten.LastenFehler):
            lasten.handschalten(self.daten, [self.schl], True, 15)
        lasten.handschalten(self.daten, [self.schl], False)                       # Ausschalten bleibt möglich

    def test_nicht_waehrend_der_analyse(self):
        with lasten._ana_lock:
            lasten._ana["laeuft"] = True
        with self.assertRaises(lasten.LastenFehler):
            lasten.handschalten(self.daten, [self.schl], False)

    def test_von_hand_ausgeschaltete_last_verliert_den_vorrang(self):
        lasten.handschalten(self.daten, [self.schl], True, 15)
        ZUSTAND["an_bis"] = 0.0                                                    # zum Beispiel in der Shelly-App ausgeschaltet
        lasten.live(self.daten, max_alter=0)
        self.assertNotIn(self.schl, lasten._hand)

class TestGui(unittest.TestCase):
    """Die GUI-Routen: nur Lasten-Verwaltung per POST, alles andere gibt es nicht."""

    def setUp(self):
        self.daten = tempfile.mkdtemp()
        self.shelly = starte(4)
        lasten.PORT = self.shelly.server_address[1]
        lasten._such.update({"laeuft": False, "ergebnis": [], "fehler": None})
        lasten._live.update({"t": 0.0, "v": None})
        gui.Handler.daten = self.daten
        gui.Handler.anmeldung = False
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gui.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.basis = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.shelly.shutdown()
        self.shelly.server_close()
        shutil.rmtree(self.daten, ignore_errors=True)

    def post(self, pfad, d):
        r = urllib.request.Request(self.basis + pfad, data=json.dumps(d).encode(), headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(r, timeout=5) as a:
                return a.status, json.loads(a.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_ablauf_suchen_uebernehmen(self):
        self.assertEqual(self.post("/api/lasten/suchen", {"netz": "127.0.0.1/32"})[1]["gestartet"], True)
        warte_suche()
        code, a = self.post("/api/lasten/uebernehmen", {"kennung": "shelly1pmg4-aabbccddeeff", "ausgang": 0, "name": "Flur L1"})
        self.assertEqual((code, a["ok"]), (200, True))
        with urllib.request.urlopen(self.basis + "/api/lasten", timeout=5) as r:
            j = json.loads(r.read())
        self.assertEqual(j["lasten"][0]["name"], "Flur L1")
        with urllib.request.urlopen(self.basis + "/lasten", timeout=5) as r:
            self.assertIn("Auto-Aus", r.read().decode("utf-8"))
        with urllib.request.urlopen(self.basis + "/informationen", timeout=5) as r:
            t = r.read().decode("utf-8")
        self.assertIn("PV-Prognose", t)
        self.assertIn("Lastautomatik", t)
        with urllib.request.urlopen(self.basis + "/einstellungen", timeout=5) as r:
            t = r.read().decode("utf-8")
        self.assertIn("Übernommene Lasten", t)
        self.assertIn("Wechselrichter", t)

    def test_fehler_und_unbekannte_wege(self):
        code, a = self.post("/api/lasten/uebernehmen", {"kennung": "x", "ausgang": 0})
        self.assertEqual(code, 400)
        self.assertIn("fehler", a)
        self.assertEqual(self.post("/api/lasten/alles_an", {"schluessel": "x"})[0], 404)       # andere Wege zum Schalten gibt es nicht
        self.assertEqual(self.post("/api/regler/vorgabe", {"w": 100})[0], 404)                 # kein Weg zu den Wechselrichtern
        self.assertEqual(self.post("/api/lasten/umbenennen", {"schluessel": "x", "name": ""})[0], 400)

    def test_analyse_anfragen(self):
        self.assertEqual(self.post("/api/lasten/analyse", {"schluessel": "keine-liste"})[0], 400)
        self.assertEqual(self.post("/api/lasten/analyse", {"schluessel": ["x#0"]})[0], 400)
        self.assertEqual(self.post("/api/lasten/analyse", {"schluessel": [1]})[0], 400)
        code, a = self.post("/api/lasten/analyse_abbrechen", {})
        self.assertEqual((code, a["abgebrochen"]), (200, False))
        with urllib.request.urlopen(self.basis + "/api/lasten", timeout=5) as r:
            self.assertIn("analyse", json.loads(r.read()))

    def test_schalten_route(self):
        self.assertEqual(self.post("/api/lasten/schalten", {"schluessel": ["x#0"], "an": True, "minuten": 15})[0], 400)
        self.assertEqual(self.post("/api/lasten/schalten", {"schluessel": "x", "an": True, "minuten": 15})[0], 400)
        self.assertEqual(self.post("/api/lasten/schalten", {"schluessel": ["x#0"], "an": True, "minuten": 0})[0], 400)

    def test_ungueltiger_inhalt(self):
        r = urllib.request.Request(self.basis + "/api/lasten/suchen", data=b"{kaputt", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(r, timeout=5)
        self.assertEqual(cm.exception.code, 400)


class PrioritaetTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        lasten._speichere(self.d, {"version": 1, "lasten": [
            {"schluessel": "a#0", "name": "A", "gruppe": "Ofen"}, {"schluessel": "b#0", "name": "B", "gruppe": "Ofen"},
            {"schluessel": "c#0", "name": "C"}]})

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_ohne_prioritaet_gilt_listenreihenfolge(self):
        self.assertEqual([x["schluessel"] for x in lasten.lade(self.d)["lasten"]], ["a#0", "b#0", "c#0"])
        self.assertEqual([x["prioritaet"] for x in lasten.lade(self.d)["lasten"]], [0, 1, 2])

    def test_reihenfolge_ueber_gruppen_hinweg(self):
        lasten.prioritaet_speichern(self.d, ["c#0", "a#0", "b#0"])
        l = lasten.lade(self.d)["lasten"]
        self.assertEqual([(x["schluessel"], x["prioritaet"]) for x in l], [("c#0", 0), ("a#0", 1), ("b#0", 2)])

    def test_unvollstaendige_oder_fremde_reihenfolge_wird_abgelehnt(self):
        for r in (["a#0"], ["a#0", "b#0", "c#0", "x#0"], ["a#0", "a#0", "b#0"], "abc", None):
            with self.assertRaises(lasten.LastenFehler):
                lasten.prioritaet_speichern(self.d, r)

    def test_entfernen_laesst_keine_luecke(self):
        lasten.prioritaet_speichern(self.d, ["c#0", "a#0", "b#0"])
        lasten.entfernen(self.d, "a#0")
        self.assertEqual([(x["schluessel"], x["prioritaet"]) for x in lasten.lade(self.d)["lasten"]], [("c#0", 0), ("b#0", 1)])


if __name__ == "__main__":
    unittest.main()
