"""Kommunikator Phase 4: Uhr stellen als Schreibauftrag über den Treiber des Herstellers (`hersteller/solax/schreibweg.py`).
Mit Scheinbus (überall) und mit Pseudo-Terminal und simuliertem Hybrid über die echte Bus-Klasse (nur Linux)."""
import datetime
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.betrieb import kommunikator as km                      # noqa: E402
from emm.hersteller.solax import schreibweg as sw               # noqa: E402
from emm.kern import schreiblimit                               # noqa: E402
from emm.transport import rs485                                 # noqa: E402
from emm.transport.rs485 import BusFehler                       # noqa: E402

HIER = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(HIER, "..", "..", "geraeteschicht", "profile")
POLLER = os.path.join(HIER, "..", "..", "poller")
HAT_PROFILE = os.path.exists(os.path.join(PROFILE, "solax-x3-hybrid-g4.toml"))


def _zeit(h, mi, s):
    return datetime.datetime(2026, 12, 18, h, mi, s)


class Rahmen(unittest.TestCase):
    def test_goldwerte_vom_pi(self):
        """Genau diese Telegramme wurden am 2026-12-18 an der Anlage gesendet und bestätigt."""
        self.assertEqual(sw.uhr_rahmen(sw.uhr_angaben("hybrid"), 1, _zeit(20, 48, 44)).hex(), "0110000000060c002c003000140012000c001a678c")
        self.assertEqual(sw.uhr_rahmen(sw.uhr_angaben("pro"), 1, _zeit(20, 57, 1)).hex(), "0110000000060c0001003900140012000c001a9db0")
        self.assertEqual(sw.entsperr_rahmen(sw.uhr_angaben("hybrid"), 1).hex(), "010600001ad482f5")

    @unittest.skipUnless(sys.platform != "win32", "braucht termios")
    def test_gleich_wie_das_bisherige_werkzeug(self):
        sys.path.insert(0, POLLER)
        import rs485_uhr as ru
        z = _zeit(3, 30, 7)
        for g in ("hybrid", "pro", "mic"):
            a = sw.uhr_angaben(g)
            self.assertEqual(sw.uhr_rahmen(a, 1, z), ru.uhr_rahmen(g, z), g)
            self.assertEqual(sw.entsperr_rahmen(a, 1), ru.entsperr_rahmen(g), g)
            for k in ("uhr", "entsperr", "limit_uhr", "limit_entsperr", "entsperr_wert", "felder"):
                self.assertEqual(a[k], ru.GERAETE[g][k], (g, k))

    def test_unbekannte_art(self):
        with self.assertRaises(sw.SchreibwegFehler):
            sw.uhr_angaben("fremd")
        self.assertFalse(sw.auftrag("ladestrom", {}, None)["ok"])

    def test_abweichung(self):
        jetzt = _zeit(10, 0, 0)
        self.assertEqual(sw.hybrid_abweichung_s([20, 59, 9, 18, 12, 26], jetzt), -40.0)
        self.assertIsNone(sw.hybrid_abweichung_s([0, 0, 0, 0, 0, 0], jetzt))
        self.assertIsNone(sw.hybrid_abweichung_s(None, jetzt))


class SchreibBus:
    """Scheinbus: Uhr des Hybrid mit einstellbarer Abweichung, zeichnet geschriebene Rahmen auf, Ausnahme beim ersten Uhr-Telegramm auf Wunsch."""

    def __init__(self, abweichung_s=0.0, entsperren_noetig=False, oserror=False):
        self.abw, self.geschrieben, self.entsperren_noetig, self.oserror = abweichung_s, [], entsperren_noetig, oserror
        self.entsperrt = False

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        if (fc, start) == (3, 0x0085):
            t = datetime.datetime.now() + datetime.timedelta(seconds=self.abw)
            return [t.second, t.minute, t.hour, t.day, t.month, t.year % 100]
        return [0] * anzahl

    def schreiben_fc6(self, adresse, rahmen, timeout=1.0):
        assert rahmen[1] == 6
        self.entsperrt = True
        self.geschrieben.append(("fc6", bytes(rahmen)))

    def schreiben(self, adresse, rahmen, timeout=1.0):
        if self.oserror:
            raise OSError("Eingabe-/Ausgabefehler")
        assert rahmen[1] == 0x10, "FC6 gehört nicht in schreiben()"
        if self.entsperren_noetig and not self.entsperrt:
            raise BusFehler("Ausnahme 2", ausnahme=True)
        self.geschrieben.append(("fc16", bytes(rahmen)))
        if rahmen[1] == 0x10:
            self.abw = 0.4                                                       # das Gerät steht jetzt fast richtig


