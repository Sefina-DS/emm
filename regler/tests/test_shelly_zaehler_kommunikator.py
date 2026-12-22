"""Shelly-Netzzähler im HTTP-Kommunikator (`shelly-zaehler-01`): Gen1 und Gen2, nur lesende Abfragen, Geräteliste aus der Auswahl, Zeile für `poll/zaehler_<Tag>.jsonl`."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.betrieb import kommunikator_http as kh        # noqa: E402
from emm.hersteller.shelly import lesen                 # noqa: E402
from emm.transport import http_rpc                      # noqa: E402

GEN1 = {"emeters": [{"power": 467.8, "pf": 0.63, "current": 3.26, "voltage": 226.2, "total": 7872567.4, "total_returned": 6712232.3},
                    {"power": 177.6, "pf": 0.68, "current": 1.14, "voltage": 227.3, "total": 7034711.4, "total_returned": 4019808.5},
                    {"power": 98.7, "pf": 0.33, "current": 1.33, "voltage": 227.1, "total": 2692719.9, "total_returned": 9847196.9}], "total_power": 744.14}
GEN2 = {"a_act_power": 400.0, "b_act_power": 100.0, "c_act_power": 50.0, "total_act_power": 550.0, "a_voltage": 230.1, "b_voltage": 230.2, "c_voltage": 230.3,
        "a_current": 1.9, "b_current": 0.5, "c_current": 0.3, "a_pf": 0.9, "b_pf": 0.8, "c_pf": 0.7, "a_freq": 50.02}
GEN2_DATA = {"total_act": 12345.0, "total_act_ret": 678.0}
G = {"art": "zaehler", "name": "Netzzähler", "ip": "192.0.2.71", "schluessel": "zaehler:192.0.2.71"}


def gen1(ip, pfad, timeout):
    if pfad.startswith("/rpc/"):
        raise http_rpc.HttpFehler("HTTP 404", "HTTPError")
    return GEN1


def gen2(ip, pfad, timeout):
    return GEN2 if pfad.startswith("/rpc/EM.GetStatus") else GEN2_DATA


class Lesen(unittest.TestCase):
    def test_gen1_liefert_strom_und_leistungsfaktor_aber_keine_frequenz(self):
        e = lesen.lese_zaehler(G, gen1, 1.0)
        self.assertEqual((e["i"], e["pf"], e["netz_w"]), ([3.26, 1.14, 1.33], [0.63, 0.68, 0.33], 744.1))
        self.assertNotIn("f", e)

    def test_gen2_liefert_strom_frequenz_und_zaehlerstaende(self):
        e = lesen.lese_zaehler(G, gen2, 1.0)
        self.assertEqual((e["i"], e["f"], e["netz_w"]), ([1.9, 0.5, 0.3], 50.02, 550.0))
        self.assertEqual((e["bezug_wh"], e["einsp_wh"]), (12345.0, 678.0))

    def test_nur_lesende_abfragen(self):
        pfade = []
        def abfrage(ip, pfad, timeout):
            pfade.append(pfad)
            return gen2(ip, pfad, timeout)
        lesen.lese_zaehler(G, abfrage, 1.0)
        self.assertTrue(all("GetStatus" in p or p == "/status" for p in pfade), pfade)

    def test_fehler_wird_zur_fehlerzeile(self):
        z = lesen.zaehler_zeile(None, 1_700_000_000.0, "timed out")
        self.assertEqual((z["dev"], z["quelle"], z["fehler"]), ("zaehler", "shelly", "timed out"))
        self.assertNotIn("netz_w", z)


class Liste(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.anlage = os.path.join(self.d, "anlage.json")

    def schreibe(self, daten):
        with open(self.anlage, "w", encoding="utf-8") as f:
            json.dump(daten, f)

    def test_nur_der_gewaehlte_shelly_zaehler_wird_gelesen(self):
        self.schreibe({"netzzaehler": {"quelle": "shelly:192.0.2.71"}, "shelly_zaehler": [{"ip": "192.0.2.71", "name": "Hauszähler"}, {"ip": "192.0.2.72", "name": "Anderer"}]})
        (g,) = lesen.geraete({"anlage": self.anlage, "nur": "zaehler"})
        self.assertEqual((g["art"], g["ip"], g["name"]), ("zaehler", "192.0.2.71", "Hauszähler"))

    def test_ohne_auswahl_oder_mit_anderer_quelle_nichts(self):
        self.schreibe({"shelly_zaehler": [{"ip": "192.0.2.71"}]})
        self.assertEqual(lesen.geraete({"anlage": self.anlage, "nur": "zaehler"}), [])
        self.schreibe({"netzzaehler": {"quelle": "wr:H1"}})
        self.assertEqual(lesen.geraete({"anlage": self.anlage, "nur": "zaehler"}), [])

    def test_der_normale_shelly_kommunikator_liest_den_zaehler_nicht(self):
        self.schreibe({"netzzaehler": {"quelle": "shelly:192.0.2.71"}, "shelly_zaehler": [{"ip": "192.0.2.71"}]})
        self.assertEqual(lesen.geraete({"anlage": self.anlage}), [])


class Runde(unittest.TestCase):
    def test_runde_schreibt_die_zeile_des_zaehlers(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        anlage = os.path.join(d, "anlage.json")
        with open(anlage, "w", encoding="utf-8") as f:
            json.dump({"netzzaehler": {"quelle": "shelly:192.0.2.71"}, "shelly_zaehler": [{"ip": "192.0.2.71"}]}, f)
        out = os.path.join(d, "poll")
        os.makedirs(out)
        k = kh.konfig_aus_dict({"transport": "http-rpc", "treiber": "shelly", "out": out, "lauf": os.path.join(d, "lauf"), "intervall_s": 3, "quellen": {"anlage": anlage, "nur": "zaehler"}})
        kom = kh.HttpKommunikator(k, abfrage=gen2)
        z = kom.runde()
        self.assertEqual((z["dev"], z["quelle"], z["netz_w"], z["f"]), ("zaehler", "shelly", 550.0, 50.02))
        (datei,) = os.listdir(out)
        self.assertTrue(datei.startswith("zaehler_"))
        with open(os.path.join(out, datei), encoding="utf-8") as f:
            self.assertEqual(json.loads(f.readline())["netz_w"], 550.0)
        self.assertEqual(kom.statistik["zaehler:192.0.2.71"]["ok"], 1)

    def test_ausfall_zaehlt_als_fehler_und_schreibt_fehlerzeile(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        anlage = os.path.join(d, "anlage.json")
        with open(anlage, "w", encoding="utf-8") as f:
            json.dump({"netzzaehler": {"quelle": "shelly:192.0.2.71"}}, f)
        def aus(ip, pfad, timeout):
            raise http_rpc.HttpFehler("timed out", "timeout")
        k = kh.konfig_aus_dict({"transport": "http-rpc", "treiber": "shelly", "out": d, "lauf": os.path.join(d, "lauf"), "quellen": {"anlage": anlage, "nur": "zaehler"}})
        kom = kh.HttpKommunikator(k, abfrage=aus, probe=True)
        z = kom.runde()
        self.assertEqual(z["fehler"], "timeout")
        self.assertEqual(kom.statistik["zaehler:192.0.2.71"]["fehler"], 1)


if __name__ == "__main__":
    unittest.main()
