"""D2: SolaX- und CHINT-Treiber im Register liefern dieselben Werte wie der bisherige Weg über `rs485quellen`."""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.hersteller.solax import rs485quellen as rq      # noqa: E402
from emm.kern import profilsuche, treiberregister as tr  # noqa: E402


def _zaehlerregs():
    f = [230.0 * 10, 231.0 * 10, 232.0 * 10] + [400.0 * 10] * 3 + [1000] * 3 + [-5000.0, -1000.0, -2000.0, -2000.0] + [0.0] * 21
    f += [0.0] * 9 + [5000.0]
    f = (f + [0.0] * 35)[:35]
    regs = []
    for x in f:
        a, b = struct.unpack(">HH", struct.pack(">f", x))
        regs += [a, b]
    return regs


class MesstreiberTest(unittest.TestCase):
    def test_angemeldet(self):
        a = tr.alle()
        for art in ("hybrid", "pro", "mic", "chint-dtsu666"):
            self.assertIn(art, a)
        self.assertEqual(a["pro"].hersteller, "SolaX")
        self.assertEqual(a["chint-dtsu666"].hersteller, "CHINT")
        self.assertEqual(a["chint-dtsu666"].online_schwelle_s, rq.ONLINE_SCHWELLE_ZAEHLER_S)

    def test_pro_mic_wie_rq_watt(self):
        for dev, idx in (("pro", 9), ("mic", 78)):
            regs = [0] * 120
            regs[idx] = 1234
            z = {"fc": 4, "addr": 0xF01F, "regs": regs}
            m = tr.treiber_fuer(dev).dekodiere_zeile(z, nur=("ac_w",))
            self.assertEqual(m["ac_w"], rq.watt(z, dev))
        regs = [0] * 120
        regs[15] = 777
        m = tr.treiber_fuer("mic").dekodiere_zeile({"fc": 4, "addr": 0xF01F, "regs": regs}, nur=("pv_w",))
        self.assertEqual(m["pv_w"], 777)

    def test_pro_ohne_profil_rueckfall(self):
        alt = profilsuche.SUCHE[:]
        try:
            profilsuche.SUCHE[:] = []
            t = type(tr.treiber_fuer("pro"))("pro", "gibt-es-nicht.toml", "SolaX")
            regs = [0] * 120
            regs[9] = 500
            self.assertEqual(t.dekodiere_zeile({"fc": 4, "addr": 0xF01F, "regs": regs}, nur=("ac_w",)), {"ac_w": 500.0})
        finally:
            profilsuche.SUCHE[:] = alt

    def test_zaehler_wie_rq(self):
        regs = _zaehlerregs()
        z = {"fc": 4, "addr": 0x2000, "regs": regs}
        m = tr.treiber_fuer("chint-dtsu666").dekodiere_zeile(z)
        w = rq.zaehler_werte(regs)
        self.assertIsNotNone(m)
        self.assertEqual([m["netz_w"], m["netz_l1_w"], m["netz_l2_w"], m["netz_l3_w"]], w["p_w"])
        self.assertEqual(m["netz_f_hz"], w["f_hz"])


if __name__ == "__main__":
    unittest.main()
