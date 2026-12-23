"""Netzgrenze: Quellen, Gerätebeschreibung, Zuteilung und der Haken in der Lastautomatik. Es wird nirgends geschaltet."""
import json
import os
import tempfile
import unittest

from emm.kern import lastautomatik, netzgrenze

WP = {"name": "Wärmepumpe", "kategorie": "waermepumpe", "stellweg": "leistung", "steuve": True, "anschluss_w": 7000, "min_w": 1500, "prioritaet": 1}
KLIMA = {"name": "Klima", "kategorie": "kuehlung", "stellweg": "stufen", "steuve": True, "anschluss_w": 5000, "stufen_w": [1000, 2500, 5000], "prioritaet": 2}
OFEN = {"name": "Ofen", "kategorie": "sonstiges", "stellweg": "ein_aus", "steuve": False, "anschluss_w": 2000, "last": "a#0"}


def schreibe(daten, ordner, name, inhalt):
    os.makedirs(os.path.join(daten, ordner), exist_ok=True)
    with open(os.path.join(daten, ordner, name), "w", encoding="utf-8") as f:
        f.write(inhalt if isinstance(inhalt, str) else json.dumps(inhalt))


def mit_wunsch(g, wunsch):
    return dict(netzgrenze.geraet_pruefen(g), wunsch_w=wunsch)


class Basis(unittest.TestCase):
    def setUp(self):
        self.ordner = tempfile.TemporaryDirectory()
        self.daten = self.ordner.name

    def tearDown(self):
        self.ordner.cleanup()

    def quelle(self, grenze=4200, stand=1000, bis=None, failsafe=4200):
        schreibe(self.daten, "konfig", "eebus.json", {"an": True, "failsafe_w": 4200})
        schreibe(self.daten, "bericht", "eebus_lpc.json", {"stand": stand, "grenze_w": grenze, "failsafe_w": failsafe, "gueltig_bis": bis, "zustand": "gefuehrt"})


class Quellen(Basis):
    def grenze(self, t=1001):
        return netzgrenze.grenze_lesen(self.daten, t)[0]

    def test_nicht_eingerichtet_oder_aus(self):
        self.assertIsNone(self.grenze())
        schreibe(self.daten, "konfig", "eebus.json", {"an": False})
        self.assertIsNone(self.grenze())

    def test_aktiv_ohne_datei_oder_kaputt(self):
        schreibe(self.daten, "konfig", "eebus.json", {"an": True, "failsafe_w": 5000})
        self.assertEqual(self.grenze(), 5000)
        schreibe(self.daten, "konfig", "eebus.json", "{")
        self.assertEqual(self.grenze(), 4200)

    def test_frisch_veraltet_abgelaufen(self):
        self.quelle(grenze=None)
        self.assertIsNone(self.grenze())
        self.assertEqual(self.grenze(t=1100), 4200)
        self.assertEqual(self.grenze(t=900), 4200)
        self.quelle(grenze=6000, bis=1000)
        self.assertIsNone(self.grenze())


class Beschreibung(Basis):
    def test_fehlerhaftes_geraet_wird_gemeldet(self):
        schreibe(self.daten, "konfig", netzgrenze.GERAETE_DATEI, {"geraete": [WP, dict(KLIMA, stufen_w=[])]})
        geraete, fehler = netzgrenze.geraete_lesen(self.daten)
        self.assertEqual([g["name"] for g in geraete], ["Wärmepumpe"])
        self.assertIn("Klima", fehler[0])


