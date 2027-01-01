"""Geräteregister (`PLAN_GERAETE.md`, Schritt 2): alle bekannten Geräte mit den Funktionen, die sie anbieten, und deren Zustand `aktiv` oder `inaktiv`.

Grundsatz: **Es gibt keine zweite Wahrheit.** Der Zustand von `wechselrichter`, `erzeuger`, `last` und `netzzaehler` wird aus `anlage.json` und `lasten.json` abgeleitet
(Eintrag vorhanden = aktiv; Netzzähler = gewählte Quelle). Das Register (`konfig/geraete.json`) hält nur, was es sonst nirgends gibt: welche Geräte bekannt sind, welche
Funktionen sie anbieten, den Zustand und die Kapazität der Akkus und die **Sicherung** (Kopie des Eintrags) von Funktionen, die inaktiv geschaltet wurden, damit
Aktivieren sie unverändert zurückbringt.

**Funde** (Schritt 4a): Die Suchen tragen jedes gefundene Gerät mit Typ, Generation und Adresse ein (`funde_eintragen`). Ein Fund ist „nicht eingerichtet“, bis er über
die vorhandene Übernahme in `anlage.json`/`lasten.json` steht; bis dahin lässt er sich nicht schalten, nur entfernen (`entfernen`). Ein Gerät wird über seine Kennung
(Seriennummer, Shelly-Kennung) erkannt, nicht über die IP; wechselt die IP, wird sie nachgeführt.

Es wird nie ein Gerät geschaltet und nichts an ein Gerät geschrieben; geändert werden nur die Konfigurationsdateien.
"""
import datetime
import json
import os
import threading

from emm.kern import speicherorte
from emm.kern import anlage, lasten, messpunkte, treiberregister, zugaenge

DATEI_NAME = "geraete.json"
FUND_NEU, FUND_GESEHEN, FUND_AUSGEBLENDET = "neu", "gesehen", "ausgeblendet"
FUND_STATUS = (FUND_NEU, FUND_GESEHEN, FUND_AUSGEBLENDET)
FUNKTIONEN = ("wechselrichter", "akku", "laderegler", "netzzaehler", "haushaltszaehler", "lastenzaehler", "erzeuger", "last")
AKTIV, INAKTIV = "aktiv", "inaktiv"
QUELLEN_KAPAZITAET = ("geraet", "manuell")

_lock = threading.Lock()


class RegisterFehler(Exception):
    pass


MELDUNG_NICHT_EINGERICHTET = "Dieses Gerät ist noch nicht eingerichtet; es wird zuerst unter „Gerät hinzufügen“ eingerichtet"


def _pfad(daten):
    return os.path.join(daten, "konfig", DATEI_NAME)


def _leer():
    return {"version": 1, "geraete": {}}


def lade(daten):
    """Das Register, mit dem Akku-Angebot so, wie die Geräte es gerade melden (`akkuwerte.akku_erkannt`)."""
    from emm.kern import akkuwerte
    d = _lade_roh(daten)
    for g in d["geraete"].values():
        da = akkuwerte.akku_erkannt(daten, g.get("art")) if "wechselrichter" in (g.get("angebot") or []) else None
        if da is True:
            g["angebot"] = _sortiert(set(g["angebot"]) | {"akku"})
            g.setdefault("akku", {"zustand": INAKTIV, "kapazitaet_kwh": None, "quelle": "manuell"})      # nie von selbst eingebunden
        elif da is False:
            g["angebot"] = [f for f in g["angebot"] if f != "akku"]
    return d


