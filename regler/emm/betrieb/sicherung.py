"""EMM-Sicherung: überträgt die Daten einer Anlage auf eine Synology-NAS (File Station Web-API, per QuickConnect oder eigener Adresse).

Der Pi schiebt, die NAS nimmt nur an. Übertragen wird, was neu oder geändert ist (Größe oder Änderungszeit anders als beim letzten erfolgreichen
Übertragen, Liste in `manifest.json`). Zielpfad auf der NAS: `<zielordner>/<anlage>/<Ordner>/<Datei>`. Es wird nie etwas auf der NAS gelöscht;
Versionen und Wiederherstellung übernehmen die Snapshots der NAS.

Nur Standardbibliothek (der Pi hat kein `requests`). Alle Zugriffe auf das Netz laufen über `Nas`; die Tests ersetzen die NAS durch einen kleinen
lokalen Server.
"""
import datetime
import http.client
import json
import os
import sqlite3
import ssl
import time
import urllib.parse
import urllib.request
import uuid
from emm.kern import stammdaten
from emm.kern import archivdb
from emm.kern import speicherorte

RETRY_S = 1800              # nach einem Fehlversuch frühestens nach so langer Zeit wieder; verdoppelt sich mit jedem weiteren
RETRY_MAX_S = 6 * 3600
CHUNK = 256 * 1024
AUS_FEHLER_STOPP = 3        # so viele Übertragungsfehler hintereinander (Netz weg): Lauf abbrechen
AUSGESCHLOSSEN = (".tmp", ".lock", ".swp")

ANMELDE_FEHLER = {
    400: "Benutzer oder Passwort falsch",
    401: "Das Konto ist deaktiviert",
    402: "Das Konto darf File Station nicht nutzen (Berechtigung fehlt)",
    403: "Die NAS verlangt einen zweiten Faktor (Zwei-Faktor-Anmeldung) für dieses Konto",
    404: "Zwei-Faktor-Anmeldung fehlgeschlagen",
    407: "Die automatische Sperre der NAS hat die Adresse des Pi gesperrt (Sicherheit -> Konto -> Automatisch sperren)",
}


class NasFehler(Exception):
    pass


class AnmeldeFehler(NasFehler):
    pass


# ---------------------------------------------------------------- Verbindung

def quickconnect_basen(qc_id, timeout=15):
    """Adressen, unter denen die NAS zu erreichen sein sollte (die beste zuerst), laut Auskunft von Synology zur QuickConnect-ID."""
    daten = json.dumps({"version": 1, "command": "get_server_info", "stop_when_error": False, "stop_when_success": False,
                        "id": "dsm_portal_https", "serverID": qc_id, "is_gofile": False, "action": 0}).encode()
    anfrage = urllib.request.Request("https://global.quickconnect.to/Serv.php", data=daten, headers={"Content-Type": "application/json"})
    try:
        antwort = json.load(urllib.request.urlopen(anfrage, timeout=timeout))
    except (OSError, ValueError) as e:
        raise NasFehler("QuickConnect nicht erreichbar: %s" % e)
    if antwort.get("errno") != 0:
        raise NasFehler("QuickConnect-ID „%s“ unbekannt (Antwort %s)" % (qc_id, antwort.get("errno")))
    basen = []
    region = (antwort.get("env") or {}).get("relay_region")
    if region:
        basen.append("https://%s.%s.quickconnect.to" % (qc_id, region))
    basen.append("https://%s.quickconnect.to" % qc_id)
    ddns = (antwort.get("server") or {}).get("ddns")
    if ddns and ddns != "NULL":
        basen.append("https://%s:5001" % ddns)
    return basen


def basen_ermitteln(konfig, bevorzugt=None, aufloesen=quickconnect_basen):
    nas = konfig["nas"]
    if nas["adresse"]:
        return [nas["adresse"].rstrip("/")]
    if not nas["quickconnect_id"]:
        raise NasFehler("Weder QuickConnect-ID noch Adresse eingetragen")
    basen = aufloesen(nas["quickconnect_id"])
    if bevorzugt and bevorzugt in basen:
        basen.remove(bevorzugt)
        basen.insert(0, bevorzugt)
    return basen


