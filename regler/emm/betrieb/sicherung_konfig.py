"""Einstellungen der EMM-Sicherung (Energy Management Monitor): Vorgaben, Prüfung, Zugangsdaten und Zustand.

Die Sicherung schiebt die Daten einer Anlage nachts auf eine Synology-NAS (File Station über QuickConnect oder eigene Adresse). Der Dienst
(`werkzeuge/sicherung/emm_sicherung.py`) und die Oberfläche (Einstellungen -> Sicherung) teilen sich diese Datei. Das Passwort steht NICHT in der
Konfiguration, sondern allein in `ZUGANG` (Rechte 600): Es wird nie angezeigt, nie protokolliert und nie mitgesichert (der Ordner `zugaenge`
gehört in keine Sicherung). Beides liegt im Datenordner, weil die Oberfläche (Benutzer `emm`) nach `/etc/emm` nicht schreiben darf. Dateien früherer
Stände unter `/etc/emm` werden gelesen, solange es im Datenordner noch keine gibt. Der Zustand liegt unter `ZUSTANDSDIR`.
"""
import base64
import copy
import ipaddress
import json
import os
import re
import zlib

from emm.kern import fernzugang
from emm.kern import stammdaten
from emm.kern import speicherorte

DATEN = "/mnt/emmdata/data"
PFAD = DATEN + "/konfig/sicherung.json"
ZUGANG = DATEN + "/zugaenge/nas.json"
ALT_PFAD = "/etc/emm/sicherung.json"
ALT_ZUGANG = "/etc/emm/zugang.json"
BEITRITT = "/var/lib/emm-fernzugang/beitritt.json"          # nur Nichtgeheimes; enthält den Namen der Instanz
ZUSTANDSDIR = "/var/lib/emm-sicherung"
ZUSTAND = ZUSTANDSDIR + "/zustand.json"
JETZT = ZUSTANDSDIR + "/jetzt"


def _f(typ, std, name, hilfe):
    return {"typ": typ, "std": std, "name": name, "hilfe": hilfe, "min": None, "max": None, "einheit": ""}


SCHEMA = [
    {"id": "allgemein", "titel": "Sicherung", "felder": [
        ("aktiv", _f("bool", False, "Jeden Tag automatisch sichern", "")),
        ("anlage", _f("name", "anlage", "Name dieser Anlage", "Unter diesem Namen liegen die Daten auf der NAS, zum Beispiel haus-mueller.")),
        ("uhrzeit", _f("zeit", "04:00", "Uhrzeit der Sicherung", "")),
        ("ordner", _f("liste", "poll,bericht,konfig", "Was gesichert wird", "poll = Messwerte, bericht = Protokolle, konfig = Einstellungen.")),
        ("datenpfad", _f("pfad", "/mnt/emmdata/data", "Speicherort auf dem Pi", "Nur ändern, wenn die Daten woanders liegen.")),
    ]},
    {"id": "nas", "titel": "Synology-NAS", "felder": [
        ("quickconnect_id", _f("qc", "", "QuickConnect-ID", "Aus der NAS: Externer Zugang, QuickConnect.")),
        ("adresse", _f("adresse", "", "Eigene Adresse (optional)", "Nur statt QuickConnect, z. B. https://name.synology.me:5001.")),
        ("benutzer", _f("benutzer", "emm-standart", "Benutzer", "Benutzer auf der NAS.")),
        ("zielordner", _f("pfad", "/EMM-Sicherung/EMM-Standart", "Zielordner", "Darunter entsteht der Ordner der Anlage.")),
        ("zertifikat_pruefen", _f("bool", True, "Zertifikat prüfen", "Nur bei eigenem Zertifikat ausschalten.")),
    ]},
]

_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_PFAD = re.compile(r"^/[A-Za-z0-9_./ -]{0,150}$")
_QC = re.compile(r"^[A-Za-z0-9-]{0,40}$")
_ZEIT = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_HOST = re.compile(r"^(https?)://([A-Za-z0-9.-]{1,100})(:(\d{1,5}))?$")


