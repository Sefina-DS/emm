"""emm-update und Paketbau (Release-Plan R1.2, R1.3): Archiv, MANIFEST, Einspielen, Nachprüfung, Rückweg. Alles in Temp-Ordnern mit Attrappe für systemctl."""
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import time
import unittest

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
import emm_update as eu                                              # noqa: E402
import paket                                                         # noqa: E402

TEST_OK = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n"
TEST_KAPUTT = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_kaputt(self):\n        self.assertTrue(False)\n"


def schreibe(pfad, text, binaer=False):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "wb" if binaer else "w", **({} if binaer else {"encoding": "utf-8"})) as f:
        f.write(text)


def baue_export(wurzel, version, inhalt="a = 1\n", tests=TEST_OK, extra=None, units=None):
    """Mini-Exportordner mit Paket `emm`, Tests, einer Unit und einem Hilfsskript."""
    e = os.path.join(wurzel, "export-" + version)
    schreibe(os.path.join(e, "regler", "emm", "VERSION"), version + "\n")
    schreibe(os.path.join(e, "regler", "emm", "__init__.py"), "")
    schreibe(os.path.join(e, "regler", "emm", "modul.py"), inhalt)
    schreibe(os.path.join(e, "regler", "tests", "__init__.py"), "")
    schreibe(os.path.join(e, "regler", "tests", "test_architektur.py"), tests)
    schreibe(os.path.join(e, "regler", "tests", "test_version.py"), TEST_OK)
    for n, t in (units or {"emm-gui.service": "[Service]\nExecStart=/usr/bin/python3 -m emm gui\n",
                           "emm-kommunikator@.service": "[Service]\nExecStart=/usr/bin/python3 -m emm kommunikator --konfig /etc/emm/kommunikator/%i.toml\n",
                           "emm-lastautomatik.service": "[Service]\nExecStart=/usr/bin/python3 -m emm lasttreiber\n"}).items():
        schreibe(os.path.join(e, "regler" if n == "emm-gui.service" else "kommunikator", "systemd" if n == "emm-gui.service" else "", n) if n != "emm-gui.service" else os.path.join(e, "regler", "systemd", n), t)
    for rel, t in (extra or {}).items():
        schreibe(os.path.join(e, rel), t)
    return e


class Attrappe:
    """systemctl-Ersatz. `dienste`: Name -> (aktiviert, aktiv). Neustart eines Kommunikators schreibt einen frischen Status mit der installierten Version."""

    def __init__(self, p, dienste, kaputt=()):
        self.p, self.d, self.kaputt, self.log, self.fehl = p, dict(dienste), set(kaputt), [], []
        self.alte_version_melden = False

    def dienste(self):
        return sorted(self.d)

    def ist_aktiv(self, n):
        return self.d[n][1]

    def ist_aktiviert(self, n):
        return self.d[n][0]

    def daemon_reload(self):
        self.log.append("reload")

    def fehlgeschlagen(self):
        return list(self.fehl)

    def neustart(self, n):
        self.log.append(n)
        if n in self.kaputt:
            self.d[n] = (self.d[n][0], False)
            return
        self.d[n] = (self.d[n][0], True)
        self.status(n)

    def status(self, n):
        if n.startswith("emm-kommunikator@"):
            v = "0.0.1" if self.alte_version_melden else eu.lese_version(os.path.join(self.p.opt, "emm", "VERSION"))
            inst = n.split("@", 1)[1].rsplit(".", 1)[0]
            eu.schreibe_json(os.path.join(self.p.lauf, inst, "status.json"), {"ts": time.time(), "version": v})


def system(wurzel, version="0.1.0", aktiv=("emm-gui.service", "emm-kommunikator@solax-rs485-01.service", "emm-lastautomatik.service"), kaputt=()):
    """Installiertes System mit alter Version, Units, Konfiguration."""
    p = eu.Pfade(wurzel)
    schreibe(os.path.join(p.opt, "emm", "VERSION"), version + "\n")
    schreibe(os.path.join(p.opt, "emm", "__init__.py"), "")
    schreibe(os.path.join(p.opt, "emm", "modul.py"), "a = 0\n")
    schreibe(os.path.join(p.konfig, "kommunikator", "solax-rs485-01.toml"), "transport = \"rs485\"\n")
    schreibe(os.path.join(p.daten, "konfig", "anlage.json"), "{}")
    for n in ("emm-gui.service", "emm-lastautomatik.service", "emm-kommunikator@.service"):
        schreibe(os.path.join(p.units, n), "[Service]\nExecStart=/alt\n")
    eu.schreibe_json(os.path.join(p.zustand, "units.json"), {n: eu.sha256(os.path.join(p.units, n)) for n in os.listdir(p.units)})      # frühere Installation durch emm-update
    sc = Attrappe(p, {n: (True, True) for n in aktiv} | {"emm-prognose.service": (False, False)}, kaputt)
    for n in aktiv:
        sc.status(n)
    return p, sc


