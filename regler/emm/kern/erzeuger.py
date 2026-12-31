"""Shelly als Erzeuger in der Anlage (zum Beispiel Balkonkraftwerk mit Shelly-Messstecker oder -Messgerät). Geräte-Schicht.

Kandidaten sind Shellys aus der Shelly-Suche (`lasten.py`), deren Profil (`shellyprofil.py`) Leistung misst (`shelly-switch-pm`, `shelly-pm1`) und die nicht
schon als Last geführt werden. Der Eintrag steht in `anlage.json` unter "wechselrichter" mit `art = "shelly"`: PV-Eingänge, Module und Ausrichtung
werden wie bei einem Wechselrichter gepflegt (Prognose, Summe der Anlage).
Das Vorzeichen der Leistung ist bei Messgeräten am Mikro-Wechselrichter nicht bestätigt und deshalb einstellbar (`vorzeichen`): "betrag" (Standard, Betrag
der Messung), "positiv" (Erzeugung = positiver Messwert, zum Beispiel ein Verbraucher am Messstecker für Tests) oder "negativ" (Erzeugung = negativer
Messwert). Eine Erzeugung ist nie negativ. Standard ist "auto": das Vorzeichen wird aus den Messwerten des Tages bestimmt (große Werte sind
Erzeugung, siehe `wiedergabe.auto_vorzeichen`). Ein Shelly, der als Last geführt wird, kann nicht Erzeuger sein. Es wird nur gelesen (GET `<Komponente>.GetStatus`), nie geschaltet.
"""
import json
import re
import time
import urllib.request

from emm.kern import anlage, lasten
from emm.kern import treiberregister

shellyprofil = treiberregister.dienst_proxy("shelly-rpc-http")      # Hersteller-Modul erst beim Zugriff (Dienst im Register)

ERZEUGER_PROFILE = ("shelly-switch-pm", "shelly-pm1")
ABFRAGE = {"switch": "/rpc/Switch.GetStatus?id=%d", "pm1": "/rpc/PM1.GetStatus?id=%d"}
_live = {}                      # schluessel -> (t, wert)


def kandidaten(daten):
    """Shellys der letzten Suche, die sich als Erzeuger eignen: [{"kennung", "komponente", "ip", "modell", "geprueft", "name_vorschlag", "uebernommen"}]."""
    s = lasten.suche_status(daten)
    als_last = {x["kennung"] for x in lasten.lade(daten)["lasten"]}
    in_anlage = {w.get("schluessel") for w in anlage.lade(daten)["wechselrichter"]}
    erg = []
    for g in s.get("ergebnis", []):
        for k in g.get("komponenten", []):
            if k["profil"] not in ERZEUGER_PROFILE:
                continue
            schluessel = "%s#%s" % (g["kennung"], k["komponente"])
            mi = g.get("profil_modell") or {}
            erg.append({"kennung": g["kennung"], "komponente": k["komponente"], "ip": g["ip"], "modell": g.get("modell"), "profil": k["profil"],
                        "geprueft": bool(mi.get("geprueft")), "modell_name": mi.get("name"), "name_vorschlag": "%s (Erzeuger)" % (mi.get("name") or g.get("modell") or "Shelly"),
                        "uebernommen": schluessel in in_anlage, "ist_last": g["kennung"] in als_last})
    return erg


