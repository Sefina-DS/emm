"""Root-Helfer im Dienst `emm-update`: legt die EMM-Daten auf ein USB-Laufwerk (Anforderung der Oberfläche, `emm/betrieb/speicher.py`).
Es wird nie formatiert und nichts gelöscht: Die bisherigen Daten bleiben unter dem Einhängepunkt auf dem Systemlaufwerk liegen. Ein Laufwerk, auf dem schon
EMM-Daten liegen, wird so übernommen; ein anderes nicht leeres Laufwerk wird abgelehnt."""
import json
import os
import subprocess
import tempfile
import time

from emm.betrieb import speicher as anf
from emm.kern import systemstatus

ZIEL = "/mnt/emmdata"
FSTAB = "/etc/fstab"


def _run(befehl, timeout=600):
    r = subprocess.run(befehl, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise OSError("%s: %s" % (befehl[0], (r.stderr or r.stdout).strip()[:200]))
    return r.stdout


class Speicher:
    def __init__(self, zustand_dir=None, ziel=ZIEL, fstab=FSTAB, run=_run, laufwerke=None):
        self.anforderung, self.status = anf._pfade(zustand_dir)
        self.ziel, self.fstab, self.run = ziel, fstab, run
        self.laufwerke = laufwerke or (lambda: systemstatus.laufwerke(self.ziel + "/data"))

    def _melden(self, ok, meldung):
        with open(self.status, "w", encoding="utf-8") as f:
            json.dump({"ok": ok, "meldung": meldung, "zeit": time.time()}, f)
        os.chmod(self.status, 0o644)

    def durchlauf(self):
        try:
            with open(self.anforderung, encoding="utf-8") as f:
                a = json.load(f)
        except (OSError, ValueError):
            return
        os.remove(self.anforderung)
        try:
            self._melden(None, "Die Daten ziehen um, EMM ist gleich wieder da ...")
            self.umziehen(a.get("uuid"))
            self._melden(True, "Fertig: Die Daten liegen jetzt auf dem USB-Laufwerk.")
        except Exception as ex:
            self._melden(False, "Nicht geklappt: %s" % ex)

    def umziehen(self, uuid):
        if not any(l["uuid"] == uuid and l["verwendbar"] for l in self.laufwerke()):
            raise OSError("Dieses Laufwerk kann nicht verwendet werden")
        with open(self.fstab, encoding="utf-8") as f:
            tabelle = f.read()
        if any(len(t) > 1 and t[1] == self.ziel for t in (z.split() for z in tabelle.splitlines() if not z.startswith("#"))):
            raise OSError("Für %s gibt es schon einen Eintrag in der fstab" % self.ziel)
        dienste = [z.split()[0] for z in self.run(["systemctl", "list-units", "emm-*", "--state=active", "--no-legend", "--plain"]).splitlines() if z.strip()]
        dienste = [d for d in dienste if d != "emm-update.service"]
        probe = tempfile.mkdtemp(prefix="emm-usb-")
        gestoppt = False
        try:
            self.run(["mount", "UUID=" + uuid, probe])
            try:
                inhalt = [n for n in os.listdir(probe) if n != "lost+found"]
                if inhalt and not os.path.isdir(os.path.join(probe, "data")):
                    raise OSError("Auf dem Laufwerk liegen andere Dateien; bitte ein leeres nehmen")
                gestoppt = True
                if dienste:
                    self.run(["systemctl", "stop"] + dienste)
                if not inhalt:
                    self.run(["cp", "-a", self.ziel + "/.", probe])
            finally:
                self.run(["umount", probe])
            with open(self.fstab + ".vor-emm-speicher", "w", encoding="utf-8") as f:
                f.write(tabelle)
            with open(self.fstab, "w", encoding="utf-8") as f:
                f.write(tabelle.rstrip("\n") + "\nUUID=%s %s ext4 defaults,noatime,nofail,x-systemd.device-timeout=10 0 2\n" % (uuid, self.ziel))
            try:
                self.run(["systemctl", "daemon-reload"])
                self.run(["mount", self.ziel])
            except OSError:
                with open(self.fstab, "w", encoding="utf-8") as f:
                    f.write(tabelle)
                raise
        finally:
            os.rmdir(probe)
            if gestoppt and dienste:
                self.run(["systemctl", "start"] + dienste)
