"""Alle Messwerte der DTU landen in der Zeile, damit niemand dafür in die DTU muss."""
import unittest

from emm.hersteller.hoymiles import lesen

G = {"schluessel": "opendtu:1", "name": "Dach", "serial": "1"}


def u(x):
    return {"v": x, "u": ""}


class AlleWerte(unittest.TestCase):
    def status(self):
        return {"inverters": [{"serial": "1", "reachable": True, "producing": True, "data_age": 4,
                               "radio_stats": {"rssi": -40, "tx_request": 9, "rx_success": 7, "rx_fail_nothing": 2},
                               "AC": {"0": {"Power": u(160.4), "Voltage": u(226.4), "Current": u(0.7), "Frequency": u(49.99), "PowerFactor": u(0.999), "ReactivePower": u(0.1)}},
                               "INV": {"0": {"Power DC": u(168.6), "Efficiency": u(95.136), "YieldTotal": u(285.837)}},
                               "DC": {"0": {"name": {"u": "Sued"}, "Power": u(42.8), "Voltage": u(33.0), "Current": u(1.29), "YieldDay": u(157), "YieldTotal": u(72.928)}}}]}

    def test_alle_felder(self):
        e = lesen.eintrag(G, self.status())
        self.assertEqual((e["ac_a"], e["hz"], e["leistungsfaktor"], e["blind_var"], e["dc_w"], e["wirkungsgrad"], e["dtu_alter_s"], e["liefert"]),
                         (0.7, 49.99, 0.999, 0.1, 168.6, 95.136, 4, True))
        self.assertEqual(e["funk"], {"rssi": -40, "tx_request": 9, "rx_success": 7, "rx_fail_nothing": 2})
        self.assertEqual((e["eingaenge"][0]["wh"], e["eingaenge"][0]["name"]), (72928.0, "Sued"))

    def test_fehlende_werte_fehlen(self):
        e = lesen.eintrag(G, {"inverters": [{"serial": "1", "reachable": False}]})
        self.assertNotIn("hz", e)
        self.assertNotIn("funk", e)


if __name__ == "__main__":
    unittest.main()
