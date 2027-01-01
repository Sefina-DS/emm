#!/usr/bin/env python3
"""emm-update als Dienst (Release-Plan R1.8): nimmt Anforderungen der Oberfläche entgegen, prüft auf neue Versionen und spielt sie ein.

Läuft als root, ein Durchlauf alle `TAKT_S` Sekunden. Die Oberfläche (Benutzer emm) darf nur Dateien in `/var/lib/emm-update/gui` schreiben.
Die Quelle der Archive ist austauschbar (`Quelle`): vorerst der Ordner `/var/lib/emm-update/bereit` (dort abgelegte `emm-<version>.tar.gz` mit `.sha256`),
später der Abruf von GitHub-Releases (R1.7).

Sperren: Dateien `/run/emm/sperre/<name>.json` mit `{"grund": ..., "ts": ...}`, jünger als `SPERRE_MAX_S`, verbieten Einspielen und Zurückrollen.
"""
import glob
import json
import subprocess
import os
import re
import signal
import sys
import time

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
for kandidat in (os.path.join(HIER, "..", "regler"), "/opt/emm"):                 # Quellbaum (Tests, Export) vor der Installation
    if os.path.isdir(os.path.join(kandidat, "emm")):
        sys.path.insert(0, kandidat)
        break
import emm_update as eu                                          # noqa: E402
import quelle_github as qg                                       # noqa: E402
from emm import version as ver                                   # noqa: E402
from emm.betrieb import aktualisierung as akt                    # noqa: E402

TAKT_S = 5
LEBENSZEICHEN_ALLE_S = 60
PRUEF_ABSTAND_S = 6 * 3600
SPERRE_DIR = "/run/emm/sperre"
SPERRE_MAX_S = 120
ARCHIV = re.compile(r"^emm-(.+)\.tar\.gz$")


class Quelle:
    """Archive aus einem Ordner. `pruefen(kanal)` gibt die neueste erlaubte Version als `{"version", "archiv", "summe", "aenderungen"}` oder None zurück."""

    def __init__(self, ordner):
        self.ordner = ordner

    def pruefen(self, kanal):
        beste = None
        for f in glob.glob(os.path.join(self.ordner, "emm-*.tar.gz")):
            m = ARCHIV.match(os.path.basename(f))
            try:
                v = m.group(1)
                ver.zerlege(v)
            except (AttributeError, ValueError):
                continue
            if not ver.kanal_erlaubt(v, kanal) or (beste and not ver.ist_neuer(v, beste["version"])):
                continue
            summe = None
            try:
                with open(f + ".sha256", encoding="utf-8") as fh:
                    summe = fh.read().split()[0]
            except (OSError, IndexError):
                pass
            beste = {"version": v, "archiv": f, "summe": summe, "aenderungen": []}
        return beste

    def beschaffen(self, fund):
        return fund["archiv"], fund.get("summe")


def sperrgrund(verzeichnis=SPERRE_DIR, jetzt=None):
    t = jetzt if jetzt is not None else time.time()
    for f in sorted(glob.glob(os.path.join(verzeichnis, "*.json"))):
        d = akt._lies(f, None)
        if d and t - float(d.get("ts", 0)) <= SPERRE_MAX_S:
            return str(d.get("grund") or os.path.basename(f))
    return None


def vorbereiten(zdir, gruppe="emm"):
    """Legt den Zustandsordner an; `gui` ist für die Oberfläche beschreibbar."""
    p = akt._pfade(zdir)
    os.makedirs(p["gui"], exist_ok=True)
    os.chmod(zdir, 0o755)
    try:
        import grp                                                   # nur unter Linux vorhanden
        os.chown(p["gui"], 0, grp.getgrnam(gruppe).gr_gid)
        os.chmod(p["gui"], 0o775)
    except (ImportError, KeyError, PermissionError, AttributeError, OSError):
        pass


