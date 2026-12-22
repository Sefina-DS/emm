import http.server
import json
import os
import stat
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.hersteller.hoymiles import opendtu
from emm.kern import zugaenge


class Ablage(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.p = os.path.join(self.t.name, "z.json")

    def test_setzen_lesen_loeschen_und_nie_das_passwort_in_gesetzt(self):
        self.assertEqual(zugaenge.gesetzt("g1", self.p), {"gesetzt": False, "benutzer": None})
        zugaenge.setzen("g1", "admin", "geheim", self.p)
        self.assertEqual(zugaenge.gesetzt("g1", self.p), {"gesetzt": True, "benutzer": "admin"})
        self.assertNotIn("geheim", json.dumps(zugaenge.gesetzt("g1", self.p)))
        self.assertEqual(zugaenge.lesen("g1", self.p), ("admin", "geheim"))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(self.p).st_mode), 0o600)
        zugaenge.loeschen("g1", self.p)
        self.assertIsNone(zugaenge.lesen("g1", self.p))

    def test_ungueltige_angaben(self):
        for b, pw in (("", "x"), ("a", ""), ("a\n", "x"), ("a", "x" * 201)):
            with self.assertRaises(zugaenge.ZugangFehler):
                zugaenge.setzen("g", b, pw, self.p)
        self.assertFalse(os.path.exists(self.p))

    def test_fehlermeldung_enthaelt_kein_passwort(self):
        try:
            zugaenge.setzen("g", "", "geheimes-passwort", self.p)
        except zugaenge.ZugangFehler as e:
            self.assertNotIn("geheimes-passwort", str(e))


def _dtu(passwort_ok):
    import base64
    erwartet = "Basic " + base64.b64encode(b"admin:" + passwort_ok.encode()).decode()

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/inverter/list":
                if self.headers.get("Authorization") != erwartet:
                    self.send_response(401)
                    self.end_headers()
                    return
                b = json.dumps({"inverter": [{"name": "Dach", "serial": "11", "type": "HMS-800-2T"}]}).encode()
            elif self.path == "/api/limit/status":
                b = json.dumps({"11": {"limit_relative": 100, "max_power": 800, "limit_set_status": "Ok"}}).encode()
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b)

        def log_message(self, *a):
            pass
    s = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


class Pruefung(unittest.TestCase):
    def setUp(self):
        self._port = opendtu.PORT
        self.s = _dtu("richtig")
        self.addCleanup(lambda: (self.s.shutdown(), self.s.server_close()))
        opendtu.PORT = self.s.server_address[1]
        self.addCleanup(lambda: setattr(opendtu, "PORT", self._port))

    def test_richtiges_passwort(self):
        r = opendtu.zugang_pruefen("127.0.0.1", "admin", "richtig")
        self.assertEqual(r["anmeldung"], "ok")
        self.assertEqual(r["wechselrichter"], [{"name": "Dach", "seriennr": "11", "typ": "HMS-800-2T", "limit_relativ": 100, "leistung_max_w": 800, "limit_status": "Ok"}])
        self.assertIn("nichts geschrieben", r["hinweis"])

    def test_falsches_passwort(self):
        r = opendtu.zugang_pruefen("127.0.0.1", "admin", "falsch")
        self.assertEqual((r["anmeldung"], r["wechselrichter"]), ("abgelehnt", []))
        self.assertNotIn("falsch", r["hinweis"])

    def test_nicht_erreichbar(self):
        opendtu.PORT = 1
        self.assertEqual(opendtu.zugang_pruefen("127.0.0.1", "admin", "x", timeout=0.5)["anmeldung"], "nicht_erreichbar")


class Schnittstelle(unittest.TestCase):
    def test_nur_fuer_http_geraete_und_ohne_passwort_in_der_antwort(self):
        from emm.kern import geraeteregister as gr
        from emm.oberflaeche import gui
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        gr.funde_eintragen(t.name, [gr.fund_http_geraet(dict(ip="192.0.2.9", typ="OpenDTU", erkannt=True)),
                                    gr._fund("shelly:x", "shelly", "http", "192.0.2.8", "S", None, None, None, [], "g")])
        r = gui._zugang_setzen(t.name, {"schluessel": "http-geraet:192.0.2.9", "benutzer": "admin", "passwort": "geheim"})
        self.assertEqual(r, {"gesetzt": True, "benutzer": "admin"})
        self.assertNotIn("geheim", json.dumps(gr.geraete(t.name)))
        self.assertEqual(zugaenge.lesen("http-geraet:192.0.2.9", zugaenge.pfad_fuer(t.name)), ("admin", "geheim"))
        self.assertFalse(os.path.exists(os.path.join(t.name, "konfig", "geraetezugaenge.json")))      # nicht in einem gesicherten Ordner
        with self.assertRaises(zugaenge.ZugangFehler):
            gui._zugang_setzen(t.name, {"schluessel": "shelly:x", "benutzer": "a", "passwort": "b"})


if __name__ == "__main__":
    unittest.main()
