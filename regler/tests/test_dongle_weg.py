"""Weg „WLAN-Dongle“ (Modbus TCP) für Wechselrichter: Fenster, Abstand, Konfiguration, Verbindungen, Umstellen in der Anlage und Funde."""
import os
import shutil
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from emm.betrieb import kommunikator as komm                       # noqa: E402
from emm.kern import anlage, geraeteregister as gr, verbindungen as v  # noqa: E402
from emm.betrieb import registerbus_tcp as tr         # noqa: E402
from emm.transport.rs485 import BusFehler                          # noqa: E402
from modbus_attrappe import Attrappe                               # noqa: E402

DONGLE = {"ip": "192.0.2.212", "seriennr": "H34TESTSERIE01", "modell": "X3-Hybrid-G4", "art": "hybrid", "nennleistung_w": 10000}


class Uhr:
    def __init__(self):
        self.t, self.pausen = 1000.0, []

    def jetzt(self):
        return self.t

    def schlaf(self, s):
        self.pausen.append(s)
        self.t += s


class FensterUndBus(unittest.TestCase):
    def setUp(self):
        self.a = Attrappe({i: i for i in range(300)})
        self.addCleanup(self.a.stop)
        self.u = Uhr()

    def bus(self):
        return tr.Bus("127.0.0.1", self.a.port, jetzt=self.u.jetzt, schlaf=self.u.schlaf)

    def test_bloecke_werden_zusammengefasst_und_richtig_zerschnitten(self):
        b = self.bus()
        bl = [(4, 0, 3), (4, 10, 2), (4, 100, 5), (3, 7, 2)]
        b.planen(1, bl)
        self.assertEqual([b.lesen(1, *x) for x in bl], [[0, 1, 2], [10, 11], [100, 101, 102, 103, 104], [7, 8]])
        self.assertEqual(self.a.anfragen, [(4, 0, 12), (4, 100, 5), (3, 7, 2)])
        self.assertEqual(self.a.schreibversuche, 0)

    def test_abstand_zwischen_zwei_anfragen(self):
        b = self.bus()
        b.planen(1, [(4, 0, 3), (4, 200, 3)])
        b.lesen(1, 4, 0, 3)
        b.lesen(1, 4, 200, 3)
        self.assertEqual([round(x, 3) for x in self.u.pausen], [tr.PAUSE_S])

    def test_naechste_runde_liest_neu_langsame_erst_nach_der_haltezeit(self):
        b = self.bus()
        b.planen(1, [(4, 0, 3), (3, 20, 2)], langsam=[(3, 20, 2)])
        for _ in range(3):
            b.lesen(1, 4, 0, 3)
            b.lesen(1, 3, 20, 2)
            self.u.t += 20
        self.assertEqual([x for x in self.a.anfragen if x[0] == 4], [(4, 0, 3)] * 3)
        self.assertEqual(len([x for x in self.a.anfragen if x[0] == 3]), 1)
        self.u.t += 60
        b.lesen(1, 3, 20, 2)
        self.assertEqual(len([x for x in self.a.anfragen if x[0] == 3]), 2)

    def test_fenster_mit_luecke_ohne_register_faellt_auf_einzelne_bloecke_zurueck(self):
        self.a.stop()
        self.a = Attrappe({0: 5, 1: 6, 10: 7})
        b = self.bus()
        b.planen(1, [(4, 0, 2), (4, 10, 1)])
        self.assertEqual((b.lesen(1, 4, 0, 2), b.lesen(1, 4, 10, 1)), ([5, 6], [7]))
        self.u.t += 20
        self.a.anfragen.clear()
        b.lesen(1, 4, 0, 2)
        b.lesen(1, 4, 10, 1)
        self.assertEqual(self.a.anfragen, [(4, 0, 2), (4, 10, 1)])

    def test_keine_antwort_wird_nicht_je_block_nachgebohrt(self):
        self.a.stop()
        b = self.bus()
        b.planen(1, [(4, 0, 2), (4, 4, 2)])
        for x in ((4, 0, 2), (4, 4, 2)):
            with self.assertRaises(BusFehler) as f:
                b.lesen(1, *x)
            self.assertEqual(str(f.exception), "keine Antwort")
        self.assertEqual(b.anfragen, 1)
        self.a = Attrappe({})

    def test_hoechstens_125_register_je_fenster(self):
        f = tr.fenster_bilden([(4, 0, 100), (4, 110, 40)])
        self.assertEqual([(x.start, x.anzahl) for x in f], [(0, 100), (110, 40)])


