"""Tests der Einstellungen (Standort, Akku, Wechselrichter mit PV-Eingängen) gegen simulierte Dongles auf 127.0.0.1.
Die Suche darf ausschließlich lesen (nur Funktionscode 3)."""
import http.server
import json
import os
import shutil
import socketserver
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import anlage                                   # noqa: E402
from emm.oberflaeche import gui

FUNKTIONSCODES = []


def regs(text, n=7):
    b = text.encode("ascii").ljust(n * 2, b"\x00")
    return list(struct.unpack(">%dH" % n, b))


class SchemaDongle(socketserver.BaseRequestHandler):
    """Simulierter SolaX-Dongle (Modbus TCP, nur FC3). `tabelle` ordnet Startadresse -> Registerliste."""
    tabelle = {}

    def handle(self):
        while True:
            k = b""
            while len(k) < 12:
                r = self.request.recv(12 - len(k))
                if not r:
                    return
                k += r
            tid, _, _, unit, fc, adr, n = struct.unpack(">HHHBBHH", k)
            FUNKTIONSCODES.append(fc)
            if fc == 3 and adr in self.tabelle:
                daten = struct.pack(">%dH" % n, *self.tabelle[adr][:n])
                antwort = struct.pack(">HHHBBB", tid, 0, 3 + len(daten), unit, fc, len(daten)) + daten
            else:
                antwort = struct.pack(">HHHBBB", tid, 0, 3, unit, fc | 0x80, 2)
            self.request.sendall(antwort)


def starte_dongle(tabelle):
    h = type("H", (SchemaDongle,), {"tabelle": tabelle})
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), h)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def warte_suche():
    for _ in range(200):
        with anlage._such_lock:
            if not anlage._such["laeuft"]:
                return
        time.sleep(0.05)
    raise AssertionError("Suche endet nicht")