def archiv_aus(wurzel, version, **kw):
    e = baue_export(wurzel, version, **kw)
    a, summe, v, n = paket.baue(e, os.path.join(wurzel, "archive"))
    return a, summe


class Paketbau(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)

    def test_reproduzierbar_und_manifest(self):
        e = baue_export(self.w, "0.2.0")
        a1, s1, v, n = paket.baue(e, os.path.join(self.w, "o1"))
        a2, s2, _, _ = paket.baue(e, os.path.join(self.w, "o2"))
        self.assertEqual((s1, v), (s2, "0.2.0"))
        self.assertTrue(os.path.basename(a1) == "emm-0.2.0.tar.gz")
        with open(a1 + ".sha256") as f:
            self.assertEqual(f.read().split()[0], s1)
        paket_dir, version = eu.entpacke(a1, os.path.join(self.w, "x"), s1)
        self.assertEqual(version, "0.2.0")
        self.assertTrue(os.path.exists(os.path.join(paket_dir, "MANIFEST")))

    def test_ungueltige_version_wird_abgelehnt(self):
        e = baue_export(self.w, "0.2.0")
        schreibe(os.path.join(e, "regler", "emm", "VERSION"), "v2\n")
        with self.assertRaises(SystemExit):
            paket.baue(e, os.path.join(self.w, "o"))

    def test_keine_pycache_und_kein_marker(self):
        e = baue_export(self.w, "0.2.0", extra={"regler/emm/__pycache__/x.pyc": "x", ".emm-export": "m"})
        a, _, _, _ = paket.baue(e, os.path.join(self.w, "o"))
        with tarfile.open(a) as t:
            namen = t.getnames()
        self.assertFalse([n for n in namen if "__pycache__" in n or n.endswith(".emm-export")])


class Einstellungen(unittest.TestCase):
    def test_update_toml(self):
        w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, w, True)
        p = eu.Pfade(w)
        self.assertEqual((p.daten, p.gui_port), (w + "/mnt/emmdata/data", 80))
        schreibe(os.path.join(p.konfig, "update.toml"), 'daten = "/var/lib/emm/data"\ngui_port = 8081\n')
        p = eu.Pfade(w)
        self.assertEqual((p.daten, p.gui_port), ("/var/lib/emm/data", 8081))
        schreibe(os.path.join(p.konfig, "update.toml"), 'daten = "relativ"\ngui_port = true\n')
        p = eu.Pfade(w)
        self.assertEqual((p.daten, p.gui_port), (w + "/mnt/emmdata/data", 80))                 # ungültige Werte werden ignoriert


