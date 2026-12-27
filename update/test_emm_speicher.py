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
from emm.kern import speicherbetrieb       # noqa: E402
from emm.kern import systemstatus          # noqa: E402

STICK = {"uuid": "aaaa-bbbb", "verwendbar": True}


def lies(pfad):
    with open(pfad, encoding="utf-8") as f:
        return json.load(f)


def schreibe(pfad, text):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w", encoding="utf-8") as f:
        f.write(text)


def text(pfad):
    with open(pfad, encoding="utf-8") as f:
        return f.read()


class Formatieren(unittest.TestCase):
    """Formatiert wird nur das angeforderte, freie USB-Laufwerk und nur mit dem eingetippten Wort."""
    LEER = {"geraet": "/dev/sda1", "groesse_b": 4000, "uuid": "1111-2222", "dateisystem": "vfat", "name": "NEU", "verwendbar": False, "formatierbar": True}

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(self.d + "/z/gui")
        self.befehle, self.liste, self.mounts = [], [dict(self.LEER)], {}
        self.s = Speicher(self.d + "/z", self.d + "/sys", self.run_, lambda: self.liste, self.d + "/stick.json",
                          {"daten": self.d + "/mnt/stick", "sicherung": self.d + "/mnt/sicherung"}, self.d + "/run", lambda u: True, self.mounts.get)

    def run_(self, b, timeout=600):
        self.befehle.append(b)
        if b[0] == "umount":                            # wie echt: nach dem Aushängen ist der Ordner leer
            shutil.rmtree(b[-1])
            os.makedirs(b[-1])
        if b[0] == "mkfs.ext4":
            self.liste = [dict(self.LEER, uuid="abcd-ef01", dateisystem="ext4", verwendbar=True)]
        return "abcd-ef01\n" if b[0] == "blkid" else ""

    def anfordern(self, art, **mehr):
        anf.anfordern(None, self.liste, self.d + "/z", art=art, geraet="/dev/sda1", groesse_b=4000, **mehr)
        self.s.durchlauf()
        return anf.status(self.d + "/z")

    def formatiert(self):
        return [b for b in self.befehle if b[0].startswith("mkfs")]

    def test_ansehen_liest_nur(self):
        st = self.anfordern("ansehen")
        self.assertEqual((st["ansicht"]["dateisystem"], st["ansicht"]["eintraege"]), ("vfat", 0))
        self.assertIn("ro,nodev,nosuid,noexec", self.befehle[0])
        self.assertEqual(self.formatiert(), [])

    def test_formatieren_richtet_den_stick_ein(self):
        st = self.anfordern("formatieren", wort=" Löschen ")
        self.assertTrue(st["ok"], st)
        self.assertEqual(self.formatiert(), [["mkfs.ext4", "-F", "-q", "-L", "emm-daten", "/dev/sda1"]])
        self.assertEqual(lies(self.d + "/stick.json"), {"daten": "abcd-ef01"})

    def test_ohne_wort_passiert_nichts(self):
        for wort in (None, "", "ja", "loeschen"):
            with self.assertRaises(anf.SpeicherFehler):
                self.anfordern("formatieren", wort=wort)
        self.assertEqual(self.befehle, [])

    def test_belegtes_oder_getauschtes_laufwerk_bleibt(self):
        anf.anfordern(None, self.liste, self.d + "/z", art="formatieren", geraet="/dev/sda1", groesse_b=4000, wort="löschen")
        for liste in ([dict(self.LEER, formatierbar=False)], [dict(self.LEER, groesse_b=8000)], []):
            anf.anfordern(None, [self.LEER], self.d + "/z", art="formatieren", geraet="/dev/sda1", groesse_b=4000, wort="löschen")
            self.liste = liste
            self.s.durchlauf()
            self.assertFalse(anf.status(self.d + "/z")["ok"])
        self.assertEqual(self.formatiert(), [])

    def test_stick_in_betrieb_wird_nicht_ersetzt(self):
        self.mounts[self.d + "/mnt/stick"] = ["rw"]
        self.assertFalse(self.anfordern("formatieren", wort="löschen")["ok"])
        self.assertEqual(self.formatiert(), [])


class Laufwerke(unittest.TestCase):
    def test_formatierbar_nur_wenn_auf_der_platte_nichts_eingehaengt_ist(self):
        def teil(name, **mehr):
            return dict({"name": name, "size": 1, "fstype": "vfat", "mountpoint": None, "type": "part"}, **mehr)
        baum = {"blockdevices": [
            {"name": "sda", "type": "disk", "tran": "usb", "children": [teil("sda1")]},
            {"name": "sdb", "type": "disk", "tran": "usb", "children": [teil("sdb1", mountpoint="/"), teil("sdb2")]},
            {"name": "sdc", "type": "disk", "tran": "usb", "children": [teil("sdc1", fstype="LVM2_member")]},
            {"name": "sdd", "type": "disk", "tran": "sata", "rm": False, "children": [teil("sdd1")]},
            {"name": "mmcblk0", "type": "disk", "rm": True, "children": [teil("mmcblk0p1")]},
            {"name": "sde", "type": "disk", "tran": "usb", "size": 5, "fstype": None, "mountpoint": None}]}
        erg = systemstatus.laufwerke(tempfile.gettempdir(), lambda b: json.dumps(baum), mounts=os.devnull)
        self.assertEqual([l["geraet"] for l in erg if l["formatierbar"]], ["/dev/sda1", "/dev/sde"])


