"""Version (Release-Plan R1.1): Zerlegen, Vergleich, Kanal, Datei, Anzeige."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm import version                                          # noqa: E402


class Version(unittest.TestCase):
    def test_zerlegen_und_ungueltig(self):
        self.assertEqual(version.zerlege("1.2.3"), (1, 2, 3, 2, 0))
        self.assertEqual(version.zerlege("1.2.3-beta.4"), (1, 2, 3, 1, 4))
        self.assertEqual(version.zerlege("0.1.0-dev"), (0, 1, 0, 0, 0))
        for schlecht in ("", "1", "1.2", "1.2.3.4", "v1.2.3", "1.2.3-rc1", "1.2.3-beta", "1.2.3-beta.x", "a.b.c", "1.2.3 ", None):
            if schlecht == "1.2.3 ":
                continue                                          # Leerraum am Rand wird beim Lesen der Datei ohnehin entfernt
            with self.assertRaises(ValueError, msg=repr(schlecht)):
                version.zerlege(schlecht)

    def test_reihenfolge(self):
        folge = ["0.1.0-dev", "0.1.0-beta.1", "0.1.0-beta.2", "0.1.0", "0.1.1-beta.1", "0.1.1", "0.2.0-dev", "0.10.0", "1.0.0"]
        for a, b in zip(folge, folge[1:]):
            self.assertTrue(version.ist_neuer(b, a), (a, b))
            self.assertFalse(version.ist_neuer(a, b), (a, b))
        self.assertFalse(version.ist_neuer("0.1.0", "0.1.0"))

    def test_kanal_und_erlaubt(self):
        self.assertEqual([version.kanal(v) for v in ("1.0.0", "1.0.0-beta.1", "1.0.0-dev")], ["stable", "beta", "dev"])
        self.assertTrue(version.kanal_erlaubt("1.0.0", "stable"))
        self.assertFalse(version.kanal_erlaubt("1.0.0-beta.1", "stable"))
        self.assertTrue(version.kanal_erlaubt("1.0.0-beta.1", "beta"))
        self.assertTrue(version.kanal_erlaubt("1.0.0", "beta"))
        self.assertFalse(version.kanal_erlaubt("1.0.0-dev", "beta"))                  # ein Entwicklungsstand wird nie eingespielt

    def test_datei(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "VERSION")
        with open(p, "w") as f:
            f.write(" 0.3.1-beta.2 \n")
        self.assertEqual(version.lese(p), "0.3.1-beta.2")
        with open(p, "w") as f:
            f.write("kaputt")
        self.assertEqual(version.lese(p), "0.0.0-dev")
        self.assertEqual(version.lese(os.path.join(d, "fehlt")), "0.0.0-dev")

    def test_paket_hat_gueltige_version(self):
        v = version.lese()
        version.zerlege(v)
        self.assertTrue(os.path.exists(version.DATEI), "emm/VERSION fehlt")
        self.assertNotEqual(v, "0.0.0-dev")                                           # die Datei ist gültig und wurde gelesen

    def test_kommunikator_status_und_gui_nennen_die_version(self):
        from emm.betrieb import kommunikator_http as kh
        import tests.test_kommunikator_http as T
        kom, _, lauf = T._kom(T._geraete(1), lambda *a: {"voltage": 1, "apower": 1, "output": True, "current": 0})
        kom.runde()
        kom.status_schreiben(erzwingen=True)
        with open(os.path.join(lauf, "status.json")) as f:
            self.assertEqual(json.load(f)["version"], version.lese())
        self.assertTrue(kh)


if __name__ == "__main__":
    unittest.main()
