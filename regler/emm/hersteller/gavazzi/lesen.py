"""Treiber `gavazzi` für den Modbus-TCP-Kommunikator (`emm.betrieb.kommunikator_modbus`): Geräteliste, Abfrage und Zeilenformat der Zähler, die als Erzeuger eingerichtet sind. Nur lesend.

Geräte (ohne Eintrag wird nichts gelesen):
- Erzeuger: Einträge in `konfig/anlage.json` unter `wechselrichter` mit `art` = `modbus-zaehler` (die Erzeugungsanlage hinter dem Zähler).
- Netzzähler: der Zähler in `modbus_zaehler`, den `netzzaehler.quelle` (`modbus:<Seriennummer oder Adresse>`) wählt. Zeile in `poll/zaehler_<Tag>.jsonl` im Format des Shelly-Zählers:
  {"t", "ts", "dev": "zaehler", "quelle": "modbus", "netz_w" (Bezug positiv), "l", "v", "i", "f", "bezug_wh", "einsp_wh"} oder {"t", "ts", "dev", "quelle", "fehler"}.
  Das Vorzeichen ist das des Geräts; ob der Zähler richtig herum sitzt (Bezug positiv), ist am echten Gerät zu prüfen.
Zeile in `poll/erzeugerzaehler_<Tag>.jsonl`: {"t", "ts", "dev": "erzeugerzaehler", "erzeuger": [Eintrag, ...]}; Eintrag: {"name", "w" (Rohwert wie gemessen, positiv = Bezug des Zählers),
"l": [W L1..L3], "v", "i", "pf", "f", "bezug_wh", "einsp_wh"} oder bei Fehler dieselben Felder `None` plus "fehler". Das Vorzeichen der Erzeugung bestimmt die Anzeige
(`vorzeichen` des Eintrags, Vorgabe `auto`), wie bei den Shelly-Erzeugern; der Treiber ändert die Rohwerte nicht."""
import datetime
import json
import os

from emm.hersteller.gavazzi import em24

DEV = "erzeugerzaehler"
ART = "erzeugungszaehler"
ART_NETZ = "netzzaehler"
ART_AKKU = "akku"
ART_MESS = "messpunkt"                  # Zähler im Haus
DEV_AKKU = "akku"
ANLAGE_ART = "modbus-zaehler"


