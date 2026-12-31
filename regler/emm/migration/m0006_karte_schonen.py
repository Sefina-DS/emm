"""Migration 6: Schreiblast auf der SD-Karte senken (plaene/PLAN_SPEICHERUNG.md, Abschnitt 12).

- Ordner für Statusdateien im Arbeitsspeicher (tmpfiles)
- Journal in den Arbeitsspeicher (Warnungen und Fehler kopiert der Update-Dienst auf den Stick)
- nur auf echter Hardware (nicht im Container): Wurzel mit `commit=600`, `/tmp` und `/var/tmp` im Arbeitsspeicher, Daten gebündelt schreiben (vm.dirty_*)

Zurück: `python3 -m emm.migration.m0006_karte_schonen zurueck` (ein Zurückrollen der Version nimmt diese Systemeinstellungen nicht selbst zurück).
"""
import os
import shutil
import subprocess
import sys

NR = 6
TMPFILES = "# EMM: Statusdateien im Arbeitsspeicher (schont die SD-Karte)\nd /run/emm 0755 root root -\nd /run/emm/status 2775 emm emm -\nd /run/emm/status-root 0755 root root -\n"
JOURNAL = "# EMM: Journal im Arbeitsspeicher (schont die SD-Karte); Warnungen und Fehler gehen stündlich auf den USB-Stick.\n[Journal]\nStorage=volatile\nRuntimeMaxUse=32M\n"
SYSCTL = "# EMM: Geänderte Daten gebündelt schreiben (bis zu 10 Minuten), passend zu commit=600 (schont die SD-Karte)\nvm.dirty_expire_centisecs = 60000\nvm.dirty_writeback_centisecs = 6000\n"
MARKE = "# EMM karte-schonen"
TMPFS = {"/tmp": "tmpfs /tmp tmpfs defaults,noatime,nosuid,nodev,size=25%,mode=1777 0 0",
         "/var/tmp": "tmpfs /var/tmp tmpfs defaults,noatime,nosuid,nodev,size=10%,mode=1777 0 0"}
VERALTET = ("netzabruf.json", "meldungen_dtu.json", "regler_status.json", "last_schatten_status.json")


def _lauf(*a):
    return subprocess.run(list(a), capture_output=True, text=True, timeout=120)


