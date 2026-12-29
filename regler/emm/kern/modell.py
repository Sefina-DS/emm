"""Einheitliches Modell für die Übersicht (Schicht 4 aus GERAETE_SCHICHT.md), erster Schritt: Summen über Rollen.

Jedes Gerät meldet feste Messpunkte (`ac_w`, `pv_w`, `akku_w`, `soc`, `netz_w`, `last_w`, `online`) und trägt eine oder mehrere Rollen:
  erzeuger     liefert PV-/AC-Leistung, geht in „Solar“ und „Haus“ ein
  speicher     hat einen Akku, geht in „Akku“ ein
  netzzaehler  misst Netzbezug und Einspeisung (Einspeisung positiv), geht in „Netz“ und „Haus“ ein. Es gilt der eine gewählte Messpunkt der Anlage
               (Zähler am Adapter oder CT-Klemmen eines Wechselrichters), nie mehrere zusammen
  last         schaltbare Last (Dynamische Lasten), geht in „Lasten“ ein und wird vom Haus abgezogen

Die Summen (Solar, Haus, Akku, SOC) bilden sich nur noch aus den Rollen, nicht mehr aus festen Gerätenamen. Ein weiteres Gerät
(Growatt, Victron, Deye, ein zweiter Hybrid ...) fließt ein, sobald es in der Liste steht und eine Rolle hat.

Dieses Modul liest nichts von der Anlage und sendet nichts. Die Quellen der Werte (RS485, Dongle, Shelly ...) kennt es nicht.
Rollen stehen im Eintrag des Wechselrichters in `anlage.json` unter `rollen` (Liste); fehlt das Feld, gilt die Standardrolle der Bauart.
"""

STANDARD_ROLLEN = {
    "shelly": ("erzeuger",),        # Balkon-PV am Shelly
    "opendtu": ("erzeuger",),       # Hoymiles-Wechselrichter an einer OpenDTU (HTTP)
    "http-stick": ("erzeuger",),       # Wechselrichter an einem WLAN-Stick (HTTP)
    "anker-cloud": ("erzeuger",),      # PV eines Speichers aus der Anker-Cloud
    "modbus-zaehler": ("erzeuger",),   # Erzeugungsanlage hinter einem Modbus-Zähler (zum Beispiel EM24)
    "zaehler": ("netzzaehler",),    # der gewählte Netz-Messpunkt (Zähler oder CT-Klemmen), siehe `gui._netz_gerat`
    "lasten": ("last",),            # Summe der Dynamischen Lasten
}
GUELTIGE_ROLLEN = ("erzeuger", "speicher", "netzzaehler", "last")


def rollen_von(art, eintrag=None):
    """Rollen eines Geräts: aus dem Feld `rollen` im Anlageneintrag, sonst die Standardrolle der Bauart (unbekannte Bauart: keine)."""
    if eintrag and isinstance(eintrag.get("rollen"), (list, tuple)):
        return tuple(r for r in eintrag["rollen"] if r in GUELTIGE_ROLLEN)
    if art in STANDARD_ROLLEN:
        return STANDARD_ROLLEN[art]
    from emm.kern import treiberregister                      # Standardrollen der Wechselrichter-Bauarten nennt ihr Treiber
    t = treiberregister.treiber_fuer(art)
    if t is not None and t.standard_rollen:
        return tuple(t.standard_rollen)
    return ("erzeuger",) if eintrag is not None else ()           # unbekannte Bauart eines Wechselrichter-Eintrags: liefert Leistung


def in_summen(eintrag):
    """Zählt das Gerät in die Summen (Solar, Haus, Akku, Netz)? Feld `in_summen` im Anlageneintrag; fehlt es, gilt True. Nur `false` (auch 0) schließt aus:
    das Gerät bleibt sichtbar und wird weiter abgefragt, fließt aber nicht ein (unsicherer Fall, nur per Datei zu setzen)."""
    return not (isinstance(eintrag, dict) and eintrag.get("in_summen") in (False, 0, "false"))


def summen_rollen(art, eintrag=None):
    """Rollen für die Summenrechnung: wie `rollen_von`, aber leer, wenn das Gerät mit `in_summen = false` ausgeschlossen ist."""
    return rollen_von(art, eintrag) if in_summen(eintrag) else ()


