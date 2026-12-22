"""`einstellung_auftrag.py` und `einstellung.sh`: die Einstellung geht als Auftrag an den Kommunikator; ohne Kommunikator greift der bisherige Weg.
Die Auftragsteile laufen mit Absender-Attrappe überall; der Zusammenlauf mit dem echten Kommunikator und die Shell-Prüfung nur unter Linux."""
import datetime, json, os, shutil, stat, subprocess, sys, tempfile, threading, time, unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
sys.path.insert(0, os.path.join(HIER, "..", "regler"))
import einstellung_auftrag as ea

LINUX = sys.platform != "win32"
PROFILE = os.path.join(HIER, "..", "geraeteschicht", "profile")


class Absender:
    def __init__(self, antworten):
        self.antworten, self.gesendet = list(antworten), []

    def __call__(self, lauf, kennung, auftrag, warte_s=5.0, **kw):
        self.gesendet.append(auftrag)
        a = self.antworten.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def lauf(argv, antworten, mit_lauf="/x"):
    s = Absender(antworten)
    zeilen = []
    rc = ea.main(argv, lauf=mit_lauf, senden=s, ausgabe=lambda *a: zeilen.append(" ".join(str(x) for x in a)))
    return rc, s.gesendet, "\n".join(zeilen)


class Auftragsteil(unittest.TestCase):
    def test_ohne_go_nur_lesen(self):
        rc, gesendet, text = lauf(["--min-soc", "30"], [{"ok": True, "regs": [26 << 8, 22]}])
        self.assertEqual(rc, 0)
        self.assertEqual([g["art"] for g in gesendet], ["lesen"])
        self.assertIn("Min SOC: 26 -> 30", text)
        self.assertIn("nichts gesendet", text)

    def test_ohne_go_gleicher_wert(self):
        rc, gesendet, text = lauf(["--min-soc", "26"], [{"ok": True, "regs": [26 << 8, 22]}])
        self.assertIn("steht schon so", text)

    def test_go_sendet_genau_einen_einstellungsauftrag(self):
        rc, gesendet, text = lauf(["--netzladen", "1", "--go", "--mit-entsperren"], [{"ok": True, "geschrieben": True, "vorher": 0, "nachher": 1, "ergebnis": "netzladen: 0 -> 1 übernommen"}])
        self.assertEqual(rc, 0)
        self.assertEqual(len(gesendet), 1)
        g = gesendet[0]
        self.assertEqual((g["art"], g["geraet"], g["parameter"]), ("einstellung", "hybrid", {"name": "netzladen", "wert": 1, "auch_gleich": False, "mit_entsperren": True}))
        self.assertIn("übernommen", text)

    def test_falsche_angaben_senden_nichts(self):
        for argv in (["--go"], ["--min-soc", "9", "--go"], ["--min-soc", "30", "--netzladen", "1", "--go"], ["--laden-bis", "101", "--go"]):
            rc, gesendet, _ = lauf(argv, [])
            self.assertEqual((rc, gesendet), (1, []), argv)

    def test_ergebniscodes(self):
        go = ["--min-soc", "30", "--go"]
        self.assertEqual(lauf(go, [{"ok": False, "fehler": "Schreiblimit: heute schon 10"}])[0], 5)
        self.assertEqual(lauf(go, [{"ok": False, "fehler": "Gerät antwortet vor dem Schreiben nicht, es wird nichts gesendet"}])[0], 2)
        self.assertEqual(lauf(go, [{"ok": False, "geschrieben": True, "fehler": "gelesener Wert entspricht nicht"}])[0], 4)
        self.assertEqual(lauf(go, [{"ok": False, "geschrieben": False, "fehler": "Fehler: Ausnahme 2"}])[0], 3)
        self.assertEqual(lauf(go, [TimeoutError("t")])[0], 11)
        rc, _, text = lauf(["--min-soc", "30"], [{"ok": False, "fehler": "keine Antwort"}])
        self.assertEqual(rc, 2)

    def test_kein_kommunikator_ist_code_10(self):
        orig = ea.ka.lauf_fuer
        ea.ka.lauf_fuer = lambda g, **k: None
        try:
            rc = ea.main(["--min-soc", "30", "--go"], ausgabe=lambda *a: None)
        finally:
            ea.ka.lauf_fuer = orig
        self.assertEqual(rc, 10)


