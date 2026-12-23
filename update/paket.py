#!/usr/bin/env python3
"""Baut das Release-Archiv `emm-<version>.tar.gz` aus dem **Exportordner** (Release-Plan R1.2). Nur Standardbibliothek.

Aufruf:   python paket.py --export ORDNER [--ziel ORDNER]
Der Exportordner stammt aus `werkzeuge/export/export_repo.py` (Prüfsuche und Tests schon bestanden); gepackt wird nie der Projektordner.
Inhalt: alle Dateien des Exportordners unter `emm-<version>/`, dazu `MANIFEST` (Zeilen `sha256  größe  pfad`). Das Archiv ist reproduzierbar
(sortierte Reihenfolge, feste Zeit, Eigentümer root); die Prüfsumme steht in `emm-<version>.tar.gz.sha256`.
"""
import argparse
import gzip
import hashlib
import io
import os
import re
import sys
import tarfile

MUSTER = re.compile(r"^(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:-(dev|beta\.\d{1,4}))?$")
VERSION_PFAD = os.path.join("regler", "emm", "VERSION")
AUS = {"__pycache__", ".git"}
AUS_NAMEN = {".emm-export", "MANIFEST"}
FESTE_ZEIT = 0


def version_aus(export):
    with open(os.path.join(export, VERSION_PFAD), encoding="utf-8") as f:
        v = f.read().strip()
    if not MUSTER.match(v):
        raise SystemExit("Ungültige Version in %s: %r" % (VERSION_PFAD, v))
    return v


def dateien(export):
    erg = []
    for wurzel, ordner, namen in os.walk(export):
        ordner[:] = sorted(d for d in ordner if d not in AUS)
        for n in sorted(namen):
            if n in AUS_NAMEN or n.endswith((".pyc", ".pyo")):
                continue
            pfad = os.path.join(wurzel, n)
            if os.path.islink(pfad):
                raise SystemExit("Symbolischer Verweis im Export nicht erlaubt: %s" % pfad)
            erg.append((os.path.relpath(pfad, export).replace(os.sep, "/"), pfad))
    return sorted(erg)


def sha256(pfad):
    h = hashlib.sha256()
    with open(pfad, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def manifest_text(liste):
    return "".join("%s  %d  %s\n" % (sha256(p), os.path.getsize(p), rel) for rel, p in liste)


def baue(export, ziel):
    v = version_aus(export)
    liste = dateien(export)
    if not liste:
        raise SystemExit("Der Exportordner ist leer")
    os.makedirs(ziel, exist_ok=True)
    wurzel = "emm-%s" % v
    archiv = os.path.join(ziel, wurzel + ".tar.gz")
    manifest = manifest_text(liste).encode("utf-8")
    roh = io.BytesIO()
    with tarfile.open(fileobj=roh, mode="w", format=tarfile.PAX_FORMAT) as t:
        def eintrag(name, daten=None, pfad=None):
            ti = tarfile.TarInfo(wurzel + "/" + name)
            ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname, ti.mode = FESTE_ZEIT, 0, 0, "root", "root", 0o644
            if pfad is not None and os.access(pfad, os.X_OK) and not sys.platform.startswith("win"):
                ti.mode = 0o755
            if name.endswith(".sh") or name.endswith("emm_update.py") or name.startswith("regler/emm/bin/emm-"):
                ti.mode = 0o755
            if daten is None:
                ti.size = os.path.getsize(pfad)
                with open(pfad, "rb") as f:
                    t.addfile(ti, f)
            else:
                ti.size = len(daten)
                t.addfile(ti, io.BytesIO(daten))
        eintrag("MANIFEST", daten=manifest)
        for rel, pfad in liste:
            eintrag(rel, pfad=pfad)
    with open(archiv, "wb") as roh_datei:
        with gzip.GzipFile(filename="", mode="wb", fileobj=roh_datei, mtime=FESTE_ZEIT) as z:
            z.write(roh.getvalue())
    summe = sha256(archiv)
    with open(archiv + ".sha256", "w", encoding="utf-8") as f:
        f.write("%s  %s\n" % (summe, os.path.basename(archiv)))
    return archiv, summe, v, len(liste)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--export", required=True, help="Exportordner (Ausgabe von export_repo.py)")
    ap.add_argument("--ziel", default=os.path.join(os.path.expanduser("~"), "emm-releases"))
    a = ap.parse_args(argv)
    archiv, summe, v, n = baue(os.path.abspath(a.export), os.path.abspath(a.ziel))
    print("Version %s: %d Dateien -> %s\nSHA-256 %s" % (v, n, archiv, summe))
    return 0


if __name__ == "__main__":
    sys.exit(main())