def vorgaben():
    return {g["id"]: {k: f["std"] for k, f in g["felder"]} for g in SCHEMA}


def _feld(g, k):
    return dict(next(g2 for g2 in SCHEMA if g2["id"] == g)["felder"])[k]


def _wert(f, v):
    """Prüft einen Wert gegen das Feld; gibt den bereinigten Wert zurück oder wirft ValueError mit der Meldung."""
    t = f["typ"]
    if t == "bool":
        if not isinstance(v, bool):
            raise ValueError("Ja oder Nein erwartet")
        return v
    s = str(v).strip() if v is not None else ""
    if t in ("name", "benutzer"):
        if not _NAME.match(s):
            raise ValueError("nur Buchstaben, Ziffern, _ . - (höchstens 40 Zeichen)")
    elif t == "zeit":
        if not _ZEIT.match(s):
            raise ValueError("Uhrzeit im Format HH:MM erwartet")
    elif t == "qc":
        if not _QC.match(s):
            raise ValueError("nur Buchstaben, Ziffern und Bindestrich")
    elif t == "pfad":
        if not _PFAD.match(s) or ".." in s or s.endswith("/") and len(s) > 1:
            raise ValueError("kein gültiger Pfad (beginnt mit /, ohne .. und ohne Schrägstrich am Ende)")
    elif t == "liste":
        teile = [x.strip() for x in s.split(",") if x.strip()]
        if not teile or len(teile) > 20 or not all(_NAME.match(x) for x in teile):
            raise ValueError("Ordnernamen durch Komma getrennt (nur Buchstaben, Ziffern, _ . -)")
        if any(x.lower() in ("zugaenge", ".", "..") for x in teile):
            raise ValueError("der Ordner zugaenge (Passwörter) und . oder .. werden nicht übertragen")
        return ",".join(teile)
    elif t == "adresse":
        if s:
            m = _HOST.match(s)
            if not m or (m.group(4) and not 1 <= int(m.group(4)) <= 65535):
                raise ValueError("Adresse im Format https://name:port erwartet")
            if m.group(1) == "http":
                try:
                    if not ipaddress.ip_address(m.group(2)).is_loopback:
                        raise ValueError("")
                except ValueError:
                    raise ValueError("ohne Verschlüsselung (http) ist nur die eigene Adresse 127.0.0.1 erlaubt")
    return s


def zusammenfuehren(basis, neu):
    """Legt `neu` (teilweise erlaubt) über `basis`. Rückgabe: (Konfiguration, [Fehlertexte]); bei Fehlern gilt die Konfiguration nicht."""
    k, fehler = copy.deepcopy(basis), []
    for gid, werte in (neu or {}).items():
        if gid not in k or not isinstance(werte, dict):
            fehler.append("Unbekannter Bereich: %s" % gid)
            continue
        for key, v in werte.items():
            if key not in k[gid]:
                fehler.append("Unbekannte Einstellung: %s.%s" % (gid, key))
                continue
            f = _feld(gid, key)
            try:
                k[gid][key] = _wert(f, v)
            except ValueError as e:
                fehler.append("%s – %s: %s" % (next(g["titel"] for g in SCHEMA if g["id"] == gid), f["name"], e))
    return k, fehler


def _lesepfad(neu, alt):
    return alt if not os.path.exists(neu) and os.path.exists(alt) else neu


def geaendert_am():
    """Zeitpunkt, zu dem Einstellungen oder Passwort zuletzt gespeichert wurden (0, wenn es keine Datei gibt)."""
    zeiten = [0.0]
    for p in (_lesepfad(PFAD, ALT_PFAD), _lesepfad(ZUGANG, ALT_ZUGANG)):
        try:
            zeiten.append(os.path.getmtime(p))
        except OSError:
            pass
    return max(zeiten)


