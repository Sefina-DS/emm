"""OpenDTU lesen (HTTP, nur GET, ohne Anmeldung) für den HTTP-Kommunikator: Geräteliste, Abfragepfad und Zeilenformat.

Geräte sind die Einträge `art = "opendtu"` in `anlage.json` (`ip`, `seriennr`). Je Wechselrichter ein Aufruf `GET /api/livedata/status?inv=<Seriennummer>` (so liefert die OpenDTU die
AC-Seite, jeden DC-Eingang und die Werte des Wechselrichters; Aufbau an einer echten OpenDTU gelesen, 20.12.2026). Zeile in `poll/opendtu_<Tag>.jsonl`:
{"t", "ts", "dev": "opendtu", "erzeuger": [{"name", "w" (AC-Leistung, Erzeugung positiv), "v", "wh" (Gesamtertrag in Wh), "rueck_wh": null, "heute_wh", "temp_c", "erreichbar",
"eingaenge": [{"w", "v", "a", "heute_wh"}], "fehler"?}]}. Das Format der Erzeuger-Einträge entspricht dem der Shelly-Aufzeichnung (`w` ist der Rohwert, Vorzeichen `positiv`)."""
import datetime
import json

DEV = "opendtu"


def _json(pfad):
    try:
        with open(pfad, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def geraete(quellen):
    """Wechselrichter an einer OpenDTU aus `quellen["anlage"]`: [{"schluessel", "art": "erzeuger", "name", "ip", "serial"}]."""
    erg = []
    for w in (_json(quellen.get("anlage") or "") or {}).get("wechselrichter", []):
        if isinstance(w, dict) and w.get("art") == "opendtu" and w.get("ip") and w.get("seriennr"):
            erg.append({"schluessel": str(w.get("schluessel") or "opendtu:%s" % w["seriennr"]), "art": "erzeuger", "name": w.get("name"), "ip": str(w["ip"]), "serial": str(w["seriennr"]),
                        "regelbar": w.get("regelbar") is True, "nennleistung_w": w.get("nennleistung_w")})
    return erg


def pfad(g):
    return "/api/livedata/status?inv=%s" % g["serial"]


def _wert(gruppe, name):
    """Ein Messwert aus einer Gruppe (AC, DC-Eingang, INV): die OpenDTU liefert entweder die Zahl oder `{"v": Zahl, "u": Einheit}`."""
    x = (gruppe or {}).get(name)
    if isinstance(x, dict):
        x = x.get("v")
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def eintrag(g, status, fehler=None):
    """Ein Eintrag der Zeile aus der Antwort der OpenDTU oder dem Fehlertext. Ist der Wechselrichter nicht erreichbar (zum Beispiel nachts), steht 0 W und `erreichbar` false;
    ein Fehler der Abfrage selbst (OpenDTU nicht erreichbar) setzt `fehler` und keine Messwerte."""
    e = {"schluessel": g["schluessel"], "name": g["name"], "w": None, "v": None, "wh": None, "rueck_wh": None, "heute_wh": None, "temp_c": None, "erreichbar": None, "eingaenge": []}
    if fehler is not None:
        e["fehler"] = fehler
        return e
    wr = next((x for x in (status or {}).get("inverters") or [] if isinstance(x, dict) and str(x.get("serial")) == g["serial"]), None)
    if wr is None:
        e["fehler"] = "Wechselrichter nicht in der Antwort"
        return e
    ac = ((wr.get("AC") or {}).get("0")) or ((wr.get("AC") or {}).get(0)) or {}
    inv = ((wr.get("INV") or {}).get("0")) or {}
    e["erreichbar"] = bool(wr.get("reachable"))
    w = _wert(ac, "Power")
    e["w"] = (0.0 if not e["erreichbar"] else None if w is None else round(w, 1))
    e["v"] = _wert(ac, "Voltage")
    yt = _wert(inv, "YieldTotal")
    e["wh"] = None if yt is None else round(yt * 1000, 1)
    e["heute_wh"] = _wert(inv, "YieldDay")
    e["temp_c"] = _wert(inv, "Temperature")
    dc = wr.get("DC") or {}
    for k in sorted(dc, key=lambda x: int(x) if str(x).isdigit() else 0):
        x = dc[k]
        if isinstance(x, dict):
            e["eingaenge"].append({"w": None if not e["erreichbar"] else _wert(x, "Power"), "v": _wert(x, "Voltage"), "a": _wert(x, "Current"), "heute_wh": _wert(x, "YieldDay")})
    return e


def zeile(lasten, erzeuger, jetzt):
    return {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": DEV, "erzeuger": erzeuger}
