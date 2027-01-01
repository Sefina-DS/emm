"""Überwachung im Gerätefenster: Schreibfreigabe nur solange nötig, geschaltet wird nur auf Wunsch."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.betrieb import regler_ampel            # noqa: E402
from emm.kern import anlage, verbindungen       # noqa: E402


class Ueberwachung(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.ordner = os.path.join(self.d, "komm")
        os.makedirs(os.path.join(self.d, "konfig"))
        os.makedirs(self.ordner)
        anlage._speichere(self.d, {"version": 1, "wechselrichter": [{"schluessel": "S1", "art": "pro", "name": "PRO",
                                   "transport": {"art": "rs485", "aktiv": True, "adapter": "A1", "baud": 19200, "adresse": 1}}]})
        self.lauf = os.path.join(self.d, "lauf").replace("\\", "/")
        with open(os.path.join(self.ordner, "x.toml"), "w", encoding="utf-8") as f:
            f.write('transport = "rs485"\nport = "x"\nlauf = "%s"\n[[geraet]]\nname = "pro"\ntreiber = "solax"\nart = "pro"\n' % self.lauf)

    def setzen(self, an, antwort):
        auftraege = []

        def senden(lauf, kennung, auftrag, warte_s):
            auftraege.append((auftrag["parameter"], set(verbindungen.regler_auswahl(self.d))))
            return {"ok": True, "an": antwort, "ergebnis": "x"}

        r = regler_ampel.ueberwachung_setzen(self.d, "S1", an, self.ordner, bereit_fn=lambda n: (True, ""), senden=senden)
        return r, auftraege

    def test_einschalten_haelt_die_freigabe(self):
        r, a = self.setzen(True, True)
        self.assertTrue(r["ok"])
        self.assertEqual(a, [({"an": True}, {"pro"})])
        self.assertEqual(verbindungen.regler_auswahl(self.d), {"pro"})
        self.assertTrue(regler_ampel.ueberwachung_stand(self.d, "S1", self.ordner)["an"])

    def test_ausschalten_nimmt_die_freigabe_zurueck(self):
        self.setzen(True, True)
        _, a = self.setzen(False, False)
        self.assertEqual(a[0][0], {"an": False})
        self.assertEqual(verbindungen.regler_auswahl(self.d), set())

    def test_nur_lesen_schaltet_nichts(self):
        _, a = self.setzen(None, False)
        self.assertEqual(a[0][0], {})
        self.assertEqual(verbindungen.regler_auswahl(self.d), set())

    def test_unbekanntes_geraet(self):
        self.assertFalse(regler_ampel.ueberwachung_setzen(self.d, "gibtsnicht", True, self.ordner)["ok"])


if __name__ == "__main__":
    unittest.main()