def lastautomatik_einschalten(daten, run=None):
    """Ist die Automatik in der Oberfläche eingeschaltet und gibt es Lasten, der Dienst aber aus, wird er eingeschaltet (niemand muss dafür an die Kommandozeile)."""
    def lies(name):
        try:
            with open(os.path.join(daten, "konfig", name), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}
    if lies("lasttreiber.json").get("aktiv") is not True or not lies("lasten.json").get("lasten"):
        return False
    run = run or (lambda b: subprocess.run(b, capture_output=True, timeout=60).returncode)
    if run(["systemctl", "is-active", "--quiet", "emm-lastautomatik.service"]) == 0:
        return False
    run(["systemctl", "enable", "--now", "emm-lastautomatik.service"])
    return True


# Geräte über HTTP: Bauart in anlage.json -> (Verbindung, Treiber, Zeitgrenze in s)
# Der Stick darf schreiben (Leistung begrenzen); ob EMM es tut, entscheidet die Freigabe je Gerät in anlage.json.
HTTP_VERBINDUNGEN = {"opendtu": ("opendtu-http-01", "hoymiles", 3.0, "true"), "http-stick": ("stick-http-01", "growatt", 4.0, "true"),
                    "anker-cloud": ("anker-cloud-01", "anker", 10.0, "false")}
# Cloud-Verbindungen fragen seltener (die Cloud selbst höchstens einmal je Minute, die Werte dazwischen kommen aus dem Zwischenspeicher)
HTTP_INTERVALL = {"anker-cloud": 30}


MARKE = "# Von EMM angelegt"


def http_dienste_einschalten(daten, ordner="/etc/emm/kommunikator", run=None):
    """Gibt es ein eingerichtetes HTTP-Gerät, dessen Abfragedienst aus ist, wird die Verbindung angelegt (eine vorhandene Datei bleibt unverändert) und der Dienst
    eingeschaltet. Gibt die Namen der eingeschalteten Verbindungen zurück."""
    try:
        with open(os.path.join(daten, "konfig", "anlage.json"), encoding="utf-8") as f:
            arten = {w.get("art") for w in json.load(f).get("wechselrichter", []) if isinstance(w, dict)}
    except (OSError, ValueError, AttributeError):
        return []
    run = run or (lambda b: subprocess.run(b, capture_output=True, timeout=60).returncode)
    erg = []
    for art, (name, treiber, grenze, schreiben) in HTTP_VERBINDUNGEN.items():
        if art not in arten:
            continue
        dienst = "emm-kommunikator@%s.service" % name
        pfad = os.path.join(ordner, name + ".toml")
        soll = ('%s: nur diese Datei pflegt EMM. Die Geräte stehen in anlage.json.\ntransport = "http-rpc"\ntreiber = "%s"\nintervall_s = %d\ntimeout_s = %.1f\n'
                'arbeiter = 4\nschreiben = %s\n%s\n[quellen]\nanlage = "%s"\n' % (MARKE, treiber, HTTP_INTERVALL.get(art, 5), grenze, schreiben, "zaehlerausgang = true\n" if art == "opendtu" else "",
                                                                              os.path.join(daten, "konfig", "anlage.json").replace("\\", "/")))
        try:
            with open(pfad, encoding="utf-8") as f:
                alt = f.read()
        except OSError:
            alt = None
        neu = alt is None or (alt.startswith("# Von EMM angelegt") and alt != soll)          # von Hand geänderte Dateien bleiben
        if neu:
            os.makedirs(ordner, exist_ok=True)
            with open(pfad, "w", encoding="utf-8") as f:
                f.write(soll)
            os.chmod(pfad, 0o644)
        laeuft = run(["systemctl", "is-active", "--quiet", dienst]) == 0
        if laeuft and not neu:
            continue
        run(["systemctl", "restart", dienst] if laeuft else ["systemctl", "enable", "--now", dienst])
        erg.append(name)
    return erg


