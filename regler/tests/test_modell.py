import itertools
import os
import tempfile
import time
import unittest

from emm.oberflaeche import gui
from emm.kern import modell
from emm.kern.geraete import Messung


def _m(**k):
    return Messung(zeit=0.0, **k)


class TestRollen(unittest.TestCase):
    def test_standardrollen(self):
        self.assertEqual(modell.rollen_von("hybrid"), ("erzeuger", "speicher"))
        self.assertEqual(modell.rollen_von("pro"), ("erzeuger",))
        self.assertEqual(modell.rollen_von("unbekannt"), ())

    def test_rollen_aus_anlage_ueberschreiben(self):
        self.assertEqual(modell.rollen_von("pro", {"rollen": ["erzeuger", "speicher", "quatsch"]}), ("erzeuger", "speicher"))

    def test_weiteres_geraet_fliesst_ein(self):
        g = [modell.geraet("h", "hybrid", True, ac_w=1000, pv_w=2000, akku_w=1000, soc=50),
             modell.geraet("v", "victron", True, ac_w=500, pv_w=600, rollen=("erzeuger",)),
             modell.geraet("n", "zaehler", True, netz_w=300)]
        s = modell.summen(g)
        self.assertEqual((s["pv"], s["haus"], s["akku"], s["soc"], s["netz"]), (2600, 1200, 1000, 50, 300))

    def test_zwei_speicher(self):
        g = [modell.geraet("a", "hybrid", True, ac_w=0, pv_w=0, akku_w=500, soc=40), modell.geraet("b", "hybrid", True, ac_w=0, pv_w=0, akku_w=-200, soc=60)]
        s = modell.summen(g)
        self.assertEqual((s["akku"], s["soc"]), (300, 50))

    def test_offline_speicher_gibt_unbekannt(self):
        g = [modell.geraet("a", "hybrid", False, ac_w=1, pv_w=1, akku_w=1, soc=1)]
        s = modell.summen(g)
        self.assertEqual((s["pv"], s["haus"], s["akku"], s["soc"], s["netz"], s["lasten"]), (None, None, None, None, None, None))

    def test_netz_und_lasten_rollen(self):
        g = [modell.geraet("h", "hybrid", True, ac_w=3000, pv_w=3000, akku_w=0, soc=50),
             modell.geraet("n", "zaehler", True, netz_w=-1000),
             modell.geraet("l", "lasten", True, last_w=1200)]
        s = modell.summen(g)
        self.assertEqual((s["netz"], s["haus"], s["lasten"]), (-1000, 2800, 1200))          # 3000 + 1000 - 1200

    def test_netz_offline_macht_netz_und_haus_unbekannt(self):
        g = [modell.geraet("h", "hybrid", True, ac_w=3000, pv_w=3000, akku_w=0, soc=50), modell.geraet("n", "zaehler", False, netz_w=5)]
        s = modell.summen(g)
        self.assertEqual((s["netz"], s["haus"], s["pv"]), (None, None, 3000))

    def test_lasten_unbekannt_zieht_nichts_ab(self):
        g = [modell.geraet("h", "hybrid", True, ac_w=3000, pv_w=3000, akku_w=0, soc=50), modell.geraet("n", "zaehler", True, netz_w=0.0),
             modell.geraet("l", "lasten", False, last_w=None)]
        s = modell.summen(g)
        self.assertEqual((s["haus"], s["lasten"]), (3000, None))

    def test_nur_ein_netz_messpunkt_gilt(self):
        g = [modell.geraet("h", "hybrid", True, ac_w=0, pv_w=0), modell.geraet("n1", "zaehler", True, netz_w=100), modell.geraet("n2", "zaehler", True, netz_w=999)]
        self.assertEqual(modell.summen(g)["netz"], 100)


