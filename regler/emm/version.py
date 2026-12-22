"""Versionsstand des Pakets (Release-Plan R1.1): Datei `emm/VERSION`, Zerlegen, Vergleichen, Kanal.

Schema: `MAJOR.MINOR.PATCH` (Stable), `MAJOR.MINOR.PATCH-beta.N` (Beta), `MAJOR.MINOR.PATCH-dev` (Entwicklungsstand, nie ein Release).
Vorrang bei gleicher Zahl: dev < beta.1 < beta.2 < Stable.
"""
import os
import re

DATEI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")
MUSTER = re.compile(r"^(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:-(dev|beta\.(\d{1,4})))?$")


def lese(datei=None):
    """Versionstext aus der Datei; ohne lesbare Datei `0.0.0-dev` (nie ein Fehler: die Anzeige darf nichts verhindern)."""
    try:
        with open(datei or DATEI, encoding="utf-8") as f:
            v = f.read().strip()
    except OSError:
        return "0.0.0-dev"
    return v if MUSTER.match(v) else "0.0.0-dev"


def zerlege(v):
    """`(major, minor, patch, rang, nummer)`; rang 0 = dev, 1 = beta, 2 = stable. `ValueError` bei ungültigem Text."""
    m = MUSTER.match(str(v).strip())
    if not m:
        raise ValueError("ungültige Version: %r" % (v,))
    zusatz = m.group(4)
    rang, nr = (2, 0) if zusatz is None else (0, 0) if zusatz == "dev" else (1, int(m.group(5)))
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), rang, nr


def ist_neuer(kandidat, aktuell):
    """True, wenn `kandidat` nach dem Schema eine höhere Version als `aktuell` ist."""
    return zerlege(kandidat) > zerlege(aktuell)


def kanal(v):
    """`stable`, `beta` oder `dev`."""
    return ("dev", "beta", "stable")[zerlege(v)[3]]


def kanal_erlaubt(v, kanal_gewaehlt):
    """Darf eine Instanz mit dem gewählten Kanal (`stable` oder `beta`) die Version `v` einspielen? Beta-Instanzen nehmen Beta und Stable, Stable-Instanzen nur Stable, dev nie."""
    k = kanal(v)
    if k == "dev":
        return False
    return k == "stable" or kanal_gewaehlt == "beta"


def main(argv=None):
    v = lese()
    print("%s (Kanal %s)" % (v, kanal(v)))
    return 0
