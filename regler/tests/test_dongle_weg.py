"""Weg „WLAN-Dongle“ (Modbus TCP) für Wechselrichter: Fenster, Abstand, Konfiguration, Verbindungen, Umstellen in der Anlage und Funde."""
import os
import shutil
import socketserver
import struct
import sys
import tempfile
import threading
import tomllib
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from emm.betrieb import kommunikator as komm                       # noqa: E402
from emm.kern import anlage, geraeteregister as gr, verbindungen as v  # noqa: E402
from emm.betrieb import registerbus_tcp as tr         # noqa: E402
from emm.hersteller.solax import auftragsregler, schreibweg, telegramme          # noqa: E402
from emm.betrieb import regler_ampel                               # noqa: E402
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

    def test_ohne_freigabe_wird_ueber_den_stick_nicht_geschrieben(self):
        verb, _ = v.soll(self.ANLAGE, adapter_liste=[])
        v.mit_freigabe(verb, set())
        self.assertEqual((verb[0]["schreiben"], verb[0]["wartung"]), (False, False))
        k = komm.konfig_aus_dict(tomllib.loads(v.abgleich(verb, {})[0][0]["text"]))
        self.assertFalse(komm.bus_fuer(k).darf_schreiben)

    def test_haekchen_gibt_schreiben_und_wartung_ueber_den_stick_frei(self):
        verb, _ = v.soll(self.ANLAGE, adapter_liste=[])
        v.mit_freigabe(verb, {"hybrid"})
        d = tomllib.loads(v.abgleich(verb, {})[0][0]["text"])
        self.assertEqual((d["transport"], d["schreiben"], d["wartung"], d["host"]), ("modbus-tcp-register", True, True, "192.0.2.212"))
        k = komm.konfig_aus_dict(d)
        self.assertTrue(komm.bus_fuer(k).darf_schreiben)


class Stick(socketserver.BaseRequestHandler):
    """Simulierter Netzwerkstick: liest aus `register`, nimmt FC6 und FC16 an und merkt sich die empfangenen Befehle."""

    def handle(self):
        kopf = self.request.recv(7)
        tid, _, laenge, unit = struct.unpack(">HHHB", kopf)
        pdu = self.request.recv(laenge - 1)
        fc, start = pdu[0], struct.unpack(">H", pdu[1:3])[0]
        if fc in (3, 4):
            n = struct.unpack(">H", pdu[3:5])[0]
            self.server.gelesen.append((fc, start, n))
            antwort = bytes([fc, 2 * n]) + b"".join(struct.pack(">H", self.server.register.get(start + i, 0)) for i in range(n))
        else:
            self.server.befehle.append((unit, bytes(pdu)))
            if self.server.ablehnen:
                antwort = bytes([fc | 0x80, 1])
            elif fc == 6:
                self.server.register[start] = struct.unpack(">H", pdu[3:5])[0]
                antwort = bytes(pdu)
            else:
                antwort = bytes(pdu[:5])
        self.request.sendall(struct.pack(">HHHB", tid, 0, len(antwort) + 1, unit) + antwort)