def uebernehmen(daten, kennung, komponente, name=None, nennleistung_w=None):
    """Legt den Shelly als Erzeuger in der Anlage an. Die Eingänge (Module, Ausrichtung) sind danach im Gerätefenster einzutragen."""
    k = next((x for x in kandidaten(daten) if x["kennung"] == kennung and x["komponente"] == komponente), None)
    if k is None:
        raise anlage.AnlageFehler("Gerät nicht im Suchergebnis, bitte erst Shellys suchen")
    if k["ist_last"]:
        raise anlage.AnlageFehler("Dieser Shelly ist als Last übernommen (Verbraucher) und kann nicht zugleich Erzeuger sein")
    if k["uebernommen"]:
        raise anlage.AnlageFehler("Ist schon übernommen")
    n = anlage._name(name) if name else k["name_vorschlag"]
    leistung = anlage._zahl(nennleistung_w, "Nennleistung", 10, 20000, ganz=True, leer_ok=True)
    typ, _, nr = komponente.partition(":")
    if typ not in ABFRAGE or not nr.isdigit():
        raise anlage.AnlageFehler("Komponente nicht unterstützt")
    d = anlage.lade(daten)
    if any(w["name"].lower() == n.lower() for w in d["wechselrichter"]):
        raise anlage.AnlageFehler("Der Name ist schon vergeben")
    eintrag = {"schluessel": "%s#%s" % (kennung, komponente), "seriennr": None, "name": n, "modell": k["modell_name"] or k["modell"], "art": "shelly", "ip": k["ip"],
               "kennung": kennung, "profil": k["profil"], "abfrage": ABFRAGE[typ] % int(nr), "vorzeichen": "auto",
               "eingaenge": [{"nr": 1, "belegt": True, "module": None, "modul_wp": None, "neigung_grad": None, "azimut_grad": None, "verschattung_prozent": 0}]}
    if leistung:
        eintrag["nennleistung_w"] = leistung
        eintrag["nennleistung_quelle"] = "Eingabe"
    d["wechselrichter"].append(eintrag)
    anlage._speichere(daten, d)


def uebernehmen_aus_fund(daten, schluessel, fund, komponente=None, name=None, nennleistung_w=None):
    """Richtet einen gefundenen Shelly als Erzeuger ein (aus dem Fund im Geräteregister statt aus dem letzten Suchergebnis). Ohne Angabe der Komponente gilt die erste passende."""
    ang = fund.get("angaben") or {}
    passend = [k for k in ang.get("komponenten", []) if k.get("profil") in ERZEUGER_PROFILE]
    k = next((x for x in passend if komponente in (None, "", x["komponente"])), None)
    if k is None:
        raise anlage.AnlageFehler("Dieses Gerät hat keine Komponente, die sich als Erzeuger eignet")
    if any((x.get("kennung") or "") == schluessel for x in lasten.lade(daten)["lasten"]):
        raise anlage.AnlageFehler("Dieser Shelly ist als Last übernommen (Verbraucher) und kann nicht zugleich Erzeuger sein")
    angaben = fund.get("angaben") or {}
    vorschlag = lasten.namensvorschlag(angaben, (angaben.get("ausgaenge") or [{}])[0].get("id"))
    if vorschlag and any(w["name"].lower() == vorschlag.lower() for w in anlage.lade(daten)["wechselrichter"]):
        vorschlag = None
    n = anlage._name(name) if name else (vorschlag or "%s (Erzeuger)" % (fund.get("typ") or fund.get("modell") or "Shelly"))
    leistung = anlage._zahl(nennleistung_w, "Nennleistung", 10, 20000, ganz=True, leer_ok=True)
    typ, _, nr = k["komponente"].partition(":")
    if typ not in ABFRAGE or not nr.isdigit():
        raise anlage.AnlageFehler("Komponente nicht unterstützt")
    d = anlage.lade(daten)
    sl = "%s#%s" % (schluessel, k["komponente"])
    if any(w.get("schluessel") == sl for w in d["wechselrichter"]):
        raise anlage.AnlageFehler("Ist schon übernommen")
    if any(w["name"].lower() == n.lower() for w in d["wechselrichter"]):
        raise anlage.AnlageFehler("Der Name ist schon vergeben")
    eintrag = {"schluessel": sl, "seriennr": None, "name": n, "modell": fund.get("typ") or fund.get("modell"), "art": "shelly", "ip": fund.get("adresse"),
               "kennung": schluessel, "profil": k["profil"], "abfrage": ABFRAGE[typ] % int(nr), "vorzeichen": "auto",
               "eingaenge": [{"nr": 1, "belegt": True, "module": None, "modul_wp": None, "neigung_grad": None, "azimut_grad": None, "verschattung_prozent": 0}]}
    if leistung:
        eintrag["nennleistung_w"] = leistung
        eintrag["nennleistung_quelle"] = "Eingabe"
    d["wechselrichter"].append(eintrag)
    anlage._speichere(daten, d)


