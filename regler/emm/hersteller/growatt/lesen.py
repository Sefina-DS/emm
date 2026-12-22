"""WLAN-Stick (OpenInverterGateway) für den HTTP-Kommunikator lesen: Geräteliste, Abfragepfad und Zeilenformat (nur GET).

Geräte sind die Einträge `art = "http-stick"` in `anlage.json` (`ip`). Zeile in `poll/wlanstick_<Tag>.jsonl` im Format der Erzeuger-Einträge; dazu `phasen` [{"w", "v", "a"}].
Ströme liefert der Stick in Schritten von 0,1 A; die Gesamtleistung kommt deshalb aus `OutputPower`, nicht aus der Summe der Phasen."""
import datetime
import json

from emm.hersteller.growatt import stick

DEV = "wlanstick"


def geraete(quellen):
    try:
        with open(quellen.get("anlage") or "", encoding="utf-8") as f:
            a = json.load(f)
    except (OSError, ValueError):
        return []
    return [{"schluessel": str(w.get("schluessel")), "art": "erzeuger", "name": w.get("name"), "ip": str(w["ip"]),
             "regelbar": w.get("regelbar") is True}
            for w in a.get("wechselrichter", []) if isinstance(w, dict) and w.get("art") == "http-stick" and w.get("ip") and w.get("schluessel")]


def pfad(g):
    return "/status"


def _zahl(s, k):
    x = s.get(k)
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def eintrag(g, status, fehler=None):
    e = {"name": g["name"], "w": None, "v": None, "wh": None, "rueck_wh": None, "heute_wh": None, "temp_c": None, "erreichbar": None, "eingaenge": [], "phasen": []}
    if fehler is None and (not isinstance(status, dict) or _zahl(status, "OutputPower") is None):
        fehler = "Keine Messwerte in der Antwort"
    if fehler is not None:
        e["fehler"] = fehler
        return e
    kwh = lambda k: None if _zahl(status, k) is None else round(_zahl(status, k) * 1000, 1)
    e.update(w=_zahl(status, "OutputPower"), v=_zahl(status, "L1ThreePhaseGridVoltage"), wh=kwh("TotalGenerateEnergy"), heute_wh=kwh("TodayGenerateEnergy"),
             temp_c=_zahl(status, "InverterTemperature"), erreichbar=True)
    for n in stick.eingaenge(status):
        e["eingaenge"].append({"w": _zahl(status, "PV%dInputPower" % n), "v": _zahl(status, "PV%dVoltage" % n), "a": _zahl(status, "PV%dInputCurrent" % n),
                               "heute_wh": kwh("PV%dEnergyToday" % n)})
    for n in (1, 2, 3):
        if _zahl(status, "L%dThreePhaseGridVoltage" % n) is not None:
            e["phasen"].append({"w": _zahl(status, "L%dThreePhaseGridOutputPower" % n), "v": _zahl(status, "L%dThreePhaseGridVoltage" % n),
                                "a": _zahl(status, "L%dThreePhaseGridOutputCurrent" % n)})
    return e


def zeile(lasten, erzeuger, jetzt):
    return {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": DEV, "erzeuger": erzeuger}
