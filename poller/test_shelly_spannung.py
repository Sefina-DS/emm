import json, os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shelly_spannung as ss


class Shelly(unittest.TestCase):
    def test_lasten_ohne_ip_werden_ignoriert(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "l.json")
            json.dump({"lasten": [{"name": "a", "ip": "1.2.3.4"}, {"name": "b"}]}, open(p, "w"))
            self.assertEqual([l["name"] for l in ss.lade_lasten(p)], ["a"])

    def test_lesen_ok_und_fehler(self):
        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return json.dumps({"output": False, "apower": 0.0, "voltage": 225.0, "current": 0.0}).encode()
        with mock.patch("urllib.request.urlopen", return_value=R()) as u:
            e = ss.lese({"name": "x", "phase": 1, "ip": "1.2.3.4", "ausgang": 0})
        self.assertEqual((e["v"], e["an"], e["phase"]), (225.0, False, 1))
        self.assertIn("Switch.GetStatus", u.call_args[0][0])          # nur dieser lesende Aufruf
        with mock.patch("urllib.request.urlopen", side_effect=OSError("weg")):
            e = ss.lese({"name": "x", "ip": "1.2.3.4"})
        self.assertIsNone(e["v"])
        self.assertEqual(e["fehler"], "OSError")



class ErzeugerTest(unittest.TestCase):
    def test_lade_und_lese_erzeuger(self):
        import json, os, tempfile
        from unittest import mock
        import shelly_spannung as sp
        with tempfile.TemporaryDirectory() as d:
            pfad = os.path.join(d, "anlage.json")
            with open(pfad, "w") as f:
                json.dump({"wechselrichter": [{"art": "hybrid", "name": "H"}, {"art": "shelly", "name": "Balkon", "ip": "1.2.3.4", "abfrage": "/rpc/PM1.GetStatus?id=0"}]}, f)
            e = sp.lade_erzeuger(pfad)
            self.assertEqual([x["name"] for x in e], ["Balkon"])
            self.assertEqual(sp.lade_erzeuger(os.path.join(d, "fehlt.json")), [])
        class Antwort:
            def __init__(self, daten):
                self.daten = daten
            def read(self):
                return json.dumps(self.daten).encode()
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        st = {"apower": -88.26, "voltage": 231.0, "aenergy": {"total": 12.5}, "ret_aenergy": {"total": 3.0}}
        with mock.patch.object(sp.urllib.request, "urlopen", lambda url, timeout=1.5: Antwort(st)):
            r = sp.lese_erzeuger(e[0] if False else {"name": "Balkon", "ip": "1.2.3.4", "abfrage": "/rpc/PM1.GetStatus?id=0"})
        self.assertEqual((r["w"], r["v"], r["wh"], r["rueck_wh"]), (-88.3, 231.0, 12.5, 3.0))      # roh, Vorzeichen wird beim Auswerten angewandt
        z = sp.zeile([], 1000.0, [r])
        self.assertEqual(z["erzeuger"][0]["name"], "Balkon")
        self.assertNotIn("erzeuger", sp.zeile([], 1000.0, []))

if __name__ == "__main__":
    unittest.main()
