import importlib.util, os, unittest

_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "emm_log_pflege.py")
_spec = importlib.util.spec_from_file_location("logpflege", _p)
lp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lp)

K = "2026-12-05T11:09:07+01:00 emm kernel: "


class Usb(unittest.TestCase):
    def test_zaehlen_und_ignorieren(self):
        zeilen = [
            K + "Linux version 6.18.60+rpt-rpi-v8 (x)",
            K + "WARN::dwc_otg_hcd_urb_dequeue:639: Timed out waiting for FSM NP transfer to complete on 0",
            K + "WARN::dwc_otg_hcd_urb_dequeue:639: Timed out waiting for FSM NP transfer to complete on 1",
            K + "ftdi_sio ttyUSB3: failed to set flow control: -71",
            K + "ftdi_sio 1-1.1.2.1:1.0: FTDI USB Serial Device converter detected",       # normal, zählt nicht
            K + "usb 1-1.1: USB disconnect, device number 5",
            K + "EXT4-fs error (device sda1): ext4_find_entry:1455: inode #2: comm x",
            K + "mmc0: host does not support reading read-only switch, assuming write-enable",   # normal
            K + "sd 0:0:0:0: [sda] Attached SCSI disk",                                            # normal
        ]
        erg, n = lp.usb_auswerten(zeilen)
        self.assertEqual(n, 1)
        self.assertEqual(erg["fsm_timeouts"]["anzahl"], 2)
        self.assertEqual(erg["ftdi_fehler"]["anzahl"], 1)
        self.assertEqual(erg["usb_ausfaelle"]["anzahl"], 1)
        self.assertEqual(erg["dateisystem_fehler"]["anzahl"], 1)
        self.assertEqual(erg["fsm_timeouts"]["erste"], "2026-12-05T11:09:07")

    def test_leer(self):
        erg, n = lp.usb_auswerten([])
        self.assertEqual(n, 0)
        self.assertTrue(all(v["anzahl"] == 0 for v in erg.values()))

    def test_watchdog_nur_der_tag(self):
        z = ["2026-12-06 06:58:32 Start. Prüfung alle 15s",
             "2026-12-06 07:00:00 Datenträger defekt: ro. Neustart, wenn es 90 s lang so bleibt.",
             "2026-12-06 07:01:30 Neustart Nr. 1 von höchstens 2 (ohne zwischenzeitlichen Erfolg): Datenträger seit 90 s defekt (ro).",
             "2026-12-06 07:20:00 Datenträger wieder in Ordnung nach 30 s.",
             "2026-12-05 07:20:00 Datenträger defekt: x"]
        d = lp.watchdog_auswerten(z, "2026-12-06")
        self.assertEqual(d, {"defekt_erkannt": 1, "neustarts": 1, "limit_erreicht": 0, "wieder_ok": 1})


class Journal(unittest.TestCase):
    """`_journal_kernel`: zuerst ohne sudo (Gruppe systemd-journal), nur bei fehlenden Rechten mit `sudo -n`."""
    class R:
        def __init__(self, rc=0, out="", err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err

    def _lauf(self, antworten):
        aufrufe = []

        def run(cmd, **kw):
            aufrufe.append(cmd)
            return antworten[len(aufrufe) - 1]
        return aufrufe, run

    def test_ohne_sudo_wenn_die_rechte_reichen(self):
        aufrufe, run = self._lauf([self.R(0, K + "usb 1-1: USB disconnect\n-- No entries --\n")])
        z = lp._journal_kernel("2026-12-05", "2026-12-06", run)
        self.assertEqual(z, [K + "usb 1-1: USB disconnect"])
        self.assertEqual(len(aufrufe), 1)
        self.assertEqual(aufrufe[0][0], "journalctl")

    def test_fehlende_rechte_dann_sudo(self):
        hinweis = "Hint: You are currently not seeing messages from other users and the system."
        aufrufe, run = self._lauf([self.R(0, "", hinweis), self.R(0, K + "x\n")])
        self.assertEqual(lp._journal_kernel("2026-12-05", "2026-12-06", run), [K + "x"])
        self.assertEqual(aufrufe[1][:3], ["sudo", "-n", "journalctl"])

    def test_beides_scheitert_ergibt_none(self):
        aufrufe, run = self._lauf([self.R(1, "", "Fehler"), self.R(1, "", "sudo: a password is required")])
        self.assertIsNone(lp._journal_kernel("2026-12-05", "2026-12-06", run))
        self.assertEqual(len(aufrufe), 2)


class Shelly(unittest.TestCase):
    def _z(self, ts, v1, v2=None, v3=None):
        return __import__("json").dumps({"ts": ts, "lasten": [{"name": "o1", "phase": 1, "v": v1}, {"name": "o2", "phase": 2, "v": v2}, {"name": "o3", "phase": 3, "v": v3}]})

    def test_unterschied_ausfall_und_abstand(self):
        zaehler = [(100.0, [225.0, 223.0, 229.0]), (110.0, [226.0, 223.0, 229.0])]
        zeilen = [self._z(100.5, 224.0, 223.0, 229.0), self._z(110.4, 225.0, None, 229.0), self._z(200.0, 220.0, 220.0, 220.0)]   # letzte: kein Zähler in 3 s
        e = lp.shelly_auswerten(zeilen, zaehler)
        self.assertEqual(e["L1"]["messungen"], 3)
        self.assertEqual(e["L1"]["paare_mit_zaehler"], 2)
        self.assertAlmostEqual(e["L1"]["diff_mittel_v"], -1.0, places=2)
        self.assertEqual(e["L2"]["ausfaelle"], 1)
        self.assertEqual(e["L2"]["paare_mit_zaehler"], 1)
        self.assertEqual(e["L3"]["max_v"], 229.0)

    def test_ohne_daten(self):
        self.assertIsNone(lp.shelly_auswerten([], []))
        self.assertIsNone(lp.shelly_auswerten(["kaputt"], []))


if __name__ == "__main__":
    unittest.main()
