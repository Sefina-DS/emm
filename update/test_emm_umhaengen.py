import datetime
import json
import os
import shutil
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HIER, os.path.join(HIER, "..", "regler")]

from emm_umhaengen import Abbruch, Umhaengen      # noqa: E402
from emm.betrieb import archiv                    # noqa: E402

JETZT = datetime.datetime(2026, 12, 21, 12, 0).timestamp()


def schreibe(pfad, text):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def text(pfad):
    with open(pfad, encoding="utf-8") as f:
        return f.read()


class Rechner(unittest.TestCase):
    """Ein gestellter Rechner: Der Stick ist ein Ordner, `mount` und `umount` schieben ihn an seinen Platz und zurück."""
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.ziel, self.stick, self.platz = self.d + "/mnt/emmdata", self.d + "/mnt/emmstick", self.d + "/usb"
        self.fstab, self.wd = self.d + "/fstab", self.d + "/watchdog.json"
        self.alt_fstab = "proc /proc proc defaults 0 0\nUUID=aaaa-bbbb %s ext4 defaults,nofail 0 2\n" % self.ziel
        schreibe(self.fstab, self.alt_fstab)
        schreibe(self.wd, json.dumps({"daten": {"aktiv": True, "pfad": self.ziel}}))
        schreibe(self.ziel + "/data/konfig/anlage.json", "{}")
        schreibe(self.ziel + "/data/zugaenge/nas.json", "geheim")
        for tag, stunde in (("2026-12-01", 10), ("2026-12-20", 10), ("2026-12-21", 11)):
            t = datetime.datetime.fromisoformat("%sT%02d:00:00" % (tag, stunde))
            schreibe(self.ziel + "/data/poll/opendtu_%s.jsonl" % tag, json.dumps(
                {"ts": t.timestamp(), "t": t.isoformat(), "dev": "opendtu", "ok": True, "erzeuger": [{"name": "Dach", "w": 100}]}) + "\n")
        archiv.nachtragen(self.ziel + "/data", heute="2026-12-21", ausgabe=lambda *a: None)
        self.mounts = {self.ziel: True}
        self.befehle, self.kaputt, self.stumm = [], None, False
        self.zeit = [JETZT]
        self.u = Umhaengen(self.ziel, self.stick, self.fstab, self.d + "/stick.json", self.d + "/zustand", self.wd, self.d + "/sicherung.json",
                           self.d + "/log", self.run_, lambda t: None, lambda: self.zeit[0], self.schlaf, self.d + "/run")
        self.u.eingehaengt = lambda ort: ort in self.mounts

    def schlaf(self, s):
        self.zeit[0] += s
        if not self.stumm:                       # die Dienste schreiben wieder auf den Stick
            schreibe(self.stick + "/roh/zaehler_2026-12-21.jsonl", "x\n")

    def _verschieben(self, von, nach):
        os.makedirs(nach, exist_ok=True)
        for n in os.listdir(von):
            os.rename(os.path.join(von, n), os.path.join(nach, n))

    def run_(self, b, timeout=900):
        self.befehle.append(b)
        if self.kaputt and b[:len(self.kaputt)] == self.kaputt:
            self.kaputt = None
            raise OSError("kaputt")
        if b[:2] == ["systemctl", "list-units"]:
            return "emm-gui.service loaded active running\n" if b[2] == "emm-*.service" else ""
        if b[0] == "cp":
            shutil.copytree(b[2].rstrip("/."), b[3], dirs_exist_ok=True)
        if b[0] == "umount":
            ort = b[-1]
            self._verschieben(ort, self.platz)
            del self.mounts[ort]
        if b[0] == "mount":
            ort = b[-1]
            self._verschieben(self.platz, ort)
            self.mounts[ort] = True
        return ""

    def test_nur_pruefen_aendert_nichts(self):
        p = self.u.pruefen()
        self.assertEqual(p["roh"], ["opendtu_2026-12-20.jsonl", "opendtu_2026-12-21.jsonl"])
        self.assertEqual(text(self.fstab), self.alt_fstab)
        self.assertFalse(any(b[:2] == ["systemctl", "stop"] for b in self.befehle))

    def test_umhaengen(self):
        self.u.ausfuehren()
        self.assertEqual(text(self.ziel + "/data/zugaenge/nas.json"), "geheim")
        self.assertTrue(os.path.exists(self.ziel + "/data/db/emm_2026-12.db"))
        self.assertEqual(sorted(os.listdir(self.stick + "/roh")), ["opendtu_2026-12-20.jsonl", "opendtu_2026-12-21.jsonl", "zaehler_2026-12-21.jsonl"])
        self.assertEqual(os.listdir(self.stick + "/data/poll"), ["opendtu_2026-12-01.jsonl"])
        self.assertEqual(os.listdir(self.ziel + "/data/poll"), [])
        self.assertNotIn(self.ziel + " ext4", text(self.fstab))
        self.assertEqual(json.loads(text(self.d + "/stick.json")), {"daten": "aaaa-bbbb"})
        self.assertFalse(json.loads(text(self.wd))["daten"]["aktiv"])
        self.assertEqual(json.loads(text(self.stick + "/emmstick.json"))["rolle"], "daten")

    def alter_zustand(self):
        self.assertEqual(text(self.fstab), self.alt_fstab)
        self.assertEqual(sorted(self.mounts), [self.ziel])
        self.assertEqual(len(os.listdir(self.ziel + "/data/poll")) >= 3, True)
        self.assertTrue(json.loads(text(self.wd))["daten"]["aktiv"])
        self.assertFalse(os.path.exists(self.d + "/run/speicher.json"))
        self.assertEqual(self.befehle[-1], ["systemctl", "start", "emm-gui.service"])

    def test_jeder_fehlschlag_stellt_den_alten_zustand_her(self):
        for kaputt in (["cp"], ["umount"], ["mount"], ["systemctl", "start"]):
            with self.subTest(kaputt=kaputt):
                self.setUp()
                self.kaputt = kaputt
                with self.assertRaises(Abbruch):
                    self.u.ausfuehren()
                self.alter_zustand()

    def test_keine_neuen_werte_fuehrt_zurueck(self):
        self.stumm = True
        with self.assertRaises(Abbruch):
            self.u.ausfuehren()
        self.alter_zustand()

    def test_spaeter_zurueck_nimmt_neue_einstellungen_mit(self):
        self.u.ausfuehren()
        schreibe(self.ziel + "/data/konfig/anlage.json", "neu")
        self.u.zurueck()
        self.alter_zustand()
        self.assertEqual(text(self.ziel + "/data/konfig/anlage.json"), "neu")

    def test_voraussetzungen(self):
        schreibe(self.d + "/sicherung.json", json.dumps({"aktiv": False, "entwickler": {"aktiv": True, "letzter_erfolg": JETZT - 100 * 3600}}))
        os.remove(self.ziel + "/data/db/emm_2026-12.db")
        with self.assertRaises(Abbruch) as f:
            self.u.pruefen()
        self.assertIn("NAS-Sicherung", str(f.exception))
        self.assertIn("Datenbank", str(f.exception))


if __name__ == "__main__":
    unittest.main()
