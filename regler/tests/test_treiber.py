"""Tests der RS485-Treiber ohne echten Bus: feste Telegramme (Goldwerte aus den Versuchen vom 2026-11-29), Wertebereiche, Verhalten der Treiber
mit einem Schein-Bus, Zusammenspiel mit dem Regler. Auf dem Pi zusätzlich ein Test der echten Bus-Klasse mit einem simulierten Gerät (Pseudo-Terminal)."""
import dataclasses
import os
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import konfig                    # noqa: E402
from emm.hersteller.solax import telegramme, treiber
from emm.transport import rs485 as rs485bus
from emm.kern.geraete import Rolle                              # noqa: E402
from emm.kern.regler import Regler                              # noqa: E402
from emm.transport.rs485 import BusFehler                            # noqa: E402

# Goldwerte: genau diese Rahmen wurden an der Anlage gesendet und vom Gerät bestätigt (Ausgabe der Werkzeuge vom 2026-11-29)
GOLD = {
    ("hybrid", 800): "0110007c000d1a000100010320000000000000000a0000000000000000000000059826",
    ("hybrid", -800): "0110007c000d1a00010001fce0ffff00000000000a0000000000000000000000052d3a",
    ("hybrid", 0): "0110007c000d1a000100010000000000000000000a000000000000000000000005cc51",
    ("pro", -600): "0110007c000d1a00010001fda8ffff00000000000a0000000000000000000000053a7a",
    ("pro", -300): "0110007c000d1a00010001fed4ffff00000000000a000000000000000000000005fe94",
    ("pro", 0): "0110007c000d1a000100010000000000000000000a000000000000000000000005cc51",
    ("pro", 30): "0110007c000d1a00010001001e000000000000000a00000000000000000000000531ee",
}
GOLD_AUS = "0110007c000d1a000000010000000000000000000a00000000000000000000000598a8"
GOLD_MIC = {0: "011018000002040000000059af", 2: "01101800000204000007d05a03", 4: "0110180000020400000fa05c27", 100: "01101800000204000186a06a77"}


class SchreinBus:
    """Scheinbus: zeichnet geschriebene Rahmen auf, liefert Register aus einer Tabelle, Fehler lassen sich vorgeben."""

    def __init__(self, regs=None):
        self.regs = regs or {}
        self.geschrieben = []
        self.fehler = []                 # Liste von Ausnahmen für die nächsten Schreibversuche (None = ok)

    def schreiben(self, adresse, rahmen, timeout=1.0):
        self.geschrieben.append(rahmen)
        if self.fehler:
            f = self.fehler.pop(0)
            if f is not None:
                raise f

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        out = []
        for i in range(anzahl):
            k = (fc, start + i)
            if k not in self.regs:
                if i == 0:
                    raise BusFehler("keine Antwort")
                out.append(0)
            else:
                out.append(self.regs[k])
        return out


class Telegramme(unittest.TestCase):
    def test_goldwerte(self):
        for (art, p), hexa in GOLD.items():
            f = telegramme.hybrid_telegramm if art == "hybrid" else telegramme.pro_telegramm
            self.assertEqual(f(1, p).hex(), hexa, "%s %d" % (art, p))
        self.assertEqual(telegramme.hybrid_telegramm(1, 0, an=False).hex(), GOLD_AUS)
        self.assertEqual(telegramme.pro_telegramm(1, 0, an=False).hex(), GOLD_AUS)
        for pct, hexa in GOLD_MIC.items():
            self.assertEqual(telegramme.mic_telegramm(1, pct).hex(), hexa, "MIC %d" % pct)

    def test_wertebereiche(self):
        for f, p in ((telegramme.hybrid_telegramm, 2001), (telegramme.hybrid_telegramm, -2001), (telegramme.pro_telegramm, -5001), (telegramme.pro_telegramm, 1),
                     (telegramme.pro_telegramm, 100), (telegramme.mic_telegramm, 101), (telegramme.mic_telegramm, -1)):
            with self.assertRaises(ValueError, msg=str(p)):
                f(1, p)

    def test_nur_lesen_mit_fc3_und_fc4(self):
        bus = rs485bus.Bus(fd=0)
        with self.assertRaises(ValueError):
            bus.lesen(1, 6, 0x0024, 1)
        with self.assertRaises(ValueError):
            bus.schreiben(1, b"\x01\x06\x00\x24\x00\x00\xc9\xc1")        # FC6 wird nicht angeboten

    def test_vergleich_mit_den_werkzeugen_falls_vorhanden(self):
        poller = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "poller")
        if not os.path.exists(os.path.join(poller, "rs485_pro_regeln.py")):
            self.skipTest("Werkzeugordner nicht vorhanden")
        sys.path.insert(0, poller)
        try:
            import rs485_pro_regeln as P, rs485_hybrid_regeln as H, rs485_mic_regeln as M
        except ImportError:                                               # z. B. kein termios unter Windows
            self.skipTest("Werkzeuge nicht importierbar")
        for p in (-5000, -1234, -1, 0, 30):
            self.assertEqual(telegramme.pro_telegramm(1, p), P.telegramm(1, p))
        for p in (-2000, -77, 0, 1, 2000):
            self.assertEqual(telegramme.hybrid_telegramm(1, p), H.telegramm(1, p))
        for pct in (0, 0.1, 12.5, 100):
            self.assertEqual(telegramme.mic_telegramm(1, pct), M.telegramm(1, pct))


