"""Victron GX (Modbus TCP): Erkennen und Lesen gegen einen simulierten GX; nur lesend. Die Werte sind erfunden (Dokumentationsadressen, keine echte Anlage)."""
import functools
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from emm.hersteller.gavazzi import em24, lesen            # noqa: E402
from emm.hersteller.victron import gx                      # noqa: E402
from emm.kern import modbus_suche                          # noqa: E402
from emm.kern import anlage, geraeteregister as gr, lasten  # noqa: E402
from modbus_attrappe import Attrappe, em24_register        # noqa: E402
Attrappe = functools.partial(Attrappe, ablehnen=(247,))        # ein GX weist unbenutzte Units ab


def gx_register(serie="aabbccddeeff", netz=(582, 112, -57), spannung=(2274, 2274, 2278), strom=(34, 9, -6)):
    """Registerabbild eines GX: Kennung 800, Gesamtanlage 808 bis 850, Netzzähler 2600 bis 2621 (Werte als 16-Bit-Wörter, negativ als Zweierkomplement)."""
    def w(x):
        return x & 0xFFFF
    r = {}
    for i, (a, b) in enumerate(zip(serie[0::2], serie[1::2])):
        r[800 + i] = (ord(a) << 8) | ord(b)
    for a in range(808, 884):
        r[a] = 0
    r.update({817: 584, 818: 114, 819: 61, 820: w(netz[0]), 821: w(netz[1]), 822: w(netz[2]), 840: 520, 841: w(-12), 842: w(-624), 843: 25, 844: 2, 850: 1800})
    for a in range(2600, 2649):
        r[a] = 0
    r.update({2600: w(netz[0]), 2601: w(netz[1]), 2602: w(netz[2])})
    r.update({2634: 1, 2635: 8221, 2636: 0, 2637: 6338, 2644: 5001})
    for a, s, i in zip((2616, 2618, 2620), spannung, strom):
        r[a], r[a + 1] = s, w(i)
    return r


class Gx(unittest.TestCase):
    def setUp(self):
        self.a = Attrappe(gx_register())

    def tearDown(self):
        self.a.stop()

    def test_profil_ist_lesbar_und_nur_lesend(self):
        p = gx.profil()
        self.assertEqual(p["profil"]["nur_fc"], [3])
        self.assertIn("system_1", [b["name"] for b in p["block"]])
        self.assertIn("grid", gx.geraetetypen())

    def test_erkennen_nennt_kennung_netzzaehler_und_herkunft(self):
        r = gx.erkennen("127.0.0.1", self.a.port, units=[100])
        self.assertEqual((r["typ"], r["seriennr"], r["treiber"], r["angebot"], r["port"]), ("Victron GX", "aabbccddeeff", "victron-gx", ["netzzaehler"], self.a.port))
        self.assertEqual(r["unit"], 1)                                      # die Attrappe antwortet auf jede Unit-Id: die erste plausible gilt
        self.assertIn("Register 800", r["erkannt_ueber"])
        self.assertEqual(self.a.schreibversuche, 0)

    def test_ohne_netzzaehler_wird_nichts_angeboten(self):
        self.a.stop()
        reg = gx_register()
        for a in range(2600, 2649):
            del reg[a]
        self.a = Attrappe(reg)
        r = gx.erkennen("127.0.0.1", self.a.port, units=[100])
        self.assertEqual((r["angebot"], r["unit"]), ([], None))

    def test_fremde_geraete_werden_nicht_als_gx_erkannt(self):
        self.a.stop()
        self.a = Attrappe(em24_register())
        self.assertIsNone(gx.erkennen("127.0.0.1", self.a.port))
        self.a.stop()
        self.a = Attrappe({800 + i: 0 for i in range(6)})                  # Kennung leer
        self.assertIsNone(gx.erkennen("127.0.0.1", self.a.port))
        self.a.stop()
        reg = gx_register()
        reg[800] = 1                                                      # Steuerzeichen statt Kennung
        self.a = Attrappe(reg)
        self.assertIsNone(gx.erkennen("127.0.0.1", self.a.port))

    def test_geraet_das_die_unit_nicht_beachtet_ist_kein_gx(self):
        self.a.stop()
        self.a = Attrappe(gx_register(), ablehnen=())                     # wie der WLAN-Stick eines Wechselrichters: jede Unit antwortet gleich
        self.assertIsNone(gx.erkennen("127.0.0.1", self.a.port))

    def test_der_em24_wird_nicht_als_gx_gemeldet_und_umgekehrt(self):
        self.assertIsNone(em24.erkennen("127.0.0.1", self.a.port, 0.5))

    def test_netz_in_einheiten_bezug_positiv(self):
        w = gx.lese_netz("127.0.0.1", self.a.port, 31)
        self.assertEqual(w["l"], [582, 112, -57])
        self.assertEqual(w["w"], 637.0)
        self.assertEqual(w["v"], [227.4, 227.4, 227.8])
        self.assertEqual(w["i"], [3.4, 0.9, -0.6])
        self.assertEqual((w["f"], w["bezug_wh"], w["einsp_wh"]), (50.01, 737570, 63380))
        self.assertEqual(self.a.schreibversuche, 0)
        self.assertEqual([a for a in self.a.anfragen if a[1] == 2600], [(3, 2600, 49)])   # der Netzblock wird in einer Abfrage gelesen

    def test_gesamtanlage_messpunkte(self):
        w = gx.lese_anlage("127.0.0.1", self.a.port)
        self.assertEqual((w["verbrauch_l1_w"], w["anlage_netz_l1_w"], w["akku_soc_prozent"], w["akku_v"], w["akku_a"], w["akku_w"], w["pv_dc_w"]), (584, 582, 25, 52.0, -1.2, -624, 1800))

    def test_der_leser_des_modbus_kommunikators_nimmt_den_gx_treiber(self):
        g = {"ip": "127.0.0.1", "port": self.a.port, "unit": 31, "art": "netzzaehler", "treiber": "victron-gx"}
        self.assertEqual(lesen.lese(g, 2.0)["w"], 637.0)

    def test_suche_findet_den_gx_ueber_die_anmeldung_der_probe(self):
        import emm.hersteller.victron  # noqa: F401  (meldet die Probe an)
        self.assertIn(gx.erkennen, modbus_suche.PROBEN)