def modbus_dienst_einschalten(daten, ordner="/etc/emm/kommunikator", run=None):
    """Wie `http_dienste_einschalten` für Modbus-TCP-Zähler (Netzzähler, Zähler im Haus, Erzeuger und Akkus hinter einem Gateway): ein Dienst für alle. Er liest nur;
    was gelesen wird, steht in `anlage.json`. Eine von Hand angelegte Datei bleibt. Gibt die Namen der eingeschalteten Verbindungen zurück."""
    def lies(name):
        try:
            with open(os.path.join(daten, "konfig", name), encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}
    a = lies("anlage.json")
    noetig = bool(a.get("modbus_zaehler")) or any(isinstance(w, dict) and w.get("art") == "modbus-zaehler" for w in a.get("wechselrichter") or [])
    if not noetig:
        return []
    run = run or (lambda b: subprocess.run(b, capture_output=True, timeout=60).returncode)
    name = "em24-tcp-01"
    dienst = "emm-kommunikator@%s.service" % name
    pfad = os.path.join(ordner, name + ".toml")
    soll = ('%s: nur diese Datei pflegt EMM. Die Zähler stehen in anlage.json. NUR LESEN.\ntransport = "modbus-tcp"\ntreiber = "gavazzi"\nintervall_s = 5\ntimeout_s = 2.0\n'
            '\n[quellen]\nanlage = "%s"\n' % (MARKE, os.path.join(daten, "konfig", "anlage.json").replace("\\", "/")))
    try:
        with open(pfad, encoding="utf-8") as f:
            alt = f.read()
    except OSError:
        alt = None
    neu = alt is None or (alt.startswith(MARKE) and alt != soll)
    if neu:
        os.makedirs(ordner, exist_ok=True)
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(soll)
        os.chmod(pfad, 0o644)
    laeuft = run(["systemctl", "is-active", "--quiet", dienst]) == 0
    if laeuft and not neu:
        return []
    run(["systemctl", "restart", dienst] if laeuft else ["systemctl", "enable", "--now", dienst])
    return [name]


def zugaenge_ordner(daten, benutzer="emm"):
    """Legt `<daten>/zugaenge` (Anmeldung, Gerätezugänge) an und gibt ihn dem Dienstbenutzer. Der Datenordner gehört auf manchen Anlagen root: dann kann die Oberfläche
    den Ordner nicht selbst anlegen und niemand kann sich anmelden."""
    if not os.path.isdir(daten):
        return False
    ordner = os.path.join(daten, "zugaenge")
    try:
        os.makedirs(ordner, mode=0o700, exist_ok=True)
        import pwd                                                   # nur unter Linux vorhanden
        e = pwd.getpwnam(benutzer)
        os.chown(ordner, e.pw_uid, e.pw_gid)
        os.chmod(ordner, 0o700)
    except (ImportError, KeyError, AttributeError):
        pass
    except OSError as ex:
        sys.stderr.write("Ordner für Zugänge: %s\n" % ex)
        return False
    return True


