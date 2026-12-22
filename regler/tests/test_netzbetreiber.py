"""Reiter Netzbetreiber: Seite, Daten, Geräte speichern und löschen. Nichts wird geschaltet."""
import http.server
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from emm.kern import netzgrenze
from emm.oberflaeche import gui

WP = {"name": "Wärmepumpe", "kategorie": "waermepumpe", "stellweg": "leistung", "steuve": True, "anschluss_w": 7000, "min_w": 1500}


class Netzbetreiber(unittest.TestCase):
    def setUp(self):
        self.ordner = tempfile.TemporaryDirectory()
        daten = self.ordner.name
        self.handler = type("H", (gui.Handler,), {"daten": daten, "anmeldung": False})
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.ordner.cleanup()

    def ruf(self, pfad, daten=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.srv.server_address[1], pfad), data=None if daten is None else json.dumps(daten).encode())
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def stand(self):
        return json.loads(self.ruf("/api/netzbetreiber")[1])

    def test_seite_und_leerer_stand(self):
        self.assertIn("Netzbetreiber", self.ruf("/netzbetreiber")[1])
        s = self.stand()
        self.assertEqual((s["grenze_w"], s["quellen"], s["geraete"], s["nachweis"]), (None, [], [], []))
        self.assertEqual(self.ruf("/api/netzbetreiber/nachweis"), (200, ""))

    def test_geraet_anlegen_aendern_loeschen(self):
        self.assertEqual(self.ruf("/api/netzbetreiber/geraet", {"geraet": WP})[0], 200)
        code, text = self.ruf("/api/netzbetreiber/geraet", {"geraet": WP})
        self.assertEqual((code, json.loads(text)["fehler"]), (400, "Der Name ist schon vergeben"))
        self.assertEqual(self.ruf("/api/netzbetreiber/geraet", {"geraet": dict(WP, name="Pumpe"), "alt": "Wärmepumpe"})[0], 200)
        self.assertEqual([g["name"] for g in self.stand()["geraete"]], ["Pumpe"])
        self.assertEqual(self.ruf("/api/netzbetreiber/geraet", {"geraet": dict(WP, anschluss_w=0)})[0], 400)
        self.assertEqual(self.ruf("/api/netzbetreiber/entfernen", {"name": "Pumpe"})[0], 200)
        self.assertEqual(self.stand()["geraete"], [])

    def test_ohne_anmeldung_wird_nichts_gespeichert(self):
        self.handler.anmeldung = True
        self.assertEqual(self.ruf("/api/netzbetreiber/geraet", {"geraet": WP})[0], 401)
        self.assertEqual(netzgrenze.geraete_lesen(self.handler.daten), ([], []))

    def test_ski_eintragen_und_trennen(self):
        daten = self.handler.daten
        self.assertEqual(self.ruf("/api/netzbetreiber/ski", {"ski": "zu kurz"})[0], 400)
        self.assertEqual(self.ruf("/api/netzbetreiber/ski", {"ski": "ABCD " * 10})[0], 200)
        e = self.stand()["eebus"]
        self.assertEqual((e["ski_steuerbox"], e["an"]), ("abcd" * 10, False))
        os.makedirs(os.path.join(daten, "konfig", "eebus"))
        with open(os.path.join(daten, "konfig", "eebus", "kopplung.json"), "w") as f:
            json.dump({"ski": "1" * 40}, f)
        self.assertEqual(self.stand()["eebus"]["gekoppelt"], {"ski": "1" * 40})
        self.assertEqual(self.ruf("/api/netzbetreiber/trennen", {})[0], 200)
        e = self.stand()["eebus"]
        self.assertEqual((e["ski_steuerbox"], e["gekoppelt"]), ("", None))
        self.assertTrue(os.path.exists(os.path.join(daten, "konfig", "eebus", "trennen")))

    def test_qr_und_kopplung_nur_angemeldet(self):
        self.handler.anmeldung = True
        self.assertEqual(self.ruf("/api/netzbetreiber/qr")[0], 401)
        self.assertEqual(self.ruf("/api/netzbetreiber/ski", {"ski": "1" * 40})[0], 401)
        self.assertEqual(self.ruf("/api/netzbetreiber/trennen", {})[0], 401)

    def test_kaputte_datei_wird_nicht_ueberschrieben(self):
        os.makedirs(os.path.join(self.handler.daten, "konfig"))
        pfad = os.path.join(self.handler.daten, "konfig", netzgrenze.GERAETE_DATEI)
        with open(pfad, "w") as f:
            f.write("{")
        self.assertEqual(self.ruf("/api/netzbetreiber/geraet", {"geraet": WP})[0], 400)
        with open(pfad) as f:
            self.assertEqual(f.read(), "{")


if __name__ == "__main__":
    unittest.main()