class TestAnlage(unittest.TestCase):
    def setUp(self):
        FUNKTIONSCODES.clear()
        self.daten = tempfile.mkdtemp()
        self.pause_alt = anlage.PAUSE_S
        anlage.PAUSE_S = 0.01
        anlage._such.update({"laeuft": False, "ergebnis": [], "fehler": None})
        self.srv = None

    def tearDown(self):
        anlage.PAUSE_S = self.pause_alt
        if self.srv:
            self.srv.shutdown()
            self.srv.server_close()
        shutil.rmtree(self.daten, ignore_errors=True)

    def suche(self, tabelle):
        self.srv = starte_dongle(tabelle)
        anlage.MODBUS_PORT = self.srv.server_address[1]
        self.assertTrue(anlage.suche_starten("127.0.0.1/32"))
        warte_suche()
        return anlage.suche_status(self.daten)

    def test_findet_hybrid(self):
        s = self.suche({0x0000: regs("H34A0000000002"), 0x000E: regs("X3-Hybrid G4")})
        self.assertEqual(len(s["ergebnis"]), 1)
        g = s["ergebnis"][0]
        self.assertEqual((g["seriennr"], g["modell"], g["art"]), ("H34A0000000002", "X3-Hybrid G4", "hybrid"))

    def test_findet_pro_und_mic(self):
        g = self.suche({0x0000: regs("10K00000000001"), 0x000E: regs("X3-HYB-G4 PRO")})["ergebnis"][0]
        self.assertEqual(g["art"], "pro")
        self.srv.shutdown()
        self.srv.server_close()
        g = self.suche({0x0300: regs("MC200000000003")})["ergebnis"][0]
        self.assertEqual((g["art"], g["seriennr"]), ("mic", "MC200000000003"))

    def test_andere_geraete_werden_ignoriert(self):
        self.assertEqual(self.suche({0x0000: regs("SunS")})["ergebnis"], [])       # zum Beispiel der DataHub

    def test_suche_liest_nur(self):
        self.suche({0x0000: regs("H34A0000000002"), 0x000E: regs("X3-Hybrid G4")})
        self.assertTrue(FUNKTIONSCODES)
        self.assertEqual(set(FUNKTIONSCODES), {3})

    def test_uebernehmen_mit_vorbelegung(self):
        self.suche({0x0300: regs("MC200000000003")})
        anlage.uebernehmen(self.daten, "MC200000000003", "MIC 5 kW")
        w = anlage.lade(self.daten)["wechselrichter"][0]
        self.assertEqual(w["name"], "MIC 5 kW")
        self.assertEqual(len(w["eingaenge"]), 2)
        self.assertEqual((w["eingaenge"][0]["module"], w["eingaenge"][0]["modul_wp"], w["eingaenge"][0]["azimut_grad"]), (12, 440, 180))
        self.assertFalse(w["eingaenge"][1]["belegt"])
        with self.assertRaises(anlage.AnlageFehler):
            anlage.uebernehmen(self.daten, "MC200000000003", "x")                 # doppelt
        with self.assertRaises(anlage.AnlageFehler):
            anlage.uebernehmen(self.daten, "unbekannt", "x")

    def test_pro_hat_drei_eingaenge(self):
        self.suche({0x0000: regs("10K00000000001"), 0x000E: regs("X3-HYB-G4 PRO")})
        anlage.uebernehmen(self.daten, "10K00000000001")
        w = anlage.lade(self.daten)["wechselrichter"][0]
        self.assertEqual((w["name"], len(w["eingaenge"])), ("PRO", 3))

    def test_verschattungsprofil_bleibt_erhalten_und_wird_geprueft(self):
        self.suche({0x0000: regs("H34A0000000002"), 0x000E: regs("X3-Hybrid G4")})
        anlage.uebernehmen(self.daten, "H34A0000000002", "Hybrid")
        e1 = {"belegt": True, "module": 8, "modul_wp": 460, "neigung_grad": 30, "azimut_grad": 180, "verschattung_prozent": 0}
        profil = {"punkte": [[140, 10], [180, 70]], "hoehe_voll": 17, "hoehe_null": 35}
        anlage.eingaenge_speichern(self.daten, "H34A0000000002", "Hybrid", [dict(e1, verschattung_profil=profil), dict(e1)])
        w = anlage.lade(self.daten)["wechselrichter"][0]
        self.assertEqual(w["eingaenge"][0]["verschattung_profil"]["punkte"], [[140, 10], [180, 70]])
        self.assertNotIn("verschattung_profil", w["eingaenge"][1])
        # Die Einstellungsseite sendet kein Profil: Es darf dadurch nicht verloren gehen
        anlage.eingaenge_speichern(self.daten, "H34A0000000002", "Hybrid", [dict(e1, module=9), dict(e1)])
        w = anlage.lade(self.daten)["wechselrichter"][0]
        self.assertEqual((w["eingaenge"][0]["module"], w["eingaenge"][0]["verschattung_profil"]["hoehe_null"]), (9, 35))
        for schlecht in ({"punkte": []}, {"punkte": [[1]]}, {"punkte": [[400, 10]]}, {"punkte": [[100, 120]]}, "x"):
            with self.assertRaises(anlage.AnlageFehler):
                anlage.eingaenge_speichern(self.daten, "H34A0000000002", "Hybrid", [dict(e1, verschattung_profil=schlecht), dict(e1)])

    def test_eingaenge_speichern_und_pruefen(self):
        self.suche({0x0000: regs("H34A0000000002"), 0x000E: regs("X3-Hybrid G4")})
        anlage.uebernehmen(self.daten, "H34A0000000002", "Hybrid")
        gut = [{"belegt": True, "module": 8, "modul_wp": 460, "neigung_grad": 30, "azimut_grad": 190, "verschattung_prozent": 5},
               {"belegt": True, "module": "8", "modul_wp": "460", "neigung_grad": "30,5", "azimut_grad": "190", "verschattung_prozent": 0}]
        anlage.eingaenge_speichern(self.daten, "H34A0000000002", "Hybrid 8 kW", gut)
        w = anlage.lade(self.daten)["wechselrichter"][0]
        self.assertEqual((w["name"], w["eingaenge"][0]["kwp"], w["eingaenge"][1]["neigung_grad"]), ("Hybrid 8 kW", 3.68, 30.5))
        for schlecht in ({"module": 0}, {"module": 101}, {"neigung_grad": 91}, {"azimut_grad": 361}, {"modul_wp": 20}, {"verschattung_prozent": 120},
                         {"module": "abc"}, {"neigung_grad": None}):
            e = dict(gut[0]); e.update(schlecht)
            with self.assertRaises(anlage.AnlageFehler, msg=str(schlecht)):
                anlage.eingaenge_speichern(self.daten, "H34A0000000002", "Hybrid", [e])
        with self.assertRaises(anlage.AnlageFehler):
            anlage.eingaenge_speichern(self.daten, "H34A0000000002", "<b>", gut)
        with self.assertRaises(anlage.AnlageFehler):
            anlage.eingaenge_speichern(self.daten, "gibt-es-nicht", "x", gut)
        self.assertEqual(anlage.lade(self.daten)["wechselrichter"][0]["name"], "Hybrid 8 kW")      # nach Fehlern unverändert

    def test_unbelegter_eingang_braucht_keine_werte(self):
        self.suche({0x0300: regs("MC200000000003")})
        anlage.uebernehmen(self.daten, "MC200000000003", "MIC")
        anlage.eingaenge_speichern(self.daten, "MC200000000003", "MIC", [
            {"belegt": True, "module": 12, "modul_wp": 440, "neigung_grad": 35, "azimut_grad": 180}, {"belegt": False}])
        z = anlage.zusammenfassung(self.daten)
        self.assertEqual((z["kwp"], z["unvollstaendig"], z["standort_fehlt"]), (5.28, [], True))

    def test_zusammenfassung_zeigt_fehlendes(self):
        self.suche({0x0300: regs("MC200000000003")})
        anlage.uebernehmen(self.daten, "MC200000000003", "MIC")
        z = anlage.zusammenfassung(self.daten)
        self.assertEqual(z["unvollstaendig"], ["MIC, Eingang 1"])       # Neigung fehlt noch

    def test_standort_wird_gerundet(self):
        anlage.anlage_speichern(self.daten, "52,5234", "13.4049", "22")
        d = anlage.lade(self.daten)
        self.assertEqual((d["standort"], d["akku"]["kapazitaet_kwh"]), ({"breite": 52.52, "laenge": 13.4}, 22.0))
        anlage.anlage_speichern(self.daten, "", "", 22)                               # Standort wieder leeren
        self.assertIsNone(anlage.lade(self.daten)["standort"]["breite"])
        for b, l, k in (("91", "10", 22), ("50", "181", 22), ("50", "", 22), ("x", "10", 22), ("50", "10", 0), ("50", "10", 500), ("50", "10", "")):
            with self.assertRaises(anlage.AnlageFehler):
                anlage.anlage_speichern(self.daten, b, l, k)

    def test_defekte_datei(self):
        os.makedirs(os.path.join(self.daten, "konfig"))
        with open(os.path.join(self.daten, "konfig", "anlage.json"), "w") as f:
            f.write("{kaputt")
        self.assertEqual(anlage.lade(self.daten)["wechselrichter"], [])


