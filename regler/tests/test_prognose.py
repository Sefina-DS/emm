"""Tests der PV-Prognose: Umrechnung der Ausrichtung, Berechnung je Eingang, Aufzeichnung, Abgleich mit dem Ertrag. Ein simulierter Wetterdienst auf 127.0.0.1."""
import datetime
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import anlage, prognose, sonne                       # noqa: E402

ANFRAGEN = []


class Wetter(http.server.BaseHTTPRequestHandler):
    """Liefert für 2026-12-01 und 2026-12-02 stündlich Strahlung: Süd 400 W/m² zur Mittagsstunde, andere Richtungen weniger."""

    def do_GET(self):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        ANFRAGEN.append(q)
        az = float(q["azimuth"])
        zeiten, gti = [], []
        for tag in ("2026-12-01", "2026-12-02"):
            for h in range(24):
                zeiten.append("%sT%02d:00" % (tag, h))
                gti.append(max(0.0, 400.0 * (1 - abs(h - 12) / 4.0)) * (1.0 if abs(az) < 1 else (0.6 if abs(az) < 100 else 0.5)))
        b = json.dumps({"hourly": {"time": zeiten, "global_tilted_irradiance": gti, "cloud_cover": [50] * 48, "temperature_2m": [5.0] * 48}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


def einstellungen(daten):
    d = anlage._leer()
    d["standort"] = {"breite": 51.6, "laenge": 13.62}
    def eing(nr, m, wp, neig, az, belegt=True):
        return {"nr": nr, "belegt": belegt, "module": m, "modul_wp": wp, "neigung_grad": neig, "azimut_grad": az, "verschattung_prozent": 0}
    d["wechselrichter"] = [
        {"schluessel": "M", "seriennr": "M", "name": "MIC", "modell": "X", "art": "mic", "ip": "1", "eingaenge": [eing(1, 12, 440, 30, 180), eing(2, None, None, None, None, False)]},
        {"schluessel": "P", "seriennr": "P", "name": "PRO", "modell": "X", "art": "pro", "ip": "2",
         "eingaenge": [eing(1, 12, 450, 30, 90), eing(2, 12, 450, 30, 90), eing(3, 12, 450, 30, 270)]},
        {"schluessel": "H", "seriennr": "H", "name": "Hybrid", "modell": "X", "art": "hybrid", "ip": "3", "eingaenge": [eing(1, 8, 460, 30, 180), eing(2, 8, 460, 30, 180)]}]
    anlage._speichere(daten, d)


class TestPrognose(unittest.TestCase):
    def setUp(self):
        ANFRAGEN.clear()
        self.daten = tempfile.mkdtemp()
        einstellungen(self.daten)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Wetter)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.alt = prognose.BASIS_URL
        prognose.BASIS_URL = "http://127.0.0.1:%d/v1/forecast" % self.srv.server_address[1]

    def tearDown(self):
        prognose.BASIS_URL = self.alt
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.daten, ignore_errors=True)

    def test_azimut_umrechnung(self):
        f = prognose._om_azimut
        self.assertEqual((f(180), f(90), f(270), f(0)), (0, -90, 90, -180))

    def test_ein_abruf_je_ausrichtung(self):
        p = prognose.berechnen(self.daten, t=1.0)
        # Ausrichtungen: 30°/180° (MIC und Hybrid, gemeinsam), 30°/90° (PRO 1 und 2 gemeinsam), 30°/270° (PRO 3): drei Abrufe, nicht sieben
        self.assertEqual(len(ANFRAGEN), 3)
        self.assertEqual(sorted(float(q["azimuth"]) for q in ANFRAGEN), [-90.0, 0.0, 90.0])
        self.assertTrue(all(q["latitude"] == "51.6" and q["longitude"] == "13.62" for q in ANFRAGEN))      # gerundeter Standort
        self.assertEqual(len(p["eingaenge"]), 6)                                                          # der unbelegte Eingang fehlt

    def test_leistung(self):
        p = prognose.berechnen(self.daten, t=1.0)
        i = [k for k, z in enumerate(p["zeiten"]) if datetime.datetime.fromtimestamp(z, sonne.ORTSZEIT).strftime("%Y-%m-%dT%H") == "2026-12-01T12"][0]
        mic = [e for e in p["eingaenge"] if e["wr"] == "MIC"][0]
        # 5,28 kWp × 0,4 × 0,88 = 1858 W, dazu der Temperaturfaktor (5 Grad Luft, 400 W/m²: Zelle etwa 15 Grad, also 1,035) ≈ 1924 W
        self.assertAlmostEqual(mic["w"][i], 1924, delta=15)
        # Ost-Strang schwächer als Süd (Simulation: 0,6 gegen 1,0 bei gleicher kWp-Größenordnung)
        pro1 = [e for e in p["eingaenge"] if e["wr"] == "PRO" and e["nr"] == 1][0]
        self.assertAlmostEqual(pro1["w"][i] / pro1["kwp"], 0.6 * mic["w"][i] / mic["kwp"], delta=30)
        # Nachts null
        self.assertEqual(p["gesamt_w"][0], 0)

    def test_begrenzung_auf_ac_leistung(self):
        d = anlage.lade(self.daten)
        d["wechselrichter"][2]["eingaenge"][0].update({"module": 100, "modul_wp": 600})               # 60 kWp an einem 8-kW-Hybrid
        anlage._speichere(self.daten, d)
        p = prognose.berechnen(self.daten, t=1.0)
        self.assertLessEqual(max(p["wr_w"]["Hybrid"]), 8000)

    def test_ohne_standort_und_ohne_eingaenge(self):
        d = anlage.lade(self.daten)
        d["standort"] = {"breite": None, "laenge": None}
        anlage._speichere(self.daten, d)
        with self.assertRaises(ValueError):
            prognose.berechnen(self.daten)
        d["standort"] = {"breite": 51.6, "laenge": 13.62}
        for w in d["wechselrichter"]:
            for e in w["eingaenge"]:
                e["belegt"] = False
        anlage._speichere(self.daten, d)
        with self.assertRaises(ValueError):
            prognose.berechnen(self.daten)

    def test_speichern_und_lesen_und_tagessumme(self):
        p = prognose.berechnen(self.daten, t=1796101828.0)
        prognose.speichern(self.daten, p)
        a = prognose.aktuell_lesen(self.daten)
        self.assertEqual(a["gesamt_w"], p["gesamt_w"])
        kwh, spitze, zs = prognose.tagessumme(p, "2026-12-01")
        self.assertGreater(kwh, 5)
        self.assertEqual(spitze, max(p["gesamt_w"][:24]) if max(p["gesamt_w"][:24]) >= max(p["gesamt_w"][24:]) else spitze)
        self.assertEqual(datetime.datetime.fromtimestamp(zs, sonne.ORTSZEIT).hour, 12)
        # Die Stunde 00:00 gehört zum Vortag (Mittel der Stunde davor), also zählen für den Tag die Werte 01:00 bis 24:00
        self.assertEqual(sum(1 for t in p["zeiten"] if datetime.datetime.fromtimestamp(t - 1, sonne.ORTSZEIT).date().isoformat() == "2026-12-01"), 24)

    def test_abgleich_mit_gemessenem_ertrag(self):
        p = prognose.berechnen(self.daten, t=1796101828.0)
        prognose.speichern(self.daten, p)
        os.makedirs(os.path.join(self.daten, "poll"))
        tag = "2026-12-01"
        with open(os.path.join(self.daten, "poll", "hybrid_%s.jsonl" % tag), "w") as f:
            for h in range(7, 17):                                           # Hybrid-PV 1000 W + 500 W, gemessen von 07 bis 17 Uhr
                f.write(json.dumps({"t": "%sT%02d:30:00" % (tag, h), "dev": "hybrid", "fc": 4, "addr": 0, "n": 12, "regs": [0] * 10 + [1000, 500]}) + "\n")
        with open(os.path.join(self.daten, "poll", "dongle_ac_%s.jsonl" % tag), "w") as f:
            for h in range(7, 17):
                f.write(json.dumps({"t": "%sT%02d:30:00.000" % (tag, h), "dev": "mic", "ac_w": 900, "pv_w": 1000, "ok": True}) + "\n")
                f.write(json.dumps({"t": "%sT%02d:30:00.000" % (tag, h), "dev": "pro", "ac_w": 1800, "pv_w": 2000, "ok": True}) + "\n")
        erg = prognose.abgleich_speichern(self.daten, tag)
        self.assertEqual(erg["wechselrichter"]["MIC"]["gemessen_kwh"], 10.0)                         # 10 Stunden × 1 kW
        self.assertEqual(erg["wechselrichter"]["Hybrid"]["gemessen_kwh"], 15.0)
        self.assertEqual(erg["wechselrichter"]["PRO"]["gemessen_kwh"], 20.0)
        self.assertGreater(erg["gesamt"]["erwartet_kwh"], 0)
        self.assertEqual(erg["gesamt"]["gemessen_kwh"], 45.0)
        self.assertEqual(len(prognose.abgleich_lesen(self.daten)), 1)
        prognose.abgleich_speichern(self.daten, tag)                                                 # nochmal: ersetzt, hängt nicht an
        self.assertEqual(len(prognose.abgleich_lesen(self.daten)), 1)

    def test_gemessen_nach_der_umstellung_aus_rs485_davor_aus_dem_dongle(self):
        from emm.hersteller.solax import rs485quellen as rq
        tag = "2026-12-05"
        os.makedirs(os.path.join(self.daten, "poll"))
        with open(os.path.join(self.daten, "poll", "dongle_ac_%s.jsonl" % tag), "w") as f:
            f.write(json.dumps({"t": "%sT08:30:00.000" % tag, "dev": "mic", "ac_w": 400, "pv_w": 500, "ok": True}) + "\n")      # vor der Umstellung: zählt
            f.write(json.dumps({"t": "%sT11:30:00.000" % tag, "dev": "mic", "ac_w": 9999, "pv_w": 9999, "ok": True}) + "\n")   # danach: zählt nicht mehr
        for dev, idx in (("mic", 15), ("pro", 9)):
            regs = [0] * 120
            regs[idx] = 700
            with open(os.path.join(self.daten, "poll", "%s_%s.jsonl" % (dev, tag)), "w") as f:
                f.write(json.dumps({"t": "%sT11:30:00" % tag, "dev": dev, "fc": 4, "addr": 61471, "n": 120, "regs": regs}) + "\n")
        g = prognose.gemessen_je_stunde(self.daten, tag)
        self.assertEqual(g["mic"][8], 500.0)
        self.assertEqual(g["mic"][11], 700.0)
        self.assertEqual(g["pro"][11], 700.0)                  # PRO: die AC-Leistung (es gibt kein eigenes PV-Register)

    def test_profil_prozent(self):
        pf = {"punkte": [[140, 10], [180, 70], [220, 20]], "hoehe_voll": 17, "hoehe_null": 35}
        self.assertEqual(prognose.profil_prozent(pf, 10, 180), 70.0)
        self.assertAlmostEqual(prognose.profil_prozent(pf, 10, 160), 40.0)                 # linear zwischen den Punkten
        self.assertEqual(prognose.profil_prozent(pf, 10, 100), 10.0)                       # außerhalb: Randwert
        self.assertEqual(prognose.profil_prozent(pf, 17, 180), 70.0)
        self.assertAlmostEqual(prognose.profil_prozent(pf, 26, 180), 35.0)                 # halber Weg zwischen 17 und 35 Grad
        self.assertEqual(prognose.profil_prozent(pf, 35, 180), 0.0)                        # hohe Sonne: keine Reihenverschattung
        self.assertEqual(prognose.profil_prozent(pf, 60, 180), 0.0)
        self.assertEqual(prognose.profil_prozent(None, 10, 180), 0.0)
        self.assertEqual(prognose.profil_prozent({"punkte": []}, 10, 180), 0.0)

    def test_prognose_mit_profil_senkt_nur_den_betroffenen_eingang(self):
        d = anlage.lade(self.daten)
        h = next(w for w in d["wechselrichter"] if w["name"] == "Hybrid")
        h["eingaenge"][1]["verschattung_profil"] = {"punkte": [[100, 80], [260, 80]], "hoehe_voll": 90, "hoehe_null": 91}   # Eingang 2: immer 80 %
        anlage._speichere(self.daten, d)
        p = prognose.berechnen(self.daten, t=1796101828.0)
        e = {(x["wr"], x["nr"]): x for x in p["eingaenge"]}
        for a, b in zip(e[("Hybrid", 1)]["w"], e[("Hybrid", 2)]["w"]):
            self.assertAlmostEqual(b, a * 0.2, delta=2)                                    # 80 % Verschattung, gleiche Module
        self.assertGreater(max(e[("Hybrid", 1)]["w"]), 100)

    def test_kein_abgleich_ohne_prognose(self):
        self.assertIsNone(prognose.abgleich_speichern(self.daten, "2026-12-01"))


