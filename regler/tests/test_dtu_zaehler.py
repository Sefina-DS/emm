"""EMM als Stromzähler der DTU: Netzwert mit richtigem Vorzeichen und Alter, Eintragen gegen eine nachgebildete DTU."""
import copy
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import json, shutil, tempfile, urllib.error, urllib.request    # noqa: E401,E402
from emm.betrieb import zaehlerausgang                          # noqa: E402
from emm.kern import netzleistung                               # noqa: E402
from emm.hersteller.hoymiles import zaehler                     # noqa: E402
from emm.oberflaeche import gui                                 # noqa: E402

URL = "http://192.0.2.10:8080/kommunikator/opendtu-http-01"
LEER = {"enabled": False, "source": 0, "mqtt": {"values": []}, "serial_sdm": {"address": 1}, "http_sml": {}, "udp_victron": {"ip_address": "192.0.2.77"},
        "http_json": {"polling_interval": 10, "individual_requests": False,
                      "values": [{"http_request": {"url": "", "timeout": 1000}, "enabled": True, "json_path": "", "unit": 0, "sign_inverted": False} for _ in range(3)]}}


LIMITER = {"enabled": False, "target_power_consumption": 5, "base_load_limit": 100, "total_upper_power_limit": 800, "solar_passthrough_enabled": False, "inverters": []}
DACH = {"serial": "1141800000a1", "name": "Dach", "nennleistung_w": 800, "regelbar": True}
GARAGE = {"serial": "1141800000b2", "name": "Garage", "nennleistung_w": 600, "regelbar": False}


class Dtu:
    def __init__(self, zaehler_c=None, limiter=None, onbattery=True, test="success"):
        self.zaehler, self.limiter = copy.deepcopy(zaehler_c or LEER), copy.deepcopy(limiter or LIMITER)
        self.onbattery, self.test, self.gespeichert = onbattery, test, {}
        self.firmware = {}                                          # Seriennummer -> fw_build_version

    def __call__(self, ip, pfad, zugang, daten=None, timeout=8.0):
        if pfad.startswith("/api/devinfo/status"):
            return {"valid_data": True, "fw_build_version": self.firmware.get(pfad.split("=")[1], 10109)}
        if pfad == "/api/system/status":
            return {"config_version_onbattery": 8} if self.onbattery else {"config_version": 1}
        if pfad in ("/api/powermeter/config", "/api/powerlimiter/config"):
            teil = "zaehler" if "meter" in pfad else "limiter"
            if daten is None:
                return copy.deepcopy(getattr(self, teil))
            self.gespeichert[teil] = daten
            return {"type": "success"}
        return {"type": self.test, "message": "Total: 12 W"}


def lauf(dtu, ja=True, wr=(DACH, GARAGE)):
    return zaehler.einrichten("192.0.2.5", ("admin", "x"), URL, list(wr), ja, anfrage=dtu)


class Einrichten(unittest.TestCase):
    def test_vorschau_schreibt_nichts(self):
        d = Dtu()
        v = lauf(d, ja=False)["vorschau"]
        self.assertEqual(d.gespeichert, {})
        self.assertIn("Dynamic Power Limiter: einschalten", v)
        self.assertIn("Dach: wird geregelt, 10 bis 800 W", v)

    def test_richtet_zaehler_und_limiter_ein_und_laesst_den_rest_stehen(self):
        d = Dtu()
        self.assertTrue(lauf(d)["ok"])
        z, l = d.gespeichert["zaehler"], d.gespeichert["limiter"]
        self.assertEqual((z["enabled"], z["source"], z["udp_victron"]), (True, 3, LEER["udp_victron"]))
        w = z["http_json"]["values"]
        self.assertEqual((w[0]["http_request"]["url"], w[0]["json_path"], w[0]["sign_inverted"], w[1]["enabled"]), (URL, "power_w", False, False))
        self.assertEqual((l["enabled"], l["target_power_consumption"], l["base_load_limit"], l["total_upper_power_limit"], l["solar_passthrough_enabled"]), (True, 0, 0, 800, False))
        self.assertEqual([(e["serial"], e["is_governed"], e["power_source"], e["lower_power_limit"], e["upper_power_limit"]) for e in l["inverters"]],
                         [("1141800000a1", True, 1, 10, 800)])

    def test_entzogene_freigabe_nimmt_aus_der_regelung(self):
        alt = dict(LIMITER, inverters=[{"serial": "1141800000b2", "is_governed": True, "upper_power_limit": 600}])
        d = Dtu(limiter=alt)
        self.assertTrue(lauf(d)["ok"])
        self.assertEqual([e["is_governed"] for e in d.gespeichert["limiter"]["inverters"]], [False, True])

    def test_gemischte_anlage_regelt_die_guten_und_warnt_vor_den_anderen(self):
        garage = dict(GARAGE, regelbar=True)
        d = Dtu()
        d.firmware["1141800000b2"] = 20004
        v = lauf(d, ja=False, wr=(DACH, garage))
        self.assertIn("Garage hat die Firmware 2.0.4", v["warnungen"][0])
        self.assertTrue(lauf(d, wr=(DACH, garage))["ok"])
        self.assertEqual([e["serial"] for e in d.gespeichert["limiter"]["inverters"] if e["is_governed"]], ["1141800000a1"])
        warnungen = zaehler.pruefen("192.0.2.5", [garage], ("admin", "x"), erlaubt_w=0, anfrage=d)[1]
        self.assertIn("nicht sicher eingehalten", warnungen[-1])

    def test_nur_ungeeignete_wechselrichter_werden_nicht_eingerichtet(self):
        d = Dtu()
        d.firmware["1141800000a1"] = 20004
        self.assertIn("2.0.4", lauf(d, wr=(DACH,))["fehler"])
        self.assertEqual(d.gespeichert, {})

    def test_ohne_freigabe_ohne_onbattery_ohne_erreichbarkeit(self):
        d = Dtu()
        self.assertIn("erlauben", lauf(d, wr=(GARAGE,))["fehler"])
        d2 = Dtu(onbattery=False)
        self.assertIn("OnBattery", lauf(d2)["fehler"])
        d3 = Dtu(test="warning")
        self.assertIn("erreicht EMM nicht", lauf(d3)["fehler"])
        self.assertEqual((d.gespeichert, d2.gespeichert, sorted(d3.gespeichert)), ({}, {}, ["zaehler"]))   # ohne Probeabfrage bleibt der Limiter, wie er war


