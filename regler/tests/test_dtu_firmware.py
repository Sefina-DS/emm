"""Update der DTU gegen eine nachgebildete: Reihenfolge, Abbruch ohne Änderung, Zurückspielen nur bei Verlust."""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from emm.hersteller.hoymiles import firmware as fw               # noqa: E402
from emm.hersteller.hoymiles.schreibweg import OpenDtuFehler     # noqa: E402

ABBILD = b"abbild" * 100
CONFIG = {"cfg": {"version": 1}, "wifi": {"ssid": "netz", "password": "test"}, "inverters": [{"serial": 1}]}


class Dtu:
    def __init__(self, version="2025.06.11", platine="generic_esp32s3_usb", verliert=False, tot=False):
        self.version, self.platine, self.verliert, self.tot = version, platine, verliert, tot
        self.dateien = {"config.json": json.dumps(CONFIG).encode(), "pin_mapping.json": b"[1]"}
        self.schritte = []

    def anfrage(self, ip, pfad, zugang, daten=None, timeout=8.0):
        if self.tot and "firmware" in self.schritte:
            raise OpenDtuFehler("weg")
        return {"git_hash": self.version, "pioenv": self.platine, "config_version_onbattery": 8}

    def roh(self, ip, pfad, zugang, koerper=None, typ=None, timeout=30.0):
        if pfad == "/api/firmware/status":
            return b'{"ota_supported": true}'
        if pfad == "/api/file/list":
            return json.dumps([{"name": n, "size": 1} for n in self.dateien]).encode()
        if pfad.startswith("/api/file/get"):
            return self.dateien[pfad.split("=")[1]]
        if pfad == "/api/firmware/update":
            self.schritte.append("firmware")
            assert koerper.index(b'name="MD5"') < koerper.index(b'name="firmware"') and hashlib.md5(ABBILD).hexdigest().encode() in koerper
            self.version = fw.EMPFOHLEN
            if self.verliert:
                self.dateien["config.json"] = json.dumps(dict(CONFIG, wifi={"ssid": "", "password": ""})).encode()
            return b"OK"
        name = pfad.split("=")[1]
        self.schritte.append(name)
        self.dateien[name] = koerper.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
        return b"OK"


class Update(unittest.TestCase):
    def setUp(self):
        self.ordner = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.ordner, True)
        self.t = 0.0

    def lauf(self, d, holen=lambda p: ABBILD):
        def schlaf(s):
            self.t += s
        return fw.aktualisieren("192.0.2.5", ("admin", "x"), self.ordner, lambda t: None, anfrage=d.anfrage, roh=d.roh, holen=holen, schlaf=schlaf, jetzt=lambda: self.t)

    def test_einspielen_ohne_verlust_laesst_die_einstellungen_in_ruhe(self):
        d = Dtu()
        r = self.lauf(d)
        self.assertTrue(r["ok"], r)
        self.assertEqual(d.schritte, ["firmware"])
        self.assertEqual(sorted(os.listdir(r["sicherung"])), ["config.json", "pin_mapping.json"])

    def test_verlorene_einstellungen_werden_zurueckgespielt(self):
        d = Dtu(verliert=True)
        r = self.lauf(d)
        self.assertTrue(r["ok"], r)
        self.assertEqual(d.schritte, ["firmware", "config.json"])
        self.assertEqual(json.loads(d.dateien["config.json"]), CONFIG)

    def test_nichts_einspielen_wenn_es_nicht_passt(self):
        for d in (Dtu(version=fw.EMPFOHLEN), Dtu(version="2027.01.01"), Dtu(version="abc1234"), Dtu(platine="fremd")):
            self.assertFalse(self.lauf(d)["ok"])
            self.assertEqual(d.schritte, [])

        def kaputt(p):
            raise OpenDtuFehler("Datei stimmt nicht")
        d = Dtu()
        self.assertFalse(self.lauf(d, kaputt)["ok"])
        self.assertEqual(d.schritte, [])

    def test_dtu_bleibt_stumm(self):
        r = self.lauf(Dtu(tot=True))
        self.assertIn("USB", r["fehler"])
        self.assertTrue(os.path.isdir(r["sicherung"]))

    def test_download_mit_falscher_pruefsumme_wird_verworfen(self):
        with self.assertRaises(OpenDtuFehler):
            fw.herunterladen("generic_esp32s3_usb", oeffne=lambda url, timeout: io.BytesIO(b"falsch"))


if __name__ == "__main__":
    unittest.main()