def _prognose_mit_wolken(tag, wolken, w_je_stunde=1000.0):
    """Eine Prognose für `tag`: 24 Stunden mit gleicher Bewölkung und gleicher Gesamtleistung (Stundenwerte gelten für die Stunde davor)."""
    t0 = datetime.datetime.fromisoformat(tag + "T01:00:00").replace(tzinfo=sonne.ORTSZEIT).timestamp()
    zeiten = [t0 + 3600 * i for i in range(24)]
    return {"abruf": t0, "zeiten": zeiten, "wolken": [wolken] * 24, "gesamt_w": [w_je_stunde] * 24, "wr_w": {"Hybrid 8 kW": [w_je_stunde] * 24}}


class TestWetterklassen(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.daten, "bericht"))

    def tearDown(self):
        shutil.rmtree(self.daten, ignore_errors=True)

    def _tag(self, tag, wolken, erwartet, gemessen, klasse_speichern=True):
        """Legt Prognose und Abgleich eines vergangenen Tages ab."""
        with open(os.path.join(self.daten, "bericht", "prognose_%s.jsonl" % tag), "w") as f:
            f.write(json.dumps(_prognose_mit_wolken(tag, wolken)) + "\n")
        z = {"tag": tag, "gesamt": {"erwartet_kwh": erwartet, "gemessen_kwh": gemessen, "verhaeltnis": round(gemessen / erwartet, 2)}}
        if klasse_speichern:
            z["klasse"] = prognose.klasse_aus_wolken(wolken)
        with open(os.path.join(self.daten, "bericht", "prognose_abgleich.jsonl"), "a") as f:
            f.write(json.dumps(z) + "\n")

    def test_klassen(self):
        self.assertEqual([prognose.klasse_aus_wolken(x) for x in (None, 0, 34, 35, 79, 80, 100)],
                         [None, "klar", "klar", "wechselhaft", "wechselhaft", "bedeckt", "bedeckt"])

    def test_wolken_mittel_nur_8_bis_15_uhr_des_tages(self):
        p = _prognose_mit_wolken("2026-12-05", 40.0)
        p["wolken"] = [100.0 if 8 <= datetime.datetime.fromtimestamp(t - 1, sonne.ORTSZEIT).hour <= 15 else 0.0 for t in p["zeiten"]]
        self.assertEqual(prognose.wolken_mittel(p, "2026-12-05"), 100.0)
        self.assertIsNone(prognose.wolken_mittel(p, "2026-12-09"))

    def test_bedeckte_tage_senken_den_faktor_nur_fuer_bedeckte_tage(self):
        self._tag("2026-12-01", 20, 41.0, 35.0)           # klar:     0,85
        self._tag("2026-12-03", 100, 6.8, 5.4)            # bedeckt:  0,79
        self._tag("2026-12-04", 100, 14.9, 5.5)           # bedeckt:  0,37
        fb, nb = prognose.faktor_je_klasse(self.daten, "bedeckt")
        fk, nk = prognose.faktor_je_klasse(self.daten, "klar")
        self.assertEqual((nb, nk), (2, 1))
        self.assertAlmostEqual(fb, (5.4 + 5.5 + 5.0 * (45.9 / 62.7)) / (6.8 + 14.9 + 5.0), places=3)
        self.assertLess(fb, 0.6)
        self.assertGreater(fk, 0.8)
        self.assertLess(fb, fk)

    def test_klasse_ohne_tage_nimmt_das_gesamtmittel(self):
        self._tag("2026-12-04", 100, 14.9, 5.5)
        f, n = prognose.faktor_je_klasse(self.daten, "klar")
        self.assertEqual(n, 0)
        self.assertAlmostEqual(f, 5.5 / 14.9, places=3)

    def test_ohne_abgleich_kein_faktor(self):
        self.assertEqual(prognose.faktor_je_klasse(self.daten, "bedeckt"), (None, 0))

    def test_alter_abgleich_ohne_klasse_wird_aus_der_prognose_des_tages_bestimmt(self):
        self._tag("2026-12-04", 100, 14.9, 5.5, klasse_speichern=False)
        f, n = prognose.faktor_je_klasse(self.daten, "bedeckt")
        self.assertEqual(n, 1)

    def test_kleine_tage_zaehlen_nicht(self):
        self._tag("2026-12-04", 100, 1.0, 0.1)
        self.assertEqual(prognose.faktor_je_klasse(self.daten, "bedeckt"), (None, 0))

    def test_korrektur_je_tag_und_faktor_heute(self):
        self._tag("2026-12-03", 100, 6.8, 5.4)
        self._tag("2026-12-04", 100, 14.9, 5.5)
        p = _prognose_mit_wolken("2026-12-05", 100.0, 500.0)
        k = prognose.korrektur(self.daten, p)["2026-12-05"]
        self.assertEqual((k["klasse"], k["wolken"], k["tage_klasse"], k["roh_kwh"]), ("bedeckt", 100, 2, 12.0))
        self.assertAlmostEqual(k["kwh"], 12.0 * k["faktor"], delta=0.06)
        self.assertLess(k["kwh"], 7.0)
        self.assertAlmostEqual(prognose.faktor_heute(self.daten, p, "2026-12-05"), prognose.faktor_je_klasse(self.daten, "bedeckt")[0])

    def test_angeschnittener_tag_wird_nicht_korrigiert(self):
        self._tag("2026-12-04", 100, 14.9, 5.5)
        p = _prognose_mit_wolken("2026-12-05", 100.0, 500.0)
        p["zeiten"], p["wolken"], p["gesamt_w"] = p["zeiten"][:1], p["wolken"][:1], p["gesamt_w"][:1]       # nur 01:00 des Tages
        self.assertEqual(prognose.korrektur(self.daten, p), {})

    def test_faktor_heute_ohne_prognose_faellt_auf_das_alte_mittel_zurueck(self):
        self._tag("2026-12-03", 100, 6.8, 5.4)
        self.assertEqual(prognose.faktor_heute(self.daten, None), prognose.faktor_aus_abgleich(self.daten))

    def test_abgleich_speichert_klasse(self):
        einstellungen(self.daten)
        p = _prognose_mit_wolken("2026-12-04", 100.0)
        p["wr_w"] = {"Hybrid 8 kW": [1000.0] * 24}
        erg = prognose.abgleich(self.daten, "2026-12-04", p)
        self.assertEqual((erg["klasse"], erg["wolken_mittel"]), ("bedeckt", 100))

    def test_art_aus_altem_namen(self):
        art_von = {"X3-Hybrid G4 8 kW": "hybrid"}
        self.assertEqual(prognose._art_aus_name("Hybrid 8 kW", art_von), "hybrid")
        self.assertEqual(prognose._art_aus_name("PRO 15 kW", art_von), "pro")
        self.assertEqual(prognose._art_aus_name("X3-HYB-G4 PRO 15 kW", art_von), "pro")
        self.assertEqual(prognose._art_aus_name("MIC 5 kW", art_von), "mic")
        self.assertIsNone(prognose._art_aus_name("Sonstiges", art_von))


if __name__ == "__main__":
    unittest.main()
