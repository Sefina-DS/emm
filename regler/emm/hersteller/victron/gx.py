"""Victron GX über Modbus TCP: Erkennen, Entdecken und Lesen, nur lesend (Funktionscode 3). Die Registerbedeutung steht im Profil `victron-gx.toml` (Quelle: Victron
`dbus_modbustcp`, `attributes.csv` und `unitid2di.csv`).

Der GX erreicht seine Geräte über Unit-Ids: 100 ist die Gesamtanlage („system“, Geräteinstanz 0), 204 bis 247 sind feste Anschlüsse, alle übrigen Unit-Ids sind Geräteinstanzen
je Anlage. Welcher Gerätetyp (Netzzähler, Batterie, PV-Wechselrichter, Multi, Last, ...) hinter einer Unit liegt, sagt der GX nicht; `entdecken` fragt je Unit ein dokumentiertes
Signaturregister jedes Gerätetypes des Profils ab und liest Seriennummer und CustomName, damit man die Geräte mit bekannten vergleichen kann (nichts wird geraten)."""
import concurrent.futures
import os
import re

from emm.kern import geraeteprofil, profilsuche
from emm.transport import modbus_tcp

TYP = "Victron GX"
TREIBER = "victron-gx"
UNIT_ANLAGE = 100
UNIT_FREMD = 247                # an einem GX unbenutzt
SUCH_UNITS = range(1, 61)
SERIE_MUSTER = re.compile(r"^[0-9A-Za-z]{8,20}$")
PROFIL = "victron-gx.toml"
_profil = {"p": None}


def profil():
    """Das geladene Profil (einmal); `None`, wenn es nicht auffindbar ist."""
    if _profil["p"] is None:
        for ordner in profilsuche.SUCHE:
            pfad = os.path.join(ordner, PROFIL) if ordner else None
            if pfad and os.path.exists(pfad):
                _profil["p"] = geraeteprofil.lade_profil(pfad)
                break
    return _profil["p"]


def _profil_pflicht():
    p = profil()
    if p is None:
        raise ValueError("Profil %s nicht gefunden" % PROFIL)
    return p


def geraetetypen():
    """{Name: Beschreibung des Gerätetypes} aus dem Profil (`[[geraetetyp]]`)."""
    return {d["name"]: d for d in _profil_pflicht().get("geraetetyp", [])}


def _bloecke(typ):
    return [b for b in _profil_pflicht()["block"] if b.get("geraetetyp") == typ]


def _text(regs):
    b = b"".join(r.to_bytes(2, "big") for r in regs)
    return b.decode("ascii", "replace").strip("\x00 ").strip()


def _netz_unit(host, port, timeout):
    """Unit-Id des Netzzählers am GX: die erste Unit mit plausibler Spannung (150 bis 280 V) an 2616, 2618 und 2620; sonst `None`."""
    for unit in SUCH_UNITS:
        try:
            with modbus_tcp.Verbindung(host, port, unit, timeout) as v:
                r = v.lesen(2616, 5)
        except (OSError, modbus_tcp.ModbusFehler):
            continue
        if all(1500 <= r[i] <= 2800 for i in (0, 2, 4)):
            return unit
    return None


def _ignoriert_unit(host, port, timeout):
    """Ein GX weist eine unbenutzte Unit ab. Liefert auch die Unit `UNIT_FREMD` die Kennung aus Register 800, achtet das Gerät nicht auf die Unit und ist kein GX
    (zum Beispiel der Netzwerkstick eines Wechselrichters)."""
    s = geraetetypen()["system"]
    try:
        with modbus_tcp.Verbindung(host, port, UNIT_FREMD, timeout) as v:
            return SERIE_MUSTER.match(_text(v.lesen(s["serie_adresse"], s["serie_anzahl"]))) is not None
    except (OSError, modbus_tcp.ModbusFehler):
        return False