def _lade_roh(daten):
    with _lock:
        try:
            with open(_pfad(daten), "r", encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or not isinstance(d.get("geraete"), dict):
                raise ValueError
            return d
        except (OSError, ValueError):
            return _leer()


def _speichere(daten, d):
    pfad = _pfad(daten)
    tmp = pfad + ".tmp"
    with _lock:
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        speicherorte.ersetze(tmp, pfad)


def _shelly_kennung(schluessel):
    return str(schluessel).split("#", 1)[0]


def _angebot_wechselrichter(art):
    """Funktionen eines Wechselrichters der Bauart, aus dem Treiber (Akku und eigene Netzmessung nur, wenn der Treiber sie nennt)."""
    t = treiberregister.treiber_fuer(art)
    fn = ["wechselrichter"]
    if t is not None and "speicher" in (getattr(t, "standard_rollen", None) or ()):
        fn.append("akku")
    if t is not None and getattr(t, "ct_muster", None):
        fn.append("netzzaehler")
    return fn


def _bestand(daten):
    """Geräte laut den Konfigurationsdateien: `{schluessel: {name, art, modell, angebot}}` (nur was dort steht)."""
    a = anlage.lade(daten)
    erg = {}
    for w in a["wechselrichter"]:
        if w.get("art") == "modbus-zaehler" and w.get("treiber"):             # Gerät hinter einem Gateway: nur Erzeuger
            erg[w["schluessel"]] = {"name": w["name"], "art": "gateway-geraet", "modell": w.get("modell"), "angebot": ["erzeuger"]}
        elif w.get("art") == "modbus-zaehler":
            erg[w["schluessel"]] = {"name": w["name"], "art": "modbus-zaehler", "modell": w.get("modell"), "angebot": ["erzeuger", "netzzaehler"]}
        elif w.get("art") == "anker-cloud":
            erg[w["schluessel"]] = {"name": w["name"], "art": "cloud-geraet", "modell": w.get("modell"), "angebot": ["erzeuger"]}
        elif w.get("art") in ("opendtu", "http-stick"):
            erg[w["schluessel"]] = {"name": w["name"], "art": "http-wechselrichter", "modell": w.get("modell"), "angebot": ["erzeuger"]}
        elif w.get("art") == "shelly":
            k = _shelly_kennung(w["schluessel"])
            g = erg.setdefault(k, {"name": w["name"], "art": "shelly", "modell": w.get("modell"), "angebot": ["erzeuger", "last"]})
        else:
            erg[w["schluessel"]] = {"name": w["name"], "art": w.get("art"), "modell": w.get("modell"), "angebot": _angebot_wechselrichter(w.get("art"))}
    for z in a.get("shelly_zaehler", []):
        if z.get("ip"):
            erg["shelly-zaehler:%s" % z["ip"]] = {"name": z.get("name") or "Netzzähler", "art": "shelly-zaehler", "modell": z.get("modell"), "angebot": ["netzzaehler"]}
    for z in a.get("modbus_zaehler", []):
        if z.get("ip"):
            k = anlage.modbus_zaehler_schluessel(z)
            erg.setdefault(k, {"name": z.get("name") or "Netzzähler", "art": "modbus-zaehler", "modell": z.get("modell"),
                               "angebot": ["netzzaehler"] if z.get("treiber") else ["erzeuger", "netzzaehler"]})
    for x in lasten.lade(daten)["lasten"]:
        k = x.get("kennung") or _shelly_kennung(x["schluessel"])
        erg.setdefault(k, {"name": x["name"], "art": "shelly", "modell": x.get("modell"), "angebot": ["erzeuger", "last"]})
    return erg


def bekannte_adressen(daten):
    """Alle Adressen, unter denen das Register ein Gerät kennt (Fund und Wege), für die gezielte Nachfrage der Suchen."""
    ips = set()
    try:
        for g in lade(daten)["geraete"].values():
            ips.add((g.get("fund") or {}).get("adresse"))
            ips.update((w or {}).get("adresse") for w in (g.get("wege") or {}).values())
    except Exception:
        pass
    return {i for i in ips if isinstance(i, str) and i}


def _adressen_anderer_geraete(daten, d):
    """Adressen, unter denen schon ein anderes Gerät als „unbekanntes Modbus-Gerät“ geführt wird: Funde und Wege der übrigen Register-Einträge, Lasten, Wechselrichter und
    Zähler der Anlage. Ein Gerät mit mehreren Diensten (zum Beispiel Shelly Gen4 mit Modbus-Port) soll nur einmal in der Liste stehen."""
    ips = set()
    for g in d["geraete"].values():
        if g.get("art") == "modbus-geraet":
            continue
        ips.add((g.get("fund") or {}).get("adresse"))
        ips.update((w or {}).get("adresse") for w in (g.get("wege") or {}).values())
    a = anlage.lade(daten)
    ips.update(w.get("ip") for w in a.get("wechselrichter", []))
    ips.update(z.get("ip") for k in ("shelly_zaehler", "modbus_zaehler") for z in a.get(k, []) or [])
    ips.update(x.get("ip") for x in lasten.lade(daten).get("lasten", []))
    ips.discard(None)
    return ips


def aufbauen(daten):
    """Ergänzt das Register um alle Geräte aus den Konfigurationsdateien; wiederholbar, nichts Vorhandenes geht verloren (auch inaktive Geräte bleiben stehen).
    Beim ersten Mal erhält der erste Akku-fähige Wechselrichter die bisherige Anlagenkapazität (`akku.kapazitaet_kwh`, Quelle `manuell`)."""
    anlage.modbus_rolle_umstellen(daten)           # frühere Rolle „Erzeugungszähler“ -> Erzeuger (einmalig, danach ohne Wirkung)
    d = _lade_roh(daten)
    vorher = json.dumps(d, sort_keys=True)
    erste_ausgabe = not any("akku" in g for g in d["geraete"].values())
    kap = (anlage.lade(daten).get("akku") or {}).get("kapazitaet_kwh")
    for k, b in _bestand(daten).items():
        g = d["geraete"].setdefault(k, {"sicherung": {}})
        g.update({"name": b["name"], "art": b["art"], "modell": b["modell"]})
        g["angebot"] = _sortiert(set(b["angebot"]) | set(g.get("angebot", [])))
        if "akku" in g["angebot"] and "akku" not in g:
            g["akku"] = {"zustand": AKTIV, "kapazitaet_kwh": None, "quelle": "manuell"}
    doppelt = _adressen_anderer_geraete(daten, d)
    for k in [k for k, g in d["geraete"].items() if g.get("art") == "modbus-geraet" and (g.get("fund") or {}).get("adresse") in doppelt]:
        del d["geraete"][k]                               # derselbe Rechner ist schon als anderes Gerät bekannt (Dublette)
    for g in d["geraete"].values():                       # Funktionen, die es nicht mehr gibt (frühere Rolle „Erzeugungszähler“), fallen auch bei Funden weg
        if isinstance(g.get("fund"), dict) and "angebot" in g["fund"]:
            g["fund"]["angebot"] = _sortiert(g["fund"]["angebot"]) or (["erzeuger"] if g.get("art") == "modbus-zaehler" else [])
            g["angebot"] = _sortiert(set(g.get("angebot", [])) | set(g["fund"]["angebot"]))
        else:
            g["angebot"] = _sortiert(g.get("angebot", []))
    if erste_ausgabe and isinstance(kap, (int, float)) and not isinstance(kap, bool) and kap > 0:
        erster = next((g for g in d["geraete"].values() if "akku" in g), None)
        if erster is not None:
            erster["akku"]["kapazitaet_kwh"] = float(kap)
    if json.dumps(d, sort_keys=True) != vorher or not os.path.exists(_pfad(daten)):
        _speichere(daten, d)           # nur bei Änderung: die Anzeige ruft das regelmäßig auf
    return d


def _wr_eintraege(daten, schluessel, funktion):
    """Einträge in `anlage.json` zu Gerät und Funktion (`wechselrichter`: weder Shelly noch Modbus-Zähler; `erzeuger`: Shelly-Komponenten dieser Kennung oder der Modbus-Zähler selbst)."""
    a = anlage.lade(daten)
    if funktion == "wechselrichter":
        return [w for w in a["wechselrichter"] if w["schluessel"] == schluessel and w.get("art") not in ("shelly", "modbus-zaehler", "opendtu", "http-stick", "anker-cloud")]
    return ([w for w in a["wechselrichter"] if w.get("art") == "shelly" and _shelly_kennung(w["schluessel"]) == schluessel]
            + [w for w in a["wechselrichter"] if w.get("art") in ("modbus-zaehler", "opendtu", "http-stick", "anker-cloud") and w["schluessel"] == schluessel])


def _last_eintraege(daten, schluessel):
    return [x for x in lasten.lade(daten)["lasten"] if (x.get("kennung") or _shelly_kennung(x["schluessel"])) == schluessel]


def _netz_id(schluessel, g):
    if g.get("art") == "shelly-zaehler":
        return "shelly:%s" % schluessel.split(":", 1)[1]
    if g.get("art") == "modbus-zaehler":
        return "modbus:%s" % schluessel.split(":", 1)[1]
    return "wr:%s" % schluessel


def _modbus_netz_eintrag(daten, schluessel):
    """Der Eintrag eines Modbus-Zählers in der Liste der bekannten Netzzähler (`modbus_zaehler`), sonst None."""
    return next((z for z in anlage.lade(daten).get("modbus_zaehler") or [] if anlage.modbus_zaehler_schluessel(z) == schluessel), None)


def _sortiert(funktionen):
    """Funktionen in der festen Reihenfolge; was es nicht (mehr) gibt (zum Beispiel die frühere Rolle „Erzeugungszähler“), fällt weg."""
    return sorted((f for f in set(funktionen) if f in FUNKTIONEN), key=FUNKTIONEN.index)


def _norm(v):
    return "".join(c for c in str(v or "") if c.isalnum()).upper()


def _ident(schluessel, g):
    """Kennung des **gemessenen Geräts** (Seriennummer oder MAC, groß, ohne Trennzeichen), unabhängig davon, über welchen Weg es gelesen wird; `None`, wenn nicht bekannt.
    Dasselbe Gerät kann über mehrere Wege erscheinen (zum Beispiel ein Zähler direkt und derselbe hinter einem Gateway)."""
    ang = (g.get("fund") or {}).get("angaben") or {}
    v = ang.get("ident") or ang.get("seriennr") or ang.get("mac")
    if not v and str(schluessel).startswith("modbus-zaehler:"):
        v = str(schluessel).split(":", 1)[1]
    v = "".join(c for c in str(v or "") if c.isalnum()).upper()
    return v or None


def _anderer_weg_aktiv(daten, reg, schluessel, funktion):
    """Name des Geräts, über das dasselbe gemessene Gerät schon eingebunden ist (Funktion Erzeuger oder Netzzähler aktiv), sonst `None`. Ein Gerät wird nur über **einen** Weg
    eingebunden, sonst würde es doppelt gezählt."""
    if funktion not in ("erzeuger", "netzzaehler"):
        return None
    ident = _ident(schluessel, reg["geraete"][schluessel])
    if ident is None:
        return None
    for k, g in reg["geraete"].items():
        if k != schluessel and _ident(k, g) == ident and any(zustand(daten, k, f, reg) == AKTIV for f in ("erzeuger", "netzzaehler")):
            return g.get("name") or k
    return None


WEG_NAMEN = {"opendtu": "OpenDTU", "http-wechselrichter": "HTTP", "http-stick": "WLAN-Stick", "modbus-zaehler": "Modbus-Zähler", "gateway-geraet": "Gateway", "shelly": "Shelly", "shelly-zaehler": "Shelly", "cloud-geraet": "Anker-Cloud"}


def _doppelwege(daten, reg):
    """{Schlüssel: {"art": "belegt"|"auch", "name", "weg", "treiber"}} für Geräte, die dasselbe gemessene Gerät über einen zweiten Weg zeigen. `belegt`: der andere Weg ist
    schon eingebunden (dieses Gerät lässt sich so nicht einrichten); `auch`: dieses Gerät ist eingebunden und wurde zusätzlich über den anderen Weg gefunden."""
    nach_ident = {}
    for k, g in reg["geraete"].items():
        i = _ident(k, g)
        if i:
            nach_ident.setdefault(i, []).append(k)
    erg = {}
    for ks in nach_ident.values():
        if len(ks) < 2:
            continue
        aktiv = {k: any(zustand(daten, k, f, reg) == AKTIV for f in ("erzeuger", "netzzaehler")) for k in ks}
        for k in ks:
            andere = [x for x in ks if x != k]
            quelle = next((x for x in andere if aktiv[x]), None) if not aktiv[k] else next((x for x in andere if not aktiv[x]), None)
            if quelle is None:
                continue
            q = reg["geraete"][quelle]
            qang = (q.get("fund") or {}).get("angaben") or {}
            ang = (reg["geraete"][k].get("fund") or {}).get("angaben") or {}
            erg[k] = {"art": "auch" if aktiv[k] else "belegt", "name": q.get("name") or quelle,
                      "weg": "Gateway" if q.get("art") == "modbus-zaehler" and qang.get("treiber") else WEG_NAMEN.get(q.get("art"), q.get("art")),
                      "treiber": qang.get("treiber"),
                      "dahinter": bool(ang.get("ident") and ang.get("seriennr") and _norm(ang["ident"]) != _norm(ang["seriennr"]))}
    return erg


def _doppelweg_pruefen(daten, reg, schluessel, funktion):
    n = _anderer_weg_aktiv(daten, reg, schluessel, funktion)
    if n:
        raise RegisterFehler("Dieses Gerät (gleiche Seriennummer) ist schon über „%s“ eingebunden; ein Gerät wird nur über einen Weg eingebunden, sonst zählt es doppelt. "
                             "Erst dort deaktivieren." % n)


def zustand(daten, schluessel, funktion, reg=None):
    """`aktiv` oder `inaktiv`; `None`, wenn das Gerät die Funktion nicht anbietet."""
    reg = reg or lade(daten)
    g = reg["geraete"].get(schluessel)
    if g is None or funktion not in g.get("angebot", []):
        return None
    if funktion in ("wechselrichter", "erzeuger"):
        return AKTIV if _wr_eintraege(daten, schluessel, funktion) else INAKTIV
    if funktion == "last":
        return AKTIV if _last_eintraege(daten, schluessel) else INAKTIV
    if funktion == "netzzaehler":
        return AKTIV if (anlage.lade(daten).get("netzzaehler") or {}).get("quelle") == _netz_id(schluessel, g) else INAKTIV
    if funktion == "akku":
        return (g.get("akku") or {}).get("zustand", INAKTIV)
    if funktion == "laderegler":
        return (g.get("laderegler") or {}).get("zustand", INAKTIV)
    return INAKTIV


def _eingerichtet_fn(daten, reg, bestand, schluessel, funktion):
    """Kann die Funktion ohne Einrichten geschaltet werden? Aktiv, gesichert oder (bei Netzzähler und Akku) das Gerät steht schon in der Anlage."""
    g = reg["geraete"][schluessel]
    return (zustand(daten, schluessel, funktion, reg) == AKTIV or funktion in (g.get("sicherung") or {})
            or (funktion in ("akku", "laderegler") and isinstance(g.get(funktion), dict))             # beim Fund eingerichtet, nur ausgeschaltet
            or (schluessel in bestand and g.get("art") != "cloud-geraet" and funktion in ("netzzaehler", "akku") and not (g.get("art") == "modbus-zaehler" and funktion == "netzzaehler"
                                                                                      and _modbus_netz_eintrag(daten, schluessel) is None)))


def _gateway_von(fund):
    """Schlüssel des Gateways, hinter dem dieser Fund steht (HTTP-Gateway: `http-geraet:<ip>`, Modbus-Gateway: `modbus-zaehler:<Kennung>`), sonst `None`."""
    gw = ((fund or {}).get("angaben") or {}).get("gateway")
    if not gw:
        return None
    return gw if str(gw).startswith(("http-geraet:", "cloud:")) else "modbus-zaehler:%s" % gw


def aufnehmen(daten, schluessel):
    """Nimmt ein gefundenes Gerät (auch ein Gateway) in die Geräteübersicht auf, ohne ihm eine Funktion zu geben. Die Funktionen werden dort eingerichtet."""
    reg = lade(daten)
    g = reg["geraete"].get(schluessel)
    if g is None or not g.get("fund"):
        raise RegisterFehler("Zu diesem Gerät gibt es keinen Fund; bitte erst suchen")
    g["eingebunden"] = True
    if g.get("fund_status") in (FUND_NEU, "ausgeblendet"):
        g["fund_status"] = FUND_GESEHEN
    _speichere(daten, reg)
    return {"hinweis": "Eingebunden. Eingestellt wird es in der Geräteübersicht."}


def fund_status_setzen(daten, schluesselliste, status):
    """Setzt den Zustand von Funden (`neu`, `gesehen`, `ausgeblendet`); `schluesselliste` None = alle Funde, die noch `neu` sind (nur auf `gesehen`). Es wird nichts eingerichtet,
    geschaltet oder gelöscht. Rückgabe: Zahl der geänderten Funde."""
    if status not in FUND_STATUS:
        raise RegisterFehler("Unbekannter Zustand")
    reg = lade(daten)
    if schluesselliste is None:
        if status != FUND_GESEHEN:
            raise RegisterFehler("Ohne Auswahl geht nur „als gesehen markieren“")
        ziele = [k for k, g in reg["geraete"].items() if g.get("fund") and g.get("fund_status") == FUND_NEU]
    else:
        if not isinstance(schluesselliste, list) or not all(isinstance(k, str) for k in schluesselliste):
            raise RegisterFehler("Ungültige Auswahl")
        ziele = [k for k in schluesselliste if k in reg["geraete"] and reg["geraete"][k].get("fund")]
    n = 0
    for k in ziele:
        if (reg["geraete"][k].get("fund_status") or FUND_GESEHEN) != status:
            reg["geraete"][k]["fund_status"] = status
            n += 1
    if n:
        _speichere(daten, reg)
    return n


def geraete(daten):
    """Ansicht für die Oberfläche: Liste der Geräte mit ihren Funktionen, dem Zustand und, wenn es ein Fund ist, den Angaben dazu."""
    reg = lade(daten)
    bestand = _bestand(daten)
    doppel = _doppelwege(daten, reg)
    genutzt = {}                                        # eingerichtete Wechselrichter: der eine Weg, über den sie gelesen werden
    for w in anlage.lade(daten)["wechselrichter"]:
        if w.get("art") == "anker-cloud":
            continue
        t = anlage.transport_von(w)
        genutzt[w.get("seriennr")] = {"weg": t.get("art"), "adresse": t.get("host") or t.get("adapter")}
    direkt = {_ident(k, g) for k, g in reg["geraete"].items() if not str(k).startswith("cloud:")} - {None}          # Kennungen der direkt erreichbaren Geräte
    erg, namen = [], cloud_namen(daten)
    for k, g in reg["geraete"].items():
        fkt = [{"funktion": f, "zustand": zustand(daten, k, f, reg), "eingerichtet": _eingerichtet_fn(daten, reg, bestand, k, f)} for f in g.get("angebot", [])]
        fund = g.get("fund")
        erg.append({"schluessel": k, "genutzt": genutzt.get(k), "name": anzeigename(namen, k, g), "art": g.get("art"), "modell": g.get("modell"), "funktionen": fkt,
                    "teile": teile(daten, k, reg), "messpunkt": messpunkte.gibt(daten, _netz_id(k, g)), "quelle": _netz_id(k, g), "eingerichtet": k in bestand or any(f["eingerichtet"] for f in fkt) or bool(g.get("sicherung")) or bool(g.get("eingebunden")) or messpunkte.gibt(daten, _netz_id(k, g)),
                    "fund": {x: fund.get(x) for x in ("weg", "adresse", "typ", "generation", "erkannt", "unterstuetzt", "grund", "gefunden", "zuletzt_gesehen", "angaben")} if fund else None,
                    "wege": [{"weg": w, "adresse": v.get("adresse"), "zuletzt_gesehen": v.get("zuletzt_gesehen")} for w, v in sorted((g.get("wege") or {}).items())],
                    "fund_status": (g.get("fund_status") or FUND_GESEHEN) if fund else None,                 # ohne Angabe (Register vor dieser Version): schon gesehen
                    "gateway": _gateway_von(fund),
                    "auch_direkt": str(k).startswith("cloud:") and _ident(k, g) in direkt,                # zählt beim direkten Zugang
                    "doppelweg": doppel.get(k), "laderegler": g.get("laderegler"),
                    "zugang": zugaenge.gesetzt(k, zugaenge.pfad_fuer(daten)) if g.get("art") == "http-geraet" else None})
    return erg


# --- Funde -------------------------------------------------------------------------------------------------------------------------------

SHELLY_ZAEHLER_TYPEN = {"SHEM-3": "Shelly 3EM", "SHEM": "Shelly EM", "SPEM-003CEBEU": "Shelly Pro 3EM", "SPEM-002CEBEU50": "Shelly Pro EM-50"}

# Anzeigenamen gängiger Shelly-Modellkennungen (nur Anzeige, ändert nichts an der Unterstützung); was hier fehlt, wird mit der Kennung als „Typ unbekannt“ gezeigt.
SHELLY_NAMEN = {
    "SHSW-1": "Shelly 1", "SHSW-PM": "Shelly 1PM", "SHSW-21": "Shelly 2", "SHSW-25": "Shelly 2.5", "SHPLG-S": "Shelly Plug S", "SHPLG2-1": "Shelly Plug",
    "SHCB-1": "Shelly Color Bulb", "SHRGBW2": "Shelly RGBW2", "SHBLB-1": "Shelly Bulb", "SHDM-1": "Shelly Dimmer", "SHDM-2": "Shelly Dimmer 2",
    "SNSW-001X16EU": "Shelly Plus 1", "SNSW-001P16EU": "Shelly Plus 1PM", "SNSW-002P16EU": "Shelly Plus 2PM", "SNPL-00112EU": "Shelly Plus Plug S",
    "SPSW-001XE16EU": "Shelly Pro 1", "SPSW-001PE16EU": "Shelly Pro 1PM", "SPSW-002PE16EU": "Shelly Pro 2PM", "SPSW-003XE16EU": "Shelly Pro 3",
}


def _fund(schluessel, art, weg, adresse, name, modell, typ, generation, angebot, grund, angaben=None):
    return {"schluessel": schluessel, "art": art, "weg": weg, "adresse": adresse, "name": name, "modell": modell, "typ": typ, "generation": generation,
            "erkannt": bool(typ), "angebot": [f for f in FUNKTIONEN if f in angebot], "unterstuetzt": bool(angebot), "grund": None if angebot else grund,
            "angaben": angaben or {}}


def fund_dongle(g):
    """Fund einer Suche über WLAN-Dongle (`anlage.suche`): Seriennummer, Bauart, Modell, IP, Nennleistung."""
    from emm.kern import adapter as ad
    art = g.get("art")
    return _fund(g["seriennr"], art, "modbus-tcp", g.get("ip"), ad.KURZ.get(art, "Wechselrichter"), g.get("modell"), g.get("modell"), None,
                 _angebot_wechselrichter(art), "Bauart nicht bekannt", {"nennleistung_w": g.get("nennleistung_w")})


def fund_rs485(g, adapter_id):
    """Fund einer Suche an einem USB-RS485-Adapter (`adapter.scan_starten`); ohne Seriennummer gibt es keinen Fund (nicht eindeutig)."""
    from emm.kern import adapter as ad
    if not g.get("seriennr"):
        return None
    art = g.get("art")
    return _fund(g["seriennr"], art, "rs485", adapter_id, ad.KURZ.get(art, "Wechselrichter"), g.get("modell"), g.get("modell"), None,
                 _angebot_wechselrichter(art) if ad._wechselrichter(art) is not None else [], "Messgerät oder unbekannte Bauart",
                 {"baud": g.get("baud"), "adresse": g.get("adresse", 1), "nennleistung_w": g.get("nennleistung_w")})


def fund_shelly(g):
    """Fund einer Suche im Netz (`lasten.suche`): Typ und Generation, soweit erkannt; was das Gerät anbietet, richtet sich nach Schaltern, Messprofil und Modell."""
    from emm.kern import erzeuger
    modell, gen = g.get("modell"), g.get("gen")
    typ = SHELLY_ZAEHLER_TYPEN.get(modell) or (g.get("profil_modell") or {}).get("name") or SHELLY_NAMEN.get(modell)
    angebot = []
    if g.get("unterstuetzt"):
        angebot.append("last")
    if any(k.get("profil") in erzeuger.ERZEUGER_PROFILE for k in g.get("komponenten", [])):
        angebot.append("erzeuger")
    if modell in SHELLY_ZAEHLER_TYPEN:
        angebot.append("netzzaehler")
    grund = ("Generation %s: dieses Gerät wird noch nicht unterstützt" % gen) if isinstance(gen, int) and gen < 2 else "kein Schalter und kein bekanntes Messprofil"
    ausg = g.get("ausgaenge", [])
    eigen = g.get("name") or (ausg[0].get("name") if len(ausg) == 1 else None)          # der im Shelly vergebene Name geht vor dem Typ
    return _fund(g["kennung"], "shelly", "http", g.get("ip"), eigen or typ or modell or "Shelly", modell, typ, gen, angebot, grund,
                 {"mac": g.get("mac"), "firmware": g.get("fw"), "schutz": bool(g.get("schutz")),
                  "komponenten": [{"komponente": k.get("komponente"), "profil": k.get("profil")} for k in g.get("komponenten", [])],
                  "geraetename": g.get("name"),
                  "ausgaenge": [{"id": a.get("id"), "name": a.get("name")} for a in ausg]})


def fund_modbus_zaehler(g):
    """Fund einer Suche nach Modbus-Zählern (`modbus_suche`): Typ, Modell, Seriennummer, Adresse. Ohne Seriennummer gilt die Adresse als Kennung."""
    if g.get("unbekannt"):                                             # Port 502 antwortet, keine Probe kennt das Gerät: nur aufzählen
        return _fund("modbus-geraet:%s" % g.get("ip"), "modbus-geraet", "modbus-tcp", g.get("ip"), "Modbus-Gerät", None, None, None, [],
                     "Gerätetyp unbekannt (kein Treiber für dieses Modbus-Gerät)", {"port": g.get("port", 502)})
    kennung = g.get("seriennr") or g.get("ip")
    return _fund("modbus-zaehler:%s" % kennung, "modbus-zaehler", "modbus-tcp", g.get("ip"), g.get("typ") or "Modbus-Zähler", g.get("modell"), g.get("typ"), None,
                 g.get("angebot") if g.get("angebot") is not None else ["erzeuger", "netzzaehler"], "Kein Netzzähler hinter diesem Gerät gefunden",
                 {"port": g.get("port", 502), "unit": g.get("unit", 1), "seriennr": g.get("seriennr"), "firmware": g.get("firmware"), "erkannt_ueber": g.get("erkannt_ueber"),
                  "treiber": g.get("treiber"), "ident": g.get("ident")})


def fund_http_geraet(g):
    """Fund einer HTTP-Probe (zum Beispiel OpenDTU, `modbus_suche.HTTP_PROBEN`). Es gibt noch keinen Treiber zum Lesen: das Gerät wird nur aufgezählt, mit den Angaben der Probe."""
    typ = g.get("typ") or "HTTP-Gerät"
    return _fund("http-geraet:%s" % g.get("ip"), "http-geraet", "http", g.get("ip"), typ, None, typ if g.get("erkannt") else None, None, [],
                 "Dieses Gerät selbst hat keine Funktion; die Wechselrichter daran sind einzeln einrichtbar",
                 {"hostname": g.get("hostname"), "firmware": g.get("firmware"), "schluessel": g.get("schluessel"), "wechselrichter": g.get("wechselrichter") or [],
                  "erkannt_ueber": "HTTP-Antwort von /api/system/status" + ("" if g.get("erkannt") else " (Schlüssel nicht wie erwartet)")})


def funde_http(g):
    """Alle Funde einer HTTP-Probe zu einem Treffer: das Gateway selbst (Zugang, keine eigene Funktion) und je angeschlossenem Wechselrichter ein Fund `opendtu-wr:<Seriennummer>`,
    der als Erzeuger einrichtbar ist (`http-wechselrichter`)."""
    if g.get("art") == "stick":                               # Stick am Wechselrichter: ein Fund, direkt als Erzeuger einrichtbar
        return [_fund("http-stick:%s" % g.get("mac"), "http-wechselrichter", "http", g.get("ip"), g.get("typ"), g.get("typ"), g.get("typ"), None, ["erzeuger"], "",
                      {"seriennr": g.get("mac"), "ident": g.get("mac"), "eingaenge": g.get("eingaenge"), "nennleistung_w": None, "treiber": "stick", "link": g.get("link"),
                       "erkannt_ueber": "HTTP-Antwort von /status (Stick mit OpenInverterGateway)"})]
    funde = [fund_http_geraet(g)]
    for x in g.get("wechselrichter") or []:
        if not x.get("seriennr"):
            continue
        funde.append(_fund("opendtu-wr:%s" % x["seriennr"], "http-wechselrichter", "http", g.get("ip"), x.get("name") or "Wechselrichter", x.get("modell"), x.get("modell") or "Hoymiles-Wechselrichter",
                           None, ["erzeuger"], "", {"seriennr": x["seriennr"], "ident": x["seriennr"], "eingaenge": x.get("eingaenge"), "nennleistung_w": x.get("nennleistung_w"),
                                                    "gateway": "http-geraet:%s" % g.get("ip"), "treiber": "hoymiles",
                                                    "erkannt_ueber": "Wechselrichter an der OpenDTU %s (aus /api/livedata/status und /api/devinfo/status gelesen)" % g.get("ip")}))
    return funde


def cloud_namen(daten):
    """{Geräteschlüssel: Name} der als Erzeuger eingerichteten Cloud-Geräte. Dieser Name gilt auch für ihren Akku, damit beides zusammen bleibt (auch nach Umbenennen)."""
    return {w["schluessel"]: w["name"] for w in anlage.lade(daten)["wechselrichter"] if str(w.get("schluessel")).startswith("cloud:") and w.get("name")}


def anzeigename(namen, k, g):
    return namen.get(k) or g.get("name")


def funde_cloud(anbieter, anbieter_name, geraete):
    """Funde hinter einer angebundenen Cloud: die Cloud selbst als Gateway und je Gerät ein Fund `cloud:<Anbieter>:<Seriennummer>`. Speicher bieten Erzeuger (PV)
    und Akku an; Zähler und Dock werden nur angezeigt."""
    gw = "cloud:%s" % anbieter
    funde = [_fund(gw, "cloud-gateway", "cloud", "Cloud", "%s-Cloud" % anbieter_name, None, "Cloud-Konto", None, [],
                   "Gateway: die Geräte darunter werden einzeln eingerichtet", {})]
    gruende = {"zaehler": "Nur Anzeige: die Cloud ist zum Messen zu langsam, dafür den Zähler im Netz (Modbus) verwenden",
               "dock": "Nur Anzeige: aus der Cloud kommen vom Dock keine eigenen Messwerte"}
    mehrfach = [x["name"] for x in geraete]
    for i, x in enumerate(geraete):
        if mehrfach.count(x["name"]) > 1:                      # gleiche Namen wären nicht zuzuordnen: (1), (2) … in der Reihenfolge der Cloud
            x = dict(x, name="%s (%d)" % (x["name"], mehrfach[:i + 1].count(x["name"])))
        angebot = ["erzeuger", "akku"] if x["art"] == "speicher" else []
        funde.append(_fund("%s:%s" % (gw, x["sn"]), "cloud-geraet", "cloud", "Cloud", x["name"], x["modell"], x["modell"], None, angebot, gruende.get(x["art"], ""),
                           {"seriennr": x["sn"], "ident": x["sn"], "gateway": gw, "teiltyp": x["art"], "anlage": x.get("anlage"), **({"eingaenge": x["pv_eingaenge"]} if x.get("pv_eingaenge") else {})}))
    return funde


def cloud_entfernen(daten, anbieter):
    """Entfernt eine Cloud mit allen ihren Geräten; noch aktive Funktionen werden vorher ausgeschaltet. An die Cloud selbst geht nichts."""
    gw = "cloud:%s" % anbieter
    for k, g in lade(daten)["geraete"].items():
        if k == gw or k.startswith(gw + ":"):
            for f in g.get("angebot", []):
                if zustand(daten, k, f) == AKTIV:
                    schalten(daten, k, f, False)
    d = lade(daten)
    ks = [k for k in d["geraete"] if k == gw or k.startswith(gw + ":")]
    for k in ks:
        del d["geraete"][k]
    _speichere(daten, d)


def funde_modbus(g):
    """Alle Funde einer Modbus-Suche zu einem Treffer: ist der Treffer ein Gateway mit weiteren Geräten dahinter (`teilgeraete`, geliefert von der Probe des Herstellers), kommt je Gerät
    ein eigener Fund dazu (`gateway:<Kennung>:<Unit>:<Typ>`); sonst nur der eine Fund. Der Netzzähler hinter dem Gateway bleibt beim Fund des Gateways selbst (Funktion Netzzähler)."""
    if g.get("typ") == "wechselrichter-stick":
        return [fund_dongle(g)]
    funde = [fund_modbus_zaehler(g)]
    kennung = g.get("seriennr") or g.get("ip")
    for x in g.get("teilgeraete") or []:
        angebot = x.get("angebot") or []
        grund = "Für diesen Gerätetyp gibt es noch keine Funktion in EMM (er wird nur aufgezählt)"
        funde.append(_fund("gateway:%s:%s:%s" % (kennung, x["unit"], x["typ"]), "gateway-geraet", "modbus-tcp", g.get("ip"), x.get("name") or x.get("beschreibung"), x.get("beschreibung"),
                           x.get("beschreibung"), None, angebot, grund,
                           {"port": g.get("port", 502), "unit": x["unit"], "seriennr": x.get("seriennr"), "ident": x.get("seriennr"), "treiber": g.get("treiber"), "teiltyp": x["typ"],
                            "gateway": kennung, "firmware": None,
                            "erkannt_ueber": "Gerätetyp %s hinter dem Gateway, Unit %s (Kennungsregister gelesen, nicht vom Gerät benannt)" % (x["typ"], x["unit"])}))
    return funde


def funde_eintragen(daten, funde):
    """Trägt Funde (Ergebnisse von `fund_*`) ein; wiederholbar. Ein bekanntes Gerät wird nachgeführt (Adresse, zuletzt gesehen), nie doppelt angelegt und nie gelöscht.
    Geschrieben wird nur, wenn sich etwas ändert. Rückgabe: Zahl der eingetragenen Funde."""
    d = lade(daten)
    vorher = json.dumps(d, sort_keys=True)
    jetzt = datetime.datetime.now().isoformat(timespec="seconds")
    n = 0
    doppelt = _adressen_anderer_geraete(daten, d)
    for f in funde:
        if not f or not f.get("schluessel"):
            continue
        if f.get("art") == "modbus-geraet" and f.get("adresse") in doppelt:
            continue                                                  # schon als anderes Gerät bekannt: nicht noch einmal als „unbekannt“
        k = f["schluessel"]
        if "netzzaehler" in f.get("angebot", []) and "shelly-zaehler:%s" % f.get("adresse") in d["geraete"]:
            k = "shelly-zaehler:%s" % f["adresse"]                    # derselbe Zähler ist schon als Netzzähler eingetragen (Schlüssel nach IP)
        if f["weg"] == "modbus-tcp" and str(f.get("art", "")) not in ("modbus-zaehler", "modbus-geraet", "gateway-geraet"):
            for falsch in [s for s in d["geraete"] if s.startswith(("modbus-zaehler:", "modbus-geraet:"))]:      # derselbe Stick war früher als anderes Gerät gemeldet
                x = d["geraete"].get(falsch)
                fu = (x or {}).get("fund") or {}
                if x and not x.get("sicherung") and not fu.get("unterstuetzt") and fu.get("adresse") == f.get("adresse"):
                    del d["geraete"][falsch]
        g = d["geraete"].setdefault(k, {"sicherung": {}})
        alt = g.get("fund") or {}
        if not alt and "fund_status" not in g:
            g["fund_status"] = FUND_NEU                               # erstmals gefunden: steht unter „Neu“, bis der Anwender es ansieht, übernimmt oder ausblendet
        neu = {x: v for x, v in f.items() if x != "schluessel"}
        neu["gefunden"] = alt.get("gefunden") or jetzt
        neu["zuletzt_gesehen"] = jetzt
        g["fund"] = neu
        w = g.setdefault("wege", {})                                  # dasselbe Gerät kann auf mehreren Wegen gefunden werden: je Weg die letzte Adresse
        alt_w = w.get(f["weg"]) or {}
        w[f["weg"]] = {"adresse": f["adresse"], "angaben": f.get("angaben") or {}, "gefunden": alt_w.get("gefunden") or jetzt, "zuletzt_gesehen": jetzt}
        if "name" in g and g["name"] == alt.get("name"):
            g["name"] = f["name"]                                     # nicht umbenannt: der Anzeigename folgt dem besser erkannten Typ
        g.setdefault("name", f["name"])
        g.setdefault("art", f["art"])
        g.setdefault("modell", f["modell"])
        g["angebot"] = _sortiert(set(g.get("angebot", [])) | set(f.get("angebot", [])))
        n += 1
    if json.dumps(d, sort_keys=True) != vorher:
        _speichere(daten, d)
    return n


def _fund_des_wegs(g, fund, weg):
    """Der Fund, so wie er auf dem gewählten Weg gefunden wurde. Wurde ein Gerät auf mehreren Wegen gefunden, muss der Anwender einen wählen."""
    wege = g.get("wege") or {}
    if not weg:
        if len(wege) > 1:
            raise RegisterFehler("Dieses Gerät wurde auf mehreren Wegen gefunden; bitte wählen, über welchen es gelesen wird")
        return fund
    if weg == fund.get("weg"):
        return fund
    ort = wege.get(weg)
    if not ort or not ort.get("angaben"):
        raise RegisterFehler("Zu diesem Weg fehlen die Angaben; bitte noch einmal suchen")
    return dict(fund, weg=weg, adresse=ort["adresse"], angaben=ort["angaben"])


def einrichten(daten, schluessel, funktion, name=None, komponente=None, ausgang=None, nennleistung_w=None, auf_shelly=False, weg=None, nutzung=None):
    """Richtet die Funktion eines **Fundes** ein: legt den Eintrag in `anlage.json`/`lasten.json` an (die Übernahme-Logik wie bisher, aber aus dem Fund statt aus dem
    letzten Suchergebnis). Es wird nichts an ein Gerät geschrieben (außer auf ausdrücklichen Wunsch der Name auf einen Shelly) und kein Ausgang geschaltet.
    Eine eingerichtete Last hat die Freigabe aus; ein eingerichteter Shelly-Zähler ist **nicht** automatisch Netzzähler, das wird danach unter den Funktionen bestätigt.
    Bei einem Wechselrichter sagt `nutzung` (`solar`, `akku`, `netzzaehler`, je wahr/falsch), was EMM davon verwendet; die Verbindung zum Gerät entsteht in jedem Fall
    (auch ein Hybrid nur als Netzzähler). Ohne Angabe: Solarmodule und Akku.
    Bei einem Fehler bleiben die Dateien, wie sie waren. Gibt `{"schluessel": <Schlüssel des Geräts danach>, "hinweis": ...}` zurück."""
    reg = lade(daten)
    g = reg["geraete"].get(schluessel)
    fund = (g or {}).get("fund")
    if not fund:
        raise RegisterFehler("Zu diesem Gerät gibt es keinen Fund; bitte erst suchen")
    if funktion not in (fund.get("angebot") or []):
        raise RegisterFehler("Das Gerät bietet diese Funktion nicht an")
    if not fund.get("unterstuetzt"):
        raise RegisterFehler("Dieses Gerät wird nicht unterstützt: %s" % (fund.get("grund") or "unbekannt"))
    if zustand(daten, schluessel, funktion, reg) == AKTIV or funktion in (g.get("sicherung") or {}):
        raise RegisterFehler("Diese Funktion ist schon eingerichtet; sie wird in der Geräteliste aktiviert oder deaktiviert")
    if funktion != "wechselrichter":
        nutzung = None
    if nutzung is not None:
        if not isinstance(nutzung, dict) or not any(nutzung.get(x) is True for x in ("solar", "akku", "netzzaehler", "messpunkt")):
            raise RegisterFehler("Bitte mindestens eines ankreuzen: Solarmodule, Akku oder Netzzähler")
        if nutzung.get("netzzaehler") is True:
            _doppelweg_pruefen(daten, reg, schluessel, "netzzaehler")
    vorher = {"anlage": anlage.lade(daten), "lasten": lasten.lade(daten), "register": json.loads(json.dumps(reg))}
    neuer = schluessel
    try:
        if funktion == "wechselrichter":
            anlage.uebernehmen_aus_fund(daten, schluessel, _fund_des_wegs(g, fund, weg), name)
            hinweis = "Eingerichtet. Module und Ausrichtung sind im Gerätefenster einzutragen."
        elif funktion == "erzeuger":
            if zustand(daten, schluessel, "last", reg) == AKTIV:
                raise RegisterFehler("Dieser Shelly ist als Last eingerichtet; ein Shelly ist Last oder Erzeuger, nie beides. Erst die Last deaktivieren.")
            from emm.kern import erzeuger
            _doppelweg_pruefen(daten, reg, schluessel, funktion)
            if fund.get("art") == "http-wechselrichter":
                erzeuger.opendtu_aus_fund(daten, schluessel, fund, name, nennleistung_w)
            elif fund.get("art") == "cloud-geraet":
                erzeuger.cloud_aus_fund(daten, schluessel, fund, name, nennleistung_w)
            elif fund.get("art") in ("modbus-zaehler", "gateway-geraet"):
                if _modbus_netz_eintrag(daten, schluessel) is not None:
                    raise RegisterFehler("Dieser Zähler ist als Netzzähler eingerichtet; ein Zähler misst Erzeuger oder Netz, nie beides. Erst den Netzzähler entfernen.")
                erzeuger.modbus_aus_fund(daten, schluessel, fund, name, nennleistung_w)
            else:
                erzeuger.uebernehmen_aus_fund(daten, schluessel, fund, komponente, name, nennleistung_w)
            hinweis = "Eingerichtet. Module und Ausrichtung sind im Gerätefenster einzutragen."
        elif funktion == "akku":
            if fund.get("art") not in ("gateway-geraet", "cloud-geraet"):
                raise RegisterFehler("Der Akku dieses Geräts gehört zum Wechselrichter: zuerst den Wechselrichter einrichten")
            if "akku" in g:
                raise RegisterFehler("Dieser Akku ist schon eingerichtet; er wird in der Geräteliste aktiviert oder deaktiviert")
            g["akku"] = {"zustand": AKTIV, "kapazitaet_kwh": None, "quelle": "manuell"}
            _speichere(daten, reg)
            hinweis = "Eingerichtet. Die Kapazität in kWh ist beim Akku einzutragen (zählt sonst nicht ins Akkupaket); der Ladestand dieses Akkus fließt noch nirgends in die Prognose."
        elif funktion == "laderegler":
            if fund.get("art") != "gateway-geraet":
                raise RegisterFehler("Dieses Gerät lässt sich nicht als Laderegler einrichten")
            if "laderegler" in g:
                raise RegisterFehler("Dieser Laderegler ist schon eingerichtet; er wird in der Geräteliste aktiviert oder deaktiviert")
            g["laderegler"] = {"zustand": AKTIV, "max_ladestrom_a": None, "akku": None}
            _speichere(daten, reg)
            hinweis = "Eingerichtet. Den maximalen Ladestrom (Datenblatt) eintragen und den Akku zuweisen, den dieser Laderegler lädt; erst dann zählt er in die mögliche Ladeleistung."
        elif funktion == "last":
            if zustand(daten, schluessel, "erzeuger", reg) == AKTIV:
                raise RegisterFehler("Dieser Shelly ist als Erzeuger eingerichtet; ein Shelly ist Last oder Erzeuger, nie beides. Erst den Erzeuger deaktivieren.")
            lasten.uebernehmen_aus_fund(daten, schluessel, fund, ausgang, name, auf_shelly)
            hinweis = "Eingerichtet. Die Freigabe bleibt aus; sie wird im Reiter „Lasten“ erteilt."
        elif funktion == "netzzaehler":
            _doppelweg_pruefen(daten, reg, schluessel, funktion)
            if fund.get("art") == "modbus-zaehler":
                if zustand(daten, schluessel, "erzeuger", reg) == AKTIV or "erzeuger" in (g.get("sicherung") or {}):
                    raise RegisterFehler("Dieser Zähler ist als Erzeuger eingerichtet; ein Zähler misst Erzeuger oder Netz, nie beides. Erst den Erzeuger entfernen.")
                ang = fund.get("angaben") or {}
                anlage.modbus_zaehler_hinzufuegen(daten, fund.get("adresse"), name or g.get("name"), fund.get("typ") or fund.get("modell"), ang.get("seriennr"),
                                                  ang.get("port") or 502, ang.get("unit") if ang.get("unit") is not None else 1, ang.get("treiber"))
            elif fund.get("art") != "shelly":
                raise RegisterFehler("Die Netzmessung dieses Geräts (CT-Klemmen) gehört zum Wechselrichter: zuerst den Wechselrichter einrichten")
            else:
                anlage.shelly_zaehler_hinzufuegen(daten, fund.get("adresse"), name, fund.get("typ") or fund.get("modell"))
                neuer = "shelly-zaehler:%s" % fund.get("adresse")
            hinweis = "Eingerichtet. Er ist noch nicht Netzzähler: in der Geräteliste aktivieren (mit Hinweis und Bestätigung)."
        else:
            raise RegisterFehler("Diese Funktion lässt sich noch nicht einrichten")
        neu = aufbauen(daten)
        if neuer != schluessel:                                        # der Fund geht in den Eintrag des eingerichteten Zählers über (Schlüssel nach IP)
            ziel = neu["geraete"].get(neuer)
            if ziel is not None:
                ziel["fund"] = g["fund"]
                ziel["angebot"] = _sortiert(set(ziel.get("angebot", [])) | set(g.get("angebot", [])))
                neu["geraete"].pop(schluessel, None)
                _speichere(daten, neu)
        if nutzung is not None:
            _nutzung_anwenden(daten, schluessel, nutzung)
    except Exception:
        anlage._speichere(daten, vorher["anlage"])
        lasten._speichere(daten, vorher["lasten"])
        _speichere(daten, vorher["register"])
        raise
    return {"schluessel": neuer, "hinweis": hinweis}


def _nutzung_anwenden(daten, schluessel, nutzung):
    """Nach dem Einrichten eines Wechselrichters: nicht Angekreuztes ausschalten, den Netzzähler auf Wunsch wählen."""
    if nutzung.get("solar") is not True:
        d = anlage.lade(daten)
        for w in d["wechselrichter"]:
            if w.get("schluessel") == schluessel:
                for e in w.get("eingaenge") or []:
                    e["belegt"] = False
        anlage._speichere(daten, d)
    reg = lade(daten)
    g = reg["geraete"].get(schluessel) or {}
    if "akku" in g:
        g["akku"]["zustand"] = AKTIV if nutzung.get("akku") is True else INAKTIV
        _speichere(daten, reg)
    if nutzung.get("netzzaehler") is True:
        nid = _netz_id(schluessel, g)
        anlage.netzzaehler_waehlen(daten, nid, [nid])


def messpunkt_setzen(daten, schluessel, an, name=None, weg=None):
    """Verwendet den Zähler eines Geräts als Zähler im Haus oder nimmt ihn dort weg. Gibt `{"schluessel", "hinweis"}` zurück."""
    if not isinstance(an, bool):
        raise RegisterFehler("an muss wahr oder falsch sein")
    reg = lade(daten)
    g = reg["geraete"].get(schluessel)
    if g is None:
        raise RegisterFehler("Gerät nicht gefunden")
    quelle = _netz_id(schluessel, g)
    if not an:
        messpunkte.entfernen(daten, quelle)
        return {"schluessel": schluessel, "hinweis": "Zähler ausgebunden."}
    if "netzzaehler" not in (g.get("angebot") or []):
        raise RegisterFehler("Dieses Gerät hat keinen Zähler")
    if zustand(daten, schluessel, "netzzaehler", reg) == AKTIV:
        raise RegisterFehler("Das ist der Netzzähler der Anlage. Erst dort ausbinden.")
    titel = name or g.get("name")
    anl = anlage.lade(daten)
    if quelle.startswith("wr:"):
        if not any(w.get("schluessel") == schluessel for w in anl["wechselrichter"]):
            einrichten(daten, schluessel, "wechselrichter", name, weg=weg, nutzung={"messpunkt": True})
    else:
        bekannt = ({"shelly:%s" % z.get("ip") for z in anl.get("shelly_zaehler") or []}
                   | {"modbus:%s" % (z.get("seriennr") or z.get("ip")) for z in anl.get("modbus_zaehler") or []})
        if quelle not in bekannt:
            schluessel = einrichten(daten, schluessel, "netzzaehler", name)["schluessel"]
            quelle = _netz_id(schluessel, lade(daten)["geraete"][schluessel])
    messpunkte.setzen(daten, quelle, titel)
    return {"schluessel": schluessel, "hinweis": "Als Zähler im Haus eingebunden."}


TEILE = ("solar", "akku", "netzzaehler")


def teile(daten, schluessel, reg=None):
    """Einzeln einbindbare Teile eines Wechselrichters mit Akku oder Netzmessung: `[{"teil", "an"}]`, sonst `None`."""
    reg = reg or lade(daten)
    g = reg["geraete"].get(schluessel) or {}
    angebot = g.get("angebot") or []
    if "wechselrichter" not in angebot or not ("akku" in angebot or "netzzaehler" in angebot):
        return None
    w = next((x for x in anlage.lade(daten)["wechselrichter"] if x.get("schluessel") == schluessel), None)
    an = {"solar": bool(w) and any(e.get("belegt") for e in w.get("eingaenge") or []),
          "akku": bool(w) and zustand(daten, schluessel, "akku", reg) == AKTIV,
          "netzzaehler": bool(w) and zustand(daten, schluessel, "netzzaehler", reg) == AKTIV}
    haus = bool(w) and messpunkte.gibt(daten, _netz_id(schluessel, g))
    an["netzzaehler"] = an["netzzaehler"] or haus
    return [{"teil": t, "an": an[t], **({"im_haus": haus} if t == "netzzaehler" else {})} for t in TEILE if t == "solar" or t in angebot]


def teil_setzen(daten, schluessel, teil, an, name=None, weg=None):
    """Bindet genau ein Teil ein oder nimmt es weg. Die Verbindung zum Gerät entsteht beim ersten Teil. `teil="verbindung"` mit `an=False` trennt das ganze Gerät."""
    if not isinstance(an, bool):
        raise RegisterFehler("an muss wahr oder falsch sein")
    w = next((x for x in anlage.lade(daten)["wechselrichter"] if x.get("schluessel") == schluessel), None)
    if teil == "verbindung" and not an:
        if w is None:
            raise RegisterFehler("Das Gerät ist nicht verbunden")
        if zustand(daten, schluessel, "netzzaehler") == AKTIV:
            anlage.netzzaehler_waehlen(daten, None, [])
        anlage.entfernen(daten, schluessel)
        reg = lade(daten)
        g = reg["geraete"].get(schluessel) or {}
        if "akku" in g:
            g["akku"]["zustand"] = INAKTIV
        g["eingebunden"] = True                                    # das Gerät bleibt in der Übersicht
        _speichere(daten, reg)
        return {"hinweis": "Verbindung getrennt. Die Einstellungen werden aufgehoben und beim erneuten Einbinden wieder verwendet."}
    if teil == "netzzaehler" and not an and w is not None:
        messpunkte.entfernen(daten, "wr:%s" % schluessel)
    liste = teile(daten, schluessel)
    if not liste or teil not in [x["teil"] for x in liste]:
        raise RegisterFehler("Dieses Gerät hat diesen Teil nicht")
    if w is None:
        if not an:
            return {"hinweis": "Nichts zu ändern."}
        einrichten(daten, schluessel, "wechselrichter", name, weg=weg, nutzung={t: t == teil for t in TEILE})
    elif teil == "solar":
        d = anlage.lade(daten)
        for x in d["wechselrichter"]:
            if x.get("schluessel") == schluessel:
                for e in x.get("eingaenge") or []:
                    e["belegt"] = an
        anlage._speichere(daten, d)
    else:
        schalten(daten, schluessel, teil, an)
    wort = {"solar": "Solar", "akku": "Akku", "netzzaehler": "Netzzähler"}[teil]
    return {"hinweis": "%s %s." % (wort, "eingebunden" if an else "ausgebunden")}


def adapter_erkennen(daten, adapter_id, **kw):
    """Trägt das an einem Adapter erkannte Gerät ein, auch wenn es ein Abfrager-Dienst bedient (dann nur aus der Aufzeichnung gelesen, nichts gesendet)."""
    from emm.kern import adapter as ad
    g = ad.gefundenes_geraet(daten, adapter_id, **kw)
    f = fund_rs485(g, adapter_id) if g else None
    if not f:
        raise RegisterFehler("An diesem Adapter ist noch kein Wechselrichter mit lesbarer Seriennummer erkannt")
    funde_eintragen(daten, [f])
    return f["schluessel"]


def entfernen(daten, schluessel):
    """Nimmt ein Gerät aus dem Register (Aufräumen; eine spätere Suche findet es wieder), das **nirgends in der Anlage steht und keine aktive Funktion hat**. Nur gesicherte
    Einstellungen deaktivierter Funktionen (zum Beispiel Platten eines früheren Erzeugers) gehen dabei verloren. Geräte in der Anlage oder mit aktiver Funktion werden hier nie entfernt."""
    reg = lade(daten)
    g = reg["geraete"].get(schluessel)
    if g is None:
        raise RegisterFehler("Gerät nicht gefunden")
    dahinter = [k for k, x in reg["geraete"].items() if k != schluessel and _gateway_von(x.get("fund")) == schluessel]
    if g.get("art") == "modbus-zaehler" and dahinter:
        _gateway_entfernen(daten, schluessel, dahinter)
        return
    if any(zustand(daten, schluessel, f, reg) == AKTIV for f in g.get("angebot", [])):
        raise RegisterFehler("Ein Gerät mit aktiver Funktion wird hier nicht entfernt: erst die Funktionen deaktivieren")
    if schluessel in _bestand(daten):
        if g.get("art") == "shelly-zaehler":                           # nur als bekannter Zähler geführt (nicht der gewählte Netzzähler)
            anlage.zaehler_entfernen(daten, "shelly", schluessel.split(":", 1)[1])
        elif g.get("art") == "modbus-zaehler" and _modbus_netz_eintrag(daten, schluessel) is not None and not _wr_eintraege(daten, schluessel, "erzeuger"):
            anlage.zaehler_entfernen(daten, "modbus", schluessel)
        else:
            raise RegisterFehler("Ein eingerichtetes Gerät wird hier nicht entfernt: Funktionen deaktivieren oder im Gerätefenster entfernen")
    del reg["geraete"][schluessel]
    _speichere(daten, reg)


def _gateway_entfernen(daten, schluessel, dahinter):
    """Nimmt ein Modbus-Gateway mit allen Geräten dahinter aus dem Register, sofern keines davon eine aktive Funktion hat. An die Geräte selbst geht nichts."""
    reg = lade(daten)
    namen = cloud_namen(daten)
    aktiv = [anzeigename(namen, k, reg["geraete"][k]) for k in [schluessel] + dahinter
             if any(zustand(daten, k, f, reg) == AKTIV for f in reg["geraete"][k].get("angebot", []))]
    if aktiv:
        raise RegisterFehler("Erst ausbinden, dann entfernen: %s" % ", ".join(aktiv))
    if _modbus_netz_eintrag(daten, schluessel) is not None:
        anlage.zaehler_entfernen(daten, "modbus", schluessel)
    reg = lade(daten)
    for k in dahinter + [schluessel]:
        reg["geraete"].pop(k, None)
    _speichere(daten, reg)


# --- Akkupaket -------------------------------------------------------------------------------------------------------------------------

def akku_paket(daten):
    """Alle Akkus als ein Paket: Summe der Kapazität der aktiven Akkus und die Einzelliste. Ohne Register (ältere Instanz) gilt die Anlagenkapazität."""
    reg = lade(daten)
    akkus, namen = [], cloud_namen(daten)
    from emm.kern import akkuwerte
    gelesen = akkuwerte.lesen(daten)
    from emm.kern import cloudkonto
    aus_cloud = cloudkonto.kapazitaeten(daten)
    arten = {w.get("schluessel"): w.get("art") for w in anlage.lade(daten).get("wechselrichter") or []}
    for k, g in reg["geraete"].items():
        if "akku" in g.get("angebot", []) and "akku" in g:
            a = g["akku"]
            akkus.append({"schluessel": k, "name": anzeigename(namen, k, g), "zustand": a.get("zustand", INAKTIV), "kapazitaet_kwh": a.get("kapazitaet_kwh"),
                          "kapazitaet_quelle": a.get("quelle", "manuell"), "max_ladestrom_a": a.get("max_ladestrom_a"),
                          "max_laden_w": a.get("max_laden_w"), "max_entladen_w": a.get("max_entladen_w"),
                          "laderegler": ladegrenze(daten, k, None, None, reg)["laderegler"]})
            kwh = aus_cloud.get(k) or (gelesen.get(akkus[-1]["name"]) or {}).get("installiert_kwh")
            if kwh:                                                  # vom Gerät gelesen: gilt vor dem Handeintrag
                akkus[-1].update(kapazitaet_kwh=kwh, kapazitaet_quelle="geraet")
            vom_geraet = akkuwerte.geraete_vorgaben(daten, arten[k]) if k in arten else {}
            akkus[-1].update(geraet_ladestrom_a=vom_geraet.get("ladestrom_a"), geraet_kapazitaet_kwh=vom_geraet.get("kapazitaet_kwh"))
            if not akkus[-1]["kapazitaet_kwh"] and vom_geraet.get("kapazitaet_kwh"):      # nichts eingetragen: der Wert des Geräts gilt
                akkus[-1].update(kapazitaet_kwh=vom_geraet["kapazitaet_kwh"], kapazitaet_quelle="vorgabe_geraet")
    if not akkus:
        k = (anlage.lade(daten).get("akku") or {}).get("kapazitaet_kwh")
        return {"kapazitaet_kwh": k, "akkus": [], "unvollstaendig": [], "aus_anlage": True}
    aktiv = [a for a in akkus if a["zustand"] == AKTIV]
    return {"kapazitaet_kwh": round(sum(a["kapazitaet_kwh"] or 0 for a in aktiv), 3),
            "akkus": akkus, "unvollstaendig": [a["name"] for a in aktiv if not a["kapazitaet_kwh"]], "aus_anlage": False}


def _ampere(wert, name):
    if wert is None:
        return None
    if isinstance(wert, bool) or not isinstance(wert, (int, float)) or not 0 < wert <= 1000:
        raise RegisterFehler("%s muss eine Zahl über 0 und höchstens 1000 A sein" % name)
    return float(wert)


def laderegler_setzen(daten, schluessel, max_ladestrom_a=None, akku=None):
    """Trägt bei einem Laderegler den maximalen Ladestrom (aus dem Datenblatt, nicht lesbar) ein und weist ihn einem Akku zu (`akku` = Schlüssel des Akkus, `None` = keiner).
    Mehrere Laderegler können denselben Akku laden; ihre Ströme addieren sich in `ladegrenze`. Es wird nichts an ein Gerät geschrieben."""
    a = _ampere(max_ladestrom_a, "Der maximale Ladestrom")
    d = lade(daten)
    g = d["geraete"].get(schluessel)
    if g is None or "laderegler" not in g.get("angebot", []) or "laderegler" not in g:
        raise RegisterFehler("Dieses Gerät ist kein eingerichteter Laderegler")
    if akku is not None:
        z = d["geraete"].get(akku)
        if z is None or "akku" not in z.get("angebot", []) or "akku" not in z:
            raise RegisterFehler("Der Akku ist nicht eingerichtet")
    g["laderegler"].update({"max_ladestrom_a": a, "akku": akku})
    _speichere(daten, d)


def akku_grenze_setzen(daten, schluessel, max_ladestrom_a):
    """Trägt beim Akku eine eigene Obergrenze für den Ladestrom ein (was Sicherung und Kabel der Anlage aushalten); `None` löscht sie. Neben der Grenze, die der Akku selbst meldet,
    gilt der kleinere Wert."""
    a = _ampere(max_ladestrom_a, "Die Grenze")
    d = lade(daten)
    g = d["geraete"].get(schluessel)
    if g is None or "akku" not in g:
        raise RegisterFehler("Dieses Gerät hat keinen eingerichteten Akku")
    g["akku"]["max_ladestrom_a"] = a
    _speichere(daten, d)


def akku_leistung_setzen(daten, schluessel, max_laden_w, max_entladen_w):
    """Trägt beim Akku die größte Lade- und Entladeleistung in W ein (wie in der App des Herstellers eingestellt); `None` löscht den Wert. Nur Angabe, es wird nichts
    an das Gerät geschrieben."""
    werte = {}
    for name, w in (("max_laden_w", max_laden_w), ("max_entladen_w", max_entladen_w)):
        if w is not None and (isinstance(w, bool) or not isinstance(w, (int, float)) or not 0 < w <= 100000):
            raise RegisterFehler("Die Leistung muss eine Zahl über 0 und höchstens 100000 W sein")
        werte[name] = None if w is None else int(round(w))
    d = lade(daten)
    g = d["geraete"].get(schluessel)
    if g is None or "akku" not in g:
        raise RegisterFehler("Dieses Gerät hat keinen eingerichteten Akku")
    g["akku"].update(werte)
    _speichere(daten, d)


def ladegrenze(daten, schluessel, spannung_v=None, akku_meldet_a=None, reg=None):
    """Mögliche Ladeleistung eines Akkus: die Summe der aktiven Laderegler, die ihm zugewiesen sind, begrenzt durch den kleineren Wert aus der Grenze, die der Akku meldet (`akku_meldet_a`),
    und der eigenen Grenze beim Akku. Rückgabe `{"laderegler": [{"schluessel", "name", "max_ladestrom_a"}], "fehlt": [Namen ohne Ladestrom], "ladestrom_max_a", "grenze_durch"
    ("laderegler" oder "akku"), "akku_grenze_a", "ladeleistung_max_w"}`; Ladestrom und Leistung sind `None`, wenn kein aktiver Laderegler zugewiesen ist oder bei einem der Strom fehlt
    (die Leistung auch ohne Spannung)."""
    reg = reg or lade(daten)
    lr, fehlt = [], []
    for k, g in reg["geraete"].items():
        l = g.get("laderegler")
        if l and l.get("zustand") == AKTIV and l.get("akku") == schluessel:
            lr.append({"schluessel": k, "name": g.get("name"), "max_ladestrom_a": l.get("max_ladestrom_a")})
            if not l.get("max_ladestrom_a"):
                fehlt.append(g.get("name"))
    eigene = ((reg["geraete"].get(schluessel) or {}).get("akku") or {}).get("max_ladestrom_a")
    grenzen = [x for x in (akku_meldet_a, eigene) if x]
    akku_a = min(grenzen) if grenzen else None
    erg = {"laderegler": lr, "fehlt": fehlt, "ladestrom_max_a": None, "grenze_durch": None, "akku_grenze_a": akku_a, "ladeleistung_max_w": None}
    if not lr or fehlt:
        return erg
    summe = sum(x["max_ladestrom_a"] for x in lr)
    erg["ladestrom_max_a"], erg["grenze_durch"] = (akku_a, "akku") if akku_a is not None and akku_a < summe else (summe, "laderegler")
    if spannung_v:
        erg["ladeleistung_max_w"] = round(erg["ladestrom_max_a"] * spannung_v)
    return erg


def kapazitaet_setzen(daten, schluessel, kwh, quelle="manuell"):
    """Trägt die Kapazität eines Akkus ein (`manuell`) oder übernimmt den vom Gerät gelesenen Wert (`geraet`, nur wenn größer 0)."""
    if quelle not in QUELLEN_KAPAZITAET:
        raise RegisterFehler("Quelle der Kapazität unbekannt")
    if isinstance(kwh, bool) or not isinstance(kwh, (int, float)) or not 0 < kwh <= 1000:
        raise RegisterFehler("Kapazität muss eine Zahl über 0 und höchstens 1000 kWh sein")
    d = lade(daten)
    g = d["geraete"].get(schluessel)
    if g is None or "akku" not in g.get("angebot", []):
        raise RegisterFehler("Dieses Gerät hat keinen Akku")
    g["akku"].update({"kapazitaet_kwh": float(kwh), "quelle": quelle})
    _speichere(daten, d)


# --- Schalten -------------------------------------------------------------------------------------------------------------------------

def hinweis(daten, schluessel, funktion, aktiv):
    """Text, den die Oberfläche vor dem Umschalten zeigt: was sich ändert. Schaltet nichts."""
    reg = lade(daten)
    g = reg["geraete"].get(schluessel)
    if g is None or funktion not in g.get("angebot", []):
        raise RegisterFehler("Das Gerät bietet diese Funktion nicht an")
    n = g.get("name")
    if not _eingerichtet_fn(daten, reg, _bestand(daten), schluessel, funktion):
        raise RegisterFehler(MELDUNG_NICHT_EINGERICHTET)
    if funktion == "netzzaehler":
        alt = (anlage.lade(daten).get("netzzaehler") or {}).get("quelle")
        if aktiv:
            return ("%s wird Netzzähler. Die Netzkachel, die Tagessummen und die Regelung rechnen danach mit diesem Zähler%s." %
                    (n, "; der bisherige Netzzähler wird inaktiv" if alt and alt != _netz_id(schluessel, g) else ""))
        return "Die Anlage hat danach keinen Netzzähler: Netzkachel, Bezug/Einspeisung und die Lastautomatik haben keine Messung, bis wieder einer gewählt ist."
    if funktion == "akku":
        return ("%s zählt wieder zum Akkupaket (Kapazität, Ladestand, Prognose)." % n) if aktiv else \
            ("%s wird aus dem Akkupaket genommen: Kapazität, Ladestand und Prognose rechnen ohne diesen Akku." % n)
    if funktion == "laderegler":
        return ("%s zählt wieder zur möglichen Ladeleistung des zugewiesenen Akkus." % n) if aktiv else \
            ("%s wird nicht mehr zur möglichen Ladeleistung gerechnet. Die Einstellungen (Ladestrom, Akku) bleiben stehen." % n)
    if funktion in ("wechselrichter", "erzeuger"):
        e = _wr_eintraege(daten, schluessel, funktion) if not aktiv else (g.get("sicherung", {}).get(funktion) or [])
        text = ("%s wird wieder Teil der Anlage (Summen, Kacheln, Prognose)." if aktiv else
                "%s wird aus der Anlage genommen: Summen, Kacheln und Prognose zählen es nicht mehr. Die Einstellungen (Eingänge, Module) werden gesichert und kommen beim Aktivieren zurück.") % n
        if not aktiv and any(anlage.dienst_soll(x) and x.get("art") != "modbus-zaehler" for x in e):
            text += " Der zugehörige Abfragedienst wird nicht mehr gebraucht und endet beim nächsten Abgleich."
        if funktion == "erzeuger" and aktiv and zustand(daten, schluessel, "last", reg) == AKTIV:
            text += " Der Ausgang ist bisher eine Last; sie wird dafür inaktiv (Freigabe und Priorität werden gesichert)."
        return text
    if funktion == "last":
        text = ("%s wird wieder als Last geführt (Lastautomatik, Reihenfolge, Summen). Die Freigabe bleibt aus, bis sie in „Lasten“ erteilt wird." if aktiv else
                "%s wird aus der Lastautomatik genommen. Freigabe und Priorität werden gesichert.") % n
        if aktiv and zustand(daten, schluessel, "erzeuger", reg) == AKTIV:
            text += " Der Shelly ist bisher Erzeuger; das wird dafür inaktiv."
        return text
    return "%s: Funktion wird %s." % (n, "aktiv" if aktiv else "inaktiv")


def _archiv_wechselrichter(daten, eintrag):
    anlage._archiviere(daten, eintrag)


def _deaktiviere_wr(daten, reg, schluessel, funktion):
    eintraege = _wr_eintraege(daten, schluessel, funktion)
    if not eintraege:
        return
    reg["geraete"][schluessel].setdefault("sicherung", {})[funktion] = eintraege
    a = anlage.lade(daten)
    ids = {e["schluessel"] for e in eintraege}
    for e in eintraege:
        _archiv_wechselrichter(daten, e)
    a["wechselrichter"] = [w for w in a["wechselrichter"] if w["schluessel"] not in ids]
    anlage._speichere(daten, a)


def _aktiviere_wr(daten, reg, schluessel, funktion):
    kopie = reg["geraete"][schluessel].get("sicherung", {}).get(funktion)
    if not kopie:
        raise RegisterFehler("Für diese Funktion gibt es noch keine Einstellungen; sie muss zuerst eingerichtet werden (Gerät hinzufügen)")
    a = anlage.lade(daten)
    namen = {w["name"].lower() for w in a["wechselrichter"]}
    if any(e["name"].lower() in namen for e in kopie):
        raise RegisterFehler("Der Name ist inzwischen anderweitig vergeben; bitte erst umbenennen")
    a["wechselrichter"].extend(kopie)
    anlage._speichere(daten, a)
    reg["geraete"][schluessel]["sicherung"].pop(funktion, None)


def _deaktiviere_last(daten, reg, schluessel):
    eintraege = _last_eintraege(daten, schluessel)
    if not eintraege:
        return
    reg["geraete"][schluessel].setdefault("sicherung", {})["last"] = eintraege
    ids = {e["schluessel"] for e in eintraege}
    l = lasten.lade(daten)
    l["lasten"] = [x for x in l["lasten"] if x["schluessel"] not in ids]
    lasten._speichere(daten, l)


def _aktiviere_last(daten, reg, schluessel):
    kopie = reg["geraete"][schluessel].get("sicherung", {}).get("last")
    if not kopie:
        raise RegisterFehler("Für diese Funktion gibt es noch keine Einstellungen; sie muss zuerst eingerichtet werden (Gerät hinzufügen)")
    l = lasten.lade(daten)
    if any(x["name"].lower() in {y["name"].lower() for y in l["lasten"]} for x in kopie):
        raise RegisterFehler("Der Name ist inzwischen anderweitig vergeben; bitte erst umbenennen")
    for x in kopie:
        x.pop("freigabe", None)                                       # eine Last kommt nie freigegeben zurück
        x["prioritaet"] = len(l["lasten"])
        l["lasten"].append(x)
    lasten._speichere(daten, l)
    reg["geraete"][schluessel]["sicherung"].pop("last", None)


def schalten(daten, schluessel, funktion, aktiv):
    """Setzt die Funktion eines Geräts `aktiv` oder `inaktiv`. Gibt `{"hinweis", "geaendert"}` zurück. Bei einem Fehler bleiben die Dateien, wie sie waren."""
    if not isinstance(aktiv, bool):
        raise RegisterFehler("aktiv muss wahr oder falsch sein")
    reg = lade(daten)
    g = reg["geraete"].get(schluessel)
    if g is None or funktion not in g.get("angebot", []):
        raise RegisterFehler("Das Gerät bietet diese Funktion nicht an")
    if (zustand(daten, schluessel, funktion, reg) == AKTIV) == aktiv:
        return {"hinweis": "Nichts zu ändern.", "geaendert": []}
    if not _eingerichtet_fn(daten, reg, _bestand(daten), schluessel, funktion):
        raise RegisterFehler(MELDUNG_NICHT_EINGERICHTET)
    if aktiv:
        _doppelweg_pruefen(daten, reg, schluessel, funktion)
    text = hinweis(daten, schluessel, funktion, aktiv)
    vorher = {"anlage": anlage.lade(daten), "lasten": lasten.lade(daten), "register": json.loads(json.dumps(reg))}
    geaendert = [funktion]
    try:
        if funktion == "netzzaehler":
            if aktiv and g.get("art") == "modbus-zaehler" and zustand(daten, schluessel, "erzeuger", reg) == AKTIV:
                raise RegisterFehler("Dieser Zähler misst gerade eine Erzeugungsanlage (Erzeuger); ein Zähler misst Erzeuger oder Netz, nie beides. Erst den Erzeuger deaktivieren.")
            if aktiv:
                nid = _netz_id(schluessel, g)
                anlage.netzzaehler_waehlen(daten, nid, [nid])
            else:
                anlage.netzzaehler_waehlen(daten, None, [])
        elif funktion == "akku":
            g["akku"]["zustand"] = AKTIV if aktiv else INAKTIV
        elif funktion == "laderegler":
            g["laderegler"]["zustand"] = AKTIV if aktiv else INAKTIV
        elif funktion == "wechselrichter":
            (_aktiviere_wr if aktiv else _deaktiviere_wr)(daten, reg, schluessel, funktion)
        elif funktion == "erzeuger":
            if aktiv and g.get("art") == "modbus-zaehler" and zustand(daten, schluessel, "netzzaehler", reg) == AKTIV:
                raise RegisterFehler("Dieser Zähler ist gerade der Netzzähler; ein Zähler misst Erzeuger oder Netz, nie beides. Erst den Netzzähler deaktivieren.")
            if aktiv and zustand(daten, schluessel, "last", reg) == AKTIV:      # Rollenwechsel: Ausgang ist Last oder Erzeuger, nie beides
                _deaktiviere_last(daten, reg, schluessel)
                geaendert.append("last")
            (_aktiviere_wr if aktiv else _deaktiviere_wr)(daten, reg, schluessel, funktion)
        elif funktion == "last":
            if aktiv and zustand(daten, schluessel, "erzeuger", reg) == AKTIV:
                _deaktiviere_wr(daten, reg, schluessel, "erzeuger")
                geaendert.append("erzeuger")
            _aktiviere_last(daten, reg, schluessel) if aktiv else _deaktiviere_last(daten, reg, schluessel)
        else:
            raise RegisterFehler("Diese Funktion lässt sich noch nicht schalten")
        reg["geaendert"] = datetime.datetime.now().isoformat(timespec="seconds")
        _speichere(daten, reg)
    except Exception:
        anlage._speichere(daten, vorher["anlage"])
        lasten._speichere(daten, vorher["lasten"])
        _speichere(daten, vorher["register"])
        raise
    return {"hinweis": text, "geaendert": geaendert}
