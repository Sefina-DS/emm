"""Einspeisegrenze für den Regler einer DTU: offen, solange der Speicher Platz hat."""
import datetime
import json
import os
import tempfile
import time
import unittest

from emm.kern import einspeisung


class SolangeSpeicherPlatz(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = t.name
        self.t = time.time()
        os.makedirs(os.path.join(self.d, "konfig"))
        os.makedirs(os.path.join(self.d, "poll"))
        self.konfig({"anteile": {}, "fest_w": 75, "solange_speicher_platz": {"wert_w": 1500, "voll_prozent": 95, "ohne": ["DC"]}})

    def konfig(self, k):
        with open(os.path.join(self.d, "konfig", "einspeisung.json"), "w", encoding="utf-8") as f:
            json.dump(k, f)

    def akku(self, alter=0, **soc):
        tag = datetime.date.fromtimestamp(self.t).isoformat()
        with open(os.path.join(self.d, "poll", "akku_%s.jsonl" % tag), "w", encoding="utf-8") as f:
            f.write(json.dumps({"ts": self.t - alter, "akkus": [{"name": n, "soc": s} for n, s in soc.items()]}) + "\n")

    def wert(self):
        return einspeisung.fuer_fremdregler_w(self.d, self.t)

    def test_platz_oeffnet_voll_drosselt(self):
        self.akku(A=40, DC=100)
        self.assertEqual(1500, self.wert())
        self.akku(A=96, DC=10)                       # nur noch der nicht beachtete hat Platz
        self.assertEqual(75, self.wert())

    def test_ohne_frischen_ladestand_gilt_die_feste_grenze(self):
        self.assertEqual(75, self.wert())
        self.akku(alter=600, A=40)
        self.assertEqual(75, self.wert())
        self.akku(A=None)
        self.assertEqual(75, self.wert())

    def test_ohne_regel_wie_bisher_und_andere_rechnungen_unveraendert(self):
        self.akku(A=40)
        self.assertEqual(75, einspeisung.wirksam_w(self.d, self.t))
        self.konfig({"anteile": {}, "fest_w": 75})
        self.assertEqual(75, self.wert())

    def test_speichern_behaelt_die_regel(self):
        einspeisung.speichern(self.d, {}, 200)
        self.assertEqual(1500, einspeisung.lesen(self.d)["solange_speicher_platz"]["wert_w"])
        self.assertEqual(200, einspeisung.lesen(self.d)["fest_w"])


if __name__ == "__main__":
    unittest.main()