class TestGleichSchonBisher(unittest.TestCase):
    """Die Summen über Rollen müssen für die heutigen Geräte genau das alte Ergebnis (_punkt + _offline_unbekannt) liefern."""

    def test_alle_kombinationen(self):
        d = tempfile.mkdtemp()                       # keine anlage.json: Standardrollen
        for netz, pro, mic, sh, (oh, op, om, oz), nq, las in itertools.product(
                (-1500.0, 0.0, 800.0, None), (0.0, 3200.5, None), (0.0, 1500.4), (0.0, 120.7),
                itertools.product((True, False), repeat=4), ("zaehler", "ct", "ct_pro"), (None, 0.0, 1342.4, 99999.0)):
            m = _m(soc=63.0, bat_w=-1200.4, netz_w=netz, ac_w=2500.6, pv_w=3100.2)
            online = {"hybrid": oh, "pro": op, "mic": om, "zaehler": oz}
            alt = gui._punkt(m, pro, mic, sh)
            gui._offline_unbekannt(alt, online, nq)
            alt["lasten"] = None if las is None else round(las)                    # so rechnete jetzt() bisher
            if las and alt["haus"] is not None:
                alt["haus"] = max(0, alt["haus"] - round(las))
            neu = dict(gui._punkt(m, pro, mic, sh))
            gui._offline_unbekannt(neu, online, nq)
            gui._summen_ueber_rollen(d, neu, m, online, nq, {"pro": pro, "mic": mic}, sh, las)
            for k in ("pv", "haus", "akku", "soc", "netz", "lasten"):
                self.assertEqual(alt[k], neu[k], (k, netz, pro, mic, sh, las, online, nq, alt, neu))


class TestArtenDerAnlage(unittest.TestCase):
    def test_arten_in_reihenfolge_ohne_doppelte(self):
        a = {"wechselrichter": [{"art": "hybrid"}, {"art": "pro"}, {"art": "pro"}, {"art": "victron"}, {"art": ""}, {}]}
        self.assertEqual(modell.arten_der_anlage(a), ("hybrid", "pro", "victron"))

    def test_leere_oder_fehlende_anlage_gibt_standard(self):
        self.assertEqual(modell.arten_der_anlage({"wechselrichter": [], "_fehlt": True}), ("hybrid", "pro", "mic"))
        self.assertEqual(modell.arten_der_anlage(None), ("hybrid", "pro", "mic"))

    def test_absichtlich_leere_anlage_hat_keine_geraete(self):
        self.assertEqual(modell.arten_der_anlage({"wechselrichter": []}), ())


class TestNurModbusZaehlerAlsErzeuger(unittest.TestCase):
    """Anlage ohne Hybrid und ohne Shelly, nur Erzeuger hinter Modbus-Zählern: ihre Summe zählt in Solar und Haus."""

    def test_solar_und_haus_aus_den_gemessenen_erzeugern(self):
        from emm.kern import anlage
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "konfig"))
        anlage._speichere(d, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "wechselrichter": [
            {"schluessel": "a", "name": "Dach", "art": "modbus-zaehler", "eingaenge": []},
            {"schluessel": "b", "name": "Turm", "art": "modbus-zaehler", "eingaenge": []}]})
        m = _m(soc=None, bat_w=0.0, netz_w=-1400.0, ac_w=0.0, pv_w=0.0)
        p = gui._punkt_geraete(m, {}, 850.0)
        online = {"hybrid": False, "zaehler": True}
        gui._summen_ueber_rollen(d, p, m, online, "extern", {}, 850.0, None)
        self.assertEqual(p["pv"], 850)
        self.assertEqual(p["haus"], 2250)                       # 850 Erzeugung + 1400 Bezug
        gui._punkt_rollen(gui._rollen_karte(d), m, {}, 850.0)   # dieselbe Rechnung für Tageskurven und Tagessummen
        self.assertEqual(gui._punkt_rollen(gui._rollen_karte(d), m, {}, 850.0)["pv"], 850)


