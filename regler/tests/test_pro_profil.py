"""Die Dekodierung des PRO über sein Geräteprofil muss dasselbe liefern wie die feste Dekodierung; ohne Profil muss alles weiter gehen."""
import gzip
import json
import os
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))
from emm.kern import geraeteprofil as gp                      # noqa: E402
from emm.hersteller.solax import rs485quellen as rq                       # noqa: E402
from emm.kern import wiedergabe as wg                         # noqa: E402

AUFZ = os.environ.get("PRO_AUFZEICHNUNG", os.path.join(HIER, "..", "..", "..", "sicherung_pi", "poll", "pro_2026-12-05.jsonl.gz"))


def _zeile(idx9, n=120):
    regs = [0] * n
    regs[9] = idx9
    return {"fc": 4, "addr": 0xF01F, "n": n, "regs": regs}


class _OhneProfil:
    def __init__(self, ordner):
        self.ordner = ordner

    def __enter__(self):
        self.alt = (list(rq._PROFIL_SUCHE), dict(rq._pro_zustand))
        rq._PROFIL_SUCHE[:] = self.ordner
        rq._pro_zustand.update({"p": None, "versucht": False})

    def __exit__(self, *a):
        rq._PROFIL_SUCHE[:] = self.alt[0]
        rq._pro_zustand.clear()
        rq._pro_zustand.update(self.alt[1])
        return False


class ProProfil(unittest.TestCase):
    def test_profil_gefunden(self):
        rq._pro_zustand.update({"p": None, "versucht": False})
        self.assertIsNotNone(rq._pro_profil(), "Profil solax-x3-hyb-g4-pro.toml nicht gefunden (Suche: %s)" % rq._PROFIL_SUCHE)

    def test_leistung_und_begrenzung(self):
        for roh, soll in ((1234, 1234.0), (0, 0.0), (65536 - 80, 0.0), (32767, 32767.0)):
            z = _zeile(roh)
            self.assertEqual(rq.watt(z, "pro"), soll, roh)
            self.assertEqual(rq.watt(z, "pro", rq.PV_REGISTER), soll)
            self.assertEqual(rq.watt(z, "pro"), rq._watt_fest(z, "pro"))

    def test_andere_zeilen_und_geraete(self):
        self.assertIsNone(rq.watt({"fc": 4, "addr": 0x0082, "regs": [0] * 6}, "pro"))
        self.assertIsNone(rq.watt({"fc": 3, "addr": 0xF01F, "regs": [0] * 120}, "pro"))
        self.assertIsNone(rq.watt({"fc": 4, "addr": 0xF01F}, "pro"))
        z = _zeile(0, 120)
        z["regs"][78] = 3000
        self.assertEqual(rq.watt(z, "mic"), 3000.0)                      # der MIC hat sein eigenes Profil (siehe test_mic_profil.py)

    def test_kurzer_block_faellt_auf_fest_zurueck(self):
        z = _zeile(500, 20)
        self.assertEqual(rq.watt(z, "pro"), rq._watt_fest(z, "pro"))

    def test_rueckfall_ohne_und_mit_kaputtem_profil(self):
        z = _zeile(777)
        with _OhneProfil(["/gibt/es/nicht"]):
            self.assertEqual(rq.watt(z, "pro"), 777.0)
            self.assertIsNone(rq._pro_profil())
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "solax-x3-hyb-g4-pro.toml"), "w") as f:
                f.write("[profil]\nnur_fc = [3, 4, 16]\n")
            with _OhneProfil([d]):
                self.assertEqual(rq.watt(z, "pro"), 777.0)
                self.assertIsNone(rq._pro_profil())

    def test_netz_ct_wie_wiedergabe(self):
        p = rq._pro_profil()[1]
        regs = [65474, 65535, 65396, 65535, 65449, 65535]                 # aus der Aufzeichnung 2026-12-06 07:14: -62, -140, -87 W
        m = gp.dekodiere(p, 4, 0x0082, regs, nur=("netz_ct_l1_w", "netz_ct_l2_w", "netz_ct_l3_w"))
        self.assertEqual([m["netz_ct_l1_w"], m["netz_ct_l2_w"], m["netz_ct_l3_w"]], [-62.0, -140.0, -87.0])
        self.assertEqual(sum(m.values()), sum(wg._s32(regs[i], regs[i + 1]) for i in (0, 2, 4)))
        self.assertEqual(gp.dekodiere(p, 4, 0x0082, [1, 0, 2, 0, 3, 0], nur=("netz_ct_l1_w",)), {"netz_ct_l1_w": 1.0})

    def test_profil_ist_nur_lesend(self):
        p = rq._pro_profil()[1]
        self.assertEqual(p["profil"]["nur_fc"], [3, 4])
        self.assertTrue(all(b["fc"] in (3, 4) for b in p["block"]))

    @unittest.skipUnless(os.path.exists(AUFZ), "Aufzeichnung nicht vorhanden")
    def test_ganzer_tag_gleich(self):
        n = nct = 0
        with gzip.open(AUFZ, "rt", encoding="utf-8", errors="replace") as f:
            for zeile in f:
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                if z.get("regs") is None or z.get("fc") != 4:
                    continue
                if z.get("addr") == 0xF01F:
                    for tab in (None, rq.PV_REGISTER):
                        self.assertEqual(rq.watt(z, "pro", tab), rq._watt_fest(z, "pro", tab), z.get("t"))
                    n += 1
                elif z.get("addr") == 0x0082 and len(z["regs"]) == 6:
                    m = gp.dekodiere(rq._pro_profil()[1], 4, 0x0082, z["regs"])
                    self.assertEqual([m["netz_ct_l%d_w" % i] for i in (1, 2, 3)], [float(wg._s32(z["regs"][k], z["regs"][k + 1])) for k in (0, 2, 4)])
                    nct += 1
        self.assertGreater(n, 1000)
        self.assertGreater(nct, 1000)


if __name__ == "__main__":
    unittest.main()
