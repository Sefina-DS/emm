"""Installer `install_ems.sh` (Release-Plan R1.5): läuft in einem Wegwerf-Ordner (EMM_WURZEL) mit einer Attrappe für systemctl. Nur unter Linux."""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
WERKZEUGE = os.path.dirname(HIER)
SKRIPT = os.path.join(HIER, "install_ems.sh")

TEST_OK = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n"


def schreibe(pfad, text):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w", encoding="utf-8") as f:
        f.write(text)


def lies(pfad):
    with open(pfad, encoding="utf-8") as f:
        return f.read()


def mini_export(ziel, version):
    """Kleiner Exportordner mit den echten Update-Werkzeugen und kleinen Platzhaltern für Code und Units."""
    schreibe(ziel + "/regler/emm/VERSION", version + "\n")
    schreibe(ziel + "/regler/emm/__init__.py", "")
    schreibe(ziel + "/regler/emm/version.py", "")
    schreibe(ziel + "/regler/tests/__init__.py", "")
    schreibe(ziel + "/regler/tests/test_architektur.py", TEST_OK)
    schreibe(ziel + "/regler/tests/test_version.py", TEST_OK)
    schreibe(ziel + "/regler/systemd/emm-gui.service", "[Service]\nExecStart=/usr/bin/python3 -m emm gui --port 80\n")
    schreibe(ziel + "/regler/systemd/emm-regler.service", "[Service]\nExecStart=/usr/bin/python3 -m emm regler\n")
    schreibe(ziel + "/kommunikator/emm-kommunikator@.service", "[Service]\nExecStart=/x %i\n")
    schreibe(ziel + "/regler/systemd/emm-prognose.service", "[Service]\nExecStart=/usr/bin/python3 -m emm prognose\n")
    schreibe(ziel + "/regler/systemd/emm-lastautomatik.service", "[Service]\nExecStart=/usr/bin/python3 -m emm lasttreiber\n")
    schreibe(ziel + "/sicherung/emm-sicherung.service", "[Service]\nExecStart=/usr/bin/python3 /opt/emm-sicherung/emm_sicherung.py\n")
    schreibe(ziel + "/logpflege/emm-log-pflege.timer", "[Timer]\nOnCalendar=daily\n")
    schreibe(ziel + "/kommunikator/konfig/shelly-http-01.toml", 'transport = "http-rpc"\ntreiber = "shelly"\n')
    schreibe(ziel + "/kommunikator/konfig/solax-rs485-01.toml", 'transport = "rs485"\n')
    schreibe(ziel + "/kommunikator/konfig/shelly-zaehler-01.toml", "transport = \"http-rpc\"\ntreiber = \"shelly\"\n")
    schreibe(ziel + "/watchdog/energy-watchdog.service", "[Service]\nExecStart=/opt/energy-watchdog/energy_watchdog.py\n")
    schreibe(ziel + "/watchdog/energy-watchdog.logrotate", "/var/log/energy-watchdog.log {\n}\n")
    os.makedirs(ziel + "/update", exist_ok=True)
    for n in ("emm_update.py", "emm_update_dienst.py", "quelle_github.py", "paket.py", "emm-update.service"):
        shutil.copy(os.path.join(WERKZEUGE, "update", n), ziel + "/update/" + n)


