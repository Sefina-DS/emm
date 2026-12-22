"""Schnittstelle des Geräteregisters in der Oberfläche: Liste, Hinweistext, Schalten nur nach Bestätigung, Kapazität; die Seite enthält die Karte."""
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
from emm.kern import anlage, lasten                # noqa: E402
from emm.oberflaeche import gui                    # noqa: E402

EIN = [{"nr": 1, "belegt": True, "module": 4, "modul_wp": 400, "neigung_grad": 30, "azimut_grad": 180, "verschattung_prozent": 0}]
HYB = {"schluessel": "H1", "seriennr": "H1", "name": "Hybrid", "modell": "X3", "art": "hybrid", "ip": "192.0.2.1", "eingaenge": EIN, "transport": {"art": "rs485", "aktiv": True}}
PRO = dict(HYB, schluessel="P1", seriennr="P1", name="PRO", art="pro")


class GeraeteApi(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.daten, "konfig"))
        anlage._speichere(self.daten, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "akku": {"kapazitaet_kwh": 22.0},
                                       "wechselrichter": [HYB, PRO], "netzzaehler": {"quelle": "wr:H1"}})
        lasten._speichere(self.daten, {"version": 1, "lasten": []})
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

    def test_liste_baut_register_auf(self):
        d = self.get("/api/geraete")
        z = {(g["schluessel"], f["funktion"]): f["zustand"] for g in d["geraete"] for f in g["funktionen"]}
        self.assertEqual(z[("H1", "netzzaehler")], "aktiv")
        self.assertEqual(z[("P1", "netzzaehler")], "inaktiv")
        self.assertEqual(d["akku"]["kapazitaet_kwh"], 22.0)

    def test_wiederholter_abruf_schreibt_nicht_neu(self):
        self.get("/api/geraete")
        pfad = os.path.join(self.daten, "konfig", "geraete.json")
        t = os.stat(pfad).st_mtime_ns
        self.get("/api/geraete")
        self.assertEqual(os.stat(pfad).st_mtime_ns, t)

    def test_hinweis_schaltet_nichts(self):
        self.get("/api/geraete")
        code, r = self.post("/api/geraete/hinweis", {"schluessel": "P1", "funktion": "netzzaehler", "aktiv": True})
        self.assertEqual(code, 200)
        self.assertIn("Netzzähler", r["hinweis"])
        self.assertEqual(anlage.lade(self.daten)["netzzaehler"]["quelle"], "wr:H1")

    def test_schalten_nur_mit_bestaetigung(self):
        self.get("/api/geraete")
        code, r = self.post("/api/geraete/schalten", {"schluessel": "P1", "funktion": "netzzaehler", "aktiv": True})
        self.assertEqual(code, 400)
        self.assertEqual(anlage.lade(self.daten)["netzzaehler"]["quelle"], "wr:H1")
        code, r = self.post("/api/geraete/schalten", {"schluessel": "P1", "funktion": "netzzaehler", "aktiv": True, "bestaetigt": "ja"})
        self.assertEqual(code, 400)                                   # nur der Wert true zählt
        code, r = self.post("/api/geraete/schalten", {"schluessel": "P1", "funktion": "netzzaehler", "aktiv": True, "bestaetigt": True})
        self.assertEqual(code, 200)
        self.assertEqual(anlage.lade(self.daten)["netzzaehler"]["quelle"], "wr:P1")

    def test_fehler_wird_400(self):
        self.get("/api/geraete")
        code, r = self.post("/api/geraete/schalten", {"schluessel": "X", "funktion": "last", "aktiv": True, "bestaetigt": True})
        self.assertEqual(code, 400)
        self.assertIn("fehler", r)

    def test_kapazitaet(self):
        self.get("/api/geraete")
        code, _ = self.post("/api/geraete/kapazitaet", {"schluessel": "H1", "kwh": 10.5})
        self.assertEqual(code, 200)
        self.assertEqual(self.get("/api/geraete")["akku"]["kapazitaet_kwh"], 10.5)
        for schlecht in (0, -3, "x", None):
            self.assertEqual(self.post("/api/geraete/kapazitaet", {"schluessel": "H1", "kwh": schlecht})[0], 400)

    def test_seite_hat_karte(self):
        with urllib.request.urlopen(self.basis + "/einstellungen", timeout=5) as r:
            seite = r.read().decode("utf-8")
        self.assertIn("Funktionen der Geräte", seite)
        self.assertIn("/api/geraete/schalten", seite)
        self.assertIn("bestaetigt: true", seite)
        self.assertIn("Funktionen dieses Geräts", seite)                  # Abschnitt im Gerätefenster
        self.assertIn("fensterFunktionen(fbox, w)", seite)


if __name__ == "__main__":
    unittest.main()