class Zuteilung(unittest.TestCase):
    def teile(self, erlaubt, *geraete):
        return {z["name"]: (z["zugeteilt_w"], z["art"]) for z in netzgrenze.verteile(erlaubt, list(geraete))}

    def test_nach_prioritaet_regeln_und_stufen(self):
        erg = self.teile(4200, mit_wunsch(KLIMA, 5000), mit_wunsch(WP, 3000))
        self.assertEqual(erg, {"Wärmepumpe": (3000, "frei"), "Klima": (1000, "begrenzt")})

    def test_unter_mindestleistung_aus(self):
        self.assertEqual(self.teile(1000, mit_wunsch(WP, 3000)), {"Wärmepumpe": (0, "aus")})

    def test_nicht_stellbar_zaehlt_zuerst(self):
        wall = dict(WP, name="Box", stellweg="keiner", prioritaet=9)
        self.assertEqual(self.teile(4200, mit_wunsch(WP, 3000), mit_wunsch(wall, 3000)), {"Box": (3000, "nicht_stellbar"), "Wärmepumpe": (0, "aus")})

    def test_andere_geraete_bleiben_unberuehrt(self):
        self.assertEqual(self.teile(0, mit_wunsch(OFEN, 2000)), {})

    def test_eigenstrom(self):
        self.assertEqual(netzgrenze.eigenstrom_w(5000, -2000, 4000, 3000), 6000)    # PV + Entladung - übriges Haus
        self.assertEqual(netzgrenze.eigenstrom_w(5000, 2000, 1000, 0), 4000)        # Laden gibt nichts dazu
        self.assertEqual(netzgrenze.eigenstrom_w(None, 0, 0, 0), 0)


class Haken(Basis):
    def lauf(self, z):
        e = {"t": 1001.0, "ok": True, "alter_s": 1, "pv_w": 1000, "akku_w": 0, "haus_w": 500}
        ent = {"t": 1001.0}
        lastautomatik._netzgrenze(self.daten, z, e, [], ent)
        return ent

    def test_ohne_einrichtung_keine_aenderung(self):
        self.assertNotIn("netzgrenze", self.lauf({"virt_an": {}}))
        self.assertEqual(os.listdir(self.daten), [])

    def test_rechnet_und_protokolliert_einmal(self):
        self.quelle()
        schreibe(self.daten, "konfig", netzgrenze.GERAETE_DATEI, {"geraete": [WP]})
        z = {"virt_an": {}}
        erg = self.lauf(z)["netzgrenze"]
        self.lauf(z)
        self.assertEqual((erg["erlaubt_w"], erg["zuteilung"][0]["zugeteilt_w"], erg["schaltet"]), (4700, 4700, False))
        protokoll = [f for f in os.listdir(os.path.join(self.daten, "bericht")) if f.startswith("netzgrenze_")]
        with open(os.path.join(self.daten, "bericht", protokoll[0]), encoding="utf-8") as f:
            self.assertEqual(len(f.readlines()), 1)


class Mindestleistung(unittest.TestCase):
    def g(self, art, w, name=None, steuve=True):
        return {"name": name or "%s%s" % (art, w), "kategorie": art, "anschluss_w": w, "steuve": steuve}

    def w(self, *geraete):
        return netzgrenze.mindestleistung(list(geraete))["w"]

    def test_anzahl_und_gleichzeitigkeit(self):
        box = lambda n: [self.g("wallbox", 11000, "b%d" % i) for i in range(n)]
        self.assertEqual([self.w(*box(n)) for n in (1, 2, 3, 4, 9, 10)], [4200, 7560, 10500, 13020, 19320, 21210])

    def test_klima_zaehlt_zusammen_als_eine(self):
        self.assertIsNone(self.w(self.g("kuehlung", 2000)))
        self.assertEqual(self.w(self.g("kuehlung", 2500, "a"), self.g("kuehlung", 2500, "b")), 4200)
        self.assertEqual(self.w(self.g("kuehlung", 2500, "a"), self.g("kuehlung", 2500, "b"), self.g("waermepumpe", 7000)), 7560)

    def test_ueber_11_kw(self):
        self.assertEqual(self.w(self.g("waermepumpe", 15000)), 6000)
        self.assertEqual(self.w(self.g("waermepumpe", 15000), self.g("wallbox", 11000)), 9360)

    def test_nicht_gezaehlt(self):
        e = netzgrenze.mindestleistung([self.g("wallbox", 4200, "klein"), self.g("sonstiges", 9000, "x"), self.g("wallbox", 11000, "alt", False)])
        self.assertEqual((e["w"], e["nicht_gezaehlt"]), (None, ["klein", "x"]))


if __name__ == "__main__":
    unittest.main()
