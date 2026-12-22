import http.server
import json
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.hersteller.hoymiles import opendtu
from emm.kern import geraeteregister as gr, modbus_suche


def _server(antworten):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in antworten:
                b = json.dumps(antworten[self.path]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *a):
            pass
    s = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


class Opendtu(unittest.TestCase):
    def setUp(self):
        self._port = opendtu.PORT

    def tearDown(self):
        opendtu.PORT = self._port

    def _probe(self, antworten):
        s = _server(antworten)
        self.addCleanup(lambda: (s.shutdown(), s.server_close()))
        opendtu.PORT = s.server_address[1]
        return opendtu.erkennen("127.0.0.1")

    def test_opendtu_wird_erkannt_mit_wechselrichtern(self):
        f = self._probe({"/api/system/status": {"hostname": "dtu1", "git_hash": "abc123", "pioenv": "generic_esp32"},
                         "/api/livedata/status": {"inverters": [{"name": "Dach", "serial": "114100000001", "reachable": True}]},
                         "/api/livedata/status?inv=114100000001": {"inverters": [{"serial": "114100000001", "DC": {"0": {}, "1": {}}}]},
                         "/api/devinfo/status?inv=114100000001": {"hw_model_name": "HMS-800-2T", "max_power": 800}})
        self.assertTrue(f["erkannt"])
        self.assertEqual((f["typ"], f["hostname"], f["firmware"]), ("OpenDTU", "dtu1", "abc123"))
        self.assertEqual(f["wechselrichter"], [{"name": "Dach", "seriennr": "114100000001", "erreichbar": True, "modell": "HMS-800-2T", "nennleistung_w": 800, "eingaenge": 2}])

    def test_fremdes_json_wird_nur_als_unerkannt_aufgezaehlt(self):
        f = self._probe({"/api/system/status": {"etwas": 1}})
        self.assertFalse(f["erkannt"])
        self.assertEqual(f["schluessel"], ["etwas"])

    def test_ohne_antwort_kein_fund(self):
        self.assertIsNone(self._probe({}))                                  # 404 wie bei einem Shelly oder Router

    def test_fund_ins_register_ohne_funktion(self):
        fund = gr.fund_http_geraet(dict(ip="192.0.2.9", typ="OpenDTU", erkannt=True, hostname="dtu1", firmware="abc", schluessel=["git_hash"], wechselrichter=[]))
        self.assertEqual((fund["art"], fund["weg"], fund["angebot"], fund["unterstuetzt"]), ("http-geraet", "http", [], False))
        self.assertEqual(fund["schluessel"], "http-geraet:192.0.2.9")

    def test_http_proben_melden_sich_an(self):
        from emm.kern import treiberregister
        treiberregister.lade_hersteller()
        self.assertIn(opendtu.erkennen, modbus_suche.HTTP_PROBEN)


ANTWORT = {"inverters": [{"serial": "114100000001", "name": "Dach", "reachable": True, "producing": True,
                          "AC": {"0": {"Power": {"v": 66.7, "u": "W", "d": 1}, "Voltage": {"v": 231.4, "u": "V", "d": 1}}},
                          "DC": {"0": {"Power": {"v": 33.7, "u": "W", "d": 1}, "Voltage": {"v": 32.4, "u": "V", "d": 1}, "Current": {"v": 1.04, "u": "A", "d": 2}, "YieldDay": {"v": 91, "u": "Wh", "d": 0}},
                                 "1": {"Power": {"v": 36.6}, "Voltage": {"v": 32.8}, "Current": {"v": 1.11}, "YieldDay": {"v": 80}}},
                          "INV": {"0": {"YieldDay": {"v": 171, "u": "Wh"}, "YieldTotal": {"v": 1471.194, "u": "kWh"}, "Temperature": {"v": 10.7, "u": "°C"}}}}]}
G = {"schluessel": "opendtu-wr:114100000001", "art": "erzeuger", "name": "Dach", "ip": "192.0.2.9", "serial": "114100000001"}