class TestAkkuHinterGateway(unittest.TestCase):
    """Ein Akku hinter einem Gateway geht als Speicher in Akku und SOC ein und ändert das Haus um seine Leistung (Laden positiv)."""

    def _lauf(self, akku):
        from emm.kern import anlage
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "konfig"))
        anlage._speichere(d, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "wechselrichter": [
            {"schluessel": "a", "name": "Dach", "art": "modbus-zaehler", "eingaenge": []}]})
        m = _m(soc=None, bat_w=0.0, netz_w=-100.0, ac_w=0.0, pv_w=0.0)
        p = gui._punkt_geraete(m, {}, 1000.0)
        gui._summen_ueber_rollen(d, p, m, {"hybrid": False, "zaehler": True}, "extern", {}, 1000.0, None, [akku] if akku else None)
        return p

    def test_entladen_speist_das_haus(self):
        p = self._lauf({"name": "A", "soc": 25.0, "w": -500.0, "online": True})
        self.assertEqual((p["akku"], p["soc"], p["haus"]), (-500, 25.0, 1600))              # 1000 Erzeugung + 100 Bezug + 500 Akku

    def test_laden_entnimmt_dem_haus(self):
        p = self._lauf({"name": "A", "soc": 40.0, "w": 300.0, "online": True})
        self.assertEqual(p["haus"], 800)

    def test_offline_macht_akku_und_haus_unbekannt(self):
        p = self._lauf({"name": "A", "soc": None, "w": None, "online": False})
        self.assertEqual((p["akku"], p["soc"], p["haus"]), (None, None, None))

    def test_ohne_akku_bleibt_alles_wie_vorher(self):
        p = self._lauf(None)
        self.assertEqual((p["akku"], p["haus"]), (None, 1100))

    def test_letzte_zeile_der_aufzeichnung_wird_gelesen(self):
        import json
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "poll"))
        jetzt = time.time()
        with open(os.path.join(d, "poll", "akku_%s.jsonl" % gui._tag()), "w", encoding="utf-8") as f:
            f.write(json.dumps({"ts": jetzt - 500, "akkus": [{"name": "A", "soc": 1.0, "w": 0, "v": 1, "a": 0, "temp_c": 1}]}) + "\n")
            f.write(json.dumps({"ts": jetzt - 3, "akkus": [{"name": "A", "soc": 25.0, "w": 0, "v": 51.9, "a": 0, "temp_c": 17}]}) + "\n")
        (a,) = gui._akkus_gx(d, jetzt)
        self.assertEqual((a["soc"], a["v"], a["online"]), (25.0, 51.9, True))
        self.assertFalse(gui._akkus_gx(d, jetzt + 300)[0]["online"])                        # Zeile zu alt
        self.assertEqual(gui._akkus_gx(tempfile.mkdtemp()), [])


