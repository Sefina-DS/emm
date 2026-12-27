"""Migration 5: Archiv-Dienst und Ausgabe-Dienst kommen neu dazu und werden auf laufenden Anlagen eingeschaltet (beide lesen nur Dateien; die Ausgabe in eine
externe Datenbank bleibt aus, bis sie in der Oberfläche eingeschaltet wird).

Bei einer Neuinstallation läuft noch nichts, dann entscheidet der Installer (ZUSATZDIENSTE). Ein Fehler hier bricht das Update nicht ab.
"""
import os
import subprocess

NR = 5


def schritt(konfig_ordner, daten_ordner, lauf=None, ausgabe=print):
    if konfig_ordner != "/etc/emm" and lauf is None:
        return False                                            # Test oder Installer in einem eigenen Ordner: das System nicht anfassen
    lauf = lauf or (lambda *a: subprocess.run(list(a), capture_output=True, text=True, timeout=60))
    try:
        if lauf("systemctl", "is-enabled", "emm-gui.service").stdout.strip() != "enabled":
            return False
        lauf("mkdir", "-p", "/mnt/emmstick", "/mnt/emmsicherung")
        lauf("install", "-d", "-o", "emm", "-g", "emm", "-m", "2775", os.path.join(daten_ordner, "db"))      # gehört der Datenordner root, kann der Dienst ihn nicht selbst anlegen
        lauf("systemctl", "daemon-reload")
        r = lauf("systemctl", "enable", "--now", "emm-archiv.service", "emm-ausgabe.service")
    except (OSError, subprocess.SubprocessError) as e:
        ausgabe("  Hinweis: Archiv-Dienst nicht eingeschaltet: %s" % e)
        return False
    if r.returncode != 0:
        ausgabe("  Hinweis: Archiv-Dienst nicht eingeschaltet: %s" % r.stderr.strip()[:200])
        return False
    ausgabe("  Archiv-Dienst eingeschaltet")
    return True