class Lesen(unittest.TestCase):
    def test_eintrag_mit_eingaengen(self):
        from emm.hersteller.hoymiles import lesen
        e = lesen.eintrag(G, ANTWORT)
        self.assertEqual((e["w"], e["v"], e["wh"], e["heute_wh"], e["temp_c"], e["erreichbar"]), (66.7, 231.4, 1471194.0, 171, 10.7, True))
        self.assertEqual([(x["w"], x["v"], x["a"], x["heute_wh"]) for x in e["eingaenge"]], [(33.7, 32.4, 1.04, 91), (36.6, 32.8, 1.11, 80)])
        self.assertNotIn("fehler", e)

    def test_nicht_erreichbar_ist_null_watt_kein_fehler(self):
        from emm.hersteller.hoymiles import lesen
        a = json.loads(json.dumps(ANTWORT))
        a["inverters"][0]["reachable"] = False
        e = lesen.eintrag(G, a)
        self.assertEqual((e["w"], e["erreichbar"], [x["w"] for x in e["eingaenge"]]), (0.0, False, [None, None]))
        self.assertNotIn("fehler", e)

    def test_fehler_und_fehlender_wechselrichter(self):
        from emm.hersteller.hoymiles import lesen
        self.assertEqual(lesen.eintrag(G, None, "URLError")["fehler"], "URLError")
        self.assertIn("fehler", lesen.eintrag(dict(G, serial="999"), ANTWORT))
        self.assertIsNone(lesen.eintrag(G, None, "x")["w"])

    def test_zeile_und_pfad(self):
        from emm.hersteller.hoymiles import lesen
        z = lesen.zeile([], [lesen.eintrag(G, ANTWORT)], 1000.0)
        self.assertEqual((z["dev"], len(z["erzeuger"])), ("opendtu", 1))
        self.assertEqual(lesen.pfad(G), "/api/livedata/status?inv=114100000001")

    def test_geraete_aus_anlage(self):
        from emm.hersteller.hoymiles import lesen
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        p = os.path.join(t.name, "anlage.json")
        json.dump({"wechselrichter": [{"schluessel": "opendtu-wr:1", "art": "opendtu", "name": "A", "ip": "192.0.2.9", "seriennr": "1"},
                                      {"art": "shelly", "name": "S", "ip": "192.0.2.8"}, {"art": "opendtu", "name": "ohne"}]}, open(p, "w"))
        self.assertEqual([g["serial"] for g in lesen.geraete({"anlage": p})], ["1"])


class Einrichten(unittest.TestCase):
    def test_wechselrichter_einrichten_und_wieder_aus(self):
        from emm.kern import anlage, geraeteregister as gr
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        fund = dict(ip="192.0.2.9", typ="OpenDTU", erkannt=True, hostname="h", firmware="f", schluessel=[],
                    wechselrichter=[{"name": "Dach", "seriennr": "114100000001", "modell": "HMS-800-2T", "nennleistung_w": 800, "eingaenge": 2, "erreichbar": True}])
        gr.funde_eintragen(t.name, gr.funde_http(fund))
        k = "opendtu-wr:114100000001"
        g = {x["schluessel"]: x for x in gr.geraete(t.name)}
        self.assertEqual([f["funktion"] for f in g[k]["funktionen"]], ["erzeuger"])
        self.assertTrue(g[k]["fund"]["unterstuetzt"])
        gr.einrichten(t.name, k, "erzeuger", name="Balkon")
        w = anlage.lade(t.name)["wechselrichter"][0]
        self.assertEqual((w["art"], w["ip"], w["seriennr"], len(w["eingaenge"]), w["nennleistung_w"], w["vorzeichen"]), ("opendtu", "192.0.2.9", "114100000001", 2, 800, "positiv"))
        self.assertEqual(anlage.dienst_soll(w), "emm-kommunikator@opendtu-http-01")
        self.assertEqual(gr.zustand(t.name, k, "erzeuger"), "aktiv")
        gr.schalten(t.name, k, "erzeuger", False)
        self.assertEqual(anlage.lade(t.name)["wechselrichter"], [])
        gr.schalten(t.name, k, "erzeuger", True)
        self.assertEqual(anlage.lade(t.name)["wechselrichter"][0]["art"], "opendtu")


if __name__ == "__main__":
    unittest.main()
