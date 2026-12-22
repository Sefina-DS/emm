"""Eine Geräte-Suche für alles: ein Knopf startet nacheinander alle Suchen, die der Anwender als „gibt es bei mir“ angehakt hat (`konfig/suchauswahl.json`).
Die WLAN-Dongles der Wechselrichter sind Modbus-TCP-Geräte und gehören zur Art „Modbus TCP“: Ist sie angehakt, läuft nach der Modbus-Suche die Dongle-Suche (eigenes
Protokoll auf demselben Port, darum nacheinander, nie gleichzeitig).

Die Einzelsuchen (USB-RS485, Shelly, Modbus TCP mit Dongles, OpenDTU) bleiben, was sie waren: nur lesend, Funde gehen ins Geräteregister. Hier wird nur ihre Auswahl
gespeichert und ihr Ablauf nacheinander gesteuert (eine nach der anderen, damit das Netz nicht mehrfach gleichzeitig belastet wird), mit einem gemeinsamen Stand
`status()`: `{"laeuft", "start", "ende", "schritte": [{"id", "name", "zustand": "wartet"|"laeuft"|"fertig"|"fehler", "text"}]}`."""
import json
import os
import threading
import time

DATEI = "suchauswahl.json"
ARTEN = (("usb", "USB-RS485-Adapter"), ("shelly", "Shellys (WLAN)"), ("modbus", "Modbus TCP (Zähler, Victron GX, WLAN-Dongles der Wechselrichter)"), ("dtu", "OpenDTU und WLAN-Sticks (HTTP)"))
STANDARD = {"usb": True, "shelly": True, "modbus": True, "dtu": True}
MAX_WARTEN_S = 300.0

_lock = threading.Lock()
_stand = {"laeuft": False, "start": None, "ende": None, "schritte": []}


class SuchFehler(Exception):
    pass


def _pfad(daten):
    return os.path.join(daten, "konfig", DATEI)


def lade_auswahl(daten):
    """`{id: bool}`; fehlt die Datei oder ein Eintrag, gilt der Standard."""
    erg = dict(STANDARD)
    try:
        with open(_pfad(daten), "r", encoding="utf-8") as f:
            d = json.load(f)
        for k, _ in ARTEN:
            if isinstance(d.get(k), bool):
                erg[k] = d[k]
    except (OSError, ValueError, AttributeError):
        pass
    return erg


def speichere_auswahl(daten, neu):
    if not isinstance(neu, dict) or not all(k in dict(ARTEN) and isinstance(v, bool) for k, v in neu.items()):
        raise SuchFehler("Ungültige Auswahl")
    erg = lade_auswahl(daten)
    erg.update(neu)
    p = _pfad(daten)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(erg, f, indent=1)
    os.replace(tmp, p)
    return erg


def status(daten=None):
    with _lock:
        s = json.loads(json.dumps(_stand))
    s["auswahl"] = lade_auswahl(daten) if daten is not None else dict(STANDARD)
    s["arten"] = [{"id": k, "name": n} for k, n in ARTEN]
    return s


def _warte(laeuft, max_s=MAX_WARTEN_S, takt=1.0):
    """Wartet, bis `laeuft()` falsch ist (höchstens `max_s`); gibt zurück, ob es geendet hat."""
    ende = time.time() + max_s
    while time.time() < ende:
        if not laeuft():
            return True
        time.sleep(takt)
    return False


# ---- Die Einzelsuchen (blockieren bis zum Ende; Rückgabe: kurzer Text) ----

def _usb(daten):
    from emm.kern import adapter, anlage, geraeteregister
    belegt = {w.get("adapter") for w in anlage.lade(daten).get("wechselrichter", []) if w.get("adapter")}
    n = 0
    for a in adapter.status(daten):
        if a["id"] in belegt:
            continue
        if a.get("belegt_von"):
            try:
                geraeteregister.adapter_erkennen(daten, a["id"])
                n += 1
            except geraeteregister.RegisterFehler:
                pass
        else:
            ok, _ = adapter.scan_starten(a["id"], daten=daten)
            if ok:
                _warte(lambda i=a["id"]: any(x["id"] == i and (x.get("scan") or {}).get("laeuft") for x in adapter.status(daten)))
                n += 1
    return "%d Adapter geprüft" % n


def _shelly(daten):
    from emm.kern import lasten
    lasten.suche_starten(daten)
    _warte(lambda: lasten.suche_status(daten).get("laeuft"))
    s = lasten.suche_status(daten)
    if s.get("fehler"):
        raise SuchFehler(s["fehler"])
    return "%d Geräte" % len(s.get("ergebnis") or [])


def _modbus_und_dtu(daten, modbus, dtu):
    from emm.kern import modbus_suche
    modbus_suche.suche_starten(daten, None, modbus=modbus, http=dtu)
    _warte(lambda: modbus_suche.suche_status().get("laeuft"))
    s = modbus_suche.suche_status()
    if s.get("fehler"):
        raise SuchFehler(s["fehler"])
    teile = []
    if modbus:
        teile.append("%d Modbus-Geräte" % (len(s.get("ergebnis") or []) + len(s.get("unbekannt") or [])))
    if dtu:
        teile.append("%d HTTP-Geräte" % len(s.get("http") or []))
    return ", ".join(teile)


def _schritte(auswahl):
    """[(id, Name, Funktion)] der angehakten Suchen. Modbus und OpenDTU laufen in einem Durchgang über das Netz."""
    namen = dict(ARTEN)
    erg = []
    if auswahl.get("usb"):
        erg.append(("usb", namen["usb"], _usb))
    if auswahl.get("shelly"):
        erg.append(("shelly", namen["shelly"], _shelly))
    if auswahl.get("modbus") or auswahl.get("dtu"):
        titel = " und ".join(namen[k].split(" (")[0] for k in ("modbus", "dtu") if auswahl.get(k))
        erg.append(("modbus" if auswahl.get("modbus") else "dtu", titel, lambda d, m=bool(auswahl.get("modbus")), t=bool(auswahl.get("dtu")): _modbus_und_dtu(d, m, t)))
    return erg


def _lauf(daten, schritte):
    try:
        for i, (_, _, fn) in enumerate(schritte):
            with _lock:
                _stand["schritte"][i]["zustand"] = "laeuft"
            try:
                text = fn(daten)
                z = ("fertig", text)
            except Exception as e:                                       # ein Fehler einer Suche beendet die übrigen nicht
                z = ("fehler", str(e) or type(e).__name__)
            with _lock:
                _stand["schritte"][i].update(zustand=z[0], text=z[1])
    finally:
        with _lock:
            _stand["laeuft"] = False
            _stand["ende"] = time.time()


def starten(daten):
    """Startet die Suche über alle angehakten Arten im Hintergrund; `False`, wenn schon eine läuft. Ohne eine angehakte Art: `SuchFehler`."""
    schritte = _schritte(lade_auswahl(daten))
    if not schritte:
        raise SuchFehler("Es ist keine Gerätesorte angehakt, die gesucht werden soll")
    with _lock:
        if _stand["laeuft"]:
            return False
        _stand.update(laeuft=True, start=time.time(), ende=None,
                      schritte=[{"id": i, "name": n, "zustand": "wartet", "text": ""} for i, n, _ in schritte])
    threading.Thread(target=_lauf, args=(daten, schritte), daemon=True).start()
    return True
