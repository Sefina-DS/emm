import json
import os
import tempfile
import time
import unittest

from emm.oberflaeche import gui


def _zeile(t, real, fremd, lasten_w=None):
    return json.dumps({"t": t, "p_lasten_real_w": real, "p_fremd_w": fremd, "lasten_w": lasten_w or {}})


class TestBesondereLasten(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "bericht"))

    def _schreiben(self, tag, zeilen):
        with open(os.path.join(self.d, "bericht", "last_schatten_%s.jsonl" % tag), "w", encoding="utf-8") as f:
            f.write("\n".join(zeilen) + "\n")

    def test_fremdlast_zaehlt_als_besondere_last(self):
        # Jemand schaltet die Öfen per Shelly-App: das Protokoll führt sie nur unter p_fremd_w (p_lasten_real_w ist dann 0)
        self.assertEqual(gui._lasten_gesamt({"p_lasten_real_w": 0, "p_fremd_w": 4125}), 4125.0)
        self.assertEqual(gui._lasten_gesamt({"p_lasten_real_w": 1357, "p_fremd_w": 0}), 1357.0)
        self.assertEqual(gui._lasten_gesamt({"p_lasten_real_w": 1000, "p_fremd_w": 500}), 1500.0)
        self.assertIsNone(gui._lasten_gesamt({"p_fremd_w": 500}))          # ältere Zeile ohne Messwert

    def test_tagessumme_mit_fremdlast(self):
        t0 = 1_000_000.0
        self._schreiben("2026-12-02", [_zeile(t0 + 60 * i, 0, 3600, {"Ofen": 3600}) for i in range(61)])   # 1 Stunde mit 3,6 kW
        s = gui._lasten_summe(self.d, "2026-12-02")
        self.assertAlmostEqual(s["kwh"], 3.6, delta=0.1)
        self.assertGreater(s["minuten"], 55)
        self.assertEqual(s["je_last"][0]["name"], "Ofen")

    def test_verlauf_und_jetzt(self):
        jetzt = time.time()
        tag = time.strftime("%Y-%m-%d", time.localtime(jetzt))
        self._schreiben(tag, [_zeile(jetzt - 30, 0, 4100, {"Ofen L1": 1357, "Ofen L2": 1311, "Ofen L3": 1457}), _zeile(jetzt - 10, 0, 4100, {"Ofen L1": 1357, "Ofen L2": 1311, "Ofen L3": 1457})])
        w, namen = gui._lasten_jetzt(self.d)
        self.assertEqual(w, 4100.0)
        self.assertEqual(namen, ["Ofen L1", "Ofen L2", "Ofen L3"])
        self.assertEqual(len(gui._lasten_verlauf(self.d, tag)), 2)

    def test_jetzt_zu_alt_oder_ohne_datei(self):
        self.assertEqual(gui._lasten_jetzt(self.d), (None, []))
        tag = time.strftime("%Y-%m-%d")
        self._schreiben(tag, [_zeile(time.time() - 3600, 0, 4100)])
        self.assertEqual(gui._lasten_jetzt(self.d), (None, []))

class TestLetzteGueltige(unittest.TestCase):
    """Eine unvollständige letzte Abfragerunde (nicht erreichbar, SOC 0) darf „jetzt“ nicht verfälschen."""

    def _m(self, erreichbar, soc):
        from emm.kern.wiedergabe import Messung
        return Messung(zeit=0.0, erreichbar=erreichbar, soc=soc)

    def test_gueltige_letzte_runde_bleibt(self):
        jetzt = time.time()
        h = [(jetzt - 20, self._m(True, 25.0)), (jetzt - 10, self._m(True, 26.0))]
        self.assertEqual(gui._letzte_gueltige(h)[1].soc, 26.0)

    def test_unvollstaendige_letzte_runde_wird_uebersprungen(self):
        jetzt = time.time()
        h = [(jetzt - 20, self._m(True, 25.0)), (jetzt - 10, self._m(True, 26.0)), (jetzt - 2, self._m(False, 0.0))]
        t, m = gui._letzte_gueltige(h)
        self.assertEqual((m.soc, m.erreichbar), (26.0, True))
        self.assertAlmostEqual(t, jetzt - 10, delta=1)

    def test_nur_alte_gueltige_dann_bleibt_unvollstaendige(self):
        jetzt = time.time()
        h = [(jetzt - 300, self._m(True, 25.0)), (jetzt - 2, self._m(False, 0.0))]
        self.assertFalse(gui._letzte_gueltige(h)[1].erreichbar)

    def test_ohne_gueltige_bleibt_die_letzte(self):
        jetzt = time.time()
        h = [(jetzt - 12, self._m(False, 0.0)), (jetzt - 2, self._m(False, 0.0))]
        self.assertEqual(gui._letzte_gueltige(h)[0], jetzt - 2)


