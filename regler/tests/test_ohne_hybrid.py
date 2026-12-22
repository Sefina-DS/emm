"""Eine Anlage ohne Hybrid: nur ein Shelly-Netzzähler (HTTP) als Messpunkt. Zeitachse, Leistungsfluss, Kurve und Summen müssen ohne Hybrid laufen."""
import datetime
import json
import os
import tempfile
import time
import unittest

from emm.oberflaeche import gui
from emm.kern import netzzaehler, wiedergabe as w


def _daten(zeilen_w, anlage=None):
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "konfig"))
    os.makedirs(os.path.join(d, "poll"))
    a = {"version": 1, "wechselrichter": [], "shelly_zaehler": [{"ip": "192.0.2.71", "name": "Netzzähler"}], "netzzaehler": {"quelle": "shelly:192.0.2.71"}}
    a.update(anlage or {})
    with open(os.path.join(d, "konfig", "anlage.json"), "w", encoding="utf-8") as f:
        json.dump(a, f)
    jetzt = time.time()
    tag = datetime.date.today().isoformat()
    n = len(zeilen_w)
    with open(os.path.join(d, "poll", "zaehler_%s.jsonl" % tag), "w", encoding="utf-8") as f:
        for i, wert in enumerate(zeilen_w):
            t = jetzt - (n - i) * 3.0
            f.write(json.dumps({"t": datetime.datetime.fromtimestamp(t).isoformat(timespec="seconds"), "ts": round(t, 3), "dev": "zaehler", "quelle": "shelly",
                                "netz_w": wert, "l": [wert / 3] * 3, "v": [230, 230, 230]}) + "\n")
    return d


class TestOhneHybrid(unittest.TestCase):
    def setUp(self):
        gui._cache["v"] = None

    def test_parser_nimmt_netz_w_und_kehrt_das_vorzeichen_um(self):
        z = [json.dumps({"ts": 100.0, "netz_w": 500.0}), json.dumps({"ts": 103.0, "netz_w": -200.0}), json.dumps({"ts": 106.0, "fehler": "URLError"})]
        liste, _ = w._zaehler_aus_poller(z)
        self.assertEqual(liste, [(100.0, -500.0), (103.0, 200.0)])      # intern: Einspeisung positiv

    def test_jetzt_ohne_hybrid_zeigt_netz_und_haus(self):
        d = _daten([900.0] * 20)
        r = gui.jetzt(d)
        self.assertNotIn("fehler", r)
        self.assertEqual(r["fluss"]["netz"], -900)                        # Bezug negativ (wie bei den übrigen Netzquellen)
        self.assertEqual(r["erzeuger"], [])
        self.assertTrue(r["verbindung"]["zaehler"]["online"])

    def test_jetzt_ohne_hybrid_meldet_keinen_hybrid(self):
        """Die Zeitachse aus den Zählerwerten ist kein Gerät: weder `geraete` noch `verbindung` führen einen Hybrid."""
        r = gui.jetzt(_daten([900.0] * 20))
        self.assertNotIn("hybrid", r["geraete"])
        self.assertNotIn("hybrid", r["verbindung"])
        self.assertEqual(list(r["verbindung"]), ["zaehler"])

    def test_haus_ohne_erzeuger_ist_der_bezug(self):
        d = _daten([650.0] * 20)
        r = gui.jetzt(d)
        self.assertEqual(r["fluss"]["haus"], 650)

    def test_tageskurve_hat_punkte(self):
        d = _daten([100.0 + i for i in range(60)])
        leser = w.TagesLeser(d, datetime.date.today().isoformat())
        v = leser.aktualisieren()
        self.assertGreater(len(v.hybrid), 50)
        a = gui._tag_berechnen(v, schritt_s=3, daten=d)
        self.assertGreater(len(a["daten"]), 10)
        self.assertEqual(a["summen"]["produktion"], 0.0)
        self.assertGreater(a["summen"]["bezug"], 0.0)

    def test_zaehler_offline_wenn_keine_neuen_werte(self):
        d = _daten([500.0] * 5)
        pfad = os.path.join(d, "poll", "zaehler_%s.jsonl" % datetime.date.today().isoformat())
        zeilen = [json.loads(x) for x in open(pfad)]
        with open(pfad, "w") as f:
            for z in zeilen:
                z["ts"] -= 60
                f.write(json.dumps(z) + "\n")
        r = gui.jetzt(d)
        self.assertFalse(r["verbindung"]["zaehler"]["online"])

    def test_shelly_kandidat_wird_angeboten(self):
        d = _daten([500.0] * 5)
        k = netzzaehler.kandidaten(d, json.load(open(os.path.join(d, "konfig", "anlage.json"))), [])
        s = [x for x in k if x["id"] == "shelly:192.0.2.71"]
        self.assertEqual(len(s), 1)
        self.assertEqual(s[0]["messung"]["w"], -500)
        self.assertTrue(s[0]["messung"]["liefert_werte"])


if __name__ == "__main__":
    unittest.main()
