"""Geräteprofil lesen und rohe Register in Messpunkte des einheitlichen Modells umrechnen (Entwurf `GERAETE_SCHICHT.md`; seit 2026-12-06 die Dekodierung des Zählers).

NUR Dekodierung: dieses Modul öffnet keine Schnittstelle, sendet nichts und kennt keinen Transport. Die Eingabe sind Registerlisten,
wie sie die Abfrager aufzeichnen (`{"fc", "addr", "regs"}`); ein Profil ohne Abschnitt `[schreiben]` ist schreibgesperrt.
"""
import struct
import tomllib

KODIERUNGEN = ("float32_abcd", "uint16", "int16", "int32_lw", "uint32_hw", "int32_hw", "uint8_lo", "uint8_hi")      # int32_lw: vorzeichenbehaftet, niederwertiges Register zuerst; *_hw: höherwertiges Register zuerst (Victron)
BREIT = ("float32_abcd", "int32_lw", "uint32_hw", "int32_hw")                                # 32-Bit-Kodierungen (zwei Register, `index` zählt in Doppelregistern)


class ProfilFehler(ValueError):
    pass


def lade_profil(pfad):
    with open(pfad, "rb") as f:
        p = tomllib.load(f)
    pruefe_profil(p)
    return p


def pruefe_profil(p):
    """Grundprüfung: nur lesende Funktionscodes, bekannte Kodierung, Index im Block, keine doppelten Messpunkte."""
    kopf = p.get("profil") or {}
    erlaubt = set(kopf.get("nur_fc", []))
    if not erlaubt or not erlaubt <= {3, 4}:
        raise ProfilFehler("nur_fc muss eine Teilmenge von [3, 4] sein (lesen)")
    if "schreiben" in p:
        raise ProfilFehler("Abschnitt [schreiben] ist in dieser Fassung des Dekodierers nicht vorgesehen")
    namen = set()
    for b in p.get("block", []):
        if b["fc"] not in erlaubt:
            raise ProfilFehler("Block %s: FC%s ist nicht erlaubt" % (b.get("name"), b["fc"]))
        if b["kodierung"] not in KODIERUNGEN:
            raise ProfilFehler("Block %s: unbekannte Kodierung %s" % (b["name"], b["kodierung"]))
        for fl in b.get("feld", []):
            kod = fl.get("kodierung_feld", b["kodierung"])
            if kod not in KODIERUNGEN:
                raise ProfilFehler("Feld %s: unbekannte Kodierung %s" % (fl["messpunkt"], kod))
            breite = 2 if kod in BREIT else 1
            if fl["index"] * breite + breite > b["anzahl"]:
                raise ProfilFehler("Block %s: Feld %s liegt hinter dem Blockende" % (b["name"], fl["messpunkt"]))
            if fl["messpunkt"] in namen:
                raise ProfilFehler("Messpunkt doppelt: %s" % fl["messpunkt"])
            namen.add(fl["messpunkt"])


def finde_block(p, fc, start):
    for b in p["block"]:
        if b["fc"] == fc and b["start"] == start:
            return b
    return None


def _rohwert(k, regs, index):
    if k == "float32_abcd":
        return struct.unpack(">f", struct.pack(">HH", regs[2 * index], regs[2 * index + 1]))[0]
    if k in ("uint32_hw", "int32_hw"):
        v = regs[2 * index] * 65536 + regs[2 * index + 1]
        return v - (1 << 32) if k == "int32_hw" and v >= 1 << 31 else v
    if k == "int32_lw":
        v = regs[2 * index + 1] * 65536 + regs[2 * index]
        return v - (1 << 32) if v >= 1 << 31 else v
    v = regs[index]
    if k == "uint8_lo":
        return v & 0xFF
    if k == "uint8_hi":
        return v >> 8
    return v - 65536 if (k == "int16" and v >= 32768) else v


def dekodiere(p, fc, start, regs, nur=None):
    """Registerliste eines Blocks -> {Messpunkt: Wert} oder None (unbekannter Block, falsche Länge, Fehllesung bei `alle_gueltig`).
    `nur`: Menge von Messpunkten, die allein dekodiert werden sollen (spart Zeit beim Durchlesen ganzer Tage)."""
    b = finde_block(p, fc, start)
    if b is None or not isinstance(regs, list) or len(regs) < b["anzahl"]:
        return None
    erg = {}
    ungueltig = False
    for fl in b.get("feld", []):
        if nur is not None and fl["messpunkt"] not in nur:
            continue
        v = _rohwert(fl.get("kodierung_feld", b["kodierung"]), regs, fl["index"])
        if v != v or v in (float("inf"), float("-inf")):
            ungueltig = True
            continue
        lo, hi = fl.get("gueltig_min"), fl.get("gueltig_max")
        if (lo is not None and v < lo) or (hi is not None and v > hi):
            ungueltig = True
        if "abbildung" in fl:                       # Tabelle Rohwert -> Wert (z. B. Maschinentyp -> Nennleistung); unbekannter Rohwert: kein Messpunkt
            t = fl["abbildung"].get(str(int(v)))
            if t is not None:
                erg[fl["messpunkt"]] = round(t * fl["faktor"], fl.get("runden", 3))
            continue
        w = v * fl["faktor"]
        if "begrenze_min" in fl:
            w = max(w, fl["begrenze_min"])
        if "begrenze_max" in fl:
            w = min(w, fl["begrenze_max"])
        erg[fl["messpunkt"]] = round(w, fl.get("runden", 3))
    if ungueltig and b.get("alle_gueltig"):
        return None
    return erg


def felder_status(p):
    """{Messpunkt: status} (bestätigt / plausibel / abgeleitet) für Anzeigen, die Unsicheres kennzeichnen sollen."""
    return {fl["messpunkt"]: fl.get("status", "unbekannt") for b in p["block"] for fl in b.get("feld", [])}
