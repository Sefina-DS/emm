"""Fertige Tage der Statistik: die Aufzeichnung eines Geräts heißt nicht immer wie seine Geräteart."""
import gzip
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from emm.kern import wiedergabe                             # noqa: E402
from emm.oberflaeche import gui                               # noqa: E402


class VollstaendigeTage(unittest.TestCase):
    def test_wlan_stick_und_erzeugerzaehler(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "poll"))
            for name in ("opendtu", "wlanstick", "erzeugerzaehler", "zaehler"):
                open(os.path.join(d, "poll", name + "_2020-01-01.jsonl.gz"), "w").close()
            arten = ["opendtu", "http-stick", "modbus-zaehler"]
            with mock.patch.object(gui.modell, "arten_der_anlage", return_value=arten), mock.patch.object(gui.w, "netzquelle", return_value="extern"):
                self.assertEqual(gui._stat_vollstaendige_tage(d), ["2020-01-01"])

    def test_gepackte_tagesdatei_wird_gelesen(self):
        with tempfile.TemporaryDirectory() as d:
            pfad = os.path.join(d, "x.jsonl")
            with gzip.open(pfad + ".gz", "wb") as f:
                f.write(b"a\nb\n")
            self.assertEqual(wiedergabe._ab_stand(pfad, 0), (b"a\nb\n", 4, False))
            self.assertEqual(wiedergabe._ab_stand(pfad, 4), (b"", 4, False))
            self.assertIsNone(wiedergabe._ab_stand(os.path.join(d, "fehlt.jsonl"), 0))


if __name__ == "__main__":
    unittest.main()