class Nas:
    """Eine angemeldete Sitzung an der File-Station-Schnittstelle."""

    def __init__(self, basen, benutzer, passwort, pruefen=True, timeout=25):
        self.basen, self.benutzer, self.passwort, self.pruefen, self.timeout = basen, benutzer, passwort, pruefen, timeout
        self.basis = None
        self.sid = None

    # -- unterste Ebene --
    def _verbindung(self, basis, timeout=None):
        timeout = timeout or self.timeout
        u = urllib.parse.urlsplit(basis)
        if u.scheme == "https":
            ctx = ssl.create_default_context()
            if not self.pruefen:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            return http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ctx)
        return http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)

    def _json(self, methode, pfad, body=None, basis=None, kopf=None):
        c = self._verbindung(basis or self.basis)
        try:
            c.request(methode, pfad, body=body, headers=kopf or {})
            r = c.getresponse()
            roh = r.read()
            if r.status in (301, 302, 307, 308) and r.getheader("Location"):
                return {"_umleitung": r.getheader("Location")}
            if r.status != 200:
                raise NasFehler("HTTP %d von der NAS" % r.status)
            try:
                return json.loads(roh)
            except ValueError:
                raise NasFehler("Antwort der NAS nicht lesbar (keine DSM-Schnittstelle?)")
        except (OSError, http.client.HTTPException) as e:
            raise NasFehler("Verbindung fehlgeschlagen: %s" % (str(e) or e.__class__.__name__))
        finally:
            c.close()

    def _pruefen(self, basis):
        pfad = "/webapi/entry.cgi?api=SYNO.API.Info&version=1&method=query&query=SYNO.API.Auth"
        for _ in range(3):
            d = self._json("GET", pfad, basis=basis)
            if "_umleitung" in d:
                u = urllib.parse.urlsplit(d["_umleitung"])
                basis = "%s://%s" % (u.scheme, u.netloc)
                continue
            if not d.get("success"):
                raise NasFehler("keine File-Station-Schnittstelle unter dieser Adresse")
            return basis
        raise NasFehler("zu viele Umleitungen")

    # -- Sitzung --
    def verbinden(self):
        fehler = []
        for b in self.basen:
            try:
                self.basis = self._pruefen(b)
                break
            except NasFehler as e:
                fehler.append("%s: %s" % (urllib.parse.urlsplit(b).hostname, e))
        else:
            raise NasFehler("NAS nicht erreichbar (%s)" % "; ".join(fehler))
        daten = urllib.parse.urlencode({"api": "SYNO.API.Auth", "version": "6", "method": "login", "account": self.benutzer,
                                        "passwd": self.passwort, "session": "FileStation", "format": "sid"})
        d = self._json("POST", "/webapi/entry.cgi", daten.encode(), kopf={"Content-Type": "application/x-www-form-urlencoded"})
        if not d.get("success"):
            code = (d.get("error") or {}).get("code")
            raise AnmeldeFehler(ANMELDE_FEHLER.get(code, "Anmeldung abgelehnt (Code %s)" % code))
        self.sid = d["data"]["sid"]
        return self.basis

    def schliessen(self):
        if not self.sid:
            return
        try:
            self._json("GET", "/webapi/entry.cgi?" + urllib.parse.urlencode({"api": "SYNO.API.Auth", "version": "6", "method": "logout",
                                                                              "session": "FileStation", "_sid": self.sid}))
        except NasFehler:
            pass
        self.sid = None

    def hochladen(self, fobj, groesse, mtime, ziel_ordner, name):
        """Überträgt genau `groesse` Bytes aus `fobj` nach `ziel_ordner/name` (legt Ordner an, überschreibt)."""
        grenze = "----emm" + uuid.uuid4().hex
        kopf = []
        for k, v in (("path", ziel_ordner), ("create_parents", "true"), ("overwrite", "true"), ("mtime", str(int(mtime * 1000)))):
            kopf.append('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (grenze, k, v))
        kopf.append('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\nContent-Type: application/octet-stream\r\n\r\n' % (grenze, name.replace('"', "_")))
        kopf = "".join(kopf).encode("utf-8")
        fuss = ("\r\n--%s--\r\n" % grenze).encode()
        pfad = "/webapi/entry.cgi?" + urllib.parse.urlencode({"api": "SYNO.FileStation.Upload", "version": "2", "method": "upload", "_sid": self.sid})
        # große Dateien: die NAS braucht nach dem Empfang noch Zeit zum Schreiben, bevor sie antwortet
        c = self._verbindung(self.basis, max(self.timeout, min(900, 60 + groesse // 50000)))
        try:
            c.putrequest("POST", pfad)
            c.putheader("Content-Type", "multipart/form-data; boundary=" + grenze)
            c.putheader("Content-Length", str(len(kopf) + groesse + len(fuss)))
            c.endheaders()
            c.send(kopf)
            rest = groesse
            while rest > 0:
                teil = fobj.read(min(CHUNK, rest))
                if not teil:
                    raise NasFehler("Datei ist während des Lesens kürzer geworden")
                c.send(teil)
                rest -= len(teil)
            c.send(fuss)
            r = c.getresponse()
            roh = r.read()
        except (OSError, http.client.HTTPException) as e:
            raise NasFehler("Übertragung fehlgeschlagen: %s" % (str(e) or e.__class__.__name__))
        finally:
            c.close()
        try:
            d = json.loads(roh)
        except ValueError:
            raise NasFehler("Antwort der NAS auf das Hochladen nicht lesbar (HTTP %d)" % r.status)
        if not d.get("success"):
            code = (d.get("error") or {}).get("code")
            raise NasFehler("NAS lehnt die Datei ab (Code %s%s)" % (code, ", keine Schreibberechtigung auf den Zielordner" if code in (407, 408, 1100, 1101) else ""))


# ---------------------------------------------------------------- Planung und Lauf

def dateien_planen(datenpfad, ordner, heute=None):
    """[(relativer Pfad mit /, absoluter Pfad, Größe, Änderungszeit)] aller zu sichernden Dateien.

    Dateien des laufenden Tages (Datum im Namen) werden übersprungen: Sie wachsen noch, werden um 00:20 komprimiert und würden sonst als
    unvollständige Kopie neben der fertigen `.gz` auf der NAS liegen bleiben. Sie kommen in der nächsten Sicherung."""
    heute = heute or datetime.date.today().isoformat()
    ergebnis = []
    quellen = []                                                 # (Ordner, Name auf der NAS oder None: Pfad unter dem Datenordner)
    for o in [x for x in ordner.split(",") if x]:
        quellen.append((os.path.join(datenpfad, o), None))
        if o == "poll":                                          # Rohwerte auf dem Daten-Stick (nicht die im Arbeitsspeicher)
            quellen += [(r, o) for r in speicherorte.roh_ordner(datenpfad)
                        if os.path.normpath(r) != os.path.normpath(speicherorte.poll_ordner(datenpfad)) and not r.replace("\\", "/").startswith("/run/")]
    for wurzel, als in quellen:
        for pfad, _, namen in os.walk(wurzel):
            for n in namen:
                if n.endswith(AUSGESCHLOSSEN) or heute in n:
                    continue
                voll = os.path.join(pfad, n)
                try:
                    st = os.stat(voll)
                except OSError:
                    continue
                rel = os.path.relpath(voll, datenpfad) if als is None else os.path.join(als, os.path.relpath(voll, wurzel))
                ergebnis.append((rel.replace(os.sep, "/"), voll, st.st_size, st.st_mtime))
    ergebnis.sort()
    return ergebnis


def manifest_lesen(pfad):
    try:
        with open(pfad, "r", encoding="utf-8") as fh:
            m = json.load(fh)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def manifest_schreiben(pfad, m):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(m, fh)
    os.replace(tmp, pfad)


def ziel(konfig, rel):
    """(Ordner auf der NAS, Dateiname) für eine Datei."""
    ordner, _, name = rel.rpartition("/")
    anlage = konfig["allgemein"]["anlage"]
    if anlage == "anlage":                               # kein eigener Name gewählt: der aus den Angaben zur Anlage
        anlage = stammdaten.ordnername(stammdaten.lesen(konfig["allgemein"].get("datenpfad", ""))["anlage"]) or anlage
    teile = [konfig["nas"]["zielordner"].rstrip("/"), anlage] + ([ordner] if ordner else [])
    return "/".join(teile), name


def lauf(konfig, nas, manifest, manifest_pfad=None, jetzt=time.time, fortschritt=None, heute=None):
    """Überträgt alles Neue oder Geänderte. `nas` ist eine verbundene Sitzung. Rückgabe: Ergebnis-Dictionary."""
    start = jetzt()
    daten, ordner = konfig["allgemein"]["datenpfad"], konfig["allgemein"]["ordner"]
    db_fehler = None
    if archivdb.monate(daten):
        # Vom Archiv geht eine saubere Kopie mit, dazu die frühere Tagesablage; beides unabhängig von der gewählten Ordnerliste.
        try:
            archivdb.sichern(daten, os.path.join(daten, "db", "sicherung"))
        except (OSError, sqlite3.Error) as e:
            db_fehler = "Datenbank: %s" % e
        ordner = ",".join([ordner, "db/sicherung", "statistik"])
    plan = dateien_planen(daten, ordner, heute)
    offen = [p for p in plan if manifest.get(p[0]) != [p[2], int(p[3])]]
    erg = {"start": start, "geplant": len(offen), "gesamt": len(plan), "hochgeladen": 0, "bytes": 0, "fehler_anzahl": 0, "fehler": [], "abgebrochen": False}
    hintereinander = 0
    for i, (rel, voll, groesse, mtime) in enumerate(offen):
        ordner, name = ziel(konfig, rel)
        try:
            with open(voll, "rb") as fh:
                nas.hochladen(fh, groesse, mtime, ordner, name)
            manifest[rel] = [groesse, int(mtime)]
            erg["hochgeladen"] += 1
            erg["bytes"] += groesse
            hintereinander = 0
        except OSError as e:
            erg["fehler_anzahl"] += 1
            erg["fehler"].append("%s: %s" % (rel, e))
        except NasFehler as e:
            erg["fehler_anzahl"] += 1
            erg["fehler"].append("%s: %s" % (rel, e))
            hintereinander += 1
            if hintereinander >= AUS_FEHLER_STOPP:
                erg["abgebrochen"] = True
                break
        if manifest_pfad and (i % 25 == 24):
            manifest_schreiben(manifest_pfad, manifest)
        if fortschritt:
            fortschritt(i + 1, len(offen))
    if manifest_pfad:
        manifest_schreiben(manifest_pfad, manifest)
    erg["fehler"] = erg["fehler"][:5]
    erg["ende"] = jetzt()
    if db_fehler:
        erg["fehler_anzahl"] += 1
        erg["fehler"] = [db_fehler] + erg["fehler"][:4]
    erg["ok"] = erg["fehler_anzahl"] == 0
    erg["meldung"] = ("%d Dateien (%.1f MB) übertragen, %d unverändert" % (erg["hochgeladen"], erg["bytes"] / 1e6, len(plan) - len(offen))
                      if erg["ok"] else "%d von %d Dateien fehlgeschlagen: %s" % (erg["fehler_anzahl"], len(offen), erg["fehler"][0] if erg["fehler"] else ""))
    return erg


def sitzung(konfig, passwort, bevorzugt=None, aufloesen=quickconnect_basen):
    """Verbundene Sitzung oder NasFehler/AnmeldeFehler."""
    if not passwort:
        raise AnmeldeFehler("Kein Passwort gespeichert")
    nas = Nas(basen_ermitteln(konfig, bevorzugt, aufloesen), konfig["nas"]["benutzer"], passwort, konfig["nas"]["zertifikat_pruefen"])
    nas.verbinden()
    return nas


def verbindung_testen(konfig, passwort, aufloesen=quickconnect_basen):
    """Meldet sich an und schreibt eine kleine Prüfdatei in den Zielordner der Anlage. Rückgabe: {ok, meldung, basis}."""
    import io
    try:
        nas = sitzung(konfig, passwort, aufloesen=aufloesen)
    except NasFehler as e:
        return {"ok": False, "meldung": str(e), "basis": None}
    try:
        inhalt = ("EMM-Verbindungstest %s\n" % datetime.datetime.now().isoformat(timespec="seconds")).encode()
        ordner, name = ziel(konfig, "_verbindungstest.txt")
        nas.hochladen(io.BytesIO(inhalt), len(inhalt), time.time(), ordner, name)
        return {"ok": True, "meldung": "Verbindung in Ordnung: Anmelden und Schreiben funktionieren.", "basis": nas.basis}
    except NasFehler as e:
        return {"ok": False, "meldung": str(e), "basis": nas.basis}
    finally:
        nas.schliessen()


# ---------------------------------------------------------------- Zeitplan

def faellig(jetzt, konfig, zustand, jetzt_angefordert):
    """'manuell', 'zeitplan' oder None. `jetzt`: Epochensekunden (Ortszeit des Pi)."""
    if jetzt_angefordert:
        return "manuell"
    if not konfig["allgemein"]["aktiv"] or zustand.get("gesperrt"):            # gesperrt: Anmeldung abgelehnt, erst nach neuem Speichern wieder
        return None
    dt = datetime.datetime.fromtimestamp(jetzt)
    if dt.strftime("%Y-%m-%d") == zustand.get("letzter_erfolg_tag"):
        return None
    if dt.strftime("%H:%M") < konfig["allgemein"]["uhrzeit"]:
        return None
    pause = min(RETRY_S * 2 ** max(0, min(zustand.get("fehlversuche") or 0, 10) - 1), RETRY_MAX_S)
    if jetzt - (zustand.get("letzter_versuch") or 0) < pause:
        return None
    return "zeitplan"
