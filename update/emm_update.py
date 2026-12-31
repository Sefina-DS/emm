#!/usr/bin/env python3
"""emm-update: spielt ein Release-Archiv ein (Release-Plan R1.3). Läuft als root auf dem Zielsystem, nur Standardbibliothek.

Aufruf:
    emm_update.py einspielen ARCHIV [--sha256 SUMME] [--erzwingen] [--ohne-tests] [--trocken]
    emm_update.py zurueckrollen [STAND]       (Standard: der letzte gesicherte Stand)
    emm_update.py stand                       (zeigt Version und gesicherte Stände)

Ablauf von `einspielen`:
  1. Archiv entpacken (nur normale Dateien, keine Pfade nach außen), `MANIFEST` prüfen (Prüfsumme und Größe jeder Datei, keine fremden Dateien).
  2. Vorprüfung: Version gültig und neuer (sonst `--erzwingen`), `compileall`, Architektur- und Versionstest aus dem Paket.
  3. Zustand merken (welche `emm-*`-Dienste aktiviert und aktiv sind) und den alten Stand sichern (`/opt/emm-releases/<Zeit>-<alte Version>`, höchstens drei).
  4. Tausch: nur Dateien, die sich unterscheiden; der Code (`/opt/emm/emm`) atomar über Umbenennen. Units nur, wenn sie nicht lokal geändert wurden.
  5. Konfigurationsmigration (nummerierte, wiederholbare Schritte aus `emm/migration/`, Stand in `/etc/emm/schema`).
  6. Neustart nur der Dienste, die vorher aktiv waren und deren Code oder Unit sich geändert hat, einzeln, mit Prüfung nach jedem. Neue Dienste bleiben aus.
  7. Nachprüfung (Dienste aktiv, nichts neu fehlgeschlagen, Kommunikator-Status frisch und mit der neuen Version, Daten frisch, Oberfläche antwortet);
     bei Fehler: **automatischer Rückweg** auf den gesicherten Stand.
Konfiguration und Daten werden nie angefasst (außer durch Migrationsschritte, die ihre Datei vorher als `.vor-<nr>` sichern).
"""
import argparse
import compileall
import glob
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request

MUSTER = re.compile(r"^(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:-(dev|beta\.(\d{1,4})))?$")
MAX_STAENDE = 3
DIENST_MUSTER = re.compile(r"^(emm-[a-z0-9@._-]+|energy-watchdog)\.(service|timer)$")


# --- Version (eigene Kopie, damit das Werkzeug ohne das Paket läuft) ----------------------------------------------------------------

def zerlege(v):
    m = MUSTER.match(str(v).strip())
    if not m:
        raise ValueError("ungültige Version: %r" % (v,))
    z = m.group(4)
    rang, nr = (2, 0) if z is None else (0, 0) if z == "dev" else (1, int(m.group(5)))
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), rang, nr


def lese_version(datei):
    try:
        with open(datei, encoding="utf-8") as f:
            v = f.read().strip()
        zerlege(v)
        return v
    except (OSError, ValueError):
        return "0.0.0-dev"


# --- Pfade und Systemzugriff (austauschbar für Tests) ---------------------------------------------------------------------------------

