"""Einstellungen der Anlage: Standort, Akkukapazität, Wechselrichter mit ihren PV-Eingängen (Leistung, Dachneigung, Ausrichtung).

Wechselrichter werden über ihre Dongles (Modbus TCP, Port 502) gesucht, NUR LESEND (FC3: Seriennummer und Modellname).
Gespeichert wird in `<Daten>/konfig/anlage.json`. Grundlage für Sonnenuntergang, Prognose und die Lastautomatik.
Ausrichtung als Kompassrichtung in Grad: 0 = Nord, 90 = Ost, 180 = Süd, 270 = West. Neigung: 0 = flach, 90 = senkrecht.
"""
import concurrent.futures as cf
import datetime
import ipaddress
import json
import os
import re
import socket
import struct
import threading
import time

from emm.kern import speicherorte

DATEI_NAME = "anlage.json"
MODBUS_PORT = 502               # in Tests änderbar
PAUSE_S = 1.3                   # Abstand der Abfragen an denselben Dongle
_such = {"laeuft": False, "start": None, "ende": None, "netz": None, "ergebnis": [], "fehler": None}
_such_lock = threading.Lock()
_datei_lock = threading.Lock()


class AnlageFehler(Exception):
    pass


# --- Suche ---------------------------------------------------------------------------------------------------------------