class EinrichtenUndLesen(unittest.TestCase):
    """Fund -> einrichten als Netzzähler -> aktivieren -> der Modbus-Kommunikator liest den GX und schreibt die Zeile des Netzzählers."""

    def setUp(self):
        import shutil, tempfile
        self.a = Attrappe(gx_register())
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(os.path.join(self.d, "konfig"))
        anlage._speichere(self.d, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "wechselrichter": []})
        lasten._speichere(self.d, {"version": 1, "lasten": []})
        self.addCleanup(self.a.stop)

    def test_gesamter_weg(self):
        import json
        from emm.hersteller.gavazzi import lesen as treiber
        probe = gx.erkennen("127.0.0.1", self.a.port, units=[100])
        probe["ip"] = "192.0.2.60"
        fund = gr.fund_modbus_zaehler(probe)
        self.assertEqual(fund["angebot"], ["netzzaehler"])
        self.assertEqual(fund["angaben"]["treiber"], "victron-gx")
        gr.funde_eintragen(self.d, [fund])
        gr.einrichten(self.d, fund["schluessel"], "netzzaehler", name="GX Netz")
        (z,) = anlage.lade(self.d)["modbus_zaehler"]
        self.assertEqual((z["treiber"], z["seriennr"], z["unit"]), ("victron-gx", "aabbccddeeff", 1))
        ang = [g for g in gr.geraete(gr.aufbauen(self.d) and self.d) if g["schluessel"] == fund["schluessel"]][0]
        self.assertEqual([f["funktion"] for f in ang["funktionen"]], ["netzzaehler"])          # kein Erzeuger beim GX
        gr.schalten(self.d, fund["schluessel"], "netzzaehler", True)
        liste = treiber.geraete({"anlage": os.path.join(self.d, "konfig", "anlage.json")})
        self.assertEqual([(g["art"], g["treiber"]) for g in liste], [("netzzaehler", "victron-gx")])
        liste[0].update(ip="127.0.0.1", port=self.a.port)
        z = treiber.netz_zeile(treiber.eintrag(liste[0], treiber.lese(liste[0], 2.0)), 1_700_000_000.0)
        self.assertEqual((z["dev"], z["quelle"], z["netz_w"]), ("zaehler", "modbus", 637.0))
        self.assertEqual(self.a.schreibversuche, 0)