def erkennen(host, port=502, timeouts=2.0, units=None):
    """Prüft, ob an `host` ein Victron GX antwortet: Unit 100 liefert an Register 800 eine Kennung aus Buchstaben und Ziffern und die Register der Gesamtanlage lassen sich lesen.
    Der Typ ist **abgeleitet**, das Gerät nennt keinen Namen. Gibt `{"typ", "modell", "seriennr", "firmware", "unit", "port", "treiber", "angebot", "erkannt_ueber"}` oder `None`
    zurück; `unit` ist die des Netzzählers (oder `None`)."""
    try:
        p = _profil_pflicht()
        with modbus_tcp.Verbindung(host, port, UNIT_ANLAGE, timeouts) as v:
            serie = _text(v.lesen(geraetetypen()["system"]["serie_adresse"], geraetetypen()["system"]["serie_anzahl"]))
            if not SERIE_MUSTER.match(serie):
                return None
            if _ignoriert_unit(host, port, timeouts):
                return None
            b = next(b for b in p["block"] if b["name"] == "system_1")
            v.lesen(b["start"], b["anzahl"])
    except (OSError, modbus_tcp.ModbusFehler, ValueError, StopIteration, KeyError):
        return None
    unit = _netz_unit(host, port, min(timeouts, 1.0))
    try:
        liste = geraete(host, port, units=units)
    except (OSError, modbus_tcp.ModbusFehler, ValueError):
        liste = []
    netz_serie = next((x["seriennr"] for x in liste if x["typ"] == "grid" and x["unit"] == unit), None)
    return {"typ": TYP, "ident": netz_serie, "teilgeraete": teilgeraete(liste), "modell": None, "seriennr": serie, "firmware": None, "unit": unit, "port": port, "treiber": TREIBER,
            "angebot": ["netzzaehler"] if unit is not None else [],
            "erkannt_ueber": "Unit 100: Kennung in Register 800 und Gesamtanlage-Register 808 bis 866 lesbar" + (
                "; Netzzähler an Unit %d (plausible Spannung an Register 2616/2618/2620)" % unit if unit is not None else "; kein Netzzähler gefunden")}


def entdecken(host, port=502, timeout=0.8, units=None):
    """Alle Units, an denen ein Gerätetyp des Profils antwortet: `[{"unit", "typen": [Name, ...]}]`. Je Unit eine Verbindung und je Gerätetyp ein Lesezugriff auf sein Signaturregister
    (`signatur` im Profil); eine Unit gilt für einen Gerätetyp, wenn das Register ohne Ausnahme gelesen wird. Das ist ein Hinweis, kein Beweis: Seriennummer und CustomName zeigen, was es ist."""
    ds = geraetetypen()

    def eine(unit):
        gef = []
        try:
            with modbus_tcp.Verbindung(host, port, unit, timeout) as v:
                for name, d in ds.items():
                    try:
                        v.lesen(d["signatur"], 1)
                        gef.append(name)
                    except modbus_tcp.ModbusFehler:
                        pass
        except OSError:
            return None
        return {"unit": unit, "typen": gef} if gef else None
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        return [e for e in pool.map(eine, range(0, 256) if units is None else units) if e]


def kennung(host, port, unit, typ, timeout=1.5):
    """Seriennummer und CustomName eines Geräts (nur die Kennungsregister des Gerätetyps); fehlt eines, ist der Wert `None`."""
    d = geraetetypen()[typ]
    erg = {"seriennr": None, "name": None}
    with modbus_tcp.Verbindung(host, port, unit, timeout) as v:
        for adr, n, ziel in ((d.get("serie_adresse"), d.get("serie_anzahl"), "seriennr"), (d.get("name_adresse"), d.get("name_anzahl"), "name")):
            if adr is None:
                continue
            try:
                erg[ziel] = _text(v.lesen(adr, n)) or None
            except modbus_tcp.ModbusFehler:
                pass
    return erg


NICHT_AUFGEFUEHRT = ("system", "multi")      # Gesamtanlage (nur Summen, keine eigene Kennung) und Gerätetyp ohne Messwerte im Profil