class TestAkkuVerlaufHinterGateway(unittest.TestCase):
    """Kurve und Tagessummen des Akkus hinter einem Gateway: der Akku als Speicher, nicht ein Gerät."""

    def _tag(self, akku_gx):
        import json
        from emm.kern import anlage, wiedergabe
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "konfig"))
        os.makedirs(os.path.join(d, "poll"))
        anlage._speichere(d, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "wechselrichter": [
            {"schluessel": "a", "name": "Dach", "art": "modbus-zaehler", "eingaenge": []}]})
        t0 = time.time() - 3600
        if akku_gx:
            with open(os.path.join(d, "poll", "akku_%s.jsonl" % gui._tag()), "w", encoding="utf-8") as f:
                for i, (w, soc) in enumerate(akku_gx):
                    f.write(json.dumps({"ts": t0 + 10 * i, "akkus": [{"name": "GX", "soc": soc, "w": w, "v": 52.0, "a": 0.0, "temp_c": 17.0}]}) + "\n")
        v = wiedergabe.Verlaeufe()
        wiedergabe.lade_akku_gx(d, gui._tag(), v)
        v.hybrid = [(t0 + 10 * i, _m(soc=None, bat_w=0.0, netz_w=-50.0, ac_w=0.0, pv_w=0.0)) for i in range(len(akku_gx or [0, 0, 0, 0]))]
        v.shelly_ac = [(t0 + 10 * i, 500.0) for i in range(len(v.hybrid))]
        return v, gui._tag_berechnen(v, schritt_s=1, daten=d)

    def test_kurve_ladestand_und_tagessummen(self):
        v, a = self._tag([(1000.0, 30.0), (1000.0, 31.0), (-2000.0, 31.0), (-2000.0, 30.0)])
        self.assertEqual(list(v.akku_gx), ["GX"])
        p = a["spalten"].index("akku"), a["spalten"].index("soc")
        self.assertEqual((a["daten"][0][p[0]], a["daten"][0][p[1]]), (1000, 30.0))
        self.assertEqual(a["daten"][-1][p[0]], -2000)
        self.assertGreater(a["summen"]["akku_laden"], 0)
        self.assertGreater(a["summen"]["akku_entladen"], 0)

    def test_ohne_aufzeichnung_bleibt_der_akku_unbekannt(self):
        v, a = self._tag(None)
        self.assertEqual(v.akku_gx, {})
        self.assertTrue(all(z[a["spalten"].index("akku")] is None for z in a["daten"]))
        self.assertEqual((a["summen"]["akku_laden"], a["summen"]["akku_entladen"]), (0, 0))

    def test_laufender_leser_liest_nur_nach(self):
        import json
        from emm.kern import wiedergabe
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "poll"))
        pfad = os.path.join(d, "poll", "akku_2026-12-20.jsonl")
        def zeile(ts, w):
            return json.dumps({"ts": ts, "akkus": [{"name": "GX", "soc": 25.0, "w": w}, {"name": "kaputt", "fehler": "OSError", "soc": None, "w": None}]}) + "\n"
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(zeile(1.0, 10.0))
        leser = wiedergabe.TagesLeser.__new__(wiedergabe.TagesLeser)
        leser.basis, leser.tag, leser.v, leser._ak = d, "2026-12-20", wiedergabe.Verlaeufe(), {"off": 0, "rest": b""}
        leser._akku_lesen()
        with open(pfad, "a", encoding="utf-8") as f:
            f.write(zeile(2.0, -20.0))
            f.write('{"ts": 3.0, "akku')                                # halbe Zeile: erst beim nächsten Mal
        leser._akku_lesen()
        self.assertEqual(leser.v.akku_gx, {"GX": [(1.0, 10.0, 25.0), (2.0, -20.0, 25.0)]})


