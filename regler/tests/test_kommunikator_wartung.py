"""Kommunikator: Wartung, die der Treiber nennt (Uhr täglich stellen). Der Dienst kennt keinen Hersteller; ein erfundener Treiber gibt die Aufgaben vor."""
import datetime
import json
import os
import shutil
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.betrieb import kommunikator as km                      # noqa: E402

PROFIL = """[profil]
name = "wartung-test"
art = "wechselrichter"
protokoll = "modbus-rtu"
nur_fc = [4]

[[block]]
name = "leistung"
fc = 4
start = 0x0500
anzahl = 2
kodierung = "uint16"

  [[block.feld]]
  messpunkt = "ac_w"
  index = 0
  faktor = 1.0
  status = "plausibel"
"""


def zeit(h, m, tag=22):
    return datetime.datetime(2026, 12, tag, h, m).timestamp()


class Bus:
    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        return [0] * anzahl

    def schreiben(self, *a, **k):
        raise AssertionError("Der Dienst selbst schreibt nie, nur der Treiber")


class Wartung(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.profil = os.path.join(self.t, "w.toml")
        with open(self.profil, "w") as f:
            f.write(PROFIL)
        self.aufrufe = []
        self.ergebnis = {"ok": True, "ergebnis": "gestellt"}
        self.ausnahme = None
        self.plan = [{"name": "uhr", "art": "uhr_stellen", "zeit": "03:30", "parameter": {"x": 1}}]
        sw = types.ModuleType("emm.hersteller.fakew.schreibweg")
        sw.wartung = lambda art: list(self.plan)
        sw.auftrag = self._auftrag
        self.module = {"emm.hersteller.fakew": types.ModuleType("emm.hersteller.fakew"), "emm.hersteller.fakew.schreibweg": sw}
        for n, m in self.module.items():
            sys.modules[n] = m
            self.addCleanup(sys.modules.pop, n, None)
        self.jetzt = [zeit(3, 31)]
        self.zeit_ok = [True]

    def _auftrag(self, art, parameter, k):
        self.aufrufe.append((art, parameter, k.von, k.art, k.name))
        if self.ausnahme:
            raise self.ausnahme
        return dict(self.ergebnis)

    def dienst(self, wartung=True, **kw):
        d = {"transport": "rs485", "port": "/dev/null", "baud": 9600, "out": os.path.join(self.t, "poll"), "daten": self.t, "lauf": os.path.join(self.t, "lauf"),
             "geraet": [{"name": "wr", "adresse": 1, "profil": self.profil, "treiber": "fakew", "art": "hybrid"}]}
        if wartung is not None:
            d["wartung"] = wartung
        d.update(kw)
        return km.Kommunikator(km.konfig_aus_dict(d), Bus(), jetzt=lambda: self.jetzt[0], schlaf=lambda s: None, zeit_ok=lambda: self.zeit_ok[0])

    def weiter(self, sekunden):
        self.jetzt[0] += sekunden

    def zustand(self):
        with open(os.path.join(self.t, "bericht", "wartung_wr_uhr.json")) as f:
            return json.load(f)

    # --- Konfiguration ---------------------------------------------------------------------------------------------------------------
    def test_vorgabe_aus_und_nur_bool(self):
        self.assertFalse(km.konfig_aus_dict({"transport": "rs485", "port": "/dev/null", "geraet": [{"name": "a", "profil": self.profil}]}).wartung)
        with self.assertRaises(km.KonfigFehler):
            self.dienst(wartung="ja")

    # --- Ablauf ----------------------------------------------------------------------------------------------------------------------
    def test_fuehrt_die_aufgabe_des_treibers_einmal_am_tag_aus(self):
        k = self.dienst()
        self.assertEqual(k.wartung_schritt(), 1)
        self.assertEqual(self.aufrufe, [("uhr_stellen", {"x": 1}, "wartung", "hybrid", "wr")])
        self.assertEqual(self.zustand()["ok"], True)
        self.weiter(60)
        self.assertEqual(k.wartung_schritt(), 0)                       # heute erledigt
        self.weiter(6 * 3600)
        self.assertEqual(k.wartung_schritt(), 0)
        self.assertEqual(len(self.aufrufe), 1)
        self.jetzt[0] = zeit(3, 31, tag=23)                            # nächster Tag
        self.assertEqual(k.wartung_schritt(), 1)
        with open(os.path.join(self.t, "bericht", "wartung.jsonl")) as f:
            zeilen = [json.loads(z) for z in f]
        self.assertEqual([(z["geraet"], z["aufgabe"], z["ok"]) for z in zeilen], [("wr", "uhr", True)] * 2)

    def test_nicht_vor_der_uhrzeit_und_nachgeholt_danach(self):
        self.jetzt[0] = zeit(3, 29)
        k = self.dienst()
        self.assertEqual(k.wartung_schritt(), 0)
        self.jetzt[0] = zeit(14, 0)                                    # Dienst lief zur Uhrzeit nicht: wird nachgeholt
        self.assertEqual(k.wartung_schritt(), 1)

    def test_neustart_des_dienstes_wiederholt_nicht(self):
        self.dienst().wartung_schritt()
        k2 = self.dienst()                                             # neue Instanz, gleicher Tag: der Zustand liegt in der Datei
        self.weiter(120)
        self.assertEqual(k2.wartung_schritt(), 0)
        self.assertEqual(len(self.aufrufe), 1)

    def test_nur_mit_ntp(self):
        k = self.dienst()
        self.zeit_ok[0] = False
        self.assertEqual(k.wartung_schritt(), 0)
        self.assertEqual(self.aufrufe, [])
        self.weiter(60)
        self.zeit_ok[0] = True
        self.assertEqual(k.wartung_schritt(), 1)                       # der verhinderte Versuch hat nicht gezählt

    def test_ohne_wartung_true_geschieht_nichts(self):
        for w in (False, None):
            self.assertEqual(self.dienst(wartung=w).wartung_schritt(), 0)
        self.assertEqual(self.aufrufe, [])

    def test_fehler_werden_nach_einer_stunde_wiederholt_hoechstens_dreimal(self):
        self.ergebnis = {"ok": False, "fehler": "Gerät lehnt ab"}
        k = self.dienst()
        self.assertEqual(k.wartung_schritt(), 1)
        self.weiter(1800)
        self.assertEqual(k.wartung_schritt(), 0)                       # zu früh
        self.weiter(1900)
        self.assertEqual(k.wartung_schritt(), 1)
        self.weiter(3700)
        self.assertEqual(k.wartung_schritt(), 1)
        self.weiter(3700)
        self.assertEqual(k.wartung_schritt(), 0)                       # drei Versuche sind genug
        self.assertEqual((len(self.aufrufe), self.zustand()["versuche"], self.zustand()["ok"]), (3, 3, False))

    def test_ausnahme_des_treibers_ist_ein_ergebnis_keine_abbruch(self):
        self.ausnahme = ValueError("kaputt")
        k = self.dienst()
        self.assertEqual(k.wartung_schritt(), 1)
        self.assertFalse(self.zustand()["ok"])

    def test_fehler_der_schnittstelle_wird_weitergegeben_nachdem_er_gebucht_ist(self):
        self.ausnahme = OSError("Adapter weg")
        k = self.dienst()
        with self.assertRaises(OSError):
            k.wartung_schritt()
        self.assertEqual(self.zustand()["versuche"], 1)

    def test_ungueltige_aufgaben_werden_verworfen(self):
        self.plan = [{"name": "../x", "art": "uhr_stellen", "zeit": "03:30"}, {"name": "a", "art": "unbekannt", "zeit": "03:30"},
                     {"name": "b", "art": "uhr_stellen", "zeit": "25:99"}, {"name": "c", "art": "uhr_stellen"}, "kaputt",
                     {"name": "ok", "art": "uhr_stellen", "zeit": "03:30"}]
        k = self.dienst()
        self.assertEqual(k.wartung_schritt(), 1)
        self.assertEqual(self.aufrufe[0][0], "uhr_stellen")

    def test_treiber_ohne_wartung_oder_ohne_treiber(self):
        sys.modules["emm.hersteller.fakew.schreibweg"].wartung = None
        del sys.modules["emm.hersteller.fakew.schreibweg"].wartung
        self.assertEqual(self.dienst().wartung_schritt(), 0)
        k = self.dienst(geraet=[{"name": "wr", "adresse": 1, "profil": self.profil}])
        self.assertEqual(k.wartung_schritt(), 0)

    def test_aufträge_anderer_programme_bleiben_abgelehnt(self):
        k = self.dienst()                                               # wartung = true, schreiben aber false
        k.wartung_schritt()
        erg, _ = k._ausfuehren("x", {"art": "uhr_stellen", "geraet": "wr"}, "schreiben")
        self.assertFalse(erg["ok"])
        self.assertIn("nicht freigegeben", erg["fehler"])


if __name__ == "__main__":
    unittest.main()
