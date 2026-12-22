"""Die Dekodierung des Hybrid über sein Geräteprofil muss dasselbe liefern wie die feste Dekodierung; ohne Profil muss alles weiter gehen."""
import gzip
import json
import os
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))
from emm.hersteller.solax import rs485quellen as rq                       # noqa: E402
from emm.kern import wiedergabe as wg                         # noqa: E402

AUFZ = os.environ.get("HYBRID_AUFZEICHNUNG", os.path.join(HIER, "..", "..", "..", "sicherung_pi", "poll", "hybrid_2026-12-05.jsonl.gz"))
NENN = 8000.0


def _runde(**kw):
    b0 = [0] * 12
    b1 = [0] * 9
    b2 = [0] * 8
    b0[2], b0[9], b0[10], b0[11] = kw.get("ac", 1500), kw.get("rm", 2), kw.get("pv1", 900), kw.get("pv2", 700)
    b1[0], b1[2], b1[3], b1[8] = kw.get("bv", 520), kw.get("bat", 65536 - 300), kw.get("bms", 1), kw.get("soc", 55)
    b2[kw.get("fehler_idx", 7)] = kw.get("fehler", 0)
    bl = {(4, 0): b0, (4, 0x14): b1, (4, 0x40): b2, (4, 0xC9): kw.get("u", [2300, 2310, 2305, 0, 0, 0, 0, 0]),
          (4, 0x82): kw.get("netz", [65474, 65535, 65396, 65535, 65449, 65535])}
    return {"t": 1.0, "bloecke": bl, "fehler": kw.get("n_fehler", 0)}


class _OhneProfil:
    def __init__(self, ordner):
        self.ordner = ordner

    def __enter__(self):
        self.alt = (list(rq._PROFIL_SUCHE), dict(rq._hybrid_zustand))
        rq._PROFIL_SUCHE[:] = self.ordner
        rq._hybrid_zustand.update({"p": None, "versucht": False})

    def __exit__(self, *a):
        rq._PROFIL_SUCHE[:] = self.alt[0]
        rq._hybrid_zustand.clear()
        rq._hybrid_zustand.update(self.alt[1])
        return False


class HybridProfil(unittest.TestCase):
    def test_profil_gefunden(self):
        rq._hybrid_zustand.update({"p": None, "versucht": False})
        self.assertIsNotNone(rq.hybrid_profil(), "Profil solax-x3-hybrid-g4.toml nicht gefunden (Suche: %s)" % rq._PROFIL_SUCHE)

    def test_profil_ist_nur_lesend(self):
        p = rq.hybrid_profil()[1]
        self.assertEqual(p["profil"]["nur_fc"], [3, 4])
        self.assertTrue(all(b["fc"] in (3, 4) for b in p["block"]))
        self.assertEqual(len(p["block"]), 40)   # 36 + die Einstellungsblöcke des Wächters (0x008B, 0x008C, 0x00A0, 0x011E, 0x016E), Profil auf dem Pi seit 2026-12-17 19:40

    def test_fallbeispiele_gleich(self):
        faelle = [dict(), dict(ac=65536 - 40), dict(bat=250), dict(bms=0), dict(bv=0), dict(soc=0), dict(fehler=3, fehler_idx=2),
                  dict(fehler=3, fehler_idx=7), dict(u=[0, 0, 0, 0, 0, 0, 0, 0]), dict(n_fehler=7), dict(rm=5, pv1=0, pv2=0)]
        for kw in faelle:
            r = _runde(**kw)
            self.assertEqual(wg._probe_zu_messung(r, NENN), wg._probe_zu_messung_fest(r, NENN), kw)

    def test_fehlende_bloecke(self):
        r = _runde()
        del r["bloecke"][(4, 0x82)]
        self.assertEqual(wg._probe_zu_messung(r, NENN), wg._probe_zu_messung_fest(r, NENN))
        del r["bloecke"][(4, 0xC9)]
        self.assertEqual(wg._probe_zu_messung(r, NENN), wg._probe_zu_messung_fest(r, NENN))
        del r["bloecke"][(4, 0x14)]
        m = wg._probe_zu_messung(r, NENN)
        self.assertFalse(m.erreichbar)

    def test_kurzer_block_faellt_zurueck(self):
        r = _runde()
        r["bloecke"][(4, 0)] = r["bloecke"][(4, 0)][:5]
        try:
            soll = wg._probe_zu_messung_fest(r, NENN)
        except IndexError:
            with self.assertRaises(IndexError):
                wg._probe_zu_messung(r, NENN)
        else:
            self.assertEqual(wg._probe_zu_messung(r, NENN), soll)

    def test_rueckfall_ohne_und_mit_kaputtem_profil(self):
        r = _runde()
        soll = wg._probe_zu_messung_fest(r, NENN)
        with _OhneProfil(["/gibt/es/nicht"]):
            self.assertEqual(wg._probe_zu_messung(r, NENN), soll)
            self.assertIsNone(rq.hybrid_profil())
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "solax-x3-hybrid-g4.toml"), "w") as f:
                f.write("[profil]\nnur_fc = [3, 4, 16]\n")
            with _OhneProfil([d]):
                self.assertEqual(wg._probe_zu_messung(r, NENN), soll)
                self.assertIsNone(rq.hybrid_profil())

    @unittest.skipUnless(os.path.exists(AUFZ), "Aufzeichnung nicht vorhanden")
    def test_ganzer_tag_gleich(self):
        n = 0
        ungleich = []

        def fertig(p):
            nonlocal n
            n += 1
            a, b = wg._probe_zu_messung(p, NENN), wg._probe_zu_messung_fest(p, NENN)
            if a != b:
                ungleich.append((p["t"], a, b))

        aktuell = None
        with gzip.open(AUFZ, "rt", encoding="utf-8", errors="replace") as f:
            for zeile in f:
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                aktuell = wg._probe_zeile(aktuell, z, fertig)
        if aktuell:
            fertig(aktuell)
        self.assertEqual(ungleich[:3], [])
        self.assertGreater(n, 5000)


if __name__ == "__main__":
    unittest.main()
