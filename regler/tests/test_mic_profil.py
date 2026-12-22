"""Die Dekodierung des MIC über sein Geräteprofil muss dasselbe liefern wie die feste Dekodierung; ohne Profil muss alles weiter gehen."""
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

AUFZ = os.environ.get("MIC_AUFZEICHNUNG", os.path.join(HIER, "..", "..", "..", "sicherung_pi", "poll", "mic_2026-12-05.jsonl.gz"))


def _zeile(ac, pv, n=100):
    regs = [0] * n
    regs[78], regs[15] = ac, pv
    return {"fc": 4, "addr": 0xF01F, "n": n, "regs": regs}


class _OhneProfil:
    def __init__(self, ordner):
        self.ordner = ordner

    def __enter__(self):
        self.alt = (list(rq._PROFIL_SUCHE), dict(rq._mic_zustand))
        rq._PROFIL_SUCHE[:] = self.ordner
        rq._mic_zustand.update({"p": None, "versucht": False})

    def __exit__(self, *a):
        rq._PROFIL_SUCHE[:] = self.alt[0]
        rq._mic_zustand.clear()
        rq._mic_zustand.update(self.alt[1])
        return False


class MicProfil(unittest.TestCase):
    def test_profil_gefunden_und_nur_lesend(self):
        rq._mic_zustand.update({"p": None, "versucht": False})
        pr = rq._mic_profil()
        self.assertIsNotNone(pr, "Profil solax-x3-mic-g2.toml nicht gefunden (Suche: %s)" % rq._PROFIL_SUCHE)
        self.assertEqual(pr[1]["profil"]["nur_fc"], [3, 4])
        self.assertTrue(all(b["fc"] in (3, 4) for b in pr[1]["block"]))

    def test_leistung_ac_und_pv(self):
        for ac, pv in ((153, 203), (0, 0), (65536 - 5, 65536 - 3), (4999, 5100)):
            z = _zeile(ac, pv)
            self.assertEqual(rq.watt(z, "mic"), rq._watt_fest(z, "mic"))
            self.assertEqual(rq.watt(z, "mic", rq.PV_REGISTER), rq._watt_fest(z, "mic", rq.PV_REGISTER))
        self.assertEqual(rq.watt(_zeile(153, 203), "mic"), 153.0)
        self.assertEqual(rq.watt(_zeile(153, 203), "mic", rq.PV_REGISTER), 203.0)

    def test_messblock_0x0400_aus_der_aufzeichnung_vom_6_12(self):
        p = rq._mic_profil()[1]
        regs = [4013, 0, 5, 0, 2268, 2263, 2198, 4999, 4999, 4999, 4, 4, 5, 12, 155, 2, 85, 39, 30, 205, 205, 0, 0, 0]
        m = gp.dekodiere(p, 4, 0x0400, regs)
        self.assertEqual((m["pv_u_1_v"], m["ac_u_l1_v"], m["ac_u_l2_v"], m["ac_u_l3_v"]), (401.3, 226.8, 226.3, 219.8))
        self.assertEqual((m["ac_f_l1_hz"], m["ac_i_l1_a"], m["ac_gesamt_w"]), (49.99, 0.4, 155.0))
        self.assertEqual([m["ac_l1_w"], m["ac_l2_w"], m["ac_l3_w"]], [85.0, 39.0, 30.0])

    def test_andere_zeilen(self):
        self.assertIsNone(rq.watt({"fc": 4, "addr": 0x0400, "regs": [0] * 24}, "mic"))
        self.assertIsNone(rq.watt({"fc": 3, "addr": 0xF01F, "regs": [0] * 100}, "mic"))

    def test_kurzer_block_faellt_auf_fest_zurueck(self):
        z = _zeile(500, 0, 90)
        self.assertEqual(rq.watt(z, "mic"), rq._watt_fest(z, "mic"))

    def test_rueckfall_ohne_und_mit_kaputtem_profil(self):
        z = _zeile(777, 800)
        with _OhneProfil(["/gibt/es/nicht"]):
            self.assertEqual(rq.watt(z, "mic"), 777.0)
            self.assertIsNone(rq._mic_profil())
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "solax-x3-mic-g2.toml"), "w") as f:
                f.write("[profil]\nnur_fc = [3, 4, 16]\n")
            with _OhneProfil([d]):
                self.assertEqual(rq.watt(z, "mic"), 777.0)
                self.assertIsNone(rq._mic_profil())

    @unittest.skipUnless(os.path.exists(AUFZ), "Aufzeichnung nicht vorhanden")
    def test_ganzer_tag_gleich(self):
        n = 0
        with gzip.open(AUFZ, "rt", encoding="utf-8", errors="replace") as f:
            for zeile in f:
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                if z.get("regs") is None or z.get("fc") != 4 or z.get("addr") != 0xF01F:
                    continue
                for tab in (None, rq.PV_REGISTER):
                    self.assertEqual(rq.watt(z, "mic", tab), rq._watt_fest(z, "mic", tab), z.get("t"))
                n += 1
        self.assertGreater(n, 1000)


if __name__ == "__main__":
    unittest.main()
