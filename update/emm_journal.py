"""Das Journal liegt im Arbeitsspeicher (schont die SD-Karte). Damit Warnungen und Fehler einen Neustart überstehen, hängt der Update-Dienst sie stündlich
und beim Beenden an eine Datei auf dem USB-Stick an. Ohne Stick bleiben sie nur im Arbeitsspeicher."""
import datetime
import os
import subprocess
import time

from emm.kern import speicherorte

ABSTAND_S = 3600.0
STICK = "/mnt/emmstick"
ORDNER = "emm_journal"


def _laufen(args):
    r = subprocess.run(args, capture_output=True, timeout=120)
    return r.returncode, r.stdout.decode("utf-8", "replace")


class Auszug:
    def __init__(self, stick=STICK, zeiger=None, run=_laufen, jetzt=time.time, eingehaengt=os.path.ismount):
        self.stick, self.run, self.jetzt, self.eingehaengt = stick, run, jetzt, eingehaengt
        self.zeiger = zeiger or os.path.join(speicherorte.STATUS_ROOT, "journal.zeiger")    # nach dem Neustart weg: dann ab Start
        self.zuletzt = jetzt()

    def faellig(self):
        if self.jetzt() - self.zuletzt >= ABSTAND_S:
            self.schreiben()

    def schreiben(self):
        """Hängt die neuen Warnungen und Fehler an. Gibt die Zahl der Zeilen zurück."""
        self.zuletzt = self.jetzt()
        if not self.eingehaengt(self.stick):
            return 0
        os.makedirs(os.path.dirname(self.zeiger), exist_ok=True)
        rc, aus = self.run(["journalctl", "-b", "-p", "warning", "-o", "short-iso", "--no-pager", "-q", "--cursor-file=" + self.zeiger])
        if rc != 0 or not aus.strip():
            return 0
        ordner = os.path.join(self.stick, ORDNER)
        os.makedirs(ordner, exist_ok=True)
        monat = datetime.datetime.fromtimestamp(self.jetzt()).strftime("%Y-%m")
        with open(os.path.join(ordner, "warnungen_%s.log" % monat), "a", encoding="utf-8") as f:
            f.write(aus)
        return aus.count("\n")