class Archivpruefung(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)

    def _archiv(self, mitglieder, name="emm-0.2.0.tar.gz"):
        pfad = os.path.join(self.w, name)
        with tarfile.open(pfad, "w:gz") as t:
            for n, daten, typ in mitglieder:
                ti = tarfile.TarInfo(n)
                ti.type = typ
                if typ == tarfile.SYMTYPE:
                    ti.linkname = "/etc/passwd"
                    t.addfile(ti)
                else:
                    ti.size = len(daten)
                    t.addfile(ti, io.BytesIO(daten))
        return pfad

    def test_pfad_nach_aussen_und_verweis(self):
        for n, typ in (("../boese", tarfile.REGTYPE), ("/abs", tarfile.REGTYPE), ("emm-0.2.0/link", tarfile.SYMTYPE)):
            a = self._archiv([(n, b"x", typ)])
            with self.assertRaises(eu.UpdateFehler, msg=n):
                eu.entpacke(a, os.path.join(self.w, "e"))

    def test_veraendertes_archiv_und_manifest(self):
        e = baue_export(self.w, "0.2.0")
        a, summe, _, _ = paket.baue(e, os.path.join(self.w, "o"))
        with self.assertRaises(eu.UpdateFehler):
            eu.entpacke(a, os.path.join(self.w, "e1"), "0" * 64)                            # falsche Prüfsumme des Archivs
        # Datei im Archiv verändern: MANIFEST stimmt nicht mehr
        neu = os.path.join(self.w, "emm-0.2.0.tar.gz")
        shutil.rmtree(os.path.join(self.w, "e2"), ignore_errors=True)
        eu.entpacke(a, os.path.join(self.w, "e2"))
        schreibe(os.path.join(self.w, "e2", "emm-0.2.0", "regler", "emm", "modul.py"), "a = 666\n")
        with tarfile.open(neu + ".manip", "w:gz") as t:
            t.add(os.path.join(self.w, "e2", "emm-0.2.0"), arcname="emm-0.2.0")
        with self.assertRaises(eu.UpdateFehler):
            eu.entpacke(neu + ".manip", os.path.join(self.w, "e3"))
        # fremde Datei ohne MANIFEST-Eintrag
        schreibe(os.path.join(self.w, "e2", "emm-0.2.0", "regler", "emm", "modul.py"), "a = 1\n")
        schreibe(os.path.join(self.w, "e2", "emm-0.2.0", "fremd.py"), "x")
        with tarfile.open(neu + ".fremd", "w:gz") as t:
            t.add(os.path.join(self.w, "e2", "emm-0.2.0"), arcname="emm-0.2.0")
        with self.assertRaises(eu.UpdateFehler):
            eu.entpacke(neu + ".fremd", os.path.join(self.w, "e4"))

    def test_ordnername_und_version_muessen_passen(self):
        e = baue_export(self.w, "0.2.0")
        a, _, _, _ = paket.baue(e, os.path.join(self.w, "o"))
        d = os.path.join(self.w, "e")
        eu.entpacke(a, d)
        os.rename(os.path.join(d, "emm-0.2.0"), os.path.join(d, "emm-0.9.9"))
        with tarfile.open(os.path.join(self.w, "falsch.tar.gz"), "w:gz") as t:
            t.add(os.path.join(d, "emm-0.9.9"), arcname="emm-0.9.9")
        with self.assertRaises(eu.UpdateFehler):
            eu.entpacke(os.path.join(self.w, "falsch.tar.gz"), os.path.join(self.w, "e5"))


