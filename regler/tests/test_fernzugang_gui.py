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

from emm.betrieb import fernzugang as fb
from emm.kern import fernzugang as fz
from emm.oberflaeche import gui

K = "A" * 43 + "="
S = "S" * 43 + "="
ANTWORT = fz.KOPF_ANTWORT + "\nServer-Schluessel: %s\nEndpoint: vpn.example.org:51820\nAdresse: 198.51.100.23/32\nErlaubt: 198.51.100.2/32\n" % S


class Dienst(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.z = os.path.join(self.t, "z")
        self.zeit = [1_800_000_000.0]

    def test_status_ohne_helfer_ist_aus(self):
        s = fb.status(self.z)
        self.assertEqual((s["status"]["zustand"], s["beitritt"], s["offen"]), ("aus", None, None))

    def test_anfordern_prueft_vorab_und_legt_nur_die_anforderung_ab(self):
        fb.anfordern("aktivieren", {"name": "Haus Test", "code": "ABCD-EFGH"}, self.z, jetzt=lambda: self.zeit[0])
        a = fb.lies(fb.pfade(self.z)["anforderung"])
        self.assertEqual((a["art"], a["name"], a["code"]), ("aktivieren", "Haus Test", "ABCD-EFGH"))
        self.assertTrue(fb.status(self.z, jetzt=lambda: self.zeit[0])["offen"])
        with self.assertRaises(fb.FernzugangDienstFehler):                      # noch in Arbeit
            fb.anfordern("abschalten", {}, self.z, jetzt=lambda: self.zeit[0])
        self.zeit[0] += fb.OFFEN_MAX_S + 1
        self.assertTrue(fb.status(self.z, jetzt=lambda: self.zeit[0])["offen"]["haengt"])
        fb.anfordern("abschalten", {}, self.z, jetzt=lambda: self.zeit[0])      # eine hängende Anforderung blockiert nicht für immer

    def test_ungueltige_anforderungen(self):
        for art, d in (("zerstoere", {}), ("aktivieren", {"name": "x" * 50, "code": "ABCD-EFGH"}), ("aktivieren", {"name": "ok"}), ("aktivieren", {"name": "ok", "code": "a;b"}),
                       ("antwort", {"code": "ABCD-EFGH", "text": ANTWORT.replace("198.51.100.2/32", "0.0.0.0/0")}), ("einschalten", {})):
            with self.assertRaises(fb.FernzugangDienstFehler, msg=art):
                fb.anfordern(art, d, self.z)
        self.assertFalse(os.path.exists(fb.pfade(self.z)["anforderung"]))

    def test_abschalten_und_zuruecksetzen_brauchen_keinen_code(self):
        fb.anfordern("abschalten", {}, self.z, jetzt=lambda: self.zeit[0])
        self.zeit[0] += 1000
        fb.anfordern("zuruecksetzen", {}, self.z, jetzt=lambda: self.zeit[0])


class Gui(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self._alt = fb.ZUSTAND
        fb.ZUSTAND = os.path.join(self.t, "z")
        self.addCleanup(lambda: setattr(fb, "ZUSTAND", self._alt))
        gui.Handler.daten = self.t
        gui.Handler.anmeldung = False
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gui.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.basis = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def post(self, pfad, d):
        r = urllib.request.Request(self.basis + pfad, data=json.dumps(d).encode(), headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(r, timeout=5) as a:
                return a.status, json.loads(a.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_status_pruefen_und_anfordern(self):
        with urllib.request.urlopen(self.basis + "/api/fernzugang", timeout=5) as r:
            self.assertEqual(json.loads(r.read())["status"]["zustand"], "aus")
        c, r = self.post("/api/fernzugang/pruefen", {"text": ANTWORT})
        self.assertEqual(c, 200)
        self.assertIn("198.51.100.2", r["beschreibung"])
        c, r = self.post("/api/fernzugang/pruefen", {"text": ANTWORT.replace("198.51.100.2/32", "198.51.100.0/24")})
        self.assertEqual(c, 400)
        self.assertIn("einzelne Adresse", r["fehler"])
        c, r = self.post("/api/fernzugang/anfordern", {"art": "aktivieren", "name": "Haus Test", "code": "ABCD-EFGH"})
        self.assertEqual((c, r), (200, {"ok": True}))
        self.assertTrue(os.path.exists(fb.pfade()["anforderung"]))
        c, r = self.post("/api/fernzugang/anfordern", {"art": "abschalten"})
        self.assertEqual(c, 400)                                                  # noch eine Anforderung offen
        with urllib.request.urlopen(self.basis + "/api/fernzugang", timeout=5) as r:
            self.assertEqual(json.loads(r.read())["offen"]["art"], "aktivieren")

    def test_antwort_der_oberflaeche_enthaelt_nie_den_privaten_schluessel(self):
        os.makedirs(fb.ZUSTAND, exist_ok=True)
        fb.schreibe(fb.pfade()["status"], {"zustand": "verbunden", "meldung": "ok", "adresse": "198.51.100.23"})
        with urllib.request.urlopen(self.basis + "/api/fernzugang", timeout=5) as r:
            t = r.read().decode()
        self.assertNotIn("PrivateKey", t)
        self.assertNotIn("schluessel.key", t)

    def test_seite_hat_reiter_und_ablauf(self):
        with urllib.request.urlopen(self.basis + "/einstellungen", timeout=5) as r:
            seite = r.read().decode("utf-8")
        for text in ('id="reiter-fernzugang"', 'id="panel-fernzugang"', "/api/fernzugang/anfordern", "/api/fernzugang/pruefen", "standardmäßig aus", "Freigabecode",
                     "Fernzugang ausschalten", "emm_fernzugang.py code"):
            self.assertIn(text, seite)


if __name__ == "__main__":
    unittest.main()