def _lies(pfad):
    try:
        with open(pfad, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _setze(pfad, text):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".neu", "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(pfad + ".neu", pfad)


def fstab_neu(text, ohne_tmpfs=()):
    """fstab mit `commit=600` auf einer ext4-Wurzel und den tmpfs-Zeilen. None, wenn die Wurzel dafür nicht in Frage kommt."""
    zeilen, wurzel, belegt = [], False, set()
    for z in text.splitlines():
        teile = z.split()
        if teile and not teile[0].startswith("#") and len(teile) >= 4:
            belegt.add(teile[1])
            if teile[1] == "/" and teile[2] == "ext4":
                optionen = [o for o in teile[3].split(",") if not o.startswith("commit=")] + ["commit=600"]
                teile[3] = ",".join(optionen)
                z, wurzel = "  ".join(teile), True
        zeilen.append(z)
    if not wurzel:
        return None
    for ziel, zeile in TMPFS.items():
        if ziel not in belegt and ziel not in ohne_tmpfs:
            zeilen += ["%s: %s" % (MARKE, ziel), zeile]
    return "\n".join(zeilen) + "\n"


def fstab_alt(text):
    """Nimmt `commit=600` und die selbst eingetragenen tmpfs-Zeilen wieder heraus."""
    zeilen, weg = [], False
    for z in text.splitlines():
        if weg:
            weg = False
            continue
        if z.startswith(MARKE):
            weg = True
            continue
        teile = z.split()
        if len(teile) >= 4 and teile[1] == "/" and "commit=600" in teile[3].split(","):
            teile[3] = ",".join(o for o in teile[3].split(",") if o != "commit=600") or "defaults"
            z = "  ".join(teile)
        zeilen.append(z)
    return "\n".join(zeilen) + "\n"


def _buendeln(wurzel, lauf, ausgabe):
    """commit=600, tmpfs und vm.dirty_*. Erst zur Laufzeit erproben, dann dauerhaft eintragen."""
    if lauf("systemd-detect-virt", "--container", "--quiet").returncode == 0:
        ausgabe("  Container: Dateisystem und Speicherverwaltung gehören dem Wirt, hier nichts zu tun")
        return False
    pfad = wurzel + "/etc/fstab"
    alt = _lies(pfad)
    schon_tmpfs = [z for z in TMPFS if lauf("findmnt", "-no", "FSTYPE", z).stdout.strip() == "tmpfs"]
    neu = None if alt is None else fstab_neu(alt, schon_tmpfs)
    if neu is None:
        ausgabe("  Keine ext4-Wurzel in /etc/fstab: Schreibbündelung nicht eingerichtet")
        return False
    if neu == alt:
        return False
    if lauf("mount", "-o", "remount,commit=600", "/").returncode != 0:
        ausgabe("  Hinweis: commit=600 lässt sich nicht einhängen, fstab bleibt unverändert")
        return False
    _setze(pfad + ".emm-pruefen", neu)
    if lauf("findmnt", "--verify", "--tab-file", pfad + ".emm-pruefen").returncode != 0:
        os.remove(pfad + ".emm-pruefen")
        lauf("mount", "-o", "remount,commit=5", "/")
        ausgabe("  Hinweis: die neue fstab besteht die Prüfung nicht und wurde verworfen")
        return False
    if not os.path.exists(pfad + ".vor-%d" % NR):
        shutil.copy2(pfad, pfad + ".vor-%d" % NR)
    os.replace(pfad + ".emm-pruefen", pfad)
    _setze(wurzel + "/etc/sysctl.d/90-emm-karte.conf", SYSCTL)
    lauf("sysctl", "-q", "-p", wurzel + "/etc/sysctl.d/90-emm-karte.conf")
    ausgabe("  Schreibbündelung eingerichtet (commit=600); /tmp und /var/tmp wandern beim nächsten Start in den Arbeitsspeicher")
    return True


def schritt(konfig_ordner, daten_ordner, lauf=None, ausgabe=print, wurzel=""):
    if konfig_ordner != "/etc/emm" and lauf is None:
        return False                                            # Test oder Installer in einem eigenen Ordner: das System nicht anfassen
    lauf = lauf or _lauf
    try:
        _setze(wurzel + "/etc/tmpfiles.d/emm.conf", TMPFILES)
        lauf("systemd-tmpfiles", "--create", wurzel + "/etc/tmpfiles.d/emm.conf")
        journal = wurzel + "/etc/systemd/journald.conf.d/emm.conf"
        if _lies(journal) != JOURNAL:
            if os.path.exists(journal) and not os.path.exists(journal + ".vor-%d" % NR):
                shutil.copy2(journal, journal + ".vor-%d" % NR)
            _setze(journal, JOURNAL)
            lauf("systemctl", "restart", "systemd-journald")
        for name in VERALTET:                                   # alte Kopien auf der Karte würden sonst nach jedem Start gelesen
            try:
                os.remove(os.path.join(daten_ordner, "bericht", name))
            except OSError:
                pass
        _buendeln(wurzel, lauf, ausgabe)
    except (OSError, subprocess.SubprocessError) as e:
        ausgabe("  Hinweis: Schreiblast nicht vollständig gesenkt: %s" % e)
        return False
    return True


def zurueck(lauf=_lauf, ausgabe=print, wurzel=""):
    journal = wurzel + "/etc/systemd/journald.conf.d/emm.conf"
    if os.path.exists(journal + ".vor-%d" % NR):
        shutil.copy2(journal + ".vor-%d" % NR, journal)
        lauf("systemctl", "restart", "systemd-journald")
    pfad = wurzel + "/etc/fstab"
    alt = _lies(pfad)
    if alt is not None and fstab_alt(alt) != alt:
        _setze(pfad, fstab_alt(alt))
        lauf("mount", "-o", "remount,commit=5", "/")
    sysctl = wurzel + "/etc/sysctl.d/90-emm-karte.conf"
    if os.path.exists(sysctl):
        os.remove(sysctl)
        lauf("sysctl", "-q", "-w", "vm.dirty_expire_centisecs=3000", "vm.dirty_writeback_centisecs=500")
    ausgabe("Zurückgenommen; /tmp und /var/tmp liegen nach dem nächsten Start wieder auf der Karte")


if __name__ == "__main__":
    if sys.argv[1:] != ["zurueck"]:
        sys.exit("Aufruf: python3 -m emm.migration.m0006_karte_schonen zurueck")
    zurueck()
