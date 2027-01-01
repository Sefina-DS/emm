"""Gruppen anlegen und zuordnen: ein Gerät in höchstens einer Gruppe, der Netzzähler nie als Gruppenzähler."""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import anlage, gruppen, modell      # noqa: E402


class Gruppen(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(os.path.join(self.d, "konfig"))
        anlage._speichere(self.d, {"version": 1, "netzzaehler": {"quelle": "wr:A"},
                                   "wechselrichter": [{"schluessel": "A", "art": "hybrid", "name": "Eins", "eingaenge": []},
                                                      {"schluessel": "B", "art": "hybrid", "name": "Zwei", "eingaenge": []}]})

    def tu(self, **anfrage):
        return gruppen.aendern(self.d, anfrage)

    def test_aus_ab_werk_und_anlegen(self):
        self.assertFalse(gruppen.lade(self.d)["an"])
        self.tu(aktion="an", an=True)
        r = self.tu(aktion="anlegen", name="Haus 2", symbol="haus")
        self.assertTrue(r["an"])
        self.assertEqual((r["liste"][0]["id"], r["liste"][0]["hinter_netzzaehler"]), ("g1", True))
        with self.assertRaises(anlage.AnlageFehler):
            self.tu(aktion="anlegen", name="haus 2")

    def test_erste_gruppe_ist_das_eigene_haus(self):
        self.assertEqual(gruppen.lade(self.d)["haus"], {"name": "Haus", "symbol": "haus"})
        self.tu(aktion="anlegen", name="a")
        self.assertEqual(self.tu(aktion="speichern", id="haus", name="Hof", symbol="stall")["haus"], {"name": "Hof", "symbol": "stall"})
        with self.assertRaises(anlage.AnlageFehler):
            self.tu(aktion="anlegen", name="hof")
        with self.assertRaises(anlage.AnlageFehler):
            self.tu(aktion="loeschen", id="haus")
        self.tu(aktion="zuordnen", kennung="wr:A", id="g1")
        self.assertEqual(self.tu(aktion="zuordnen", kennung="wr:A", id="haus")["mitglieder"], {})
        self.assertIsNone(self.tu(aktion="speichern", id="g1", haengt_an="haus")["liste"][0]["in"])

    def test_ein_geraet_nur_in_einer_gruppe(self):
        self.tu(aktion="anlegen", name="a")
        self.tu(aktion="anlegen", name="b")
        self.tu(aktion="zuordnen", kennung="wr:A", id="g1")
        r = self.tu(aktion="zuordnen", kennung="wr:A", id="g2")
        self.assertEqual(r["mitglieder"], {"wr:A": "g2"})
        self.assertEqual(self.tu(aktion="loeschen", id="g2")["mitglieder"], {})

    def test_gruppenzaehler_und_eigene_anlage(self):
        r = self.tu(aktion="anlegen", name="a")
        self.assertEqual([z["quelle"] for z in r["zaehler"]], ["wr:B"])
        with self.assertRaises(anlage.AnlageFehler):
            self.tu(aktion="speichern", id="g1", zaehler="wr:A")
        self.assertEqual(self.tu(aktion="speichern", id="g1", zaehler="wr:B", haengt_an="eigen")["liste"][0]["zaehler"], "wr:B")
        self.tu(aktion="anlegen", name="b")
        with self.assertRaises(anlage.AnlageFehler):
            self.tu(aktion="speichern", id="g2", zaehler="wr:B")

    def test_untergruppen_ohne_kreis(self):
        self.tu(aktion="anlegen", name="a")
        self.tu(aktion="anlegen", name="b")
        self.assertEqual(self.tu(aktion="speichern", id="g2", haengt_an="g1")["liste"][1]["in"], "g1")
        for ziel in ("g1", "g2"):
            with self.assertRaises(anlage.AnlageFehler):
                self.tu(aktion="speichern", id="g1", haengt_an=ziel)
        self.tu(aktion="speichern", id="g1", haengt_an="eigen")
        x = self.tu(aktion="loeschen", id="g1")["liste"][0]
        self.assertEqual((x["in"], x["hinter_netzzaehler"]), (None, False))

    def test_unbekanntes_geraet(self):
        self.tu(aktion="anlegen", name="a")
        with self.assertRaises(anlage.AnlageFehler):
            self.tu(aktion="zuordnen", kennung="wr:X", id="g1")


def gruppe(nr, eltern=None, zaehler=None, hinter=True):
    return {"id": nr, "name": nr, "symbol": "haus", "zaehler": zaehler, "in": eltern, "hinter_netzzaehler": hinter}


class Rechnung(unittest.TestCase):
    def g(self, hinter=True, zaehler=None, mitglieder=()):
        return {"an": True, "liste": [gruppe("g1", zaehler=zaehler, hinter=hinter)], "mitglieder": {k: "g1" for k in mitglieder}}

    def test_mit_gruppenzaehler_und_last(self):
        hybrid = modell.geraet("wr:A", "hybrid", True, ac_w=2000, pv_w=100, akku_w=-1900, soc=40, rollen=("erzeuger", "speicher"))
        x = gruppen.rechnen(self.g(zaehler="wr:A", mitglieder=("wr:A", "last:1")), {"wr:A": hybrid}, {"last:1": {"name": "Ofen", "w": 1000}}, {"wr:A": 500})[0]
        self.assertEqual((x["gesamt"], x["w"], x["lasten"], x["netz"], x["solar"], x["akku"], x["soc"]), (2500, 1500, 1000, 500, 100, -1900, 40))
        self.assertEqual(x["abzug"], 1500)                          # die Last ist im Haus darüber schon abgezogen

    def test_untergruppe_wird_vom_haus_darueber_abgezogen(self):
        g = {"an": True, "liste": [gruppe("g1", zaehler="z1", hinter=False), gruppe("g2", "g1", "z2")], "mitglieder": {}}
        a, b = gruppen.rechnen(g, {}, {}, {"z1": 900, "z2": 300})
        self.assertEqual((a["w"], a["gesamt"], a["eigen"]), (600, 900, True))
        self.assertEqual((b["w"], b["eltern"], b["eigen"]), (300, "g1", False))
        g["mitglieder"] = {"wr:B": "g2"}
        self.assertEqual((gruppen.aussen(g), gruppen.innen(g)), ({"wr:B"}, {"wr:B"}))           # Untergruppe eines eigenen Anschlusses
        self.assertIsNone(gruppen.rechnen(g, {}, {}, {"z1": 900, "z2": None})[0]["w"])

    def test_fehlender_wert_ist_unbekannt(self):
        x = gruppen.rechnen(self.g(zaehler="wr:A"), {}, {}, {"wr:A": None})[0]
        self.assertIsNone(x["w"])
        self.assertIsNone(x["abzug"])
        x = gruppen.rechnen(self.g(mitglieder=("zaehler:a", "zaehler:b")), {}, {"zaehler:a": {"name": "a", "w": 5}, "zaehler:b": {"name": "b", "w": None}}, {})[0]
        self.assertIsNone(x["w"])

    def test_ohne_zaehler_und_leer(self):
        x = gruppen.rechnen(self.g(mitglieder=("zaehler:a",)), {}, {"zaehler:a": {"name": "a", "w": 300}}, {})[0]
        self.assertEqual((x["w"], x["abzug"]), (300, 300))
        self.assertEqual(gruppen.rechnen(self.g(), {}, {}, {})[0]["abzug"], 0)

    def test_eigener_netzzaehler(self):
        self.assertEqual(gruppen.aussen(self.g(hinter=False, mitglieder=("wr:A",))), {"wr:A"})
        self.assertEqual(gruppen.aussen(self.g(mitglieder=("wr:A",))), set())
        self.assertEqual(gruppen.innen(self.g(mitglieder=("wr:A",))), {"wr:A"})
        self.assertEqual(gruppen.aussen(dict(self.g(hinter=False, mitglieder=("wr:A",)), an=False)), set())


if __name__ == "__main__":
    unittest.main()
