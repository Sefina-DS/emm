import json
import os
import shutil
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.hersteller.growatt import lesen, schreibweg, stick
from emm.kern import anlage, geraeteregister as gr, modbus_suche
from tests.test_opendtu_suche import _server

STATUS = {"Hostname": "Growatt", "InverterStatus": 1, "InputPower": 810.2, "OutputPower": 798.1, "Mac": "02:00:00:00:00:01", "PV1Voltage": 376.4, "PV1InputCurrent": 1.3,
          "PV1InputPower": 494, "PV1EnergyToday": 0.6, "PV2Voltage": 380.6, "PV2InputCurrent": 1.2, "PV2InputPower": 461, "L1ThreePhaseGridVoltage": 229.3,
          "L1ThreePhaseGridOutputCurrent": 1.3, "L1ThreePhaseGridOutputPower": 298, "TodayGenerateEnergy": 1.4, "TotalGenerateEnergy": 29917.2, "InverterTemperature": 46}


class TestStick(unittest.TestCase):
    def test_suche_findet_und_richtet_ein(self):
        srv = _server({"/status": STATUS})
        alt = stick.PORT
        stick.PORT = srv.server_address[1]
        daten = tempfile.mkdtemp()
        try:
            self.assertIn(stick.erkennen, modbus_suche.HTTP_PROBEN)
            fund = dict(stick.erkennen("127.0.0.1"), ip="127.0.0.1")
            self.assertEqual((fund["eingaenge"], fund["mac"]), (2, STATUS["Mac"]))
            funde = gr.funde_http(fund)
            self.assertEqual([f["schluessel"] for f in funde], ["http-stick:%s" % STATUS["Mac"]])
            gr.funde_eintragen(daten, funde)
            gr.einrichten(daten, funde[0]["schluessel"], "erzeuger", name="Dach")
            w = anlage.lade(daten)["wechselrichter"][0]
            self.assertEqual((w["art"], len(w["eingaenge"])), ("http-stick", 2))
            self.assertEqual(anlage.dienst_soll(w), "emm-kommunikator@stick-http-01")
            g = lesen.geraete({"anlage": os.path.join(daten, "konfig", "anlage.json")})[0]
            self.assertEqual((g["name"], lesen.pfad(g)), ("Dach", "/status"))
        finally:
            stick.PORT = alt
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(daten, ignore_errors=True)

    def test_andere_antwort_ist_kein_stick(self):
        srv = _server({"/status": {"uptime": 1}})
        alt = stick.PORT
        stick.PORT = srv.server_address[1]
        try:
            self.assertIsNone(stick.erkennen("127.0.0.1"))
        finally:
            stick.PORT = alt
            srv.shutdown()
            srv.server_close()

    def test_zeile(self):
        e = lesen.eintrag({"name": "Dach"}, STATUS)
        self.assertEqual((e["w"], e["wh"], e["heute_wh"], e["erreichbar"]), (798.1, 29917200.0, 1400.0, True))
        self.assertEqual(e["eingaenge"][0], {"w": 494, "v": 376.4, "a": 1.3, "heute_wh": 600.0})
        self.assertEqual(e["phasen"], [{"w": 298, "v": 229.3, "a": 1.3}])
        self.assertEqual(lesen.eintrag({"name": "Dach"}, None, "timeout")["fehler"], "timeout")
        self.assertIn("fehler", lesen.eintrag({"name": "Dach"}, {}))


class TestBegrenzen(unittest.TestCase):
    """Simulierte Schreibseite des Sticks: kein echtes Gerät."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.reg, self.abweisen, self.t = 100, 0, 1000.0

        def sende(ip, op, wert):
            if op == "W":
                if self.abweisen:
                    self.abweisen -= 1
                    return "Writing holding register 3 to a value of %d failed" % wert
                self.reg = wert
                return "Wrote"
            return "Read 16b holding register 3 with value %d" % self.reg
        alt = schreibweg._sende
        schreibweg._sende = sende
        self.addCleanup(setattr, schreibweg, "_sende", alt)
        schreibweg._gestartet.add(self.d)

    def k(self, regelbar=True):
        g = {"schluessel": "s", "name": "Dach", "ip": "192.0.2.5", "regelbar": regelbar}
        return types.SimpleNamespace(geraet=g, geraete={"s": g}, daten=self.d, jetzt=lambda: self.t, schlaf=lambda s: None, von="test")

    def test_ohne_freigabe_wird_nie_geschrieben(self):
        r = schreibweg.auftrag("einstellung", {"grenze_prozent": 5, "dauer_s": 60}, self.k(False))
        self.assertFalse(r["ok"])
        self.assertEqual(self.reg, 100)

    def test_abweisung_wird_wiederholt_und_nach_ablauf_zurueckgestellt(self):
        self.abweisen = 1
        self.assertTrue(schreibweg.auftrag("einstellung", {"grenze_prozent": 5, "dauer_s": 60}, self.k())["ok"])
        self.assertEqual(self.reg, 5)
        schreibweg.nachlauf(self.k())
        self.assertEqual(self.reg, 5)
        self.t += 61
        schreibweg.nachlauf(self.k())
        self.assertEqual((self.reg, schreibweg.stand(self.d)), (100, {}))

    def test_entzug_der_freigabe_und_neustart_stellen_zurueck(self):
        schreibweg.auftrag("einstellung", {"grenze_prozent": 30, "dauer_s": 600}, self.k())
        schreibweg.nachlauf(self.k(False))
        self.assertEqual(self.reg, 100)
        schreibweg.auftrag("einstellung", {"grenze_prozent": 30, "dauer_s": 600}, self.k())
        schreibweg._gestartet.discard(self.d)
        schreibweg.nachlauf(self.k())
        self.assertEqual(self.reg, 100)


if __name__ == "__main__":
    unittest.main()
