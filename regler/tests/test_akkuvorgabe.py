"""Akkuleistung direkt am Hybrid (`regel` mit `akku_w`, VPP-Modus 4): Telegramme, Grenzen, Freigabe. Nur mit Scheinbus."""
import os
import struct
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.hersteller.solax import schreibweg as sw               # noqa: E402
from emm.hersteller.solax import telegramme                     # noqa: E402
from emm.transport.rs485 import BusFehler                       # noqa: E402


class Geraet:
    """Scheinbus: Ladestand, Min SOC, Protokollfassung und der VPP-Modus, wie ihn das Gerät zurücklesen lässt."""

    def __init__(self, soc=70, min_soc=25, fassung=100, stumm=(), nenn=8000, volt=4750, bms=(182, 300), strom=(300, 300), pv=(0, 0)):
        self.nenn, self.volt, self.bms, self.strom = nenn, volt, list(bms), list(strom)
        self.pv, self.watt = list(pv), None
        self.soc, self.min_soc, self.fassung, self.stumm, self.modus, self.gesendet = soc, min_soc, fassung, stumm, 0, []

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        if start in self.stumm:
            raise BusFehler("keine Antwort")
        return {(3, 0x0082): [self.fassung], (4, 0x0014): [self.volt, 0, 0, 0, 0, 0, 0, 0, self.soc],
                (4, 0x000A): self.pv, (4, 0x0024): self.bms, (3, 0x0090): self.strom, (3, 0x00BA): [self.nenn], (3, 0x0093): [self.min_soc << 8, 90], (3, 0x01A0): [self.modus]}[(fc, start)]

    def schreiben(self, adresse, rahmen, timeout=1.0):
        start = struct.unpack(">H", rahmen[2:4])[0]
        self.gesendet.append(start)
        if start == 0x00A0:
            self.modus = struct.unpack(">H", rahmen[7:9])[0]
            if self.modus == 4:
                lo, hi = struct.unpack(">HH", rahmen[9:13])
                self.watt = -struct.unpack(">i", struct.pack(">HH", hi, lo))[0]           # wieder wie im Kern: positiv = laden