def modbus_aus_fund(daten, schluessel, fund, name=None, nennleistung_w=None):
    """Richtet einen gefundenen Modbus-Zähler (zum Beispiel EM24) als Erzeuger ein: die Erzeugungsanlage hinter dem Zähler, die EMM nur über ihn kennt. Der Eintrag steht
    unter "wechselrichter" mit `art = "modbus-zaehler"` (Module und Ausrichtung wie bei jedem Erzeuger; Vorzeichen `auto`). Der Zähler wird nur gelesen (Kommunikator `modbus-tcp`)."""
    ang = fund.get("angaben") or {}
    port, unit = ang.get("port") or 502, ang.get("unit") if ang.get("unit") is not None else 1
    if not fund.get("adresse") or not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535 or not isinstance(unit, int) or isinstance(unit, bool) or not 0 <= unit <= 255:
        raise anlage.AnlageFehler("Adresse, Port oder Unit-Id des Zählers ist ungültig")
    n = anlage._name(name) if name else "%s (Erzeuger)" % (fund.get("typ") or fund.get("modell") or "Zähler")
    leistung = anlage._zahl(nennleistung_w, "Nennleistung", 10, 1000000, ganz=True, leer_ok=True)
    d = anlage.lade(daten)
    if any(w.get("schluessel") == schluessel for w in d["wechselrichter"]):
        raise anlage.AnlageFehler("Ist schon übernommen")
    if any(w["name"].lower() == n.lower() for w in d["wechselrichter"]):
        raise anlage.AnlageFehler("Der Name ist schon vergeben")
    eintrag = {"schluessel": schluessel, "seriennr": None, "name": n, "modell": fund.get("typ") or fund.get("modell"), "art": "modbus-zaehler", "ip": fund["adresse"], "port": port, "unit": unit,
               "kennung": schluessel, "vorzeichen": "auto",
               "eingaenge": [{"nr": 1, "belegt": True, "module": None, "modul_wp": None, "neigung_grad": None, "azimut_grad": None, "verschattung_prozent": 0}]}
    if ang.get("treiber"):                              # Gerät hinter einem Gateway: die Leistung ist vorzeichenlos (Erzeugung positiv)
        eintrag.update(treiber=ang["treiber"], teiltyp=ang.get("teiltyp"), vorzeichen="positiv")
    if ang.get("seriennr"):
        eintrag["zaehler_seriennr"] = ang["seriennr"]
    if leistung:
        eintrag["nennleistung_w"] = leistung
        eintrag["nennleistung_quelle"] = "Eingabe"
    d["wechselrichter"].append(eintrag)
    anlage._speichere(daten, d)


def opendtu_aus_fund(daten, schluessel, fund, name=None, nennleistung_w=None):
    """Richtet einen Wechselrichter an einer OpenDTU als Erzeuger ein (`art = "opendtu"`, Schlüssel des Fundes `opendtu-wr:<Seriennummer>`). Eingänge: so viele, wie die OpenDTU meldet
    (sonst einer; Module und Ausrichtung danach im Gerätefenster). Die Leistung ist vorzeichenlos (Erzeugung positiv). Gelesen wird nur (Kommunikator `opendtu-http-01`)."""
    ang = fund.get("angaben") or {}
    art = "http-stick" if ang.get("treiber") == "stick" else "opendtu"
    if not fund.get("adresse") or not ang.get("seriennr"):
        raise anlage.AnlageFehler("Adresse oder Seriennummer des Wechselrichters fehlt")
    n = anlage._name(name) if name else (fund.get("name") or "Wechselrichter")
    leistung = anlage._zahl(nennleistung_w if nennleistung_w not in (None, "") else ang.get("nennleistung_w"), "Nennleistung", 10, 1000000, ganz=True, leer_ok=True)
    anzahl = ang.get("eingaenge") if isinstance(ang.get("eingaenge"), int) and not isinstance(ang.get("eingaenge"), bool) and 1 <= ang["eingaenge"] <= 6 else 1
    d = anlage.lade(daten)
    if any(w.get("schluessel") == schluessel for w in d["wechselrichter"]):
        raise anlage.AnlageFehler("Ist schon übernommen")
    if any(w["name"].lower() == n.lower() for w in d["wechselrichter"]):
        raise anlage.AnlageFehler("Der Name ist schon vergeben")
    eintrag = {"schluessel": schluessel, "seriennr": ang["seriennr"], "name": n, "modell": fund.get("typ") or fund.get("modell"), "art": art, "ip": fund["adresse"], "kennung": schluessel,
               "vorzeichen": "positiv", "transport": {"art": "http", "aktiv": True, "host": fund["adresse"]},
               "eingaenge": [{"nr": i + 1, "belegt": True, "module": None, "modul_wp": None, "neigung_grad": None, "azimut_grad": None, "verschattung_prozent": 0} for i in range(anzahl)]}
    if leistung:
        eintrag["nennleistung_w"] = leistung
        eintrag["nennleistung_quelle"] = "Eingabe" if nennleistung_w not in (None, "") else "Gerät"
    d["wechselrichter"].append(eintrag)
    anlage._speichere(daten, d)


