import json
import os
import tempfile
import unittest

from emm.kern import anlage
from emm.oberflaeche import gui


def _daten(eintraege):
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "konfig"))
    with open(os.path.join(d, "konfig", "anlage.json"), "w", encoding="utf-8") as f:
        json.dump({"version": 1, "wechselrichter": eintraege}, f)
    return d


class TestTransport(unittest.TestCase):
    def test_ableitung_aus_alten_feldern(self):
        self.assertEqual(anlage.transport_von({"art": "pro", "adapter": "A1", "schnittstelle": {"typ": "RS485", "baud": 19200, "adresse": 1}})["art"], "rs485")
        self.assertEqual(anlage.transport_von({"art": "mic", "ip": "192.0.2.214"}), {"art": "modbus-tcp", "aktiv": True, "host": "192.0.2.214", "port": 502})
        self.assertEqual(anlage.transport_von({"art": "shelly", "ip": "192.0.2.125"})["art"], "http")

    def test_expliziter_block_gewinnt(self):
        t = {"art": "modbus-tcp", "aktiv": True, "host": "1.2.3.4", "port": 502}
        self.assertEqual(anlage.transport_von({"art": "pro", "adapter": "A1", "transport": t}), t)

    def test_ergaenzen_schreibt_einmalig(self):
        d = _daten([{"schluessel": "x", "name": "PRO", "art": "pro", "adapter": "A1", "eingaenge": []}, {"schluessel": "y", "name": "MIC", "art": "mic", "ip": "1.1.1.1", "eingaenge": []}])
        self.assertTrue(anlage.transport_ergaenzen(d))
        self.assertFalse(anlage.transport_ergaenzen(d))
        w = anlage.lade(d)["wechselrichter"]
        self.assertEqual([x["transport"]["art"] for x in w], ["rs485", "modbus-tcp"])

    def test_dienst_soll(self):
        self.assertEqual(anlage.dienst_soll({"art": "pro", "adapter": "A1"}), "emm-poller@pro")
        self.assertEqual(anlage.dienst_soll({"art": "shelly", "ip": "1.1.1.1"}), "emm-shelly-spannung")
        self.assertEqual(anlage.dienst_soll({"art": "mic", "ip": "1.1.1.1"}), "emm-poller@mic")      # Dongle: eigene Verbindung
        self.assertIsNone(anlage.dienst_soll({"art": "modbus-zaehler-ohne", "transport": {"art": "modbus-tcp", "aktiv": False}}))
        self.assertIsNone(anlage.dienst_soll({"art": "pro", "adapter": "A1", "transport": {"art": "rs485", "aktiv": False}}))


class TestDienstAbgleich(unittest.TestCase):
    def test_dienst_laeuft_nicht(self):
        d = _daten([{"schluessel": "x", "name": "PRO", "art": "pro", "adapter": "A1", "eingaenge": []},
                    {"schluessel": "h", "name": "Hybrid", "art": "hybrid", "adapter": "A2", "eingaenge": []}])
        lauf = {"emm-poller@hybrid": True, "emm-poller@pro": False, "emm-solax-dongle": True}
        r = gui.dienste_abgleich(d, aktiv_fn=lambda n: lauf.get(n))
        self.assertEqual(r["geraete"]["x"], {"weg": "rs485", "weg_text": "USB-RS485", "soll": "emm-poller@pro", "aktiv": False})
        self.assertTrue(any("emm-poller@pro läuft nicht" in h for h in r["hinweise"]))

    def test_alles_in_ordnung(self):
        d = _daten([{"schluessel": "x", "name": "PRO", "art": "pro", "adapter": "A1", "eingaenge": []}])
        r = gui.dienste_abgleich(d, aktiv_fn=lambda n: n == "emm-poller@pro")
        self.assertEqual(r["hinweise"], [])

    def test_geraet_ueber_dongle_braucht_seinen_dienst(self):
        d = _daten([{"schluessel": "m", "name": "MIC", "art": "mic", "ip": "1.1.1.1", "eingaenge": []}])
        r = gui.dienste_abgleich(d, aktiv_fn=lambda n: False)
        self.assertTrue(any("emm-poller@mic läuft nicht" in h for h in r["hinweise"]))


if __name__ == "__main__":
    unittest.main()