class Sticks(unittest.TestCase):
    """Ein gestellter Rechner: `mount` und `umount` verschieben den Inhalt eines Ordners, der den Stick darstellt."""
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(self.d + "/z/gui")
        os.makedirs(self.d + "/sys/data")
        self.inhalt = self.d + "/stick"
        os.makedirs(self.inhalt)
        self.da, self.mounts = True, {}
        ram = speicherbetrieb.RAM_ORDNER
        speicherbetrieb.RAM_ORDNER = self.d + "/ram"
        self.addCleanup(setattr, speicherbetrieb, "RAM_ORDNER", ram)
        self.zeit = [1000.0]
        self.mnt, self.mnt_s = self.d + "/mnt/stick", self.d + "/mnt/sicherung"
        self.s = Speicher(self.d + "/z", self.d + "/sys", self.run_, lambda: [STICK], self.d + "/stick.json",
                          {"daten": self.mnt, "sicherung": self.mnt_s}, self.d + "/run",
                          lambda u: self.da, lambda ort: self.mounts.get(ort), lambda: self.zeit[0])

    def run_(self, b, timeout=600):
        if b[0] == "mount":
            shutil.copytree(self.inhalt, b[-1], dirs_exist_ok=True)
            self.mounts[b[-1]] = ["rw"]
        if b[0] == "umount":
            shutil.rmtree(self.inhalt)
            shutil.copytree(b[-1], self.inhalt)
            shutil.rmtree(b[-1])
            os.makedirs(b[-1])
            self.mounts.pop(b[-1], None)
        return ""

    def anfordern(self, art="einrichten", rolle="daten"):
        anf.anfordern("aaaa-bbbb", [STICK], self.d + "/z", art=art, rolle=rolle)
        self.s.durchlauf()
        return anf.status(self.d + "/z")

    def takt(self):
        self.zeit[0] += 11
        self.s.betrieb()
        try:
            return lies(self.d + "/run/speicher.json")
        except OSError:
            return None

    def test_einrichten_und_betrieb(self):
        self.assertTrue(self.anfordern()["ok"])
        self.assertEqual(lies(self.inhalt + "/emmstick.json"), {"emm": 1, "rolle": "daten"})
        s = self.takt()
        self.assertEqual((s["stick"], s["stunden"]), ({"daten": "ok"}, False))
        self.assertTrue(s["roh"].endswith("roh"))

    def test_fremde_dateien_werden_nicht_angefasst(self):
        schreibe(self.inhalt + "/urlaub.jpg", "")
        self.assertFalse(self.anfordern()["ok"])
        self.assertEqual(os.listdir(self.inhalt), ["urlaub.jpg"])
        self.assertFalse(os.path.exists(self.d + "/stick.json"))

    def test_rolle_wird_nicht_still_geaendert(self):
        self.assertTrue(self.anfordern(rolle="sicherung")["ok"])
        self.assertFalse(self.anfordern(rolle="daten")["ok"])

    def test_stick_gezogen_und_zurueck(self):
        self.anfordern()
        self.takt()
        self.da = False
        s = self.takt()
        self.assertEqual((s["stick"], s["stunden"]), ({"daten": "fehlt"}, True))
        schreibe(self.d + "/ram/pro_2026-12-20_10.jsonl", "a\n")
        self.da = True
        self.assertFalse(self.takt()["stunden"])                      # erst umschalten ...
        self.assertTrue(os.path.exists(self.d + "/ram/pro_2026-12-20_10.jsonl"))
        self.takt()                                                   # ... einen Takt später nachziehen
        self.assertEqual(os.listdir(self.d + "/ram"), [])
        self.assertEqual(text(self.mnt + "/roh/pro_2026-12-20_10.jsonl"), "a\n")

    def test_nur_lesbar_gilt_als_fehler_bis_zum_abziehen(self):
        self.anfordern()
        self.takt()
        self.mounts[self.mnt] = ["ro"]
        self.assertEqual(self.takt()["stick"], {"daten": "fehler"})
        self.mounts[self.mnt] = ["rw"]
        self.assertEqual(self.takt()["stick"], {"daten": "fehler"})
        self.da = False
        self.takt()
        self.da = True
        self.assertEqual(self.takt()["stick"], {"daten": "ok"})

    def test_entfernen(self):
        self.anfordern()
        self.takt()
        self.assertTrue(self.anfordern("entfernen")["ok"])
        self.assertEqual(self.mounts, {})
        self.assertIsNone(self.takt())

    def test_einspielen_vom_sicherungsstick(self):
        self.anfordern(rolle="sicherung")
        self.takt()
        schreibe(self.mnt_s + "/data/konfig/anlage.json", "neu")
        schreibe(self.d + "/sys/data/konfig/anlage.json", "alt")
        self.assertTrue(self.anfordern("einspielen", "sicherung")["ok"])
        self.assertEqual(text(self.d + "/sys/data/konfig/anlage.json"), "neu")
        self.assertEqual(text(self.d + "/sys/data/konfig.vor-einspielen/anlage.json"), "alt")

    def test_nur_verwendbare_laufwerke(self):
        with self.assertRaises(anf.SpeicherFehler):
            anf.anfordern("cccc-dddd", [STICK], self.d + "/z")


if __name__ == "__main__":
    unittest.main()
