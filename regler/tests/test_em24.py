"""EM24 (Modbus TCP): Erkennen und Lesen gegen einen simulierten Zähler; nur lesend."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from emm.hersteller.gavazzi import em24                    # noqa: E402
from emm.transport import modbus_tcp                       # noqa: E402
from modbus_attrappe import Attrappe, em24_register        # noqa: E402


class Em24(unittest.TestCase):
    def setUp(self):
        self.a = Attrappe(em24_register())

    def tearDown(self):
        self.a.stop()

    def test_erkennen_liest_kennung_seriennummer_firmware(self):
        r = em24.erkennen("127.0.0.1", self.a.port)
        self.assertEqual((r["typ"], r["modell"], r["seriennr"], r["firmware"], r["unit"]), ("Carlo Gavazzi EM24", "EM24DINAV23XE1PFA", "BX00000000001", "1.0.30", 1))
        self.assertEqual(self.a.schreibversuche, 0)

    def test_fremdes_geraet_wird_nicht_erkannt(self):
        self.a.stop()
        self.a = Attrappe(em24_register(kennung=0x1234))
        self.assertIsNone(em24.erkennen("127.0.0.1", self.a.port))
        self.a.stop()
        self.a = Attrappe({0x0000: 1})                                   # kein Kennungsregister: Ausnahme
        self.assertIsNone(em24.erkennen("127.0.0.1", self.a.port))

    def test_erkennen_nennt_die_herkunft_des_typs(self):
        r = em24.erkennen("127.0.0.1", self.a.port)
        self.assertEqual(r["kennung"], 0x671)
        self.assertIn("0x0671", r["erkannt_ueber"])
        self.assertIn("0x000B", r["erkannt_ueber"])

    def _mit(self, aendere):
        self.a.stop()
        reg = em24_register()
        aendere(reg)
        self.a = Attrappe(reg)
        return em24.erkennen("127.0.0.1", self.a.port, 0.5)

    def test_richtige_kennung_aber_unplausible_werte_ist_kein_em24(self):
        self.assertIsNone(self._mit(lambda r: r.update({0x33: 900})))                  # 90 Hz
        self.assertIsNone(self._mit(lambda r: r.update({0x00: 0xFFFF, 0x01: 0x7FFF})))   # riesige Spannung
        self.assertIsNone(self._mit(lambda r: r.update({0x5000: 0x0001, 0x5001: 0x0002})))   # Seriennummer aus Steuerzeichen
        self.assertIsNone(self._mit(lambda r: r.update({0x5000: 0, 0x5001: 0, 0x5002: 0, 0x5003: 0, 0x5004: 0, 0x5005: 0, 0x5006: 0})))   # leere Seriennummer

    def test_ohne_netzspannung_ist_frequenz_null_erlaubt(self):
        r = self._mit(lambda r: r.update({0x33: 0, 0x00: 0, 0x01: 0, 0x02: 0, 0x03: 0, 0x04: 0, 0x05: 0}))
        self.assertEqual(r["seriennr"], "BX00000000001")

    def test_nichts_am_port_ist_kein_fehler(self):
        self.a.stop()
        self.assertIsNone(em24.erkennen("127.0.0.1", self.a.port, 0.5))

    def test_unit_255_wird_versucht_wenn_1_nicht_antwortet(self):
        self.a.stop()
        self.a = Attrappe(em24_register(), unit=255)
        self.assertEqual(em24.erkennen("127.0.0.1", self.a.port, 0.5)["unit"], 255)

    def test_werte_in_einheiten_mit_vorzeichen(self):
        w = em24.lese("127.0.0.1", self.a.port)
        self.assertEqual(w["w"], -123.4)                                 # Rohwert -1234 in 0,1 W: das Vorzeichen bleibt das des Geräts
        self.assertEqual(w["l"], [-400.0, -410.0, -420.0])
        self.assertEqual(w["v"], [230.1, 230.2, 230.3])
        self.assertEqual(w["i"], [1.5, 1.6, 1.7])
        self.assertEqual((w["pf"], w["f"]), (-1.0, 50.0))
        self.assertEqual((w["bezug_wh"], w["einsp_wh"]), (1234500, 67800))   # 0,1 kWh * 100 = Wh
        self.assertEqual(self.a.anfragen, [(3, 0, 80)])                  # eine einzige Abfrage
        self.assertEqual(self.a.schreibversuche, 0)

    def test_nur_lesefunktionen_erlaubt(self):
        with modbus_tcp.Verbindung("127.0.0.1", self.a.port) as v:
            with self.assertRaises(modbus_tcp.ModbusFehler):
                v.lesen(0, 1, funktion=6)
            with self.assertRaises(modbus_tcp.ModbusFehler):
                v.lesen(0, 0)
            with self.assertRaises(modbus_tcp.ModbusFehler):
                v.lesen(0, 126)
            with self.assertRaises(modbus_tcp.ModbusFehler):
                v.lesen(0x7000, 1)                                       # unbekannte Adresse: Ausnahme des Geräts
        self.assertEqual(self.a.schreibversuche, 0)
        self.assertFalse(hasattr(modbus_tcp.Verbindung, "schreiben"))


if __name__ == "__main__":
    unittest.main()
