"""OpenDTU-OnBattery auf die eine Fassung bringen, mit der EMM geprüft ist: sichern, herunterladen, einspielen, prüfen, Einstellungen nur bei Verlust zurückspielen.

Quelle: Quelltext der Fassung 2026.07.23 (`WebApi_file.cpp`, `WebApi_firmware.cpp`, `WebApi_sysstatus.cpp`), Update-Anleitung der Projektseite (über WLAN nie die
`factory.bin`) und die Prüfsummen aus der Freigabe bei GitHub (gelesen am 24.12.2026). An einem Gerät noch nicht erprobt.

Die Sicherung enthält die Passwörter der DTU (WLAN, Admin, MQTT) im Klartext. Sie liegt unter `zugaenge/`, das die Datensicherung von EMM nie überträgt."""
import base64
import datetime
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid

from emm.hersteller.hoymiles import schreibweg
from emm.hersteller.hoymiles.schreibweg import OpenDtuFehler, _anfrage

EMPFOHLEN = "2026.07.23"
ADRESSE = "https://github.com/hoylabs/OpenDTU-OnBattery/releases/download/%s/opendtu-onbattery-%s-%s.bin"
ABBILDER = {                                    # Bauart der Platine (`pioenv`) -> (sha256, Bytes), nur Dateien zum Einspielen über WLAN
    "generic_esp32s3": ("984f655740956a84289aeaa943e19336efc78d4d42bd0fe087ed0247df085772", 2576064),
    "generic_esp32s3_usb": ("bdedcd732edfa7c1a640bd8edd6159b5aa36502306f8c7cf3798be34f4661cf8", 2580416),
    "generic_esp32s3_usb_octal_psram": ("f6cc0e7a2c7d105cad92cf39c3e8714ff6d06372919d99863699f853d2678cd6", 2583984),
    "generic_esp32s3_usb_quad_psram": ("4013cc05d98f6540f19fbb5971eb6cd4de12c2561f19d159c5f4529b8d3f584e", 2582832),
    "generic_esp32_8mb": ("1bde93a65d1bfb0b7a7b00130ba15ffac71ae60af06aed7122ce5760e87e9331", 2666752),
}
NEUSTART_S = 240
DATEIEN = ("config.json", "pin_mapping.json")


def stand(ip, zugang, anfrage=None):
    """{"ok", "version", "empfohlen", "platine", "update": bool, "grund"}; liest nur."""
    anfrage = anfrage or _anfrage
    try:
        s = anfrage(ip, "/api/system/status", zugang)
    except OpenDtuFehler as e:
        return {"ok": False, "fehler": str(e)}
    version, platine = str(s.get("git_hash") or ""), str(s.get("pioenv") or "")
    r = {"ok": True, "version": version, "empfohlen": EMPFOHLEN, "platine": platine, "update": False, "grund": ""}
    if "config_version_onbattery" not in s:
        r["grund"] = "Das ist keine OpenDTU-OnBattery, EMM spielt hier nichts ein."
    elif version == EMPFOHLEN:
        r["grund"] = "Die empfohlene Fassung läuft schon."
    elif not re.fullmatch(r"\d{4}\.\d{2}\.\d{2}", version):
        r["grund"] = "Eigene oder unbekannte Fassung, EMM spielt darüber nichts ein."
    elif version > EMPFOHLEN:
        r["grund"] = "Die DTU ist neuer als die geprüfte Fassung, EMM stuft nicht zurück."
    elif platine not in ABBILDER:
        r["grund"] = "Für diese Platine (%s) gibt es keine geprüfte Datei." % (platine or "unbekannt")
    else:
        r["update"] = True
    return r