class Netzwert(unittest.TestCase):
    def setzen(self, werte, erlaubt=0):
        alt_grenze = netzleistung.einspeisung.wirksam_w
        netzleistung.einspeisung.wirksam_w = lambda daten, t=None: erlaubt
        self.addCleanup(setattr, netzleistung.einspeisung, "wirksam_w", alt_grenze)
        alt = netzleistung.wiedergabe.lade_tag, netzleistung.wiedergabe.netzquelle
        netzleistung.wiedergabe.lade_tag = lambda *a, **k: types.SimpleNamespace(zaehler=werte, hybrid=[])
        netzleistung.wiedergabe.netzquelle = lambda daten: "extern"
        self.addCleanup(lambda: (setattr(netzleistung.wiedergabe, "lade_tag", alt[0]), setattr(netzleistung.wiedergabe, "netzquelle", alt[1])))

    def test_null_einspeisung_meldet_den_gemessenen_wert_bezug_positiv(self):
        self.setzen([(1000.0, 500.0)])                              # EMM: 500 W Einspeisung
        self.assertEqual(netzleistung.wert("x", 1002.0), {"power_w": -500.0, "netz_w": -500.0, "erlaubt_w": 0, "alter_s": 2.0})

    def test_erlaubte_einspeisung_verschiebt_den_wert(self):
        self.setzen([(1000.0, 500.0)], erlaubt=800)                 # 500 W Einspeisung, 800 W erlaubt: noch 300 W Luft, gemeldet als Bezug
        self.assertEqual(netzleistung.wert("x", 1001.0)["power_w"], 300.0)

    def test_ohne_grenze_wird_nie_gedrosselt(self):
        self.setzen([(1000.0, 9000.0)], erlaubt=netzleistung.einspeisung.KEINE_GRENZE_W)
        n = netzleistung.wert("x", 1001.0)
        self.assertEqual((n["power_w"], n["erlaubt_w"], n["netz_w"]), (10000.0, None, -9000.0))

    def test_kein_alter_wert(self):
        self.setzen([(1000.0, 500.0)])
        self.assertIsNone(netzleistung.wert("x", 1020.0))
        self.setzen([])
        self.assertIsNone(netzleistung.wert("x", 1000.0))


class Ausgang(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def test_antwortet_nur_dem_eingetragenen_geraet_teilt_den_wert_und_vermerkt_den_abruf(self):
        server = zaehlerausgang.starten(self.d, set, "/kommunikator/dtu-01", 0, anteil=lambda: 0.25, adresse="127.0.0.1", jetzt=lambda: 500.0,
                                        wert=lambda daten, t: {"power_w": 400.0, "erlaubt_w": 0})
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        basis = "http://127.0.0.1:%d" % server.server_address[1]
        with urllib.request.urlopen(basis + "/kommunikator/dtu-01", timeout=5) as r:
            self.assertEqual(json.load(r)["power_w"], 100.0)
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(basis + "/kommunikator/dtu-02", timeout=5)
        self.assertEqual(e.exception.code, 404)
        with open(os.path.join(self.d, "bericht", "netzabruf.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"127.0.0.1": 500.0})

    def test_nummern_bleiben_fest_und_je_dtu_ein_port_mit_anteil(self):
        self.assertEqual(netzleistung.nummer_fuer(self.d, "192.0.2.5"), 1)
        os.makedirs(os.path.join(self.d, "konfig"))
        with open(os.path.join(self.d, "konfig", "dtu_fuehrung.json"), "w", encoding="utf-8") as f:
            json.dump({"192.0.2.5": {"nummer": 1}, "192.0.2.6": {"nummer": 3}}, f)
        self.assertEqual([netzleistung.nummer_fuer(self.d, ip) for ip in ("192.0.2.5", "192.0.2.6", "192.0.2.7")], [1, 3, 4])
        self.assertEqual(netzleistung.adresse(3), (18803, "/kommunikator/dtu-03"))
        a = zaehlerausgang.Ausgaenge(self.d, adresse="127.0.0.1")
        offen = []
        alt = zaehlerausgang.starten
        zaehlerausgang.starten = lambda daten, erlaubte, pfad, port, **k: offen.append((port, erlaubte(), k["anteil"])) or types.SimpleNamespace(
            shutdown=lambda: None, server_close=lambda: None)
        self.addCleanup(setattr, zaehlerausgang, "starten", alt)
        a.abgleichen([{"ip": "192.0.2.5", "regelbar": True, "nennleistung_w": 600}, {"ip": "192.0.2.6", "regelbar": True, "nennleistung_w": 1800}])
        self.assertEqual([(p, e) for p, e, _ in offen], [(18801, {"192.0.2.5"}), (18803, {"192.0.2.6"})])
        self.assertEqual([f() for _, _, f in offen], [0.25, 0.75])
        a.abgleichen([])
        self.assertEqual(a.server, {})


if __name__ == "__main__":
    unittest.main()
