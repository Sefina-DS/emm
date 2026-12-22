"""Netzwerk- und Laufwerksanzeige, automatische Wahl der Schnittstellen."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.betrieb import watchdog_konfig as K          # noqa: E402
from emm.kern import systemstatus as s                # noqa: E402


class Netz(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def test_container_karte_zaehlt_mit_adresse(self):
        os.makedirs(self.d + "/eth0")
        with open(self.d + "/eth0/type", "w") as f:
            f.write("1\n")
        os.makedirs(self.d + "/lo")
        aus = {"addr": [{"ifname": "eth0", "addr_info": [{"local": "192.0.2.5", "prefixlen": 22}]}], "route": [{"dev": "eth0", "gateway": "192.0.2.1"}]}
        wlan, lan = s.netz(lambda b: json.dumps(aus[b[3]]), self.d)
        self.assertEqual((wlan, [(n["name"], n["ip"], n["maske"], n["gateway"]) for n in lan]), ([], [("eth0", "192.0.2.5", "255.255.252.0", "192.0.2.1")]))

    def test_schnittstelle_wird_erkannt(self):
        k = K.erkennen(K.vorgaben(), {"wlan": ["wlp2s0"], "lan": ["enp3s0"], "tunnel": []})
        self.assertEqual((k["wlan"]["schnittstelle"], k["lan"]["schnittstelle"], k["tunnel"]["schnittstelle"]), ("wlp2s0", "enp3s0", "wg0"))

    def test_usb_stick(self):
        aus = {"blockdevices": [{"name": "sda", "type": "disk", "tran": "usb", "size": 100, "children": [{"name": "sda1", "size": 90, "fstype": "ext4", "uuid": "u-1", "mountpoint": None}]},
                                {"name": "mmcblk0", "type": "disk", "rm": False, "size": 5}]}
        mounts = self.d + "/mounts"
        with open(mounts, "w") as f:
            f.write("/dev/root / ext4 rw 0 0\n")
        liste = s.laufwerke(self.d, lambda b: json.dumps(aus), mounts)
        self.assertEqual([(l["geraet"], l["nutzung"]) for l in liste], [("/dev/sda1", "frei")])


if __name__ == "__main__":
    unittest.main()
