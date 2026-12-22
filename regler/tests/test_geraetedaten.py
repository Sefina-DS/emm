"""Nennleistung und Modell aus der RS485-Aufzeichnung in die Anlage übernehmen."""
import datetime
import json
import os
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))
from emm.kern import anlage, geraetedaten                      # noqa: E402


def _regs(text, n=7):
    b = text.encode("ascii").ljust(2 * n, b"\0")
    return [(b[i] << 8) | b[i + 1] for i in range(0, 2 * n, 2)]


def _kennung(serien, hersteller, modul):
    return _regs(serien) + _regs(hersteller) + _regs(modul)


def _schreibe(daten, art, zeilen, tag=None):
    tag = tag or datetime.date.today().isoformat()
    os.makedirs(os.path.join(daten, "poll"), exist_ok=True)
    with open(os.path.join(daten, "poll", "%s_%s.jsonl" % (art, tag)), "w", encoding="utf-8") as f:
        for z in zeilen:
            f.write(json.dumps(z) + "\n")


def _z(fc, addr, regs, t="2026-12-06T11:00:00"):
    return {"t": t, "fc": fc, "addr": addr, "n": len(regs), "regs": regs}


class Geraetedaten(unittest.TestCase):
    def test_hybrid_pro_mic(self):
        with tempfile.TemporaryDirectory() as d:
            _schreibe(d, "hybrid", [_z(3, 0, _kennung("H34AXXXXXXXXXX", "Solax", "X3-Hybrid G4")), _z(3, 0xBA, [8000])])
            _schreibe(d, "pro", [_z(3, 0, _kennung("10K0XXXXXXXXXX", "Solax", "X3-HYB-G4 PRO")), _z(3, 0xBA, [15000])])
            _schreibe(d, "mic", [_z(3, 0x300, _kennung("MC20XXXXXXXXXX", "solax", "")), _z(3, 0x34E, [0x0103])])
            h = geraetedaten.aus_aufzeichnung(d, "hybrid")
            self.assertEqual((h["modell"], h["hersteller"], h["nennleistung_w"]), ("X3-Hybrid G4", "Solax", 8000))
            p = geraetedaten.aus_aufzeichnung(d, "pro")
            self.assertEqual((p["modell"], p["nennleistung_w"]), ("X3-HYB-G4 PRO", 15000))
            m = geraetedaten.aus_aufzeichnung(d, "mic")
            self.assertEqual((m["modell"], m["nennleistung_w"]), (None, 5000))
            for erg in (h, p, m):
                self.assertNotIn("seriennr", json.dumps(erg).lower())
                self.assertNotIn("XXXXXXXX", json.dumps(erg))             # die Seriennummer wird nie ausgegeben

    def test_letzter_wert_gilt_und_unbekannter_typ_wird_nicht_geraten(self):
        with tempfile.TemporaryDirectory() as d:
            _schreibe(d, "mic", [_z(3, 0x34E, [0x0103]), _z(3, 0x34E, [0x0163])])
            self.assertIsNone(geraetedaten.aus_aufzeichnung(d, "mic")["nennleistung_w"])        # Typ 99 gibt es nicht
            _schreibe(d, "mic", [_z(3, 0x34E, [0x0163]), _z(3, 0x34E, [0x0108])])
            self.assertEqual(geraetedaten.aus_aufzeichnung(d, "mic")["nennleistung_w"], 15000)

    def test_tief_sucht_den_tag_ab_wenn_der_letzte_wert_nichts_ergibt(self):
        """MIC nachts: Maschinentyp-Register steht auf 0x0F00 (Typ 0), tagsüber 0x0103 (5 kW)."""
        with tempfile.TemporaryDirectory() as d:
            _schreibe(d, "mic", [_z(3, 0x34E, [0x0103], "2026-12-06T12:00:00")] + [_z(3, 0x34E, [0x0F00], "2026-12-06T23:00:%02d" % i) for i in range(5)], tag="2026-12-06")
            self.assertIsNone(geraetedaten.aus_aufzeichnung(d, "mic", jetzt=datetime.datetime(2026, 12, 6, 23, 59))["nennleistung_w"])
            self.assertEqual(geraetedaten.aus_aufzeichnung(d, "mic", jetzt=datetime.datetime(2026, 12, 6, 23, 59), tief=True)["nennleistung_w"], 5000)

    def test_keine_aufzeichnung_und_kaputte_zeilen(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(geraetedaten.aus_aufzeichnung(d, "hybrid"))
            self.assertIsNone(geraetedaten.aus_aufzeichnung(d, "unbekannt"))
            os.makedirs(os.path.join(d, "poll"))
            with open(os.path.join(d, "poll", "hybrid_%s.jsonl" % datetime.date.today().isoformat()), "w") as f:
                f.write("kein json\n" + json.dumps({"fc": 3, "addr": 0xBA, "n": 1, "err": "timeout"}) + "\n" + json.dumps(_z(3, 0xBA, [8000, 1])) + "\n")
            self.assertIsNone(geraetedaten.aus_aufzeichnung(d, "hybrid"))                       # falsche Länge und Fehlzeile zählen nicht

    def test_anlage_uebernimmt_leistung(self):
        with tempfile.TemporaryDirectory() as d:
            _schreibe(d, "hybrid", [_z(3, 0xBA, [8000])])
            a = anlage.lade(d)
            a["wechselrichter"].append({"schluessel": "S1", "seriennr": "S1", "name": "Hybrid 8 kW", "modell": "X3-Hybrid G4", "art": "hybrid", "ip": "1.2.3.4",
                                        "eingaenge": []})
            a["wechselrichter"].append({"schluessel": "S2", "seriennr": "S2", "name": "Andere", "modell": "?", "art": "pro", "ip": "1.2.3.5", "eingaenge": []})
            anlage._speichere(d, a)
            self.assertEqual(anlage.leistung_uebernehmen(d), {"Hybrid 8 kW": 8000})
            w = {x["name"]: x for x in anlage.lade(d)["wechselrichter"]}
            self.assertEqual((w["Hybrid 8 kW"]["nennleistung_w"], w["Hybrid 8 kW"]["nennleistung_quelle"]), (8000, "RS485"))
            self.assertNotIn("nennleistung_w", w["Andere"])                                    # ohne Aufzeichnung bleibt es leer
            self.assertEqual(anlage.leistung_uebernehmen(d), {})                                # zweiter Lauf: nichts zu ändern
            self.assertEqual(anlage.zusammenfassung(d)["wr_nennleistung_w"], 8000)

    def test_standard_konfig_stimmt_mit_den_geraeten(self):
        """Die feste Vorgabe der Referenzanlage in `konfig.py` und die Werte der Geräte (Hybrid 8000, PRO 15000, MIC Typ 3 = 5000 W) stimmen überein."""
        from emm.kern import konfig
        k = konfig.standard_konfig()
        self.assertEqual((k.geraet("hybrid").nennleistung_w, k.geraet("pro").nennleistung_w, k.geraet("mic").nennleistung_w), (8000, 15000, 5000))
        self.assertEqual(geraetedaten.nennleistung_aus_regs("mic", 3, 0x34E, [0x0103]), 5000)


if __name__ == "__main__":
    unittest.main()