class TestAkkuInfo(unittest.TestCase):
    """Akku-Angaben für das Fenster der Oberfläche: Spannung, Strom, Temperatur, BMS aus dem Block 0x0014, Kapazität und Entladegrenze aus der Anlage."""

    def test_felder_aus_dem_akkublock(self):
        from emm.kern import wiedergabe as wg
        # Echte Werte vom 16.12. 12:40: 489,0 V, 7,5 A, 3665 W, BMS 1, 21 °C, SOC 77
        f = wg._akku_felder([4890, 75, 3665, 1, 21, 1, 0, 2, 77])
        self.assertEqual(f, {"akku_v": 489.0, "akku_a": 7.5, "akku_temp_c": 21.0, "bms_ok": True})
        f = wg._akku_felder([4890, 65530, 65500, 1, 21, 1, 0, 2, 77])      # Entladen: Strom negativ
        self.assertEqual(f["akku_a"], -0.6)
        self.assertFalse(wg._akku_felder([0, 0, 0, 0, 15, 2, 0, 2, 25])["bms_ok"])

    def test_info_mit_und_ohne_hybrid(self):
        import tempfile, os
        from emm.kern.geraete import Messung
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "konfig"))
            with open(os.path.join(d, "konfig", "anlage.json"), "w", encoding="utf-8") as f:
                f.write('{"version": 1, "standort": {}, "akku": {"kapazitaet_kwh": 22.0}, "wechselrichter": [{"schluessel": "H1", "name": "Hybrid X", "art": "hybrid"}]}')
            m = Messung(zeit=0.0, akku_v=489.0, akku_a=7.5, akku_temp_c=21.0, bms_ok=True)
            i = gui._akku_info(d, m, False)
            self.assertEqual((i["kapazitaet_kwh"], i["entlade_min_soc"], i["haengt_an"]), (22.0, 25.0, "Hybrid X"))
            self.assertEqual((i["spannung_v"], i["strom_a"], i["temp_c"], i["bms_ok"]), (489.0, 7.5, 21.0, True))
            i = gui._akku_info(d, m, True)                                  # Hybrid offline: keine Messwerte, aber Kapazität bleibt bekannt
            self.assertEqual((i["spannung_v"], i["strom_a"], i["temp_c"], i["bms_ok"], i["kapazitaet_kwh"]), (None, None, None, None, 22.0))


class TestOfflineUnbekannt(unittest.TestCase):
    """Ein Gerät ohne Daten hat keinen Wert 0, sondern keinen Wert (None, die Oberfläche zeigt „–“)."""

    def _p(self):
        return {"pv": 3000, "haus": 800, "netz": -200, "akku": 500, "soc": 40.0, "hybrid": 1000, "pro": 1500, "mic": 500}

    def _on(self, **kw):
        o = {"hybrid": True, "pro": True, "mic": True, "zaehler": True}
        o.update(kw)
        return o

    def test_alles_online_bleibt_unveraendert(self):
        p = self._p()
        gui._offline_unbekannt(p, self._on(), "extern")
        self.assertEqual(p, self._p())

    def test_hybrid_offline(self):
        p = self._p()
        gui._offline_unbekannt(p, self._on(hybrid=False), "extern")
        for k in ("soc", "akku", "hybrid", "pv", "haus"):
            self.assertIsNone(p[k], k)
        self.assertEqual((p["netz"], p["pro"], p["mic"]), (-200, 1500, 500))      # Zähler, PRO, MIC sind weiter bekannt

    def test_pro_offline_macht_summen_unbekannt(self):
        p = self._p()
        gui._offline_unbekannt(p, self._on(pro=False), "extern")
        self.assertIsNone(p["pro"])
        self.assertIsNone(p["pv"])
        self.assertIsNone(p["haus"])
        self.assertEqual(p["soc"], 40.0)

    def test_netz_je_nach_quelle(self):
        p = self._p()
        gui._offline_unbekannt(p, self._on(zaehler=False), "extern")
        self.assertIsNone(p["netz"])
        p = self._p()
        gui._offline_unbekannt(p, self._on(zaehler=False), "ct")                    # CT-Klemmen des Hybrid: Zähler egal
        self.assertEqual(p["netz"], -200)
        p = self._p()
        gui._offline_unbekannt(p, self._on(hybrid=False), "ct")
        self.assertIsNone(p["netz"])


class TestSymbole(unittest.TestCase):
    def test_alle_symbole_vorhanden_und_alle_seiten_verweisen_darauf(self):
        for pfad, (datei, typ) in gui.SYMBOLE.items():
            with open(os.path.join(gui.SYMBOL_ORDNER, datei), "rb") as f:
                kopf = f.read(8)
            self.assertTrue(kopf[1:4] == b"PNG" or kopf[:4] == bytes([0, 0, 1, 0]), pfad)
        for seite in (gui.SEITE, gui.SEITE_GERAETE, gui.SEITE_EINSTELLUNGEN, gui.SEITE_INFORMATIONEN):
            with open(seite, encoding="utf-8") as f:
                html = f.read()
            for pfad in ("/favicon.ico", "/icon-32.png", "/apple-touch-icon.png"):
                self.assertIn('href="%s"' % pfad, html, seite)


if __name__ == "__main__":
    unittest.main()
