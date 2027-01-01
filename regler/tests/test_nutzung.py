"""Ein Hybrid lässt sich auch nur als Netzzähler einrichten (ohne Solarmodule und Akku)."""
import shutil
import tempfile
import unittest

from emm.kern import anlage, geraeteregister as gr, lasten

FUND = {"schluessel": "H-TEST-1", "art": "hybrid", "weg": "modbus-tcp", "adresse": "192.0.2.10", "name": "Hybrid", "typ": "Testgerät", "modell": "Testgerät",
        "angebot": ["wechselrichter", "akku", "netzzaehler"], "unterstuetzt": True, "angaben": {}}


class Nutzung(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.daten, True)
        lasten._speichere(self.daten, {"version": 1, "lasten": []})
        gr.funde_eintragen(self.daten, [dict(FUND)])

    def zustand(self, f):
        return gr.zustand(self.daten, "H-TEST-1", f)

    def test_nur_netzzaehler(self):
        gr.einrichten(self.daten, "H-TEST-1", "wechselrichter", nutzung={"solar": False, "akku": False, "netzzaehler": True})
        w = anlage.lade(self.daten)["wechselrichter"][0]
        self.assertFalse(any(e["belegt"] for e in w["eingaenge"]))
        self.assertEqual((self.zustand("akku"), self.zustand("netzzaehler")), ("inaktiv", "aktiv"))

    def test_ohne_angabe_wie_bisher(self):
        gr.einrichten(self.daten, "H-TEST-1", "wechselrichter")
        self.assertEqual((self.zustand("akku"), self.zustand("netzzaehler")), ("aktiv", "inaktiv"))

    def test_nichts_angekreuzt(self):
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.daten, "H-TEST-1", "wechselrichter", nutzung={"solar": False, "akku": False, "netzzaehler": False})
        self.assertEqual(anlage.lade(self.daten)["wechselrichter"], [])

    def test_teile_einzeln(self):
        def an():
            return {x["teil"]: x["an"] for x in gr.teile(self.daten, "H-TEST-1")}
        self.assertEqual(an(), {"solar": False, "akku": False, "netzzaehler": False})
        gr.teil_setzen(self.daten, "H-TEST-1", "netzzaehler", True)
        self.assertEqual(an(), {"solar": False, "akku": False, "netzzaehler": True})
        gr.teil_setzen(self.daten, "H-TEST-1", "solar", True)
        gr.teil_setzen(self.daten, "H-TEST-1", "akku", True)
        self.assertEqual(an(), {"solar": True, "akku": True, "netzzaehler": True})
        gr.teil_setzen(self.daten, "H-TEST-1", "solar", False)
        self.assertEqual(an(), {"solar": False, "akku": True, "netzzaehler": True})
        gr.teil_setzen(self.daten, "H-TEST-1", "verbindung", False)
        self.assertEqual(an(), {"solar": False, "akku": False, "netzzaehler": False})
        self.assertEqual(anlage.lade(self.daten)["wechselrichter"], [])
        self.assertIsNone(anlage.lade(self.daten).get("netzzaehler"))


if __name__ == "__main__":
    unittest.main()
