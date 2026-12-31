import os
import shutil
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
sys.path.insert(0, os.path.join(HIER, "..", "regler"))

import emm_journal                                                  # noqa: E402


class Auszug(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)
        self.t, self.stick, self.befehle = 1000.0, True, []

        def run(args):
            self.befehle.append(args)
            return 0, "2026-12-31T10:00:00 h x[1]: Warnung\n"
        self.a = emm_journal.Auszug(stick=self.w, zeiger=os.path.join(self.w, "zeiger"), run=run, jetzt=lambda: self.t, eingehaengt=lambda p: self.stick)

    def test_stuendlich_auf_den_stick(self):
        self.a.faellig()
        self.assertEqual(self.befehle, [])
        self.t += 3600
        self.a.faellig()
        self.assertEqual(self.a.schreiben(), 1)
        ordner = os.path.join(self.w, emm_journal.ORDNER)
        with open(os.path.join(ordner, os.listdir(ordner)[0]), encoding="utf-8") as f:
            self.assertEqual(f.read().count("Warnung"), 2)
        self.assertIn("warning", self.befehle[0])

    def test_ohne_stick_nichts(self):
        self.stick = False
        self.assertEqual(self.a.schreiben(), 0)
        self.assertEqual(self.befehle, [])


if __name__ == "__main__":
    unittest.main()
