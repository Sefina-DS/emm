"""Anker Smart Meter Gen 2: Dekodieren, Suche, Fund im Geräteregister und Lesen als Netzzähler; nur gegen einen simulierten Zähler."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from emm.hersteller.anker import zaehler                                      # noqa: E402
from emm.hersteller.gavazzi import lesen                                      # noqa: E402
from emm.kern import geraeteregister as gr, modbus_suche                      # noqa: E402
from modbus_attrappe import Attrappe                                          # noqa: E402
from test_modbus_zaehler import Basis, warte_suche                            # noqa: E402

SERIE = "TESTSERIE00000001"


def anker_register(modell="AE1X0", serie=SERIE):
    """Registerabbild mit am Gerät beobachteten Größenordnungen; 32 Bit mit dem hohen Wort zuerst."""
    r = {a: 0 for a in range(10620, 10712)}

    def u32(a, w):
        w &= 0xFFFFFFFF
        r[a], r[a + 1] = w >> 16, w & 0xFFFF

    def text(a, s, n=10):
        b = s.encode().ljust(2 * n, b"\0")
        for i in range(n):
            r[a + i] = (b[2 * i] << 8) | b[2 * i + 1]
    text(10620, modell)
    text(10702, serie)
    r[10630], r[10696], r[10697] = 2, 256, 9
    for a, u in zip((10632, 10633, 10634), (2301, 2296, 2285)):
        r[a] = u
    r[10635], r[10636], r[10637] = 73, 203, 80
    u32(10638, -119); u32(10640, 351); u32(10642, -3); u32(10644, 229)
    r[10648] = 46
    u32(10656, 6292)
    u32(10664, 70000)                                     # über 16 Bit: prüft die Wortfolge
    return r


class Werte(unittest.TestCase):
    def test_dekodieren(self):
        a = Attrappe(anker_register())
        try:
            w = zaehler.lese_netz("127.0.0.1", a.port, 1, 2.0)
        finally:
            a.stop()
        self.assertEqual((w["w"], w["l"], w["v"], w["i"]), (229.0, [-119.0, 351.0, -3.0], [230.1, 229.6, 228.5], [0.73, 2.03, 0.8]))
        self.assertEqual((w["pf"], w["f"], w["bezug_wh"], w["einsp_wh"]), (0.046, None, 629200, 7000000))
        self.assertEqual(a.anfragen, [(3, 10632, 34)])
        self.assertEqual(a.schreibversuche, 0)

    def test_fremdes_geraet_wird_nicht_erkannt(self):
        for register in (anker_register(modell="XY123"), anker_register(serie=""), {0: 1}):
            a = Attrappe(register)
            try:
                self.assertIsNone(zaehler.erkennen("127.0.0.1", a.port, 2.0))
            finally:
                a.stop()

    def test_treiber_liest_ueber_den_modbus_kommunikator(self):
        a = Attrappe(anker_register())
        g = {"schluessel": "modbus-zaehler:%s" % SERIE, "name": "Netz", "ip": "127.0.0.1", "port": a.port, "unit": 1, "art": lesen.ART_NETZ, "treiber": "anker"}
        try:
            z = lesen.netz_zeile(lesen.eintrag(g, lesen.lese(g, 2.0)), 0)
        finally:
            a.stop()
        self.assertEqual((z["dev"], z["netz_w"], z["bezug_wh"], z["einsp_wh"]), ("zaehler", 229.0, 629200, 7000000))


class Reihenfolge(unittest.TestCase):
    def test_der_zaehler_wird_vor_allen_anderen_proben_gefragt(self):
        """Der echte Zähler weist nach fremden Abfragen neue Verbindungen ab: seine Probe darf nicht hinter der des Sticks laufen."""
        from unittest import mock
        from emm.kern import anlage
        a = Attrappe(anker_register())
        port = modbus_suche.PORT
        modbus_suche.PORT = a.port
        try:
            with mock.patch.object(anlage, "dongle_probe", side_effect=AssertionError("Stick-Probe lief vor dem Zähler")) as stick, \
                    mock.patch.object(modbus_suche, "PROBEN_ZUERST", [lambda ip, p: zaehler.erkennen(ip, a.port, 2.0)]):
                fund, offen = modbus_suche._pruefen("127.0.0.1")
        finally:
            modbus_suche.PORT = port
            a.stop()
        self.assertEqual((fund["typ"], offen, stick.call_count), (zaehler.TYP, True, 0))


class Suche(Basis):
    def setUp(self):
        super().setUp()
        self.a = Attrappe(anker_register())
        self._port = modbus_suche.PORT
        modbus_suche.PORT = self.a.port

    def tearDown(self):
        modbus_suche.PORT = self._port
        self.a.stop()
        super().tearDown()

    def test_suche_findet_den_zaehler_mit_treiber(self):
        self.assertTrue(modbus_suche.suche_starten(self.d, "127.0.0.1/32", http=False))
        warte_suche()
        f = gr.lade(self.d)["geraete"]["modbus-zaehler:%s" % SERIE]["fund"]
        self.assertEqual((f["typ"], f["unterstuetzt"], f["angebot"]), (zaehler.TYP, True, ["netzzaehler"]))
        self.assertEqual(f["angaben"]["treiber"], "anker")
        self.assertEqual(self.a.schreibversuche, 0)


if __name__ == "__main__":
    unittest.main()
