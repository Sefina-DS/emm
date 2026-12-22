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

STICK = {"uuid": "aaaa-bbbb", "verwendbar": True}


class Umzug(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(self.d + "/z/gui")
        self.fstab = self.d + "/fstab"
        with open(self.fstab, "w") as f:
            f.write("proc /proc proc defaults 0 0\n")
        self.befehle, self.kaputt, self.fremd = [], None, False

    def run_(self, b, timeout=600):
        self.befehle.append(b)
        if self.kaputt and b == self.kaputt:
            raise OSError("kaputt")
        if b[0] == "mount" and b[1].startswith("UUID=") and self.fremd:
            open(b[2] + "/urlaub.jpg", "w").close()
        if b[0] == "umount" and self.fremd:
            os.remove(b[1] + "/urlaub.jpg")
        if "list-units" in b:
            return "emm-gui.service loaded active running\nemm-update.service loaded active running\n"
        return ""

    def helfer(self):
        anf.anfordern("aaaa-bbbb", [STICK], self.d + "/z")
        Speicher(self.d + "/z", "/mnt/emmdata", self.fstab, self.run_, lambda: [STICK]).durchlauf()
        return anf.status(self.d + "/z")

    def test_umzug(self):
        self.assertTrue(self.helfer()["ok"])
        self.assertIn("UUID=aaaa-bbbb /mnt/emmdata ext4", open(self.fstab).read())
        self.assertIn(["systemctl", "stop", "emm-gui.service"], self.befehle)
        self.assertEqual(self.befehle[-1], ["systemctl", "start", "emm-gui.service"])

    def test_fremde_dateien_werden_nicht_angefasst(self):
        self.fremd = True
        self.assertFalse(self.helfer()["ok"])
        self.assertNotIn("aaaa", open(self.fstab).read())
        self.assertFalse(any(b[:2] == ["systemctl", "stop"] or b[0] == "cp" for b in self.befehle))

    def test_einhaengen_scheitert(self):
        self.kaputt = ["mount", "/mnt/emmdata"]
        self.assertFalse(self.helfer()["ok"])
        self.assertNotIn("aaaa", open(self.fstab).read())
        self.assertEqual(self.befehle[-1], ["systemctl", "start", "emm-gui.service"])

    def test_nur_verwendbare_laufwerke(self):
        with self.assertRaises(anf.SpeicherFehler):
            anf.anfordern("cccc-dddd", [STICK], self.d + "/z")


if __name__ == "__main__":
    unittest.main()