class Akkuvorgabe(unittest.TestCase):
    def setUp(self):
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        sw.schreiblimit._dauer.clear()

    def auftrag(self, bus, parameter, art="hybrid", wiederholung=False):
        k = types.SimpleNamespace(bus=bus, adresse=1, art=art, daten=self.ordner.name, von="test", jetzt=lambda: 0.0, schlaf=lambda s: None, wiederholung=wiederholung)
        return sw.auftrag("regel", parameter, k)

    def test_goldwerte_vom_geraet(self):
        """Genau diese Telegramme wurden am 2026-12-23 am Hybrid gesendet und bestätigt."""
        self.assertEqual(telegramme.hybrid_akku_telegramm(1, 500).hex(), "011000a000050a0004fe0cffff001400a09137")
        self.assertEqual(telegramme.hybrid_akku_telegramm(1, -500).hex(), "011000a000050a000401f40000001400a0a7e7")
        self.assertEqual(telegramme.hybrid_akku_aus(1).hex(), "011000a00001020000bef0")

    def test_halten_und_freigeben(self):
        bus = Geraet()
        e = self.auftrag(bus, {"akku_w": -500})
        self.assertEqual((e["ok"], e["halten_s"], bus.modus), (True, sw.HALTEN_S, 4))
        self.assertTrue(self.auftrag(bus, {"akku_w": -500}, wiederholung=True)["ok"])
        self.assertTrue(self.auftrag(bus, {"frei": True})["ok"])
        self.assertEqual(bus.modus, 0)
        self.assertEqual(bus.gesendet, [0x00A0, 0x00A0, 0x00A0, 0x007C, 0x007C, 0x007C])

    def test_freigeben_ohne_akkuvorgabe_wie_bisher(self):
        for bus in (Geraet(), Geraet(stumm=(0x01A0,))):
            self.assertTrue(self.auftrag(bus, {"frei": True})["ok"])
            self.assertEqual(bus.gesendet, [0x007C] * 3)

    def test_neue_ac_vorgabe_beendet_die_akkuvorgabe(self):
        bus = Geraet()
        self.auftrag(bus, {"akku_w": 500})
        self.assertTrue(self.auftrag(bus, {"wert": -300})["ok"])
        self.assertEqual(bus.gesendet, [0x00A0, 0x00A0, 0x007C])

    def test_untergrenze_beim_entladen(self):
        for bus, grenze in ((Geraet(soc=25), 0), (Geraet(soc=40), 40), (Geraet(stumm=(0x0014,)), 0), (Geraet(stumm=(0x0093,)), 0)):
            e = self.auftrag(bus, {"akku_w": -500, "soc_min": grenze})
            self.assertFalse(e["ok"], e)
            self.assertEqual(bus.gesendet, [])
        bus = Geraet(soc=26)
        self.assertTrue(self.auftrag(bus, {"akku_w": -500})["ok"])
        bus.soc = 25                                                    # beim Halten unter die Grenze gefallen
        self.assertFalse(self.auftrag(bus, {"akku_w": -500}, wiederholung=True)["ok"])
        self.assertTrue(self.auftrag(Geraet(soc=25), {"akku_w": 500})["ok"])     # laden bleibt erlaubt

    def test_grenzen_aus_geraet_und_batterie(self):
        faelle = [({}, 20000, 8000), ({}, -20000, -8000), ({"nenn": 15000}, 20000, 8645), ({"nenn": 15000}, -20000, -14250),
                  ({"bms": (50, 300)}, 8000, 2375), ({"strom": (300, 100)}, -8000, -4750), ({"bms": (0, 300)}, 3000, 0), ({}, 500, 500),
                  ({"pv": (3000, 2000)}, -8000, -3000), ({"pv": (3000, 2000)}, 8000, 8000), ({"pv": (5000, 4000)}, -2000, 0)]
        for geraet, wunsch, soll in faelle:
            bus = Geraet(**geraet)
            e = self.auftrag(bus, {"akku_w": wunsch})
            self.assertEqual((e["ok"], e["wert"], bus.watt), (True, soll, soll), (geraet, wunsch))
        bus = Geraet()
        self.auftrag(bus, {"akku_w": 8000})
        bus.bms = [50, 300]                                             # Akku fast voll: das BMS nimmt zurück, die Erneuerung folgt
        self.assertEqual(self.auftrag(bus, {"akku_w": 8000}, wiederholung=True)["wert"], 2375)

    def test_ohne_grenzwerte_wird_nichts_gesendet_halten_geht_trotzdem(self):
        for stumm in (0x00BA, 0x0024, 0x0090, 0x0014, 0x000A):
            bus = Geraet(stumm=(stumm,))
            self.assertFalse(self.auftrag(bus, {"akku_w": 500})["ok"], hex(stumm))
            self.assertEqual(bus.gesendet, [])
            self.assertTrue(self.auftrag(bus, {"akku_w": 0})["ok"])

    def test_abgelehnt_ohne_zu_senden(self):
        faelle = [({"akku_w": 100, "soc_min": -1}, {}), ({"akku_w": 1.5}, {}), ({"akku_w": True}, {}), ({"akku_w": 100, "wert": 100}, {}),
                  ({"akku_w": 100, "soc_min": 101}, {}), ({"akku_w": 100}, {"fassung": 7}), ({"akku_w": 100}, {"stumm": (0x0082,)})]
        for parameter, geraet in faelle:
            bus = Geraet(**geraet)
            self.assertFalse(self.auftrag(bus, parameter)["ok"], parameter)
            self.assertEqual(bus.gesendet, [], parameter)
        for art in ("pro", "mic"):
            bus = Geraet()
            self.assertFalse(self.auftrag(bus, {"akku_w": 100}, art=art)["ok"])
            self.assertEqual(bus.gesendet, [])


if __name__ == "__main__":
    unittest.main()
