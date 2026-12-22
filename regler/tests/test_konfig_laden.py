"""Eigene Werte der Anlage kommen aus einer Konfigurationsdatei (`EMM_KONFIG`, `--konfig`, sonst `/etc/emm/konfig.toml`), nicht aus dem Code."""
import os
import sys
import tempfile
import unittest
from unittest import mock

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HIER, ".."))

from emm import __main__ as haupt                                                 # noqa: E402
from emm.kern import konfig                                                       # noqa: E402

TOML = """
[regler]
einspeise_grenze_w = 12345

[[geraet]]
name = "hybrid"
art = "hybrid"
nennleistung_w = 8000
kann_hauptregler = true
rueckfall_s = 15
min_vorgabe_w = -2000
max_vorgabe_w = 2000
host = "198.51.100.7"
port = "/dev/ttyUSB9"
"""


def _datei(inhalt=TOML):
    d = tempfile.mkdtemp()
    p = os.path.join(d, "konfig.toml")
    with open(p, "w", encoding="utf-8") as f:
        f.write(inhalt)
    return p


class KonfigLaden(unittest.TestCase):
    def test_ohne_datei_gilt_die_vorgabe(self):
        with mock.patch.dict(os.environ, {konfig.ENV_KONFIG: ""}):
            self.assertIsNone(konfig.konfig_pfad())
            self.assertEqual(konfig.standard_konfig(), konfig.vorgabe())

    def test_umgebungsvariable_ueberschreibt_die_vorgabe(self):
        with mock.patch.dict(os.environ, {konfig.ENV_KONFIG: _datei()}):
            k = konfig.standard_konfig()
        self.assertEqual(k.einspeise_grenze_w, 12345)
        self.assertEqual([g.name for g in k.geraete], ["hybrid"])
        self.assertEqual(k.geraet("hybrid").host, "198.51.100.7")
        self.assertEqual(k.geraet("hybrid").port, "/dev/ttyUSB9")

    def test_genannte_aber_fehlende_datei_ist_ein_fehler(self):
        """Keine stillen Vorgaben: Geräte würden sonst mit den Beispieladressen laufen."""
        with mock.patch.dict(os.environ, {konfig.ENV_KONFIG: os.path.join(tempfile.mkdtemp(), "gibt_es_nicht.toml")}):
            with self.assertRaises(FileNotFoundError):
                konfig.standard_konfig()

    def test_standardpfad_wird_benutzt_wenn_die_datei_da_ist(self):
        p = _datei()
        env = {k: v for k, v in os.environ.items() if k != konfig.ENV_KONFIG}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(konfig, "KONFIG_PFAD_STANDARD", p):
            self.assertEqual(konfig.konfig_pfad(), p)
            self.assertEqual(konfig.standard_konfig().einspeise_grenze_w, 12345)
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(konfig, "KONFIG_PFAD_STANDARD", p + ".fehlt"):
            self.assertIsNone(konfig.konfig_pfad())

    def test_option_konfig_setzt_die_umgebung(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(konfig.ENV_KONFIG, None)
            self.assertEqual(haupt._konfig_option(["emm", "--konfig", "/x/y.toml", "gui", "--port", "80"]), ["emm", "gui", "--port", "80"])
            self.assertEqual(os.environ[konfig.ENV_KONFIG], "/x/y.toml")
            self.assertEqual(haupt._konfig_option(["emm", "--konfig=/a.toml", "prognose"]), ["emm", "prognose"])
            self.assertEqual(os.environ[konfig.ENV_KONFIG], "/a.toml")
            self.assertEqual(haupt._konfig_option(["emm", "gui"]), ["emm", "gui"])

    def test_private_beispieldatei_im_repo_enthaelt_keine_betreiberdaten(self):
        """Die Beispieldatei (falls vorhanden) nutzt nur Dokumentationsadressen."""
        p = os.path.join(HIER, "..", "regler.beispiel.toml")
        if not os.path.exists(p):
            self.skipTest("keine Beispieldatei")
        with open(p, encoding="utf-8") as f:
            self.assertNotIn("192.168.", f.read())


if __name__ == "__main__":
    unittest.main()
