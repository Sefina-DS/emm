#!/usr/bin/env python3
"""Anlage umhängen, bei der alle Daten auf dem USB-Stick liegen: Konfiguration, Zugänge, Berichte, Tageswerte und Datenbank kommen auf das Systemlaufwerk
(/mnt/emmdata), der Stick wird Daten-Stick (/mnt/emmstick) für die Rohwerte (plaene/PLAN_SPEICHERUNG.md, Abschnitt 5).

    python3 /opt/emm-update/emm_umhaengen.py                nur prüfen und zeigen, was geschähe
    python3 /opt/emm-update/emm_umhaengen.py --ausfuehren   umhängen (EMM hält an, geschaltete Lasten gehen aus)
    python3 /opt/emm-update/emm_umhaengen.py --zurueck      wieder alles vom Stick betreiben

Auf dem Stick wird nichts gelöscht: Der bisherige Ordner `data` bleibt, nur die Rohdateien der letzten Tage wandern nach `roh` (und beim Rückweg zurück).
Scheitert ein Schritt oder die Prüfung danach, wird der alte Zustand wiederhergestellt."""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

if os.path.isdir("/opt/emm/emm"):
    sys.path.insert(0, "/opt/emm")

from emm.kern import archivdb, speicherbetrieb, speicherorte      # noqa: E402

KOPIEREN = ("konfig", "zugaenge", "bericht", "statistik", "db")
BESITZER = ("emm", "dialout")
RESERVE_B = 500 * 1000 * 1000
SICHERUNG_MAX_H = 36
WARTEN_S = 180


class Abbruch(Exception):
    pass