def text_regs(adr, text, n):
    """Text als `n` Wörter ab `adr` (zwei Zeichen je Wort, mit Nullen aufgefüllt)."""
    b = text.encode("ascii").ljust(2 * n, b"\0")
    return {adr + i: (b[2 * i] << 8) | b[2 * i + 1] for i in range(n)}


def gx_geraete():
    """Registerabbilder je Unit wie bei einem echten GX (Werte erfunden): 100 Gesamtanlage, 31 Netzzähler, 40 PV-Wechselrichter, 2 Batterie."""
    netz = {a: 0 for a in range(2600, 2649)}
    netz.update(text_regs(2609, "AABBCCDDEE01", 7))
    netz.update(text_regs(2650, "Netzmessung", 8))
    netz.update({2600: 600, 2616: 2270, 2618: 2271, 2620: 2272, 2634: 0, 2635: 100, 2636: 0, 2637: 50, 2644: 5000})
    pv = {a: 0 for a in range(1026, 1078)}
    pv.update(text_regs(1039, "BX00000000001", 7))
    pv.update(text_regs(1070, "Dach Ost", 8))
    pv.update({1027: 2265, 1028: 70, 1031: 2266, 1035: 2267, 1058: 0, 1059: 1500, 1060: 0, 1061: 200, 1064: 5000})
    bat = {a: 0 for a in range(256, 320)}
    bat.update({259: 5190, 266: 250})
    bat.update({a: 0 for a in range(1282, 1299)})
    bat.update(text_regs(1336, "Speicher", 8))
    system = {k: v for k, v in gx_register().items() if k < 2600}              # Unit 100 antwortet nur mit den Registern der Gesamtanlage
    multi = {a: 0 for a in range(0, 140)}
    multi.update({3: 2300, 22: 320, 26: 5200, 130: 0, 131: 2500})
    multi.update(text_regs(110, "MP2-Test", 8))
    return {100: system, 31: netz, 40: pv, 2: bat, 238: multi}