@unittest.skipIf(os.name == "nt", "Der Installer ist ein Shell-Skript für Linux")
class Installer(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)
        self.wurzel = os.path.join(self.w, "w")
        self.bin = os.path.join(self.w, "bin")
        self.log = os.path.join(self.w, "systemctl.log")
        os.makedirs(self.bin)
        os.makedirs(self.wurzel)
        schreibe(self.bin + "/systemctl", '#!/bin/sh\necho "$@" >> "%s"\n[ "$1" = is-active ] && echo active\nexit 0\n' % self.log)
        os.chmod(self.bin + "/systemctl", 0o755)
        self.q = os.path.join(self.w, "export")

    def export(self, version="0.2.0"):
        shutil.rmtree(self.q, ignore_errors=True)
        mini_export(self.q, version)

    def lauf(self, **env):
        e = dict(os.environ, EMM_WURZEL=self.wurzel, PATH=self.bin + os.pathsep + os.environ["PATH"], NACHWARTEN="0", PYTHONDONTWRITEBYTECODE="1")
        e.update(env)
        e.pop("ARCHIV", None) if "ARCHIV" not in env else None
        if "ARCHIV" not in env and "QUELLE" not in env:
            e["QUELLE"] = self.q
        return subprocess.run(["sh", SKRIPT], capture_output=True, text=True, env=e, timeout=120)

    def systemctl(self):
        try:
            with open(self.log) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def p(self, *teile):
        return os.path.join(self.wurzel, *teile)

    def test_frische_installation(self):
        self.export()
        r = self.lauf()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(self.p("opt/emm/emm/VERSION")) as f:
            self.assertEqual(f.read().strip(), "0.2.0")
        for u in ("emm-gui.service", "emm-update.service", "emm-kommunikator@.service", "energy-watchdog.service"):
            self.assertTrue(os.path.exists(self.p("etc/systemd/system", u)), u)
        t = lies(self.p("etc/emm/update.toml"))
        self.assertIn('daten = "%s"' % self.p("mnt/emmdata/data"), t)
        self.assertIn("gui_port = 80", t)
        self.assertIn('"wechselrichter": []', lies(self.p("mnt/emmdata/data/konfig/anlage.json")))
        self.assertTrue(os.path.exists(self.p("etc/emm/kommunikator.vorlagen/solax-rs485-01.toml")))
        self.assertTrue(os.path.exists(self.p("etc/emm/kommunikator/shelly-http-01.toml")))
        self.assertFalse(os.path.exists(self.p("etc/emm/kommunikator/solax-rs485-01.toml")))         # RS485-Geräte gehören dem Betreiber, nie automatisch
        self.assertIn('"sd": {"aktiv": true}', lies(self.p("etc/energy-watchdog/einstellungen.json")))
        self.assertTrue(os.path.exists(self.p("etc/logrotate.d/energy-watchdog")))
        regel = lies(self.p("etc/udev/rules.d/99-emm-rs485.rules"))                                  # allgemeine Latenzregel, ohne Seriennummer
        self.assertIn('ATTR{latency_timer}="1"', regel)
        self.assertNotIn("ATTRS{serial}", regel)
        self.assertIn('"aktiv": true', lies(self.p("etc/emm/verbindungen.json")))                    # frische Anlage: Verbindungen werden automatisch angelegt
        log = self.systemctl()
        for d in ("emm-gui.service", "emm-update.service", "emm-regler.service", "emm-kommunikator@shelly-http-01.service", "energy-watchdog.service"):
            self.assertIn("enable " + d, log)
            self.assertIn("restart " + d, log)
        for d in ("emm-prognose.service", "emm-lastautomatik.service", "emm-sicherung.service", "emm-log-pflege.timer"):
            self.assertIn("enable --now " + d, log)                                                           # eingeschaltet, aber nie neu gestartet (Lasten!)
            self.assertNotIn("restart " + d, log)
        self.assertFalse([z for z in log if "poller" in z])
        self.assertNotIn("emm-update.service: ", r.stdout.replace("emm-update.service: active", ""))

    def test_shelly_zaehler_dienst_nur_bei_gewaehlter_shelly_quelle(self):
        self.export()
        r = self.lauf()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse([z for z in self.systemctl() if "emm-shelly-zaehler" in z])              # frische, leere Anlage: kein Zähler
        schreibe(self.p("mnt/emmdata/data/konfig/anlage.json"), '{"netzzaehler": {"quelle": "shelly:192.0.2.71"}}\n')
        self.export("0.3.0")
        r = self.lauf()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("enable emm-kommunikator@shelly-zaehler-01.service", self.systemctl())
        self.assertIn("restart emm-kommunikator@shelly-zaehler-01.service", self.systemctl())
        self.assertTrue(os.path.exists(self.p("etc/emm/kommunikator/shelly-zaehler-01.toml")))
        self.assertFalse([z for z in self.systemctl() if "enable emm-shelly-zaehler" in z])

    def test_bestehende_rs485_konfiguration_schaltet_die_automatik_nicht_ein(self):
        self.export()
        schreibe(self.p("etc/emm/kommunikator/hand-rs485-01.toml"), "# von Hand\n")
        r = self.lauf()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(self.p("etc/emm/verbindungen.json")))
        self.assertEqual(lies(self.p("etc/emm/kommunikator/hand-rs485-01.toml")), "# von Hand\n")

    def test_zweiter_lauf_aendert_nichts_und_behaelt_konfiguration(self):
        self.export()
        self.assertEqual(self.lauf().returncode, 0)
        schreibe(self.p("mnt/emmdata/data/konfig/anlage.json"), '{"meine": "anlage"}\n')
        schreibe(self.p("etc/emm/kommunikator/shelly-http-01.toml"), "# vom Betreiber geändert\n")
        schreibe(self.p("etc/energy-watchdog/einstellungen.json"), '{"sd": {"aktiv": false}}\n')
        r = self.lauf()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("schon installiert", r.stdout)
        self.assertEqual(lies(self.p("mnt/emmdata/data/konfig/anlage.json")), '{"meine": "anlage"}\n')
        self.assertEqual(lies(self.p("etc/emm/kommunikator/shelly-http-01.toml")), "# vom Betreiber geändert\n")
        self.assertEqual(lies(self.p("etc/energy-watchdog/einstellungen.json")), '{"sd": {"aktiv": false}}\n')

    def test_neuere_version_wird_eingespielt_und_konfiguration_bleibt(self):
        self.export("0.2.0")
        self.assertEqual(self.lauf().returncode, 0)
        schreibe(self.p("mnt/emmdata/data/konfig/anlage.json"), '{"meine": "anlage"}\n')
        self.export("0.3.0")
        r = self.lauf()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(lies(self.p("opt/emm/emm/VERSION")).strip(), "0.3.0")
        self.assertEqual(lies(self.p("mnt/emmdata/data/konfig/anlage.json")), '{"meine": "anlage"}\n')
        self.assertTrue(os.path.isdir(self.p("opt/emm-releases")))

    def test_ohne_watchdog_und_shelly_und_anderer_port(self):
        self.export()
        r = self.lauf(WATCHDOG="nein", SHELLY="nein", PORT="8080")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(self.p("etc/energy-watchdog")))
        self.assertFalse(os.path.exists(self.p("etc/emm/kommunikator/shelly-http-01.toml")))
        self.assertFalse([z for z in self.systemctl() if "energy-watchdog" in z or "shelly" in z])
        self.assertIn("--port 8080", lies(self.p("etc/systemd/system/emm-gui.service.d/port.conf")))
        self.assertIn("gui_port = 8080", lies(self.p("etc/emm/update.toml")))

    def test_archiv_mit_pruefsumme(self):
        self.export()
        subprocess.run([sys.executable, os.path.join(self.q, "update", "paket.py"), "--export", self.q, "--ziel", os.path.join(self.w, "arch")], check=True, capture_output=True)
        archiv = os.path.join(self.w, "arch", "emm-0.2.0.tar.gz")
        with open(archiv, "rb") as f:
            summe = hashlib.sha256(f.read()).hexdigest()
        r = self.lauf(ARCHIV=archiv, SHA256="0" * 64)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Prüfsumme", r.stderr)
        self.assertFalse(os.path.exists(self.p("opt/emm")))                              # nichts installiert
        r = self.lauf(ARCHIV=archiv, SHA256=summe)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.lauf(ARCHIV=archiv)
        self.assertIn("keine Prüfsumme", r.stdout)

    def test_frische_installation_journal_und_wlan_region(self):
        self.export()
        r = self.lauf()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        j = lies(self.p("etc/systemd/journald.conf.d/emm.conf"))
        for z in ("Storage=persistent", "SystemMaxUse=1G", "MaxRetentionSec=3month"):
            self.assertIn(z, j)
        self.assertIn("ieee80211_regdom=DE", lies(self.p("etc/modprobe.d/emm-wlan-region.conf")))           # Europe/Berlin -> DE
        self.assertFalse(os.path.exists(self.p("etc/fstab")))                                              # ohne DATENTRAEGER wird die fstab nicht angefasst
        r = self.lauf(ZEITZONE="Europe/London", WLAN_REGION="")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        schreibe(self.p("etc/systemd/journald.conf.d/emm.conf"), "[Journal]\nSystemMaxUse=5G\n")
        self.lauf()
        self.assertIn("5G", lies(self.p("etc/systemd/journald.conf.d/emm.conf")))                          # eigene Datei bleibt

    def test_wlan_stabil(self):
        self.export()
        self.assertEqual(self.lauf().returncode, 0)
        with open(self.wurzel + "/etc/NetworkManager/conf.d/90-emm-wlan.conf", encoding="utf-8") as f:
            nm = f.read()
        self.assertIn("connection.autoconnect-retries=0", nm)
        self.assertIn("wifi.powersave=2", nm)
        with open(self.wurzel + "/etc/modprobe.d/emm-wlan-stabil.conf", encoding="utf-8") as f:
            self.assertIn("options brcmfmac roamoff=1 feature_disable=0x82000", f.read())
        with open(self.wurzel + "/etc/energy-watchdog/einstellungen.json", encoding="utf-8") as f:
            self.assertFalse(json.load(f)["wlan"]["aktiv"])

    def test_wlan_stabil_abschaltbar_und_watchdog_bei_wlan_netzzugang(self):
        self.export()
        self.assertEqual(self.lauf(WLAN_STABIL="nein", STANDARD_SCHNITTSTELLE="wlan0").returncode, 0)
        self.assertFalse(os.path.exists(self.wurzel + "/etc/modprobe.d/emm-wlan-stabil.conf"))
        with open(self.wurzel + "/etc/energy-watchdog/einstellungen.json", encoding="utf-8") as f:
            d = json.load(f)
        self.assertEqual(d["wlan"], {"aktiv": True, "schnittstelle": "wlan0"})
        self.assertTrue(d["sd"]["aktiv"])

    def test_zusatzdienste_koennen_ausbleiben(self):
        self.export()
        r = self.lauf(ZUSATZDIENSTE="nein")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse([z for z in self.systemctl() if "emm-lastautomatik" in z or "emm-sicherung" in z or "emm-prognose" in z or "log-pflege" in z])

    def test_keine_wlan_region_fuer_andere_zeitzonen(self):
        self.export()
        r = self.lauf(ZEITZONE="Europe/London")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(self.p("etc/modprobe.d/emm-wlan-region.conf")))

    def test_datentraeger_per_uuid_mit_bind_mount_fuer_var_log(self):
        self.export()
        r = self.lauf(DATENTRAEGER="UUID=1234-ABCD", DATENTRAEGER_DATEISYSTEM="ext4")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        fstab = lies(self.p("etc/fstab")).splitlines()
        self.assertIn("UUID=1234-ABCD /mnt/emmdata ext4 defaults,nofail 0 2", fstab)
        self.assertIn("/mnt/emmdata/var-log /var/log none bind,nofail 0 0", fstab)
        self.assertTrue(os.path.isdir(self.p("mnt/emmdata/var-log")))
        self.lauf(DATENTRAEGER="UUID=1234-ABCD", DATENTRAEGER_DATEISYSTEM="ext4")                         # zweiter Lauf: nichts doppelt
        self.assertEqual(lies(self.p("etc/fstab")).splitlines(), fstab)

    def test_datentraeger_ohne_log_und_falsche_eingaben(self):
        self.export()
        r = self.lauf(DATENTRAEGER="UUID=1234-ABCD", LOG_AUF_DATENTRAEGER="nein")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("/var/log", lies(self.p("etc/fstab")))
        for env in ({"DATENTRAEGER": "irgendwas"}, {"DATENTRAEGER": "UUID=x y"}, {"DATENTRAEGER": "/dev/sda1"}, {"LOG_AUF_DATENTRAEGER": "vielleicht"}, {"WLAN_REGION": "deutschland"}):
            r = self.lauf(**env)
            self.assertNotEqual(r.returncode, 0, env)
            self.assertIn("FEHLER", r.stderr, env)

    def test_eingaben_werden_abgelehnt(self):
        self.export()
        for env in ({"PORT": "abc"}, {"PORT": "0"}, {"PORT": "70000"}, {"WATCHDOG": "vielleicht!"}, {"QUELLE": os.path.join(self.w, "nichts")}, {"ARCHIV": os.path.join(self.w, "gibtsnicht.tar.gz")}):
            r = self.lauf(**env)
            self.assertNotEqual(r.returncode, 0, env)
            self.assertIn("FEHLER", r.stderr, env)
        self.assertFalse(os.path.exists(self.p("opt/emm")))
        e = dict(os.environ, EMM_WURZEL=self.wurzel, PATH=self.bin + os.pathsep + os.environ["PATH"])
        e.pop("QUELLE", None)
        r = subprocess.run(["sh", SKRIPT], capture_output=True, text=True, env=e)
        self.assertIn("ARCHIV=", r.stderr)

    def test_entwicklungsstand_nur_mit_ausdruecklichem_ja(self):
        self.export("0.2.0-dev")
        r = self.lauf()
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(self.p("opt/emm/emm")))
        r = self.lauf(ENTWICKLUNG="ja")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_kaputtes_paket_installiert_nichts(self):
        self.export()
        schreibe(self.q + "/regler/tests/test_architektur.py", "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_k(self):\n        self.fail('x')\n")
        r = self.lauf()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Einspielen fehlgeschlagen", r.stderr)
        self.assertFalse(os.path.exists(self.p("opt/emm/emm")))
        self.assertFalse([z for z in self.systemctl() if z.startswith("enable")])


if __name__ == "__main__":
    unittest.main()