def bauen(art, bus=None, **kw):
    cfg = konfig.standard_konfig()
    k = cfg.geraet(art)
    klasse = {"hybrid": treiber.HybridRs485, "pro": treiber.ProRs485, "mic": treiber.MicRs485}[art]
    bus = bus or SchreinBus()
    return klasse(k, bus), bus


class TreiberVerhalten(unittest.TestCase):
    def setUp(self):
        self._schlaf = time.sleep
        time.sleep = lambda s: None                      # Wartezeiten der Wiederholung überspringen
        self.addCleanup(lambda: setattr(time, "sleep", self._schlaf))

    def rahmen(self, bus):
        return [r.hex() for r in bus.geschrieben]

    def test_hybrid_als_folger_haelt_0_w_und_gibt_als_hauptregler_frei(self):
        g, bus = bauen("hybrid")
        g.rolle_setzen(Rolle.FOLGER, 0)
        self.assertEqual(self.rahmen(bus), [GOLD[("hybrid", 0)]])
        g.halten_schritt(2.5)
        g.halten_schritt(5.0)
        self.assertEqual(len(bus.geschrieben), 3)         # sofort plus zwei Auffrischungen
        bus.geschrieben.clear()
        g.rolle_setzen(Rolle.HAUPT, 10)
        self.assertEqual(self.rahmen(bus), [GOLD_AUS, GOLD_AUS])
        bus.geschrieben.clear()
        g.halten_schritt(12.5)
        self.assertEqual(bus.geschrieben, [])             # Hauptregler: nichts mehr senden

    def test_pro_als_folger_frei_und_notzustand_0_w(self):
        g, bus = bauen("pro")
        g.rolle_setzen(Rolle.FOLGER, 0)
        self.assertEqual(self.rahmen(bus), [GOLD_AUS])    # frei = aus
        g.halten_schritt(2.5)
        self.assertEqual(len(bus.geschrieben), 1)         # nichts zu halten
        g.herunterfahren(5)
        self.assertEqual(bus.geschrieben[-1].hex(), GOLD[("pro", 0)])
        g.halten_schritt(7.5)
        self.assertEqual(bus.geschrieben[-1].hex(), GOLD[("pro", 0)])
        g.vorgabe_setzen(-600, 10)
        self.assertEqual(bus.geschrieben[-1].hex(), GOLD[("pro", -600)])

    def test_mic_folger_herunter_und_freigabe(self):
        g, bus = bauen("mic")
        g.rolle_setzen(Rolle.FOLGER, 0)
        self.assertEqual(self.rahmen(bus), [GOLD_MIC[100]])
        g.herunterfahren(5)
        self.assertEqual(bus.geschrieben[-1].hex(), GOLD_MIC[0])
        bus.geschrieben.clear()
        g.freigeben(10)
        self.assertEqual(self.rahmen(bus), [GOLD_MIC[100]] * 3)
        with self.assertRaises(ValueError):
            g.rolle_setzen(Rolle.HAUPT, 20)                # der MIC darf nie Hauptregler sein

    def test_vorgaben_nur_an_folger_und_im_bereich(self):
        g, bus = bauen("pro")
        with self.assertRaises(RuntimeError):
            g.vorgabe_setzen(-100, 0)                      # noch keine Rolle
        g.rolle_setzen(Rolle.HAUPT, 0)
        with self.assertRaises(RuntimeError):
            g.vorgabe_setzen(-100, 1)
        with self.assertRaises(RuntimeError):
            g.herunterfahren(2)
        g.rolle_setzen(Rolle.FOLGER, 3)
        n = len(bus.geschrieben)
        with self.assertRaises(ValueError):
            g.vorgabe_setzen(-9000, 4)
        self.assertEqual(len(bus.geschrieben), n, "bei ungültigem Wert wird nichts gesendet")
        self.assertIsNone(g.ziel if g.ziel is not None and g.ziel == -9000 else None)

    def test_fehlende_antwort_eine_wiederholung_dann_fehlerserie(self):
        g, bus = bauen("pro")
        g.rolle_setzen(Rolle.FOLGER, 0)
        g.herunterfahren(1)
        bus.fehler = [BusFehler("keine Antwort"), None]    # erster Versuch ohne Antwort, Wiederholung ok
        g.halten_schritt(3)
        self.assertEqual(g.fehlserie, 0)
        bus.fehler = [BusFehler("keine Antwort")] * 2
        g.halten_schritt(5.5)
        self.assertEqual(g.fehlserie, 1)
        self.assertTrue(g.kommunikation_ok)
        for t in (8, 10.5):
            bus.fehler = [BusFehler("keine Antwort")] * 2
            g.halten_schritt(t)
        self.assertFalse(g.kommunikation_ok)

    def test_ausnahme_des_geraets_keine_wiederholung(self):
        g, bus = bauen("hybrid")
        g.rolle_setzen(Rolle.FOLGER, 0)
        n = len(bus.geschrieben)
        bus.fehler = [BusFehler("Ausnahme 2", ausnahme=True)]
        g.halten_schritt(2.5)
        self.assertEqual(len(bus.geschrieben), n + 1)
        self.assertEqual(g.fehlserie, 1)

    def test_stoppen_gibt_alle_frei(self):
        for art, soll in (("mic", [GOLD_MIC[100]] * 3), ("pro", [GOLD_AUS] * 3), ("hybrid", [GOLD_AUS] * 3)):
            g, bus = bauen(art)
            g.rolle_setzen(Rolle.FOLGER, 0)
            g.herunterfahren(1)
            bus.geschrieben.clear()
            g.stoppen()
            self.assertEqual(self.rahmen(bus), soll, art)
            self.assertIsNone(g.ziel)

    def test_messen_hybrid_mit_akku_und_netz_pro_ohne_beides(self):
        regs = {}
        for i, v in enumerate([2200, 0, 65400, 3500, 3400, 9, 9, 5000, 0, 2, 400, 300]):
            regs[(4, i)] = v
        for i, v in enumerate([4845, 0, 0, 1, 0, 0, 0, 0, 87]):
            regs[(4, 0x14 + i)] = v
        for i, v in enumerate([2176, 2242, 2176, 2110]):
            regs[(4, 0xC9 + i)] = v
        for i, v in enumerate([5, 0, 3, 0, 65530, 65535]):
            regs[(4, 0x82 + i)] = v
        regs[(3, 0xBA)] = 8000
        for i in range(6):
            regs[(4, 0x40 + i)] = 0
        g, _ = bauen("hybrid", SchreinBus(regs))
        m = g.messen(0)
        self.assertTrue(m.erreichbar and m.gesund() and m.akku_vorhanden and m.netzmessung_vorhanden)
        self.assertEqual((m.soc, m.ac_w, m.nennleistung_w, m.netz_w), (87.0, -136.0, 8000.0, 2.0))
        leer = {(4, i): 0 for i in range(12)}
        leer.update({(4, 0x14 + i): 0 for i in range(9)})
        leer.update({(4, 0xC9 + i): 0 for i in range(4)})
        leer.update({(4, 0x82 + i): 0 for i in range(6)})
        leer.update({(4, 0x40 + i): 0 for i in range(6)})
        leer[(4, 9)] = 2
        p, _ = bauen("pro", SchreinBus(leer))
        m2 = p.messen(0)
        self.assertTrue(m2.erreichbar and not m2.akku_vorhanden and not m2.netzmessung_vorhanden)

    def test_messen_nicht_erreichbar(self):
        g, _ = bauen("hybrid", SchreinBus({}))
        self.assertFalse(g.messen(0).erreichbar)


