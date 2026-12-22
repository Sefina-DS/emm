"""Migration 1 (Release-Plan R3.5): Der Schattenbetrieb des Reglers entfällt.

Auf Instanzen, die den Timer `emm-schatten` hatten (der Pi), wird er gestoppt, abgeschaltet und samt Unit entfernt, damit er nicht mehr den entfernten Befehl
`python -m emm schatten` aufruft. Die alten Berichte `bericht/schatten.jsonl` bleiben liegen (nichts wird gelöscht). Wiederholbar: Fehlendes wird übergangen.
"""
import os
import subprocess

NR = 1
UNITS = ("emm-schatten.timer", "emm-schatten.service")
UNIT_ORDNER = "/etc/systemd/system"


def schritt(konfig_ordner, daten_ordner, lauf=None, unit_ordner=UNIT_ORDNER, ausgabe=print):
    lauf = lauf or (lambda *a: subprocess.run(list(a), capture_output=True, text=True, timeout=60))
    entfernt = []
    for name in UNITS:
        pfad = os.path.join(unit_ordner, name)
        if not os.path.exists(pfad):
            continue
        try:
            lauf("systemctl", "disable", "--now", name)
        except (OSError, subprocess.SubprocessError) as e:
            ausgabe("  Hinweis: %s konnte nicht abgeschaltet werden: %s" % (name, e))
        os.remove(pfad)
        entfernt.append(name)
    if entfernt:
        try:
            lauf("systemctl", "daemon-reload")
        except (OSError, subprocess.SubprocessError) as e:
            ausgabe("  Hinweis: daemon-reload fehlgeschlagen: %s" % e)
        ausgabe("  Schattenbetrieb entfernt: %s" % ", ".join(entfernt))
    return entfernt