class Pfade:
    def __init__(self, wurzel=""):
        w = wurzel
        self.opt = w + "/opt/emm"
        self.releases = w + "/opt/emm-releases"
        self.units = w + "/etc/systemd/system"
        self.konfig = w + "/etc/emm"
        self.lauf = w + "/run/emm/kommunikator"
        self.zustand = w + "/var/lib/emm-update"
        self.daten = w + "/mnt/emmdata/data"
        self.poller = w + "/opt/emm-poller"
        self.sicherung = w + "/opt/emm-sicherung"
        self.logpflege = w + "/opt/emm-log-pflege"
        self.watchdog = w + "/opt/energy-watchdog"
        self.update = w + "/opt/emm-update"
        self.gui_port = 80
        self.repo = None                                  # GitHub-Repository `besitzer/name` für den Abruf, sonst nur der Ordner `bereit`
        self.api = "https://api.github.com"
        self.token_datei = w + "/etc/emm/zugang_github.json"
        self.lade_einstellungen()

    def lade_einstellungen(self):
        """Optional `<konfig>/update.toml` mit `daten` (Datenordner), `gui_port`, `repo` (GitHub) und `api`; Vorgaben gelten für den Pi mit `/mnt/emmdata/data`."""
        try:
            import tomllib
            with open(self.konfig + "/update.toml", "rb") as f:
                d = tomllib.load(f)
        except (OSError, ValueError):
            return
        if isinstance(d.get("daten"), str) and d["daten"].startswith("/"):
            self.daten = d["daten"]
        if isinstance(d.get("repo"), str) and re.match(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$", d["repo"]):
            self.repo = d["repo"]
        if isinstance(d.get("api"), str) and d["api"].startswith(("https://", "http://127.0.0.1", "http://localhost")):
            self.api = d["api"]
        if isinstance(d.get("gui_port"), int) and not isinstance(d["gui_port"], bool) and 1 <= d["gui_port"] <= 65535:
            self.gui_port = d["gui_port"]

    # Paketordner -> Zielordner (nur geänderte Dateien werden ersetzt, nichts wird gelöscht)
    def ziele(self):
        return [("geraeteschicht/profile", self.poller + "/profile"), ("poller", self.poller), ("sicherung", self.sicherung),
                ("logpflege", self.logpflege), ("watchdog", self.watchdog), ("update", self.update)]


class Systemctl:
    def _lauf(self, *a, check=False):
        return subprocess.run(["systemctl"] + list(a), capture_output=True, text=True, check=check)

    def dienste(self):
        """Alle `emm-*`-Dienste und `energy-watchdog` (Dienste und Timer), die aktiviert oder aktiv sind."""
        namen = set()
        for befehl in (("list-unit-files", "--no-legend", "--type=service,timer"), ("list-units", "--all", "--no-legend", "--type=service,timer")):
            for zeile in self._lauf(*befehl).stdout.splitlines():
                n = zeile.split()[0] if zeile.split() else ""
                if DIENST_MUSTER.match(n) and "@." not in n:
                    namen.add(n)
        return sorted(namen)

    def ist_aktiv(self, n):
        return self._lauf("is-active", n).stdout.strip() == "active"

    def ist_aktiviert(self, n):
        return self._lauf("is-enabled", n).stdout.strip() == "enabled"

    def neustart(self, n):
        self._lauf("restart", n, check=True)

    def daemon_reload(self):
        self._lauf("daemon-reload", check=True)

    def fehlgeschlagen(self):
        return sorted(z.split()[0].lstrip("●* ") for z in self._lauf("--failed", "--no-legend", "--plain").stdout.splitlines() if z.split())


class UpdateFehler(Exception):
    pass


# --- Hilfen --------------------------------------------------------------------------------------------------------------------------------

def sha256(pfad):
    h = hashlib.sha256()
    with open(pfad, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def kopiere(quelle, ziel):
    os.makedirs(os.path.dirname(ziel), exist_ok=True)
    tmp = ziel + ".emm-neu"
    shutil.copy2(quelle, tmp)
    os.replace(tmp, ziel)


def dateiliste(ordner):
    erg = []
    for w, ds, fs in os.walk(ordner):
        ds[:] = [d for d in ds if d != "__pycache__"]
        for f in fs:
            if not f.endswith((".pyc", ".emm-neu")):
                erg.append(os.path.relpath(os.path.join(w, f), ordner).replace(os.sep, "/"))
    return sorted(erg)


def jetzt_text(t=None):
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(t or time.time()))


# --- Archiv ---------------------------------------------------------------------------------------------------------------------------------

def entpacke(archiv, ziel, erwartete_summe=None):
    """Entpackt nach `ziel` und prüft das MANIFEST. Gibt `(paketordner, version)` zurück."""
    if erwartete_summe and sha256(archiv).lower() != erwartete_summe.strip().lower():
        raise UpdateFehler("Prüfsumme des Archivs stimmt nicht")
    os.makedirs(ziel, exist_ok=True)
    wurzel = None
    with tarfile.open(archiv, "r:gz") as t:
        for m in t.getmembers():
            n = m.name
            teile = n.split("/")
            if n.startswith("/") or ".." in teile or "\\" in n:
                raise UpdateFehler("Unzulässiger Pfad im Archiv: %r" % n)
            if not (m.isfile() or m.isdir()):
                raise UpdateFehler("Unzulässiger Eintrag im Archiv (kein normaler Ordner oder normale Datei): %r" % n)
            w = teile[0]
            if wurzel is None:
                wurzel = w
            elif w != wurzel:
                raise UpdateFehler("Das Archiv hat mehr als einen obersten Ordner")
            ziel_pfad = os.path.join(ziel, *teile)
            if m.isdir():
                os.makedirs(ziel_pfad, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(ziel_pfad), exist_ok=True)
            with t.extractfile(m) as q, open(ziel_pfad, "wb") as z:
                shutil.copyfileobj(q, z)
            os.chmod(ziel_pfad, 0o755 if m.mode & 0o111 else 0o644)
    if not wurzel or not re.match(r"^emm-.+$", wurzel):
        raise UpdateFehler("Archiv hat nicht die Form emm-<version>/")
    paket = os.path.join(ziel, wurzel)
    pruefe_manifest(paket)
    v = lese_version(os.path.join(paket, "regler", "emm", "VERSION"))
    if v == "0.0.0-dev" and not os.path.exists(os.path.join(paket, "regler", "emm", "VERSION")):
        raise UpdateFehler("Im Paket fehlt regler/emm/VERSION")
    if wurzel != "emm-" + v:
        raise UpdateFehler("Ordnername %s und Version %s passen nicht zusammen" % (wurzel, v))
    return paket, v


def pruefe_manifest(paket):
    mf = os.path.join(paket, "MANIFEST")
    if not os.path.exists(mf):
        raise UpdateFehler("MANIFEST fehlt im Archiv")
    erwartet = {}
    with open(mf, encoding="utf-8") as f:
        for zeile in f:
            if not zeile.strip():
                continue
            try:
                summe, groesse, rel = zeile.rstrip("\n").split("  ", 2)
                erwartet[rel] = (summe, int(groesse))
            except ValueError:
                raise UpdateFehler("MANIFEST unlesbar: %r" % zeile)
    vorhanden = set(dateiliste(paket)) - {"MANIFEST"}
    if vorhanden != set(erwartet):
        fehlt, fremd = sorted(set(erwartet) - vorhanden), sorted(vorhanden - set(erwartet))
        raise UpdateFehler("MANIFEST und Dateien passen nicht zusammen (fehlt: %s, fremd: %s)" % (fehlt[:3], fremd[:3]))
    for rel, (summe, groesse) in erwartet.items():
        p = os.path.join(paket, rel)
        if os.path.getsize(p) != groesse or sha256(p) != summe:
            raise UpdateFehler("Prüfsumme stimmt nicht: %s" % rel)


def vorpruefung(paket, mit_tests=True, python=sys.executable):
    """compileall und die Schnelltests des Pakets (Architektur, Version). Gibt eine Liste von Meldungen zurück; wirft `UpdateFehler`."""
    quelle = os.path.join(paket, "regler")
    if not compileall.compile_dir(os.path.join(quelle, "emm"), quiet=1, force=True):
        raise UpdateFehler("Der neue Code lässt sich nicht übersetzen")
    meld = ["Code übersetzt"]
    if mit_tests and os.path.isdir(os.path.join(quelle, "tests")):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run([python, "-m", "unittest", "tests.test_architektur", "tests.test_version"], cwd=quelle, capture_output=True, text=True, env=env)
        if r.returncode != 0:
            raise UpdateFehler("Schnelltests des Pakets schlagen fehl:\n" + (r.stderr or r.stdout)[-800:])
        meld.append("Schnelltests bestanden")
    return meld


# --- Zustand, Sicherung, Rückweg ----------------------------------------------------------------------------------------------------

def schreibe_json(pfad, d):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, pfad)


