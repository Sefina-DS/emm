"""Zähler im Haus (Messpunkte): ein Zähler, der nicht der Netzzähler ist, sondern etwas im Haus misst. Er wird gelesen und angezeigt; mit "eigen": true bekommt er in der Übersicht eine eigene Kugel und wird vom Haus abgezogen
(nur in der Live-Anzeige, noch nicht in der Statistik).

`anlage.json` unter "messpunkte": [{"quelle": <Kennung wie beim Netzzähler: shelly:<ip>, modbus:<Seriennummer oder Adresse>, wr:<Schlüssel>>, "name",
"netzpunkt": "1", "gruppe": None}]. `netzpunkt` und `gruppe` sind für mehrere Netzpunkte und eigene Gruppen vorgesehen und werden noch nicht ausgewertet.
Netzwerk-Zähler liest ihr Kommunikator nach `poll/messpunkt_<Tag>.jsonl`, CT-Klemmen stehen schon in der Aufzeichnung des Wechselrichters. Vorzeichen: Verbrauch positiv.
"""
import datetime
import json
import os
import time

from emm.kern import anlage, netzzaehler, speicherorte, treiberregister

FRISCH_S = netzzaehler.FRISCH_S


def liste(daten):
    return [m for m in anlage.lade(daten).get("messpunkte") or [] if isinstance(m, dict) and m.get("quelle")]


def gibt(daten, quelle):
    return any(m["quelle"] == quelle for m in liste(daten))


def _bekannt(d, quelle):
    art, _, rest = quelle.partition(":")
    if art == "shelly":
        return any(z.get("ip") == rest for z in d.get("shelly_zaehler") or [])
    if art == "modbus":
        return any((z.get("seriennr") or z.get("ip")) == rest for z in d.get("modbus_zaehler") or [])
    if art == "wr":
        return any(w.get("schluessel") == rest and treiberregister.ct_muster(w.get("art")) for w in d.get("wechselrichter") or [])
    return False


def setzen(daten, quelle, name):
    d = anlage.lade(daten)
    if not _bekannt(d, quelle):
        raise anlage.AnlageFehler("Dieser Zähler ist nicht bekannt")
    if netzzaehler.gewaehlt(d) == quelle:
        raise anlage.AnlageFehler("Das ist der Netzzähler der Anlage. Erst dort ausbinden.")
    alt = next((m for m in d.get("messpunkte") or [] if m.get("quelle") == quelle), {})
    rest = [m for m in d.get("messpunkte") or [] if m.get("quelle") != quelle]
    d["messpunkte"] = rest + [{"quelle": quelle, "name": anlage._name(name or "Zähler"), "netzpunkt": "1", "gruppe": None, "eigen": bool(alt.get("eigen"))}]
    anlage._speichere(daten, d)


def entfernen(daten, quelle):
    d = anlage.lade(daten)
    if anlage.messpunkt_austragen(d, quelle):
        anlage._speichere(daten, d)


def einstellen(daten, quelle, eigen):
    """Eigene Kugel in der Übersicht und damit vom Haus abgezogen: ja oder nein."""
    d = anlage.lade(daten)
    m = next((x for x in d.get("messpunkte") or [] if x.get("quelle") == quelle), None)
    if not m:
        raise anlage.AnlageFehler("Dieser Zähler ist nicht im Haus eingebunden")
    m["eigen"] = bool(eigen)
    anlage._speichere(daten, d)


def eigene(daten):
    """Die Zähler mit eigener Kugel: [{"name", "w"}]; ohne frischen Wert ist `w` None."""
    w = werte(daten)
    return [{"name": m.get("name") or "Zähler", "w": (w.get(m["quelle"]) or {}).get("w")} for m in liste(daten) if m.get("eigen")]


def vom_haus(haus_w, bereiche):
    """Haus ohne das, was eine eigene Kugel hat; nie unter 0. Ein unbekanntes Haus bleibt unbekannt."""
    return None if haus_w is None else max(0, haus_w - sum(max(0, b["w"] or 0) for b in bereiche))


def _letzte(daten):
    """Je Quelle die jüngste Zeile der heutigen Aufzeichnung."""
    erg = {}
    try:
        with open(speicherorte.datei(daten, "messpunkt", datetime.date.today().isoformat()), "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 60000))
            zeilen = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return erg
    for z in zeilen:
        try:
            m = json.loads(z)
            if m.get("netz_w") is not None:
                erg[m["messpunkt"]] = m
        except (ValueError, KeyError, AttributeError):
            continue
    return erg


def werte(daten):
    """{Quelle: {"w": Verbrauch in W, "alter_s"}}; Quellen ohne frischen Wert fehlen."""
    d = anlage.lade(daten)
    netzwerk, erg = _letzte(daten), {}
    for m in liste(daten):
        q = m["quelle"]
        if q.startswith("wr:"):
            w = next((x for x in d.get("wechselrichter") or [] if x.get("schluessel") == q[3:]), None)
            c = netzzaehler._ct(daten, w["art"]) if w else None
            if c and c["alter_s"] <= FRISCH_S:
                erg[q] = {"w": -c["w"], "alter_s": c["alter_s"]}
        elif q in netzwerk:
            alter = round(max(0.0, time.time() - netzwerk[q].get("ts", 0)))
            if alter <= FRISCH_S:
                erg[q] = {"w": round(netzwerk[q]["netz_w"]), "alter_s": alter}
    return erg