class TestGuiEinstellungen(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()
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

    def test_seite_und_daten(self):
        with urllib.request.urlopen(self.basis + "/einstellungen", timeout=5) as r:
            seite = r.read().decode("utf-8")
        self.assertIn("Zuordnung: USB-RS485-Adapter und Geräte", seite)
        self.assertIn("Gerät hinzufügen", seite)                         # die Suchen liegen seit Schritt 4d im Fenster „Gerät hinzufügen“
        self.assertNotIn("Über WLAN suchen (Dongles im Netz)", seite)    # die alten Suchkarten gibt es nicht mehr
        with urllib.request.urlopen(self.basis + "/api/einstellungen", timeout=5) as r:
            j = json.loads(r.read())
        self.assertEqual(j["anlage"]["akku"]["kapazitaet_kwh"], 22.0)
        self.assertIn("zusammenfassung", j)

    def test_speichern_und_fehler(self):
        self.assertEqual(self.post("/api/einstellungen/anlage", {"breite": "52.5", "laenge": "13.4", "kapazitaet_kwh": 22})[0], 200)
        self.assertEqual(self.post("/api/einstellungen/anlage", {"breite": "500", "laenge": "13.4", "kapazitaet_kwh": 22})[0], 400)
        self.assertEqual(self.post("/api/einstellungen/wr_uebernehmen", {"seriennr": "x"})[0], 400)
        self.assertEqual(self.post("/api/einstellungen/wr_speichern", {"schluessel": "x", "name": "n", "eingaenge": []})[0], 400)
        self.assertEqual(self.post("/api/einstellungen/wr_entfernen", {"schluessel": "x"})[0], 400)
        self.assertEqual(self.post("/api/einstellungen/wr_loeschen_alles", {})[0], 404)
        self.assertEqual(self.post("/api/regler/vorgabe", {"w": 1})[0], 404)               # weiterhin kein Weg zu den Wechselrichtern


if __name__ == "__main__":
    unittest.main()
