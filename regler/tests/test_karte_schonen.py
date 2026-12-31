"""Schreiblast auf der SD-Karte (plaene/PLAN_SPEICHERUNG.md, Abschnitt 12)."""
import json
import os
import shutil
import tempfile
import time
import types
import unittest
from unittest import mock

from emm.kern import cloudkonto, lastautomatik, speicherorte, zeitabgleich
from emm.migration import m0006_karte_schonen as m6


class Basis(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)
        self.daten = os.path.join(self.w, "daten")
        self.ram = os.path.join(self.w, "ram")
        os.makedirs(self.daten)
        os.makedirs(self.ram)

    def als_anlage(self):
        """Der Testordner gilt als der echte Datenordner, mit Arbeitsspeicher-Ordner."""
        for name, wert in (("DATEN", self.daten), ("STATUS_RAM", self.ram)):
            p = mock.patch.object(speicherorte, name, wert)
            p.start()
            self.addCleanup(p.stop)

    def lies(self, *teile):
        with open(os.path.join(*teile), encoding="utf-8") as f:
            return json.load(f)


class Merken(Basis):
    def test_karte_nur_bei_aenderung_oder_nach_einer_stunde(self):
        ram, karte = os.path.join(self.ram, "a.json"), os.path.join(self.daten, "a.json")
        kern = lambda d: d["x"]
        self.assertTrue(speicherorte.merken(ram, karte, {"x": 1, "stand": 1}, kern=kern))
        self.assertFalse(speicherorte.merken(ram, karte, {"x": 1, "stand": 2}, kern=kern))
        self.assertEqual(self.lies(ram)["stand"], 2)
        self.assertEqual(self.lies(karte)["stand"], 1)
        self.assertTrue(speicherorte.merken(ram, karte, {"x": 2, "stand": 3}, kern=kern))
        alt = time.time() - 3700
        os.utime(karte, (alt, alt))
        self.assertTrue(speicherorte.merken(ram, karte, {"x": 2, "stand": 4}, kern=kern))

    def test_ohne_arbeitsspeicher_wie_bisher(self):
        karte = os.path.join(self.daten, "a.json")
        for n in (1, 1):
            self.assertTrue(speicherorte.merken(None, karte, {"x": n}))

    def test_neuere_kopie(self):
        a, b = os.path.join(self.ram, "a"), os.path.join(self.daten, "b")
        self.assertEqual(speicherorte.neuere(a, b), b)
        for p, m in ((a, 2000), (b, 1000)):
            open(p, "w").close()
            os.utime(p, (m, m))
        self.assertEqual(speicherorte.neuere(a, b), a)


class Tageszaehler(Basis):
    def test_karte_stuendlich_arbeitsspeicher_alle_fuenf_minuten(self):
        self.als_anlage()
        karte = os.path.join(self.daten, "bericht", lastautomatik.TAGES_DATEI)
        t = time.time()
        z = {"tag": "2026-12-31", "ist_kwh": 1.0, "soll_kwh": 2.0}
        lastautomatik.tageszaehler_speichern(self.daten, z, t)
        z["ist_kwh"] = 1.5
        lastautomatik.tageszaehler_speichern(self.daten, z, t + 400)
        self.assertEqual(self.lies(karte)["ist_kwh"], 1.0)
        self.assertEqual(self.lies(self.ram, lastautomatik.TAGES_DATEI)["ist_kwh"], 1.5)


class CloudWerte(Basis):
    def test_messwerte_bleiben_im_arbeitsspeicher(self):
        self.als_anlage()
        g = {"SN1": {"name": "Speicher", "modell": "M", "art": "speicher", "ladestand": 10}}
        cloudkonto._werte_schreiben(self.daten, {"ts": 1, "geraete": g, "fehler": None})
        g["SN1"]["ladestand"] = 50
        cloudkonto._werte_schreiben(self.daten, {"ts": 2, "geraete": g, "fehler": None})
        self.assertEqual(self.lies(self.daten, "cloud", "anker.json")["ts"], 1)
        self.assertEqual(self.lies(cloudkonto._werte_pfad(self.daten))["ts"], 2)
        g["SN2"] = {"name": "Neu", "modell": "M", "art": "speicher"}
        cloudkonto._werte_schreiben(self.daten, {"ts": 3, "geraete": g, "fehler": None})
        self.assertEqual(self.lies(self.daten, "cloud", "anker.json")["ts"], 3)


