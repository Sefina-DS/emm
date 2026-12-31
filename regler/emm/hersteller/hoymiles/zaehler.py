"""Eine OpenDTU-OnBattery so einrichten, dass EMM sie führt: EMM ist ihr Stromzähler, ihr eigener Regler (Dynamic Power Limiter) zielt auf 0 W Netzbezug und begrenzt
die freigegebenen Wechselrichter. Was eingespeist werden darf, gibt EMM über den gemeldeten Wert vor.

Quelle: Quelltext der Fassung 2025.06.11 (`Provider.h`, `WebApi_powermeter.cpp`, `WebApi_powerlimiter.cpp`, `Configuration.cpp`, `PowerLimiter*.cpp`, gelesen am
24.12.2026). Beide `POST`-Aufrufe setzen fehlende Felder auf die Vorgaben zurück, darum wird immer die ganze gelesene Einstellung geändert zurückgeschickt. Ein
Solar-Wechselrichter wird ohne Zählerwert nicht abgeschaltet, sondern auf sein Minimum gestellt; ein Minimum von 0 nähme ihn aus der Regelung. An einem Gerät noch
nicht erprobt."""
import copy

from emm.hersteller.hoymiles.schreibweg import FIRMWARE_TEXT, OpenDtuFehler, _anfrage, firmware_fehler

QUELLE_HTTP_JSON = 3
PFAD = "power_w"
ABFRAGE_S = 2
TIMEOUT_MS = 1000
SOLAR = 1                       # InverterPowerSource
MINIMUM_W = 10
AUSFALL_W = 0                   # „Base Load“: gilt, wenn die DTU keinen Zählerwert bekommt
PLAETZE = 10


def _zaehler_neu(alt, url):
    c = copy.deepcopy(alt)
    c["enabled"], c["source"] = True, QUELLE_HTTP_JSON
    c["http_json"].update(polling_interval=ABFRAGE_S, individual_requests=False)
    werte = c["http_json"]["values"]
    werte[0].update(enabled=True, json_path=PFAD, unit=0, sign_inverted=False)
    werte[0]["http_request"].update(url=url, auth_type=0, username="", password="", header_key="", header_value="", timeout=TIMEOUT_MS)
    for w in werte[1:]:
        w["enabled"] = False
    return c


def _nummer(serial):
    try:
        return int(str(serial), 16)
    except ValueError:
        return 0


def _limiter_neu(alt, wechselrichter):
    c = copy.deepcopy(alt)
    liste = [e for e in c.get("inverters") or [] if _nummer(e.get("serial"))]
    for w in wechselrichter:
        e = next((x for x in liste if _nummer(x.get("serial")) == _nummer(w["serial"])), None)
        if not w["regelbar"]:
            if e:
                e["is_governed"] = False
            continue
        if e is None:
            e = {"serial": str(w["serial"]), "use_overscaling_to_compensate_shading": False}
            liste.append(e)
        e.update(is_governed=True, is_behind_power_meter=True, power_source=SOLAR, lower_power_limit=MINIMUM_W, upper_power_limit=int(w["nennleistung_w"]))
    if len(liste) > PLAETZE:
        raise OpenDtuFehler("Die DTU kann höchstens %d Wechselrichter regeln" % PLAETZE)
    c["inverters"] = liste
    c.update(enabled=True, target_power_consumption=0, base_load_limit=AUSFALL_W,
             total_upper_power_limit=min(65535, sum(e.get("upper_power_limit") or 0 for e in liste if e.get("is_governed"))))
    return c


def _aenderungen(zaehler_alt, url, limiter_alt, limiter, wechselrichter):
    erg = []
    req = zaehler_alt["http_json"]["values"][0]["http_request"]
    if not (zaehler_alt.get("enabled") and zaehler_alt.get("source") == QUELLE_HTTP_JSON and req.get("url") == url):
        erg.append("Stromzähler: EMM" + (" (ersetzt den eingerichteten Zähler)" if zaehler_alt.get("enabled") else ""))
    if not limiter_alt.get("enabled"):
        erg.append("Dynamic Power Limiter: einschalten")
    for feld, text in (("target_power_consumption", "Ziel am Netz"), ("base_load_limit", "Wert ohne Zähler"), ("total_upper_power_limit", "Höchstleistung zusammen")):
        if limiter_alt.get(feld) != limiter[feld]:
            erg.append("%s: %s W statt %s W" % (text, limiter[feld], limiter_alt.get(feld)))
    alt = {_nummer(e.get("serial")): e for e in limiter_alt.get("inverters") or []}
    namen = {_nummer(w["serial"]): w["name"] for w in wechselrichter}
    for e in limiter["inverters"]:
        n = _nummer(e["serial"])
        if e != alt.get(n):
            name = namen.get(n) or e["serial"]
            erg.append("%s: %s" % (name, "wird geregelt, %s bis %s W" % (e["lower_power_limit"], e["upper_power_limit"]) if e.get("is_governed") else "wird nicht mehr geregelt"))
    return erg


def pruefen(ip, wechselrichter, zugang, erlaubt_w=None, anfrage=None):
    """Vor dem Regeln: (Seriennummern, die nicht geregelt werden können, [Warnungen]). `erlaubt_w`: erlaubte Einspeisung, None ohne Grenze."""
    nicht, warnungen, ungeregelt = set(), [], 0
    for w in wechselrichter:
        version, bekannt = firmware_fehler(ip, w["serial"], zugang, anfrage or _anfrage)
        if version:
            nicht.add(w["serial"])
            ungeregelt += w.get("nennleistung_w") or 0
            warnungen.append("%s %s" % (w["name"], FIRMWARE_TEXT % version))
        elif not bekannt:
            warnungen.append("%s: Die Firmware ließ sich nicht lesen, ob er sich regeln lässt, ist offen." % w["name"])
    if erlaubt_w is not None and ungeregelt > erlaubt_w:
        warnungen.append("Ungeregelt bleiben bis zu %d W, erlaubt sind %d W: Die Einspeisegrenze kann dann nicht sicher eingehalten werden." % (ungeregelt, erlaubt_w))
    return nicht, warnungen


