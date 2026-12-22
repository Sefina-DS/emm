"""Namen der Dienste, mit Instanzen und Kommunikator."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.kern import dienstnamen as dn                                           # noqa: E402


class Dienstnamen(unittest.TestCase):
    def test_namen_ohne_zusatz(self):
        for n in ("energy-watchdog", "emm-sicherung", "wg-quick@wg0"):
            self.assertEqual(dn.varianten(n), [n])

    def test_aktiv_unbekannt_oder_aus(self):
        self.assertTrue(dn.aktiv("emm-gui", lambda n: n == "emm-gui"))
        self.assertFalse(dn.aktiv("emm-gui", lambda n: False))
        self.assertIsNone(dn.aktiv("emm-gui", lambda n: None))

    def test_kommunikator_zaehlt_als_abfrager(self):
        import tempfile
        ordner = tempfile.mkdtemp()
        with open(os.path.join(ordner, "solax-rs485-01.toml"), "w") as f:
            f.write('port = "/dev/ttyUSB1"\n[[geraet]]\nname = "hybrid"\nprofil = "x"\n')
        alt_ordner, dn.KOMM_ORDNER = dn.KOMM_ORDNER, ordner
        try:
            self.assertEqual(dn.varianten("emm-poller@hybrid"), ["emm-poller@hybrid", "emm-kommunikator@solax-rs485-01"])
            self.assertEqual(dn.varianten("emm-poller@pro"), ["emm-poller@pro"])
            self.assertEqual(dn.varianten("emm-gui"), ["emm-gui"])
            self.assertTrue(dn.aktiv("emm-poller@hybrid", lambda n: n == "emm-kommunikator@solax-rs485-01"))
            self.assertEqual(dn.laufender_name("emm-poller@hybrid", lambda n: n == "emm-kommunikator@solax-rs485-01"), "emm-kommunikator@solax-rs485-01")
            self.assertFalse(dn.aktiv("emm-poller@hybrid", lambda n: False))
        finally:
            dn.KOMM_ORDNER = alt_ordner

    def test_http_kommunikator_zaehlt_als_shelly_dienst(self):
        ordner = tempfile.mkdtemp()
        with open(os.path.join(ordner, "shelly-http-01.toml"), "w") as f:
            f.write('transport = "http-rpc"\ntreiber = "shelly"\n')
        with open(os.path.join(ordner, "solax-rs485-01.toml"), "w") as f:
            f.write('transport = "rs485"\n')
        alt_ordner, dn.KOMM_ORDNER = dn.KOMM_ORDNER, ordner
        try:
            self.assertEqual(dn.varianten("emm-shelly-spannung"), ["emm-shelly-spannung", "emm-kommunikator@shelly-http-01"])
            laeuft = {"emm-kommunikator@shelly-http-01": True}
            self.assertTrue(dn.aktiv("emm-shelly-spannung", lambda n: laeuft.get(n, False)))
            self.assertFalse(dn.aktiv("emm-shelly-spannung", lambda n: False))
        finally:
            dn.KOMM_ORDNER = alt_ordner

    def test_laufender_name_fuer_die_anzeige(self):
        self.assertEqual(dn.laufender_name("emm-solax-dongle", lambda n: False), "emm-solax-dongle")


if __name__ == "__main__":
    unittest.main()
