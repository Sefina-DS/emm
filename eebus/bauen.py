#!/usr/bin/env python3
"""Baut den EEBUS-Dienst für die Rechnerarten des Releases und sammelt die Lizenztexte der benutzten Bausteine.

Aufruf:   python bauen.py --ziel ORDNER          (im Release: <Export>/regler/emm/bin)
Go: Umgebungsvariable EMM_GO, sonst ~/emm-werkzeug/go/bin/go, sonst `go` im Suchpfad. Der Bau ist reproduzierbar (ohne Pfade und Zeitstempel).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

HIER = os.path.dirname(os.path.abspath(__file__))
ARTEN = ("arm64", "amd64")


def go_umgebung():
    heim = os.path.join(os.path.expanduser("~"), "emm-werkzeug")
    env = dict(os.environ, CGO_ENABLED="0", GOTOOLCHAIN="local", GOFLAGS="-modcacherw")
    go = os.environ.get("EMM_GO")
    if not go:
        eigen = os.path.join(heim, "go", "bin", "go.exe" if os.name == "nt" else "go")
        if os.path.isfile(eigen):
            go = eigen
            env.update(GOROOT=os.path.join(heim, "go"), GOPATH=os.path.join(heim, "gopath"), GOMODCACHE=os.path.join(heim, "gopath", "pkg", "mod"))
        else:
            go = shutil.which("go")
    if not go:
        raise SystemExit("Go nicht gefunden (EMM_GO setzen): ohne Go fehlt im Release der EEBUS-Dienst")
    return go, env


def lizenzen(go, env):
    r = subprocess.run([go, "list", "-deps", "-f", "{{with .Module}}{{.Path}}\t{{.Version}}\t{{.Dir}}{{end}}", "."], cwd=HIER, env=env, capture_output=True, text=True, check=True)
    module = sorted({tuple(z.split("\t")) for z in r.stdout.splitlines() if z.count("\t") == 2 and not z.startswith("emm-eebus\t")})
    wurzel = subprocess.run([go, "env", "GOROOT"], env=env, capture_output=True, text=True, check=True).stdout.strip()
    module.append(("Go (Laufzeit und Standardbibliothek)", "", wurzel))
    teile = ["Lizenzen der Bausteine, die im EEBUS-Dienst enthalten sind.\n"]
    for pfad, version, ordner in module:
        texte = [n for n in sorted(os.listdir(ordner)) if n.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE"))]
        if not texte:
            raise SystemExit("Keine Lizenzdatei bei %s: vor einer Weitergabe klären" % pfad)
        for n in texte:
            with open(os.path.join(ordner, n), encoding="utf-8", errors="replace") as f:
                teile.append("\n%s\n%s %s (%s)\n%s\n\n%s\n" % ("=" * 80, pfad, version, n, "=" * 80, f.read().strip()))
    return "".join(teile)


def baue(ziel, arten=ARTEN):
    go, env = go_umgebung()
    os.makedirs(ziel, exist_ok=True)
    erg = []
    for art in arten:
        datei = os.path.join(os.path.abspath(ziel), "emm-eebus-" + art)
        subprocess.run([go, "build", "-trimpath", "-buildvcs=false", "-ldflags", "-s -w -buildid=", "-o", datei, "."], cwd=HIER,
                       env=dict(env, GOOS="linux", GOARCH=art), check=True)
        with open(datei, "rb") as f:
            inhalt = f.read().lower()
        nutzer = os.path.basename(os.path.expanduser("~")).lower().encode()
        if len(nutzer) > 3 and nutzer in inhalt:
            raise SystemExit("Im Programm %s steht der Benutzername des Baurechners" % art)
        erg.append(datei)
    with open(os.path.join(ziel, "LIZENZEN-EEBUS.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write(lizenzen(go, env))
    return erg


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ziel", required=True)
    for d in baue(ap.parse_args().ziel):
        print("%s  %d Byte" % (d, os.path.getsize(d)))
    sys.exit(0)