TEILGERAETE = {"pvinverter": ("PV-Wechselrichter", ["erzeuger"]), "battery": ("Batterie", ["akku"]), "vebus": ("Multi (VE.Bus)", ["laderegler"]), "acload": ("AC-Last", []),
               "temperature": ("Temperatursensor", [])}


def teilgeraete(liste):
    """Die Geräte hinter dem GX als Fund-Beschreibung für das Geräteregister (`{"unit", "typ", "beschreibung", "angebot", "seriennr", "name"}`). Den Netzzähler (`grid`) bietet der Fund
    des GX selbst an; die Gesamtanlage steht nicht darin. PV-Wechselrichter (Erzeuger), Batterie (Akku) und Multi (Laderegler) lassen sich einbinden, die übrigen Typen werden aufgezählt."""
    return [{"unit": x["unit"], "typ": x["typ"], "beschreibung": TEILGERAETE[x["typ"]][0], "angebot": TEILGERAETE[x["typ"]][1], "seriennr": x["seriennr"], "name": x["name"]}
            for x in liste if x["typ"] in TEILGERAETE and x["unit"]]


def geraete(host, port=502, timeout=0.8, units=None):
    """Die Geräte hinter einem GX: `[{"unit", "typ", "seriennr", "name"}]`, je Unit und Gerätetyp eines (eine Unit kann mehrere Typen tragen). Nur lesend."""
    erg = []
    for e in entdecken(host, port, timeout, units):
        for typ in e["typen"]:
            if typ in NICHT_AUFGEFUEHRT:
                continue
            try:
                k = kennung(host, port, e["unit"], typ)
            except (OSError, modbus_tcp.ModbusFehler):
                k = {"seriennr": None, "name": None}
            erg.append({"unit": e["unit"], "typ": typ, **k})
    return erg


def lese_geraet(host, port, unit, typ, timeout=3.0):
    """Alle Blöcke eines Gerätetypes an einer Unit lesen. Gibt `{"werte": {Messpunkt: Wert}, "nicht_lesbar": [Blockname], "seriennr": str|None, "name": str|None}` zurück;
    ein Block, den das Gerät verweigert, steht in `nicht_lesbar`, die übrigen Blöcke werden trotzdem geliefert."""
    p = _profil_pflicht()
    d = geraetetypen()[typ]
    werte, fehlt = {}, []
    serie = name = None
    with modbus_tcp.Verbindung(host, port, unit, timeout) as v:
        for b in _bloecke(typ):
            try:
                regs = v.lesen(b["start"], b["anzahl"])
            except modbus_tcp.ModbusFehler:
                fehlt.append(b["name"])
                continue
            w = geraeteprofil.dekodiere(p, b["fc"], b["start"], regs)
            if w is None:
                fehlt.append(b["name"])
            else:
                werte.update(w)
        for adr, n, ziel in ((d.get("serie_adresse"), d.get("serie_anzahl"), "serie"), (d.get("name_adresse"), d.get("name_anzahl"), "name")):
            if adr is None:
                continue
            try:
                t = _text(v.lesen(adr, n))
            except modbus_tcp.ModbusFehler:
                continue
            if ziel == "serie":
                serie = t or None
            else:
                name = t or None
    return {"werte": werte, "nicht_lesbar": fehlt, "seriennr": serie, "name": name}


def uebersicht(host, port=502, timeout=0.8):
    """Alles, was der GX lesbar anbietet: `[{"unit", "typen": {Name: lese_geraet-Ergebnis}}]` (nur Lesen)."""
    erg = []
    for e in entdecken(host, port, timeout):
        erg.append({"unit": e["unit"], "typen": {d: lese_geraet(host, port, e["unit"], d, max(timeout, 2.0)) for d in e["typen"]}})
    return erg