class Einspielen(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)
        self.p, self.sc = system(os.path.join(self.w, "sys"))

    def _lauf(self, archiv, **kw):
        stille = []
        kw.setdefault("schlaf", lambda s: None)
        kw.setdefault("gui", lambda port: True)
        kw.setdefault("warte_nach_s", 0)
        return eu.einspielen(archiv, self.p, self.sc, ausgabe=stille.append, **kw)

    def _version(self):
        return eu.lese_version(os.path.join(self.p.opt, "emm", "VERSION"))

    def test_erfolgreiches_update(self):
        a, summe = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n")
        r = self._lauf(a, summe=summe)
        self.assertEqual(r["ergebnis"], "ok", r)
        self.assertEqual((r["von"], r["nach"]), ("0.1.0", "0.2.0"))
        self.assertEqual(self._version(), "0.2.0")
        with open(os.path.join(self.p.opt, "emm", "modul.py")) as f:
            self.assertEqual(f.read(), "a = 2\n")
        self.assertEqual(self.sc.log[0], "reload")
        neustarts = [n for n in self.sc.log if n != "reload"]
        self.assertEqual(neustarts, ["emm-gui.service", "emm-kommunikator@solax-rs485-01.service", "emm-lastautomatik.service"])        # Lastautomatik zuletzt
        self.assertEqual(self.sc.d["emm-prognose.service"], (False, False))                    # was aus war, bleibt aus
        self.assertTrue(os.path.isdir(os.path.join(self.p.opt, "emm.alt")))
        self.assertTrue(os.path.exists(os.path.join(self.p.zustand, "status.json")))
        self.assertTrue(os.path.exists(os.path.join(self.p.daten, "konfig", "anlage.json")))   # Daten und Konfiguration unberührt

    def test_nur_aktive_dienste_und_nur_wenn_noetig(self):
        a, summe = archiv_aus(self.w, "0.2.0", inhalt="a = 0\n")                              # gleicher Code: nur die Version ändert VERSION
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "ok")
        self.assertNotIn("emm-prognose.service", self.sc.log)

    def test_watchdog_wird_bei_reiner_codeaenderung_nicht_neu_gestartet(self):
        schreibe(os.path.join(self.p.units, "energy-watchdog.service"), "[Service]\nExecStart=/opt/energy-watchdog/w.py\n")
        self.sc.d["energy-watchdog.service"] = (True, True)
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n")
        self.assertEqual(self._lauf(a)["ergebnis"], "ok")
        self.assertNotIn("energy-watchdog.service", self.sc.log)

    def test_eigener_dienst_wird_nicht_mitten_im_lauf_neu_gestartet(self):
        schreibe(os.path.join(self.p.units, "emm-update.service"), "[Service]\nExecStart=/opt/emm-update/emm_update_dienst.py\n")
        self.sc.d["emm-update.service"] = (True, True)
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n")
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "ok")
        self.assertTrue(r.get("selbst_neu"))
        self.assertNotIn("emm-update.service", self.sc.log)

    def test_angekuendigte_version_muss_zum_archiv_passen(self):
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n")
        r = self._lauf(a, erwartet="0.3.0")
        self.assertEqual(r["ergebnis"], "abgelehnt")
        self.assertIn("angekündigt", r["fehler"])
        self.assertEqual(self._version(), "0.1.0")
        self.assertEqual(self._lauf(a, erwartet="0.2.0")["ergebnis"], "ok")

    def test_nicht_neuer_dev_und_trocken(self):
        a, _ = archiv_aus(self.w, "0.1.0")
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "abgelehnt")
        self.assertIn("nicht neuer", r["fehler"])
        self.assertEqual(self._version(), "0.1.0")
        a, _ = archiv_aus(self.w, "0.3.0-dev")
        self.assertEqual(self._lauf(a)["ergebnis"], "abgelehnt")
        a, _ = archiv_aus(self.w, "0.4.0", inhalt="a = 4\n")
        r = self._lauf(a, trocken=True)
        self.assertEqual(r["ergebnis"], "trocken")
        self.assertEqual(self._version(), "0.1.0")
        self.assertEqual(self.sc.log, [])
        self.assertFalse(os.path.exists(self.p.releases))                                      # nichts gesichert, nichts verändert

    def test_beta_wird_eingespielt_und_erzwingen(self):
        a, _ = archiv_aus(self.w, "0.2.0-beta.1", inhalt="a = 2\n")
        self.assertEqual(self._lauf(a)["ergebnis"], "ok")
        a, _ = archiv_aus(self.w, "0.1.5", inhalt="a = 9\n")
        self.assertEqual(self._lauf(a)["ergebnis"], "abgelehnt")                               # älter als 0.2.0-beta.1
        self.assertEqual(self._lauf(a, erzwingen=True)["ergebnis"], "ok")
        self.assertEqual(self._version(), "0.1.5")

    def test_schnelltests_schlagen_fehl_nichts_veraendert(self):
        a, _ = archiv_aus(self.w, "0.2.0", tests=TEST_KAPUTT)
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "abgelehnt")
        self.assertIn("Schnelltests", r["fehler"])
        self.assertEqual(self._version(), "0.1.0")
        self.assertEqual(self.sc.log, [])

    def test_dienst_startet_nicht_rueckweg(self):
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n")
        self.sc.kaputt = {"emm-kommunikator@solax-rs485-01.service"}
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "zurueckgerollt", r)
        self.assertEqual(self._version(), "0.1.0")
        with open(os.path.join(self.p.opt, "emm", "modul.py")) as f:
            self.assertEqual(f.read(), "a = 0\n")
        self.sc.kaputt = set()

    def test_nachpruefung_alte_version_im_status_rueckweg(self):
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n")
        self.sc.alte_version_melden = True
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "zurueckgerollt")
        self.assertIn("meldet Version", r["fehler"])

    def test_neu_fehlgeschlagener_dienst_und_gui_rueckweg(self):
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n")
        ursprung = self.sc.neustart

        def neustart(n):
            ursprung(n)
            self.sc.fehl = ["emm-prognose.service"]
        self.sc.neustart = neustart
        self.assertEqual(self._lauf(a)["ergebnis"], "zurueckgerollt")
        self.sc.fehl = []
        a, _ = archiv_aus(self.w, "0.3.0", inhalt="a = 3\n")
        r = self._lauf(a, gui=lambda port: False)
        self.assertEqual(r["ergebnis"], "zurueckgerollt")
        self.assertIn("Oberfläche", r["fehler"])

    def test_gesperrt(self):
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n")
        r = self._lauf(a, sperre=lambda: "Lastanalyse läuft")
        self.assertEqual(r["ergebnis"], "abgelehnt")
        self.assertIn("Gesperrt", r["fehler"])
        self.assertEqual(self.sc.log, [])

    def test_lokal_geaenderte_unit_wird_nicht_ueberschrieben(self):
        unit = os.path.join(self.p.units, "emm-gui.service")
        schreibe(unit, "[Service]\nExecStart=/mein/eigener/weg\n")                             # lokale Änderung, nie vom Update installiert
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n")
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "ok")
        self.assertTrue(any("emm-gui.service" in w for w in r["warnungen"]))
        with open(unit) as f:
            self.assertIn("/mein/eigener/weg", f.read())
        # mit Erzwingen wird sie ersetzt
        a, _ = archiv_aus(self.w, "0.2.1", inhalt="a = 3\n")
        self.assertEqual(self._lauf(a, erzwinge_units=True)["ergebnis"], "ok")
        with open(unit) as f:
            self.assertNotIn("/mein/eigener/weg", f.read())

    def test_ohne_aufzeichnung_gilt_abweichende_unit_als_lokal_geaendert(self):
        os.remove(os.path.join(self.p.zustand, "units.json"))                                  # System, das noch nie mit emm-update bespielt wurde
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n")
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "ok")
        self.assertEqual(len(r["warnungen"]), 3)
        self.assertNotIn("reload", self.sc.log)

    def test_neue_unit_wird_angelegt_aber_nicht_aktiviert(self):
        units = {"emm-gui.service": "[Service]\nExecStart=/x\n", "emm-neu.service": "[Service]\nExecStart=/neu\n"}
        e = baue_export(self.w, "0.2.0", inhalt="a = 2\n", units=units, extra={})
        schreibe(os.path.join(e, "regler", "systemd", "emm-neu.service"), units["emm-neu.service"])
        a, _, _, _ = paket.baue(e, os.path.join(self.w, "arch"))
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "ok", r)
        self.assertTrue(os.path.exists(os.path.join(self.p.units, "emm-neu.service")))
        self.assertNotIn("emm-neu.service", self.sc.log)

    def test_hoechstens_drei_staende(self):
        for i in range(2, 7):
            a, _ = archiv_aus(self.w, "0.%d.0" % i, inhalt="a = %d\n" % i)
            self.assertEqual(self._lauf(a)["ergebnis"], "ok")
        self.assertEqual(len(os.listdir(self.p.releases)), eu.MAX_STAENDE)

    def test_zurueckrollen_auf_letzten_stand(self):
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n")
        self._lauf(a)
        self.assertEqual(self._version(), "0.2.0")
        eu.zurueckrollen(self.p, self.sc, ausgabe=lambda t: None, schlaf=lambda s: None)
        self.assertEqual(self._version(), "0.1.0")


