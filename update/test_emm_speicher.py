import json
import os
import shutil
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HIER, os.path.join(HIER, "..", "regler")]

from emm_speicher import Speicher          # noqa: E402
from emm.betrieb import speicher as anf    # noqa: E402
from emm.kern import speicherbetrieb       # noqa: E402

STICK = {"uuid": "aaaa-bbbb", "verwendbar": True}


def lies(pfad):
    with open(pfad, encoding="utf-8") as f:
        return json.load(f)


def schreibe(pfad, text):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w", encoding="utf-8") as f:
        f.write(text)


def text(pfad):
    with open(pfad, encoding="utf-8") as f:
        return f.read()


class Sticks(unittest.TestCase):
    """Ein gestellter Rechner: `mount` und `umount` verschieben den Inhalt eines Ordners, der den Stick darstellt."""
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(self.d + "/z/gui")
        os.makedirs(self.d + "/sys/data")
        self.inhalt = self.d + "/stick"
        os.makedirs(self.inhalt)
        self.da, self.mounts = True, {}
        ram = speicherbetrieb.RAM_ORDNER
        speicherbetrieb.RAM_ORDNER = self.d + "/ram"
        self.addCleanup(setattr, speicherbetrieb, "RAM_ORDNER", ram)
        self.zeit = [1000.0]
        self.mnt, self.mnt_s = self.d + "/mnt/stick", self.d + "/mnt/sicherung"
        self.s = Speicher(self.d + "/z", self.d + "/sys", self.run_, lambda: [STICK], self.d + "/stick.json",
                          {"daten": self.mnt, "sicherung": self.mnt_s}, self.d + "/run",
                          lambda u: self.da, lambda ort: self.mounts.get(ort), lambda: self.zeit[0])

    def run_(self, b, timeout=600):
        if b[0] == "mount":
            shutil.copytree(self.inhalt, b[-1], dirs_exist_ok=True)
            self.mounts[b[-1]] = ["rw"]
        if b[0] == "umount":
            shutil.rmtree(self.inhalt)
            shutil.copytree(b[-1], self.inhalt)
            shutil.rmtree(b[-1])
            os.makedirs(b[-1])
            self.mounts.pop(b[-1], None)
        return ""

    def anfordern(self, art="einrichten", rolle="daten"):
        anf.anfordern("aaaa-bbbb", [STICK], self.d + "/z", art=art, rolle=rolle)
        self.s.durchlauf()
        return anf.status(self.d + "/z")

    def takt(self):
        self.zeit[0] += 11
        self.s.betrieb()
        try:
            return lies(self.d + "/run/speicher.json")
        except OSError:
            return None

    def test_einrichten_und_betrieb(self):
        self.assertTrue(self.anfordern()["ok"])
        self.assertEqual(lies(self.inhalt + "/emmstick.json"), {"emm": 1, "rolle": "daten"})
        s = self.takt()
        self.assertEqual((s["stick"], s["stunden"]), ({"daten": "ok"}, False))
        self.assertTrue(s["roh"].endswith("roh"))

    def test_fremde_dateien_werden_nicht_angefasst(self):
        schreibe(self.inhalt + "/urlaub.jpg", "")
        self.assertFalse(self.anfordern()["ok"])
        self.assertEqual(os.listdir(self.inhalt), ["urlaub.jpg"])
        self.assertFalse(os.path.exists(self.d + "/stick.json"))

    def test_rolle_wird_nicht_still_geaendert(self):
        self.assertTrue(self.anfordern(rolle="sicherung")["ok"])
        self.assertFalse(self.anfordern(rolle="daten")["ok"])

    def test_stick_gezogen_und_zurueck(self):
        self.anfordern()
        self.takt()
        self.da = False
        s = self.takt()
        self.assertEqual((s["stick"], s["stunden"]), ({"daten": "fehlt"}, True))
        schreibe(self.d + "/ram/pro_2026-12-20_10.jsonl", "a\n")
        self.da = True
        self.assertFalse(self.takt()["stunden"])                      # erst umschalten ...
        self.assertTrue(os.path.exists(self.d + "/ram/pro_2026-12-20_10.jsonl"))
        self.takt()                                                   # ... einen Takt später nachziehen
        self.assertEqual(os.listdir(self.d + "/ram"), [])
        self.assertEqual(text(self.mnt + "/roh/pro_2026-12-20_10.jsonl"), "a\n")

    def test_nur_lesbar_gilt_als_fehler_bis_zum_abziehen(self):
        self.anfordern()
        self.takt()
        self.mounts[self.mnt] = ["ro"]
        self.assertEqual(self.takt()["stick"], {"daten": "fehler"})
        self.mounts[self.mnt] = ["rw"]
        self.assertEqual(self.takt()["stick"], {"daten": "fehler"})
        self.da = False
        self.takt()
        self.da = True
        self.assertEqual(self.takt()["stick"], {"daten": "ok"})

    def test_entfernen(self):
        self.anfordern()
        self.takt()
        self.assertTrue(self.anfordern("entfernen")["ok"])
        self.assertEqual(self.mounts, {})
        self.assertIsNone(self.takt())

    def test_einspielen_vom_sicherungsstick(self):
        self.anfordern(rolle="sicherung")
        self.takt()
        schreibe(self.mnt_s + "/data/konfig/anlage.json", "neu")
        schreibe(self.d + "/sys/data/konfig/anlage.json", "alt")
        self.assertTrue(self.anfordern("einspielen", "sicherung")["ok"])
        self.assertEqual(text(self.d + "/sys/data/konfig/anlage.json"), "neu")
        self.assertEqual(text(self.d + "/sys/data/konfig.vor-einspielen/anlage.json"), "alt")

    def test_nur_verwendbare_laufwerke(self):
        with self.assertRaises(anf.SpeicherFehler):
            anf.anfordern("cccc-dddd", [STICK], self.d + "/z")


if __name__ == "__main__":
    unittest.main()