@unittest.skipUnless(LINUX, "braucht termios und bash")
class ZusammenMitDemKommunikator(unittest.TestCase):
    def test_einstellung_wirklich_ueber_dateien(self):
        from emm.betrieb import kommunikator as km
        from emm.kern import schreiblimit
        schreiblimit._dauer.clear()

        class Bus:
            def __init__(s):
                s.w, s.geschrieben = {0x61: 26, 0x62: 0, 0x63: 22}, []

            def lesen(s, a, fc, start, n, timeout=1.0):
                return [s.w[0x61] << 8 | s.w[0x62], s.w[0x63]]

            def schreiben_fc6(s, a, rahmen, timeout=1.0):
                reg, wert = int.from_bytes(rahmen[2:4], "big"), int.from_bytes(rahmen[4:6], "big")
                s.geschrieben.append((reg, wert))
                s.w[reg] = wert
        bus = Bus()
        l, out, daten = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
        g = {"name": "hybrid", "adresse": 1, "treiber": "solax", "pause_s": 0.1, "profil": os.path.join(PROFILE, "solax-x3-hybrid-g4.toml")}
        kom = km.Kommunikator(km.konfig_aus_dict({"port": "/dev/null", "geraet": [g], "out": out, "lauf": l, "daten": daten, "schreiben": True}), bus, schlaf=lambda s: time.sleep(0.01))
        t = threading.Thread(target=kom.lauf, daemon=True)
        t.start()
        try:
            for _ in range(100):
                if os.path.isdir(os.path.join(l, "schreiben")):
                    break
                time.sleep(0.05)
            zeilen = []
            rc = ea.main(["--min-soc", "31", "--go"], lauf=l, ausgabe=lambda *a: zeilen.append(" ".join(str(x) for x in a)))
            self.assertEqual(rc, 0, zeilen)
            self.assertEqual(bus.geschrieben, [(0x61, 31)])
            rc = ea.main(["--min-soc", "32", "--go"], lauf=l, ausgabe=lambda *a: zeilen.append(" ".join(str(x) for x in a)))
            self.assertEqual(rc, 5, zeilen)                                          # Mindestabstand 30 s: das Schreiblimit im Dienst greift
            self.assertEqual(bus.geschrieben, [(0x61, 31)])
        finally:
            kom.halt.set()
            t.join(5)


@unittest.skipUnless(LINUX, "braucht bash")
class Shellskript(unittest.TestCase):
    def _bauen(self, rc_auftrag):
        d = tempfile.mkdtemp()
        shutil.copy(os.path.join(HIER, "einstellung.sh"), d)
        log = os.path.join(d, "log")
        def datei(name, inhalt, ausfuehrbar=False):
            p = os.path.join(d, name)
            with open(p, "w") as f:
                f.write(inhalt)
            if ausfuehrbar:
                os.chmod(p, 0o755)
        datei("einstellung_auftrag.py", "import sys\nopen(%r,'a').write('auftrag %%s\\n' %% ' '.join(sys.argv[1:]))\nsys.exit(%d)\n" % (log, rc_auftrag))
        datei("rs485_einstellung.py", "import sys\nopen(%r,'a').write('direkt %%s\\n' %% ' '.join(sys.argv[1:]))\n" % log)
        datei("dienst_name.py", "print('emm-poller@hybrid')\n")
        os.makedirs(os.path.join(d, "bin"))
        datei("bin/sudo", "#!/bin/bash\necho \"sudo $*\" >> %s\n" % log, True)
        return d, log

    def _lauf(self, rc_auftrag):
        d, log = self._bauen(rc_auftrag)
        r = subprocess.run(["bash", os.path.join(d, "einstellung.sh"), "--min-soc", "30", "--go"], env=dict(os.environ, PATH=os.path.join(d, "bin") + ":" + os.environ["PATH"]),
                           capture_output=True, text=True, timeout=30)
        return r.returncode, open(log).read() if os.path.exists(log) else ""

    def test_ueber_kommunikator_kein_anhalten(self):
        rc, log = self._lauf(0)
        self.assertEqual(rc, 0)
        self.assertEqual(log.strip(), "auftrag --min-soc 30 --go")

    def test_fehler_im_auftragsweg_wird_nicht_auf_dem_zweiten_weg_wiederholt(self):
        rc, log = self._lauf(5)
        self.assertEqual(rc, 5)
        self.assertNotIn("direkt", log)
        self.assertNotIn("sudo", log)

    def test_rueckfall_ohne_kommunikator(self):
        rc, log = self._lauf(10)
        self.assertEqual(rc, 0)
        zeilen = log.strip().split("\n")
        self.assertEqual(zeilen[0], "auftrag --min-soc 30 --go")
        self.assertEqual(zeilen[1], "sudo systemctl stop emm-poller@hybrid")
        self.assertTrue(zeilen[2].startswith("direkt --port /dev/ttyUSB1 --baud 19200 --min-soc 30 --go"))
        self.assertEqual(zeilen[3], "sudo systemctl start emm-poller@hybrid")


if __name__ == "__main__":
    unittest.main()