class Dienst:
    def __init__(self, zdir=None, einstellungen_pfad=None, quelle=None, pfade=None, sc=None, jetzt=time.time, einspielen=None, zurueckrollen=None, sperre=None):
        self.zdir = zdir or akt.ZUSTANDSDIR
        self.epfad = einstellungen_pfad
        self.p = akt._pfade(self.zdir)
        self.pfade = pfade or eu.Pfade()
        self.quelle = quelle or self._standard_quelle()
        self.sc = sc or eu.Systemctl()
        self.jetzt = jetzt
        self.einspielen_fn = einspielen or eu.einspielen
        self.zurueck_fn = zurueckrollen or eu.zurueckrollen
        self.sperre = sperre or (lambda: sperrgrund(jetzt=self.jetzt()))
        self.lebenszeichen_zuletzt = 0.0
        self.letzte_pruefung = 0.0
        self.beenden = False
        self.fund = None                                              # letzter Fund mit Quelle (nicht für die Datei bestimmt)

    def _standard_quelle(self):
        quellen = [Quelle(self.zdir + "/bereit")]
        if self.pfade.repo:
            try:
                quellen.append(qg.GitHubQuelle(self.pfade.repo, self.zdir + "/bereit", self.pfade.token_datei, self.pfade.api))
            except qg.QuellenFehler:
                pass
        return qg.Mehrere(quellen)

    def lebenszeichen(self):
        """Höchstens alle `LEBENSZEICHEN_ALLE_S` (schont die SD-Karte); die Oberfläche erlaubt das Dreifache."""
        if self.jetzt() - self.lebenszeichen_zuletzt < LEBENSZEICHEN_ALLE_S:
            return
        self.lebenszeichen_zuletzt = self.jetzt()
        akt._schreibe(akt.dienst_schreibpfad(self.p["dienst"]), {"ts": self.jetzt(), "version": ver.lese()})

    def pruefen(self, e):
        kanal = akt.kanal_wirksam(e)
        self.letzte_pruefung = self.jetzt()
        if kanal is None:
            return
        fund = self.quelle.pruefen(kanal)
        fehler = getattr(self.quelle, "fehler", None)
        akt._schreibe(self.p["pruefung"], {"ts": self.jetzt(), "ok": fehler is None, "fehler": fehler, "kanal": kanal})
        self.fund = fund
        if fund:
            akt._schreibe(self.p["verfuegbar"], {"version": fund["version"], "summe": fund.get("summe"), "aenderungen": fund.get("aenderungen", []),
                                                  "geprueft": self.jetzt(), "kanal": ver.kanal(fund["version"])})
        elif fehler is None:                                           # ein Fehler beim Abruf lässt die zuletzt gefundene Version stehen
            try:
                os.remove(self.p["verfuegbar"])
            except OSError:
                pass

    def _lauf(self, art, an):
        if an:
            akt._schreibe(self.p["lauf"], {"laeuft": True, "art": art, "seit": self.jetzt(), "ts": self.jetzt()})
        else:
            try:
                os.remove(self.p["lauf"])
            except OSError:
                pass

    def einspielen(self, version_gewollt=None):
        v = akt._lies(self.p["verfuegbar"], None)
        if not v or (version_gewollt and v.get("version") != version_gewollt):
            self._status("abgelehnt", fehler="Die angeforderte Version ist nicht mehr die gefundene")
            return
        grund = self.sperre()
        if grund:
            self._status("abgelehnt", nach=v["version"], fehler="Gesperrt: %s" % grund)
            return
        self._lauf("einspielen", True)
        try:
            if not self.fund or self.fund.get("version") != v["version"]:         # nach einem Neustart des Dienstes: Fund neu holen
                self.pruefen(akt.lade(self.epfad))
            if not self.fund or self.fund.get("version") != v["version"]:
                self._status("abgelehnt", nach=v["version"], fehler="Die Version ist in den Quellen nicht mehr zu finden")
                return
            try:
                archiv, summe = self.quelle.beschaffen(self.fund)
            except qg.QuellenFehler as ex:
                self._status("abgelehnt", nach=v["version"], fehler="Herunterladen fehlgeschlagen: %s" % ex)
                return
            r = self.einspielen_fn(archiv, p=self.pfade, sc=self.sc, summe=summe, erwartet=v["version"], sperre=self.sperre, ausgabe=lambda t: None)
        finally:
            self._lauf("einspielen", False)
        if r.get("selbst_neu"):
            self.beenden = True                                      # eigene Dateien wurden ersetzt: systemd startet den Dienst neu
        if r.get("ergebnis") == "ok":
            self.fund = None
            try:
                os.remove(self.p["verfuegbar"])
            except OSError:
                pass

    def zurueckrollen(self):
        grund = self.sperre()
        if grund:
            self._status("abgelehnt", fehler="Gesperrt: %s" % grund)
            return
        alt = eu.lese_version(os.path.join(self.pfade.opt, "emm", "VERSION"))
        self._lauf("zurueckrollen", True)
        try:
            stand = self.zurueck_fn(self.pfade, self.sc, ausgabe=lambda t: None)
            neu = eu.lese_version(os.path.join(self.pfade.opt, "emm", "VERSION"))
            self._status("ok", von=alt, nach=neu, art="zurueckrollen", stand=os.path.basename(stand))
        except eu.UpdateFehler as ex:
            self._status("abgelehnt", fehler=str(ex), art="zurueckrollen")
        finally:
            self._lauf("zurueckrollen", False)

    def _status(self, ergebnis, **kw):
        d = {"zeit": eu.jetzt_text(self.jetzt()), "ergebnis": ergebnis}
        d.update(kw)
        akt._schreibe(self.p["status"], d)

    def durchlauf(self):
        self.lebenszeichen()
        e = akt.lade(self.epfad)
        a = akt.anforderung_nehmen(self.zdir)
        if a:
            if a["art"] == "pruefen":
                self.pruefen(e)
            elif a["art"] == "einspielen":
                self.einspielen(a.get("version"))
            elif a["art"] == "zurueckrollen":
                self.zurueckrollen()
            return
        if e["modus"] == "aus":
            return
        if self.jetzt() - self.letzte_pruefung >= PRUEF_ABSTAND_S:
            self.pruefen(e)
        if e["modus"].startswith("auto_") and akt.im_fenster(e, self.jetzt()):
            v = akt._lies(self.p["verfuegbar"], None)
            if v and ver.ist_neuer(v["version"], eu.lese_version(os.path.join(self.pfade.opt, "emm", "VERSION"))) and ver.kanal_erlaubt(v["version"], akt.kanal_wirksam(e)):
                if not self.sperre():
                    self.einspielen(v["version"])

    def schleife(self):
        vorbereiten(self.zdir)
        zugaenge_ordner(self.pfade.daten)
        fern = None
        try:                                                          # der Fernzugang ist ein Zusatz: sein Fehler darf das Aktualisieren nie stören
            from emm_fernzugang import Fernzugang
            fern = Fernzugang(gui_port=self.pfade.gui_port)
            fern.vorbereiten()
        except Exception as ex:
            sys.stderr.write("Fernzugang nicht verfügbar: %s: %s\n" % (type(ex).__name__, ex))
        verb = None
        try:                                                          # ebenso die RS485-Verbindungen (nur aktiv mit Schalter /etc/emm/verbindungen.json)
            from emm_verbindungen import Verbindungen
            verb = Verbindungen()
        except Exception as ex:
            sys.stderr.write("Verbindungen nicht verfügbar: %s: %s\n" % (type(ex).__name__, ex))
        platz = None
        try:                                                          # Datenspeicher auf ein USB-Laufwerk legen (auf Anforderung der Oberfläche)
            from emm_speicher import Speicher
            platz = Speicher(self.zdir)
        except Exception as ex:
            sys.stderr.write("Datenspeicher nicht verfügbar: %s: %s\n" % (type(ex).__name__, ex))
        geprueft = verbunden = 0.0
        journal = None
        try:                                                          # Warnungen und Fehler vom Arbeitsspeicher auf den Stick
            from emm_journal import Auszug
            journal = Auszug()
            signal.signal(signal.SIGTERM, lambda *_: setattr(self, "beenden", True))
        except Exception as ex:
            sys.stderr.write("Journal-Auszug nicht verfügbar: %s: %s\n" % (type(ex).__name__, ex))
        while not self.beenden:
            try:
                if journal is not None:
                    journal.faellig()
                if time.monotonic() - geprueft >= 30:
                    geprueft = time.monotonic()
                    lastautomatik_einschalten(self.pfade.daten)
                if time.monotonic() - verbunden >= 5:               # ein eben eingebundenes Gerät soll nicht lange ohne Werte stehen
                    verbunden = time.monotonic()
                    http_dienste_einschalten(self.pfade.daten)
                    modbus_dienst_einschalten(self.pfade.daten)
                if platz is not None:
                    platz.durchlauf()
                    platz.betrieb()
                self.durchlauf()
            except Exception as ex:                                   # der Dienst darf nie sterben
                sys.stderr.write("Durchlauf fehlgeschlagen: %s: %s\n" % (type(ex).__name__, ex))
            if fern is not None:
                try:
                    fern.durchlauf()
                except Exception as ex:
                    sys.stderr.write("Fernzugang fehlgeschlagen: %s: %s\n" % (type(ex).__name__, ex))
            if verb is not None:
                try:
                    verb.durchlauf()
                except Exception as ex:
                    sys.stderr.write("Verbindungen fehlgeschlagen: %s: %s\n" % (type(ex).__name__, ex))
            time.sleep(TAKT_S)


if __name__ == "__main__":
    Dienst().schleife()
