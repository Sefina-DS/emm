"""Ein gefundenes Gateway lässt sich aufnehmen, ohne ihm eine Funktion zu geben."""
import shutil
import tempfile
import unittest

from emm.kern import geraeteregister as gr


class Aufnehmen(unittest.TestCase):
    def setUp(self):
        self.daten = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.daten, True)

    def test_aufnehmen_zeigt_das_geraet_als_eingebunden(self):
        gr.funde_eintragen(self.daten, gr.funde_modbus({"ip": "192.0.2.200", "typ": "Testzaehler", "seriennr": "T1",
                                                        "teilgeraete": [{"unit": 20, "typ": "pvinverter", "beschreibung": "PV", "angebot": ["erzeuger"]}]}))
        kopf = "modbus-zaehler:T1"
        self.assertFalse(next(g for g in gr.geraete(self.daten) if g["schluessel"] == kopf)["eingerichtet"])
        gr.aufnehmen(self.daten, kopf)
        nach = {g["schluessel"]: g for g in gr.geraete(self.daten)}
        self.assertTrue(nach[kopf]["eingerichtet"])
        self.assertFalse(any(f["eingerichtet"] for f in nach[kopf]["funktionen"]))
        self.assertFalse(nach["gateway:T1:20:pvinverter"]["eingerichtet"])
        gr.entfernen(self.daten, kopf)
        self.assertNotIn(kopf, [g["schluessel"] for g in gr.geraete(self.daten)])

    def test_netzzaehler_am_gateway_behaelt_dessen_namen(self):
        gr.funde_eintragen(self.daten, gr.funde_modbus({"ip": "192.0.2.200", "typ": "Testgateway", "seriennr": "T2"}))
        kopf = "modbus-zaehler:T2"
        vorher = next(g for g in gr.geraete(self.daten) if g["schluessel"] == kopf)["name"]
        gr.einrichten(self.daten, kopf, "netzzaehler")
        self.assertEqual(next(g for g in gr.geraete(self.daten) if g["schluessel"] == kopf)["name"], vorher)

    def test_unbekanntes_geraet_wird_abgelehnt(self):
        with self.assertRaises(gr.RegisterFehler):
            gr.aufnehmen(self.daten, "gibt-es-nicht")


if __name__ == "__main__":
    unittest.main()
