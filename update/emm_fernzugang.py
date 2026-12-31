#!/usr/bin/env python3
"""Fernzugang, Helfer (root): führt die Anforderungen der Oberfläche aus. Läuft im Update-Dienst (`emm_update_dienst.py`), nicht als eigener Dienst.

Was er darf, und nur das: den Schlüssel des Tunnels erzeugen, die Tunnelkonfiguration und die Firewallregeln aus einer **streng geprüften** Antwortdatei schreiben,
den Tunnel (`wg-quick@emm0`) ein- und ausschalten und alles wieder entfernen. Der private Schlüssel steht nur in `/etc/emm/fernzugang/schluessel.key` und in
`/etc/wireguard/emm0.conf` (Rechte 600, root) und taucht in keiner Ausgabe, keinem Status und keinem Protokoll auf.

Einschalten (aktivieren, antwort, einschalten) verlangt den Freigabecode (Aufruf `python3 emm_fernzugang.py code` auf dem Pi). Fünf falsche Codes sperren für zehn Minuten.
Ausschalten und Zurücksetzen gehen ohne Code. Jede Aktion kommt mit Zeit ins Protokoll `/var/lib/emm-fernzugang/protokoll.log`.
"""
import hashlib
import hmac
import os
import secrets
import shutil
import subprocess
import sys
import time
import uuid

HIER = os.path.dirname(os.path.abspath(__file__))
for kandidat in (os.path.join(HIER, "..", "regler"), "/opt/emm"):
    if os.path.isdir(os.path.join(kandidat, "emm")):
        sys.path.insert(0, kandidat)
        break
from emm.kern import fernzugang as fz                            # noqa: E402
from emm.betrieb import fernzugang as fb                         # noqa: E402
from emm.kern import speicherorte                                # noqa: E402

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"                    # ohne 0, O, 1, I
SPERRE_NACH = 5
SPERRE_S = 600
STATUS_ABSTAND_S = 15
HANDSHAKE_OK_S = 180
PBKDF_RUNDEN = 100000
PAKETE = ("wireguard-tools", "nftables")