def _run(befehl, timeout=900):
    r = subprocess.run(befehl, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise OSError("%s: %s" % (" ".join(befehl[:2]), (r.stderr or r.stdout).strip()[:300]))
    return r.stdout


def _json_lesen(pfad):
    try:
        with open(pfad, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _json_schreiben(pfad, d):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".neu", "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(pfad + ".neu", pfad)


def _dateien(wurzel):
    """{relativer Pfad: Prüfsumme} aller Dateien."""
    erg = {}
    for ordner, _, namen in os.walk(wurzel):
        for n in namen:
            p = os.path.join(ordner, n)
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for stueck in iter(lambda: f.read(1 << 20), b""):
                    h.update(stueck)
            erg[os.path.relpath(p, wurzel)] = h.hexdigest()
    return erg


def _groesse(wurzel):
    return sum(os.path.getsize(os.path.join(o, n)) for o, _, namen in os.walk(wurzel) for n in namen)


class Umhaengen:
    def __init__(self, ziel="/mnt/emmdata", stick="/mnt/emmstick", fstab="/etc/fstab", stick_json="/etc/emm/stick.json", zustand="/var/lib/emm-update",
                 watchdog="/etc/energy-watchdog/einstellungen.json", sicherung="/var/lib/emm-sicherung/zustand.json",
                 log_ordner="/var/log", run=_run, ausgabe=print, jetzt=time.time, schlaf=time.sleep, lauf_ordner="/run/emm"):
        self.ziel, self.stick, self.fstab, self.stick_json = ziel, stick, fstab, stick_json
        self.merk = os.path.join(zustand, "umhaengen.json")
        self.watchdog, self.sicherung, self.log_ordner = watchdog, sicherung, log_ordner
        self.run, self.ausgabe, self.jetzt, self.schlaf, self.lauf_ordner = run, ausgabe, jetzt, schlaf, lauf_ordner

    # ---- Hilfen ----
    def eingehaengt(self, ort):
        return os.path.ismount(ort)

    def _fstab_zeilen(self):
        with open(self.fstab, encoding="utf-8") as f:
            return f.read().splitlines()

    @staticmethod
    def _felder(zeile):
        return [] if zeile.lstrip().startswith("#") else zeile.split()

    def _eintrag(self):
        z = [self._felder(x) for x in self._fstab_zeilen()]
        z = [x for x in z if len(x) > 2 and x[1] == self.ziel]
        if len(z) != 1 or not z[0][0].startswith("UUID=") or z[0][2] != "ext4":
            raise Abbruch("In %s steht für %s nicht genau ein Eintrag mit UUID= und ext4" % (self.fstab, self.ziel))
        return z[0][0][5:]

    def _dienste(self):
        namen = []
        for muster in ("emm-*.service", "emm-*.timer", "energy-watchdog.service"):
            namen += [z.split()[0] for z in self.run(["systemctl", "list-units", muster, "--state=active", "--no-legend", "--plain"]).splitlines() if z.strip()]
        return namen

    # ---- Prüfen ----
    def pruefen(self, ohne_sicherung=False):
        """Alle Voraussetzungen; gibt den Plan zurück oder wirft `Abbruch` mit allen Gründen."""
        gruende, daten = [], os.path.join(self.ziel, "data")
        if not self.eingehaengt(self.ziel):
            raise Abbruch("%s ist kein eigener Datenträger: hier ist nichts umzuhängen" % self.ziel)
        uuid = self._eintrag()
        if not os.path.isdir(os.path.join(daten, "konfig")):
            raise Abbruch("%s/konfig fehlt" % daten)
        if self.eingehaengt(self.stick):
            gruende.append("unter %s ist schon etwas eingehängt" % self.stick)
        if _json_lesen(self.stick_json).get("daten"):
            gruende.append("es ist schon ein Daten-Stick eingerichtet")
        if os.path.exists(self.ziel + ".neu"):
            gruende.append("%s.neu liegt noch da (abgebrochener Versuch): erst ansehen und entfernen" % self.ziel)
        fehlend = self.nicht_archiviert(daten)
        if not archivdb.monate(daten):
            gruende.append("es gibt noch keine Datenbank (erst das Update einspielen und den Dienst emm-archiv laufen lassen)")
        elif fehlend:
            gruende.append("diese Tage stehen noch nicht in der Datenbank: %s" % ", ".join(fehlend[:10]))
        kopie = sum(_groesse(os.path.join(daten, n)) for n in KOPIEREN if os.path.isdir(os.path.join(daten, n)))
        frei = shutil.disk_usage(os.path.dirname(self.ziel)).free
        if frei < 2 * kopie + RESERVE_B:
            gruende.append("auf dem Systemlaufwerk ist zu wenig Platz (%.0f MB frei)" % (frei / 1e6))
        if not ohne_sicherung and not self._sicherung_frisch():
            gruende.append("die NAS-Sicherung ist älter als %d Stunden oder nie gelungen (--ohne-sicherung übergeht das)" % SICHERUNG_MAX_H)
        if gruende:
            raise Abbruch("; ".join(gruende))
        return {"uuid": uuid, "kopie_mb": round(kopie / 1e6, 1), "roh": [os.path.basename(p) for p in self.junge_rohdateien(daten)]}

    def _sicherung_frisch(self):
        """Eigene Sicherung und die an den Entwickler haben je einen Stand; ist eine eingeschaltet, muss eine davon frisch gelungen sein."""
        z = _json_lesen(self.sicherung)
        aktiv = [t for t in (z, z.get("entwickler")) if isinstance(t, dict) and t.get("aktiv")]
        if not aktiv:
            return True
        return any(isinstance(t.get("letzter_erfolg"), (int, float)) and self.jetzt() - t["letzter_erfolg"] <= SICHERUNG_MAX_H * 3600 for t in aktiv)

    def nicht_archiviert(self, daten):
        heute = datetime.date.fromtimestamp(self.jetzt()).isoformat()
        try:
            namen = os.listdir(os.path.join(daten, "poll"))
        except OSError:
            return []
        tage = {t[1] for t in map(speicherorte.teile, namen) if t and t[1] < heute}
        return sorted(t for t in tage if not speicherbetrieb._archiviert(daten, t))

    def junge_rohdateien(self, daten):
        """Rohdateien der letzten `roh_tage`: Sie ziehen in den Ordner, aus dem weiter gelesen wird."""
        ab = (datetime.date.fromtimestamp(self.jetzt()) - datetime.timedelta(days=speicherbetrieb.einstellungen(daten)["roh_tage"])).isoformat()
        ordner = os.path.join(daten, "poll")
        try:
            namen = sorted(os.listdir(ordner))
        except OSError:
            return []
        return [os.path.join(ordner, n) for n in namen if (speicherorte.teile(n) or ("", ""))[1] >= ab]

    # ---- Umhängen ----
    def ausfuehren(self, ohne_sicherung=False):
        plan = self.pruefen(ohne_sicherung)
        daten, neu = os.path.join(self.ziel, "data"), self.ziel + ".neu"
        m = {"uuid": plan["uuid"], "dienste": self._dienste(), "fstab": "\n".join(self._fstab_zeilen()) + "\n", "roh": [], "stand": "begonnen"}
        _json_schreiben(self.merk, m)
        try:
            self.ausgabe("Dienste anhalten ...")
            if m["dienste"]:
                self.run(["systemctl", "stop"] + m["dienste"])
            self.ausgabe("Auf das Systemlaufwerk kopieren und vergleichen ...")
            os.makedirs(os.path.join(neu, "data", "poll"))
            for n in KOPIEREN:
                q = os.path.join(daten, n)
                if os.path.isdir(q):
                    self.run(["cp", "-a", q, os.path.join(neu, "data", n)])
                    if _dateien(q) != _dateien(os.path.join(neu, "data", n)):
                        raise Abbruch("Die Kopie von %s stimmt nicht mit dem Original überein" % n)
            for q, z in ((daten, os.path.join(neu, "data")), (os.path.join(daten, "poll"), os.path.join(neu, "data", "poll"))):
                self._besitz_wie(q, z)
            self._logs_zurueck()
            self.ausgabe("Stick neu einhängen ...")
            self._fstab_schreiben([x for x in self._fstab_zeilen() if not (self._felder(x)[1:2] == [self.ziel] or self._log_vom_stick(x))])
            self.run(["systemctl", "daemon-reload"])
            self.run(["umount", self.ziel])
            m["stand"] = "ausgehaengt"
            _json_schreiben(self.merk, m)
            self._ordner_weg(self.ziel)
            os.rename(neu, self.ziel)
            os.makedirs(self.stick, exist_ok=True)
            self.run(["mount", "-o", "noatime,nodev,nosuid,noexec", "UUID=" + plan["uuid"], self.stick])
            _json_schreiben(os.path.join(self.stick, "emmstick.json"), {"emm": 1, "rolle": "daten"})
            for n in ("roh", "db-kopie"):
                os.makedirs(os.path.join(self.stick, n), exist_ok=True)
                self._besitz_wie(os.path.join(self.stick, "data", "poll"), os.path.join(self.stick, n))      # der Datenordner selbst kann root gehören, der Archiv-Dienst muss hier schreiben
            for p in self.junge_rohdateien(os.path.join(self.stick, "data")):
                os.rename(p, os.path.join(self.stick, "roh", os.path.basename(p)))
                m["roh"].append(os.path.basename(p))
            _json_schreiben(self.merk, m)
            _json_schreiben(self.stick_json, dict(_json_lesen(self.stick_json), daten=plan["uuid"]))
            self._watchdog_aus(m)
            self._status_setzen()
            self.ausgabe("Dienste starten und prüfen ...")
            vorher = self._rohstand()
            if m["dienste"]:
                self.run(["systemctl", "start"] + m["dienste"])
            self._nachpruefen(m["dienste"], vorher)
        except Exception as e:
            self.ausgabe("FEHLER: %s\nAlter Zustand wird wiederhergestellt ..." % e)
            self.zurueck(nach_fehler=True)
            raise Abbruch("nicht umgehängt: %s" % e)
        m["stand"] = "fertig"
        _json_schreiben(self.merk, m)
        self.ausgabe("Fertig: Die Daten liegen auf dem Systemlaufwerk, der Stick nimmt die Rohwerte auf.")

    def _rohstand(self):
        roh = os.path.join(self.stick, "roh")
        return {n: os.path.getsize(os.path.join(roh, n)) for n in os.listdir(roh)}

    def _nachpruefen(self, dienste, vorher):
        """Alle Dienste wieder aktiv und auf dem Stick kommt etwas dazu."""
        beginn = self.jetzt()
        while True:
            self.schlaf(10)
            tot = [d for d in dienste if d not in self._dienste()]
            neu = any(groesse > vorher.get(n, 0) for n, groesse in self._rohstand().items())
            if not tot and neu and self.jetzt() - beginn >= 60:
                return
            if self.jetzt() - beginn > WARTEN_S:
                raise Abbruch("nach %d s: %s" % (WARTEN_S, "nicht aktiv: " + ", ".join(tot) if tot else "keine neuen Messwerte auf dem Stick"))

    def _status_setzen(self):
        os.makedirs(self.lauf_ordner, exist_ok=True)
        _json_schreiben(os.path.join(self.lauf_ordner, "speicher.json"), {"roh": os.path.join(self.stick, "roh"), "stunden": False, "stick": {"daten": "ok"}})
        os.chmod(os.path.join(self.lauf_ordner, "speicher.json"), 0o644)

    def _besitz_wie(self, vorbild, ziel):
        st = os.stat(vorbild)
        if hasattr(os, "chown"):
            os.chown(ziel, st.st_uid, st.st_gid)
        os.chmod(ziel, st.st_mode & 0o7777)

    def _ordner_weg(self, pfad):
        """Der leere Einhängepunkt auf dem Systemlaufwerk; liegt doch etwas darin, wird es beiseitegelegt statt gelöscht."""
        if not os.path.isdir(pfad):
            return
        if os.listdir(pfad):
            os.rename(pfad, "%s.alt-%d" % (pfad, int(self.jetzt())))
        else:
            os.rmdir(pfad)

    def _fstab_schreiben(self, zeilen):
        if not os.path.exists(self.fstab + ".vor-umhaengen"):
            shutil.copy2(self.fstab, self.fstab + ".vor-umhaengen")
        with open(self.fstab + ".neu", "w", encoding="utf-8") as f:
            f.write("\n".join(zeilen).rstrip("\n") + "\n")
        os.replace(self.fstab + ".neu", self.fstab)

    def _log_vom_stick(self, zeile):
        f = self._felder(zeile)
        return len(f) > 1 and f[1] == self.log_ordner and f[0].startswith(self.ziel + "/")

    def _logs_zurueck(self):
        """Liegen die Systemprotokolle per Bind-Einhängung auf dem Stick, kommen sie mit auf das Systemlaufwerk zurück."""
        quelle = [self._felder(x)[0] for x in self._fstab_zeilen() if self._log_vom_stick(x)]
        if not quelle:
            return
        if self.eingehaengt(self.log_ordner):
            self.run(["umount", "-l", self.log_ordner])
        self.run(["cp", "-a", quelle[0] + "/.", self.log_ordner])

    def _watchdog_aus(self, m):
        """Die Prüfung des Datenträgers abschalten: Fällt der Stick aus, weicht EMM selbst in den Arbeitsspeicher aus, ein Neustart ist nicht nötig."""
        if not os.path.exists(self.watchdog):
            return
        with open(self.watchdog, encoding="utf-8") as f:
            m["watchdog"] = f.read()
        _json_schreiben(self.merk, m)
        k = _json_lesen(self.watchdog)
        k["daten"] = dict(k.get("daten") or {}, aktiv=False)
        self._in_datei(self.watchdog, json.dumps(k, indent=1))

    @staticmethod
    def _in_datei(pfad, inhalt):
        """In die vorhandene Datei schreiben: Besitzer und Rechte bleiben (die Oberfläche muss sie weiter ändern können)."""
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(inhalt)

    # ---- Rückweg ----
    def zurueck(self, nach_fehler=False):
        m = _json_lesen(self.merk)
        if not m.get("uuid"):
            raise Abbruch("Es ist nichts umgehängt worden (%s fehlt)" % self.merk)
        dienste = m.get("dienste") or []
        if dienste:
            try:
                self.run(["systemctl", "stop"] + dienste)
            except OSError as e:
                self.ausgabe("Hinweis: %s" % e)
        daten, neu = os.path.join(self.ziel, "data"), self.ziel + ".neu"
        umgezogen = not self.eingehaengt(self.ziel)
        if umgezogen:
            if not self.eingehaengt(self.stick):
                os.makedirs(self.stick, exist_ok=True)
                self.run(["mount", "UUID=" + m["uuid"], self.stick])
            alt = os.path.join(self.stick, "data")
            if not nach_fehler:                     # inzwischen entstandenen Stand (Einstellungen, Datenbank) mit auf den Stick nehmen
                for n in KOPIEREN:                  # ganze Ordner tauschen: eine alte -wal-Datei neben einer neueren Datenbank würde sie beschädigen
                    if os.path.isdir(os.path.join(daten, n)):
                        if os.path.isdir(os.path.join(alt, n)):
                            os.rename(os.path.join(alt, n), os.path.join(alt, "%s.vor-zurueck-%d" % (n, int(self.jetzt()))))
                        self.run(["cp", "-a", os.path.join(daten, n), os.path.join(alt, n)])
            os.makedirs(os.path.join(alt, "poll"), exist_ok=True)
            roh = os.path.join(self.stick, "roh")
            for n in sorted(os.listdir(roh)) if os.path.isdir(roh) else []:
                if speicherorte.teile(n):
                    self._zusammen(os.path.join(roh, n), os.path.join(alt, "poll", n))
            try:
                os.remove(os.path.join(self.stick, "emmstick.json"))
            except OSError:
                pass
            self.run(["umount", self.stick])
        if m.get("watchdog") is not None:
            self._in_datei(self.watchdog, m["watchdog"])
        k = _json_lesen(self.stick_json)
        if k.pop("daten", None):
            _json_schreiben(self.stick_json, k)
        try:
            os.remove(os.path.join(self.lauf_ordner, "speicher.json"))
        except OSError:
            pass
        self._fstab_schreiben(m["fstab"].splitlines())
        self.run(["systemctl", "daemon-reload"])
        if umgezogen:
            if os.path.isdir(self.ziel):
                os.rename(self.ziel, "%s.vom-system-%d" % (self.ziel, int(self.jetzt())))
            os.makedirs(self.ziel)
            self.run(["mount", self.ziel])
        elif os.path.isdir(neu):
            shutil.rmtree(neu)                      # nur die unvollständige Kopie, das Original liegt unberührt auf dem Stick
        if any(self._log_vom_stick(x) for x in self._fstab_zeilen()) and not self.eingehaengt(self.log_ordner):
            try:
                self.run(["mount", self.log_ordner])
            except OSError as e:
                self.ausgabe("Hinweis: %s (wirkt nach dem nächsten Start)" % e)
        if dienste:
            self.run(["systemctl", "start"] + dienste)
        m["stand"] = "zurueck"
        _json_schreiben(self.merk, m)

    def _zusammen(self, quelle, ziel):
        if os.path.exists(ziel):
            with open(quelle, "rb") as ein, open(ziel, "ab") as aus:
                shutil.copyfileobj(ein, aus)
            os.remove(quelle)
        else:
            os.rename(quelle, ziel)


def main(args=None):
    ap = argparse.ArgumentParser(description="Daten vom USB-Stick auf das Systemlaufwerk holen; der Stick wird Daten-Stick.")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--ausfuehren", action="store_true", help="umhängen (EMM hält an, geschaltete Lasten gehen aus)")
    g.add_argument("--zurueck", action="store_true", help="wieder alles vom Stick betreiben")
    ap.add_argument("--ohne-sicherung", action="store_true", help="nicht auf eine frische NAS-Sicherung bestehen")
    a = ap.parse_args(args)
    if (a.ausfuehren or a.zurueck) and hasattr(os, "geteuid") and os.geteuid() != 0:
        print("Bitte als root ausführen")
        return 1
    u = Umhaengen()
    try:
        if a.zurueck:
            u.zurueck()
            print("Zurück: Alles läuft wieder vom Stick.")
        elif a.ausfuehren:
            u.ausfuehren(a.ohne_sicherung)
        else:
            p = u.pruefen(a.ohne_sicherung)
            print("Bereit. Kopiert werden %.1f MB auf das Systemlaufwerk; %d Rohdateien wandern auf dem Stick nach roh/." % (p["kopie_mb"], len(p["roh"])))
            print("Ausführen mit --ausfuehren. EMM hält dabei kurz an, geschaltete Lasten gehen aus.")
    except Abbruch as e:
        print("Abgebrochen: %s" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