class Uhr(Basis):
    def test_marke_statt_timedatectl(self):
        marke = os.path.join(self.w, "timesync", "synchronized")
        frage = mock.Mock(return_value="yes\n")
        self.assertTrue(zeitabgleich.synchron(marke, frage))          # kein timesyncd: wie bisher fragen
        self.assertEqual(frage.call_count, 1)
        os.makedirs(os.path.dirname(marke))
        self.assertFalse(zeitabgleich.synchron(marke, frage))         # timesyncd läuft, Uhr noch nicht gestellt
        open(marke, "w").close()
        self.assertTrue(zeitabgleich.synchron(marke, frage))
        self.assertEqual(frage.call_count, 1)


FSTAB = "proc /proc proc defaults 0 0\nPARTUUID=x-01  /boot/firmware  vfat defaults 0 2\nPARTUUID=x-02  /  ext4  defaults,noatime  0  1\n"


class Migration(Basis):
    def lauf(self, container=False, mount=0, pruefen=0):
        befehle = []

        def f(*a):
            befehle.append(a)
            rc = 0
            if a[0] == "systemd-detect-virt":
                rc = 0 if container else 1
            elif a[0] == "mount":
                rc = mount
            elif a[:2] == ("findmnt", "--verify"):
                rc = pruefen
            return types.SimpleNamespace(returncode=rc, stdout="", stderr="")
        return f, befehle

    def anlage(self):
        os.makedirs(os.path.join(self.w, "etc"))
        with open(os.path.join(self.w, "etc", "fstab"), "w", encoding="utf-8") as f:
            f.write(FSTAB)
        os.makedirs(os.path.join(self.daten, "bericht"))
        open(os.path.join(self.daten, "bericht", "netzabruf.json"), "w").close()

    def text(self, *teile):
        with open(os.path.join(self.w, *teile), encoding="utf-8") as f:
            return f.read()

    def test_fstab_hin_und_zurueck(self):
        neu = m6.fstab_neu(FSTAB)
        self.assertIn("/  ext4  defaults,noatime,commit=600  0  1", neu)
        self.assertEqual(neu.count("tmpfs /tmp tmpfs"), 1)
        self.assertEqual(m6.fstab_neu(neu), neu)                      # wiederholbar
        self.assertEqual(m6.fstab_alt(neu), FSTAB)
        self.assertIsNone(m6.fstab_neu("proc /proc proc defaults 0 0\n"))
        self.assertNotIn("tmpfs /tmp tmpfs", m6.fstab_neu(FSTAB, ["/tmp"]))

    def test_einrichten_und_zuruecknehmen(self):
        self.anlage()
        f, befehle = self.lauf()
        self.assertTrue(m6.schritt("/etc/emm", self.daten, lauf=f, ausgabe=lambda t: None, wurzel=self.w))
        self.assertIn("commit=600", self.text("etc", "fstab"))
        self.assertEqual(self.text("etc", "fstab.vor-6"), FSTAB)
        self.assertIn("Storage=volatile", self.text("etc", "systemd", "journald.conf.d", "emm.conf"))
        self.assertIn("/run/emm/status 2775 emm emm", self.text("etc", "tmpfiles.d", "emm.conf"))
        self.assertIn("vm.dirty_expire_centisecs", self.text("etc", "sysctl.d", "90-emm-karte.conf"))
        self.assertFalse(os.path.exists(os.path.join(self.daten, "bericht", "netzabruf.json")))
        m6.zurueck(lauf=f, ausgabe=lambda t: None, wurzel=self.w)
        self.assertEqual(self.text("etc", "fstab"), FSTAB)

    def test_container_und_fehler_lassen_fstab_in_ruhe(self):
        for kw in ({"container": True}, {"mount": 1}, {"pruefen": 1}):
            shutil.rmtree(os.path.join(self.w, "etc"), True)
            shutil.rmtree(os.path.join(self.daten, "bericht"), True)
            self.anlage()
            f, befehle = self.lauf(**kw)
            m6.schritt("/etc/emm", self.daten, lauf=f, ausgabe=lambda t: None, wurzel=self.w)
            self.assertEqual(self.text("etc", "fstab"), FSTAB, kw)
            self.assertFalse(os.path.exists(os.path.join(self.w, "etc", "sysctl.d", "90-emm-karte.conf")), kw)

    def test_testordner_wird_nicht_angefasst(self):
        self.assertFalse(m6.schritt(os.path.join(self.w, "etc", "emm"), self.daten))


if __name__ == "__main__":
    unittest.main()
