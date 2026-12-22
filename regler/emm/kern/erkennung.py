"""Geräteerkennung, Entwurf und Offline-Test (Geräte-Schicht, Abschnitt 10 von `GERAETE_SCHICHT.md`).

Dieses Modul SENDET NICHTS und öffnet keine Schnittstelle. Es bewertet nur Registerlisten (Antworten, die irgendwoher kommen: Aufzeichnung oder später
ein vorsichtiger Abfrager, der nur FC3/FC4 benutzt). Die Erkennung steht im Profil, Abschnitt `[erkennung]`:

  [erkennung]
  vertrauen = "seriennummer" | "plausibel"        # wie belastbar der Fingerabdruck ist
  [[erkennung.sonde]]                              # ein kleiner Lese-Block, der dem Gerät gestellt wird (nur FC3/FC4)
  fc, start, anzahl, kodierung (uint16 | float32_abcd)
    [[erkennung.sonde.regel]]                      # alle Regeln einer Sonde müssen passen
    art = "text_beginnt_mit"  werte = ["10K"]      # Register als ASCII-Text (hohes Byte zuerst); endet beim ersten Nullbyte, Leerzeichen am Anfang werden ignoriert
    art = "bereich"           index, min, max      # Wert (nach `kodierung`) im Bereich
    art = "gleich"            index, wert

Ein Profil gilt als erkannt, wenn ALLE seine Sonden eine passende Antwort hatten. Passt genau ein Profil, ist das Gerät erkannt; passen zwei oder mehr
(oder keines), wird NICHT geraten (`mehrdeutig` bzw. `unbekannt`).
"""
import glob
import os
import struct
import tomllib

KODIERUNGEN = ("uint16", "float32_abcd")
ARTEN = ("text_beginnt_mit", "bereich", "gleich")


def _suchordner():
    from emm.kern import profilsuche
    return [o for o in profilsuche.SUCHE if o and os.path.isdir(o)]


def lade_profile(ordner=None):
    """{Name: Profil} aller lesenden Profile eines Ordners (ohne Angabe: der erste Profilordner des Reglers, in dem Profile mit [erkennung] liegen),
    die einen Abschnitt [erkennung] haben (`*.schreiben.toml` werden übersprungen)."""
    if ordner is None:
        for o in _suchordner():
            erg = lade_profile(o)
            if erg:
                return erg
        return {}
    erg = {}
    for pfad in sorted(glob.glob(os.path.join(ordner, "*.toml"))):
        if pfad.endswith(".schreiben.toml"):
            continue
        with open(pfad, "rb") as f:
            p = tomllib.load(f)
        if p.get("profil", {}).get("protokoll") != "modbus-rtu":
            continue                                    # andere Protokolle (zum Beispiel Shelly) haben ihre eigene Erkennung (`shellyprofil.py`)
        if "erkennung" in p:
            pruefe(p)
            erg[p["profil"]["name"]] = p
    return erg


def pruefe(p):
    """Wirft ValueError, wenn die Erkennungsangaben unzulässig sind (nur lesende Funktionscodes, bekannte Regelarten)."""
    e = p.get("erkennung") or {}
    if e.get("vertrauen") not in ("seriennummer", "plausibel"):
        raise ValueError("vertrauen muss seriennummer oder plausibel sein")
    sonden = e.get("sonde")
    if not isinstance(sonden, list) or not sonden:
        raise ValueError("keine Sonde")
    for s in sonden:
        if s.get("fc") not in (3, 4):
            raise ValueError("Sonde: nur FC3 und FC4 sind zulässig (lesen)")
        if not (isinstance(s.get("start"), int) and 0 <= s["start"] <= 0xFFFF and isinstance(s.get("anzahl"), int) and 1 <= s["anzahl"] <= 20):
            raise ValueError("Sonde: Start oder Anzahl ungültig (höchstens 20 Register)")
        if s.get("kodierung") not in KODIERUNGEN:
            raise ValueError("Sonde: Kodierung unbekannt")
        regeln = s.get("regel")
        if not isinstance(regeln, list) or not regeln:
            raise ValueError("Sonde ohne Regeln")
        breite = 2 if s["kodierung"] == "float32_abcd" else 1
        for r in regeln:
            if r.get("art") not in ARTEN:
                raise ValueError("Regelart unbekannt: %r" % (r.get("art"),))
            if r["art"] == "text_beginnt_mit":
                if not (isinstance(r.get("werte"), list) and r["werte"] and all(isinstance(w, str) and w for w in r["werte"])):
                    raise ValueError("text_beginnt_mit ohne Werte")
            else:
                if not (isinstance(r.get("index"), int) and 0 <= r["index"] and (r["index"] + 1) * breite <= s["anzahl"]):
                    raise ValueError("Regel: Index liegt außerhalb der Sonde")
                if r["art"] == "bereich" and not (isinstance(r.get("min"), (int, float)) and isinstance(r.get("max"), (int, float)) and r["min"] <= r["max"]):
                    raise ValueError("Regel: Bereich ungültig")
                if r["art"] == "gleich" and "wert" not in r:
                    raise ValueError("Regel: wert fehlt")


def sonden_aller_profile(profile):
    """Alle verschiedenen Sonden (fc, start, anzahl) über alle Profile; so viele Fragen müsste ein Suchlauf je Port und Adresse stellen."""
    return sorted({(s["fc"], s["start"], s["anzahl"]) for p in profile.values() for s in p["erkennung"]["sonde"]})


def _text(regs):
    """Die Register als Text, hohes Byte zuerst; endet beim ersten Nullbyte. Nullbytes mitten im Wert werden NICHT übersprungen (sonst passen
    zufällige Zahlenfolgen auf eine Kennung), die Kennung muss gleich am Anfang stehen (Leerzeichen davor sind erlaubt)."""
    b = bytes(c for x in regs for c in (x >> 8, x & 255))
    b = b.split(b"\x00", 1)[0]
    return b.decode("latin-1").lstrip(" ")


def _wert(kodierung, regs, index):
    if kodierung == "float32_abcd":
        return struct.unpack(">f", struct.pack(">HH", regs[2 * index], regs[2 * index + 1]))[0]
    return regs[index]


def regel_passt(s, r, regs):
    if r["art"] == "text_beginnt_mit":
        t = _text(regs)
        return any(t.startswith(w) for w in r["werte"])
    v = _wert(s["kodierung"], regs, r["index"])
    if v != v:
        return False
    return r["min"] <= v <= r["max"] if r["art"] == "bereich" else v == r["wert"]


def sonde_passt(s, regs):
    """Passt eine Antwort (Registerliste) zu den Regeln einer Sonde? Falsche Länge oder fremde Werte: nein."""
    if not isinstance(regs, list) or len(regs) != s["anzahl"] or not all(isinstance(x, int) and 0 <= x <= 0xFFFF for x in regs):
        return False
    return all(regel_passt(s, r, regs) for r in s["regel"])


def erkenne(profile, antwort):
    """`antwort(fc, start, anzahl)` liefert die Registerliste des Geräts oder None (keine Antwort, Ausnahme). Gibt (Status, [Namen]) zurück:
    "erkannt" (genau ein Profil), "mehrdeutig" (mehrere), "unbekannt" (keines)."""
    treffer = []
    for name, p in profile.items():
        if all(sonde_passt(s, antwort(s["fc"], s["start"], s["anzahl"])) for s in p["erkennung"]["sonde"]):
            treffer.append(name)
    return ("erkannt" if len(treffer) == 1 else "mehrdeutig" if treffer else "unbekannt"), treffer