def cloud_aus_fund(daten, schluessel, fund, name=None, nennleistung_w=None):
    """Richtet die PV eines Speichers aus einer Cloud als Erzeuger ein (`art = "anker-cloud"`). Gelesen wird nur (Kommunikator `anker-cloud-01`)."""
    ang = fund.get("angaben") or {}
    if not ang.get("seriennr"):
        raise anlage.AnlageFehler("Seriennummer des Geräts fehlt")
    n = anlage._name(name) if name else (fund.get("name") or "Speicher")
    leistung = anlage._zahl(nennleistung_w, "Nennleistung", 10, 1000000, ganz=True, leer_ok=True)
    d = anlage.lade(daten)
    if any(w.get("schluessel") == schluessel for w in d["wechselrichter"]):
        raise anlage.AnlageFehler("Ist schon übernommen")
    if any(w["name"].lower() == n.lower() for w in d["wechselrichter"]):
        raise anlage.AnlageFehler("Der Name ist schon vergeben")
    eintrag = {"schluessel": schluessel, "seriennr": ang["seriennr"], "name": n, "modell": fund.get("modell"), "art": "anker-cloud", "kennung": schluessel,
               "vorzeichen": "positiv", "transport": {"art": "http", "aktiv": True, "host": "anker-cloud"},
               "eingaenge": [_eingang(i + 1) for i in range(ang.get("eingaenge") or 1)]}          # so viele, wie die Cloud je Gerät nennt
    if leistung:
        eintrag["nennleistung_w"] = leistung
        eintrag["nennleistung_quelle"] = "Eingabe"
    d["wechselrichter"].append(eintrag)
    anlage._speichere(daten, d)


def _eingang(nr):
    return {"nr": nr, "belegt": True, "module": None, "modul_wp": None, "neigung_grad": None, "azimut_grad": None, "verschattung_prozent": 0}


def cloud_eingaenge_nachziehen(daten, funde):
    """Ergänzt bei schon eingerichteten Cloud-Speichern die fehlenden Eingänge, wenn die Cloud mehr nennt. Vorhandene Angaben bleiben, es wird nichts entfernt."""
    zahl = {f["schluessel"]: (f.get("angaben") or {}).get("eingaenge") for f in funde}
    namen = {f["schluessel"]: f.get("name") for f in funde}
    d, neu = anlage.lade(daten), 0
    for w in d["wechselrichter"]:
        name, modell = namen.get(w.get("schluessel")), str(w.get("modell"))
        unbenannt = w.get("name") == modell or str(w.get("name")).startswith(modell + " (")          # nur ein Modellname: den aus der App übernehmen
        if name and unbenannt and name != w.get("name") and not any(x.get("name", "").lower() == name.lower() for x in d["wechselrichter"]):
            w["name"] = name
            neu += 1
        n, da = zahl.get(w.get("schluessel")), w.get("eingaenge") or []
        if n and len(da) < n:
            w["eingaenge"] = da + [_eingang(i + 1) for i in range(len(da), n)]
            neu += 1
    if neu:
        anlage._speichere(daten, d)
    return neu