class MitRegler(unittest.TestCase):
    def setUp(self):
        self._schlaf = time.sleep
        time.sleep = lambda s: None
        self.addCleanup(lambda: setattr(time, "sleep", self._schlaf))

    def _regs_hybrid(self, akku=True):
        regs = {(4, 0x40 + i): 0 for i in range(6)}
        for i in range(12):
            regs[(4, i)] = 0
        regs[(4, 9)] = 2
        for i in range(9):
            regs[(4, 0x14 + i)] = 0
        if akku:
            regs[(4, 0x14)], regs[(4, 0x17)], regs[(4, 0x1C)] = 4845, 1, 87
        for i, v in enumerate([2176, 2242, 2176, 2110]):
            regs[(4, 0xC9 + i)] = v
        for i in range(6):
            regs[(4, 0x82 + i)] = 0
        return regs

    def _regler(self, akku=True):
        cfg = konfig.standard_konfig()
        busse = {"hybrid": SchreinBus(self._regs_hybrid(akku)), "pro": SchreinBus(self._regs_hybrid(False)), "mic": SchreinBus({(4, 0x040E): 500})}
        # der PRO hat weder Akku noch Netzmessung
        for k in list(busse["pro"].regs):
            if 0xC9 <= k[1] <= 0xCC:
                busse["pro"].regs[k] = 0
        g = treiber.erzeuge(cfg, busse)
        return cfg, g, busse, Regler(cfg, g, melder=lambda t: None)

    def test_normalbetrieb_hybrid_hauptregler_pro_frei_mic_100(self):
        cfg, g, busse, r = self._regler()
        t = 0.0
        while t <= 100:
            r.takt(t)
            t += 10
        self.assertEqual(r.manager.haupt, "hybrid")
        self.assertEqual(g["hybrid"].rolle, Rolle.HAUPT)
        self.assertEqual([x.hex() for x in busse["pro"].geschrieben], [GOLD_AUS])
        self.assertEqual([x.hex() for x in busse["mic"].geschrieben], [GOLD_MIC[100]])

    def test_notzustand_alle_fahren_herunter(self):
        cfg, g, busse, r = self._regler(akku=False)        # Hybrid ohne Akku, PRO ohne alles: kein Hauptregler
        t = 0.0
        while t <= 100:
            r.takt(t)
            t += 10
        self.assertEqual(r.manager.zustand.value, "notzustand")
        self.assertEqual(busse["pro"].geschrieben[-1].hex(), GOLD[("pro", 0)])
        self.assertEqual(busse["mic"].geschrieben[-1].hex(), GOLD_MIC[0])
        self.assertEqual(busse["hybrid"].geschrieben[-1].hex(), GOLD[("hybrid", 0)])
        n = len(busse["pro"].geschrieben)
        r.takt(110)
        self.assertGreater(len(busse["pro"].geschrieben), n, "in jedem Takt erneuert")


