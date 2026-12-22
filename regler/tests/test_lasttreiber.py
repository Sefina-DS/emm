"""Tests des Treibers der Lastautomatik: Standard aus, Einschalten mit Auto-Aus, Nachtriggern, sofortiges Ausschalten, Fremdlasten, Neustart,
satter Ofen (gemessene Leistung) und der Verlauf über mehrere Takte mit Entscheidung und Treiber zusammen."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import lastautomatik as la, lasten, lasttreiber as lt         # noqa: E402

T0 = 1_780_000_000.0


class Geraete:
    """Simulierte Shellys: merkt sich Befehle, den Zustand und die Auto-Aus-Zeit."""
    def __init__(self):
        self.befehle = []
        self.an = {}
        self.fehler = False

    def schalten(self, ip, ausgang, an, auto_aus_s=None):
        if self.fehler:
            raise OSError("nicht erreichbar")
        self.befehle.append((ip, bool(an), auto_aus_s))
        self.an[ip] = bool(an)


def last(k, name, prio, w=1300.0, **kw):
    d = {"schluessel": k, "name": name, "ip": "ip-" + k, "ausgang": 0, "erreichbar": True, "an": False, "leistung_w": 0.0, "nennleistung_w": w, "prioritaet": prio}
    d.update(kw)
    return d


class TestAnwenden(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()
        self.g = Geraete()
        self.cfg = {"aktiv": True, "freigegeben": ["a", "b"], "retrigger_s": 300.0, "timer_s": 900}

    def tearDown(self):
        shutil.rmtree(self.daten, ignore_errors=True)

    def anw(self, wunsch, live, zt, t, cfg=None):
        return lt.anwenden(self.daten, wunsch, live, zt, t, cfg=cfg or self.cfg, schalten=self.g.schalten)

    def test_standard_ist_aus(self):
        self.assertFalse(lt.konfig_lesen(self.daten)["aktiv"])
        zt = {"eigen": {}}
        self.anw(["a"], [last("a", "A", 0)], zt, T0, cfg=lt.konfig_lesen(self.daten))
        self.assertEqual(self.g.befehle, [])

    def test_kaputte_konfig_ist_aus(self):
        os.makedirs(os.path.join(self.daten, "konfig"))
        with open(os.path.join(self.daten, "konfig", "lasttreiber.json"), "w") as f:
            f.write("{kaputt")
        self.assertFalse(lt.konfig_lesen(self.daten)["aktiv"])

    def test_nicht_freigegebene_last_wird_nie_geschaltet(self):
        zt = {"eigen": {}}
        self.anw(["c"], [last("c", "C", 0)], zt, T0)
        self.assertEqual(self.g.befehle, [])

    def test_einschalten_mit_auto_aus_und_nachtriggern(self):
        zt = {"eigen": {}}
        live = [last("a", "A", 0)]
        a = self.anw(["a"], live, zt, T0)
        self.assertEqual([x["art"] for x in a], ["EIN"])
        self.assertEqual(self.g.befehle, [("ip-a", True, 900)])
        live = [last("a", "A", 0, an=True, leistung_w=1300.0)]
        self.assertEqual(self.anw(["a"], live, zt, T0 + 120), [])                  # noch nicht fällig
        a = self.anw(["a"], live, zt, T0 + 300)
        self.assertEqual([x["art"] for x in a], ["NACHTRIGGER"])
        self.assertEqual(self.g.befehle[-1], ("ip-a", True, 900))
        self.assertEqual(self.anw(["a"], live, zt, T0 + 400), [])                  # Timer zählt ab dem Nachtriggern neu
        self.assertEqual([x["art"] for x in self.anw(["a"], live, zt, T0 + 600)], ["NACHTRIGGER"])

    def test_ausschalten_sofort(self):
        zt = {"eigen": {"a": {"t_trigger": T0, "t_ein": T0}}}
        a = self.anw([], [last("a", "A", 0, an=True, leistung_w=1300.0)], zt, T0 + 10)
        self.assertEqual([x["art"] for x in a], ["AUS"])
        self.assertEqual(self.g.befehle, [("ip-a", False, None)])
        self.assertEqual(zt["eigen"], {})

    def test_ausschalten_wiederholt_bei_fehler(self):
        zt = {"eigen": {"a": {"t_trigger": T0, "t_ein": T0}}}
        self.g.fehler = True
        a = self.anw([], [last("a", "A", 0, an=True)], zt, T0 + 10)
        self.assertFalse(a[0]["ok"])
        self.assertIn("a", zt["eigen"])
        self.g.fehler = False
        a = self.anw([], [last("a", "A", 0, an=True)], zt, T0 + 25)
        self.assertTrue(a[0]["ok"])
        self.assertEqual(zt["eigen"], {})

    def test_fehlgeschlagenes_einschalten_wird_nicht_als_eigen_gemerkt(self):
        zt = {"eigen": {}}
        self.g.fehler = True
        self.anw(["a"], [last("a", "A", 0)], zt, T0)
        self.assertEqual(zt["eigen"], {})

    def test_von_aussen_laufende_last_wird_nicht_uebernommen_und_nicht_ausgeschaltet(self):
        zt = {"eigen": {}}
        self.anw(["a"], [last("a", "A", 0, an=True, leistung_w=1300.0)], zt, T0)
        self.assertEqual(self.g.befehle, [])
        self.anw([], [last("a", "A", 0, an=True, leistung_w=1300.0)], zt, T0 + 10)
        self.assertEqual(self.g.befehle, [])                                       # nie eigene Last, also nie ausgeschaltet

    def test_handschaltung_hat_vorrang(self):
        zt = {"eigen": {}}
        self.anw(["a"], [last("a", "A", 0, hand_rest_s=100)], zt, T0)
        self.assertEqual(self.g.befehle, [])

    def test_wieder_einschalten_wenn_von_aussen_ausgeschaltet(self):
        zt = {"eigen": {"a": {"t_trigger": T0, "t_ein": T0}}}
        self.anw(["a"], [last("a", "A", 0, an=False)], zt, T0 + 10)
        self.assertEqual(self.g.befehle, [])                                       # frisch geschaltet: Status kann noch nachhinken
        a = self.anw(["a"], [last("a", "A", 0, an=False)], zt, T0 + 40)
        self.assertEqual([x["art"] for x in a], ["EIN"])

    def test_abschalten_der_freigabe_schaltet_eigene_lasten_aus(self):
        zt = {"eigen": {"a": {"t_trigger": T0, "t_ein": T0}}}
        cfg = dict(self.cfg, aktiv=False)
        a = self.anw(["a"], [last("a", "A", 0, an=True)], zt, T0 + 5, cfg=cfg)
        self.assertEqual([x["art"] for x in a], ["AUS"])

    def test_zustand_und_protokoll_werden_geschrieben(self):
        zt = {"eigen": {}}
        self.anw(["a"], [last("a", "A", 0)], zt, T0)
        self.assertIn("a", lt.zustand_lesen(self.daten)["eigen"])
        logs = [f for f in os.listdir(os.path.join(self.daten, "bericht")) if f.startswith("last_treiber_") and f.endswith(".jsonl")]
        self.assertEqual(len(logs), 1)

    def test_konfig_speichern_und_pruefen(self):
        lasten._speichere(self.daten, {"version": 1, "lasten": [{"schluessel": "a", "name": "A"}]})
        lt.konfig_speichern(self.daten, True, ["a"])
        k = lt.konfig_lesen(self.daten)
        self.assertEqual((k["aktiv"], k["freigegeben"], k["timer_s"], k["retrigger_s"]), (True, ["a"], 900, 300.0))
        for aktiv, frei in ((1, ["a"]), (True, "a"), (True, ["x"]), (True, [1])):
            with self.assertRaises(lasten.LastenFehler):
                lt.konfig_speichern(self.daten, aktiv, frei)

    def test_timer_und_retrigger_speichern_und_pruefen(self):
        lasten._speichere(self.daten, {"version": 1, "lasten": [{"schluessel": "a", "name": "A"}]})
        lt.konfig_speichern(self.daten, False, ["a"], 600, 120)
        k = lt.konfig_lesen(self.daten)
        self.assertEqual((k["timer_s"], k["retrigger_s"]), (600, 120.0))
        lt.konfig_speichern(self.daten, True, ["a"])                                   # ohne Angabe bleiben die Werte
        self.assertEqual((lt.konfig_lesen(self.daten)["timer_s"], lt.konfig_lesen(self.daten)["retrigger_s"]), (600, 120.0))
        for timer, retrigger in ((30, None), (4000, None), ("x", None), (True, None), (None, 5), (None, 2000), (None, 400), (600, 400), (float("nan"), None)):
            with self.assertRaises(lasten.LastenFehler, msg=(timer, retrigger)):
                lt.konfig_speichern(self.daten, True, ["a"], timer, retrigger)
        self.assertEqual((lt.konfig_lesen(self.daten)["timer_s"], lt.konfig_lesen(self.daten)["retrigger_s"]), (600, 120.0))      # nichts geschrieben

    def test_retrigger_immer_deutlich_kuerzer_als_timer(self):
        os.makedirs(os.path.join(self.daten, "konfig"))
        with open(os.path.join(self.daten, "konfig", "lasttreiber.json"), "w") as f:
            json.dump({"aktiv": True, "timer_s": 100, "retrigger_s": 1000}, f)
        k = lt.konfig_lesen(self.daten)
        self.assertLessEqual(k["retrigger_s"], k["timer_s"] / 2)


class TestVerlauf(unittest.TestCase):
    """Entscheidung und Treiber zusammen, mit simulierten Messwerten und Shellys."""
    def setUp(self):
        self.daten = tempfile.mkdtemp()
        lasten._speichere(self.daten, {"version": 1, "lasten": [{"schluessel": "a", "name": "A"}, {"schluessel": "b", "name": "B"}]})
        self.g = Geraete()
        self.w = {"a": 1300.0, "b": 1300.0}                                       # was die Lasten ziehen würden, wenn sie an sind
        self.z, self.letzte, self.ev, self.liste = la.neuer_zustand(), 0.0, [], []
        self.zt = {"eigen": {}}

    def tearDown(self):
        shutil.rmtree(self.daten, ignore_errors=True)

    def live(self, d):
        out = []
        for i, k in enumerate(("a", "b")):
            an = self.g.an.get("ip-" + k, False)
            out.append(last(k, k.upper(), i, an=an, leistung_w=self.w[k] if an else 0.0))
        return out

    def takt(self, t, pv_ueberschuss=8000.0):
        """Netz = Einspeisung minus laufende Lasten, Akku voll."""
        p = sum(x["leistung_w"] for x in self.live(None))
        jetzt = lambda d: {"fluss": {"soc": 100, "netz": pv_ueberschuss - p, "akku": 0, "pv": 9000, "haus": 800 + p}, "alter_hybrid_s": 3}
        self.z, self.letzte, akt = lt.durchlauf(self.daten, self.z, self.ev, self.letzte, self.zt, self.liste, live_fn=self.live, jetzt_fn=jetzt,
                                                 t=t, schalten=self.g.schalten)
        return akt

    def freigeben(self, aktiv=True, frei=("a", "b")):
        lt.konfig_speichern(self.daten, aktiv, list(frei))

    def test_ohne_freigabe_schaltet_nichts_obwohl_die_automatik_zuschalten_wuerde(self):
        for i in range(40):
            self.takt(T0 + i * 15)
        self.assertEqual(self.g.befehle, [])
        s = la.status_lesen(self.daten, 1e12)
        self.assertEqual(s["betrieb"], "schatten")
        self.assertIn("Schattenbetrieb", s["hinweis"])

    def test_zuschalten_nach_prioritaet_und_satter_ofen_gibt_naechste_frei(self):
        self.freigeben()
        for i in range(40):
            self.takt(T0 + i * 15, pv_ueberschuss=2000.0)                          # reicht nur für eine Last (mit Einschaltpuffer)
        ein = [b for b in self.g.befehle if b[1]]
        self.assertTrue(ein and ein[0][0] == "ip-a")                               # A zuerst (Priorität 0)
        self.assertTrue(all(b[2] == 900 for b in ein))                             # immer mit Auto-Aus
        s = la.status_lesen(self.daten, 1e12)
        self.assertEqual(s["betrieb"], "echt")
        self.assertEqual(s["treiber"]["eigen"], ["a"])
        self.assertFalse(self.g.an.get("ip-b"))                                    # A zieht noch 1,3 kW: für B ist kein Platz
        # A ist warm und zieht nichts mehr: B darf dazu (mit nur 1,5 kW Überschuss wäre sonst für B kein Platz)
        self.w["a"] = 0.0
        for i in range(40, 140):
            self.takt(T0 + i * 15, pv_ueberschuss=2000.0)
        self.assertTrue(self.g.an.get("ip-b"), "B müsste eingeschaltet sein, weil A nichts mehr zieht")
        self.assertTrue(self.g.an.get("ip-a"), "A bleibt an (zieht nichts) und wird weiter nachgetriggert")

    def test_netzbezug_schaltet_die_niedrigste_prioritaet_zuerst_aus(self):
        self.freigeben()
        for i in range(120):
            self.takt(T0 + i * 15)
        self.assertTrue(self.g.an.get("ip-a") and self.g.an.get("ip-b"))
        for i in range(120, 135):
            self.takt(T0 + i * 15, pv_ueberschuss=-800.0)                         # Wolke: Bezug
        self.assertFalse(self.g.an.get("ip-b"))
        self.assertTrue(self.g.befehle[-1][1] is False or not self.g.an.get("ip-b"))

    def test_ausfall_der_messwerte_schaltet_alles_aus(self):
        self.freigeben()
        for i in range(40):
            self.takt(T0 + i * 15)
        self.assertTrue(self.g.an.get("ip-a"))
        def kaputt(d): raise OSError("weg")
        self.z, self.letzte, _ = lt.durchlauf(self.daten, self.z, self.ev, self.letzte, self.zt, self.liste, live_fn=self.live, jetzt_fn=kaputt,
                                              t=T0 + 41 * 15, schalten=self.g.schalten)
        self.assertFalse(self.g.an.get("ip-a"))

    def test_neustart_schaltet_unbekannte_eigene_lasten_aus(self):
        self.freigeben()
        for i in range(40):
            self.takt(T0 + i * 15)
        self.assertTrue(self.g.an.get("ip-a"))
        self.z, self.letzte, self.ev = la.neuer_zustand(), 0.0, []                # Dienst neu gestartet: Automatik weiß nichts mehr
        self.zt = lt.zustand_lesen(self.daten)
        self.takt(T0 + 41 * 15)
        self.assertFalse(self.g.an.get("ip-a"))

    def test_nicht_freigegebene_last_wird_von_der_automatik_nicht_eingeplant(self):
        self.freigeben(frei=("b",))
        for i in range(60):
            self.takt(T0 + i * 15)
        self.assertFalse(self.g.an.get("ip-a"))
        self.assertTrue(self.g.an.get("ip-b"))

    def test_ausschalten_des_echtbetriebs_schaltet_eigene_lasten_aus(self):
        self.freigeben()
        for i in range(40):
            self.takt(T0 + i * 15)
        self.assertTrue(self.g.an.get("ip-a"))
        self.freigeben(aktiv=False)
        self.takt(T0 + 41 * 15)
        self.assertFalse(self.g.an.get("ip-a"))


class TestOhneLeistungsmessung(unittest.TestCase):
    """Geräte ohne Leistungsmessung (leistung_w fehlt): Es gilt die Nennleistung, sie gelten nie als „satt“."""
    def test_nennleistung_zaehlt_als_verbrauch(self):
        jetzt = lambda d: {"fluss": {"soc": 100, "netz": 400, "akku": 0, "pv": 5000, "haus": 2100}, "alter_hybrid_s": 2}
        live = lambda d: [{"schluessel": "a", "name": "A", "nennleistung_w": 1300.0, "erreichbar": True, "an": True, "leistung_w": None, "prioritaet": 0}]
        e, loads, _ = la.baue_eingabe(tempfile.gettempdir(), jetzt_fn=jetzt, live_fn=live, t=T0, eigen={"a"})
        self.assertEqual(e["p_lasten_real_w"], 1300.0)
        self.assertFalse(loads[0]["messbar"])
        self.assertEqual(loads[0]["leistung_w"], 1300.0)

    def test_unmessbare_eigene_last_wird_nicht_zur_satten_last(self):
        z = la.neuer_zustand()
        z["virt_an"]["a"] = T0 - 600
        l = [{"schluessel": "a", "name": "A", "nennleistung_w": 1300.0, "prioritaet": 0, "an_real": True, "eigen": True, "messbar": False, "leistung_w": 1300.0}]
        e = {"t": T0, "ok": True, "alter_s": 3, "soc": 100, "netz_w": -500.0, "akku_w": 0.0, "p_lasten_real_w": 1300.0, "untergang": T0 + 18000, "hoehe": 30.0, "prog": None,
             "pv_w": 3000, "haus_w": 3500}
        ent = None
        for i in range(8):                                                       # Bezug über die Glättungszeit: Die Last muss abgeschaltet werden
            e["t"] = T0 + i * 15
            ent, z = la.entscheide(e, l, z, la.Konfig(min_an_s=60))
        self.assertNotIn("a", z["virt_an"])                                      # abgeschaltet (Überschuss reicht nicht mehr), obwohl die Messung fehlt


class TestKeinWechselrichter(unittest.TestCase):
    def test_treiber_spricht_nur_ueber_lasten_schalten(self):
        import inspect
        q = inspect.getsource(lt)
        for verboten in ("urlopen", "socket", "sendall", "pymodbus", "modbus", "Switch.Set"):
            self.assertNotIn(verboten, q)


if __name__ == "__main__":
    unittest.main()
