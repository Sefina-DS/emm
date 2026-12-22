import json
import os
import tempfile
import unittest

from emm.betrieb import watchdog_konfig as K


class Konfig(unittest.TestCase):
    def setUp(self):
        self.p = os.path.join(tempfile.mkdtemp(), "e.json")

    def test_ohne_datei_vorgaben(self):
        self.assertEqual(K.lade(self.p), K.vorgaben())

    def test_speichern_und_laden_teilweise(self):
        k, f = K.speichern({"daten": {"ausfall_s": 120}, "tunnel": {"aktiv": False}}, self.p)
        self.assertEqual(f, [])
        g = K.lade(self.p)
        self.assertEqual((g["daten"]["ausfall_s"], g["tunnel"]["aktiv"], g["wlan"]["schritt1_s"]), (120, False, 20))

    def test_grenzen_werden_abgelehnt_und_nichts_geschrieben(self):
        for neu in ({"daten": {"ausfall_s": 5}}, {"allgemein": {"max_neustarts": 50}}, {"wlan": {"pruef_s": "abc"}},
                    {"allgemein": {"trockenlauf": "ja"}}, {"daten": {"pfad": "/mnt/../etc"}}, {"daten": {"pfad": "relativ"}},
                    {"wlan": {"schnittstelle": "wlan0; reboot"}}, {"wlan": {"ziel": "kein.ip"}}, {"unbekannt": {}}, {"daten": {"gibtsnicht": 1}}):
            _, f = K.speichern(neu, self.p)
            self.assertTrue(f, neu)
        self.assertFalse(os.path.exists(self.p))

    def test_stufen_muessen_aufsteigen(self):
        _, f = K.speichern({"wlan": {"schritt1_s": 100, "schritt2_s": 50}}, self.p)
        self.assertTrue(f)
        _, f = K.speichern({"tunnel": {"dns_s": 900, "wg_neu_s": 300}}, self.p)
        self.assertTrue(f)

    def test_ungueltige_datei_wird_durch_vorgabe_ersetzt(self):
        with open(self.p, "w") as fh:
            json.dump({"daten": {"ausfall_s": 1, "pruef_s": 30}, "wlan": {"schritt1_s": 500, "schritt2_s": 40}, "allgemein": "kaputt"}, fh)
        k = K.lade(self.p)
        self.assertEqual((k["daten"]["ausfall_s"], k["daten"]["pruef_s"]), (90, 30))      # ungültiger Wert -> Vorgabe, gültiger bleibt
        self.assertEqual(k["wlan"], K.vorgaben()["wlan"])                                    # widersprüchliche Stufen -> Vorgabe der Gruppe
        with open(self.p, "w") as fh:
            fh.write("{kein json")
        self.assertEqual(K.lade(self.p), K.vorgaben())

    def test_schema_fuer_die_oberflaeche(self):
        s = K.schema_json()
        self.assertEqual([g["id"] for g in s], ["allgemein", "daten", "daten2", "sd", "wlan", "lan", "tunnel"])
        self.assertTrue(all("key" in f and "typ" in f for g in s for f in g["felder"]))

    def test_zustand_lesen(self):
        self.assertIsNone(K.zustand_lesen(self.p + ".fehlt"))


if __name__ == "__main__":
    unittest.main()
