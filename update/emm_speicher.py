"""Root-Helfer im Dienst `emm-update`: USB-Sticks und der Ort der Rohwerte.

Ein Stick bekommt eine Rolle: `daten` (Rohwerte und eine Kopie der Datenbank, eingehängt unter /mnt/emmstick) oder `sicherung` (tägliche Sicherung,
/mnt/emmsicherung). Gemerkt wird die UUID in /etc/emm/stick.json. Nur diese Sticks werden je dauerhaft eingehängt, und ein Stick mit fremden Dateien wird abgelehnt. Von selbst wird nie
formatiert: nur auf eine Anforderung mit eingetippter Bestätigung, und nur ein USB-Laufwerk, auf dem nichts eingehängt ist. Fehlt der Daten-Stick, ist er voll oder nur noch lesbar, gehen die Rohwerte in den Arbeitsspeicher; ist er wieder da,
ziehen die Stunden aus dem Arbeitsspeicher auf den Stick. Konfiguration und Datenbank bleiben immer auf dem Systemlaufwerk."""
import json
import os
import shutil
import subprocess
import tempfile
import time

from emm.betrieb import speicher as anf
from emm.kern import systemstatus

ZIEL = "/mnt/emmdata"
ORTE = {"daten": "/mnt/emmstick", "sicherung": "/mnt/emmsicherung"}
KONFIG = "/etc/emm/stick.json"
KENNUNG = "emmstick.json"
TAKT_S = 10
PROBE_ALLE_S = 300
MINDEST_FREI_B = 100 * 1024 * 1024
BESITZER = ("emm", "dialout")