class KonfigUndVerbindungen(unittest.TestCase):
    ANLAGE = {"wechselrichter": [{"name": "Hybrid", "art": "hybrid", "seriennr": "H34TESTSERIE01",
                                  "transport": {"art": "modbus-tcp", "aktiv": True, "host": "192.0.2.212", "port": 502}}]}

    def test_verbindung_wird_erzeugt_und_vom_dienst_gelesen(self):
        verb, hinweise = v.soll(self.ANLAGE, adapter_liste=[])
        self.assertEqual(hinweise, [])
        akt, _ = v.abgleich(verb, {})
        self.assertEqual([(a["art"], a["name"]) for a in akt], [("neu", "solax-tcp-01")])
        d = tomllib.loads(akt[0]["text"])
        self.assertEqual((d["transport"], d["host"], d["port"], d["anfrage_pause_s"]), ("modbus-tcp-register", "192.0.2.212", 502, 2.4))
        self.assertNotIn("schreiben", d)
        self.assertNotIn("wartung", d)
        g = d["geraet"][0]
        self.assertEqual((g["name"], g["intervall_s"], g["langsam_ab"]), ("hybrid", 20, 0xF000))
        k = komm.konfig_aus_dict(d)
        bus = komm.bus_fuer(k)
        self.assertEqual((bus.host, bus.port, bus.pause_s), ("192.0.2.212", 502, 2.4))
        schnell = {(f.fc, f.start, f.anzahl) for f in bus.fenster.values() if not f.langsam}
        self.assertLessEqual(len(schnell), 5, schnell)               # wenige Anfragen je Runde, damit die Cloud Platz hat

    def test_ueber_den_stick_wird_nie_geschrieben(self):
        verb, _ = v.soll(self.ANLAGE, adapter_liste=[], schreiben_adapter=["tcp-192.0.2.212-502"])
        self.assertFalse(verb[0]["schreiben"])
        d = tomllib.loads(v.abgleich(verb, {})[0][0]["text"])
        for schluessel in ("schreiben", "wartung"):
            with self.assertRaises(komm.KonfigFehler):
                komm.konfig_aus_dict(dict(d, **{schluessel: True}))


class KonsistenzKenntAlleFelder(unittest.TestCase):
    def test_erzeugte_konfigurationen_melden_keine_unbekannten_felder(self):
        from emm.betrieb import konsistenz
        verb, _ = v.soll(KonfigUndVerbindungen.ANLAGE, adapter_liste=[])
        rs = {"adapter": "A1", "port": "/dev/x", "baud": 19200, "schreiben": True, "wartung": True, "beobachten": True,
              "geraete": [{"name": "hybrid", "adresse": 1, "profil": "p", "intervall_s": 10, "pause_s": 0.25, "treiber": "solax", "art": "hybrid"}]}
        for x in verb + [dict(verb[0], beobachten=True), rs]:
            d = tomllib.loads(v.text_fuer("t-01", x))
            self.assertEqual(konsistenz._unbekannt_in_toml("t-01", d), [])


class AdapterBelegung(unittest.TestCase):
    def test_verbindung_ueber_das_netz_belegt_keinen_adapter_und_stoert_die_erkennung_nicht(self):
        from emm.kern import adapter as ad
        with tempfile.TemporaryDirectory() as o:
            verb, _ = v.soll(KonfigUndVerbindungen.ANLAGE, adapter_liste=[])
            with open(os.path.join(o, "solax-tcp-01.toml"), "w", encoding="utf-8") as f:
                f.write(v.abgleich(verb, {})[0][0]["text"])
            self.assertEqual(ad.poller_belegung(os.path.join(o, "*.env"), os.path.join(o, "*.toml")), {})


class WegBeimEinrichten(unittest.TestCase):
    """Je Gerät genau ein Weg: gewählt wird beim Einrichten aus der Suche, danach wechselt er nicht."""

    RS485 = {"schluessel": "H34TESTSERIE01", "art": "hybrid", "weg": "rs485", "adresse": "AD1", "name": "Hybrid", "modell": "X3-Hybrid-G4", "typ": "X3-Hybrid-G4",
             "generation": None, "erkannt": True, "angebot": ["wechselrichter"], "unterstuetzt": True, "grund": None, "angaben": {"baud": 19200, "adresse": 1}}

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(os.path.join(self.d, "konfig"))
        gr.funde_eintragen(self.d, [dict(self.RS485)])
        gr.funde_eintragen(self.d, [gr.fund_dongle(DONGLE)])

    def wr(self):
        return anlage.lade(self.d)["wechselrichter"]

    def einrichten(self, weg):
        return gr.einrichten(self.d, "H34TESTSERIE01", "wechselrichter", weg=weg)

    def test_bei_zwei_wegen_muss_gewaehlt_werden(self):
        with self.assertRaises(gr.RegisterFehler):
            self.einrichten(None)
        self.assertEqual(self.wr(), [])

    def test_gewaehlter_weg_gilt(self):
        self.einrichten("rs485")
        t = self.wr()[0]["transport"]
        self.assertEqual((t["art"], t["adapter"], t["baud"]), ("rs485", "AD1", 19200))

    def test_stick_bleibt_auch_wenn_ein_adapter_das_geraet_sieht(self):
        from emm.kern import adapter as ad
        self.einrichten("modbus-tcp")
        self.assertEqual(self.wr()[0]["transport"]["host"], "192.0.2.212")
        alt = (ad.adapter_liste, ad.gefundenes_geraet)
        self.addCleanup(lambda: (setattr(ad, "adapter_liste", alt[0]), setattr(ad, "gefundenes_geraet", alt[1])))
        ad.adapter_liste = lambda *a, **k: [{"id": "AD1"}]
        ad.gefundenes_geraet = lambda *a, **k: {"seriennr": "H34TESTSERIE01", "baud": 19200, "adresse": 1}
        self.assertEqual(anlage.adapter_verknuepfen(self.d), {})
        self.assertEqual(self.wr()[0]["transport"]["art"], "modbus-tcp")
        g = next(x for x in gr.geraete(self.d) if x["schluessel"] == "H34TESTSERIE01")
        self.assertEqual(g["genutzt"], {"weg": "modbus-tcp", "adresse": "192.0.2.212"})


if __name__ == "__main__":
    unittest.main()
