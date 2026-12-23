import http.server
import json
import os
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.parse

from emm.kern import lasten, lastautomatik, lasttreiber, netzgrenze, netzschalten

T = 1_800_000_000.0


class Relais(http.server.BaseHTTPRequestHandler):
    """Nachgebautes Shelly-Relais auf dem eigenen Rechner."""
    an, timer = True, None

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        if u.path == "/rpc/Switch.Set":
            type(self).an = q["on"] == "true"
        b = json.dumps({"output": type(self).an, "timer_duration": type(self).timer}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


class Schalten(unittest.TestCase):
    def setUp(self):
        self.ordner = tempfile.TemporaryDirectory()
        self.d = self.ordner.name
        self.relais = type("R", (Relais,), {"an": True, "timer": None})
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.relais)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        port = unittest.mock.patch.object(lasten, "PORT", self.srv.server_port)          # Shellys haben Port 80
        port.start()
        self.addCleanup(port.stop)
        self.last = {"schluessel": "l1", "name": "Boiler", "ip": "127.0.0.1", "ausgang": 0}

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.ordner.cleanup()

    def takt(self, art, t, grenze=4200, eigen=(), wunsch=()):
        ent = {"netz_w": -3000, "netzgrenze": {"grenze_w": grenze, "zuteilung": [{"name": "Boiler", "last": "l1", "art": art}]}}
        live = [dict(self.last, an=self.relais.an, leistung_w=6000 if self.relais.an else 0)]
        return netzschalten.anwenden(self.d, ent, live, t, eigen=eigen, wunsch=wunsch, schalten=lasten._schalten_direkt)

    def arten(self):
        return [x["art"] for x in netzschalten.protokoll(self.d) if x["art"] != "MESSUNG"]

    def test_ohne_freigabe_passiert_nichts(self):
        self.assertEqual(self.takt("aus", T), set())
        self.assertTrue(self.relais.an)
        self.assertEqual(netzschalten.protokoll(self.d), [])

    def test_aus_und_nach_der_begrenzung_wieder_ein(self):
        netzschalten.schalten_setzen(self.d, True)
        self.assertEqual(self.takt("aus", T), {"l1"})
        self.assertFalse(self.relais.an)
        self.takt("frei", T + 30, grenze=None)
        self.assertFalse(self.relais.an)                                 # Mindestzeit
        self.takt("frei", T + 90, grenze=None)
        self.assertTrue(self.relais.an)
        self.assertEqual(self.arten(), ["AUS", "WIEDER_EIN"])
        self.assertEqual(netzschalten.gemerkt(self.d), {})

    def test_von_aussen_wieder_eingeschaltet_wird_erneut_ausgeschaltet(self):
        netzschalten.schalten_setzen(self.d, True)
        self.takt("aus", T)
        self.relais.an = True
        self.takt("aus", T + 15)
        self.assertFalse(self.relais.an)
        self.takt("frei", T + 120, grenze=None)
        self.assertTrue(self.relais.an)

    def test_mit_timer_oder_automatik_nicht_von_selbst_ein(self):
        netzschalten.schalten_setzen(self.d, True)
        self.relais.timer = 900
        self.takt("aus", T)
        self.takt("frei", T + 90, grenze=None)
        self.assertFalse(self.relais.an)
        self.relais.an, self.relais.timer = True, None
        self.takt("aus", T + 200, eigen={"l1"})
        self.takt("frei", T + 300, grenze=None)
        self.assertFalse(self.relais.an)
        self.assertEqual(netzschalten.gemerkt(self.d), {})

    def test_freigabe_entzogen_gibt_wieder_frei(self):
        netzschalten.schalten_setzen(self.d, True)
        self.takt("aus", T)
        netzschalten.schalten_setzen(self.d, False)
        self.takt("aus", T + 5)
        self.assertTrue(self.relais.an)

    def test_gestoerte_rechnung_veraendert_nichts(self):
        netzschalten.schalten_setzen(self.d, True)
        self.takt("aus", T)
        netzschalten.anwenden(self.d, {"netzgrenze": {"fehler": "x"}}, [dict(self.last, an=False)], T + 500, schalten=lasten._schalten_direkt)
        self.assertFalse(self.relais.an)

    def test_ganze_kette_grenze_der_steuerbox_schaltet_das_relais(self):
        last = dict(self.last, nennleistung_w=6000, gen=4, kennung="k", phase=1, prioritaet=0)
        os.makedirs(os.path.join(self.d, "konfig"))
        os.makedirs(os.path.join(self.d, "bericht"))
        with open(os.path.join(self.d, "konfig", "lasten.json"), "w", encoding="utf-8") as f:
            json.dump({"lasten": [last]}, f)
        netzgrenze.geraet_setzen(self.d, {"name": "Boiler", "kategorie": "waermepumpe", "stellweg": "ein_aus", "steuve": True, "anschluss_w": 6000, "last": "l1"})
        netzschalten.schalten_setzen(self.d, True)

        def box(grenze, stand):
            with open(os.path.join(self.d, "konfig", "eebus.json"), "w") as f:
                json.dump({"an": True, "failsafe_w": 4200}, f)
            with open(os.path.join(self.d, "bericht", "eebus_lpc.json"), "w") as f:
                json.dump({"version": 1, "stand": stand, "zustand": "gefuehrt", "grenze_w": grenze, "gueltig_bis": None, "failsafe_w": 4200}, f)

        z, zt, t = lastautomatik.neuer_zustand(), {"eigen": {}}, time.time()
        live = lambda d: [dict(last, an=self.relais.an, leistung_w=6000 if self.relais.an else 0, erreichbar=True)]
        box(4200, t)
        z, letzte, _ = lasttreiber.durchlauf(self.d, z, [], 0.0, zt, [], live_fn=live, t=t, schalten=lasten._schalten_direkt)
        self.assertFalse(self.relais.an)
        box(None, t + 90)
        lasttreiber.durchlauf(self.d, z, [], letzte, zt, [], live_fn=live, t=t + 90, schalten=lasten._schalten_direkt)
        self.assertTrue(self.relais.an)
        self.assertEqual(self.arten(), ["AUS", "WIEDER_EIN"])


if __name__ == "__main__":
    unittest.main()