class SchreibenUeberDenStick(unittest.TestCase):
    def setUp(self):
        s = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Stick)
        s.daemon_threads = True
        s.register, s.befehle, s.gelesen, s.ablehnen = {}, [], [], False
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (s.shutdown(), s.server_close()))
        self.s, self.u = s, Uhr()
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def bus(self, schreiben=True):
        return tr.Bus("127.0.0.1", self.s.server_address[1], jetzt=self.u.jetzt, schlaf=self.u.schlaf, schreiben=schreiben)

    def k(self, art, bus):
        return types.SimpleNamespace(bus=bus, adresse=1, art=art, name=art, daten=self.d, von="test", jetzt=self.u.jetzt, schlaf=self.u.schlaf)

    def test_regel_sendet_denselben_befehl_ohne_adresse_und_pruefsumme(self):
        for art, wert, rahmen in (("hybrid", -800, telegramme.hybrid_telegramm(1, -800)), ("pro", -400, telegramme.pro_telegramm(1, -400)),
                                  ("mic", 5, telegramme.mic_telegramm(1, 5))):
            erg = schreibweg.auftrag("regel", {"wert": wert}, self.k(art, self.bus()))
            self.assertTrue(erg["ok"], erg)
            from emm.hersteller.solax import schreibweg as sw
        lang = sw._fuer_netz(__import__('types').SimpleNamespace(bus=__import__('types').SimpleNamespace(netz=True)), rahmen)
        self.assertIn((1, lang[1:-2]), self.s.befehle)            # wie über RS485, nur mit längerer Zeitüberwachung

    def test_ohne_freigabe_geht_nichts_raus(self):
        erg = schreibweg.auftrag("regel", {"wert": -800}, self.k("hybrid", self.bus(schreiben=False)))
        self.assertFalse(erg["ok"])
        self.assertEqual(self.s.befehle, [])

    def test_ablehnung_des_geraets_wird_gemeldet(self):
        self.s.ablehnen = True
        erg = schreibweg.auftrag("regel", {"wert": -800}, self.k("hybrid", self.bus()))
        self.assertFalse(erg["ok"])
        self.assertIn("Ausnahme", erg["fehler"])

    def test_zum_erneuern_reicht_ein_kurzer_abstand(self):
        b = self.bus()
        b.lesen(1, 4, 0, 1)
        schreibweg.auftrag("regel", {"wert": -400}, self.k("pro", b))
        self.assertEqual([round(x, 3) for x in self.u.pausen], [tr.SCHREIB_ABSTAND_S])

    def test_block_innerhalb_eines_fensters_braucht_keine_eigene_anfrage(self):
        self.s.register.update({i: i for i in range(20)})
        b = self.bus()
        b.planen(1, [(4, 0, 8), (4, 8, 12)])
        self.assertEqual(b.lesen(1, 4, 2, 3), [2, 3, 4])
        b.lesen(1, 4, 8, 12)
        self.assertEqual(self.s.gelesen, [(4, 0, 20)])

    def test_ausfallschutz_wird_ueber_den_stick_nicht_eingeschaltet_aber_ausgeschaltet(self):
        self.s.register[schreibweg.FUNKTION_LESEN] = schreibweg.FUNKTION_MODBUS
        erg = schreibweg.auftrag("schutz", {"an": True}, self.k("hybrid", self.bus()))
        self.assertFalse(erg["ok"])
        self.assertIn("RS485", erg["fehler"])
        self.assertEqual(self.s.befehle, [])
        erg = schreibweg.auftrag("schutz", {"an": False}, self.k("hybrid", self.bus()))
        self.assertTrue(erg["ok"], erg)


class NurEinWegJeGeraet(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def datei(self, name, transport, schreiben=True):
        with open(os.path.join(self.d, name + ".toml"), "w", encoding="utf-8") as f:
            f.write('transport = "%s"\nschreiben = %s\nlauf = "x"\n\n[[geraet]]\nname = "pro"\n' % (transport, str(schreiben).lower()))

    def test_bei_zwei_verbindungen_wird_an_keine_gesendet(self):
        self.datei("solax-tcp-01", "modbus-tcp-register")
        self.assertEqual(auftragsregler.kommunikator_fuer("pro", self.d), "x")
        self.datei("von-hand", "rs485", schreiben=False)
        self.assertIsNone(auftragsregler.kommunikator_fuer("pro", self.d))
        ok, grund = regler_ampel.bereit("pro", ordner=self.d)
        self.assertFalse(ok)
        self.assertIn("zwei Verbindungen", grund)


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


class HaltenUeberDenStick(unittest.TestCase):
    """Über den Netzwerkstick wird seltener erneuert, das Gerät wartet dafür länger; über RS485 bleibt alles, wie es ist."""

    def test_rahmen_und_abstand(self):
        import struct
        import types
        from emm.hersteller.solax import schreibweg, telegramme
        from emm.transport.rs485 import crc16
        rahmen = telegramme.hybrid_telegramm(1, -500)
        netz = types.SimpleNamespace(bus=types.SimpleNamespace(netz=True), art="hybrid")
        kabel = types.SimpleNamespace(bus=types.SimpleNamespace(), art="hybrid")
        self.assertEqual(schreibweg._fuer_netz(kabel, rahmen), rahmen)
        neu = schreibweg._fuer_netz(netz, rahmen)
        regs = struct.unpack(">13H", neu[7:33])
        self.assertEqual((regs[6], regs[12]), (30, 20))
        self.assertEqual(regs[:6], struct.unpack(">13H", rahmen[7:33])[:6])
        self.assertEqual(crc16(neu[:-2]).to_bytes(2, "little"), neu[-2:])
        self.assertEqual(schreibweg._fuer_netz(netz, telegramme.mic_telegramm(1, 50)), telegramme.mic_telegramm(1, 50))
        self.assertEqual((schreibweg.halten_s(netz), schreibweg.halten_s(kabel)), (8.0, 2.5))


if __name__ == "__main__":
    unittest.main()
