#!/usr/bin/env python3
"""Holt die Daten vom Pi (/mnt/emmdata/data) in den OneDrive-Ordner. Läuft auf dem PC (täglich per Windows-Aufgabe).

Regeln:
- Nur LESEN auf dem Pi (find und tar), der Pi wird nicht verändert.
- Nur neue oder geänderte Dateien (Größe oder Zeit weicht ab) werden geholt; ist der PC einen Tag aus, wird nachgeholt.
- In der Sicherung wird NIE etwas gelöscht oder umbenannt, auch wenn der Pi Dateien aufräumt. Eine geänderte Datei wird erst als Kopie mit Zeitstempel
  in `_alt/` aufgehoben, wenn die neue Fassung KLEINER ist als die gesicherte (sonst wäre Inhalt verloren gegangen); wachsende Dateien werden überschrieben.
- Die heute noch offenen Tagesdateien der Abfrager (`poll/*_<heute>.jsonl`) werden übersprungen (erst am Folgetag, damit OneDrive keine halb
  geschriebene Datei ständig neu hochlädt). Alles andere wird immer übernommen.
- `var-log` (Systemprotokolle) gehört nicht dazu.
Aufruf: python pi_sicherung.py [--trocken] [--ziel ORDNER] [--host solax-pi]
"""
import argparse, datetime, os, shutil, subprocess, sys, tarfile, tempfile

QUELLE = "/mnt/emmdata/data"
STICK_ROH = "/mnt/emmstick/roh"          # Rohwerte auf dem Daten-Stick; landen in der Sicherung unter poll/
ZIEL_STANDARD = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "sicherung_pi"))   # relativ zum Skript: gilt auf jedem Rechner und nach dem Umbenennen des Projektordners
SSH = r"C:\Windows\System32\OpenSSH\ssh.exe"
if not os.path.exists(SSH):
    SSH = "ssh"


def ssh(host, befehl, **kw):
    return subprocess.run([SSH, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, befehl], **kw)


def holen_von(host, ordner, namen, tmp, unter=""):
    """Die Dateien `namen` (relativ zu `ordner` auf dem Pi) nach `tmp/unter` entpacken. Gibt die Fehlerausgabe zurück ("" = in Ordnung)."""
    p = subprocess.Popen([SSH, "-o", "BatchMode=yes", host, "tar -C %s -cf - -T -" % ordner], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.stdin.write(("\n".join(namen) + "\n").encode("utf-8"))
    p.stdin.close()
    ziel = os.path.join(tmp, unter)
    try:
        with tarfile.open(fileobj=p.stdout, mode="r|") as t:
            t.extractall(ziel, filter="tar") if sys.version_info >= (3, 12) else t.extractall(ziel)
    except Exception:
        p.kill()
        raise
    fehler = p.stderr.read().decode("utf-8", "replace").strip()
    return fehler if p.wait() != 0 else ""


def entfernte_liste(host, vom_stick):
    # `zugaenge` (Gerätepasswörter, Ordner 700) gehört in keine Sicherung (siehe emm/kern/zugaenge.py): nicht betreten, sonst scheitert der ganze Lauf.
    r = ssh(host, "find %s -path %s/zugaenge -prune -o -type f -printf '%%P\t%%s\t%%T@\n'" % (QUELLE, QUELLE), capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError("Dateiliste vom Pi nicht lesbar: %s" % r.stderr.strip()[:300])
    out = {}
    for z in r.stdout.splitlines():
        p = z.split("\t")
        if len(p) == 3:
            out[p[0]] = (int(p[1]), float(p[2]))
    r = ssh(host, "if [ -d %s ]; then find %s -maxdepth 1 -type f -printf '%%f\t%%s\t%%T@\\n'; fi" % (STICK_ROH, STICK_ROH), capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError("Dateiliste vom Daten-Stick nicht lesbar: %s" % r.stderr.strip()[:300])
    for z in r.stdout.splitlines():
        p = z.split("\t")
        if len(p) == 3:
            out["poll/" + p[0]] = (int(p[1]), float(p[2]))
            vom_stick.add("poll/" + p[0])
    return out


def noetig(name, groesse, mtime, ziel, heute):
    """(holen, aufheben) für eine Datei."""
    teile = name.split("/")
    if teile[0] == "poll" and name.endswith(".jsonl") and "_%s." % heute in teile[-1]:
        return False, False                    # heute noch offen
    lokal = os.path.join(ziel, *teile)
    if not os.path.exists(lokal):
        return True, False
    ls = os.stat(lokal)
    if ls.st_size == groesse and abs(ls.st_mtime - mtime) < 2:
        return False, False
    return True, groesse < ls.st_size


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="solax-pi")
    ap.add_argument("--ziel", default=ZIEL_STANDARD)
    ap.add_argument("--trocken", action="store_true")
    a = ap.parse_args()
    heute = datetime.date.today().isoformat()
    os.makedirs(a.ziel, exist_ok=True)
    logpfad = os.path.join(a.ziel, "_sicherung.log")

    def log(t):
        z = "%s %s" % (datetime.datetime.now().strftime("%F %T"), t)
        print(z)
        if not a.trocken:
            with open(logpfad, "a", encoding="utf-8") as f:
                f.write(z + "\n")

    vom_stick = set()
    try:
        fern = entfernte_liste(a.host, vom_stick)
    except Exception as e:
        log("FEHLER: %s" % e)
        return 1
    holen, aufheben = [], []
    for name, (g, m) in sorted(fern.items()):
        h, auf = noetig(name, g, m, a.ziel, heute)
        if h:
            holen.append(name)
            if auf:
                aufheben.append(name)
    mb = sum(fern[n][0] for n in holen) / 1e6
    log("Pi: %d Dateien, zu holen: %d (%.1f MB), davon zu verkleinerte (alte Fassung wird aufgehoben): %d%s" % (len(fern), len(holen), mb, len(aufheben), " [TROCKENLAUF]" if a.trocken else ""))
    if a.trocken or not holen:
        return 0
    with tempfile.TemporaryDirectory(dir=a.ziel, prefix="_laden_") as tmp:
        fehler = ""
        try:
            for ordner, namen, unter in ((QUELLE, [n for n in holen if n not in vom_stick], ""),
                                         (STICK_ROH, [n[len("poll/"):] for n in holen if n in vom_stick], "poll")):
                if namen:
                    fehler = holen_von(a.host, ordner, namen, tmp, unter) or fehler
        except Exception as e:
            log("FEHLER beim Übertragen: %s" % e)
            return 1
        if fehler:
            log("FEHLER: tar auf dem Pi meldet %s (Dateien, die gerade verschwanden, werden beim nächsten Lauf neu bewertet)" % fehler[:300])
        ok = 0
        for name in holen:
            quelle = os.path.join(tmp, *name.split("/"))
            if not os.path.exists(quelle):
                continue
            g, m = fern[name]
            if os.path.getsize(quelle) < g:        # Datei wuchs währenddessen oder wurde abgeschnitten: nächster Lauf
                pass
            lokal = os.path.join(a.ziel, *name.split("/"))
            os.makedirs(os.path.dirname(lokal), exist_ok=True)
            if name in aufheben and os.path.exists(lokal):
                alt = os.path.join(a.ziel, "_alt", datetime.datetime.now().strftime("%Y%m%d_%H%M%S"), *name.split("/"))
                os.makedirs(os.path.dirname(alt), exist_ok=True)
                shutil.move(lokal, alt)
            shutil.move(quelle, lokal)
            os.utime(lokal, (m, m))
            ok += 1
        log("Übernommen: %d von %d Dateien." % (ok, len(holen)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