def _run(befehl, timeout=600):
    r = subprocess.run(befehl, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise OSError("%s: %s" % (befehl[0], (r.stderr or r.stdout).strip()[:200]))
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
        json.dump(d, f)
    os.chmod(pfad + ".neu", 0o644)
    os.replace(pfad + ".neu", pfad)


class Speicher:
    def __init__(self, zustand_dir=None, ziel=ZIEL, run=_run, laufwerke=None, konfig=KONFIG, orte=None, lauf_ordner="/run/emm", vorhanden=None, eingehaengt=None, jetzt=time.time):
        self.anforderung, self.status = anf._pfade(zustand_dir)
        self.daten, self.run, self.konfig, self.orte = ziel + "/data", run, konfig, dict(orte or ORTE)
        self.lauf_ordner, self.jetzt = lauf_ordner, jetzt
        self.laufwerke = laufwerke or (lambda: systemstatus.laufwerke(self.daten))
        self.vorhanden = vorhanden or (lambda uuid: os.path.exists("/dev/disk/by-uuid/" + uuid))
        self.eingehaengt = eingehaengt or self._eingehaengt
        self.zuletzt, self.geprueft, self.defekt = 0.0, {}, {}

    @staticmethod
    def _eingehaengt(ort):
        """None, wenn nichts eingehängt ist, sonst die Einhängeoptionen."""
        try:
            with open("/proc/mounts", encoding="utf-8") as f:
                for z in f:
                    t = z.split()
                    if len(t) > 3 and t[1] == ort:
                        return t[3].split(",")
        except OSError:
            pass
        return None

    def _melden(self, ok, meldung, **mehr):
        _json_schreiben(self.status, dict(mehr, ok=ok, meldung=meldung, zeit=self.jetzt()))

    def _besitz(self, pfad):
        if os.name == "posix" and self.run is _run:
            shutil.chown(pfad, *BESITZER)
            os.chmod(pfad, 0o775 if os.path.isdir(pfad) else 0o664)

    def _aushaengen(self, ort):
        try:
            self.run(["umount", ort])
        except OSError:
            self.run(["umount", "-l", ort])

    # ---- Anforderungen der Oberfläche ----
    def durchlauf(self):
        try:
            with open(self.anforderung, encoding="utf-8") as f:
                a = json.load(f)
        except (OSError, ValueError):
            return
        os.remove(self.anforderung)
        try:
            art, rolle = a.get("art", "einrichten"), a.get("rolle", "daten")
            if rolle not in self.orte:
                raise OSError("unbekannte Rolle")
            self._melden(None, "Wird ausgeführt ...")
            if art == "einrichten":
                self.einrichten(a.get("uuid"), rolle)
                self._melden(True, "Fertig: Der Stick ist eingerichtet.")
            elif art == "ansehen":
                self._melden(True, "", ansicht=self.ansehen(a.get("geraet"), a.get("groesse_b")), fuer=a.get("zeit"))
            elif art == "formatieren":
                self.formatieren(a.get("geraet"), a.get("groesse_b"), rolle, a.get("wort"))
                self._melden(True, "Fertig: Der Stick ist formatiert und eingerichtet.", fuer=a.get("zeit"))
            elif art == "entfernen":
                self.entfernen(rolle)
                self._melden(True, "Der Stick kann jetzt abgezogen werden.")
            elif art == "einspielen":
                self.einspielen()
                self._melden(True, "Die Sicherung ist eingespielt.")
            else:
                raise OSError("unbekannte Anforderung")
        except Exception as ex:
            self._melden(False, "Nicht geklappt: %s" % ex)
        self.zuletzt = 0.0

    def _formatierziel(self, geraet, groesse_b):
        """Noch einmal selbst nachsehen: dasselbe Gerät, dieselbe Größe, nichts darauf eingehängt."""
        for l in self.laufwerke():
            if l.get("geraet") == geraet and l.get("groesse_b") == groesse_b and l.get("formatierbar"):
                return l
        raise OSError("Dieses Laufwerk kann nicht formatiert werden")

    def ansehen(self, geraet, groesse_b):
        """Was geht beim Formatieren verloren? Nur lesend, ohne Dateinamen (den Status sieht auch ein Gast)."""
        l = self._formatierziel(geraet, groesse_b)
        info = {"geraet": geraet, "groesse_b": groesse_b, "dateisystem": l.get("dateisystem"), "name": l.get("name"), "eintraege": None, "belegt_mb": None, "rolle": None}
        if not l.get("dateisystem"):
            return info
        probe = tempfile.mkdtemp(prefix="emm-usb-")
        try:
            try:
                self.run(["mount", "-o", "ro,nodev,nosuid,noexec", geraet, probe])
            except OSError:
                return info                             # nicht lesbar: die Oberfläche sagt das so
            try:
                info["eintraege"] = len([n for n in os.listdir(probe) if n not in ("lost+found", "System Volume Information", KENNUNG, ".emm-probe")])
                info["belegt_mb"] = round(shutil.disk_usage(probe).used / 1e6)
                info["rolle"] = _json_lesen(os.path.join(probe, KENNUNG)).get("rolle")
            finally:
                self.run(["umount", probe])
        finally:
            try:
                os.rmdir(probe)
            except OSError:
                pass
        return info

    def formatieren(self, geraet, groesse_b, rolle, wort):
        if wort != anf.BESTAETIGUNG:
            raise OSError("Die Bestätigung fehlt")
        self._formatierziel(geraet, groesse_b)
        if self.eingehaengt(self.orte[rolle]) is not None:
            raise OSError("Für diese Aufgabe ist schon ein Stick in Betrieb; bitte erst „Entfernen“")
        self.run(["mkfs.ext4", "-F", "-q", "-L", "emm-" + rolle, geraet], timeout=1800)
        self.run(["udevadm", "settle"])
        uuid = self.run(["blkid", "-s", "UUID", "-o", "value", geraet]).strip()
        if not anf.UUID.match(uuid):
            raise OSError("Nach dem Formatieren ist keine Kennung lesbar")
        self.einrichten(uuid, rolle)

    def einrichten(self, uuid, rolle):
        if not any(l["uuid"] == uuid and l["verwendbar"] for l in self.laufwerke()):
            raise OSError("Dieses Laufwerk kann nicht verwendet werden")
        probe = tempfile.mkdtemp(prefix="emm-usb-")
        try:
            self.run(["mount", "UUID=" + uuid, probe])
            try:
                inhalt = [n for n in os.listdir(probe) if n != "lost+found"]
                kennung = _json_lesen(os.path.join(probe, KENNUNG))
                if inhalt and not kennung.get("emm"):
                    raise OSError("Auf dem Laufwerk liegen andere Dateien; bitte ein leeres nehmen")
                if kennung.get("rolle") not in (None, rolle):
                    raise OSError("Dieser Stick ist als %s eingerichtet" % ("Daten-Stick" if kennung["rolle"] == "daten" else "Sicherungs-Stick"))
                _json_schreiben(os.path.join(probe, KENNUNG), {"emm": 1, "rolle": rolle})
                for name in (("roh", "db-kopie") if rolle == "daten" else ("data",)):
                    os.makedirs(os.path.join(probe, name), exist_ok=True)
                    self._besitz(os.path.join(probe, name))
            finally:
                self.run(["umount", probe])
        finally:
            os.rmdir(probe)
        k = {r: u for r, u in _json_lesen(self.konfig).items() if r != rolle and u != uuid}
        k[rolle] = uuid
        _json_schreiben(self.konfig, k)
        self.geprueft.pop(rolle, None)
        self.defekt.pop(rolle, None)

    def entfernen(self, rolle):
        k = _json_lesen(self.konfig)
        k.pop(rolle, None)
        _json_schreiben(self.konfig, k)
        self.betrieb(sofort=True)                       # zuerst schreiben alle wieder woanders hin
        if self.eingehaengt(self.orte[rolle]) is not None:
            self._aushaengen(self.orte[rolle])

    def einspielen(self):
        """Konfiguration, Berichte, Tageswerte und Datenbank vom Sicherungs-Stick zurückholen. Das bisherige bleibt als `.vor-einspielen` liegen."""
        quelle = os.path.join(self.orte["sicherung"], "data")
        if self.eingehaengt(self.orte["sicherung"]) is None or not os.path.isdir(os.path.join(quelle, "konfig")):
            raise OSError("Auf dem Sicherungs-Stick liegt keine Sicherung")
        dienste = [z.split()[0] for z in self.run(["systemctl", "list-units", "emm-*", "--state=active", "--no-legend", "--plain"]).splitlines() if z.strip()]
        dienste = [d for d in dienste if d != "emm-update.service"]
        if dienste:
            self.run(["systemctl", "stop"] + dienste)
        try:
            ziele = []
            for name in ("konfig", "bericht", "statistik"):
                if not os.path.isdir(os.path.join(quelle, name)):
                    continue
                ziel = os.path.join(self.daten, name)
                if os.path.isdir(ziel):
                    shutil.rmtree(ziel + ".vor-einspielen", ignore_errors=True)
                    os.replace(ziel, ziel + ".vor-einspielen")
                shutil.copytree(os.path.join(quelle, name), ziel)
                ziele.append(ziel)
            if os.path.isdir(os.path.join(quelle, "db")):
                from emm.betrieb import archiv
                archiv.einspielen(self.daten, os.path.join(quelle, "db"), ausgabe=lambda t: None)
                ziele.append(os.path.join(self.daten, "db"))
            if self.run is _run and ziele:
                self.run(["chown", "-R", "%s:%s" % (BESITZER[0], BESITZER[0])] + ziele)
        finally:
            if dienste:
                self.run(["systemctl", "start"] + dienste)

    # ---- laufender Betrieb ----
    def _stick(self, rolle, uuid):
        """"ok", "fehlt", "voll" oder "fehler"; hängt den Stick bei Bedarf ein und wieder aus."""
        ort = self.orte[rolle]
        optionen = self.eingehaengt(ort)
        if not self.vorhanden(uuid):
            if optionen is not None:
                self._aushaengen(ort)
            self.defekt.pop(rolle, None)
            self.geprueft.pop(rolle, None)
            return "fehlt"
        if rolle in self.defekt:                        # erst nach Ab- und Anstecken neu versuchen
            return self.defekt[rolle]
        try:
            if optionen is None:
                os.makedirs(ort, exist_ok=True)
                self.run(["mount", "-o", "noatime,nodev,nosuid,noexec", "UUID=" + uuid, ort])
                optionen = self.eingehaengt(ort) or []
                self.geprueft.pop(rolle, None)
            if "ro" in optionen:
                raise OSError("nur noch lesbar")
            if shutil.disk_usage(ort).free < MINDEST_FREI_B:
                return "voll"
            if self.jetzt() - self.geprueft.get(rolle, -PROBE_ALLE_S) >= PROBE_ALLE_S:
                with open(os.path.join(ort, ".emm-probe"), "w") as f:
                    f.write("x")
                    f.flush()
                    os.fsync(f.fileno())
                self.geprueft[rolle] = self.jetzt()
        except OSError:
            self.defekt[rolle] = "fehler"
            return "fehler"
        return "ok"

    def betrieb(self, sofort=False):
        """Sticks prüfen und in `/run/emm/speicher.json` festlegen, wohin die Rohwerte geschrieben werden."""
        if not sofort and self.jetzt() - self.zuletzt < TAKT_S:
            return
        self.zuletzt = self.jetzt()
        try:
            from emm.kern import speicherbetrieb
        except ImportError:
            return
        k = _json_lesen(self.konfig)
        sticks = {r: self._stick(r, k[r]) for r in self.orte if k.get(r)}
        if sticks.get("daten") == "ok":
            wahl = {"roh": os.path.join(self.orte["daten"], "roh"), "stunden": False}
        elif "daten" in sticks:                         # Stick ausgefallen: nicht auf die Karte ausweichen
            wahl = {"roh": speicherbetrieb.RAM_ORDNER, "stunden": True}
        else:
            wahl = speicherbetrieb.ziel(self.daten)
        status = os.path.join(self.lauf_ordner, "speicher.json")
        if wahl is None and not sticks:
            if os.path.exists(status):
                os.remove(status)
            return
        wahl = wahl or {}
        if wahl.get("roh"):
            os.makedirs(wahl["roh"], mode=0o775, exist_ok=True)
            self._besitz(wahl["roh"])
        neu = dict(wahl, stick=sticks) if sticks else wahl
        if _json_lesen(status) != neu:
            _json_schreiben(status, neu)
        elif sticks.get("daten") == "ok":               # erst einen Takt nach dem Wechsel: dann schreibt niemand mehr in den Arbeitsspeicher
            self._nachziehen(speicherbetrieb.RAM_ORDNER, wahl["roh"])

    def _nachziehen(self, ram, ziel):
        try:
            namen = [n for n in os.listdir(ram) if n.endswith(".jsonl")]
        except OSError:
            return
        for n in namen:
            quelle, dort = os.path.join(ram, n), os.path.join(ziel, n)
            try:
                with open(quelle, "rb") as ein, open(dort, "ab") as aus:
                    shutil.copyfileobj(ein, aus)
                    aus.flush()
                    os.fsync(aus.fileno())
                self._besitz(dort)
                os.remove(quelle)
            except OSError:
                return