class Migration(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.w, True)
        self.p, self.sc = system(os.path.join(self.w, "sys"))

    MIG = ("NR = %d\n\n\ndef schritt(konfig, daten):\n    import os\n    pfad = os.path.join(daten, 'konfig', 'anlage.json')\n"
           "    with open(pfad) as f:\n        t = f.read()\n    with open(pfad + '.vor-%d', 'w') as f:\n        f.write(t)\n"
           "    with open(pfad, 'w') as f:\n        f.write('{\"schritt\": %d}')\n")

    def _lauf(self, a, **kw):
        return eu.einspielen(a, self.p, self.sc, ausgabe=lambda t: None, schlaf=lambda s: None, gui=lambda port: True, warte_nach_s=0, **kw)

    def test_migration_laeuft_einmal_und_sichert(self):
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n", extra={"regler/emm/migration/m0001_test.py": self.MIG % (1, 1, 1)})
        r = self._lauf(a)
        self.assertEqual((r["ergebnis"], r["schema"]), ("ok", 1))
        with open(os.path.join(self.p.daten, "konfig", "anlage.json")) as f:
            self.assertEqual(json.load(f), {"schritt": 1})
        self.assertTrue(os.path.exists(os.path.join(self.p.daten, "konfig", "anlage.json.vor-1")))
        with open(os.path.join(self.p.konfig, "schema")) as f:
            self.assertEqual(f.read().strip(), "1")
        a, _ = archiv_aus(self.w, "0.3.0", inhalt="a = 3\n", extra={"regler/emm/migration/m0001_test.py": self.MIG % (1, 1, 1), "regler/emm/migration/m0002_test.py": self.MIG % (2, 2, 2)})
        r = self._lauf(a)
        self.assertEqual(r["schema"], 2)
        with open(os.path.join(self.p.daten, "konfig", "anlage.json.vor-1")) as f:
            self.assertEqual(f.read(), "{}")                                                    # Migration 1 lief nicht noch einmal

    def test_migration_importiert_emm_aus_dem_neuen_paket(self):
        """Neuinstallation: `emm` liegt in keinem Suchpfad, der Schritt muss das Paket trotzdem laden."""
        mig = "NR = 1\n\n\ndef schritt(konfig, daten):\n    from emm.nur_im_paket import WERT\n    assert WERT == 7\n"
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n", extra={"regler/emm/__init__.py": "", "regler/emm/nur_im_paket.py": "WERT = 7\n",
                                                                      "regler/emm/migration/m0001_test.py": mig})
        pfade = list(sys.path)
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "ok", r.get("fehler"))
        self.assertEqual(sys.path, pfade)

    def test_fehler_in_der_migration_geht_auf_den_rueckweg(self):
        mig = "NR = 1\n\n\ndef schritt(konfig, daten):\n    raise ImportError('kaputt')\n"
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n", extra={"regler/emm/migration/m0001_test.py": mig})
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "zurueckgerollt")
        self.assertIn("Migration fehlgeschlagen: ImportError: kaputt", r["fehler"])
        self.assertFalse(os.path.exists(os.path.join(self.p.konfig, "schema")))

    def test_von_der_migration_entfernter_dienst_wird_nicht_erwartet(self):
        """Pi-Fall: Migration 1 entfernt `emm-schatten.timer`, der vorher aktiv war. Die Nachprüfung darf ihn danach nicht als aktiv verlangen (sonst Rückweg)."""
        marker = os.path.join(self.p.daten, "konfig", "weg")
        mig = "NR = 1\n\n\ndef schritt(konfig, daten):\n    import os\n    open(os.path.join(daten, 'konfig', 'weg'), 'w').close()\n"
        self.sc.d["emm-schatten.timer"] = (True, True)
        aktiv, aktiviert = self.sc.ist_aktiv, self.sc.ist_aktiviert
        self.sc.ist_aktiv = lambda n: False if n == "emm-schatten.timer" and os.path.exists(marker) else aktiv(n)
        self.sc.ist_aktiviert = lambda n: False if n == "emm-schatten.timer" and os.path.exists(marker) else aktiviert(n)
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n", extra={"regler/emm/migration/m0001_test.py": mig})
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "ok", r.get("fehler"))

    def test_abgestuerzter_dienst_bleibt_erwartet(self):
        """Ein Dienst, der aktiviert ist, aber nach dem Neustart nicht läuft, ist weiterhin ein Fehler (Rückweg)."""
        marker = os.path.join(self.p.daten, "konfig", "weg")
        mig = "NR = 1\n\n\ndef schritt(konfig, daten):\n    import os\n    open(os.path.join(daten, 'konfig', 'weg'), 'w').close()\n"
        self.sc.d["emm-schatten.timer"] = (True, True)
        aktiv = self.sc.ist_aktiv
        self.sc.ist_aktiv = lambda n: False if n == "emm-schatten.timer" and os.path.exists(marker) else aktiv(n)     # aktiviert bleibt er: abgestürzt
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n", extra={"regler/emm/migration/m0001_test.py": mig})
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "zurueckgerollt")
        self.assertIn("emm-schatten.timer ist nicht aktiv", r["fehler"])
        self.assertFalse(os.path.exists(os.path.join(self.p.konfig, "schema")))           # Rückweg setzt die Marke zurück (vorher gab es keine)

    def test_rueckweg_stellt_vorhandene_schema_marke_wieder_her(self):
        os.makedirs(self.p.konfig, exist_ok=True)
        with open(os.path.join(self.p.konfig, "schema"), "w") as f:
            f.write("0\n")
        mig = "NR = 1\n\n\ndef schritt(konfig, daten):\n    pass\n"
        self.sc.d["emm-schatten.timer"] = (True, True)
        schema = os.path.join(self.p.konfig, "schema")

        def marke():
            with open(schema) as f:
                return f.read().strip()
        self.sc.ist_aktiv = lambda n: not (n == "emm-schatten.timer" and marke() == "1")            # läuft nur, solange die Migration nicht gelaufen ist
        a, _ = archiv_aus(self.w, "0.2.0", inhalt="a = 2\n", extra={"regler/emm/migration/m0001_test.py": mig})
        r = self._lauf(a)
        self.assertEqual(r["ergebnis"], "zurueckgerollt")
        with open(os.path.join(self.p.konfig, "schema")) as f:
            self.assertEqual(f.read().strip(), "0")


if __name__ == "__main__":
    unittest.main()
