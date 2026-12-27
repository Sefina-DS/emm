"""Netzzähler wählen (Geräte-Schicht): Woher kommt der Netzbezug und die Einspeisung der Anlage?

Kandidaten sind (1) jeder externe Zähler an einem USB-RS485-Adapter (heute CHINT DTSU666) und (2) die CT-Klemmen der Wechselrichter, die eine
eigene Netzmessung aufzeichnen (Hybrid und PRO, FC4 0x0082). Ein Kandidat gilt als "liefert Werte", wenn die letzten Aufzeichnungen frisch sind und
mindestens einmal ein Wert ungleich 0 W gemessen wurden. Das ist eine Abschätzung aus den Daten, keine Abfrage der Geräteeinstellung.
Die Auswahl steht in `anlage.json` unter "netzzaehler" ({"quelle": <Kennung>}). Sie wird bisher nur gespeichert und angezeigt; die Regelung läuft
weiter mit ihren festen Quellen (aktive Regelung frühestens 2027). Vorzeichen nach dem Geräteprofil: Einspeisung positiv, Bezug negativ.
Dieses Modul liest nur die Aufzeichnung und sendet nichts.
"""
import time

from emm.kern import speicherorte
from emm.kern import geraetedaten, treiberregister

FRISCH_S = 120
MESSSCHWELLE_W = 0
PROBEN = 200
def _profil(art):
    t = treiberregister.treiber_fuer(art)
    return t.profil_paar() if t else None


def _summe(werte):
    return round(sum(werte))


def _extern(daten, a):
    zeilen = geraetedaten.letzte_zeilen(daten, "zaehler", 4, 0x2000, 70, PROBEN)
    zt = treiberregister.netzzaehler()
    pr = zt.profil_paar() if zt else None
    if not zeilen or pr is None:
        return None
    mod, p = pr
    namen = ("netz_l1_w", "netz_l2_w", "netz_l3_w")
    return _bewerte(zeilen, lambda z: mod.dekodiere(p, 4, 0x2000, z["regs"], nur=namen), namen)


def _shelly(daten, ip):
    """Letzte Aufzeichnung eines Shelly-Zählers (`poll/zaehler_<Tag>.jsonl`, Zeilen mit `netz_w`, Bezug positiv; hier wie bei den anderen Kandidaten
    Einspeisung positiv). None, solange nichts aufgezeichnet wird (der Abfrager liest nur den gewählten Zähler)."""
    import datetime, json, os
    pfad = speicherorte.datei(daten, "zaehler", datetime.date.today().isoformat())
    try:
        with open(pfad, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 60000))
            zeilen = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    gemessen, aktuell = False, None
    for z in reversed(zeilen):
        if '"netz_w"' not in z:
            continue
        try:
            d = json.loads(z)
        except ValueError:
            continue
        if d.get("netz_w") is None:
            continue
        if aktuell is None:
            aktuell = {"l": [round(-x) for x in (d.get("l") or [])], "w": round(-d["netz_w"]), "alter_s": round(max(0.0, time.time() - d.get("ts", 0)))}
        if abs(d["netz_w"]) > MESSSCHWELLE_W:
            gemessen = True
    if aktuell is None:
        return None
    aktuell["liefert_werte"] = bool(gemessen and aktuell["alter_s"] <= FRISCH_S)
    return aktuell


def _ct(daten, art):
    muster = treiberregister.ct_muster(art)
    zeilen = geraetedaten.letzte_zeilen(daten, art, 4, 0x82, 6, PROBEN)
    pr = _profil(art)
    if not zeilen or pr is None:
        return None
    mod, p = pr
    namen = tuple(muster % i for i in (1, 2, 3))
    return _bewerte(zeilen, lambda z: mod.dekodiere(p, 4, 0x82, z["regs"], nur=namen), namen)


def _bewerte(zeilen, dekodiere, namen):
    """zeilen: neueste zuerst. Ergebnis: aktuelle Leistung je Phase und Summe, Alter, "liefert Werte"."""
    aktuell = None
    gemessen = False
    for i, z in enumerate(zeilen):
        m = dekodiere(z)
        if not m or any(n not in m for n in namen):
            continue
        werte = [m[n] for n in namen]
        if i == 0 or aktuell is None:
            aktuell = {"l": [round(w) for w in werte], "w": _summe(werte), "alter_s": round(max(0.0, time.time() - z.get("ts", 0)))}
        if any(abs(w) > MESSSCHWELLE_W for w in werte):
            gemessen = True
    if aktuell is None:
        return None
    aktuell["liefert_werte"] = bool(gemessen and aktuell["alter_s"] <= FRISCH_S)
    return aktuell


def kandidaten(daten, anlage_daten, adapter_liste):
    """Alle möglichen Netzzähler mit Kennung, Name und aktuellen Werten."""
    erg = []
    for a in adapter_liste:
        g = a.get("gerat")
        if g and g.get("art") == "zaehler":
            m = _extern(daten, a)
            erg.append({"id": "adapter:%s" % a["id"], "art": "extern", "nutzbar": True, "name": "%s (%s)" % (g.get("modell") or "Netzzähler", a["name"]), "messung": m,
                        "hinweis": "Zähler am Netzanschluss, keine Seriennummer lesbar (Erkennung über plausible Spannungen)."})
    gewaehlt_q = (anlage_daten.get("netzzaehler") or {}).get("quelle")
    for z in anlage_daten.get("shelly_zaehler", []):                    # Shelly-Zähler (HTTP), in der Anlage bekannt
        if not z.get("ip"):
            continue
        kennung = "shelly:%s" % z["ip"]
        m = _shelly(daten, z["ip"]) if gewaehlt_q == kennung else None      # gelesen wird nur der gewählte
        erg.append({"id": kennung, "art": "extern", "nutzbar": True, "name": "%s (Shelly, %s)" % (z.get("name") or "Netzzähler", z["ip"]), "messung": m,
                    "hinweis": None if m else "Wird erst aufgezeichnet, wenn er als Netzzähler gewählt ist."})
    for z in anlage_daten.get("modbus_zaehler", []):                    # Modbus-TCP-Zähler (EM24), in der Anlage bekannt
        if not z.get("ip"):
            continue
        kennung = "modbus:%s" % (z.get("seriennr") or z["ip"])
        m = _shelly(daten, z["ip"]) if gewaehlt_q == kennung else None      # gelesen wird nur der gewählte (gleiches Zeilenformat wie beim Shelly-Zähler)
        erg.append({"id": kennung, "art": "extern", "nutzbar": True, "name": "%s (Modbus TCP, %s)" % (z.get("name") or "Netzzähler", z["ip"]), "messung": m,
                    "hinweis": None if m else "Wird erst aufgezeichnet, wenn er als Netzzähler gewählt ist."})
    for w in anlage_daten.get("wechselrichter", []):
        if treiberregister.ct_muster(w.get("art")):
            m = _ct(daten, w["art"])
            if m is None:
                continue
            erg.append({"id": "wr:%s" % w["schluessel"], "art": "ct", "name": "CT-Klemmen von %s" % w["name"], "messung": m, "nutzbar": True,
                        "hinweis": None if m["liefert_werte"] else "Die Klemmen melden zurzeit nur Nullwerte oder sind nicht frisch; vermutlich nicht angeschlossen oder nicht eingestellt."})
    return erg


def gewaehlt(anlage_daten):
    return (anlage_daten.get("netzzaehler") or {}).get("quelle")
