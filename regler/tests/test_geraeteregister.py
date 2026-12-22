"""Tests des Geräteregisters (`kern/geraeteregister.py`, Migration m0002): Zustand wird aus den Konfigurationsdateien abgeleitet, Schalten ist umkehrbar,
nichts davon schaltet ein Gerät."""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))
from emm.kern import anlage, geraeteregister as gr, lasten      # noqa: E402


def lies(pfad):
    with open(pfad, "rb") as f:
        return f.read()


def eingang():
    return [{"nr": 1, "belegt": True, "module": 4, "modul_wp": 400, "neigung_grad": 30, "azimut_grad": 180, "verschattung_prozent": 0}]


HYBRID = {"schluessel": "H1", "seriennr": "H1", "name": "Hybrid", "modell": "X3-Hybrid", "art": "hybrid", "ip": "192.0.2.1", "eingaenge": eingang(),
          "transport": {"art": "rs485", "aktiv": True}}
PRO = {"schluessel": "P1", "seriennr": "P1", "name": "PRO", "modell": "X3-PRO", "art": "pro", "ip": "192.0.2.2", "eingaenge": eingang(),
       "transport": {"art": "rs485", "aktiv": True}}
SH_ERZ = {"schluessel": "shelly1#switch:0", "seriennr": None, "name": "Balkon", "modell": "Plug", "art": "shelly", "ip": "192.0.2.5", "kennung": "shelly1",
          "eingaenge": eingang(), "transport": {"art": "http", "aktiv": True}}
LAST = {"schluessel": "shelly2#0", "kennung": "shelly2", "ausgang": 0, "name": "Boiler", "ip": "192.0.2.6", "mac": "AA", "modell": "Plus1PM", "gen": 2,
        "phase": None, "nennleistung_w": 2000, "prioritaet": 0, "freigabe": True}


class RegisterTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "konfig"))

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def schreibe(self, wr, lasten_liste=(), netz=None, kap=22.0, shelly_zaehler=()):
        a = {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "akku": {"kapazitaet_kwh": kap}, "wechselrichter": [dict(w) for w in wr]}
        if netz:
            a["netzzaehler"] = {"quelle": netz}
        if shelly_zaehler:
            a["shelly_zaehler"] = list(shelly_zaehler)
        anlage._speichere(self.d, a)
        lasten._speichere(self.d, {"version": 1, "lasten": [dict(x) for x in lasten_liste]})

    def test_aufbau_referenzanlage(self):
        self.schreibe([HYBRID, PRO], netz="wr:H1")
        gr.aufbauen(self.d)
        z = {(g["schluessel"], f["funktion"]): f["zustand"] for g in gr.geraete(self.d) for f in g["funktionen"]}
        self.assertEqual(z[("H1", "wechselrichter")], "aktiv")
        self.assertEqual(z[("H1", "akku")], "aktiv")
        self.assertEqual(z[("H1", "netzzaehler")], "aktiv")
        self.assertEqual(z[("P1", "wechselrichter")], "aktiv")
        self.assertEqual(z[("P1", "netzzaehler")], "inaktiv")
        self.assertNotIn(("P1", "akku"), z)                               # PRO bietet (noch) keinen Akku an

    def test_kapazitaet_aus_anlage_dem_ersten_akku(self):
        self.schreibe([HYBRID, PRO], kap=22.0)
        gr.aufbauen(self.d)
        p = gr.akku_paket(self.d)
        self.assertEqual(p["kapazitaet_kwh"], 22.0)
        self.assertEqual([a["schluessel"] for a in p["akkus"]], ["H1"])

    def test_aufbau_wiederholbar_aendert_nichts(self):
        self.schreibe([HYBRID, PRO, SH_ERZ], [LAST])
        a1 = gr.aufbauen(self.d)
        a2 = gr.aufbauen(self.d)
        self.assertEqual(a1, a2)

    def test_dateien_bleiben_beim_aufbau_unveraendert(self):
        self.schreibe([HYBRID, PRO, SH_ERZ], [LAST], netz="wr:H1")
        vor = [lies(os.path.join(self.d, "konfig", n)) for n in ("anlage.json", "lasten.json")]
        gr.aufbauen(self.d)
        nach = [lies(os.path.join(self.d, "konfig", n)) for n in ("anlage.json", "lasten.json")]
        self.assertEqual(vor, nach)

    def test_netzzaehler_nur_einmal(self):
        self.schreibe([HYBRID, PRO], netz="wr:H1")
        gr.aufbauen(self.d)
        r = gr.schalten(self.d, "P1", "netzzaehler", True)
        self.assertEqual(gr.zustand(self.d, "P1", "netzzaehler"), "aktiv")
        self.assertEqual(gr.zustand(self.d, "H1", "netzzaehler"), "inaktiv")
        self.assertIn("bisherige Netzzähler wird inaktiv", r["hinweis"])

    def test_netzzaehler_aus_hebt_auswahl_auf(self):
        self.schreibe([HYBRID], netz="wr:H1")
        gr.aufbauen(self.d)
        gr.schalten(self.d, "H1", "netzzaehler", False)
        self.assertIsNone(anlage.lade(self.d).get("netzzaehler"))

    def test_wechselrichter_deaktivieren_und_zurueck(self):
        self.schreibe([HYBRID, PRO])
        gr.aufbauen(self.d)
        gr.schalten(self.d, "P1", "wechselrichter", False)
        self.assertEqual([w["schluessel"] for w in anlage.lade(self.d)["wechselrichter"]], ["H1"])
        self.assertEqual(gr.zustand(self.d, "P1", "wechselrichter"), "inaktiv")
        self.assertIn("P1", gr.lade(self.d)["geraete"])                  # nie aus dem Register verschwunden
        gr.schalten(self.d, "P1", "wechselrichter", True)
        w = next(x for x in anlage.lade(self.d)["wechselrichter"] if x["schluessel"] == "P1")
        self.assertEqual(w["eingaenge"], eingang())                      # Einstellungen kommen unverändert zurück

    def test_hinweis_nennt_abfragedienst(self):
        self.schreibe([HYBRID])
        gr.aufbauen(self.d)
        self.assertIn("Abfragedienst", gr.hinweis(self.d, "H1", "wechselrichter", False))

    def test_akku_paket_summe_und_inaktiv(self):
        h2 = dict(HYBRID, schluessel="H2", seriennr="H2", name="Hybrid 2")
        self.schreibe([HYBRID, h2], kap=10.0)
        gr.aufbauen(self.d)
        gr.kapazitaet_setzen(self.d, "H2", 5.5)
        self.assertEqual(gr.akku_paket(self.d)["kapazitaet_kwh"], 15.5)
        gr.schalten(self.d, "H2", "akku", False)
        p = gr.akku_paket(self.d)
        self.assertEqual(p["kapazitaet_kwh"], 10.0)
        self.assertEqual(len(p["akkus"]), 2)                              # Einzelliste zeigt auch den inaktiven

    def test_kapazitaet_pruefung(self):
        self.schreibe([HYBRID])
        gr.aufbauen(self.d)
        for schlecht in (0, -1, True, "5", 5000):
            with self.assertRaises(gr.RegisterFehler):
                gr.kapazitaet_setzen(self.d, "H1", schlecht)
        with self.assertRaises(gr.RegisterFehler):
            gr.kapazitaet_setzen(self.d, "H1", 5, quelle="irgendwas")

    def test_ohne_register_gilt_anlagenkapazitaet(self):
        self.schreibe([HYBRID], kap=12.0)
        p = gr.akku_paket(self.d)
        self.assertTrue(p["aus_anlage"])
        self.assertEqual(p["kapazitaet_kwh"], 12.0)

    def test_last_deaktivieren_sichert_und_aktiviert_ohne_freigabe(self):
        self.schreibe([HYBRID], [LAST])
        gr.aufbauen(self.d)
        gr.schalten(self.d, "shelly2", "last", False)
        self.assertEqual(lasten.lade(self.d)["lasten"], [])
        gr.schalten(self.d, "shelly2", "last", True)
        x = lasten.lade(self.d)["lasten"][0]
        self.assertEqual((x["schluessel"], x["nennleistung_w"]), ("shelly2#0", 2000))
        self.assertNotIn("freigabe", x)                                   # kommt nie freigegeben zurück

    def test_rollenwechsel_shelly_last_und_erzeuger_schliessen_sich_aus(self):
        eigener = dict(LAST, schluessel="shelly1#0", kennung="shelly1", name="Stecker")
        self.schreibe([HYBRID, SH_ERZ], [eigener])
        gr.aufbauen(self.d)
        z = lambda f: gr.zustand(self.d, "shelly1", f)
        self.assertEqual((z("erzeuger"), z("last")), ("aktiv", "aktiv"))        # Altbestand mit beidem: ändert sich erst beim Schalten
        gr.schalten(self.d, "shelly1", "last", False)
        self.assertEqual((z("erzeuger"), z("last")), ("aktiv", "inaktiv"))
        r = gr.schalten(self.d, "shelly1", "last", True)
        self.assertEqual((z("erzeuger"), z("last")), ("inaktiv", "aktiv"))
        self.assertEqual(sorted(r["geaendert"]), ["erzeuger", "last"])
        gr.schalten(self.d, "shelly1", "erzeuger", True)
        self.assertEqual((z("erzeuger"), z("last")), ("aktiv", "inaktiv"))

    def test_aktivieren_ohne_sicherung_ist_fehler_und_aendert_nichts(self):
        self.schreibe([HYBRID, SH_ERZ])
        gr.aufbauen(self.d)
        vor = lies(os.path.join(self.d, "konfig", "anlage.json"))
        with self.assertRaises(gr.RegisterFehler):
            gr.schalten(self.d, "shelly1", "last", True)
        self.assertEqual(lies(os.path.join(self.d, "konfig", "anlage.json")), vor)
        self.assertEqual(gr.zustand(self.d, "shelly1", "erzeuger"), "aktiv")

    def test_fehler_beim_aktivieren_rollt_zurueck(self):
        # Last aktivieren schlägt fehl (kein Eintrag gesichert), obwohl vorher der Erzeuger deaktiviert wurde -> Erzeuger bleibt aktiv
        self.schreibe([HYBRID, SH_ERZ])
        gr.aufbauen(self.d)
        with self.assertRaises(gr.RegisterFehler):
            gr.schalten(self.d, "shelly1", "last", True)
        self.assertEqual(len(anlage.lade(self.d)["wechselrichter"]), 2)

    def test_unbekannte_funktion_oder_geraet(self):
        self.schreibe([PRO])
        gr.aufbauen(self.d)
        for args in (("P1", "akku", True), ("X", "last", True), ("P1", "last", True)):
            with self.assertRaises(gr.RegisterFehler):
                gr.schalten(self.d, *args)
        with self.assertRaises(gr.RegisterFehler):
            gr.schalten(self.d, "P1", "wechselrichter", "ja")

    def test_nichts_zu_aendern(self):
        self.schreibe([HYBRID])
        gr.aufbauen(self.d)
        self.assertEqual(gr.schalten(self.d, "H1", "wechselrichter", True)["geaendert"], [])

    def test_shelly_zaehler_als_netzzaehler(self):
        self.schreibe([HYBRID], netz="wr:H1", shelly_zaehler=[{"ip": "192.0.2.71", "name": "3EM"}])
        gr.aufbauen(self.d)
        self.assertEqual(gr.zustand(self.d, "shelly-zaehler:192.0.2.71", "netzzaehler"), "inaktiv")
        gr.schalten(self.d, "shelly-zaehler:192.0.2.71", "netzzaehler", True)
        self.assertEqual(anlage.lade(self.d)["netzzaehler"]["quelle"], "shelly:192.0.2.71")
        self.assertEqual(gr.zustand(self.d, "H1", "netzzaehler"), "inaktiv")

    def test_migration_m0002(self):
        pfad = os.path.join(HIER, "..", "emm", "migration", "m0002_geraeteregister.py")
        spec = importlib.util.spec_from_file_location("m0002", pfad)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.assertEqual(m.NR, 2)
        self.schreibe([HYBRID, PRO])
        meldungen = []
        for _ in range(2):                                                # wiederholbar
            m.schritt(os.path.join(self.d, "konfig"), self.d, ausgabe=meldungen.append)
        self.assertEqual(sorted(gr.lade(self.d)["geraete"]), ["H1", "P1"])
        self.assertEqual(gr.akku_paket(self.d)["kapazitaet_kwh"], 22.0)
        m.schritt(os.path.join(self.d, "leer"), os.path.join(self.d, "gibtsnicht"), ausgabe=meldungen.append)     # ohne Ordner: kein Fehler

    def test_kern_nennt_keinen_hersteller(self):
        quelle = lies(os.path.join(HIER, "..", "emm", "kern", "geraeteregister.py")).decode("utf-8").lower()
        for wort in ("solax", "chint", "victron", "growatt"):
            self.assertNotIn(wort, quelle)


if __name__ == "__main__":
    unittest.main()
