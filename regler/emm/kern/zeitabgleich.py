"""Ist die Uhr per NTP gestellt? Ohne `timedatectl` im Takt: Der Aufruf startet jedes Mal `systemd-timedated`, legt Ordner in `/var/tmp` an und füllt das Journal."""
import os
import subprocess

MARKE = "/run/systemd/timesync/synchronized"       # legt systemd-timesyncd an, sobald die Uhr gestellt ist


def _timedatectl():
    try:
        r = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True, timeout=10)
        return r.stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def synchron(marke=MARKE, fragen=_timedatectl):
    """Läuft systemd-timesyncd (sein Laufzeitordner ist da), entscheidet die Marke. Sonst (chrony, ntpd, Container) wie bisher `timedatectl`."""
    if os.path.exists(marke):
        return True
    if os.path.isdir(os.path.dirname(marke)):
        return False
    return (fragen() or "").strip() == "yes"