def _roh(ip, pfad, zugang, koerper=None, typ=None, timeout=30.0):
    kopf = {"Authorization": "Basic " + base64.b64encode(("%s:%s" % zugang).encode("utf-8")).decode("ascii")}
    if typ:
        kopf["Content-Type"] = typ
    req = urllib.request.Request("http://%s:%d%s" % (ip, schreibweg.PORT, pfad), data=koerper, headers=kopf, method="GET" if koerper is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(2_000_000)
    except urllib.error.HTTPError as e:
        raise OpenDtuFehler("Anmeldung abgelehnt" if e.code in (401, 403) else "Antwort %s der OpenDTU: %s" % (e.code, e.read(200).decode("utf-8", "replace")))
    except OSError:
        raise OpenDtuFehler("Die OpenDTU antwortet nicht")


def _mehrteilig(felder, name, daten):
    """multipart/form-data: erst die Felder (die DTU braucht die Prüfsumme vor der Datei), dann die Datei."""
    g = "emm" + uuid.uuid4().hex
    teile = [b'--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (g.encode(), k.encode(), v.encode()) for k, v in felder]
    teile.append(b'--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\nContent-Type: application/octet-stream\r\n\r\n' % (g.encode(), name.encode(), name.encode()))
    return b"".join(teile) + daten + b"\r\n--%s--\r\n" % g.encode(), "multipart/form-data; boundary=" + g


def herunterladen(platine, oeffne=urllib.request.urlopen):
    soll, groesse = ABBILDER[platine]
    try:
        with oeffne(ADRESSE % (EMPFOHLEN, EMPFOHLEN, platine), timeout=120) as r:
            daten = r.read(groesse + 1)
    except OSError:
        raise OpenDtuFehler("Die Datei ließ sich nicht herunterladen")
    if len(daten) != groesse or hashlib.sha256(daten).hexdigest() != soll:
        raise OpenDtuFehler("Die heruntergeladene Datei stimmt nicht mit der geprüften überein")
    return daten


def sichern(ip, zugang, ordner, roh=_roh):
    """Legt `config.json` und `pin_mapping.json` (falls vorhanden) in einem neuen Ordner ab und gibt {Name: Inhalt} und den Ordner zurück."""
    vorhanden = [str(x.get("name", "")).lstrip("/") for x in json.loads(roh(ip, "/api/file/list", zugang))]
    erg = {n: roh(ip, "/api/file/get?file=" + n, zugang) for n in DATEIEN if n in vorhanden}
    json.loads(erg["config.json"])                       # ohne lesbare Sicherung wird nichts eingespielt
    ziel = os.path.join(ordner, "%s_%s" % (ip.replace(":", "_"), datetime.datetime.now().strftime("%Y%m%d-%H%M%S")))
    os.makedirs(ziel, mode=0o700, exist_ok=True)
    for n, inhalt in erg.items():
        with os.fdopen(os.open(os.path.join(ziel, n), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(inhalt)
    return erg, ziel


def verloren(alt, neu, pfad=""):
    """Einstellungen, die vorher da waren und jetzt fehlen oder anders sind. Neues darf dazukommen; der Block `cfg` (Zähler der Fassung) zählt nicht."""
    if isinstance(alt, dict) and isinstance(neu, dict):
        return [x for k, v in alt.items() if not (not pfad and k == "cfg") for x in (verloren(v, neu[k], pfad + "/" + k) if k in neu else [pfad + "/" + k])]
    if isinstance(alt, list) and isinstance(neu, list) and len(neu) >= len(alt):
        return [x for i, v in enumerate(alt) for x in verloren(v, neu[i], "%s/%d" % (pfad, i))]
    return [] if alt == neu else [pfad]


def _warten(ip, zugang, anfrage, schlaf, jetzt):
    """Bis die DTU nach dem Neustart wieder antwortet; gibt den Systemstand zurück oder None."""
    ende = jetzt() + NEUSTART_S
    schlaf(10)
    while jetzt() < ende:
        try:
            return anfrage(ip, "/api/system/status", zugang)
        except OpenDtuFehler:
            schlaf(5)
    return None


def aktualisieren(ip, zugang, ordner, melde, anfrage=None, roh=_roh, holen=herunterladen, schlaf=time.sleep, jetzt=time.time):
    """Der ganze Ablauf; `melde(Text)` je Schritt. Rückgabe {"ok", "meldung"|"fehler", "sicherung"}. Vor dem Einspielen bricht jeder Fehler ab, ohne etwas zu ändern."""
    anfrage = anfrage or _anfrage
    ziel = None
    try:
        s = stand(ip, zugang, anfrage)
        if not s.get("update"):
            return {"ok": False, "fehler": s.get("fehler") or s.get("grund")}
        if json.loads(roh(ip, "/api/firmware/status", zugang)).get("ota_supported") is not True:
            return {"ok": False, "fehler": "Diese DTU kann keine Fassung über WLAN aufnehmen"}
        melde("Einstellungen sichern")
        alt, ziel = sichern(ip, zugang, ordner, roh)
        melde("Fassung %s herunterladen und prüfen" % EMPFOHLEN)
        abbild = holen(s["platine"])
        melde("Einspielen (die DTU startet danach neu, nicht vom Strom trennen)")
        koerper, typ = _mehrteilig([("MD5", hashlib.md5(abbild).hexdigest())], "firmware", abbild)
        roh(ip, "/api/firmware/update", zugang, koerper, typ, timeout=180.0)
        melde("Auf den Neustart warten")
        neu = _warten(ip, zugang, anfrage, schlaf, jetzt)
        if neu is None:
            return {"ok": False, "sicherung": ziel, "fehler": "Die DTU meldet sich nach dem Einspielen nicht. Strom einmal aus- und einschalten; hilft das nicht, "
                    "muss sie per USB neu bespielt werden. Die Sicherung liegt in %s" % ziel}
        if neu.get("git_hash") != EMPFOHLEN:
            return {"ok": False, "sicherung": ziel, "fehler": "Die DTU läuft weiter mit %s, das Einspielen hat nicht gewirkt" % neu.get("git_hash")}
        melde("Einstellungen prüfen")
        jetzt_da = {n: roh(ip, "/api/file/get?file=" + n, zugang) for n in alt}
        fehlt = [n for n in alt if (verloren(json.loads(alt[n]), json.loads(jetzt_da[n])) if n == "config.json" else jetzt_da[n] != alt[n])]
        for n in sorted(fehlt, reverse=True):                    # pin_mapping vor config
            melde("%s zurückspielen" % n)
            koerper, typ = _mehrteilig([], "file", alt[n])
            roh(ip, "/api/file/upload?file=" + n, zugang, koerper, typ)
            if _warten(ip, zugang, anfrage, schlaf, jetzt) is None:
                return {"ok": False, "sicherung": ziel, "fehler": "Nach dem Zurückspielen meldet sich die DTU nicht. Die Sicherung liegt in %s" % ziel}
        if fehlt:
            rest = verloren(json.loads(alt["config.json"]), json.loads(roh(ip, "/api/file/get?file=config.json", zugang)))
            if rest:
                return {"ok": False, "sicherung": ziel, "fehler": "Fassung %s läuft, aber diese Einstellungen weichen ab: %s" % (EMPFOHLEN, ", ".join(rest[:8]))}
    except (OpenDtuFehler, OSError) as e:
        return {"ok": False, "fehler": str(e), "sicherung": ziel}
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"ok": False, "fehler": "Die Antwort der DTU sieht anders aus als erwartet", "sicherung": ziel}
    return {"ok": True, "sicherung": ziel, "meldung": "Fassung %s läuft, die Einstellungen sind %s." % (EMPFOHLEN, "zurückgespielt" if fehlt else "erhalten geblieben")}
