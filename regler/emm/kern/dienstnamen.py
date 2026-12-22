"""Namen der systemd-Dienste (`emm-…`). Nur Namen, nichts wird gestartet oder gestoppt.

Shelly: `emm-shelly-spannung` zählt auch als laufend, wenn ein HTTP-Kommunikator mit Treiber `shelly` läuft (Phase S3).

Kommunikator (`PLAN_KOMMUNIKATOR.md`): Ein Gerät, das über `emm-kommunikator@<verbindung>` abgefragt wird (das Gerät steht in
`/etc/emm/kommunikator/<verbindung>.toml`), zählt auch dann als abgefragt, wenn sein Abfrager `emm-poller@<gerät>` nicht läuft.
"""
import glob
import os
import tomllib

KOMM_ORDNER = "/etc/emm/kommunikator"

def _teile(name):
    basis, at, inst = name.partition("@")
    return basis, at + inst


def kommunikator_dienste(geraet):
    """`emm-kommunikator@<verbindung>` für jede Konfiguration, in der `geraet` als [[geraet]] steht."""
    erg = []
    for pfad in sorted(glob.glob(os.path.join(KOMM_ORDNER, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                d = tomllib.load(f)
        except (OSError, ValueError):
            continue
        if any(g.get("name") == geraet for g in d.get("geraet", [])):
            erg.append("emm-kommunikator@" + os.path.splitext(os.path.basename(pfad))[0])
    return erg


def kommunikator_dienste_http(treiber):
    """`emm-kommunikator@<verbindung>` für jede HTTP-RPC-Konfiguration (ein Dienst für viele Geräte) mit diesem Herstellertreiber, zum Beispiel `shelly`."""
    erg = []
    for pfad in sorted(glob.glob(os.path.join(KOMM_ORDNER, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                d = tomllib.load(f)
        except (OSError, ValueError):
            continue
        if d.get("transport") == "http-rpc" and d.get("treiber") == treiber:
            erg.append("emm-kommunikator@" + os.path.splitext(os.path.basename(pfad))[0])
    return erg


def varianten(name):
    """Alle Namen, unter denen der Dienst laufen kann: der Name selbst, bei `emm-poller@<gerät>` auch der Kommunikator des Geräts."""
    erg = [name]
    basis, rest = _teile(name)
    if basis == "emm-poller" and rest.startswith("@"):
        erg += [k for k in kommunikator_dienste(rest[1:]) if k not in erg]
    if basis == "emm-shelly-spannung":                        # S3: der HTTP-Kommunikator ersetzt die Einzelaufzeichnung
        erg += [k for k in kommunikator_dienste_http("shelly") if k not in erg]
    return erg


def aktiv(name, aktiv_fn):
    """Läuft der Dienst unter einem seiner Namen? `aktiv_fn(name)` liefert True, False oder None (unbekannt). True, wenn einer läuft; sonst False, wenn
    mindestens ein Name sicher nicht läuft; sonst None."""
    erg = [aktiv_fn(v) for v in varianten(name)]
    if any(e is True for e in erg):
        return True
    return False if any(e is False for e in erg) else None


def laufender_name(name, aktiv_fn):
    """Der Name, unter dem der Dienst gerade läuft, sonst der Name selbst (für Anzeigen)."""
    for v in varianten(name):
        if aktiv_fn(v) is True:
            return v
    return varianten(name)[0]
