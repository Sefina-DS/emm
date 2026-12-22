"""Schreibtelegramme (FC16) aus der Schreib-Whitelist des Geräteprofils bauen (Geräte-Schicht, Schritt 4).

Die Beschreibung steht in `<profil>.schreiben.toml`, Abschnitt `[[schreiben.telegramm]]`. Dieses Modul sendet NICHTS; es erzeugt nur die Bytes.
Ein Telegramm besteht aus Funktionscode 16 (nichts anderes ist zulässig), Startregister, einer Registervorlage und den erlaubten Wertebereichen:
  vorlage        Liste je Register: eine Zahl (fest) oder eine Platzhalter-Zeichenkette
                 "an"        1, wenn das Telegramm einschaltet, sonst 0
                 "wert_lw"   niederwertiges, "wert_hw" höherwertiges Wort des 32-Bit-Zielwerts (Zweierkomplement)
  wert_faktor    Zielwert = Eingabe mal Faktor, gerundet (Vorgabe 1: die Eingabe wird unverändert genommen)
  bereiche       [[min, max], ...]: erlaubte Eingaben (bei Telegrammen mit "an" nur geprüft, wenn eingeschaltet wird)
Eingabe außerhalb der Bereiche: `ValueError`, es wird kein Telegramm erzeugt. Fehlt die Beschreibung oder ist sie fehlerhaft, gilt der feste Weg in `hersteller/solax/telegramme.py`.
"""
import struct
import sys

from emm.kern import schreiblimit

PLATZHALTER = ("an", "wert_lw", "wert_hw")


def crc16(daten):
    crc = 0xFFFF
    for b in daten:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def pruefe(t):
    """Wirft ValueError bei einer unzulässigen Telegrammbeschreibung."""
    if t.get("fc") != 16:
        raise ValueError("nur FC16 ist zulässig")
    if not isinstance(t.get("start"), int) or not 0 <= t["start"] <= 0xFFFF:
        raise ValueError("Startregister fehlt")
    v = t.get("vorlage")
    if not isinstance(v, list) or not 1 <= len(v) <= 32:
        raise ValueError("Vorlage fehlt")
    for x in v:
        if isinstance(x, bool) or not (isinstance(x, int) and 0 <= x <= 0xFFFF or x in PLATZHALTER):
            raise ValueError("ungültiger Eintrag in der Vorlage: %r" % (x,))
    if "wert_lw" not in v and "wert_hw" not in v:
        raise ValueError("Vorlage ohne Zielwert")
    b = t.get("bereiche")
    if not isinstance(b, list) or not b or any(not (isinstance(r, list) and len(r) == 2 and r[0] <= r[1]) for r in b):
        raise ValueError("Bereiche fehlen")
    f = t.get("wert_faktor", 1)
    if isinstance(f, bool) or not isinstance(f, (int, float)) or f <= 0:
        raise ValueError("wert_faktor ungültig")
    if not isinstance(t.get("name"), str):
        raise ValueError("Name fehlt")


def telegramm_beschreibung(geraet, name):
    """Die geprüfte Beschreibung `name` des Geräts aus dem Profil oder None (dann gilt der feste Weg)."""
    ab = schreiblimit.schreibabschnitt(geraet)
    if ab is None:
        return None
    for t in ab.get("telegramm", []):
        if t.get("name") == name:
            try:
                pruefe(t)
            except ValueError as ex:
                print("Schreibtelegramm %s/%s unbrauchbar (%s), fester Weg" % (geraet, name, ex), file=sys.stderr)
                return None
            return t
    return None


def baue(t, adresse, wert, an=True):
    """Das Telegramm (mit CRC) für die Beschreibung `t`. Bei `an=False` gehen Zielwert und Schalter auf 0."""
    hat_an = "an" in t["vorlage"]
    if an or not hat_an:
        if not any(lo <= wert <= hi for lo, hi in t["bereiche"]):
            raise ValueError("%s: Wert %r nicht erlaubt (%s)" % (t["name"], wert, ", ".join("%s bis %s" % (lo, hi) for lo, hi in t["bereiche"])))
        f = t.get("wert_faktor", 1)
        z = (wert if f == 1 else int(round(float(wert) * f))) & 0xFFFFFFFF
    else:
        z = 0
    regs = []
    for x in t["vorlage"]:
        regs.append(({"an": 1 if an else 0, "wert_lw": z & 0xFFFF, "wert_hw": z >> 16})[x] if isinstance(x, str) else x)
    nutz = struct.pack(">BBHHB", adresse, 0x10, t["start"], len(regs), 2 * len(regs)) + b"".join(struct.pack(">H", r) for r in regs)
    return nutz + crc16(nutz).to_bytes(2, "little")
