import os
import shutil
import tempfile
import unittest

from emm.kern import systemstatus


class Status(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)

    def geraet(self, name, *ordner, **dateien):
        for o in ordner:
            os.makedirs(os.path.join(self.t, name, o))
        os.makedirs(os.path.join(self.t, name), exist_ok=True)
        for n, inhalt in dateien.items():
            with open(os.path.join(self.t, name, n), "w") as f:
                f.write(inhalt)

    def test_wlan_und_lan_ohne_tunnel(self):
        self.geraet("wlan0", "wireless", "device", operstate="up")
        self.geraet("eth0", "device", carrier="0")
        self.geraet("wg0")
        self.geraet("lo")
        antworten = {"link": "Connected to 02:00:00:00:00:01 (on wlan0)\n\tSSID: Testnetz\n\tsignal: -61 dBm\n", "get": "Power save: off\n",
                     "-4": '[{"ifname": "wlan0", "addr_info": [{"local": "192.0.2.7"}]}]'}
        wlan, lan = systemstatus.netz(lauf=lambda b: next((v for k, v in antworten.items() if k in b), ""), sys_pfad=self.t)
        self.assertEqual(wlan, [{"name": "wlan0", "verbunden": True, "ip": "192.0.2.7", "maske": "255.255.255.255", "gateway": "", "netz": "Testnetz", "access_point": "02:00:00:00:00:01",
                                 "signal_dbm": -61, "stromsparen": False}])
        self.assertEqual(lan, [{"name": "eth0", "verbunden": False, "ip": "", "maske": "", "gateway": ""}])

    def test_ohne_werkzeuge_bleibt_leer(self):
        self.geraet("wlan0", "wireless", operstate="down")
        wlan, _ = systemstatus.netz(lauf=lambda b: "", sys_pfad=self.t)
        self.assertEqual((wlan[0]["verbunden"], wlan[0]["netz"], wlan[0]["signal_dbm"], wlan[0]["stromsparen"]), (False, None, None, None))
        self.assertEqual(systemstatus.netz(sys_pfad=os.path.join(self.t, "gibtsnicht")), ([], []))

    def test_speicher_nennt_den_passenden_einhaengepunkt(self):
        mounts = os.path.join(self.t, "mounts")
        echt = os.path.realpath(self.t)
        with open(mounts, "w") as f:
            f.write("/dev/root / ext4 rw 0 0\n/dev/sdz1 %s ext4 rw 0 0\n" % echt.replace(" ", "\\040"))
        d = systemstatus.speicher(self.t, mounts=mounts)
        self.assertGreater(d["gesamt_b"], 0)
        if " " not in echt and echt.startswith("/"):
            self.assertEqual(d["geraet"], "/dev/sdz1")
        self.assertIsNone(systemstatus.speicher(os.path.join(self.t, "gibtsnicht")))


if __name__ == "__main__":
    unittest.main()
