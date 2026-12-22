#!/usr/bin/env python3
"""Welcher Dienst besitzt die Leitung eines Geräts? Die Schreibwerkzeuge (Uhr, Einstellungen, Hybrid-Regeln) halten ihn an, solange sie selbst senden
(nur ein Master je Leitung) und starten ihn danach wieder. Reihenfolge: Kommunikator (`emm-kommunikator@<verbindung>`, das Gerät steht in
`/etc/emm/kommunikator/<verbindung>.toml`), dann Abfrager `emm-poller@<gerät>`. Maßgeblich ist, was eingerichtet (enabled) ist.

Aufruf:  python3 dienst_name.py hybrid     (gibt den Dienstnamen aus)
"""
import glob
import os
import subprocess
import sys
import tomllib

KOMM_ORDNER = "/etc/emm/kommunikator"


def eingerichtet(name):
    r = subprocess.run(["systemctl", "is-enabled", name], capture_output=True, text=True, timeout=30)
    return r.returncode == 0


def kommunikator_verbindung(geraet, ordner=KOMM_ORDNER):
    """Name der Verbindung (Dateiname ohne `.toml`), in der `geraet` steht, sonst None."""
    for pfad in sorted(glob.glob(os.path.join(ordner, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                d = tomllib.load(f)
        except (OSError, ValueError):
            continue
        if any(g.get("name") == geraet for g in d.get("geraet", [])):
            return os.path.splitext(os.path.basename(pfad))[0]
    return None


def dienst(geraet, ordner=KOMM_ORDNER, pruefen=eingerichtet):
    verbindung = kommunikator_verbindung(geraet, ordner)
    if verbindung and pruefen("emm-kommunikator@%s" % verbindung):
        return "emm-kommunikator@%s" % verbindung
    return "emm-poller@%s" % geraet


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Aufruf: dienst_name.py <gerät>")
    print(dienst(sys.argv[1]))