def lese_json(pfad, vorgabe):
    try:
        with open(pfad, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return vorgabe


def sichere_stand(p, alte_version, jetzt=None):
    """Sichert Code, Zielordner und Units; gibt den Sicherungsordner zurück. Es bleiben höchstens `MAX_STAENDE`."""
    ziel = os.path.join(p.releases, "%s-%s" % (jetzt_text(jetzt), alte_version))              # Zeit zuerst: die Namen sortieren sich zeitlich
    n = 1
    basis = ziel
    while os.path.exists(ziel):                                                   # zwei Stände in derselben Sekunde (zum Beispiel nach einem Rückweg)
        n += 1
        ziel = "%s-%d" % (basis, n)
    os.makedirs(ziel)
    if os.path.isdir(os.path.join(p.opt, "emm")):
        shutil.copytree(os.path.join(p.opt, "emm"), os.path.join(ziel, "emm"), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for n, (_, z) in enumerate(p.ziele()):
        if os.path.isdir(z):
            shutil.copytree(z, os.path.join(ziel, "ziel%d" % n), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"), dirs_exist_ok=True)
    if os.path.isdir(p.units):
        os.makedirs(os.path.join(ziel, "units"), exist_ok=True)
        for f in glob.glob(os.path.join(p.units, "emm-*")) + glob.glob(os.path.join(p.units, "energy-watchdog*")):
            if os.path.isfile(f):
                shutil.copy2(f, os.path.join(ziel, "units", os.path.basename(f)))
    if os.path.exists(os.path.join(p.konfig, "schema")):
        shutil.copy2(os.path.join(p.konfig, "schema"), os.path.join(ziel, "schema"))
    alt = sorted(d for d in glob.glob(os.path.join(p.releases, "*")) if os.path.isdir(d))
    for d in alt[:-MAX_STAENDE]:
        shutil.rmtree(d, ignore_errors=True)
    return ziel


def stelle_wieder_her(p, stand, geaendert):
    """Spielt einen gesicherten Stand zurück. `geaendert`: Liste der Zieldateien, die das Update angelegt oder ersetzt hat (neu angelegte werden entfernt)."""
    alt_code = os.path.join(stand, "emm")
    if os.path.isdir(alt_code):
        tmp = os.path.join(p.opt, "emm.zurueck")
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(alt_code, tmp)
        if os.path.isdir(os.path.join(p.opt, "emm")):
            shutil.rmtree(os.path.join(p.opt, "emm.defekt"), ignore_errors=True)
            os.replace(os.path.join(p.opt, "emm"), os.path.join(p.opt, "emm.defekt"))
        os.replace(tmp, os.path.join(p.opt, "emm"))
        shutil.rmtree(os.path.join(p.opt, "emm.defekt"), ignore_errors=True)
    for n, (_, z) in enumerate(p.ziele()):
        q = os.path.join(stand, "ziel%d" % n)
        if os.path.isdir(q):
            for rel in dateiliste(q):
                kopiere(os.path.join(q, rel), os.path.join(z, rel))
    sicher_units = os.path.join(stand, "units")
    vorhanden_vorher = set(os.listdir(sicher_units)) if os.path.isdir(sicher_units) else set()
    for f in (geaendert or []):
        if f.startswith(p.units + "/") and os.path.basename(f) not in vorhanden_vorher and os.path.exists(f):
            os.remove(f)                                                # vom Update neu angelegte Unit entfernen
    for f in vorhanden_vorher:
        kopiere(os.path.join(sicher_units, f), os.path.join(p.units, f))
    s = os.path.join(stand, "schema")
    if os.path.exists(s):
        kopiere(s, os.path.join(p.konfig, "schema"))
    elif os.path.exists(os.path.join(p.konfig, "schema")):
        os.remove(os.path.join(p.konfig, "schema"))                      # vorher gab es keine Marke (Stand 0): Migrationen laufen beim nächsten Versuch wieder


# --- Units und Migration -------------------------------------------------------------------------------------------------------------------

def paket_units(paket):
    erg = {}
    for ordner in ("kommunikator", os.path.join("regler", "systemd"), "poller", "sicherung", "watchdog", "logpflege", "update"):
        for f in glob.glob(os.path.join(paket, ordner, "*.service")) + glob.glob(os.path.join(paket, ordner, "*.timer")):
            n = os.path.basename(f)
            if DIENST_MUSTER.match(n):
                erg[n] = f
    return erg


def installiere_units(p, paket, erzwingen=False):
    """Kopiert Units aus dem Paket. Eine lokal veränderte Unit wird nicht überschrieben (Warnung). Gibt `(geaendert, warnungen)` zurück."""
    stand_datei = os.path.join(p.zustand, "units.json")
    bekannt = lese_json(stand_datei, {})
    geaendert, warn = [], []
    for n, quelle in sorted(paket_units(paket).items()):
        ziel = os.path.join(p.units, n)
        neu = sha256(quelle)
        if os.path.exists(ziel):
            jetzt = sha256(ziel)
            if jetzt == neu:
                bekannt[n] = neu
                continue
            letzter = bekannt.get(n)
            if not erzwingen and jetzt != letzter:
                warn.append("Unit %s wurde auf diesem System geändert und nicht überschrieben (neue Fassung liegt im Paket)" % n)
                continue
        kopiere(quelle, ziel)
        bekannt[n] = neu
        geaendert.append(ziel)
    schreibe_json(stand_datei, bekannt)
    return geaendert, warn


def migriere(p, paket, protokoll):
    """Führt Migrationsschritte `emm/migration/m<nr>_*.py` mit `NR` und `schritt(konfig_ordner, daten_ordner)` aus, die noch nicht gelaufen sind."""
    schema_datei = os.path.join(p.konfig, "schema")
    try:
        with open(schema_datei) as f:
            stand = int(f.read().strip() or 0)
    except (OSError, ValueError):
        stand = 0
    regler = os.path.join(paket, "regler")
    ordner = os.path.join(regler, "emm", "migration")
    # Schritte dürfen `emm` importieren, und zwar den neuen Stand aus dem Paket (bei einer Neuinstallation liegt `emm` in keinem Suchpfad).
    def emm_module():
        return [m for m in sys.modules if m == "emm" or m.startswith("emm.")]
    gemerkt = {m: sys.modules.pop(m) for m in emm_module()}             # ein schon geladener alter Stand darf nicht gelten
    sys.path.insert(0, regler)
    try:
        schritte = []
        for f in sorted(glob.glob(os.path.join(ordner, "m[0-9]*.py"))):
            spec = importlib.util.spec_from_file_location("emm_migration_" + os.path.basename(f)[:-3], f)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            schritte.append((int(mod.NR), os.path.basename(f), mod))
        for nr, name, mod in sorted(schritte, key=lambda x: x[0]):
            if nr <= stand:
                continue
            protokoll("Migration %d (%s)" % (nr, name))
            mod.schritt(p.konfig, p.daten)
            os.makedirs(p.konfig, exist_ok=True)
            with open(schema_datei, "w") as f:
                f.write("%d\n" % nr)
            stand = nr
    finally:
        sys.path.remove(regler)
        for m in emm_module():
            del sys.modules[m]
        sys.modules.update(gemerkt)
    return stand


# --- Hauptablauf ----------------------------------------------------------------------------------------------------------------------------

REIHENFOLGE = ["emm-gui", "emm-prognose", "emm-sicherung", "emm-solax-konfig-waechter", "emm-solax-dongle", "energy-watchdog"]


def sortiere_dienste(namen):
    """Auswertung zuerst, Kommunikatoren dann, Lastautomatik zuletzt (ihr Neustart schaltet Lasten kurz aus)."""
    def schluessel(n):
        b = n.rsplit(".", 1)[0]
        if b in REIHENFOLGE:
            return (0, REIHENFOLGE.index(b), b)
        if b.startswith("emm-kommunikator@"):
            return (1, 0, b)
        if b == "emm-lastautomatik":
            return (3, 0, b)
        return (2, 0, b)
    return sorted(namen, key=schluessel)


def gui_antwortet(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/version" % port, timeout=5) as r:
            return r.status == 200
    except OSError:
        return False


def daten_frisch(daten, max_alter_s=60, jetzt=None):
    """Poll-Dateien von heute, die geändert wurden: Mindestens eine muss jünger als `max_alter_s` sein."""
    t = jetzt or time.time()
    tag = time.strftime("%Y-%m-%d", time.localtime(t))
    dateien = glob.glob(os.path.join(daten, "poll", "*_%s.jsonl" % tag))
    return [os.path.basename(f) for f in dateien if t - os.path.getmtime(f) <= max_alter_s]


def nachpruefung(p, sc, neue_version, erwartet_aktiv, fehl_vorher, frisch_vorher, warte_s=30, schlaf=time.sleep, jetzt=time.time, gui=gui_antwortet):
    """Wartet bis `warte_s` auf einen bestandenen Zustand. Gibt eine Liste von Problemen zurück (leer = bestanden)."""
    ende = jetzt() + warte_s
    while True:
        probleme = []
        for n in erwartet_aktiv:
            if not sc.ist_aktiv(n):
                probleme.append("%s ist nicht aktiv" % n)
        neu_fehl = sorted(set(sc.fehlgeschlagen()) - set(fehl_vorher))
        if neu_fehl:
            probleme.append("neu fehlgeschlagen: %s" % ", ".join(neu_fehl))
        for st in sorted(glob.glob(os.path.join(p.lauf, "*", "status.json"))):
            d = lese_json(st, {})
            name = os.path.basename(os.path.dirname(st))
            if jetzt() - float(d.get("ts", 0)) > 15:
                probleme.append("Kommunikator %s: Status veraltet" % name)
            elif d.get("version") != neue_version:
                probleme.append("Kommunikator %s meldet Version %s statt %s" % (name, d.get("version"), neue_version))
        frisch = set(daten_frisch(p.daten, jetzt=jetzt()))
        fehlt = sorted(set(frisch_vorher) - frisch)
        if fehlt:
            probleme.append("Daten nicht mehr frisch: %s" % ", ".join(fehlt[:5]))
        if any(n.startswith("emm-gui") for n in erwartet_aktiv) and not gui(p.gui_port):
            probleme.append("Oberfläche antwortet nicht")
        if not probleme or jetzt() >= ende:
            return probleme
        schlaf(2)


def einspielen(archiv, p=None, sc=None, summe=None, erwartet=None, erzwingen=False, mit_tests=True, trocken=False, warte_dienst_s=3, warte_nach_s=30,
               schlaf=time.sleep, jetzt=time.time, gui=gui_antwortet, erzwinge_units=False, sperre=lambda: None, ausgabe=print):
    """Spielt das Archiv ein. Gibt ein Ergebnis `{"ergebnis": "ok"|"zurueckgerollt"|"abgelehnt"|"trocken", ...}` zurück und schreibt `status.json`."""
    p = p or Pfade()
    sc = sc or Systemctl()
    protokoll = []

    def log(text):
        protokoll.append(text)
        ausgabe(text)
    ergebnis = {"zeit": jetzt_text(jetzt()), "archiv": os.path.basename(archiv)}
    staging = os.path.join(p.zustand, "staging")
    shutil.rmtree(staging, ignore_errors=True)
    stand = None
    geaendert = []
    try:
        grund = sperre()
        if grund:
            raise UpdateFehler("Gesperrt: %s" % grund)
        paket, neue = entpacke(archiv, staging, summe)
        alt = lese_version(os.path.join(p.opt, "emm", "VERSION"))
        if erwartet and neue != erwartet:
            raise UpdateFehler("Das Archiv enthält Version %s, angekündigt war %s" % (neue, erwartet))
        ergebnis.update(von=alt, nach=neue)
        log("Archiv geprüft: Version %s (bisher %s)" % (neue, alt))
        if zerlege(neue) <= zerlege(alt) and not erzwingen:
            raise UpdateFehler("Version %s ist nicht neuer als %s (mit --erzwingen trotzdem)" % (neue, alt))
        if zerlege(neue)[3] == 0 and not erzwingen:
            raise UpdateFehler("%s ist ein Entwicklungsstand und wird nicht eingespielt" % neue)
        for m in vorpruefung(paket, mit_tests):
            log(m)
        if trocken:
            ergebnis["ergebnis"] = "trocken"
            log("Trockenlauf: bis hierher bestanden, nichts geändert")
            return ergebnis
        dienste = sc.dienste()
        vorher = {n: (sc.ist_aktiviert(n), sc.ist_aktiv(n)) for n in dienste}
        fehl_vorher = sc.fehlgeschlagen()
        frisch_vorher = daten_frisch(p.daten, jetzt=jetzt())
        stand = sichere_stand(p, alt, jetzt())
        log("Alter Stand gesichert: %s" % stand)
        # Tausch: Ziele nur bei Unterschied, Code als Ganzes
        code_neu = os.path.join(paket, "regler", "emm")
        code_alt = os.path.join(p.opt, "emm")
        code_geaendert = (not os.path.isdir(code_alt)) or any(
            (not os.path.exists(os.path.join(code_alt, r))) or sha256(os.path.join(code_alt, r)) != sha256(os.path.join(code_neu, r)) for r in dateiliste(code_neu)
        ) or (set(dateiliste(code_alt)) - set(dateiliste(code_neu)) != set() if os.path.isdir(code_alt) else True)
        if code_geaendert:
            os.makedirs(p.opt, exist_ok=True)
            tmp = os.path.join(p.opt, "emm.neu")
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.copytree(code_neu, tmp, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            shutil.rmtree(os.path.join(p.opt, "emm.alt"), ignore_errors=True)
            if os.path.isdir(code_alt):
                os.replace(code_alt, os.path.join(p.opt, "emm.alt"))
            os.replace(tmp, code_alt)
            log("Code ersetzt")
        ziel_geaendert = []
        for rel_paket, ziel in p.ziele():
            q = os.path.join(paket, rel_paket)
            if not os.path.isdir(q):
                continue
            for rel in dateiliste(q):
                if rel.endswith((".service", ".timer")) and rel_paket != "geraeteschicht/profile":
                    continue                                              # Units gehen getrennt über `installiere_units`
                z = os.path.join(ziel, rel)
                if not os.path.exists(z) or sha256(z) != sha256(os.path.join(q, rel)):
                    kopiere(os.path.join(q, rel), z)
                    ziel_geaendert.append(z)
        if ziel_geaendert:
            log("%d Hilfsdateien ersetzt" % len(ziel_geaendert))
        units_geaendert, warn = installiere_units(p, paket, erzwinge_units)
        geaendert += units_geaendert
        for w in warn:
            log("WARNUNG: " + w)
        ergebnis["warnungen"] = warn
        try:
            schema = migriere(p, paket, log)
        except Exception as e:                                        # jeder Fehler eines Schritts führt auf den Rückweg
            raise UpdateFehler("Migration fehlgeschlagen: %s: %s" % (type(e).__name__, e))
        ergebnis["schema"] = schema
        if units_geaendert:
            sc.daemon_reload()
        # Neustart
        neustart = []
        geaenderte_units = {os.path.basename(u) for u in units_geaendert}
        geaenderte_helfer = {os.path.basename(z) for z in ziel_geaendert}
        for n, (_, aktiv) in vorher.items():
            if not aktiv or not n.endswith(".service"):
                continue
            vorlage = re.sub(r"@[^.]+\.", "@.", n)                         # emm-kommunikator@x.service -> emm-kommunikator@.service
            unit_text = ""
            for kandidat in (n, vorlage):
                try:
                    with open(os.path.join(p.units, kandidat), encoding="utf-8") as f:
                        unit_text += f.read()
                except OSError:
                    pass
            nutzt_helfer = any(h in unit_text for h in geaenderte_helfer)
            if (code_geaendert and n.startswith("emm-")) or n in geaenderte_units or vorlage in geaenderte_units or nutzt_helfer:        # der Watchdog nutzt den Code von emm nicht
                neustart.append(n)
        if "emm-update.service" in neustart:
            neustart.remove("emm-update.service")                     # nicht mitten im Lauf: der Dienst beendet sich danach selbst und systemd startet ihn neu
            ergebnis["selbst_neu"] = True
        for n in sortiere_dienste(neustart):
            sc.neustart(n)
            log("Neu gestartet: %s" % n)
            schlaf(warte_dienst_s)
            if not sc.ist_aktiv(n):
                raise UpdateFehler("%s läuft nach dem Neustart nicht" % n)
        # Erwartet wird, was vorher lief und nach den Migrationen noch aktiv oder aktiviert ist: Was eine Migration bewusst abgeschaltet hat (etwa der Schatten-Timer), gilt nicht als Ausfall.
        erwartet = [n for n, (_, a) in vorher.items() if a and (sc.ist_aktiv(n) or sc.ist_aktiviert(n))]
        probleme = nachpruefung(p, sc, neue, erwartet, fehl_vorher, frisch_vorher, warte_nach_s, schlaf, jetzt, gui)
        if probleme:
            raise UpdateFehler("Nachprüfung nicht bestanden: " + "; ".join(probleme))
        ergebnis["ergebnis"] = "ok"
        log("Update auf %s bestanden" % neue)
    except UpdateFehler as e:
        ergebnis["fehler"] = str(e)
        log("FEHLER: %s" % e)
        if stand is not None:
            log("Rückweg auf %s" % os.path.basename(stand))
            try:
                stelle_wieder_her(p, stand, geaendert)
                sc.daemon_reload()
                for n in sortiere_dienste([n for n, (_, a) in vorher.items() if a and n.endswith(".service")]):
                    sc.neustart(n)
                ergebnis["ergebnis"] = "zurueckgerollt"
            except Exception as e2:                                      # der Rückweg selbst scheitert: deutlich melden
                ergebnis["ergebnis"] = "rueckweg_fehlgeschlagen"
                ergebnis["rueckweg_fehler"] = "%s: %s" % (type(e2).__name__, e2)
                log("RÜCKWEG FEHLGESCHLAGEN: %s" % ergebnis["rueckweg_fehler"])
        else:
            ergebnis["ergebnis"] = "abgelehnt"
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        ergebnis["protokoll"] = protokoll
        try:
            schreibe_json(os.path.join(p.zustand, "status.json"), ergebnis)
        except OSError:
            pass
        _auf_die_karte()
    return ergebnis


def _auf_die_karte():
    """Nach dem Tausch von Programmdateien alles durchschreiben: die Karte schreibt sonst nur alle paar Minuten."""
    getattr(os, "sync", lambda: None)()


def zurueckrollen(p=None, sc=None, stand=None, ausgabe=print, schlaf=time.sleep, warte_dienst_s=3):
    p = p or Pfade()
    sc = sc or Systemctl()
    staende = sorted(d for d in glob.glob(os.path.join(p.releases, "*")) if os.path.isdir(d))
    if not staende:
        raise UpdateFehler("Keine gesicherten Stände vorhanden")
    ziel = os.path.join(p.releases, stand) if stand else staende[-1]
    if not os.path.isdir(ziel):
        raise UpdateFehler("Stand nicht gefunden: %s" % ziel)
    aktiv = [n for n in sc.dienste() if sc.ist_aktiv(n) and n.endswith(".service")]
    stelle_wieder_her(p, ziel, [])
    sc.daemon_reload()
    for n in sortiere_dienste(aktiv):
        sc.neustart(n)
        schlaf(warte_dienst_s)
    _auf_die_karte()
    ausgabe("Zurückgerollt auf %s" % os.path.basename(ziel))
    return ziel


def main(argv=None):
    ap = argparse.ArgumentParser(description="emm-update: Release-Archiv einspielen oder zurückrollen")
    sub = ap.add_subparsers(dest="befehl", required=True)
    e = sub.add_parser("einspielen")
    e.add_argument("archiv")
    e.add_argument("--sha256", default=None)
    e.add_argument("--erzwingen", action="store_true", help="auch eine nicht neuere Version und einen Entwicklungsstand einspielen")
    e.add_argument("--ohne-tests", action="store_true")
    e.add_argument("--trocken", action="store_true", help="nur prüfen, nichts ändern")
    e.add_argument("--units-erzwingen", action="store_true", help="lokal geänderte Units überschreiben")
    e.add_argument("--daten", default=None, help="Datenordner der Instanz (sonst /etc/emm/update.toml, sonst /mnt/emmdata/data)")
    e.add_argument("--gui-port", type=int, default=None, help="Port der Oberfläche für die Nachprüfung (Vorgabe 80)")
    z = sub.add_parser("zurueckrollen")
    z.add_argument("stand", nargs="?")
    sub.add_parser("stand")
    a = ap.parse_args(argv)
    wurzel = os.environ.get("EMM_WURZEL", "")                       # nur für Tests des Installers: alle Pfade unter diesem Ordner
    if not wurzel and os.name != "nt" and os.geteuid() != 0 and a.befehl != "stand" and not (a.befehl == "einspielen" and a.trocken):
        print("Bitte als root ausführen", file=sys.stderr)
        return 1
    try:
        if a.befehl == "einspielen":
            p = Pfade(wurzel)
            if a.daten:
                p.daten = a.daten
            if a.gui_port:
                p.gui_port = a.gui_port
            r = einspielen(a.archiv, p=p, summe=a.sha256, erzwingen=a.erzwingen, mit_tests=not a.ohne_tests, trocken=a.trocken, erzwinge_units=a.units_erzwingen)
            return 0 if r["ergebnis"] in ("ok", "trocken") else 2
        if a.befehl == "zurueckrollen":
            zurueckrollen(Pfade(wurzel), stand=a.stand)
            return 0
        p = Pfade(wurzel)
        print("Version:", lese_version(os.path.join(p.opt, "emm", "VERSION")))
        for d in sorted(glob.glob(os.path.join(p.releases, "*"))):
            print("gesichert:", os.path.basename(d))
        return 0
    except UpdateFehler as ex:
        print("FEHLER:", ex, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