@unittest.skipUnless(HAT_PROFILE, "Profile nicht vorhanden")
class UhrAlsAuftrag(unittest.TestCase):
    def _bauen(self, bus, art="hybrid", schreiben=True, treiber="solax", geraete=None):
        self.lauf, self.out, self.daten = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
        g = {"name": art, "adresse": 1, "profil": os.path.join(PROFILE, {"hybrid": "solax-x3-hybrid-g4", "pro": "solax-x3-hyb-g4-pro", "mic": "solax-x3-mic-g2"}[art] + ".toml")}
        if treiber:
            g["treiber"] = treiber
        d = {"transport": "rs485", "port": "/dev/null", "baud": 19200, "geraet": geraete or [g], "out": self.out, "lauf": self.lauf, "daten": self.daten, "schreiben": schreiben}
        self.kom = km.Kommunikator(km.konfig_aus_dict(d), bus, schlaf=lambda s: None)
        for u in ("auftraege", "antworten", "schreiben"):
            os.makedirs(os.path.join(self.lauf, u), exist_ok=True)
        return self.kom

    def _auftrag(self, kennung, ordner="schreiben", **a):
        a.setdefault("geraet", "hybrid")
        a.setdefault("art", "uhr_stellen")
        pfad = os.path.join(self.lauf, ordner, kennung + ".json")
        with open(pfad, "w") as f:
            json.dump(a, f)
        return pfad

    def _antwort(self, kennung):
        with open(os.path.join(self.lauf, "antworten", kennung + ".json")) as f:
            return json.load(f)

    def test_hybrid_wird_bei_grosser_abweichung_gestellt(self):
        bus = SchreibBus(abweichung_s=-20.0)
        kom = self._bauen(bus)
        self._auftrag("u1", von="test")
        kom.auftraege_abarbeiten()
        a = self._antwort("u1")
        self.assertTrue(a["ok"], a)
        self.assertTrue(a["geschrieben"])
        self.assertLess(abs(a["abweichung_vorher_s"] + 20), 1.0)
        self.assertEqual([k for k, _ in bus.geschrieben], ["fc16"])
        r = bus.geschrieben[0][1]
        self.assertEqual((r[0], r[1], r[2:4].hex(), r[4:6].hex()), (1, 16, "0000", "0006"))
        z = struct.unpack(">6H", r[7:19])                                            # Telegramm trägt die Zeit von JETZT
        jetzt = datetime.datetime.now()
        self.assertLessEqual(abs(z[2] * 3600 + z[1] * 60 + z[0] - (jetzt.hour * 3600 + jetzt.minute * 60 + jetzt.second)), 3)
        self.assertEqual(rs485.crc16(r[:-2]).to_bytes(2, "little"), r[-2:])
        self.assertLess(abs(a["abweichung_nachher_s"]), 2)

    def test_hybrid_kleine_abweichung_nicht_noetig_ausser_erzwungen(self):
        bus = SchreibBus(abweichung_s=-2.0)
        kom = self._bauen(bus)
        self._auftrag("n1")
        kom.auftraege_abarbeiten()
        self.assertEqual(self._antwort("n1")["ergebnis"], "nicht nötig")
        self.assertEqual(bus.geschrieben, [])
        self._auftrag("n2", parameter={"erzwingen": True})
        kom.auftraege_abarbeiten()
        self.assertTrue(self._antwort("n2")["geschrieben"])
        self.assertEqual(len(bus.geschrieben), 1)

    def test_pro_wird_immer_gestellt(self):
        bus = SchreibBus()
        kom = self._bauen(bus, art="pro")
        self._auftrag("p1", geraet="pro")
        kom.auftraege_abarbeiten()
        a = self._antwort("p1")
        self.assertTrue(a["ok"] and a["geschrieben"])
        self.assertIn("gestellt", a["ergebnis"])

    def test_entsperren_genau_einmal_und_wiederholung(self):
        bus = SchreibBus(entsperren_noetig=True)
        kom = self._bauen(bus, art="pro")
        self._auftrag("e1", geraet="pro")
        kom.auftraege_abarbeiten()
        a = self._antwort("e1")
        self.assertTrue(a["ok"] and a["entsperrt"], a)
        self.assertEqual([k for k, _ in bus.geschrieben], ["fc6", "fc16"])
        self.assertEqual(bus.geschrieben[0][1].hex(), "010600001ad482f5")
        st = schreiblimit.stand(self.daten, "pro")
        self.assertIn("0x0000", str(st))

    def test_ablehnungen_ohne_senden(self):
        for bezeichnung, bus_args, bauen, ordner in (
                ("falscher Ordner", {}, {}, "auftraege"),
                ("Schreiben nicht freigegeben", {}, {"schreiben": False}, "schreiben"),
                ("kein Treiber", {}, {"treiber": None}, "schreiben")):
            bus = SchreibBus(abweichung_s=-30)
            kom = self._bauen(bus, **bauen)
            self._auftrag("x", ordner=ordner)
            kom.auftraege_abarbeiten()
            a = self._antwort("x")
            self.assertFalse(a["ok"], bezeichnung)
            self.assertEqual(bus.geschrieben, [], bezeichnung)

    def test_unbekanntes_geraet_und_unbekannter_treiber(self):
        bus = SchreibBus(abweichung_s=-30)
        kom = self._bauen(bus)
        self._auftrag("g1", geraet="gibtsnicht")
        kom.auftraege_abarbeiten()
        self.assertIn("unbekanntes Gerät", self._antwort("g1")["fehler"])
        kom = self._bauen(bus, treiber="fremd")
        self._auftrag("g2")
        kom.auftraege_abarbeiten()
        self.assertIn("keinen Schreibweg", self._antwort("g2")["fehler"])
        self.assertEqual(bus.geschrieben, [])

    def test_frist_schreibauftrag_verfaellt(self):
        bus = SchreibBus(abweichung_s=-30)
        kom = self._bauen(bus)
        p = self._auftrag("alt")
        os.utime(p, (time.time() - 60, time.time() - 60))                           # liegt 60 s, Standardfrist 30 s
        p2 = self._auftrag("lang", frist_s=100000)
        os.utime(p2, (time.time() - 300, time.time() - 300))                        # höchstens 120 s, auch wenn der Absender mehr verlangt
        kom.auftraege_abarbeiten()
        for k in ("alt", "lang"):
            self.assertIn("Frist abgelaufen", self._antwort(k)["fehler"], k)
        self.assertEqual(bus.geschrieben, [])

    def test_schreiblimit_bremst(self):
        bus = SchreibBus(abweichung_s=-30)
        kom = self._bauen(bus)
        self._auftrag("l1", parameter={"erzwingen": True})
        kom.auftraege_abarbeiten()
        self.assertTrue(self._antwort("l1")["geschrieben"])
        self._auftrag("l2", parameter={"erzwingen": True})
        kom.auftraege_abarbeiten()                                                    # zweiter Vorgang sofort danach: Mindestabstand
        a = self._antwort("l2")
        self.assertFalse(a["ok"])
        self.assertIn("Schreiblimit", a["ergebnis"])
        self.assertEqual(len(bus.geschrieben), 1)

    def test_schnittstelle_weg_antwortet_und_beendet(self):
        bus = SchreibBus(abweichung_s=-30, oserror=True)
        kom = self._bauen(bus)
        self._auftrag("o1")
        with self.assertRaises(OSError):
            kom.auftraege_abarbeiten()
        self.assertFalse(self._antwort("o1")["ok"])

    def test_auftrag_senden_waehlt_den_schreibordner(self):
        bus = SchreibBus(abweichung_s=-30)
        kom = self._bauen(bus)
        kom.schlaf = time.sleep
        t = threading.Thread(target=kom.lauf, daemon=True)
        t.start()
        try:
            a = km.auftrag_senden(self.lauf, "s1", {"geraet": "hybrid", "art": "uhr_stellen", "parameter": {}, "von": "test"}, warte_s=10)
            self.assertTrue(a["ok"], a)
        finally:
            kom.halt.set()
            t.join(3)
        self.assertTrue(os.path.isdir(os.path.join(self.lauf, "schreiben")))
        kom.status_schreiben(erzwingen=True)
        with open(os.path.join(self.lauf, "status.json")) as f:
            self.assertTrue(json.load(f)["schreiben_erlaubt"])

    def test_konfiguration_pruefungen(self):
        g = {"name": "h", "adresse": 1, "profil": os.path.join(PROFILE, "solax-x3-hybrid-g4.toml")}
        with self.assertRaises(km.KonfigFehler):
            km.konfig_aus_dict({"port": "/dev/null", "geraet": [dict(g, treiber="../x")]})
        with self.assertRaises(km.KonfigFehler):
            km.konfig_aus_dict({"port": "/dev/null", "geraet": [g], "schreiben": "ja"})
        k = km.konfig_aus_dict({"port": "/dev/null", "geraet": [g], "out": "/mnt/emmdata/data/poll"})
        self.assertFalse(k.schreiben)
        self.assertEqual(k.daten.replace("\\", "/"), "/mnt/emmdata/data")