class TestWeitereBauart(unittest.TestCase):
    """Eine Bauart, die der Code nicht beim Namen kennt (hier „victron“), fließt über die Rolle und die Datenreihen ein."""

    def test_leistungsfluss_mit_drittem_wechselrichter(self):
        d = tempfile.mkdtemp()
        m = _m(soc=50.0, bat_w=0.0, netz_w=0.0, ac_w=1000.0, pv_w=1000.0)
        p = gui._punkt_geraete(m, {"pro": 500.0, "mic": 0.0, "victron": 2000.0}, 0.0)
        self.assertEqual((p["pv"], p["victron"], p["pro"]), (3500, 2000, 500))
        online = {"hybrid": True, "pro": True, "mic": True, "victron": True, "zaehler": True}
        gui._summen_ueber_rollen(d, p, m, online, "extern", {"pro": 500.0, "mic": 0.0, "victron": 2000.0}, 0.0, None)
        self.assertEqual(p["pv"], 3500)
        self.assertEqual(p["haus"], 3500)                      # 1000 + 500 + 2000 - 0

    def test_offline_der_weiteren_bauart_macht_summen_unbekannt(self):
        p = {"pv": 3500, "haus": 3500, "pro": 500, "mic": 0, "victron": 2000, "hybrid": 1000, "netz": 0, "akku": 0, "soc": 50.0}
        gui._offline_unbekannt(p, {"hybrid": True, "pro": True, "mic": True, "victron": False, "zaehler": True}, "extern")
        self.assertEqual((p["victron"], p["pv"], p["haus"]), (None, None, None))

    def test_unbekannte_bauart_ist_erzeuger(self):
        self.assertEqual(modell.rollen_von("victron", {"art": "victron"}), ("erzeuger",))
        self.assertEqual(modell.rollen_von("victron"), ())

    def test_ac_arten_aus_anlage(self):
        import json, os
        from emm.kern import wiedergabe
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "konfig"))
        with open(os.path.join(d, "konfig", "anlage.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "wechselrichter": [{"art": "hybrid", "name": "H"}, {"art": "pro", "name": "P"}, {"art": "victron", "name": "V"}]}, f)
        self.assertEqual(wiedergabe.ac_arten(d), ["pro"])             # victron hat noch keinen Eintrag in rq.AC_REGISTER
        self.assertEqual(wiedergabe.ac_arten(tempfile.mkdtemp()), ["pro", "mic"])    # leere Anlage: Ausstattung der Referenzanlage


class TestInSummen(unittest.TestCase):
    def test_feld_fehlt_oder_true_zaehlt(self):
        self.assertTrue(modell.in_summen({"art": "pro"}))
        self.assertTrue(modell.in_summen({"art": "pro", "in_summen": True}))
        self.assertTrue(modell.in_summen(None))

    def test_false_schliesst_aus(self):
        self.assertFalse(modell.in_summen({"in_summen": False}))
        self.assertEqual(modell.summen_rollen("victron", {"in_summen": False}), ())
        self.assertEqual(modell.summen_rollen("victron", {}), ("erzeuger",))

    def test_ausgeschlossenes_geraet_fliesst_nicht_in_die_summen(self):
        d = tempfile.mkdtemp()
        import json, os
        os.makedirs(os.path.join(d, "konfig"))
        with open(os.path.join(d, "konfig", "anlage.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "wechselrichter": [{"art": "hybrid"}, {"art": "victron", "in_summen": False}, {"art": "pro"}]}, f)
        karte = gui._rollen_karte(d)
        self.assertEqual(karte["victron"], ())
        self.assertEqual(karte["pro"], ("erzeuger",))
        m = _m(pv_w=100.0, ac_w=100.0)
        mit = gui._punkt_rollen(karte, m, {"pro": 200.0, "victron": 5000.0})
        ohne = gui._punkt_rollen(karte, m, {"pro": 200.0})
        self.assertEqual(mit["pv"], ohne["pv"])
        # und in der Liste für die Oberfläche bleibt es sichtbar, mit Kennzeichen
        liste = gui._erzeuger_liste(d, m, {"victron": 5000}, {"hybrid": True, "pro": True, "victron": True, "zaehler": True}, {}, {}, ["pro", "victron"])
        v = next(e for e in liste if e["art"] == "victron")
        self.assertEqual((v["in_summen"], v["leistung_w"]), (False, 5000))


class TestErzeugerListe(unittest.TestCase):
    def _anlage(self, eintraege):
        import json, os
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "konfig"))
        with open(os.path.join(d, "konfig", "anlage.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "wechselrichter": eintraege}, f)
        return d

    def test_liste_aus_der_anlage_mit_rollen_und_verbindung(self):
        d = self._anlage([{"art": "hybrid", "name": "Hybrid"}, {"art": "pro", "name": "PRO"}, {"art": "victron", "name": "Victron"}, {"art": "shelly", "name": "Balkon"}])
        m = _m(pv_w=1500.4, ac_w=1000.0)
        p = {"shelly": 120, "pro": 800, "victron": None}
        online = {"hybrid": True, "pro": True, "victron": False, "zaehler": True}
        liste = gui._erzeuger_liste(d, m, p, online, {"hybrid": 2.0, "pro": 3.4, "victron": 300.0}, {"pro": [(1, 2)]}, ["pro", "victron"])
        self.assertEqual([e["art"] for e in liste], ["hybrid", "pro", "victron", "shelly"])
        h, pro, v, sh = liste
        self.assertEqual((h["leistung_w"], h["ok"], h["fehler"], h["rollen"]), (1500, True, False, ["erzeuger", "speicher"]))
        self.assertEqual((pro["leistung_w"], pro["unterbrechungen"], pro["alter_s"]), (800, 1, 3))
        self.assertEqual((v["ok"], v["leistung_w"], v["alter_s"]), (False, None, 300))
        self.assertEqual((sh["ok"], sh["leistung_w"]), (True, 120))

    def test_fehler_des_hybrid_und_offline(self):
        d = self._anlage([{"art": "hybrid", "name": "Hybrid"}])
        online = {"hybrid": True, "zaehler": True}
        self.assertTrue(gui._erzeuger_liste(d, _m(pv_w=1, runmode=3), {}, online, {}, {}, [])[0]["fehler"])
        online["hybrid"] = False
        e = gui._erzeuger_liste(d, _m(pv_w=1), {}, online, {}, {}, [])[0]
        self.assertEqual((e["ok"], e["leistung_w"], e["fehler"]), (False, None, False))

    def test_leere_anlage_gibt_standard_ausstattung(self):
        liste = gui._erzeuger_liste(tempfile.mkdtemp(), _m(pv_w=0), {"pro": 0, "mic": 0}, {"hybrid": True, "pro": True, "mic": True, "zaehler": True}, {}, {}, ["pro", "mic"])
        self.assertEqual([e["art"] for e in liste], ["hybrid", "pro", "mic"])


class TestVerlaufPunktGleichSchonBisher(unittest.TestCase):
    """Tageskurven und Tagessummen: `_punkt_rollen` muss für die heutigen Geräte genau `_punkt` liefern."""

    def test_raster_und_zufallswerte(self):
        import random
        rollen = gui._rollen_karte(None)
        r = random.Random(7)
        faelle = list(itertools.product((-1500.0, 0.0, 800.0, None), (0.0, 3200.5, None), (0.0, 1500.4, None), (0.0, 120.7, None)))
        faelle += [(r.choice((None, round(r.uniform(-6000, 6000), 1))), r.choice((None, round(r.uniform(0, 15000), 1))),
                    r.choice((None, round(r.uniform(0, 5000), 1))), r.choice((None, round(r.uniform(0, 800), 1)))) for _ in range(3000)]
        for netz, pro, mic, sh in faelle:
            m = _m(soc=r.choice((0.0, 63.0, 100.0)), bat_w=round(r.uniform(-8000, 8000), 1), netz_w=netz, ac_w=round(r.uniform(0, 8000), 1), pv_w=round(r.uniform(0, 12000), 1))
            las = r.choice((0, 0, 1342, 99999))
            alt, neu = gui._punkt(m, pro, mic, sh), gui._punkt_rollen(rollen, m, {"pro": pro, "mic": mic}, sh, las)
            alt["haus"] = max(0, alt["haus"] - las)                    # so rechnete die Kurve bisher
            # Haus: die Summanden stehen in anderer Reihenfolge; bei Werten genau auf x,5 kann das Runden um 1 W abweichen (Fließkomma), sonst gleich
            self.assertLessEqual(abs(alt.pop("haus") - neu.pop("haus")), 1, (netz, pro, mic, sh, m))
            self.assertEqual(alt, neu, (netz, pro, mic, sh, m))

    def test_ein_weiterer_erzeuger_aendert_die_summen(self):
        rollen = dict(gui._rollen_karte(None))
        rollen["mic"] = ()                                    # MIC ohne Rolle: geht nicht in Solar und Haus ein
        m = _m(soc=50.0, bat_w=0.0, netz_w=0.0, ac_w=1000.0, pv_w=1000.0)
        p = gui._punkt_rollen(rollen, m, {"pro": 500.0, "mic": 700.0}, 0.0)
        self.assertEqual(p["pv"], 1500)


if __name__ == "__main__":
    unittest.main()
