"""Migration 3: Der EEBUS-Dienst kommt neu dazu. Auf einer laufenden Anlage wird er eingeschaltet (ein Update schaltet neue Dienste sonst nicht ein).

Ausgeschaltet öffnet er nichts im Netz; empfangen wird erst, wenn man es in der Oberfläche einschaltet. Bei einer Neuinstallation läuft noch nichts, dann
entscheidet der Installer (ZUSATZDIENSTE). Ein Fehler hier bricht das Update nicht ab.
"""
import subprocess

NR = 3


def schritt(konfig_ordner, daten_ordner, lauf=None, ausgabe=print):
    if konfig_ordner != "/etc/emm" and lauf is None:
        return False                                            # Test oder Installer in einem eigenen Ordner: das System nicht anfassen
    lauf = lauf or (lambda *a: subprocess.run(list(a), capture_output=True, text=True, timeout=60))
    try:
        if lauf("systemctl", "is-enabled", "emm-gui.service").stdout.strip() != "enabled":
            return False
        lauf("systemctl", "daemon-reload")
        r = lauf("systemctl", "enable", "--now", "emm-eebus.service")
    except (OSError, subprocess.SubprocessError) as e:
        ausgabe("  Hinweis: EEBUS-Dienst nicht eingeschaltet: %s" % e)
        return False
    if r.returncode != 0:
        ausgabe("  Hinweis: EEBUS-Dienst nicht eingeschaltet: %s" % r.stderr.strip()[:200])
        return False
    ausgabe("  EEBUS-Dienst eingeschaltet (Empfang bleibt aus)")
    return True