@unittest.skipUnless(os.name == "posix", "Pseudo-Terminal nur unter Linux")
class EchterBus(unittest.TestCase):
    def test_lesen_und_schreiben_gegen_simuliertes_geraet(self):
        import pty
        import tty
        master, slave = pty.openpty()
        tty.setraw(master)
        os.set_blocking(master, False)
        stopp = []
        rahmen_ein = []

        def geraet():
            puffer = b""
            while not stopp:
                time.sleep(0.01)
                try:
                    puffer += os.read(master, 256)
                except (BlockingIOError, OSError):
                    continue
                while len(puffer) >= 8:
                    if puffer[1] == 4:
                        req, puffer = puffer[:8], puffer[8:]
                        n = struct.unpack(">H", req[4:6])[0]
                        nutz = bytes([req[0], 4, 2 * n]) + b"".join(struct.pack(">H", 100 + i) for i in range(n))
                        os.write(master, nutz + rs485bus.crc16(nutz).to_bytes(2, "little"))
                    elif puffer[1] == 0x10 and len(puffer) >= 35:
                        req, puffer = puffer[:35], puffer[35:]
                        rahmen_ein.append(req)
                        nutz = req[:6]
                        os.write(master, nutz + rs485bus.crc16(nutz).to_bytes(2, "little"))
                    else:
                        break
        t = threading.Thread(target=geraet, daemon=True)
        t.start()
        try:
            import fcntl      # noqa: F401
            bus = rs485bus.Bus(os.ttyname(slave), 19200)
            self.assertEqual(bus.lesen(1, 4, 0x0014, 3), [100, 101, 102])
            bus.schreiben(1, telegramme.pro_telegramm(1, -600))
            time.sleep(0.2)
            self.assertEqual([r.hex() for r in rahmen_ein], [GOLD[("pro", -600)]])
            bus.schliessen()
        finally:
            stopp.append(1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
