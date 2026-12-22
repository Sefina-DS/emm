"""Gerätedaten aus der RS485-Aufzeichnung: Modell, Hersteller und Nennleistung (Geräte-Schicht).

Die Abfrager lesen die Kennung (FC3, 21 Register: Seriennummer, Hersteller, Modul) und die Nennleistung mit (Geräteprofil des Herstellers).
Dieses Modul liest nur die Aufzeichnung und dekodiert über das Profil; es sendet nichts. Die Seriennummer wird NICHT ausgewertet oder ausgegeben.
Ohne Profil oder ohne Aufzeichnung gibt es `None`, die Konfiguration bleibt dann maßgeblich.
"""
import datetime
import gzip
import json
import os

from emm.kern import treiberregister

LESE_BYTES = 800_000          # Ende der Tagesdatei; reicht für über 100 Abfragerunden


def _profil(art):
    t = treiberregister.treiber_fuer(art)
    return t.profil_paar() if t else None


def text(regs):
    b = bytes(c for x in regs for c in (x >> 8, x & 255)).split(b"\x00", 1)[0]
    return b.decode("latin-1").strip()


def nennleistung_aus_regs(art, fc, start, regs):
    """Nennleistung in Watt aus dem Registerblock des Geräts (Profil) oder None."""
    pr = _profil(art)
    if pr is None:
        return None
    mod, p = pr
    m = mod.dekodiere(p, fc, start, regs, nur=("nennleistung_w",))
    return None if not m or "nennleistung_w" not in m else int(round(m["nennleistung_w"]))


def _zeilen_ende(pfad):
    """Letzte Zeilen einer Tagesdatei (auch .gz)."""
    if pfad.endswith(".gz"):
        with gzip.open(pfad, "rt", encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()[-4000:]
    groesse = os.path.getsize(pfad)
    with open(pfad, "rb") as f:
        f.seek(max(0, groesse - LESE_BYTES))
        zeilen = f.read().decode("utf-8", errors="replace").splitlines()
    return zeilen[1:] if groesse > LESE_BYTES else zeilen          # die erste Zeile ist nur angeschnitten, wenn mitten in der Datei begonnen wurde


def _zeilen_alle(pfad):
    """Alle Zeilen einer Tagesdatei (auch .gz)."""
    op = gzip.open if pfad.endswith(".gz") else open
    with op(pfad, "rt", encoding="utf-8", errors="replace") as f:
        return f.read().splitlines()


def aus_aufzeichnung(daten, art, jetzt=None, mit_serie=False, tief=False):
    """{"modell", "hersteller", "nennleistung_w", "t"} (beim Hybrid auch "akku_vorhanden", "soc") nach der letzten Aufzeichnung des Geräts oder None.
    Die Seriennummer wird nur mit `mit_serie=True` mitgegeben (nur für das Übernehmen in die Anlage).
    Mit `tief=True` wird die Nennleistung, falls sie im letzten Stück der Datei nicht lesbar ist, im ganzen Tag gesucht (zuletzt gültiger Wert). Das
    MIC meldet seinen Maschinentyp nur tagsüber (0x0103 = 5 kW), nachts steht dort 0x0F00; für den Tagesbericht reicht sonst der letzte Wert nicht."""
    pr = _profil(art)
    if pr is None:
        return None
    jetzt = jetzt or datetime.datetime.now()
    kennung_ort = treiberregister.treiber_fuer(art).kennung_block()
    if kennung_ort is None:
        return None
    kfc, kstart = kennung_ort
    for tage_zurueck in (0, 1):
        tag = (jetzt - datetime.timedelta(days=tage_zurueck)).strftime("%Y-%m-%d")
        for endung in ("", ".gz"):
            pfad = os.path.join(daten, "poll", "%s_%s.jsonl%s" % (art, tag, endung))
            if not os.path.exists(pfad):
                continue
            kennung = leistung = None
            for zeile in reversed(_zeilen_ende(pfad)):
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                if not isinstance(z.get("regs"), list) or z.get("fc") != 3:
                    continue
                if kennung is None and z.get("addr") == kstart and len(z["regs"]) == 21:
                    kennung = z
                elif leistung is None and z.get("addr") in (0x00BA, 0x034E) and len(z["regs"]) == 1:
                    leistung = z
                if kennung and leistung:
                    break
            if kennung or leistung:
                erg = {"modell": None, "hersteller": None, "nennleistung_w": None, "t": (leistung or kennung).get("t")}
                if kennung:
                    erg["hersteller"] = text(kennung["regs"][7:14]) or None
                    erg["modell"] = text(kennung["regs"][14:21]) or None
                    if mit_serie:
                        erg["seriennr"] = text(kennung["regs"][0:7]) or None
                if leistung:
                    erg["nennleistung_w"] = nennleistung_aus_regs(art, 3, leistung["addr"], leistung["regs"])
                    if erg["nennleistung_w"] is None and tief:
                        marke = '"addr": %d,' % leistung["addr"]
                        for zeile in reversed(_zeilen_alle(pfad)):
                            if marke not in zeile:
                                continue
                            try:
                                z = json.loads(zeile)
                            except ValueError:
                                continue
                            if z.get("fc") == 3 and isinstance(z.get("regs"), list) and len(z["regs"]) == 1:
                                w = nennleistung_aus_regs(art, 3, z["addr"], z["regs"])
                                if w is not None:
                                    erg["nennleistung_w"] = w
                                    break
                if art == "hybrid":
                    akku = letzte_regs(daten, art, 4, 0x14, 9, jetzt=jetzt)
                    if akku:
                        erg["akku_vorhanden"] = bool(akku[3] == 1 and akku[0] > 0 and akku[8] > 0)
                        erg["soc"] = akku[8]
                return erg
    return None


def letzte_zeilen(daten, art, fc, start, anzahl, n=1, jetzt=None):
    """Die letzten n aufgezeichneten Zeilen eines Blocks (neueste zuerst; Dicts mit "t", "ts", "regs")."""
    jetzt = jetzt or datetime.datetime.now()
    erg = []
    for tage_zurueck in (0, 1):
        tag = (jetzt - datetime.timedelta(days=tage_zurueck)).strftime("%Y-%m-%d")
        for endung in ("", ".gz"):
            pfad = os.path.join(daten, "poll", "%s_%s.jsonl%s" % (art, tag, endung))
            if not os.path.exists(pfad):
                continue
            marke = '"addr": %d,' % start                       # grobe Vorauswahl, spart das Zerlegen fast aller Zeilen
            for zeile in reversed(_zeilen_ende(pfad)):
                if marke not in zeile:
                    continue
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                if z.get("fc") == fc and z.get("addr") == start and isinstance(z.get("regs"), list) and len(z["regs"]) == anzahl:
                    erg.append(z)
                    if len(erg) >= n:
                        return erg
        if erg:
            break
    return erg


def letzte_regs(daten, art, fc, start, anzahl, jetzt=None):
    """Die letzte aufgezeichnete Registerliste eines Blocks (oder None)."""
    z = letzte_zeilen(daten, art, fc, start, anzahl, 1, jetzt)
    return z[0]["regs"] if z else None
