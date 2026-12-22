"""Die private Konfiguration der Referenzanlage (`konfig_referenzanlage_PRIVAT.toml`, nicht im öffentlichen Repo) muss bis auf die Adressen der Vorgabe entsprechen.
Ohne die Datei (zum Beispiel im öffentlichen Repo) wird der Test übersprungen."""
import dataclasses
import os
import sys
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))

from emm.kern import konfig                                                      # noqa: E402

PFAD = os.path.join(HIER, "..", "konfig_referenzanlage_PRIVAT.toml")


@unittest.skipUnless(os.path.exists(PFAD), "private Konfiguration nicht vorhanden")
class ReferenzanlageTest(unittest.TestCase):
    def test_gleich_bis_auf_die_adressen(self):
        a, b = konfig.vorgabe(), konfig.laden(PFAD)
        self.assertEqual([g.name for g in a.geraete], [g.name for g in b.geraete])
        for x, y in zip(a.geraete, b.geraete):
            self.assertEqual(dataclasses.replace(x, host=""), dataclasses.replace(y, host=""))
        self.assertEqual(dataclasses.replace(a, geraete=()), dataclasses.replace(b, geraete=()))

    def test_vorgabe_zeigt_nur_dokumentationsadressen(self):
        for g in konfig.vorgabe().geraete:
            self.assertTrue(g.host.startswith("192.0.2."), g.host)


if __name__ == "__main__":
    unittest.main()