def system_ausfuehren(args, eingabe=None, timeout=300):
    """Standardausführung: (Rückgabewert, Ausgabe). Befehle kommen nie aus der Anforderung, nur aus diesem Modul."""
    try:
        r = subprocess.run(args, input=eingabe, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def _benutzer_system(name):
    """(Heimordner, uid, gid) eines Benutzers oder None."""
    try:
        import pwd
        e = pwd.getpwnam(name)
    except (ImportError, KeyError):
        return None
    return e.pw_dir, e.pw_uid, e.pw_gid


class Fernzugang:
    def __init__(self, wurzel="", ausfuehren=None, jetzt=time.time, gui_port=80, verfuegbar=None, benutzer=None):
        w = wurzel
        self.w = w
        self.zustand = w + fb.ZUSTAND
        self.geheim = w + fb.GEHEIM
        self.wg_dir = w + "/etc/wireguard"
        self.p = fb.pfade(self.zustand)
        self.f = {"schluessel": self.geheim + "/schluessel.key", "code": self.geheim + "/code.json", "instanz": self.geheim + "/instanz_id", "antwort": self.geheim + "/antwort.json",
                  "regeln": self.geheim + "/regeln.nft", "konf": self.wg_dir + "/%s.conf" % fz.SCHNITTSTELLE, "versuche": self.zustand + "/versuche.json"}
        self.run = ausfuehren or system_ausfuehren
        self.jetzt = jetzt
        self.gui_port = gui_port
        self.verfuegbar = verfuegbar or shutil.which                  # Test: Programme vorhanden?
        self.letzter_status = 0.0
        self.benutzer = benutzer or _benutzer_system                      # Test: Benutzer und Heimordner vorgeben

    # --- Hilfen --------------------------------------------------------------------------------------------------------------------------
    def vorbereiten(self):
        os.makedirs(self.p["gui"], exist_ok=True)
        os.makedirs(self.geheim, exist_ok=True)
        try:
            os.chmod(self.geheim, 0o700)
            os.chmod(self.zustand, 0o755)
            import grp
            os.chown(self.p["gui"], 0, grp.getgrnam("emm").gr_gid)
            os.chmod(self.p["gui"], 0o775)
        except (ImportError, KeyError, OSError, AttributeError):
            pass
        if os.path.exists(self.f["code"]):
            self._marke()

    def _protokoll(self, text):
        os.makedirs(self.zustand, exist_ok=True)
        with open(self.p["protokoll"], "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self.jetzt())), text))

    def _setze(self, zustand, meldung="", **kw):
        d = {"zustand": zustand, "meldung": meldung, "zeit": int(self.jetzt())}
        d.update(kw)
        fb.schreibe(fb.status_schreibpfad(self.p["status"]), d)
        self.letzter_status = self.jetzt()

    def _schreibe_geheim(self, pfad, text):
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        alt = os.umask(0o077)
        try:
            tmp = pfad + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(tmp, 0o600)
            speicherorte.ersetze(tmp, pfad)
        finally:
            os.umask(alt)

    def _lies(self, pfad):
        try:
            with open(pfad, "r", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return None

    # --- Freigabecode --------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _normal(code):
        return "".join(c for c in str(code).upper() if c.isalnum())

    def _hash(self, code, salt):
        return hashlib.pbkdf2_hmac("sha256", self._normal(code).encode(), bytes.fromhex(salt), PBKDF_RUNDEN).hex()

    def code_neu(self):
        """Erzeugt einen neuen Freigabecode, speichert nur seinen Hash und gibt ihn einmal zurück."""
        code = "".join(secrets.choice(ALPHABET) for _ in range(8))
        salt = secrets.token_hex(16)
        fb.schreibe(self.f["code"], {"salt": salt, "hash": self._hash(code, salt)})
        os.chmod(self.f["code"], 0o600)
        self._marke()
        self._protokoll("neuer Freigabecode erzeugt")
        return code[:4] + "-" + code[4:]

    def code_setzen(self, a):
        """Erstes Festlegen (noch kein Code): ohne Altcode. Ändern: nur mit dem bisherigen Code."""
        neu = self._normal(a.get("code_neu") or "")
        if len(neu) < 8:
            raise fz.FernzugangFehler("Der Freigabecode braucht mindestens 8 Buchstaben oder Ziffern.")
        vorhanden = fb.lies(self.f["code"], None)
        if vorhanden:
            self._code_pruefen(a.get("code_alt"))
        salt = secrets.token_hex(16)
        fb.schreibe(self.f["code"], {"salt": salt, "hash": self._hash(neu, salt)})
        os.chmod(self.f["code"], 0o600)
        self._marke()
        self._protokoll("Freigabecode geändert" if vorhanden else "Freigabecode festgelegt")

    def _marke(self):
        os.makedirs(self.zustand, exist_ok=True)
        with open(self.p["code_marke"], "w", encoding="utf-8") as f:
            f.write("1\n")

    def _code_pruefen(self, code):
        v = fb.lies(self.f["versuche"], {"n": 0, "bis": 0})
        if v.get("bis", 0) > self.jetzt():
            raise fz.FernzugangFehler("Zu viele falsche Codes. Gesperrt für %d Minuten." % max(1, int((v["bis"] - self.jetzt()) / 60) + 1))
        c = fb.lies(self.f["code"], None)
        if not c:
            raise fz.FernzugangFehler("Es gibt noch keinen Freigabecode. Bitte zuerst einen festlegen.")
        if hmac.compare_digest(self._hash(code or "", c["salt"]), c["hash"]):
            fb.schreibe(self.f["versuche"], {"n": 0, "bis": 0})
            return
        n = int(v.get("n", 0)) + 1
        bis = self.jetzt() + SPERRE_S if n >= SPERRE_NACH else 0
        fb.schreibe(self.f["versuche"], {"n": 0 if bis else n, "bis": bis})
        self._protokoll("falscher Freigabecode (%d von %d)" % (n, SPERRE_NACH))
        raise fz.FernzugangFehler("Der Freigabecode stimmt nicht." + (" Gesperrt für 10 Minuten." if bis else ""))

    # --- Aktionen ------------------------------------------------------------------------------------------------------------------------
    def _pakete(self):
        fehlend = [p for p, prog in (("wireguard-tools", "wg"), ("nftables", "nft")) if not self.verfuegbar(prog)]
        if not fehlend:
            return
        self._setze("arbeitet", "Pakete werden installiert: %s" % ", ".join(fehlend))
        rc, _ = self.run(["apt-get", "install", "-y", "-qq"] + fehlend)
        if rc != 0:
            raise fz.FernzugangFehler("Die Pakete %s lassen sich nicht installieren. Ist der Pi mit dem Internet verbunden?" % ", ".join(fehlend))

    def _aktiv(self):
        rc, aus = self.run(["systemctl", "is-active", "wg-quick@%s" % fz.SCHNITTSTELLE])
        return aus.strip() == "active"

    def aktivieren(self, a):
        name = fz.name_pruefen(a.get("name"))
        self._code_pruefen(a.get("code"))
        if os.path.exists(self.f["konf"]):
            raise fz.FernzugangFehler("Der Fernzugang ist schon eingerichtet. Zum Neubeginn zuerst „Zurücksetzen“.")
        self._pakete()
        if not os.path.exists(self.f["schluessel"]):
            rc, privat = self.run(["wg", "genkey"])
            privat = privat.strip()
            if rc != 0 or not fz.SCHLUESSEL.match(privat):
                raise fz.FernzugangFehler("Der Schlüssel konnte nicht erzeugt werden.")
            rc, oeffentlich = self.run(["wg", "pubkey"], eingabe=privat + "\n")
            if rc != 0 or not fz.SCHLUESSEL.match(oeffentlich.strip()):
                raise fz.FernzugangFehler("Der öffentliche Schlüssel konnte nicht berechnet werden.")
            self._schreibe_geheim(self.f["schluessel"], privat + "\n")
            self._schreibe_geheim(self.geheim + "/oeffentlich.key", oeffentlich.strip() + "\n")
        instanz = self._lies(self.f["instanz"])
        if not instanz:
            instanz = str(uuid.uuid4())
            self._schreibe_geheim(self.f["instanz"], instanz + "\n")
        oeff = self._lies(self.geheim + "/oeffentlich.key")
        text = fz.beitritt_text(instanz, name, oeff)
        fb.schreibe(self.p["beitritt"], {"text": text})
        self._protokoll("aktiviert: Schlüssel und Beitrittsdatei bereit (Name %s)" % name)
        self._setze("schluessel_bereit", "Die Beitrittsdatei ist bereit. Schicken Sie sie Ihrem Betreuer und spielen Sie seine Antwortdatei ein.", name=name, instanz=instanz)

    def antwort(self, a):
        self._code_pruefen(a.get("code"))
        antw = fz.antwort_lesen(a.get("text"))
        privat = self._lies(self.f["schluessel"])
        if not privat:
            raise fz.FernzugangFehler("Es gibt noch keinen Schlüssel. Zuerst den Fernzugang aktivieren.")
        if antw["ssh_benutzer"] and not self.benutzer(antw["ssh_benutzer"]):
            raise fz.FernzugangFehler("Den Benutzer „%s“ gibt es auf diesem Gerät nicht." % antw["ssh_benutzer"])
        self._schreibe_geheim(self.f["regeln"], fz.firewall_regeln(antw, gui_port=self.gui_port))
        self._schreibe_geheim(self.f["konf"], fz.wg_konfiguration(privat, antw, self.f["regeln"]))
        fb.schreibe(self.f["antwort"], antw)
        os.chmod(self.f["antwort"], 0o600)
        self._protokoll("Antwortdatei eingespielt: %s, Zugriff nur von %s" % (antw["endpoint"], ", ".join(antw["erlaubt"])))
        self._starten()

    def _starten(self):
        rc, aus = self.run(["systemctl", "enable", "--now", "wg-quick@%s" % fz.SCHNITTSTELLE])
        if rc != 0:
            self.run(["systemctl", "disable", "--now", "wg-quick@%s" % fz.SCHNITTSTELLE])
            self._protokoll("Tunnel startet nicht")
            raise fz.FernzugangFehler("Der Tunnel startet nicht. Prüfen Sie Endpoint und Schlüssel in der Antwortdatei.")
        self._protokoll("Tunnel eingeschaltet")
        self._ssh_eintragen()
        self._setze("verbinde", "Der Tunnel ist eingeschaltet; es wird auf die Verbindung gewartet.")

    def einschalten(self, a):
        self._code_pruefen(a.get("code"))
        if not os.path.exists(self.f["konf"]):
            raise fz.FernzugangFehler("Es gibt noch keine Tunnelkonfiguration. Zuerst die Antwortdatei einspielen.")
        self._starten()

    def _ssh_pfad(self, antw):
        b = self.benutzer(antw.get("ssh_benutzer") or "") if antw.get("ssh_benutzer") else None
        return (b[0] + "/.ssh/authorized_keys", b[1], b[2]) if b else None

    def _ssh_lesen_ohne_unsere(self, pfad):
        try:
            with open(pfad, "r", encoding="utf-8") as f:
                zeilen = f.read().splitlines()
        except OSError:
            return []
        return [z for z in zeilen if not (z.split() and z.split()[-1].startswith(fz.MARKE))]

    def _ssh_schreiben(self, pfad, uid, gid, zeilen):
        ordner = os.path.dirname(pfad)
        neu = not os.path.isdir(ordner)
        os.makedirs(ordner, exist_ok=True)
        tmp = pfad + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(zeilen) + ("\n" if zeilen else ""))
        os.chmod(tmp, 0o600)
        try:
            os.chown(tmp, uid, gid)
            if neu:
                os.chown(ordner, uid, gid)
                os.chmod(ordner, 0o700)
        except (AttributeError, OSError):
            pass
        speicherorte.ersetze(tmp, pfad)

    def _ssh_eintragen(self):
        antw = fb.lies(self.f["antwort"], {}) or {}
        p = self._ssh_pfad(antw)
        if not p or not antw.get("ssh_schluessel"):
            return
        self._ssh_schreiben(p[0], p[1], p[2], self._ssh_lesen_ohne_unsere(p[0]) + fz.ssh_zeilen(antw))
        self._protokoll("SSH-Schlüssel eingetragen für %s (%d, nur von %s)" % (antw["ssh_benutzer"], len(antw["ssh_schluessel"]), ", ".join(antw["erlaubt"])))

    def _ssh_entfernen(self):
        antw = fb.lies(self.f["antwort"], {}) or {}
        p = self._ssh_pfad(antw)
        if not p or not os.path.exists(p[0]):
            return
        rest = self._ssh_lesen_ohne_unsere(p[0])
        try:
            with open(p[0], "r", encoding="utf-8") as f:
                vorher = f.read().splitlines()
        except OSError:
            return
        if rest != vorher:
            self._ssh_schreiben(p[0], p[1], p[2], rest)
            self._protokoll("SSH-Schlüssel entfernt für %s" % antw["ssh_benutzer"])

    def abschalten(self, a=None):
        self._ssh_entfernen()
        self.run(["systemctl", "disable", "--now", "wg-quick@%s" % fz.SCHNITTSTELLE])
        self.run(["nft", "delete", "table", "inet", "emm_fernzugang"])
        self._protokoll("Tunnel ausgeschaltet")
        if os.path.exists(self.f["konf"]):
            self._setze("ausgeschaltet", "Der Fernzugang ist ausgeschaltet. Niemand kann sich verbinden.")
        else:
            self._setze("schluessel_bereit" if os.path.exists(self.f["schluessel"]) else "aus", "Der Fernzugang ist ausgeschaltet.")

    def zuruecksetzen(self, a=None):
        self.abschalten()
        for k in ("konf", "schluessel", "antwort", "regeln", "instanz"):
            try:
                os.remove(self.f[k])
            except OSError:
                pass
        for n in (self.geheim + "/oeffentlich.key", self.p["beitritt"]):
            try:
                os.remove(n)
            except OSError:
                pass
        self._protokoll("zurückgesetzt: Schlüssel und Konfiguration gelöscht")
        self._setze("aus", "Der Fernzugang ist zurückgesetzt. Schlüssel und Konfiguration sind gelöscht.")

    # --- Status und Durchlauf ------------------------------------------------------------------------------------------------------------
    def status_aktualisieren(self):
        if not os.path.exists(self.f["konf"]):
            return
        antw = fb.lies(self.f["antwort"], {}) or {}
        gemeinsam = {"endpoint": antw.get("endpoint"), "adresse": (antw.get("adresse") or "").split("/")[0], "erlaubt": [x.split("/")[0] for x in antw.get("erlaubt", [])]}
        if not self._aktiv():
            self._setze("ausgeschaltet", "Der Fernzugang ist ausgeschaltet. Niemand kann sich verbinden.", **gemeinsam)
            return
        rc, aus = self.run(["wg", "show", fz.SCHNITTSTELLE, "listen-port"])
        if rc == 0 and aus.strip().isdigit():
            gemeinsam["wg_port"] = int(aus.strip())                # für die Portübersicht der Oberfläche
        rc, aus = self.run(["wg", "show", fz.SCHNITTSTELLE, "latest-handshakes"])
        alter = None
        for z in aus.splitlines():
            t = z.split()
            if len(t) == 2 and t[1].isdigit() and int(t[1]) > 0:
                alter = int(self.jetzt()) - int(t[1])
        if alter is not None and alter <= HANDSHAKE_OK_S:
            self._setze("verbunden", "Verbunden, letzter Austausch vor %d s." % alter, handshake_s=alter, **gemeinsam)
        else:
            self._setze("nicht_verbunden", "Der Tunnel ist eingeschaltet, aber der Server antwortet nicht." if alter is None else "Der letzte Austausch ist %d s her." % alter,
                        handshake_s=alter, **gemeinsam)

    def durchlauf(self):
        a = fb.lies(self.p["anforderung"], None)
        if a is not None or os.path.exists(self.p["anforderung"]):
            try:
                os.remove(self.p["anforderung"])
            except OSError:
                pass
            art = (a or {}).get("art")
            try:
                if art not in fb.ARTEN:
                    raise fz.FernzugangFehler("Unbekannte Anforderung")
                getattr(self, art)(a)
            except fz.FernzugangFehler as e:
                self._protokoll("abgelehnt (%s): %s" % (art, e))
                alt = fb.lies(fb.status_lesepfad(self.p["status"]), {"zustand": "aus"})
                alt["letzter_fehler"] = str(e)
                alt["zeit"] = int(self.jetzt())
                if alt.get("zustand") == "arbeitet":
                    alt["zustand"] = "aus"
                fb.schreibe(fb.status_schreibpfad(self.p["status"]), alt)
            else:
                s = fb.lies(fb.status_lesepfad(self.p["status"]), {})
                s.pop("letzter_fehler", None)
                fb.schreibe(fb.status_schreibpfad(self.p["status"]), s)
            return
        if self.jetzt() - self.letzter_status >= STATUS_ABSTAND_S:
            self.letzter_status = self.jetzt()
            self.status_aktualisieren()


if __name__ == "__main__":
    f = Fernzugang()
    befehl = sys.argv[1] if len(sys.argv) > 1 else ""
    if os.geteuid() != 0:
        sys.exit("Bitte als root ausführen (sudo).")
    if befehl == "code":
        f.vorbereiten()
        print("Freigabecode für den Fernzugang: %s" % f.code_neu())
        print("Er gilt, bis ein neuer erzeugt wird. Geben Sie ihn in den Einstellungen von EMM (Reiter Fernzugang) ein.")
    elif befehl == "abschalten":
        f.abschalten()
        print("Fernzugang ausgeschaltet.")
    else:
        print("Aufruf: emm_fernzugang.py code | abschalten")