def lese_netz(host, port, unit, timeout=3.0):
    """Netzzähler am GX in der Form der Modbus-Zähler: `w` = Summe der Phasen (Bezug positiv), `l`, `v`, `i`, `f` (Frequenz, `None` wenn der Zähler keine meldet),
    `bezug_wh` und `einsp_wh` (Zählerstände des Gerätetypes `grid`); Leistungsfaktor liefert der GX nicht verlässlich (`None`)."""
    r = lese_geraet(host, port, unit, "grid", timeout)
    w = r["werte"]
    if "grid_1" in r["nicht_lesbar"] or "netz_l1_w" not in w:
        raise ValueError("Netzzähler an Unit %s nicht lesbar" % unit)
    l = [w["netz_l%d_w" % i] for i in (1, 2, 3)]
    f = w.get("netz_f_hz")
    return {"w": float(sum(l)), "l": l, "v": [w["netz_u_l%d_v" % i] for i in (1, 2, 3)], "i": [w["netz_i_l%d_a" % i] for i in (1, 2, 3)],
            "pf": None, "f": f if f else None,
            "bezug_wh": round(w["netz_bezug_kwh"] * 1000) if "netz_bezug_kwh" in w else None,
            "einsp_wh": round(w["netz_einspeisung_kwh"] * 1000) if "netz_einspeisung_kwh" in w else None}


def lese_pv(host, port, unit, timeout=3.0):
    """PV-Wechselrichter am GX (Gerätetyp `pvinverter`) in der Form der Modbus-Zähler: `w` = Summe der Phasen (nie negativ, die Register sind vorzeichenlos), `l`, `v`, `i`,
    `f`; Leistungsfaktor und Zählerstände liefert der Treiber nicht (`None`, die Energie je Phase steht im Profil)."""
    r = lese_geraet(host, port, unit, "pvinverter", timeout)
    w = r["werte"]
    if "pvinverter_1" in r["nicht_lesbar"] or "pv_l1_w" not in w:
        raise ValueError("PV-Wechselrichter an Unit %s nicht lesbar" % unit)
    l = [w["pv_l%d_w" % i] for i in (1, 2, 3)]
    f = w.get("pv_f_hz")
    return {"w": float(sum(l)), "l": l, "v": [w["pv_u_l%d_v" % i] for i in (1, 2, 3)], "i": [w["pv_i_l%d_a" % i] for i in (1, 2, 3)],
            "pf": None, "f": f if f else None, "bezug_wh": None, "einsp_wh": None}


def lese_akku(host, port, unit, timeout=3.0):
    """Batterie am GX (Gerätetyp `battery`): `soc` (Prozent), `w` (Leistung; **Laden positiv** nach der Victron-Konvention für die Batterieleistung, nicht aus der Registerliste belegt),
    `v`, `a`, `temp_c`, `kapazitaet_ah`, `soh` und `ladestrom_max_a` (Grenze, die der Akku dem GX meldet; jeweils `None`, wenn der GX den Wert nicht liefert). Nur lesend."""
    r = lese_geraet(host, port, unit, "battery", timeout)
    w = r["werte"]
    if "battery_1" in r["nicht_lesbar"] or "bat_soc_prozent" not in w:
        raise ValueError("Batterie an Unit %s nicht lesbar" % unit)
    return {"soc": w["bat_soc_prozent"], "w": w.get("bat_leistung_w"), "v": w.get("bat_spannung_v"), "a": w.get("bat_strom_a"), "temp_c": w.get("bat_temperatur_c"),
            "kapazitaet_ah": w.get("bat_kapazitaet_ah"), "soh": w.get("bat_soh_prozent"), "ladestrom_max_a": w.get("bat_ladestrom_max_a")}


def lese_anlage(host, port, timeout=3.0):
    """Gesamtanlage (Unit 100) als Messpunkte des Profils (Netz, Verbrauch, PV, Akku); noch von keiner Anzeige genutzt."""
    return lese_geraet(host, port, UNIT_ANLAGE, "system", timeout)["werte"]