def lade(pfad=None):
    """Vollständige, gültige Konfiguration: fehlende oder ungültige Werte der Datei werden durch die Vorgabe ersetzt."""
    k = vorgaben()
    try:
        with open(pfad or _lesepfad(PFAD, ALT_PFAD), "r", encoding="utf-8") as fh:
            roh = json.load(fh)
    except (OSError, ValueError):
        return k
    if not isinstance(roh, dict):
        return k
    for g in SCHEMA:
        werte = roh.get(g["id"])
        if not isinstance(werte, dict):
            continue
        for key, f in g["felder"]:
            if key in werte:
                try:
                    k[g["id"]][key] = _wert(f, werte[key])
                except ValueError:
                    pass
    return k


def _schreiben(pfad, inhalt, modus=0o644):
    ordner = os.path.dirname(pfad)
    if not os.path.isdir(ordner):
        os.makedirs(ordner, mode=0o700 if modus == 0o600 else 0o775, exist_ok=True)
    tmp = pfad + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, modus)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(inhalt, fh, ensure_ascii=False, indent=1)
    speicherorte.ersetze(tmp, pfad)


def speichern(neu, pfad=None):
    """Prüft und speichert. Rückgabe: (Konfiguration, [Fehler]); bei Fehlern wird nichts geschrieben."""
    k, fehler = zusammenfuehren(lade(pfad), neu)
    pfad = pfad or PFAD
    if fehler:
        return k, fehler
    _schreiben(pfad, k)
    return k, []


def schema_json():
    return [{"id": g["id"], "titel": g["titel"], "felder": [dict(f, key=k) for k, f in g["felder"]]} for g in SCHEMA]


# ---- Zugangsdaten (Passwort) ----

def zugang_setzen(passwort, pfad=None):
    """Speichert das Passwort in einer Datei mit Rechten 600. Wirft ValueError bei ungültigem Passwort."""
    if not isinstance(passwort, str) or not 1 <= len(passwort) <= 200 or any(ord(c) < 32 for c in passwort):
        raise ValueError("Passwort: 1 bis 200 Zeichen, keine Steuerzeichen")
    if pfad is None and _zugang_datei().get("code") and not os.path.exists(_entwickler_pfad()):
        _entwickler_schreiben(entwickler_lesen())                             # alten Code retten, bevor die Datei überschrieben wird
    _schreiben(pfad or ZUGANG, {"passwort": passwort}, 0o600)


