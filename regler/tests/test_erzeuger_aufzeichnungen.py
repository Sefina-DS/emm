"""Gemessene Erzeuger aus mehreren Aufzeichnungen (Shelly und Modbus-Zähler): Summe, Vorzeichen, inkrementelles Lesen."""
import datetime
import json
import os
import shutil
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import wiedergabe                                                # noqa: E402

T0 = 1_800_000_000.0


def zeile(datei, ts, name, w):
    return json.dumps({"t": "x", "ts": ts, "dev": datei, "erzeuger": [{"name": name, "w": w}]}) + "\n"


class Aufzeichnungen(unittest.TestCase):
    def setUp(self):
        self.b = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.b, "konfig"))
        os.makedirs(os.path.join(self.b, "poll"))
        self.tag = datetime.date.today().isoformat()
        with open(os.path.join(self.b, "konfig", "anlage.json"), "w", encoding="utf-8") as f:
            json.dump({"wechselrichter": [{"schluessel": "s#0", "name": "Balkon", "art": "shelly", "vorzeichen": "betrag"},
                                          {"schluessel": "modbus-zaehler:X", "name": "Growatt", "art": "modbus-zaehler", "vorzeichen": "negativ"},
                                          {"schluessel": "H1", "name": "Hybrid", "art": "hybrid"}]}, f)

    def tearDown(self):
        shutil.rmtree(self.b, ignore_errors=True)

    def schreibe(self, datei, text):
        with open(os.path.join(self.b, "poll", "%s_%s.jsonl" % (datei, self.tag)), "a", encoding="utf-8") as f:
            f.write(text)

    def test_vorzeichen_kommen_aus_beiden_bauarten(self):
        self.assertEqual(wiedergabe.erzeuger_vorzeichen(self.b), {"Balkon": "betrag", "Growatt": "negativ"})

    def test_summe_aus_beiden_dateien_ohne_gegenseitiges_verdraengen(self):
        self.schreibe("shelly", zeile("shelly", T0, "Balkon", 200.0) + zeile("shelly", T0 + 10, "Balkon", 210.0))
        self.schreibe("erzeugerzaehler", zeile("erzeugerzaehler", T0 + 5, "Growatt", -1000.0) + zeile("erzeugerzaehler", T0 + 15, "Growatt", -1100.0))
        v = types.SimpleNamespace(shelly_ac=[])
        wiedergabe.lade_shelly_erzeuger(self.b, self.tag, v)
        self.assertEqual([(t - T0, w) for t, w in v.shelly_ac], [(0, 200.0), (5, 1200.0), (10, 1210.0), (15, 1310.0)])

    def test_ein_erzeuger_ohne_neuen_wert_zaehlt_nach_60_s_nicht_mehr(self):
        self.schreibe("shelly", zeile("shelly", T0, "Balkon", 200.0) + zeile("shelly", T0 + 100, "Balkon", 210.0))
        self.schreibe("erzeugerzaehler", zeile("erzeugerzaehler", T0 + 1, "Growatt", -1000.0))
        v = types.SimpleNamespace(shelly_ac=[])
        wiedergabe.lade_shelly_erzeuger(self.b, self.tag, v)
        self.assertEqual(v.shelly_ac[-1][1], 210.0)                                   # der Zähler (vor 99 s) zählt nicht mehr

    def test_negative_erzeugung_ist_nie_negativ(self):
        self.schreibe("erzeugerzaehler", zeile("erzeugerzaehler", T0, "Growatt", 3.0))      # Rohwert +3 W bei „negativ“: Eigenverbrauch, keine Erzeugung
        v = types.SimpleNamespace(shelly_ac=[])
        wiedergabe.lade_shelly_erzeuger(self.b, self.tag, v)
        self.assertEqual(v.shelly_ac[0][1], 0.0)

    def test_inkrementelles_lesen_beider_dateien(self):
        l = wiedergabe.TagesLeser(self.b, self.tag)
        l.v = types.SimpleNamespace(shelly_ac=[])
        self.schreibe("shelly", zeile("shelly", T0, "Balkon", 200.0))
        l._shelly_lesen()
        self.assertEqual([w for _, w in l.v.shelly_ac], [200.0])
        self.schreibe("erzeugerzaehler", zeile("erzeugerzaehler", T0 + 5, "Growatt", -1000.0))
        l._shelly_lesen()
        self.assertEqual([w for _, w in l.v.shelly_ac], [200.0, 1200.0])
        self.schreibe("shelly", zeile("shelly", T0 + 10, "Balkon", 220.0))
        l._shelly_lesen()
        self.assertEqual([w for _, w in l.v.shelly_ac], [200.0, 1200.0, 1220.0])
        l._shelly_lesen()                                                                   # nichts Neues: unverändert
        self.assertEqual(len(l.v.shelly_ac), 3)

    def test_unvollstaendige_letzte_zeile_wird_erst_spaeter_gelesen(self):
        l = wiedergabe.TagesLeser(self.b, self.tag)
        l.v = types.SimpleNamespace(shelly_ac=[])
        ganz = zeile("erzeugerzaehler", T0, "Growatt", -500.0)
        self.schreibe("erzeugerzaehler", ganz[:20])
        l._shelly_lesen()
        self.assertEqual(l.v.shelly_ac, [])
        self.schreibe("erzeugerzaehler", ganz[20:])
        l._shelly_lesen()
        self.assertEqual([w for _, w in l.v.shelly_ac], [500.0])


if __name__ == "__main__":
    unittest.main()
