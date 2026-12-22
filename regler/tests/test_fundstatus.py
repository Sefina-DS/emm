import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.kern import geraeteregister as gr


def shelly(ip, kennung):
    return gr._fund(kennung, "shelly", "http", ip, "Shelly Plus 1", "SNSW-001X16EU", "Shelly Plus 1", 2, ["last"], "")


class Fundstatus(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.d = self.t.name

    def status(self):
        return {x["schluessel"]: x["fund_status"] for x in gr.geraete(self.d) if x["fund"]}

    def test_neuer_fund_ist_neu_und_bleibt_beim_zweiten_Fund_unveraendert(self):
        gr.funde_eintragen(self.d, [shelly("192.0.2.1", "shelly-a")])
        self.assertEqual(self.status(), {"shelly-a": "neu"})
        gr.fund_status_setzen(self.d, None, "gesehen")
        gr.funde_eintragen(self.d, [shelly("192.0.2.1", "shelly-a"), shelly("192.0.2.2", "shelly-b")])
        self.assertEqual(self.status(), {"shelly-a": "gesehen", "shelly-b": "neu"})          # nur das Neue steht unter „Neu“

    def test_ausgeblendet_bleibt_auch_nach_neuer_suche(self):
        gr.funde_eintragen(self.d, [shelly("192.0.2.1", "shelly-a")])
        self.assertEqual(gr.fund_status_setzen(self.d, ["shelly-a"], "ausgeblendet"), 1)
        gr.funde_eintragen(self.d, [shelly("192.0.2.9", "shelly-a")])
        self.assertEqual(self.status(), {"shelly-a": "ausgeblendet"})
        self.assertEqual(gr.fund_status_setzen(self.d, ["shelly-a"], "neu"), 1)                  # wieder zurückholen
        self.assertEqual(self.status(), {"shelly-a": "neu"})

    def test_register_ohne_angabe_gilt_als_gesehen(self):
        gr.funde_eintragen(self.d, [shelly("192.0.2.1", "shelly-a")])
        reg = gr.lade(self.d)
        del reg["geraete"]["shelly-a"]["fund_status"]
        gr._speichere(self.d, reg)
        self.assertEqual(self.status(), {"shelly-a": "gesehen"})

    def test_fehler_und_nichts_eingerichtet(self):
        gr.funde_eintragen(self.d, [shelly("192.0.2.1", "shelly-a")])
        with self.assertRaises(gr.RegisterFehler):
            gr.fund_status_setzen(self.d, ["shelly-a"], "boese")
        with self.assertRaises(gr.RegisterFehler):
            gr.fund_status_setzen(self.d, None, "ausgeblendet")
        with self.assertRaises(gr.RegisterFehler):
            gr.fund_status_setzen(self.d, "shelly-a", "gesehen")
        self.assertEqual(gr.fund_status_setzen(self.d, ["gibts-nicht"], "gesehen"), 0)
        self.assertFalse([x for x in gr.geraete(self.d) if x["eingerichtet"]])

    def test_gateway_zuordnung(self):
        self.assertEqual(gr._gateway_von({"angaben": {"gateway": "http-geraet:192.0.2.5"}}), "http-geraet:192.0.2.5")
        self.assertEqual(gr._gateway_von({"angaben": {"gateway": "8776D9FF"}}), "modbus-zaehler:8776D9FF")
        self.assertIsNone(gr._gateway_von({"angaben": {}}))
        self.assertIsNone(gr._gateway_von(None))


if __name__ == "__main__":
    unittest.main()