@unittest.skipUnless(HAT_PROFILE, "Profile nicht vorhanden")
@unittest.skipUnless(hasattr(os, "openpty"), "nur Linux")
class MitPseudoTerminal(unittest.TestCase):
    def test_uhr_ueber_die_echte_bus_klasse(self):
        import pty
        import tty
        master, slave = pty.openpty()
        tty.setraw(master)
        os.set_blocking(master, False)
        stopp, gesehen = [], []
        uhr = {"abw": -25.0}

        def geraet():
            puffer = b""
            while not stopp:
                time.sleep(0.005)
                try:
                    puffer += os.read(master, 256)
                except (BlockingIOError, OSError):
                    continue
                while len(puffer) >= 8:
                    fc = puffer[1]
                    if fc == 0x10:
                        if len(puffer) < 9 or len(puffer) < 9 + puffer[6]:
                            break
                        req, puffer = puffer[:9 + puffer[6]], puffer[9 + puffer[6]:]
                        gesehen.append(("fc16", req))
                        uhr["abw"] = 0.3
                        nutz = req[:6]
                        os.write(master, nutz + rs485.crc16(nutz).to_bytes(2, "little"))
                    else:
                        req, puffer = puffer[:8], puffer[8:]
                        gesehen.append(("fc%d" % fc, req))
                        n = struct.unpack(">H", req[4:6])[0]
                        t = datetime.datetime.now() + datetime.timedelta(seconds=uhr["abw"])
                        regs = [t.second, t.minute, t.hour, t.day, t.month, t.year % 100] + [0] * 100
                        nutz = bytes([req[0], req[1], 2 * n]) + b"".join(struct.pack(">H", r) for r in regs[:n])
                        os.write(master, nutz + rs485.crc16(nutz).to_bytes(2, "little"))

        th = threading.Thread(target=geraet, daemon=True)
        th.start()
        lauf, out, daten = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
        try:
            bus = rs485.Bus(os.ttyname(slave), 19200)
            k = km.konfig_aus_dict({"port": os.ttyname(slave), "baud": 19200, "out": out, "lauf": lauf, "daten": daten, "schreiben": True,
                                    "geraet": [{"name": "hybrid", "adresse": 1, "treiber": "solax", "pause_s": 0.1,
                                                "profil": os.path.join(PROFILE, "solax-x3-hybrid-g4.toml")}]})
            kom = km.Kommunikator(k, bus)
            t = threading.Thread(target=kom.lauf, daemon=True)
            t.start()
            a = km.auftrag_senden(lauf, "pty1", {"geraet": "hybrid", "art": "uhr_stellen", "parameter": {}, "von": "test"}, warte_s=30)
            kom.halt.set()
            t.join(5)
        finally:
            stopp.append(1)
            th.join(2)
        self.assertTrue(a["ok"] and a["geschrieben"], a)
        self.assertLess(abs(a["abweichung_vorher_s"] + 25), 3)
        self.assertLess(abs(a["abweichung_nachher_s"]), 3)
        schreib = [r for k_, r in gesehen if k_ == "fc16"]
        self.assertEqual(len(schreib), 1)
        self.assertEqual(rs485.crc16(schreib[0][:-2]).to_bytes(2, "little"), schreib[0][-2:])


