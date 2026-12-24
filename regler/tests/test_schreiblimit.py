import json
import os
import tempfile
import unittest

from emm.kern import schreiblimit as s

T0 = 1_800_000_000.0     # beliebiger fester Zeitpunkt


class SchreiblimitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_standarddateien_werden_angelegt_und_sind_gueltig(self):
        for g in s.GERAETE:
            limits = s.lade(self.d, g)
            self.assertTrue(limits)
            self.assertTrue(os.path.exists(os.path.join(self.d, "konfig", "schreiblimit_%s.json" % g)))
        self.assertEqual(s.anlegen(self.d), [])

    def test_uhr_register_von_pro_und_mic_sind_erlaubt_und_begrenzt(self):
        s.erlaube(self.d, "pro", 0x0000, None, t=T0)
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "pro", 0x0000, None, t=T0 + 5)      # Mindestabstand 30 s
        s.erlaube(self.d, "pro", 0x10000, 0x1AD4, t=T0 + 6)
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "pro", 0x10000, 0x1234, t=T0 + 7)   # nur der beobachtete Entsperr-Wert
        s.erlaube(self.d, "mic", 0x1015, None, t=T0)
        s.erlaube(self.d, "mic", 0x10600, 0x1AD4, t=T0)
        s.erlaube(self.d, "hybrid", 0x0000, None, t=T0)           # Hybrid (ab 2026-12-06): gleiche Uhr-Regeln wie PRO
        s.erlaube(self.d, "hybrid", 0x10000, 0x1AD4, t=T0)
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "hybrid", 0x10000, 0x1234, t=T0 + 1)    # nur der beobachtete Entsperr-Wert
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "hybrid", 0x0001, None, t=T0)       # sonstige Register am Hybrid bleiben gesperrt

    def test_ergaenze_traegt_fehlendes_nach_und_aendert_nichts(self):
        s.anlegen(self.d)
        pfad = os.path.join(self.d, "konfig", "schreiblimit_pro.json")
        with open(pfad) as f:
            d = json.load(f)
        d["register"] = [r for r in d["register"] if r["adresse"] == "0x007C"]
        d["register"][0]["max_pro_minute"] = 7                    # eigene Anpassung muss bleiben
        with open(pfad, "w") as f:
            json.dump(d, f)
        neu = s.ergaenze(self.d)
        self.assertEqual(neu, {"pro": ["0x008F", "0x0000", "0x10000"]})
        self.assertEqual(s.lade(self.d, "pro")[0x007C]["max_pro_minute"], 7)
        self.assertEqual(s.ergaenze(self.d), {})                  # zweiter Lauf: nichts mehr zu tun

    def test_unbekanntes_und_gesperrtes_register_ist_verboten(self):
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "hybrid", 0x1234, 1, t=T0)
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "hybrid", 0x008F, 3, t=T0)          # RS485-Funktion: nur 0 bis 2 (Ausfallschutz)
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "pro", 0x0024, 0, t=T0)             # beim PRO nicht in der Liste

    def test_eeprom_register_wird_vor_dem_senden_gezaehlt(self):
        r = s.erlaube(self.d, "hybrid", 0x0024, 300, t=T0)
        self.assertEqual((r["heute"], r["gesamt"]), (1, 1))
        z = json.load(open(os.path.join(self.d, "bericht", s.ZAEHLER_DATEI)))
        self.assertEqual(z["hybrid"]["0x0024"]["gesamt"], 1)
        self.assertTrue(any(os.scandir(os.path.join(self.d, "bericht"))))

    def test_wertebereich(self):
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "hybrid", 0x0024, 301, t=T0)
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "hybrid", 0x0024, -1, t=T0)

    def test_mindestabstand_und_tagesgrenze(self):
        s.erlaube(self.d, "hybrid", 0x0024, 50, t=T0)
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "hybrid", 0x0024, 100, t=T0 + 60)   # unter 300 s
        for i in range(1, 6):
            s.erlaube(self.d, "hybrid", 0x0024, 50, t=T0 + 400 * i)
        with self.assertRaises(s.SchreibLimitFehler) as cm:
            s.erlaube(self.d, "hybrid", 0x0024, 50, t=T0 + 400 * 6)
        self.assertIn("heute", str(cm.exception))
        # abgelehnte Versuche zählen nicht mit
        self.assertEqual(s.stand(self.d, "hybrid", t=T0 + 2400)["hybrid"]["register"][1]["heute"], 6)

    def test_naechster_tag_beginnt_neu(self):
        s.erlaube(self.d, "hybrid", 0x0024, 50, t=T0)
        r = s.erlaube(self.d, "hybrid", 0x0024, 50, t=T0 + 86400)
        self.assertEqual((r["heute"], r["gesamt"]), (1, 2))

    def test_lebensdauerbudget(self):
        pfad = os.path.join(self.d, "konfig", "schreiblimit_hybrid.json")
        s.lade(self.d, "hybrid")
        d = json.load(open(pfad))
        for r in d["register"]:
            if r["adresse"] == "0x0024":
                r["max_gesamt"] = 2
                r["max_pro_tag"] = 99
                r["min_abstand_s"] = 0
        json.dump(d, open(pfad, "w"))
        s.erlaube(self.d, "hybrid", 0x0024, 0, t=T0)
        s.erlaube(self.d, "hybrid", 0x0024, 300, t=T0 + 1)
        with self.assertRaises(s.SchreibLimitFehler) as cm:
            s.erlaube(self.d, "hybrid", 0x0024, 0, t=T0 + 2)
        self.assertIn("Budget", str(cm.exception))

    def test_dauerregister_nur_pro_minute_begrenzt(self):
        for i in range(40):
            s.erlaube(self.d, "pro", 0x007C, 100, t=T0 + i)
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "pro", 0x007C, 100, t=T0 + 41)
        s.erlaube(self.d, "pro", 0x007C, 100, t=T0 + 120)          # eine Minute später wieder frei
        self.assertFalse(os.path.exists(os.path.join(self.d, "bericht", s.ZAEHLER_DATEI)))   # nichts auf dem Datenträger gezählt

    def test_fehlerhafte_datei_verbietet_alles(self):
        s.lade(self.d, "mic")
        with open(os.path.join(self.d, "konfig", "schreiblimit_mic.json"), "w") as f:
            f.write("{kaputt")
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "mic", 0x1800, 100000, t=T0)
        with open(os.path.join(self.d, "konfig", "schreiblimit_mic.json"), "w") as f:
            json.dump({"geraet": "mic", "register": [{"adresse": "0x1800", "art": "dauer", "erlaubt": True}]}, f)   # Grenze fehlt
        with self.assertRaises(s.SchreibLimitFehler):
            s.erlaube(self.d, "mic", 0x1800, 100000, t=T0)

    def test_stand_und_cli(self):
        s.erlaube(self.d, "hybrid", 0x0024, 0, t=T0)
        st = s.stand(self.d, t=T0)
        self.assertEqual([r["heute"] for r in st["hybrid"]["register"] if r["adresse"] == "0x0024"], [1])
        self.assertEqual(s.main(["zeige", "--daten", self.d]), 0)


class TreiberMitLimitTests(unittest.TestCase):
    def test_treiber_sendet_nicht_wenn_limit_verweigert(self):
        from emm.hersteller.solax import treiber
        from emm.kern.geraete import Rolle

        class Konf:
            name = "pro"
            kann_hauptregler = False
            nennleistung_w = 15000

        class Bus:
            def __init__(self):
                self.n = 0

            def schreiben(self, a, rahmen):
                self.n += 1

        with tempfile.TemporaryDirectory() as d:
            bus = Bus()
            g = treiber.ProRs485(Konf(), bus, limit_daten=d)
            s.lade(d, "pro")
            p = os.path.join(d, "konfig", "schreiblimit_pro.json")
            j = json.load(open(p))
            j["register"][0]["erlaubt"] = False
            json.dump(j, open(p, "w"))
            g.rolle = Rolle.FOLGER
            g.ziel = 100
            self.assertFalse(g._senden(b"x"))
            self.assertEqual(bus.n, 0)
            self.assertIn("gesperrt", g.letzter_fehler)
            self.assertEqual(g.fehlserie, 1)


if __name__ == "__main__":
    unittest.main()
