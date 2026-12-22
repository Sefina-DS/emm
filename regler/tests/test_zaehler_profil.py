"""Die Zählerdekodierung über das Geräteprofil muss dasselbe liefern wie die feste Dekodierung, und ohne Profil muss alles weiter gehen."""
import gzip
import json
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.hersteller.solax import rs485quellen as rq                       # noqa: E402

AUFZ = os.environ.get("ZAEHLER_AUFZEICHNUNG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "sicherung_pi", "poll", "zaehler_2026-12-05.jsonl.gz"))


def _regs(floats):
    regs = []
    for x in floats:
        regs += list(struct.unpack(">HH", struct.pack(">f", x)))
    return regs


class _OhneProfil:
    """Setzt den Profil-Zustand zurück und lässt nur die angegebenen Suchordner zu."""
    def __init__(self, ordner):
        self.ordner = ordner

    def __enter__(self):
        self.alt = (list(rq._PROFIL_SUCHE), dict(rq._profil_zustand))
        rq._PROFIL_SUCHE[:] = self.ordner
        rq._profil_zustand.update({"p": None, "versucht": False})

    def __exit__(self, *a):
        rq._PROFIL_SUCHE[:] = self.alt[0]
        rq._profil_zustand.clear()
        rq._profil_zustand.update(self.alt[1])
        return False


class ProfilWeg(unittest.TestCase):
    def test_profil_wird_gefunden_und_benutzt(self):
        rq._profil_zustand.update({"p": None, "versucht": False})
        self.assertIsNotNone(rq._zaehler_profil(), "Profil chint-dtsu666.toml nicht gefunden (Suche: %s)" % rq._PROFIL_SUCHE)

    def test_gleiches_ergebnis_wie_fest(self):
        fl = [3799, 3848, 3943, 2249, 2138, 2305, 903, 777, 741, -140, -66, -53, -20, -4882, -1855, -1472, -1554,
              5377, 2025, 1650, 1701, -14, -21, -26, 2, 2646, 2642, 2684, 0, 0, 0, 0, 0, 0, 4997]
        self.assertEqual(rq.zaehler_werte(_regs(fl)), rq._zaehler_werte_fest(_regs(fl)))
        st = _regs([177.712, 54.79, 108.812, 34.167, 197.77, 14916.332])
        self.assertEqual(rq.zaehler_staende(st), rq._zaehler_staende_fest(st))
        self.assertIsNone(rq.zaehler_staende(_regs([-5.0, 0, 0, 0, 0, 0])))

    def test_spannungen_wie_vollstaendig(self):
        fl = [3799, 3848, 3943, 2249, 2138, 2305] + [0] * 29
        w = rq._zaehler_werte_fest(_regs(fl))
        self.assertEqual(rq.zaehler_spannungen(_regs(fl)), (w["u_aussen_v"], w["u_leiter_v"]))
        self.assertIsNone(rq.zaehler_spannungen([0] * 10))

    def test_rueckfall_ohne_profil(self):
        fl = [3799, 3848, 3943, 2249, 2138, 2305] + [0] * 29
        with _OhneProfil(["/gibt/es/nicht"]):
            self.assertEqual(rq.zaehler_werte(_regs(fl)), rq._zaehler_werte_fest(_regs(fl)))
            self.assertIsNone(rq._zaehler_profil())

    def test_rueckfall_bei_kaputtem_profil(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "chint-dtsu666.toml"), "w") as f:
                f.write("[profil]\nnur_fc = [3, 4, 16]\n")
            fl = [0] * 35
            with _OhneProfil([d]):
                self.assertEqual(rq.zaehler_werte(_regs(fl)), rq._zaehler_werte_fest(_regs(fl)))
                self.assertIsNone(rq._zaehler_profil())

    def test_nan_im_block_faellt_auf_fest_zurueck(self):
        fl = [0.0] * 35
        regs = _regs(fl)
        regs[6:8] = list(struct.unpack(">HH", struct.pack(">f", float("nan"))))      # Wert 3 = NaN: Profil überspringt ihn, die feste Dekodierung bleibt maßgeblich
        w = rq.zaehler_werte(regs)
        self.assertEqual(sorted(w), sorted(rq._zaehler_werte_fest(regs)))

    @unittest.skipUnless(os.path.exists(AUFZ), "Aufzeichnung nicht vorhanden")
    def test_ganzer_tag_gleich(self):
        n = 0
        with gzip.open(AUFZ, "rt", encoding="utf-8", errors="replace") as f:
            for zeile in f:
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                if z.get("regs") is None or z.get("fc") != 4:
                    continue
                if z.get("addr") == 0x2000:
                    self.assertEqual(rq.zaehler_werte(z["regs"]), rq._zaehler_werte_fest(z["regs"]))
                    n += 1
                elif z.get("addr") == 0x101E:
                    self.assertEqual(rq.zaehler_staende(z["regs"]), rq._zaehler_staende_fest(z["regs"]))
                    n += 1
        self.assertGreater(n, 1000)


if __name__ == "__main__":
    unittest.main()