class Geraete(unittest.TestCase):
    """Die Geräte hinter dem GX werden aufgezählt, einzeln als Erzeuger oder Netzzähler eingebunden, ein Gerät aber nur über einen Weg."""

    def setUp(self):
        import shutil, tempfile
        self.a = Attrappe({}, je_unit=gx_geraete())
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.addCleanup(self.a.stop)
        os.makedirs(os.path.join(self.d, "konfig"))
        anlage._speichere(self.d, {"version": 1, "standort": {"breite": 50.0, "laenge": 8.0}, "wechselrichter": []})
        lasten._speichere(self.d, {"version": 1, "lasten": []})

    def _probe(self):
        r = gx.erkennen("127.0.0.1", self.a.port, units=[2, 31, 40, 100, 101, 238])
        r["ip"] = "192.0.2.60"
        return r

    def test_erkennen_zaehlt_die_geraete_mit_kennung_auf(self):
        r = self._probe()
        self.assertEqual([(x["unit"], x["typ"], x["seriennr"], x["name"]) for x in gx.geraete("127.0.0.1", self.a.port, units=[2, 31, 40, 100])],
                         [(2, "battery", None, "Speicher"), (31, "grid", "AABBCCDDEE01", "Netzmessung"), (40, "pvinverter", "BX00000000001", "Dach Ost")])
        self.assertEqual([(x["unit"], x["typ"]) for x in r["teilgeraete"]], [(2, "battery"), (40, "pvinverter"), (238, "vebus")])
        self.assertEqual(r["unit"], 31)

    def test_funde_je_geraet(self):
        funde = gr.funde_modbus(self._probe())
        k = {f["schluessel"]: f for f in funde}
        self.assertEqual(sorted(k), ["gateway:aabbccddeeff:238:vebus", "gateway:aabbccddeeff:2:battery", "gateway:aabbccddeeff:40:pvinverter", "modbus-zaehler:aabbccddeeff"])
        self.assertEqual(k["modbus-zaehler:aabbccddeeff"]["angebot"], ["netzzaehler"])
        self.assertEqual(k["modbus-zaehler:aabbccddeeff"]["angaben"]["ident"], "AABBCCDDEE01")
        pv = k["gateway:aabbccddeeff:40:pvinverter"]
        self.assertEqual((pv["angebot"], pv["name"], pv["unterstuetzt"]), (["erzeuger"], "Dach Ost", True))
        bat = k["gateway:aabbccddeeff:2:battery"]
        self.assertEqual((bat["angebot"], bat["unterstuetzt"]), (["akku"], True))

    def test_pv_wechselrichter_einzeln_einrichten_schalten_und_lesen(self):
        from emm.hersteller.gavazzi import lesen as treiber
        gr.funde_eintragen(self.d, gr.funde_modbus(self._probe()))
        k = "gateway:aabbccddeeff:40:pvinverter"
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, "gateway:aabbccddeeff:2:battery", "erzeuger")
        gr.einrichten(self.d, k, "erzeuger", name="Dach Ost (GX)")
        (w,) = anlage.lade(self.d)["wechselrichter"]
        self.assertEqual((w["art"], w["treiber"], w["unit"], w["vorzeichen"], w["zaehler_seriennr"]), ("modbus-zaehler", "victron-gx", 40, "positiv", "BX00000000001"))
        gr.aufbauen(self.d)
        self.assertEqual(gr.zustand(self.d, k, "erzeuger"), gr.AKTIV)
        liste = treiber.geraete({"anlage": os.path.join(self.d, "konfig", "anlage.json")})
        self.assertEqual([(g["art"], g["treiber"], g["unit"]) for g in liste], [("erzeugungszaehler", "victron-gx", 40)])
        liste[0].update(ip="127.0.0.1", port=self.a.port)
        e = treiber.eintrag(liste[0], treiber.lese(liste[0], 2.0))
        self.assertEqual((e["w"], e["l"], e["f"]), (1700.0, [1500, 200, 0], 50.0))
        gr.schalten(self.d, k, "erzeuger", False)                                           # einzeln abschalten: es wird nichts mehr gelesen
        self.assertEqual(treiber.geraete({"anlage": os.path.join(self.d, "konfig", "anlage.json")}), [])
        gr.schalten(self.d, k, "erzeuger", True)
        self.assertEqual(len(treiber.geraete({"anlage": os.path.join(self.d, "konfig", "anlage.json")})), 1)
        self.assertEqual(self.a.schreibversuche, 0)

    def test_batterie_als_akku_einrichten_schalten_und_ins_paket(self):
        gr.funde_eintragen(self.d, gr.funde_modbus(self._probe()))
        k = "gateway:aabbccddeeff:2:battery"
        self.assertIsNone(gr.zustand(self.d, k, "erzeuger"))                                  # bietet nur Akku an
        with self.assertRaises(gr.RegisterFehler):
            gr.schalten(self.d, k, "akku", True)                                              # erst einrichten
        r = gr.einrichten(self.d, k, "akku", name="Speicher")
        self.assertIn("Kapazität", r["hinweis"])
        self.assertEqual(gr.zustand(self.d, k, "akku"), gr.AKTIV)
        self.assertEqual(gr.akku_paket(self.d)["unvollstaendig"], ["Speicher"])
        gr.kapazitaet_setzen(self.d, k, 9.1)
        self.assertEqual(gr.akku_paket(self.d)["kapazitaet_kwh"], 9.1)
        gr.schalten(self.d, k, "akku", False)
        self.assertEqual(gr.akku_paket(self.d)["kapazitaet_kwh"], 0)
        gr.aufbauen(self.d)                                                                   # bleibt nach dem Aufbauen erhalten
        self.assertEqual(gr.zustand(self.d, k, "akku"), gr.INAKTIV)
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, k, "akku")                                                  # schon eingerichtet
        self.assertEqual(self.a.schreibversuche, 0)

    def test_akku_wird_gelesen_und_als_zeile_geschrieben(self):
        from emm.hersteller.gavazzi import lesen as treiber
        gr.funde_eintragen(self.d, gr.funde_modbus(self._probe()))
        k = "gateway:aabbccddeeff:2:battery"
        quellen = {"anlage": os.path.join(self.d, "konfig", "anlage.json")}
        self.assertEqual(treiber.geraete(quellen), [])                                       # noch nicht eingerichtet: es wird nichts gelesen
        gr.einrichten(self.d, k, "akku", name="Speicher")
        (g,) = treiber.geraete(quellen)
        self.assertEqual((g["art"], g["treiber"], g["unit"]), ("akku", "victron-gx", 2))
        g.update(ip="127.0.0.1", port=self.a.port)
        e = treiber.eintrag(g, treiber.lese(g, 2.0))
        self.assertEqual((e["name"], e["soc"], e["v"], e["w"]), ("Speicher", 25.0, 51.9, 0))
        z = treiber.akku_zeile([e], 1_700_000_000.0)
        self.assertEqual((z["dev"], z["akkus"][0]["soc"]), ("akku", 25.0))
        gr.schalten(self.d, k, "akku", False)
        self.assertEqual(treiber.geraete(quellen), [])                                       # ausgeschaltet: nicht mehr gelesen
        self.assertEqual(self.a.schreibversuche, 0)

    def test_laderegler_zuweisen_und_mogliche_ladeleistung(self):
        gr.funde_eintragen(self.d, gr.funde_modbus(self._probe()))
        lr = [k for k in gr.lade(self.d)["geraete"] if k.endswith(":vebus")]
        self.assertEqual(len(lr), 1)
        lr = lr[0]
        akku = "gateway:aabbccddeeff:2:battery"
        gr.einrichten(self.d, akku, "akku", name="Speicher")
        self.assertEqual(gr.ladegrenze(self.d, akku)["ladeleistung_max_w"], None)            # noch kein Laderegler
        name = gr.lade(self.d)["geraete"][lr]["name"]
        r = gr.einrichten(self.d, lr, "laderegler", name="MP2")
        self.assertIn("Ladestrom", r["hinweis"])
        with self.assertRaises(gr.RegisterFehler):
            gr.einrichten(self.d, lr, "laderegler")                                        # schon eingerichtet
        with self.assertRaises(gr.RegisterFehler):
            gr.laderegler_setzen(self.d, lr, 35, "gibt-es-nicht")
        with self.assertRaises(gr.RegisterFehler):
            gr.laderegler_setzen(self.d, lr, -5, akku)
        gr.laderegler_setzen(self.d, lr, None, akku)
        g = gr.ladegrenze(self.d, akku, 52.0, 80.0)
        self.assertEqual((g["fehlt"], g["ladestrom_max_a"]), ([name], None))                # Ladestrom fehlt: keine Zahl statt einer falschen
        gr.laderegler_setzen(self.d, lr, 35, akku)
        g = gr.ladegrenze(self.d, akku, 52.0, 80.0)
        self.assertEqual((g["ladestrom_max_a"], g["grenze_durch"], g["ladeleistung_max_w"]), (35.0, "laderegler", 1820))
        gr.akku_grenze_setzen(self.d, akku, 20)                                              # die Anlage hält nur 20 A aus
        g = gr.ladegrenze(self.d, akku, 52.0, 80.0)
        self.assertEqual((g["ladestrom_max_a"], g["grenze_durch"], g["ladeleistung_max_w"]), (20.0, "akku", 1040))
        gr.akku_grenze_setzen(self.d, akku, None)
        gr.schalten(self.d, lr, "laderegler", False)                                         # ausgeschaltet: zählt nicht mehr
        self.assertIsNone(gr.ladegrenze(self.d, akku, 52.0, 80.0)["ladestrom_max_a"])
        gr.schalten(self.d, lr, "laderegler", True)
        self.assertEqual(gr.akku_paket(self.d)["akkus"][0]["laderegler"][0]["max_ladestrom_a"], 35.0)
        self.assertEqual(self.a.schreibversuche, 0)

    def test_mehrere_laderegler_addieren_sich(self):
        reg = {"geraete": {
            "akku": {"name": "A", "angebot": ["akku"], "akku": {"zustand": "aktiv", "kapazitaet_kwh": None}},
            "l1": {"name": "L1", "angebot": ["laderegler"], "laderegler": {"zustand": "aktiv", "max_ladestrom_a": 35.0, "akku": "akku"}},
            "l2": {"name": "L2", "angebot": ["laderegler"], "laderegler": {"zustand": "aktiv", "max_ladestrom_a": 35.0, "akku": "akku"}},
            "l3": {"name": "L3", "angebot": ["laderegler"], "laderegler": {"zustand": "inaktiv", "max_ladestrom_a": 35.0, "akku": "akku"}}}}
        g = gr.ladegrenze(self.d, "akku", 50.0, 100.0, reg)
        self.assertEqual((g["ladestrom_max_a"], g["grenze_durch"], g["ladeleistung_max_w"]), (70.0, "laderegler", 3500))
        g = gr.ladegrenze(self.d, "akku", 50.0, 60.0, reg)
        self.assertEqual((g["ladestrom_max_a"], g["grenze_durch"]), (60.0, "akku"))

    def test_ein_geraet_nur_ueber_einen_weg(self):
        """Derselbe Zähler (gleiche Seriennummer) direkt per Modbus und hinter dem GX: der zweite Weg wird erst nach dem Abschalten des ersten angenommen."""
        direkt = gr.fund_modbus_zaehler({"typ": "Carlo Gavazzi EM24", "ip": "192.0.2.70", "seriennr": "BX00000000001", "port": 502, "unit": 1})
        gr.funde_eintragen(self.d, gr.funde_modbus(self._probe()) + [direkt])
        gr.einrichten(self.d, direkt["schluessel"], "erzeuger", name="Dach Ost (Zähler)")
        gx_pv = "gateway:aabbccddeeff:40:pvinverter"
        with self.assertRaises(gr.RegisterFehler) as f:
            gr.einrichten(self.d, gx_pv, "erzeuger", name="Dach Ost (GX)")
        self.assertIn("nur über einen Weg", str(f.exception))
        self.assertEqual(len(anlage.lade(self.d)["wechselrichter"]), 1)                     # nichts halb angelegt
        gr.schalten(self.d, direkt["schluessel"], "erzeuger", False)
        gr.einrichten(self.d, gx_pv, "erzeuger", name="Dach Ost (GX)")
        with self.assertRaises(gr.RegisterFehler):
            gr.schalten(self.d, direkt["schluessel"], "erzeuger", True)                      # zurück erst, wenn der GX-Weg aus ist
        gr.schalten(self.d, gx_pv, "erzeuger", False)
        gr.schalten(self.d, direkt["schluessel"], "erzeuger", True)
        self.assertEqual([w["schluessel"] for w in anlage.lade(self.d)["wechselrichter"]], [direkt["schluessel"]])

    def test_doppelweg_wird_in_der_ansicht_gekennzeichnet(self):
        """Beide Wege zeigen dasselbe Gerät an: der freie Weg ist „belegt“, der eingebundene „auch“; ohne Doppelweg steht nichts da."""
        direkt = gr.fund_modbus_zaehler({"typ": "Carlo Gavazzi EM24", "ip": "192.0.2.70", "seriennr": "BX00000000001", "port": 502, "unit": 1})
        gr.funde_eintragen(self.d, gr.funde_modbus(self._probe()) + [direkt])
        ans = {g["schluessel"]: g for g in gr.geraete(self.d)}
        self.assertTrue(all(g["doppelweg"] is None for g in ans.values()))                   # noch nichts eingebunden: kein Hinweis
        gr.einrichten(self.d, direkt["schluessel"], "erzeuger", name="Dach Ost (Zähler)")
        gr.aufbauen(self.d)
        ans = {g["schluessel"]: g for g in gr.geraete(self.d)}
        gx_pv = ans["gateway:aabbccddeeff:40:pvinverter"]["doppelweg"]
        self.assertEqual((gx_pv["art"], gx_pv["name"], gx_pv["weg"]), ("belegt", "Dach Ost (Zähler)", "Modbus-Zähler"))
        eing = ans[direkt["schluessel"]]["doppelweg"]
        self.assertEqual((eing["art"], eing["weg"], eing["treiber"]), ("auch", "Gateway", "victron-gx"))
        self.assertIsNone(ans["gateway:aabbccddeeff:2:battery"]["doppelweg"])

    def test_kennung_ohne_seriennummer_blockiert_nichts(self):
        reg = {"geraete": {"a": {"name": "A", "fund": {"angaben": {}}}, "b": {"name": "B", "fund": {"angaben": {}}}}}
        self.assertIsNone(gr._ident("a", reg["geraete"]["a"]))
        self.assertEqual(gr._ident("x", {"fund": {"angaben": {"mac": "dc:4f:22:76:49:fa"}}}), "DC4F227649FA")


if __name__ == "__main__":
    unittest.main()
