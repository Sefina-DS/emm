"""Ein Gerät ohne eigenen Rückfall darf nach Leitungsausfall oder Absturz nicht begrenzt bleiben. Attrappen, nichts wird gesendet."""
import json
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

from emm.betrieb import kommunikator as komm
from emm.hersteller.solax import schreibweg
from emm.kern import verbindungen
from emm.migration import m0004_mic_ausfallschutz as m0004


class Rueckfall(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.t, self.gesendet, self.leitung = [1000.0], [], [True]

    def dienst(self, art="mic", schreiben=True):
        g = types.SimpleNamespace(name=art, art=art, treiber="solax", adresse=1)
        k = types.SimpleNamespace(geraete=[g], daten=self.d, schreiben=schreiben, lauf=None, beobachten=False)
        d = komm.Kommunikator(k, None, jetzt=lambda: self.t[0], schlaf=lambda s: None)

        def aufruf(g, art_, parameter, von, wiederholung=False):
            self.gesendet.append(parameter)
            if not self.leitung[0]:
                return {"ok": False, "fehler": "keine Antwort"}
            return {"ok": True, "halten_s": 2.5} if "wert" in parameter else {"ok": True}
        d._treiber_aufruf = aufruf
        return d, g

    def begrenzen(self, d, g):
        d._schreibauftrag("x", {"art": "regel", "parameter": {"wert": 20}, "von": "regler"}, g, "schreiben")

    def merker(self, name="mic"):
        return os.path.exists(os.path.join(self.d, "bericht", "offene_vorgabe_%s.json" % name))

    def test_nur_der_mic_braucht_es(self):
        self.assertEqual([schreibweg.bleibt_begrenzt(a) for a in ("mic", "pro", "hybrid")], [True, False, False])
        d, g = self.dienst("pro")
        self.begrenzen(d, g)
        self.assertFalse(self.merker("pro"))

    def test_leitung_weg_wird_nachgeholt(self):
        d, g = self.dienst()
        self.begrenzen(d, g)
        self.assertTrue(self.merker())
        self.leitung[0] = False
        for _ in range(8):                      # Halten scheitert dreimal, die Freigabe auch
            self.t[0] += 3
            d.auftraege_abarbeiten()
        self.assertEqual((d.halten, self.merker()), ({}, True))
        self.leitung[0] = True
        self.t[0] += 31
        d.auftraege_abarbeiten()
        self.assertEqual((self.gesendet[-1], self.merker()), ({"frei": True}, False))

    def test_nach_neustart_wird_freigegeben(self):
        d, g = self.dienst()
        self.begrenzen(d, g)
        neu, _ = self.dienst()                  # Halten lag nur im Speicher
        self.gesendet.clear()
        neu.auftraege_abarbeiten()
        neu.auftraege_abarbeiten()
        self.assertEqual((self.gesendet, self.merker()), ([{"frei": True}], False))

    def test_ohne_freigabe_wird_nichts_gesendet_und_sie_bleibt_beantragt(self):
        d, g = self.dienst()
        self.begrenzen(d, g)
        neu, _ = self.dienst(schreiben=False)
        self.gesendet.clear()
        neu.auftraege_abarbeiten()
        self.assertEqual(self.gesendet, [])
        self.assertIn("mic", verbindungen.regler_auswahl(self.d))


class Bus:
    """MIC-Attrappe: zwei Leseregister 0x037B/0x037C, FC6 auf 0x1808/0x1809, beim ersten Mal gesperrt."""

    def __init__(self, gesperrt=True):
        self.stand, self.gesperrt, self.gesendet = [0, 0], gesperrt, []

    def lesen(self, adresse, fc, start, anzahl, timeout=1.0):
        assert (fc, start, anzahl) == (3, 0x037B, 2)
        return list(self.stand)

    def schreiben_fc6(self, adresse, rahmen, timeout=1.0):
        register, wert = int.from_bytes(rahmen[2:4], "big"), int.from_bytes(rahmen[4:6], "big")
        if register == 0x0600:
            self.gesperrt = False
            return
        if self.gesperrt:
            raise schreibweg.BusFehler("Ausnahme", ausnahme=True)
        self.gesendet.append((register, wert))
        self.stand[register - 0x1808] = wert


class Ausfallschutz(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def k(self, bus, art="mic"):
        return types.SimpleNamespace(bus=bus, adresse=1, art=art, daten=self.d, von="test", schlaf=lambda s: None)

    def test_lesen_sendet_nichts_und_nur_der_mic_hat_ihn(self):
        bus = Bus()
        self.assertEqual(schreibweg.schutz({}, self.k(bus))["an"], False)
        self.assertEqual(bus.gesendet, [])
        self.assertIsNone(schreibweg.ausfallschutz("zaehler"))

    def test_ein_entsperrt_einmal_und_aus_in_umgekehrter_folge(self):
        bus = Bus()
        erg = schreibweg.schutz({"an": True}, self.k(bus))
        self.assertEqual((erg["ok"], erg["an"], bus.gesendet), (True, True, [(0x1809, 1), (0x1808, 1)]))
        bus.gesendet.clear()
        with mock.patch("emm.kern.schreiblimit.time.time", return_value=4_000_000_000.0):   # Mindestabstand je Register
            erg = schreibweg.schutz({"an": False}, self.k(bus))
        self.assertEqual((erg["an"], bus.gesendet), (False, [(0x1808, 0), (0x1809, 0)]))

    def test_hybrid_und_pro_stellen_die_rs485_funktion(self):
        for art in ("hybrid", "pro"):
            bus, stand = Bus(gesperrt=False), [0]
            bus.lesen = lambda adr, fc, start, n, timeout=1.0: list(stand) if (fc, start, n) == (3, 0x013E, 1) else self.fail()
            def schreiben(adr, rahmen, timeout=1.0):
                self.assertEqual(int.from_bytes(rahmen[2:4], "big"), 0x008F)
                stand[0] = int.from_bytes(rahmen[4:6], "big")
            bus.schreiben_fc6 = schreiben
            erg = schreibweg.schutz({"an": True}, self.k(bus, art))
            self.assertEqual((erg["ok"], erg["an"], stand), (True, True, [2]), erg)
            stand[0] = 1                        # die Schnittstelle bedient eine Ladestation: nicht anfassen
            self.assertFalse(schreibweg.schutz({"an": True}, self.k(bus, art))["ok"])
            self.assertEqual(stand, [1])

    def test_nicht_uebernommen_ist_ein_fehler(self):
        bus = Bus(gesperrt=False)
        bus.schreiben_fc6 = lambda *a, **k: None
        self.assertFalse(schreibweg.schutz({"an": True}, self.k(bus))["ok"])

    def test_migration_ergaenzt_nur_die_zwei(self):
        os.makedirs(os.path.join(self.d, "konfig"))
        pfad = os.path.join(self.d, "konfig", "schreiblimit_mic.json")
        with open(pfad, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "geraet": "mic", "register": [{"adresse": "0x1800", "art": "dauer", "erlaubt": True, "max_pro_minute": 40}]}, f)
        self.assertTrue(m0004.schritt("x", self.d, ausgabe=lambda t: None))
        self.assertFalse(m0004.schritt("x", self.d, ausgabe=lambda t: None))
        with open(pfad, encoding="utf-8") as f:
            self.assertEqual([r["adresse"] for r in json.load(f)["register"]], ["0x1800", "0x1808", "0x1809"])


if __name__ == "__main__":
    unittest.main()