VORZEICHEN = ("auto", "betrag", "positiv", "negativ")


def einstellen(daten, schluessel, vorzeichen=None, abschalten=None, regelbar=None):
    """Stellt Vorzeichen und/oder den Haken „ausschalten, wenn die Regelung nicht mehr kompensieren kann“ eines Shelly-Erzeugers ein."""
    if vorzeichen is not None and vorzeichen not in VORZEICHEN:
        raise anlage.AnlageFehler("Vorzeichen muss betrag, positiv oder negativ sein")
    d = anlage.lade(daten)
    w = next((x for x in d["wechselrichter"] if x.get("schluessel") == schluessel and x.get("art") in ("shelly", "modbus-zaehler", "opendtu", "http-stick")), None)
    if w is None:
        raise anlage.AnlageFehler("Erzeuger nicht gefunden")
    if vorzeichen is not None:
        w["vorzeichen"] = vorzeichen
    if abschalten is not None:
        if abschalten and (w.get("art") in ("modbus-zaehler", "opendtu", "http-stick") or "Switch.GetStatus" not in (w.get("abfrage") or "")):
            raise anlage.AnlageFehler("Dieses Gerät ist ein reines Messgerät und kann nichts ausschalten")
        w["abschalten"] = bool(abschalten)
    if regelbar is not None:
        if w.get("art") not in ("http-stick", "opendtu"):
            raise anlage.AnlageFehler("Dieses Gerät lässt sich nicht begrenzen")
        w["regelbar"] = regelbar is True
    anlage._speichere(daten, d)
    _live.pop(schluessel, None)


def _hole(ip, abfrage, timeout=1.5):
    with urllib.request.urlopen("http://%s%s" % (ip, abfrage), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def messen(eintrag, profile=None, wirksam=None):
    """Aktueller Stand eines Shelly-Erzeugers: {"erreichbar", "leistung_w" (Erzeugung nach Vorzeichen-Einstellung, nie negativ), "roh_w", "spannung_v", "energie_wh", "rueckspeisung_wh"}."""
    profile = profile or shellyprofil.lade_profile()
    p = profile.get(eintrag.get("profil"))
    if p is None:
        return {"erreichbar": False, "fehler": "Profil fehlt"}
    try:
        st = _hole(eintrag["ip"], eintrag["abfrage"])
    except Exception as e:
        return {"erreichbar": False, "fehler": type(e).__name__}
    m = shellyprofil.messwerte(p, st)
    w = m.get("leistung_w")
    from emm.kern import wiedergabe
    wirk = wirksam or eintrag.get("vorzeichen") or "auto"
    if wirk == "auto":
        wirk = "betrag"                                 # ohne Verlauf (Aufruf ohne `wirksam`): Betrag
    erz = wiedergabe.erzeuger_w(w, wirk)
    return {"erreichbar": True, "leistung_w": None if erz is None else round(erz, 1), "roh_w": w, "vorzeichen_wirksam": wirk, "spannung_v": m.get("spannung_v"), "energie_wh": m.get("bezug_wh"),
            "rueckspeisung_wh": m.get("rueckspeisung_wh")}


def live(daten, max_alter=3.0):
    """{schluessel: Stand} aller Shelly-Erzeuger der Anlage (höchstens alle `max_alter` s neu gelesen)."""
    erg = {}
    profile = None
    for w in anlage.lade(daten)["wechselrichter"]:
        if w.get("art") != "shelly":
            continue
        t, v = _live.get(w["schluessel"], (0.0, None))
        if v is None or time.time() - t > max_alter:
            profile = profile or shellyprofil.lade_profile()
            from emm.kern import wiedergabe
            vz = w.get("vorzeichen") or "auto"
            v = messen(w, profile, wiedergabe.auto_aus_datei(daten, w["name"]) if vz == "auto" else vz)
            _live[w["schluessel"]] = (time.time(), v)
        erg[w["schluessel"]] = v
    return erg