def arten_der_anlage(anl, standard=None):
    """Bauarten der Wechselrichter, die in der Anlage (`anlage.json`, Eintrag `wechselrichter`) stehen, in der Reihenfolge der Anlage und ohne Doppelte.
    Nicht lesbar (None): `standard` (die Ausstattung der Referenzanlage). Lesbar, aber ohne Wechselrichter: keine Bauart (frische Installation ohne Geräte)."""
    if standard is None:                                               # Ausstattung ohne Angabe: alle angemeldeten Wechselrichter-Treiber (heute Hybrid, PRO, MIC)
        from emm.kern import treiberregister
        standard = treiberregister.wechselrichter_arten()
    arten = []
    if isinstance(anl, dict) and isinstance(anl.get("wechselrichter"), list) and not anl.get("_fehlt"):
        for w in anl["wechselrichter"]:
            art = w.get("art") if isinstance(w, dict) else None
            if isinstance(art, str) and art and art not in arten:
                arten.append(art)
        return tuple(arten)
    return tuple(standard)


def geraet(schluessel, art, online, ac_w=None, pv_w=None, akku_w=None, soc=None, rollen=None, netz_w=None, last_w=None, akku_ac=False):
    """Ein Gerät im einheitlichen Modell. Ein fehlender Messpunkt ist None, nie 0. `akku_ac`: der Akku liefert seine Leistung über ein eigenes Wechselrichter-/Ladegerät ins Hausnetz
    (Akku hinter einem Gateway), sie ist also nicht schon in der AC-Leistung eines Erzeugers enthalten (beim Hybrid ist sie es) und geht ins Haus ein."""
    return {"schluessel": schluessel, "art": art, "rollen": tuple(rollen if rollen is not None else rollen_von(art)),
            "online": bool(online), "ac_w": ac_w, "pv_w": pv_w, "akku_w": akku_w, "soc": soc, "netz_w": netz_w, "last_w": last_w, "akku_ac": bool(akku_ac)}


def _summe(werte):
    """Einfache Addition von links nach rechts (nicht `sum`, das seit Python 3.12 genauer rechnet): gleiche Rundung wie die bisherige Rechnung."""
    erg = 0.0
    for w in werte:
        erg += w
    return erg


def summen(geraete):
    """Solar, Haus, Akku, SOC, Netz und Lasten aus den Rollen. Vorzeichen: Netz + = Einspeisung, Akku + = Laden.
    Hat die Anlage keinen Erzeuger, ist Solar 0 W. Ist ein Erzeuger offline, sind Solar und Haus unbekannt (None); ist der Netz-Messpunkt offline oder fehlt, sind Netz und Haus unbekannt.
    Ist ein Speicher offline, sind Akku und SOC unbekannt. Mehrere Speicher: Akkuleistung ist die Summe, der SOC der Mittelwert.
    Haus ist die Leistung der Erzeuger abzüglich Netz und abzüglich der Lasten (Öfen usw. gehören nicht zum Haushalt)."""
    erz = [g for g in geraete if "erzeuger" in g["rollen"]]
    spe = [g for g in geraete if "speicher" in g["rollen"]]
    netz_g = next((g for g in geraete if "netzzaehler" in g["rollen"]), None)       # nur der erste Netz-Messpunkt gilt
    las = [g for g in geraete if "last" in g["rollen"]]
    erz_ok = all(g["online"] for g in erz)
    netz = round(netz_g["netz_w"]) if netz_g is not None and netz_g["online"] and netz_g["netz_w"] is not None else None
    pv = (round(_summe(g["pv_w"] or 0.0 for g in erz)) if erz_ok else None) if erz else 0          # ohne Erzeuger in der Anlage: keine Erzeugung
    haus = None
    if erz_ok and netz is not None:                                                                   # ohne Erzeuger ist das Haus der Netzbezug
        haus = round(max(0.0, _summe(g["ac_w"] or 0.0 for g in erz) - netz_g["netz_w"]))
    ac_akkus = [g for g in spe if g.get("akku_ac")]
    if haus is not None and ac_akkus:                                                                 # Entladen (negativ) speist das Haus, Laden (positiv) entnimmt ihm
        if all(g["online"] and g["akku_w"] is not None for g in ac_akkus):
            haus = round(max(0.0, haus - _summe(g["akku_w"] for g in ac_akkus)))
        else:
            haus = None
    lasten = None
    if las and all(g["online"] and g["last_w"] is not None for g in las):
        lasten = round(_summe(g["last_w"] for g in las))
    if lasten and haus is not None:
        haus = max(0, haus - lasten)
    spe_ok = bool(spe) and all(g["online"] for g in spe)
    akku = round(_summe(g["akku_w"] or 0.0 for g in spe)) if spe_ok else None
    socs = [g["soc"] for g in spe if g["soc"] is not None]
    soc = (sum(socs) / len(socs)) if spe_ok and socs else None
    return {"pv": pv, "haus": haus, "akku": akku, "soc": soc, "netz": netz, "lasten": lasten}