def einrichten(ip, zugang, url, wechselrichter, bestaetigt=False, anfrage=None, erlaubt_w=None):
    """`wechselrichter`: [{"serial", "name", "nennleistung_w", "regelbar"}] an dieser DTU. Ohne `bestaetigt` wird nur gelesen: `{"ok", "vorschau": [Text]}`. Mit
    `bestaetigt` erst der Zähler, dann nach erfolgreicher Probeabfrage der Limiter."""
    anfrage = anfrage or _anfrage
    frei = [w for w in wechselrichter if w["regelbar"]]
    if not frei:
        return {"ok": False, "fehler": "Zuerst bei mindestens einem Wechselrichter dieser DTU das Begrenzen erlauben"}
    if any(not w.get("nennleistung_w") for w in frei):
        return {"ok": False, "fehler": "Bei einem freigegebenen Wechselrichter fehlt die Nennleistung"}
    stand = "nichts geändert"
    try:
        if "config_version_onbattery" not in anfrage(ip, "/api/system/status", zugang):
            return {"ok": False, "fehler": "Diese DTU hat keinen eigenen Regler (dafür braucht es OpenDTU-OnBattery)"}
        zaehler_alt = anfrage(ip, "/api/powermeter/config", zugang)
        limiter_alt = anfrage(ip, "/api/powerlimiter/config", zugang)
        if "enabled" not in limiter_alt or "inverters" not in limiter_alt:
            raise KeyError("powerlimiter")
        nicht, warnungen = pruefen(ip, frei, zugang, erlaubt_w, anfrage)
        if len(nicht) == len(frei):
            return {"ok": False, "fehler": " ".join(warnungen)}
        wechselrichter = [dict(w, regelbar=w["regelbar"] and w["serial"] not in nicht) for w in wechselrichter]
        zaehler, limiter = _zaehler_neu(zaehler_alt, url), _limiter_neu(limiter_alt, wechselrichter)
        if not bestaetigt:
            return {"ok": True, "vorschau": _aenderungen(zaehler_alt, url, limiter_alt, limiter, wechselrichter), "warnungen": warnungen,
                    "serials": [w["serial"] for w in wechselrichter if w["regelbar"]]}
        a = anfrage(ip, "/api/powermeter/config", zugang, zaehler)
        if a.get("type") != "success":
            return {"ok": False, "fehler": "Die DTU hat den Zähler nicht angenommen: %s" % a.get("message")}
        stand = "der Zähler ist eingetragen, der Limiter unverändert"
        t = anfrage(ip, "/api/powermeter/testhttpjsonrequest", zugang, {"http_json": zaehler["http_json"]})
        if t.get("type") != "success":
            return {"ok": False, "fehler": "Die DTU erreicht EMM nicht (%s): %s" % (t.get("message"), stand)}
        a = anfrage(ip, "/api/powerlimiter/config", zugang, limiter)
        if a.get("type") != "success":
            return {"ok": False, "fehler": "Die DTU hat die Einstellung des Limiters nicht angenommen: %s" % a.get("message")}
    except OpenDtuFehler as e:
        return {"ok": False, "fehler": "%s (%s)" % (e, stand)}
    except (KeyError, IndexError, TypeError, AttributeError):
        return {"ok": False, "fehler": "Die Antwort der DTU sieht anders aus als erwartet (%s)" % stand}
    return {"ok": True, "warnungen": warnungen, "serials": [w["serial"] for w in wechselrichter if w["regelbar"]], "meldung": " ".join(["Eingerichtet. Die DTU liest %s und regelt jetzt selbst." % t.get("message")] + warnungen)}


def beenden(ip, zugang, bestaetigt=False, anfrage=None):
    """Schaltet den eigenen Regler der DTU wieder aus (der eingetragene Zähler bleibt stehen). Ohne `bestaetigt` wird nur gelesen. An einem Gerät noch nicht erprobt."""
    anfrage = anfrage or _anfrage
    try:
        alt = anfrage(ip, "/api/powerlimiter/config", zugang)
        if "enabled" not in alt or "inverters" not in alt:
            raise KeyError("powerlimiter")
        if not alt["enabled"]:
            return {"ok": True, "vorschau": [], "meldung": "Der Regler der DTU ist schon aus."}
        if not bestaetigt:
            return {"ok": True, "vorschau": ["Dynamic Power Limiter: ausschalten"]}
        a = anfrage(ip, "/api/powerlimiter/config", zugang, dict(copy.deepcopy(alt), enabled=False))
        if a.get("type") != "success":
            return {"ok": False, "fehler": "Die DTU hat die Änderung nicht angenommen: %s" % a.get("message")}
    except OpenDtuFehler as e:
        return {"ok": False, "fehler": str(e)}
    except (KeyError, IndexError, TypeError, AttributeError):
        return {"ok": False, "fehler": "Die Antwort der DTU sieht anders aus als erwartet (nichts geändert)"}
    return {"ok": True, "meldung": "Der Regler der DTU ist aus. Ein zuletzt gesetztes Limit kann stehen bleiben, bitte in der DTU prüfen."}