def _lesen(s, tid, adresse, anzahl):
    """FC3 (Holding-Register lesen) über Modbus TCP. Gibt die Register oder None bei Ausnahme zurück."""
    s.sendall(struct.pack(">HHHBBHH", tid, 0, 6, 1, 3, adresse, anzahl))
    k = b""
    while len(k) < 9:
        r = s.recv(9 - len(k))
        if not r:
            raise OSError("keine Antwort")
        k += r
    if k[7] & 0x80:
        return None
    d = b""
    while len(d) < k[8]:
        r = s.recv(k[8] - len(d))
        if not r:
            raise OSError("unvollständig")
        d += r
    return list(struct.unpack(">%dH" % (len(d) // 2), d))


def _text(regs):
    if not regs:
        return ""
    b = b"".join(struct.pack(">H", x) for x in regs)
    return b.decode("ascii", "replace").strip("\x00 ").strip()


def _plausibel(txt):
    return bool(re.fullmatch(r"[A-Za-z0-9]{10,16}", txt))


def _art(modell, seriennr):
    m = (modell or "").lower()
    if "pro" in m and "hyb" in m:
        return "pro"
    if "hybrid" in m or "hyb" in m:
        return "hybrid"
    if "mic" in m:
        return "mic"
    return None


def _nennleistung(s, tid, art):
    """Nennleistung in Watt aus dem Typregister des Geräts (Hybrid und PRO 0x00BA, MIC 0x034E; nur lesen) oder None."""
    try:
        from emm.kern import geraetedaten
        adr = 0x034E if art == "mic" else 0x00BA
        r = _lesen(s, tid, adr, 1)
        return geraetedaten.nennleistung_aus_regs(art, 3, adr, r) if r else None
    except (OSError, struct.error, ValueError):
        return None


def dongle_probe(ip, port=502):
    """Kennungsprobe für die Modbus-Suche: antwortet an `ip` der Netzwerkstick eines Wechselrichters, gibt sie dessen Angaben mit `typ = "wechselrichter-stick"` zurück."""
    res, _ = _erkennen_einmal(ip)
    return dict(res, typ="wechselrichter-stick") if res else None


def _erkennen_einmal(ip):
    """Ein Versuch. Gibt (Ergebnis oder None, Port offen) zurück."""
    try:
        s = socket.create_connection((ip, MODBUS_PORT), timeout=0.8)
    except OSError:
        return None, False
    try:
        s.settimeout(4)
        tid = 1
        r = _lesen(s, tid, 0x0000, 7)                       # Hybrid und PRO: Seriennummer
        if r is not None and _plausibel(_text(r)):
            serien = _text(r)
            time.sleep(PAUSE_S)
            tid += 1
            modell = _text(_lesen(s, tid, 0x000E, 7)) or "unbekannt"
            art = _art(modell, serien) or "hybrid"
            time.sleep(PAUSE_S)
            tid += 1
            return {"ip": ip, "seriennr": serien, "modell": modell, "art": art, "nennleistung_w": _nennleistung(s, tid, art)}, True
        time.sleep(PAUSE_S)
        tid += 1
        r = _lesen(s, tid, 0x0300, 7)                       # MIC: Seriennummer
        if r is not None and _plausibel(_text(r)):
            time.sleep(PAUSE_S)
            tid += 1
            return {"ip": ip, "seriennr": _text(r), "modell": "X3-MIC G2", "art": "mic", "nennleistung_w": _nennleistung(s, tid, "mic")}, True
        return None, True
    except (OSError, struct.error, ValueError):
        return None, True
    finally:
        try:
            s.close()
        except OSError:
            pass


def _erkennen(ip):
    """Prüft, ob an `ip` ein SolaX-Dongle antwortet, und liest Seriennummer und Modell (nur lesend). Ein Dongle bedient nur eine Verbindung
    auf einmal, deshalb gibt es bei offenem Port bis zu drei Versuche (der Dongle-Logger fragt ebenfalls)."""
    for versuch in range(3):
        res, offen = _erkennen_einmal(ip)
        if res or not offen:
            return res
        time.sleep(2.0 if versuch < 2 else 0)
    return None

def _suche_lauf(netz, daten=None):
    try:
        net = ipaddress.ip_network(netz, strict=False)
        hosts = [str(h) for h in net.hosts()] or [str(net.network_address)]
        gefunden = []
        with cf.ThreadPoolExecutor(max_workers=32) as ex:
            for res in ex.map(_erkennen, hosts):
                if res:
                    gefunden.append(res)
        gefunden.sort(key=lambda x: tuple(int(p) for p in x["ip"].split(".")))
        with _such_lock:
            _such["ergebnis"] = gefunden
            _such["fehler"] = None
        _funde_melden(daten, gefunden)
    except Exception as e:
        with _such_lock:
            _such["fehler"] = str(e)
    finally:
        with _such_lock:
            _such["laeuft"] = False
            _such["ende"] = time.time()


def _funde_melden(daten, gefunden):
    """Trägt die gefundenen Dongle-Geräte ins Geräteregister ein (Schritt 4b); ohne Datenordner oder bei einem Fehler geschieht nichts."""
    if not daten:
        return
    try:
        from emm.kern import geraeteregister
        geraeteregister.funde_eintragen(daten, [geraeteregister.fund_dongle(g) for g in gefunden])
    except Exception:
        pass


def suche_starten(netz=None, daten=None):
    from emm.kern import lasten
    netz = netz or lasten.eigenes_netz()
    try:
        ipaddress.ip_network(netz, strict=False)
    except ValueError:
        raise AnlageFehler("Ungültiges Netz")
    with _such_lock:
        if _such["laeuft"]:
            return False
        _such.update({"laeuft": True, "start": time.time(), "ende": None, "netz": netz, "fehler": None})
    threading.Thread(target=_suche_lauf, args=(netz, daten), daemon=True).start()
    return True


def suche_status(daten):
    with _such_lock:
        s = json.loads(json.dumps(_such))
    schon = {w["seriennr"] for w in lade(daten)["wechselrichter"]}
    for g in s["ergebnis"]:
        g["uebernommen"] = g["seriennr"] in schon
    return s


# --- Speichern -----------------------------------------------------------------------------------------------------------

def _pfad(daten):
    return os.path.join(daten, "konfig", DATEI_NAME)


def _leer():
    return {"version": 1, "standort": {"breite": None, "laenge": None}, "akku": {"kapazitaet_kwh": 22.0}, "wechselrichter": []}


def lade(daten):
    with _datei_lock:
        try:
            with open(_pfad(daten), "r", encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or not isinstance(d.get("wechselrichter"), list):
                raise ValueError
            for k, v in _leer().items():
                d.setdefault(k, v)
            return d
        except (OSError, ValueError):
            return dict(_leer(), _fehlt=True)                     # Datei fehlt oder ist nicht lesbar (anders als eine absichtlich leere Anlage)


def _speichere(daten, d):
    d = {k: v for k, v in d.items() if k != "_fehlt"}
    pfad = _pfad(daten)
    tmp = pfad + ".tmp"
    with _datei_lock:
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        speicherorte.ersetze(tmp, pfad)


def _zahl(wert, name, von, bis, ganz=False, leer_ok=False):
    if wert is None or (isinstance(wert, str) and not wert.strip()):
        if leer_ok:
            return None
        raise AnlageFehler("%s fehlt" % name)
    try:
        z = float(str(wert).replace(",", "."))
    except (TypeError, ValueError):
        raise AnlageFehler("%s ist keine Zahl" % name)
    if z != z or not von <= z <= bis:
        raise AnlageFehler("%s muss zwischen %s und %s liegen" % (name, von, bis))
    return int(round(z)) if ganz else z


def _name(name, maxlen=40):
    if not isinstance(name, str):
        raise AnlageFehler("Name fehlt")
    n = re.sub(r"\s+", " ", name).strip()
    if not 1 <= len(n) <= maxlen or re.search(r"[\x00-\x1f<>]", n):
        raise AnlageFehler("Der Name muss 1 bis %d Zeichen haben" % maxlen)
    return n


def anlage_speichern(daten, breite, laenge, kapazitaet_kwh):
    """Standort (auf 0,01 Grad gerundet, reicht für Sonnenstand und Wetter und gibt weniger preis) und Akkukapazität."""
    b = _zahl(breite, "Breite", -90, 90, leer_ok=True)
    l = _zahl(laenge, "Länge", -180, 180, leer_ok=True)
    if (b is None) != (l is None):
        raise AnlageFehler("Breite und Länge gehören zusammen")
    k = _zahl(kapazitaet_kwh, "Akkukapazität", 1, 200)
    d = lade(daten)
    d["standort"] = {"breite": round(b, 2) if b is not None else None, "laenge": round(l, 2) if l is not None else None}
    d["akku"] = {"kapazitaet_kwh": round(k, 1)}
    _speichere(daten, d)


ARCHIV_NAME = "geraete_archiv.json"      # Einstellungen entfernter Geräte, je Seriennummer des Wechselrichters


def _archiv_pfad(daten):
    return os.path.join(daten, "konfig", ARCHIV_NAME)


def _archiv_lesen(daten):
    try:
        with open(_archiv_pfad(daten), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def uebernehmen_aus_fund(daten, schluessel, fund, name=None):
    """Richtet einen gefundenen Wechselrichter ein (Weg `modbus-tcp`: Dongle, `rs485`: USB-Adapter). Wie `uebernehmen`/`adapter_uebernehmen`, aber aus dem Fund im
    Geräteregister statt aus dem letzten Suchergebnis. Gibt True zurück, wenn frühere Eingänge wiederhergestellt wurden."""
    from emm.kern import adapter as ad
    art = fund.get("art")
    if ad._wechselrichter(art) is None:
        raise AnlageFehler("Dieses Gerät ist kein Wechselrichter")
    d = lade(daten)
    if any(w.get("seriennr") == schluessel for w in d["wechselrichter"]):
        raise AnlageFehler("Ist schon übernommen")
    n = _name(name) if name else ad.KURZ.get(art, "Wechselrichter")
    if any(w["name"].lower() == n.lower() for w in d["wechselrichter"]):
        raise AnlageFehler("Der Name ist schon vergeben")
    ang = fund.get("angaben") or {}
    eintrag = {"schluessel": schluessel, "seriennr": schluessel, "name": n, "modell": fund.get("modell"), "art": art, "eingaenge": _eingaenge_standard(art)}
    if fund.get("weg") == "rs485":
        adapter_id = fund.get("adresse")
        eintrag.update({"ip": None, "adapter": adapter_id, "schnittstelle": {"typ": "RS485", "baud": ang.get("baud"), "adresse": ang.get("adresse", 1)},
                        "transport": {"art": "rs485", "aktiv": True, "adapter": adapter_id, "baud": ang.get("baud"), "adresse": ang.get("adresse", 1)}})
        quelle = "RS485"
    elif fund.get("weg") == "modbus-tcp":
        eintrag.update({"ip": fund.get("adresse"), "transport": {"art": "modbus-tcp", "aktiv": True, "host": fund.get("adresse"), "port": 502}})
        quelle = "Dongle"
    else:
        raise AnlageFehler("Unbekannter Übertragungsweg")
    if ang.get("nennleistung_w"):
        eintrag["nennleistung_w"] = ang["nennleistung_w"]
        eintrag["nennleistung_quelle"] = quelle
    wieder = _archiv_anwenden(daten, eintrag)
    d["wechselrichter"].append(eintrag)
    _speichere(daten, d)
    return wieder


def shelly_zaehler_hinzufuegen(daten, ip, name=None, modell=None):
    """Trägt einen Shelly-Zähler (zum Beispiel 3EM) in `anlage.json` unter `shelly_zaehler` ein. Er wird dadurch **nicht** Netzzähler und nichts wird aufgezeichnet,
    bis er unter den Funktionen als Netzzähler aktiviert ist."""
    try:
        ip = str(ipaddress.ip_address(str(ip)))
    except ValueError:
        raise AnlageFehler("Ungültige Adresse")
    n = _name(name) if name else "Netzzähler"
    d = lade(daten)
    liste = list(d.get("shelly_zaehler") or [])
    if any(z.get("ip") == ip for z in liste):
        raise AnlageFehler("Ist schon übernommen")
    if any((z.get("name") or "").lower() == n.lower() for z in liste):
        raise AnlageFehler("Der Name ist schon vergeben")
    liste.append({"ip": ip, "name": n, **({"modell": modell} if modell else {})})
    d["shelly_zaehler"] = liste
    _speichere(daten, d)


def modbus_zaehler_schluessel(z):
    return "modbus-zaehler:%s" % (z.get("seriennr") or z.get("ip"))


def modbus_zaehler_hinzufuegen(daten, ip, name=None, modell=None, seriennr=None, port=502, unit=1, treiber=None):
    """Trägt einen Modbus-TCP-Zähler (zum Beispiel EM24) in `anlage.json` unter `modbus_zaehler` ein. Er wird dadurch **nicht** Netzzähler und nichts wird aufgezeichnet,
    bis er unter den Funktionen als Netzzähler aktiviert ist (Kennung `modbus:<Seriennummer oder Adresse>`)."""
    try:
        ip = str(ipaddress.ip_address(str(ip)))
    except ValueError:
        raise AnlageFehler("Ungültige Adresse")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535 or not isinstance(unit, int) or isinstance(unit, bool) or not 0 <= unit <= 255:
        raise AnlageFehler("Ungültiger Port oder ungültige Unit-Id")
    n = _name(name) if name else "Netzzähler"
    d = lade(daten)
    liste = list(d.get("modbus_zaehler") or [])
    if any((seriennr and z.get("seriennr") == seriennr) or z.get("ip") == ip for z in liste):
        raise AnlageFehler("Ist schon übernommen")
    if any((z.get("name") or "").lower() == n.lower() for z in liste):
        raise AnlageFehler("Der Name ist schon vergeben")
    liste.append({"ip": ip, "port": port, "unit": unit, "name": n, **({"modell": modell} if modell else {}), **({"seriennr": seriennr} if seriennr else {}), **({"treiber": treiber} if treiber else {})})
    d["modbus_zaehler"] = liste
    _speichere(daten, d)


def messpunkt_austragen(d, quelle):
    """Nimmt `quelle` aus den Zählern im Haus (`messpunkte`). Wahr, wenn etwas entfernt wurde."""
    alt = d.get("messpunkte") or []
    rest = [m for m in alt if m.get("quelle") != quelle]
    if rest:
        d["messpunkte"] = rest
    else:
        d.pop("messpunkte", None)
    return len(rest) != len(alt)


def zaehler_entfernen(daten, art, kennung):
    """Nimmt einen bekannten Zähler (`shelly_zaehler` nach IP, `modbus_zaehler` nach Schlüssel) aus `anlage.json`. Ist er der gewählte Netzzähler, wird die Auswahl aufgehoben."""
    d = lade(daten)
    if art == "shelly":
        liste, q = d.get("shelly_zaehler") or [], "shelly:%s" % kennung
        rest = [z for z in liste if z.get("ip") != kennung]
        schluessel = "shelly_zaehler"
    elif art == "modbus":
        liste = d.get("modbus_zaehler") or []
        rest = [z for z in liste if modbus_zaehler_schluessel(z) != kennung]
        q, schluessel = "modbus:%s" % kennung.split(":", 1)[-1], "modbus_zaehler"
    else:
        raise AnlageFehler("Unbekannte Zählerart")
    if len(rest) == len(liste):
        raise AnlageFehler("Zähler nicht gefunden")
    if rest:
        d[schluessel] = rest
    else:
        d.pop(schluessel, None)
    if (d.get("netzzaehler") or {}).get("quelle") == q:
        d.pop("netzzaehler", None)
    messpunkt_austragen(d, q)
    _speichere(daten, d)


def modbus_rolle_umstellen(daten):
    """Stellt Einträge der früheren Rolle „Erzeugungszähler“ (`modbus_zaehler` in `anlage.json`, Stand beta.12 bis beta.14) auf die Funktion „Erzeuger“ um: ein Zähler, der „die Anlage
    hinter diesem Zähler“ maß, wird zum Erzeuger (Eintrag unter `wechselrichter`, `art = "modbus-zaehler"`, Platten danach einzutragen); alle anderen alten Einträge fallen weg.
    Ohne alte Einträge geschieht nichts (und es wird nichts geschrieben)."""
    d = lade(daten)
    alt = [z for z in d.get("modbus_zaehler") or [] if isinstance(z, dict) and "rolle" in z]          # nur die frühere Rolle; Zähler ohne `rolle` sind Netzzähler (siehe unten)
    if not alt:
        return
    for z in alt:
        if not isinstance(z, dict) or not z.get("ip") or z.get("rolle") != "erzeugung" or not str(z.get("misst") or "").startswith("eigen:"):
            continue
        k = "modbus-zaehler:%s" % (z.get("seriennr") or z["ip"])
        if any(w.get("schluessel") == k for w in d["wechselrichter"]):
            continue
        n, i = (z.get("name") or "Erzeuger"), 2
        while any(w["name"].lower() == n.lower() for w in d["wechselrichter"]):
            n, i = "%s %d" % (z.get("name") or "Erzeuger", i), i + 1
        e = {"schluessel": k, "seriennr": None, "name": n, "modell": z.get("modell"), "art": "modbus-zaehler", "ip": z["ip"], "port": z.get("port") or 502,
             "unit": z.get("unit") if z.get("unit") is not None else 1, "kennung": k, "vorzeichen": "auto",
             "eingaenge": [{"nr": 1, "belegt": True, "module": None, "modul_wp": None, "neigung_grad": None, "azimut_grad": None, "verschattung_prozent": 0}]}
        if z.get("seriennr"):
            e["zaehler_seriennr"] = z["seriennr"]
        d["wechselrichter"].append(e)
    rest = [z for z in d["modbus_zaehler"] if not (isinstance(z, dict) and "rolle" in z)]
    if rest:
        d["modbus_zaehler"] = rest
    else:
        d.pop("modbus_zaehler")
    _speichere(daten, d)


def _archiviere(daten, w):
    """Merkt sich Eingänge (Module, Ausrichtung, Verschattungsprofil) eines Geräts unter seiner Seriennummer, damit sie ein späteres Hinzufügen
    desselben Geräts (zum Beispiel nach dem Umbau von Dongle auf RS485) wiederfindet."""
    if not w.get("seriennr") or not w.get("eingaenge"):
        return
    arch = _archiv_lesen(daten)
    arch[w["seriennr"]] = {"art": w.get("art"), "name": w.get("name"), "eingaenge": w["eingaenge"], "entfernt": datetime.datetime.now().isoformat(timespec="seconds")}
    pfad = _archiv_pfad(daten)
    with _datei_lock:
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(pfad + ".tmp", "w", encoding="utf-8") as f:
            json.dump(arch, f, ensure_ascii=False, indent=1)
        speicherorte.ersetze(pfad + ".tmp", pfad)


def _archiv_anwenden(daten, eintrag):
    """Setzt die früheren Eingänge ein, wenn zu dieser Seriennummer welche gemerkt sind und die Bauart passt. Gibt True zurück, wenn etwas übernommen wurde."""
    a = _archiv_lesen(daten).get(eintrag.get("seriennr"))
    if a and a.get("art") == eintrag.get("art") and a.get("eingaenge"):
        eintrag["eingaenge"] = a["eingaenge"]
        return True
    return False


def _eingaenge_zahl(art):
    """Standardzahl der PV-Eingänge der Bauart (Treiber im Register), im Formular änderbar."""
    from emm.kern import treiberregister
    t = treiberregister.treiber_fuer(art)
    return t.eingaenge_standard if t else 2


def _eingaenge_standard(art):
    ein = [{"nr": i + 1, "belegt": True, "module": None, "modul_wp": None, "neigung_grad": None, "azimut_grad": None,
            "verschattung_prozent": 0} for i in range(_eingaenge_zahl(art))]
    # Bekannte Angaben aus den Zusagen der Netzbetreiber (Modulleistung), der Rest ist vom Nutzer einzutragen
    if art == "mic":
        ein[0].update({"module": 12, "modul_wp": 440, "azimut_grad": 180})
        if len(ein) > 1:
            ein[1].update({"belegt": False})
    elif art == "hybrid":
        for e in ein:
            e["modul_wp"] = 460
    elif art == "pro":
        for e in ein:
            e["modul_wp"] = 450
    return ein


# ---- Übertragungsweg je Gerät (`transport`) --------------------------------------------------------------------------------------------
# Jedes Gerät der Anlage trägt, auf welchem Weg es angebunden ist; alle Dienste und die Oberfläche lesen diesen Block, kein Dienst setzt einen Weg voraus.
#   {"art": "rs485", "aktiv": true, "adapter": "<id>", "baud": 19200, "adresse": 1}
#   {"art": "modbus-tcp", "aktiv": true, "host": "192.0.2.212", "port": 502}
#   {"art": "http", "aktiv": true, "host": "192.0.2.125"}
WEGE = {"rs485": "USB-RS485", "modbus-tcp": "WLAN (Dongle, Modbus TCP)", "http": "WLAN (HTTP)"}


def transport_von(eintrag):
    """Der Übertragungsweg eines Geräts der Anlage: der Block `transport`, sonst aus den älteren Feldern (`adapter`/`schnittstelle`, `ip`, Shelly) abgeleitet."""
    t = eintrag.get("transport")
    if isinstance(t, dict) and t.get("art") in WEGE:
        return t
    s = eintrag.get("schnittstelle") or {}
    if eintrag.get("adapter") or str(s.get("typ", "")).upper() == "RS485":
        return {"art": "rs485", "aktiv": True, "adapter": eintrag.get("adapter"), "baud": s.get("baud"), "adresse": s.get("adresse", 1)}
    if eintrag.get("art") in ("shelly", "opendtu", "http-stick", "anker-cloud"):
        return {"art": "http", "aktiv": True, "host": eintrag.get("ip")}
    if eintrag.get("ip"):
        return {"art": "modbus-tcp", "aktiv": True, "host": eintrag["ip"], "port": eintrag.get("port") or 502}
    return {"art": "rs485", "aktiv": True, "adapter": None, "baud": None, "adresse": 1}


def dienst_soll(eintrag):
    """Name des Dienstes, der dieses Gerät abfragen soll, oder None, wenn es für den Weg noch keinen eigenen Dienst gibt. Es ist der neue Name; zählt ein Dienst auch unter dem bisherigen Namen,
    siehe `kern/dienstnamen.py`."""
    t = transport_von(eintrag)
    if not t.get("aktiv", True):
        return None
    if t["art"] == "rs485" or (t["art"] == "modbus-tcp" and eintrag.get("art") != "modbus-zaehler"):
        return "emm-poller@%s" % eintrag.get("art")
    if t["art"] == "http" and eintrag.get("art") == "shelly":
        return "emm-shelly-spannung"
    if t["art"] == "http" and eintrag.get("art") == "opendtu":
        return "emm-kommunikator@opendtu-http-01"                    # ein Kommunikator für alle OpenDTU-Wechselrichter (Vorlage `kommunikator/konfig/opendtu-http-01.toml`)
    if t["art"] == "http" and eintrag.get("art") == "http-stick":
        return "emm-kommunikator@stick-http-01"
    if t["art"] == "http" and eintrag.get("art") == "anker-cloud":
        return "emm-kommunikator@anker-cloud-01"
    if eintrag.get("art") == "modbus-zaehler":
        return "emm-kommunikator@em24-tcp-01"                        # ein Kommunikator für alle Modbus-Zähler (Vorlage `kommunikator/konfig/em24-tcp-01.toml`)
    return None


def transport_ergaenzen(daten):
    """Schreibt bei Geräten ohne Block `transport` den abgeleiteten Weg in die Anlage (einmalig, ändert sonst nichts)."""
    d = lade(daten)
    geaendert = False
    for w in d["wechselrichter"]:
        if not isinstance(w.get("transport"), dict):
            w["transport"] = transport_von(w)
            geaendert = True
    if geaendert:
        _speichere(daten, d)
    return geaendert


def uebernehmen(daten, seriennr, name=None):
    with _such_lock:
        g = next((x for x in _such["ergebnis"] if x["seriennr"] == seriennr), None)
    if g is None:
        raise AnlageFehler("Gerät nicht im Suchergebnis, bitte erst suchen")
    d = lade(daten)
    if any(w["seriennr"] == seriennr for w in d["wechselrichter"]):
        raise AnlageFehler("Ist schon übernommen")
    from emm.kern import adapter as ad
    n = _name(name) if name else ad.KURZ.get(g["art"], "Wechselrichter")
    if any(w["name"].lower() == n.lower() for w in d["wechselrichter"]):
        raise AnlageFehler("Der Name ist schon vergeben")
    eintrag = {"schluessel": seriennr, "seriennr": seriennr, "name": n, "modell": g["modell"], "art": g["art"], "ip": g["ip"],
               "transport": {"art": "modbus-tcp", "aktiv": True, "host": g["ip"], "port": 502},
               "eingaenge": _eingaenge_standard(g["art"]), **({"nennleistung_w": g["nennleistung_w"], "nennleistung_quelle": "Dongle"} if g.get("nennleistung_w") else {})}
    wieder = _archiv_anwenden(daten, eintrag)
    d["wechselrichter"].append(eintrag)
    _speichere(daten, d)
    return wieder


def _profil_pruefen(profil, nr):
    """Prüft ein Verschattungsprofil {"punkte": [[Azimut, Prozent], ...], "hoehe_voll": .., "hoehe_null": ..} und gibt es bereinigt zurück."""
    if not isinstance(profil, dict) or not isinstance(profil.get("punkte"), list) or not 1 <= len(profil["punkte"]) <= 40:
        raise AnlageFehler("Eingang %d: Ungültiges Verschattungsprofil" % nr)
    punkte = []
    for p in profil["punkte"]:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise AnlageFehler("Eingang %d: Ungültiger Punkt im Verschattungsprofil" % nr)
        punkte.append([_zahl(p[0], "Eingang %d: Profil-Azimut" % nr, 0, 360), _zahl(p[1], "Eingang %d: Profil-Verschattung" % nr, 0, 100)])
    return {"punkte": sorted(punkte), "hoehe_voll": _zahl(profil.get("hoehe_voll", 17), "Eingang %d: Profil-Höhe voll" % nr, 0, 90),
            "hoehe_null": _zahl(profil.get("hoehe_null", 35), "Eingang %d: Profil-Höhe null" % nr, 0, 90)}


def eingaenge_speichern(daten, schluessel, name, eingaenge):
    if not isinstance(eingaenge, list) or not 1 <= len(eingaenge) <= 6:
        raise AnlageFehler("Ungültige Eingänge")
    d = lade(daten)
    w = next((x for x in d["wechselrichter"] if x["schluessel"] == schluessel), None)
    if w is None:
        raise AnlageFehler("Wechselrichter nicht gefunden")
    n = _name(name)
    if any(x["name"].lower() == n.lower() and x is not w for x in d["wechselrichter"]):
        raise AnlageFehler("Der Name ist schon vergeben")
    alt = {x.get("nr"): x for x in w.get("eingaenge", [])}
    neu = []
    for i, e in enumerate(eingaenge):
        if not isinstance(e, dict):
            raise AnlageFehler("Ungültiger Eingang")
        belegt = bool(e.get("belegt"))
        z = {"nr": i + 1, "belegt": belegt}
        if belegt:
            z["module"] = _zahl(e.get("module"), "Eingang %d: Anzahl Module" % (i + 1), 1, 100, ganz=True)
            z["modul_wp"] = _zahl(e.get("modul_wp"), "Eingang %d: Leistung je Modul (Wp)" % (i + 1), 50, 1000, ganz=True)
            z["neigung_grad"] = _zahl(e.get("neigung_grad"), "Eingang %d: Dachneigung" % (i + 1), 0, 90)
            z["azimut_grad"] = _zahl(e.get("azimut_grad"), "Eingang %d: Ausrichtung" % (i + 1), 0, 360)
            z["verschattung_prozent"] = _zahl(e.get("verschattung_prozent", 0) or 0, "Eingang %d: Verschattung" % (i + 1), 0, 100)
            z["kwp"] = round(z["module"] * z["modul_wp"] / 1000.0, 3)
            # Verschattungsprofil nach Sonnenrichtung: nur über die Datei pflegbar, bleibt beim Speichern der Einstellungen erhalten
            profil = e["verschattung_profil"] if "verschattung_profil" in e else (alt.get(i + 1) or {}).get("verschattung_profil")
            if profil:
                z["verschattung_profil"] = _profil_pruefen(profil, i + 1)
        else:
            z.update({"module": None, "modul_wp": None, "neigung_grad": None, "azimut_grad": None, "verschattung_prozent": 0, "kwp": 0.0})
        titel = str((e["name"] if "name" in e else (alt.get(i + 1) or {}).get("name")) or "").strip()[:40]     # freiwilliger Name des Eingangs
        if titel:
            z["name"] = titel
        neu.append(z)
    w["name"] = n
    w["eingaenge"] = neu
    _speichere(daten, d)


def entfernen(daten, schluessel):
    d = lade(daten)
    neu = [w for w in d["wechselrichter"] if w["schluessel"] != schluessel]
    if len(neu) == len(d["wechselrichter"]):
        raise AnlageFehler("Wechselrichter nicht gefunden")
    _archiviere(daten, next(w for w in d["wechselrichter"] if w["schluessel"] == schluessel))
    d["wechselrichter"] = neu
    messpunkt_austragen(d, "wr:%s" % schluessel)
    _speichere(daten, d)


def leistung_uebernehmen(daten):
    """Trägt die Nennleistung (und das Modell) aus der RS485-Aufzeichnung der Geräte in die Anlage ein (`nennleistung_w`, `nennleistung_quelle`).
    Es wird nur gespeichert, wenn sich etwas ändert. Gibt {Name: neue Nennleistung} der geänderten Geräte zurück."""
    from emm.kern import geraetedaten
    d = lade(daten)
    geaendert = {}
    for w in d["wechselrichter"]:
        info = geraetedaten.aus_aufzeichnung(daten, w.get("art"))
        if not info or not info.get("nennleistung_w"):
            continue
        if w.get("nennleistung_w") != info["nennleistung_w"] or w.get("nennleistung_quelle") != "RS485":
            w["nennleistung_w"] = info["nennleistung_w"]
            w["nennleistung_quelle"] = "RS485"
            geaendert[w["name"]] = info["nennleistung_w"]
    if geaendert:
        _speichere(daten, d)
    return geaendert


def adapter_verknuepfen(daten, by_id=None, env_glob=None):
    """Verknüpft Geräte der Anlage mit ihrem USB-RS485-Adapter (Feld `adapter` = Seriennummer des Adapters), indem die Seriennummer des Wechselrichters
    aus der Aufzeichnung mit der Anlage verglichen wird. Nur bei Änderung wird gespeichert. Gibt {Name: Adapter} der geänderten Geräte zurück."""
    from emm.kern import adapter as ad
    kw = {}
    if by_id:
        kw["by_id"] = by_id
    if env_glob:
        kw["env_glob"] = env_glob
    d = lade(daten)
    geaendert = {}
    for a in ad.adapter_liste(**({"by_id": by_id} if by_id else {})):
        g = ad.gefundenes_geraet(daten, a["id"], **kw)
        if not g or not g.get("seriennr"):
            continue
        for w in d["wechselrichter"]:
            if w.get("seriennr") == g["seriennr"] and transport_von(w)["art"] != "rs485":
                continue                                    # der Weg wurde beim Einrichten gewählt und wechselt nie von selbst
            if w.get("seriennr") == g["seriennr"] and w.get("adapter") != a["id"]:
                w["adapter"] = a["id"]
                w["schnittstelle"] = {"typ": "RS485", "baud": g.get("baud"), "adresse": g.get("adresse", 1)}
                w["transport"] = {"art": "rs485", "aktiv": True, "adapter": a["id"], "baud": g.get("baud"), "adresse": g.get("adresse", 1)}
                geaendert[w["name"]] = a["id"]
    if geaendert:
        _speichere(daten, d)
    return geaendert


def adapter_uebernehmen(daten, adapter_id, name=None, by_id=None, env_glob=None):
    """Übernimmt das an einem USB-RS485-Adapter erkannte Gerät in die Anlage (ohne Dongle). Die Eingänge sind danach im Gerätefenster einzutragen."""
    from emm.kern import adapter as ad
    kw = {}
    if by_id:
        kw["by_id"] = by_id
    if env_glob:
        kw["env_glob"] = env_glob
    g = ad.gefundenes_geraet(daten, adapter_id, **kw)
    if g is None:
        raise AnlageFehler("An diesem Adapter ist noch kein Gerät erkannt, bitte erst suchen")
    if ad._wechselrichter(g.get("art")) is None:
        raise AnlageFehler("Dieses Gerät (%s) ist kein Wechselrichter und gehört nicht in die Anlage; der Zähler wird als Messgerät geführt" % ad.KURZ.get(g.get("art"), "Gerät"))
    if not g.get("seriennr"):
        raise AnlageFehler("Die Seriennummer des Wechselrichters ist nicht lesbar")
    d = lade(daten)
    if any(w.get("seriennr") == g["seriennr"] for w in d["wechselrichter"]):
        raise AnlageFehler("Ist schon übernommen")
    n = _name(name) if name else ad.standardname(g)
    if any(w["name"].lower() == n.lower() for w in d["wechselrichter"]):
        raise AnlageFehler("Der Name ist schon vergeben")
    eintrag = {"schluessel": g["seriennr"], "seriennr": g["seriennr"], "name": n, "modell": g.get("modell"), "art": g["art"], "ip": None, "adapter": adapter_id,
               "schnittstelle": {"typ": "RS485", "baud": g.get("baud"), "adresse": g.get("adresse", 1)},
               "transport": {"art": "rs485", "aktiv": True, "adapter": adapter_id, "baud": g.get("baud"), "adresse": g.get("adresse", 1)}, "eingaenge": _eingaenge_standard(g["art"])}
    if g.get("nennleistung_w"):
        eintrag["nennleistung_w"] = g["nennleistung_w"]
        eintrag["nennleistung_quelle"] = "RS485"
    wieder = _archiv_anwenden(daten, eintrag)
    d["wechselrichter"].append(eintrag)
    _speichere(daten, d)
    return wieder


def netzzaehler_waehlen(daten, quelle, erlaubt):
    """Speichert, welcher Zähler der Netzzähler der Anlage ist. `erlaubt` sind die Kennungen der gefundenen Kandidaten; leer/None hebt die Auswahl auf."""
    d = lade(daten)
    if not quelle:
        d.pop("netzzaehler", None)
    else:
        if quelle not in erlaubt:
            raise AnlageFehler("Dieser Zähler ist nicht gefunden worden")
        eintrag = {"quelle": quelle, "gewaehlt": datetime.datetime.now().isoformat(timespec="seconds")}
        if quelle.startswith("adapter:"):
            from emm.kern import adapter
            alt = d.get("netzzaehler") or {}
            gefunden = _leitung(adapter.gefundenes_geraet(daten, quelle[len("adapter:"):]))
            eintrag.update(gefunden or ({k: alt[k] for k in ("baud", "adresse") if k in alt} if alt.get("quelle") == quelle else {}))
        d["netzzaehler"] = eintrag
        messpunkt_austragen(d, quelle)                           # ein Zähler ist Netzzähler oder Zähler im Haus, nie beides
    _speichere(daten, d)


def _leitung(gerat):
    """Baudrate und Adresse eines am Adapter erkannten Zählers oder `{}`."""
    if not gerat or gerat.get("art") != "zaehler" or not gerat.get("baud"):
        return {}
    return {"baud": int(gerat["baud"]), "adresse": int(gerat.get("adresse") or 1)}


def netzzaehler_merken(daten, adapter_id, gerat):
    """Hält nach einer Suche Baudrate und Adresse fest, wenn der Zähler an diesem Adapter schon als Netzzähler eingetragen ist. Der Helfer, der die Verbindung anlegt,
    läuft in einem anderen Prozess und sieht das Suchergebnis sonst nie."""
    d = lade(daten)
    nz = d.get("netzzaehler") or {}
    werte = _leitung(gerat)
    if nz.get("quelle") != "adapter:%s" % adapter_id or not werte or all(nz.get(k) == w for k, w in werte.items()):
        return
    nz.update(werte)
    _speichere(daten, d)


def zusammenfassung(daten):
    """Summe der installierten Leistung und welche Angaben noch fehlen (für die Anzeige und später die Prognose)."""
    d = lade(daten)
    kwp, fehlt = 0.0, []
    for w in d["wechselrichter"]:
        for e in w["eingaenge"]:
            if not e.get("belegt"):
                continue
            if None in (e.get("module"), e.get("modul_wp"), e.get("neigung_grad"), e.get("azimut_grad")):
                fehlt.append("%s, Eingang %d" % (w["name"], e["nr"]))
            else:
                kwp += e["module"] * e["modul_wp"] / 1000.0
    wr_w = sum(w.get("nennleistung_w") or 0 for w in d["wechselrichter"])
    return {"kwp": round(kwp, 2), "unvollstaendig": fehlt, "standort_fehlt": d["standort"]["breite"] is None, "wr_nennleistung_w": wr_w}
