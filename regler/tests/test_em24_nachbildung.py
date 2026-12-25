"""EMM als EM24: die eigene EM24-Erkennung und -Leseseite gegen die Nachbildung, dazu die Zugriffe, die Victrons Treiber macht."""
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.hersteller.gavazzi import em24, nachbildung          # noqa: E402
from emm.transport import modbus_tcp, modbus_tcp_server       # noqa: E402


class Em24Nachbildung(unittest.TestCase):
    def setUp(self):
        self.w, self.t = -1234.5, 1000.0
        self.n = nachbildung.Nachbildung(lambda: self.w, lambda: self.t)
        self.s = modbus_tcp_server.Server(self.n.lesen, self.n.schreiben).starten()

    def tearDown(self):
        self.s.stoppen()

    def verbindung(self, klasse=modbus_tcp.Verbindung, unit=1, timeout=2.0):
        return klasse("127.0.0.1", self.s.port, unit, timeout)

    def test_eigene_erkennung_haelt_sie_fuer_einen_em24(self):
        r = em24.erkennen("127.0.0.1", self.s.port)
        self.assertEqual((r["modell"], r["seriennr"], r["firmware"], r["unit"]), ("EM24DINAV23XE1X", "EMMNACHBILD01", "1.0.30", 1))

    def test_leistung_mit_vorzeichen_und_zaehlerstaende(self):
        w = em24.lese("127.0.0.1", self.s.port)
        self.assertEqual((w["w"], w["l"], w["v"][0], w["f"]), (-1234.5, [-1234.5, 0.0, 0.0], 230.0, 50.0))
        for _ in range(720):                                  # eine Stunde in Schritten zu 5 s
            self.t += 5.0
            self.n.lesen(0x0028, 2)
        w = em24.lese("127.0.0.1", self.s.port)
        self.assertEqual((w["bezug_wh"], w["einsp_wh"]), (0, 1200))

    def test_lange_pause_wird_nicht_nachgerechnet(self):
        self.n.lesen(0x0028, 2)
        self.t += 3600.0
        self.n.lesen(0x0028, 2)
        self.assertEqual(self.n.einsp_wh, 0.0)

    def test_zugriffe_wie_victrons_treiber(self):
        with self.verbindung() as v:
            self.assertEqual(v.lesen(0x000B, 1), [1648])
            self.assertEqual(v.lesen(0xA000, 1), [7])
            self.assertEqual(v.lesen(0x1002, 1), [3])
            self.assertEqual(v.lesen(0xA100, 1), [3])
            for adresse, n in ((0x0302, 1), (0x0304, 1), (0x5000, 7), (0x0028, 2), (0x0032, 1), (0x0033, 1), (0x0034, 2), (0x004E, 2),
                               (0x0000, 2), (0x000C, 2), (0x0012, 2), (0x0040, 2)):
                self.assertEqual(len(v.lesen(adresse, n)), n, hex(adresse))
            with self.assertRaises(modbus_tcp.ModbusFehler):
                v.lesen(0x7000, 1)

    def test_nur_die_anwendung_darf_geschrieben_werden(self):
        with self.verbindung(modbus_tcp.SchreibVerbindung) as v:
            v.senden(struct.pack(">BHH", 6, 0xA000, 7))
            for adresse, wert in ((0xA000, 1), (0x1002, 0)):
                with self.assertRaises(modbus_tcp.ModbusFehler):
                    v.senden(struct.pack(">BHH", 6, adresse, wert))

    def test_fremde_unit_bekommt_keine_antwort(self):
        with self.verbindung(unit=2, timeout=0.5) as v:
            with self.assertRaises(OSError):
                v.lesen(0x000B, 1)

    def test_ohne_frischen_wert_keine_antwort(self):
        self.w = None
        with self.verbindung() as v:
            with self.assertRaises(OSError):
                v.lesen(0x0028, 2)

    def test_leerer_datenordner_liefert_keinen_wert(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(nachbildung.netzquelle(d)())


if __name__ == "__main__":
    unittest.main()