def geraete(quellen):
    """Zähler als Erzeuger aus `quellen["anlage"]` (auch PV-Wechselrichter hinter einem Victron GX mit `treiber`); jeder Durchlauf neu. Jedes: {"schluessel", "name", "ip", "port", "unit", "art"}."""
    try:
        with open(quellen.get("anlage") or "", encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    erg = []
    for w in d.get("wechselrichter") or []:
        if isinstance(w, dict) and w.get("art") == ANLAGE_ART and w.get("ip"):
            erg.append({"schluessel": w.get("schluessel") or "modbus-zaehler:%s" % w["ip"], "name": w.get("name") or w["ip"], "ip": w["ip"], "port": w.get("port") or 502,
                        "unit": w.get("unit") if w.get("unit") is not None else 1, "art": ART, "treiber": w.get("treiber")})
    q = (d.get("netzzaehler") or {}).get("quelle")
    if isinstance(q, str) and q.startswith("modbus:"):
        for z in d.get("modbus_zaehler") or []:
            if isinstance(z, dict) and z.get("ip") and (z.get("seriennr") or z["ip"]) == q[len("modbus:"):]:
                erg.append({"schluessel": "modbus-zaehler:%s" % (z.get("seriennr") or z["ip"]), "name": z.get("name") or z["ip"], "ip": z["ip"], "port": z.get("port") or 502,
                            "unit": z.get("unit") if z.get("unit") is not None else 1, "art": ART_NETZ, "treiber": z.get("treiber")})
                break
    for m in d.get("messpunkte") or []:                              # Zähler im Haus
        q2 = m.get("quelle") if isinstance(m, dict) else None
        z = next((z for z in d.get("modbus_zaehler") or [] if isinstance(z, dict) and z.get("ip") and q2 == "modbus:%s" % (z.get("seriennr") or z["ip"])), None)
        if z is not None:
            erg.append({"schluessel": "messpunkt:%s" % q2, "name": m.get("name") or z["ip"], "ip": z["ip"], "port": z.get("port") or 502,
                        "unit": z.get("unit") if z.get("unit") is not None else 1, "art": ART_MESS, "treiber": z.get("treiber"), "quelle": q2})
    erg.extend(_akkus(quellen.get("anlage") or ""))
    return erg


def _akkus(anlage_pfad):
    """Akkus hinter einem Gateway, die im Geräteregister (`geraete.json` neben `anlage.json`) als Akku eingerichtet **und aktiv** sind: Fund mit `treiber` und Batterie-Unit."""
    try:
        with open(os.path.join(os.path.dirname(anlage_pfad), "geraete.json"), encoding="utf-8") as f:
            reg = json.load(f)
    except (OSError, ValueError):
        return []
    erg = []
    for k, g in (reg.get("geraete") or {}).items():
        fund = g.get("fund") or {}
        ang = fund.get("angaben") or {}
        if isinstance(g.get("akku"), dict) and g["akku"].get("zustand") == "aktiv" and ang.get("treiber") == "victron-gx" and ang.get("teiltyp") == "battery" and fund.get("adresse"):
            erg.append({"schluessel": k, "name": g.get("name") or fund["adresse"], "ip": fund["adresse"], "port": ang.get("port") or 502, "unit": ang.get("unit"),
                        "art": ART_AKKU, "treiber": "victron-gx"})
    return erg


def zugang(g):
    """Was für den Ladeschalter eines Akkus gemerkt werden muss (überlebt einen Neustart)."""
    return {k: g.get(k) for k in ("ip", "port", "unit", "treiber", "art")}


def ladeschalter(g, timeout=2.0):
    """Ladeschalter der Akkupflege für dieses Gerät oder `None`, wenn es so nicht laden kann."""
    if g.get("art") == ART_AKKU and g.get("treiber") == "victron-gx":
        from emm.hersteller.victron import laden
        return laden.Ladeschalter(g["ip"], g["port"], g["unit"], timeout)
    return None


def lese(g, timeout):
    """Ein Lesevorgang (Verbindung je Vorgang); Rohwerte. Mit `treiber` = `victron-gx` ist das Gerät ein Netzzähler oder ein PV-Wechselrichter hinter einem Victron GX. Mit `treiber` = `anker` ist es der Netzzähler von Anker."""
    if g.get("treiber") == "victron-gx":
        from emm.hersteller.victron import gx
        if g.get("art") == ART_AKKU:
            from emm.hersteller.victron import mqtt
            return dict(gx.lese_akku(g["ip"], g["port"], g["unit"], timeout), **mqtt.zusatz(g["ip"], g["unit"]))
        return (gx.lese_netz if g.get("art") in (ART_NETZ, ART_MESS) else gx.lese_pv)(g["ip"], g["port"], g["unit"], timeout)
    if g.get("treiber") == "anker":
        from emm.hersteller.anker import zaehler
        return zaehler.lese_netz(g["ip"], g["port"], g["unit"], timeout)
    return em24.lese(g["ip"], g["port"], g["unit"], timeout)


def eintrag(g, werte, fehler=None):
    if g.get("art") == ART_AKKU:
        e = {"name": g["name"], "soc": None, "w": None, "v": None, "a": None, "temp_c": None, "kapazitaet_ah": None, "soh": None, "ladestrom_max_a": None}
        if fehler is not None:
            e["fehler"] = fehler
        else:
            e.update({k: werte.get(k) for k in ("soc", "w", "v", "a", "temp_c", "kapazitaet_ah", "soh", "ladestrom_max_a")})
            e.update({k: werte[k] for k in ("installiert_kwh", "installiert_ah", "entnommen_ah", "soc_bms", "zellen", "zelle_min_v", "zelle_max_v", "zelle_min", "zelle_max",
                                           "temp_min_c", "temp_max_c", "sperrt_laden", "sperrt_entladen") if k in werte})
        return e
    e = {"name": g["name"], "w": None, "l": None, "v": None, "i": None, "pf": None, "f": None, "bezug_wh": None, "einsp_wh": None}
    if fehler is not None:
        e["fehler"] = fehler
    else:
        e.update({k: werte.get(k) for k in ("w", "l", "v", "i", "pf", "f", "bezug_wh", "einsp_wh")})
    return e


def netz_zeile(eintrag, jetzt):
    """Zeile des Netzzählers im Format von `poll/zaehler_<Tag>.jsonl` (siehe oben) aus dem Eintrag des Treibers."""
    z = {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": "zaehler", "quelle": "modbus"}
    if eintrag.get("fehler") is not None:
        z["fehler"] = eintrag["fehler"]
    else:
        z.update(netz_w=eintrag["w"], l=eintrag["l"], v=eintrag["v"], i=eintrag["i"], f=eintrag["f"], bezug_wh=eintrag["bezug_wh"], einsp_wh=eintrag["einsp_wh"])
    return z


def messpunkt_zeile(g, eintrag, jetzt):
    """Zeile eines Zählers im Haus (`poll/messpunkt_<Tag>.jsonl`)."""
    z = netz_zeile(eintrag, jetzt)
    z.update(dev="messpunkt", messpunkt=g["quelle"])
    return z


def akku_zeile(akkus, jetzt):
    """Zeile in `poll/akku_<Tag>.jsonl`: {"t", "ts", "dev": "akku", "akkus": [{"name", "soc" (Prozent), "w" (Laden positiv), "v", "a", "temp_c", "kapazitaet_ah", "soh"} oder mit "fehler"]}."""
    return {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": DEV_AKKU, "akkus": akkus}


def zeile(lasten, erzeuger, jetzt):
    return {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": DEV, "erzeuger": erzeuger}
