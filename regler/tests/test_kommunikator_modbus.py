"""Kommunikator `modbus-tcp` (Treiber `gavazzi`) gegen einen simulierten EM24: nur lesend, Rolle nötig, Richtung umkehrbar, Konfiguration geprüft."""
import json
import os
import shutil
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))
sys.path.insert(0, HIER)
from emm.betrieb import kommunikator as km, kommunikator_modbus as kmod       # noqa: E402
from modbus_attrappe import Attrappe, em24_register                           # noqa: E402


class Basis(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.a = Attrappe(em24_register())
        self.anlage = os.path.join(self.d, "anlage.json")
        self.out = os.path.join(self.d, "poll")
        os.makedirs(self.out)

    def tearDown(self):
        self.a.stop()
        shutil.rmtree(self.d, ignore_errors=True)

    def schreibe(self, erzeuger=True, **z):
        e = dict({"schluessel": "modbus-zaehler:BX00000000001", "art": "modbus-zaehler", "ip": "127.0.0.1", "port": self.a.port, "unit": 1, "name": "EM24"}, **z)
        with open(self.anlage, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "wechselrichter": [e] if erzeuger else [{"schluessel": "H1", "art": "hybrid", "name": "Hybrid", "ip": "127.0.0.1"}]}, f)

    def kom(self, probe=False):
        k = kmod.konfig_aus_dict({"transport": "modbus-tcp", "treiber": "gavazzi", "quellen": {"anlage": self.anlage}})
        k.out, k.lauf = self.out, None
        return kmod.ModbusKommunikator(k, probe=probe)


class Lesen(Basis):
    def test_ohne_erzeuger_eintrag_wird_nichts_gelesen(self):
        self.schreibe(erzeuger=False)
        self.assertIsNone(self.kom().runde())
        self.assertEqual((self.a.anfragen, os.listdir(self.out)), ([], []))

    def test_mit_rolle_zeile_in_tagesdatei_und_nur_lesen(self):
        self.schreibe()
        z = self.kom().runde()
        self.assertEqual(z["dev"], "erzeugerzaehler")
        e = z["erzeuger"][0]
        self.assertEqual((e["name"], e["w"], e["bezug_wh"]), ("EM24", -123.4, 1234500))          # Rohwerte, das Vorzeichen bestimmt die Anzeige
        self.assertEqual((self.a.anfragen, self.a.schreibversuche), ([(3, 0, 80)], 0))
        dateien = os.listdir(self.out)
        self.assertEqual(len(dateien), 1)
        self.assertTrue(dateien[0].startswith("erzeugerzaehler_") and dateien[0].endswith(".jsonl"))

    def test_rohwerte_werden_nicht_umgekehrt(self):
        self.schreibe()
        e = self.kom().runde()["erzeuger"][0]
        self.assertEqual((e["w"], e["l"][0], e["bezug_wh"], e["einsp_wh"]), (-123.4, -400.0, 1234500, 67800))

    def test_nicht_erreichbar_ergibt_fehlereintrag_und_zaehlt_serie(self):
        self.schreibe()
        self.a.stop()
        k = self.kom()
        e = k.runde()["erzeuger"][0]
        self.assertIsNotNone(e["fehler"])
        self.assertIsNone(e["w"])
        k.runde()
        self.assertEqual(k.statistik["modbus-zaehler:BX00000000001"]["fehler_serie"], 2)

    def test_probe_schreibt_nichts(self):
        self.schreibe()
        k = self.kom(probe=True)
        k.runde()
        self.assertEqual((len(k.letzte_zeilen), os.listdir(self.out)), (1, []))

    def test_kaputte_oder_fehlende_anlagendatei(self):
        k = self.kom()
        self.assertIsNone(k.runde())
        with open(self.anlage, "w") as f:
            f.write("{kaputt")
        self.assertIsNone(k.runde())

    def test_auftraege_werden_abgelehnt(self):
        self.schreibe()
        k = self.kom()
        for art in ("lesen", "schalten", "schreiben"):
            erg, _ = k._ausfuehren("x", {"art": art, "geraet": "modbus-zaehler:BX00000000001"})
            self.assertFalse(erg["ok"])
        self.assertEqual(self.a.schreibversuche, 0)


class Konfig(unittest.TestCase):
    def test_gueltig_und_vorgaben(self):
        k = kmod.konfig_aus_dict({"transport": "modbus-tcp", "treiber": "gavazzi", "quellen": {"anlage": "x"}})
        self.assertEqual((k.transport, k.intervall_s, k.timeout_s, k.schreiben), ("modbus-tcp", 10.0, 2.0, False))

    def test_fehler(self):
        for d in ({"transport": "http-rpc", "treiber": "gavazzi"}, {"transport": "modbus-tcp"}, {"transport": "modbus-tcp", "treiber": "x", "intervall_s": 4},
                  {"transport": "modbus-tcp", "treiber": "x", "schreiben": True}):
            if d.get("schreiben"):
                self.assertFalse(kmod.konfig_aus_dict(d).schreiben)                  # `schreiben` wird ignoriert, nie freigegeben
                continue
            with self.assertRaises(km.KonfigFehler):
                kmod.konfig_aus_dict(d)

    def test_vorlage_im_paket_ist_gueltig(self):
        k = kmod.konfig_laden(os.path.join(HIER, "..", "..", "kommunikator", "konfig", "em24-tcp-01.toml"))
        self.assertEqual((k.treiber, k.intervall_s), ("gavazzi", 10.0))

    def test_aufruf_ueber_kommunikator_main_mit_probe(self):
        d = tempfile.mkdtemp()
        a = Attrappe(em24_register())
        try:
            anlage = os.path.join(d, "anlage.json")
            with open(anlage, "w", encoding="utf-8") as f:
                json.dump({"wechselrichter": [{"schluessel": "modbus-zaehler:S1", "art": "modbus-zaehler", "ip": "127.0.0.1", "port": a.port, "unit": 1, "name": "E"}]}, f)
            konf = os.path.join(d, "em24-tcp-01.toml")
            with open(konf, "w") as f:
                f.write('transport = "modbus-tcp"\ntreiber = "gavazzi"\n[quellen]\nanlage = %s\n' % json.dumps(anlage))
            import io, contextlib
            puffer = io.StringIO()
            with contextlib.redirect_stdout(puffer):
                self.assertEqual(km.main(["--konfig", konf, "--probe"]), 0)
            self.assertIn('"erzeugerzaehler"', puffer.getvalue())
        finally:
            a.stop()
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
