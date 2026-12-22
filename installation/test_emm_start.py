"""Startskript `emm-start.sh`: holt ein Release von einem lokalen Ersatz für GitHub (nur Loopback), prüft es und ruft den Installer auf. Nur unter Linux."""
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
import test_installer as ti                       # noqa: E402

SKRIPT = os.path.join(HIER, "emm-start.sh")


def paket(export, ziel):
    subprocess.run([sys.executable, os.path.join(export, "update", "paket.py"), "--export", export, "--ziel", ziel], check=True, capture_output=True)


class Ersatz(http.server.BaseHTTPRequestHandler):
    """Spielt GitHub: /repos/o/r/releases und die Anhänge unter /dl/<Name> (öffentlich) oder /assets/<Name> (nur mit Token)."""
    daten = {}
    erwartet = None
    anfragen = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        k = self.__class__
        k.anfragen.append((self.path, self.headers.get("Authorization")))
        if self.path.startswith("/assets/") and k.erwartet and self.headers.get("Authorization") != "Bearer " + k.erwartet:
            self.send_error(404)
            return
        if self.path.startswith("/repos/o/r/releases") and k.erwartet and self.headers.get("Authorization") != "Bearer " + k.erwartet:
            self.send_error(404)
            return
        if self.path.startswith("/repos/o/r/releases"):
            body = json.dumps(k.daten["releases"]).encode()
        elif self.path.startswith(("/dl/", "/assets/")):
            n = self.path.split("/", 2)[2]
            body = k.daten["dateien"].get(n)
            if body is None:
                self.send_error(404)
                return
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipIf(os.name == "nt", "Das Startskript ist ein Shell-Skript für Linux")
class Start(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)
        self.wurzel = os.path.join(self.w, "w")
        self.bin = os.path.join(self.w, "bin")
        self.log = os.path.join(self.w, "systemctl.log")
        os.makedirs(self.bin)
        os.makedirs(self.wurzel)
        ti.schreibe(self.bin + "/systemctl", '#!/bin/sh\necho "$@" >> "%s"\n[ "$1" = is-active ] && echo active\nexit 0\n' % self.log)
        os.chmod(self.bin + "/systemctl", 0o755)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ersatz)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        Ersatz.erwartet = None
        Ersatz.anfragen = []
        self.dateien = {}
        self.releases = []

    def veroeffentlichen(self, version, vorab=None, entwurf=False, mit_summe=True, falsche_summe=False):
        q = os.path.join(self.w, "export-" + version)
        ti.mini_export(q, version)
        os.makedirs(os.path.join(q, "installation"), exist_ok=True)
        shutil.copy(os.path.join(ti.HIER, "install_ems.sh"), os.path.join(q, "installation", "install_ems.sh"))
        ziel = os.path.join(self.w, "arch-" + version)
        paket(q, ziel)
        name = "emm-%s.tar.gz" % version
        with open(os.path.join(ziel, name), "rb") as f:
            daten = f.read()
        summe = hashlib.sha256(daten).hexdigest() if not falsche_summe else "0" * 64
        self.dateien[name] = daten
        self.dateien[name + ".sha256"] = ("%s  %s\n" % (summe, name)).encode()
        b = "http://127.0.0.1:%d" % self.port
        assets = [{"name": name, "url": b + "/assets/" + name, "browser_download_url": b + "/dl/" + name}]
        if mit_summe:
            assets.append({"name": name + ".sha256", "url": b + "/assets/" + name + ".sha256", "browser_download_url": b + "/dl/" + name + ".sha256"})
        self.releases.append({"tag_name": "v" + version, "draft": entwurf, "prerelease": ("beta" in version) if vorab is None else vorab, "assets": assets})
        Ersatz.daten = {"releases": self.releases, "dateien": self.dateien}

    def lauf(self, *args, **env):
        e = dict(os.environ, EMM_WURZEL=self.wurzel, PATH=self.bin + os.pathsep + os.environ["PATH"], NACHWARTEN="0", PYTHONDONTWRITEBYTECODE="1",
                 EMM_API="http://127.0.0.1:%d" % self.port, EMM_REPO="o/r")
        e.update(env)
        return subprocess.run(["sh", SKRIPT, *args], capture_output=True, text=True, env=e, timeout=180, stdin=subprocess.DEVNULL)

    def p(self, *t):
        return os.path.join(self.wurzel, *t)

    def test_neuestes_stabiles_wird_installiert_beta_nur_ohne_stabil(self):
        self.veroeffentlichen("0.2.0-beta.1")
        self.veroeffentlichen("0.2.0-beta.3")
        r = self.lauf("--ja")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(ti.lies(self.p("opt/emm/emm/VERSION")).strip(), "0.2.0-beta.3")      # kein stabiles da: das neueste Beta
        self.assertIn("Beta", r.stdout)
        self.veroeffentlichen("0.1.0")                                                          # ein stabiles, auch wenn niedriger: Stable gilt zuerst
        r = self.lauf("--pruefen")
        self.assertIn("EMM 0.1.0 (Stabil)", r.stdout)

    def test_pruefen_veraendert_nichts_und_frage_ohne_eingabe_bricht_ab(self):
        self.veroeffentlichen("0.2.0")
        r = self.lauf("--pruefen")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(self.p("opt/emm")))
        r = self.lauf()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--ja", r.stderr)
        self.assertFalse(os.path.exists(self.p("opt/emm")))

    def test_falsche_pruefsumme_installiert_nichts(self):
        self.veroeffentlichen("0.2.0", falsche_summe=True)
        r = self.lauf("--ja")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Prüfsumme des Archivs stimmt nicht", r.stderr)
        self.assertFalse(os.path.exists(self.p("opt/emm")))
        self.assertFalse([z for z in open(self.log).read().splitlines()] if os.path.exists(self.log) else [])

    def test_ohne_pruefsummendatei_oder_als_entwurf_kein_release(self):
        self.veroeffentlichen("0.2.0", mit_summe=False)
        self.veroeffentlichen("0.3.0", entwurf=True)
        r = self.lauf("--ja")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("kein passendes Release", r.stderr)
        self.assertFalse(os.path.exists(self.p("opt/emm")))

    def test_bestimmte_version_und_zweiter_lauf(self):
        self.veroeffentlichen("0.2.0")
        self.veroeffentlichen("0.3.0")
        r = self.lauf("--ja", VERSION="0.2.0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(ti.lies(self.p("opt/emm/emm/VERSION")).strip(), "0.2.0")
        r = self.lauf("--ja", VERSION="0.2.0")
        self.assertEqual(r.returncode, 0)
        self.assertIn("schon installiert", r.stdout)
        r = self.lauf("--ja", VERSION="9.9.9")
        self.assertIn("kein passendes Release", r.stderr)

    def test_privates_repo_token_nie_in_der_ausgabe_und_nur_mit_rechten_600(self):
        self.veroeffentlichen("0.2.0")
        Ersatz.erwartet = "attrappe-zugang-123"
        r = self.lauf("--ja")
        self.assertNotEqual(r.returncode, 0)                                                    # ohne Token: 404 vom Ersatz
        datei = os.path.join(self.w, "token.json")
        ti.schreibe(datei, json.dumps({"token": Ersatz.erwartet}))
        os.chmod(datei, 0o644)
        r = self.lauf("--ja", GITHUB_TOKENDATEI=datei)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("nur für den Besitzer", r.stderr)
        os.chmod(datei, 0o600)
        r = self.lauf("--ja", GITHUB_TOKENDATEI=datei)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(Ersatz.erwartet, r.stdout + r.stderr)
        self.assertTrue(any(a == "Bearer " + Ersatz.erwartet for _, a in Ersatz.anfragen))

    def test_eingaben_werden_abgelehnt(self):
        for args, env in ((["--gibtsnicht"], {}), (["--ja"], {"KANAL": "nachts"}), (["--ja"], {"EMM_REPO": "ohneschrägstrich"})):
            r = self.lauf(*args, **env)
            self.assertNotEqual(r.returncode, 0, (args, env))
            self.assertIn("FEHLER", r.stderr)

    def test_hilfe(self):
        r = self.lauf("--hilfe")
        self.assertEqual(r.returncode, 0)
        self.assertIn("--pruefen", r.stdout)

    def test_skript_enthaelt_keine_zugangsdaten_und_keine_privaten_adressen(self):
        t = ti.lies(SKRIPT)
        for muster in ("192.168.", "10.0.", "ghp_", "github_pat_", "passwort="):
            self.assertNotIn(muster, t)


if __name__ == "__main__":
    unittest.main()
