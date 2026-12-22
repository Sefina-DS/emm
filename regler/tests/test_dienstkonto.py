"""Wächter: Die ausgelieferten Units laufen nur als `emm` (oder root), und kein Programm hängt an einem persönlichen Home-Ordner."""
import glob
import os
import unittest

WURZEL = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
ORDNER = ["kommunikator", os.path.join("regler", "systemd"), "poller", "sicherung", "watchdog", "logpflege", "update"]


def _dateien(muster):
    for o in ORDNER:
        for f in sorted(glob.glob(os.path.join(WURZEL, o, muster))):
            yield f


def _code_zeilen(pfad):
    with open(pfad, encoding="utf-8", errors="replace") as f:
        return [z for z in f.read().splitlines() if not z.lstrip().startswith("#")]


@unittest.skipUnless(os.path.isdir(os.path.join(WURZEL, "poller")), "Paketordner nicht vorhanden")
class Dienstkonto(unittest.TestCase):
    def test_units_laufen_nur_als_emm_oder_root(self):
        units = list(_dateien("*.service")) + list(_dateien("*.timer"))
        self.assertGreater(len(units), 5)
        for u in units:
            for z in _code_zeilen(u):
                if z.strip().startswith("User="):
                    self.assertIn(z.strip(), ("User=emm", "User=root"), u)
                self.assertNotIn("/home/", z, u)

    def test_programme_nutzen_keinen_pfad_in_einem_home(self):
        for muster in ("*.py", "*.sh"):
            for f in _dateien(muster):
                if os.path.basename(f).startswith("test_"):
                    continue
                for z in _code_zeilen(f):
                    self.assertNotRegex(z, r"/home/[a-z]", f)


if __name__ == "__main__":
    unittest.main()