@unittest.skipUnless(hasattr(os, "openpty"), "nur Linux")
class Fc6Transport(unittest.TestCase):
    """`Bus.schreiben_fc6` mit Pseudo-Terminal: Antwort ohne Echo, mit Echo des Adapters, Ausnahme, falscher Rahmen."""

    def _lauf(self, verhalten):
        import pty
        import tty
        master, slave = pty.openpty()
        tty.setraw(master)
        os.set_blocking(master, False)
        stopp = []

        def geraet():
            puffer = b""
            while not stopp:
                time.sleep(0.005)
                try:
                    puffer += os.read(master, 256)
                except (BlockingIOError, OSError):
                    continue
                if len(puffer) >= 8:
                    req, puffer = puffer[:8], puffer[8:]
                    if verhalten == "echo":
                        os.write(master, req)                                    # Adapter-Echo
                    if verhalten == "ausnahme":
                        nutz = bytes([req[0], req[1] | 0x80, 2])
                        os.write(master, nutz + rs485.crc16(nutz).to_bytes(2, "little"))
                    elif verhalten != "stumm":
                        os.write(master, req)                                    # Antwort = Wiederholung des Befehls

        th = threading.Thread(target=geraet, daemon=True)
        th.start()
        bus = rs485.Bus(os.ttyname(slave), 19200)
        try:
            return bus, stopp, th
        except Exception:
            raise

    def _versuch(self, verhalten):
        bus, stopp, th = self._lauf(verhalten)
        rahmen = sw.entsperr_rahmen(sw.uhr_angaben("hybrid"), 1)
        try:
            return bus.schreiben_fc6(1, rahmen, timeout=0.6)
        finally:
            stopp.append(1)
            th.join(2)
            bus.schliessen()

    def test_antwort_ohne_echo(self):
        self.assertIsNone(self._versuch("ohne_echo"))

    def test_antwort_mit_echo(self):
        self.assertIsNone(self._versuch("echo"))

    def test_nur_ein_echo_ohne_antwort_gilt_trotzdem_als_antwort_aber_stumm_nicht(self):
        with self.assertRaises(BusFehler) as c:
            self._versuch("stumm")
        self.assertIn("keine Antwort", str(c.exception))

    def test_ausnahme(self):
        with self.assertRaises(BusFehler) as c:
            self._versuch("ausnahme")
        self.assertTrue(c.exception.ausnahme)

    def test_falscher_rahmen(self):
        bus = rs485.Bus(fd=0)
        for r in (b"\x01\x10\x00\x00\x00\x01\x02\x00\x00\x00\x00", b"\x01\x06\x00\x00\x1a\xd4\x00\x00", b"\x02\x06\x00\x00\x1a\xd4\x00\x00"):
            with self.assertRaises(ValueError):
                bus.schreiben_fc6(1, r)


if __name__ == "__main__":
    unittest.main()