def _zugang_datei(pfad=None):
    try:
        with open(pfad or _lesepfad(ZUGANG, ALT_ZUGANG), "r", encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def zugang_lesen(pfad=None):
    """Das Passwort oder None. Nur für den Dienst; die Oberfläche gibt es nie weiter."""
    p = _zugang_datei(pfad).get("passwort")
    return p if isinstance(p, str) and p else None


def zugang_gesetzt(pfad=None):
    return zugang_lesen(pfad) is not None


# ---- Zugangscode ----
# Eine Zeichenfolge mit allen Angaben zur NAS samt Passwort, zum Weitergeben an eine andere Anlage. Sie ist nur verpackt, NICHT
# verschlüsselt: Das Verfahren steht im öffentlichen Code. Der Code ist deshalb so vertraulich zu behandeln wie das Passwort.

CODE_KENNUNG = "EMM1:"
_CODE_FELDER = ("quickconnect_id", "adresse", "benutzer", "zielordner", "zertifikat_pruefen")


def code_erstellen(werte, passwort, anlage=""):
    """Zugangscode aus den NAS-Angaben (fehlende Felder: gespeicherte Werte) und dem Passwort. Wirft ValueError."""
    k, fehler = zusammenfuehren(lade(), {"nas": dict((werte or {}).get("nas") or {})})
    if fehler:
        raise ValueError("; ".join(fehler))
    if not (k["nas"]["quickconnect_id"] or k["nas"]["adresse"]):
        raise ValueError("Es fehlt die QuickConnect-ID oder eine eigene Adresse")
    if not isinstance(passwort, str) or not 1 <= len(passwort) <= 200 or any(ord(c) < 32 for c in passwort):
        raise ValueError("Zum Erstellen das Passwort des NAS-Benutzers eingeben")
    inhalt = {f: k["nas"][f] for f in _CODE_FELDER}
    inhalt["passwort"] = passwort
    if str(anlage or "").strip():
        inhalt["anlage"] = _wert(_feld("allgemein", "anlage"), anlage)
    roh = zlib.compress(json.dumps(inhalt, separators=(",", ":")).encode("utf-8"), 9)
    return CODE_KENNUNG + base64.urlsafe_b64encode(roh).decode("ascii").rstrip("=")


def _auspacken(code):
    """(bereinigter Code, NAS-Angaben, Anlagen-ID oder "", Passwort). Wirft ValueError."""
    ungueltig = ValueError("Der Zugangscode ist ungültig oder unvollständig. Bitte die ganze Zeile ab „%s“ einfügen." % CODE_KENNUNG)
    text = "".join(str(code or "").split())                                   # Zeilenumbrüche aus Nachrichten schaden nicht
    if not text.startswith(CODE_KENNUNG) or len(text) > 4000:
        raise ungueltig
    teil = text[len(CODE_KENNUNG):]
    try:
        d = zlib.decompressobj()
        roh = d.decompress(base64.urlsafe_b64decode(teil + "=" * (-len(teil) % 4)), 8192)
        inhalt = json.loads(roh.decode("utf-8")) if d.eof else None
        passwort = inhalt["passwort"]
        nas = {f: inhalt[f] for f in _CODE_FELDER}
    except (ValueError, KeyError, TypeError, zlib.error):
        raise ungueltig
    if not isinstance(passwort, str) or not 1 <= len(passwort) <= 200 or any(ord(c) < 32 for c in passwort):
        raise ungueltig
    k, fehler = zusammenfuehren(vorgaben(), {"nas": nas})
    if fehler:
        raise ValueError("; ".join(fehler))
    anlage = inhalt.get("anlage") or ""
    if anlage:
        anlage = _wert(_feld("allgemein", "anlage"), anlage)
    return text, k["nas"], anlage, passwort


# ---- Sicherung an den Entwickler ----
# Ein eigenes Ziel neben der privaten Sicherung: nur Zugangscode und Name der Anlage, immer um ENTWICKLER_UHRZEIT.
# Alles steht in einer Datei im geschützten Ordner; Link, Benutzer und Passwort nur verpackt.

ENTWICKLER_UHRZEIT = "04:00"


def _entwickler_pfad():
    return os.path.join(os.path.dirname(ZUGANG), "entwickler.json")


def name_vorschlag():
    """Name der Anlage als Ordnername: aus den Angaben zur Anlage, sonst aus dem Fernzugang; "" ohne beides."""
    name = stammdaten.ordnername(stammdaten.lesen(DATEN)["anlage"])
    if name:
        return name
    try:
        with open(BEITRITT, encoding="utf-8") as fh:
            name = fernzugang.beitritt_lesen(json.load(fh)["text"])["name"]
    except (OSError, ValueError, KeyError, TypeError, fernzugang.FernzugangFehler):
        return ""
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", name)[:40].strip("-_.")


def _eigener_name(name):
    """Der Name, wenn jemand einen gewählt hat; die bloße Vorgabe zählt nicht."""
    return "" if name == _feld("allgemein", "anlage")["std"] else str(name or "")


def entwickler_lesen():
    """{"code", "anlage", "aktiv"} oder {}. Ein früher im privaten Zugang gespeicherter Code (bis beta.40) gilt als dieser."""
    d = _zugang_datei(_entwickler_pfad())
    if os.path.exists(_entwickler_pfad()):
        if not d.get("code"):
            return {}
        return dict(d, anlage=_eigener_name(d.get("anlage")) or name_vorschlag() or _feld("allgemein", "anlage")["std"])
    code = _zugang_datei().get("code")
    if not code:
        return {}
    anlage = lade()["allgemein"]["anlage"]
    aktiv = bool(_eigener_name(anlage))                                          # ohne eigenen Namen nicht von selbst
    return {"code": code, "anlage": _eigener_name(anlage) or name_vorschlag() or anlage, "aktiv": aktiv}


def _entwickler_schreiben(d):
    _schreiben(_entwickler_pfad(), d, 0o600)


def code_uebernehmen(code, anlage=""):
    """Richtet die Sicherung an den Entwickler ein und schaltet sie ein. Gespeichert wird nur die verpackte Zeile. Wirft ValueError."""
    text, _, aus_code, _ = _auspacken(code)
    name = str(anlage or "").strip() or _eigener_name(aus_code) or name_vorschlag()
    if not name:
        raise ValueError("Bitte einen Namen für die Anlage eintragen")
    _entwickler_schreiben({"code": text, "anlage": _wert(_feld("allgemein", "anlage"), name), "aktiv": True})


def code_entfernen():
    _entwickler_schreiben({})                                                 # leer statt löschen: sonst gälte wieder ein alter Code


def entwickler_schalten(an):
    d = entwickler_lesen()
    if not d:
        raise ValueError("Zuerst den Zugangscode eintragen")
    _entwickler_schreiben(dict(d, aktiv=bool(an)))


def code_daten():
    """(NAS-Angaben, Passwort) aus dem gespeicherten Zugangscode, nur im Speicher; None ohne Code."""
    try:
        _, nas, _, passwort = _auspacken(entwickler_lesen().get("code"))
    except ValueError:
        return None
    return nas, passwort


def entwickler_konfig():
    """(Einstellungen für die Übertragung, Passwort) oder None. Nie anzeigen oder speichern."""
    d, c = entwickler_lesen(), code_daten()
    if not c:
        return None
    k = vorgaben()
    k["allgemein"].update(aktiv=bool(d.get("aktiv")), anlage=d.get("anlage") or k["allgemein"]["anlage"],
                          uhrzeit=ENTWICKLER_UHRZEIT, datenpfad=lade()["allgemein"]["datenpfad"])
    k["nas"] = dict(c[0])
    return k, c[1]


def entwickler_geaendert_am():
    try:
        return os.path.getmtime(_entwickler_pfad())
    except OSError:
        return 0.0


def verbergen(text):
    """Nimmt Link, Benutzer und Zielordner des Entwickler-Ziels aus einer Meldung."""
    d = code_daten()
    if not d or not isinstance(text, str):
        return text
    nas = d[0]
    text = re.sub(r"NAS nicht erreichbar \(.*\)", "NAS nicht erreichbar", text)
    text = re.sub(r"https?://[^\s;,)]+", "…", text)
    host = nas["adresse"].split("://")[-1].split(":")[0]
    for wort in (nas["zielordner"], nas["quickconnect_id"], host, nas["benutzer"]):
        if len(wort) > 2:
            text = text.replace(wort, "…")
    return text


# ---- Zustand und Auslöser ----

def zustand_ram(karte):
    """Kopie des Zustands im Arbeitsspeicher; None, wenn es nicht um den echten Zustandsordner geht."""
    if os.path.dirname(karte) != "/var/lib/emm-sicherung" or not os.path.isdir(speicherorte.STATUS_RAM):
        return None
    return os.path.join(speicherorte.STATUS_RAM, "sicherung.json")


def zustand_lesen(pfad=None):
    try:
        karte = pfad or ZUSTAND
        ram = zustand_ram(karte)
        with open(speicherorte.neuere(ram, karte) if ram else karte, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def jetzt_entwickler():
    return JETZT + "_entwickler"


def jetzt_anfordern(pfad=None):
    pfad = pfad or JETZT
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w", encoding="utf-8") as fh:
        fh.write("1")
