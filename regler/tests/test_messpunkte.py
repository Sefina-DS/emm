"""Zähler im Haus: einbinden, Abgrenzung zum Netzzähler, Lesen und Anzeigen."""
import datetime
import json
import os
import tempfile
import time
import unittest

from emm.hersteller.gavazzi import lesen as gavazzi
from emm.hersteller.shelly import lesen as shelly
from emm.kern import anlage, messpunkte, speicherorte
from emm.kern import geraeteregister as gr


class Messpunkte(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.daten = tmp.name
        anlage._speichere(self.daten, anlage._leer())
        gr.funde_eintragen(self.daten, gr.funde_modbus({"ip": "192.0.2.200", "typ": "Testzaehler", "seriennr": "T2"}))
        self.k = "modbus-zaehler:T2"
        self.quellen = {"anlage": anlage._pfad(self.daten)}

    def eintrag(self):
        return next(g for g in gr.geraete(self.daten) if g["schluessel"] == self.k)

    def test_einbinden_ohne_netzzaehler_zu_werden(self):
        gr.messpunkt_setzen(self.daten, self.k, True)
        self.assertTrue(self.eintrag()["messpunkt"])
        self.assertFalse(anlage.lade(self.daten).get("netzzaehler"))
        self.assertEqual([g["art"] for g in gavazzi.geraete(self.quellen)], [gavazzi.ART_MESS])

    def test_netzzaehler_oder_zaehler_im_haus(self):
        gr.messpunkt_setzen(self.daten, self.k, True)
        anlage.netzzaehler_waehlen(self.daten, "modbus:T2", ["modbus:T2"])
        self.assertFalse(messpunkte.liste(self.daten))
        with self.assertRaises(anlage.AnlageFehler):
            messpunkte.setzen(self.daten, "modbus:T2", "x")

    def test_ausbinden(self):
        gr.messpunkt_setzen(self.daten, self.k, True)
        gr.messpunkt_setzen(self.daten, self.k, False)
        self.assertFalse(self.eintrag()["messpunkt"])

    def test_unbekannte_quelle(self):
        with self.assertRaises(anlage.AnlageFehler):
            messpunkte.setzen(self.daten, "shelly:192.0.2.9", "x")

    def test_wert_aus_der_aufzeichnung(self):
        gr.messpunkt_setzen(self.daten, self.k, True)
        pfad = speicherorte.datei(self.daten, "messpunkt", datetime.date.today().isoformat())
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "dev": "messpunkt", "messpunkt": "modbus:T2", "netz_w": 412.4}) + "\n")
        self.assertEqual(messpunkte.werte(self.daten)["modbus:T2"]["w"], 412)

    def test_eigene_kugel_wird_vom_haus_abgezogen(self):
        gr.messpunkt_setzen(self.daten, self.k, True)
        self.assertEqual(messpunkte.eigene(self.daten), [])
        messpunkte.einstellen(self.daten, "modbus:T2", True)
        gr.messpunkt_setzen(self.daten, self.k, True)                  # erneutes Einbinden behält die Wahl
        self.assertEqual([b["w"] for b in messpunkte.eigene(self.daten)], [None])
        self.assertEqual(messpunkte.vom_haus(900, [{"w": 400}, {"w": None}]), 500)
        self.assertEqual(messpunkte.vom_haus(100, [{"w": 400}]), 0)
        self.assertIsNone(messpunkte.vom_haus(None, [{"w": 400}]))

    def test_shelly_wird_im_normalen_takt_gelesen(self):
        anlage.shelly_zaehler_hinzufuegen(self.daten, "192.0.2.50", "Werkstatt")
        messpunkte.setzen(self.daten, "shelly:192.0.2.50", "Werkstatt")
        self.assertEqual([g["art"] for g in shelly.geraete(self.quellen)], ["messpunkt"])
        anlage.zaehler_entfernen(self.daten, "shelly", "192.0.2.50")
        self.assertFalse(messpunkte.liste(self.daten))


if __name__ == "__main__":
    unittest.main()
