"""Wiedergabe der Aufzeichnungen: spielt die Aufzeichnungen des Pi durch den Regler, die Befehle gehen NIRGENDWOHIN.

Quellen (Dateien des Pi, nur Lesen):
  poll/hybrid_<Tag>.jsonl[.gz]            Abfrager Hybrid (alle 10 s): AC, Batterie, SOC, Fehler, Netzmessung
  capture/<port>_<Tag>_<Stunde>.jsonl[.gz] passive Mitschnitte (mic, port3 = PRO, zaehler, port1): Antworten der Geräte, Schreibtelegramme des DataHub,
                                          Leistung des MIC aus den Abfragen des DataHub (0x040E)
  poll/*fernsteuerung*, poll/mic_regeln*   Protokolle der eigenen Werkzeuge (Befehle des Pi)
Unsaubere Zeiträume (Eingriffe des DataHub, Versuche des Pi, Hybrid nicht normal, Ereignisliste von Hand) werden markiert und nicht als
natürliches Verhalten gewertet (Hinweis des Nutzers, Entwurf 10.8).
"""
import bisect
import collections
import datetime
import glob
import gzip
import json
import os
import struct

from emm.kern import speicherorte
from emm.kern import konfig as konfig_modul
from emm.kern import treiberregister
from emm.kern.treiber_schnittstelle import ROLLE_WECHSELRICHTER, zeile_zeit
from emm.kern.geraete import Geraet, Messung, Rolle
from emm.kern.regler import Regler
from emm.kern.rollen import Zustand

RAND_S = 90
SCHREIB_REGISTER = (0x007C, 0x1800, 0x1807)


def _oeffnen(pfad, tail=None):
    """Öffnet die Datei; mit `tail` (Bytes) nur das Ende (erste, angeschnittene Zeile entfällt)."""
    if pfad.endswith(".gz"):
        return gzip.open(pfad, "rt")
    f = open(pfad)
    if tail:
        try:
            groesse = os.path.getsize(pfad)
            if groesse > tail:
                f.seek(groesse - tail)
                f.readline()
        except (OSError, ValueError):
            pass
    return f


def _s16(x):
    return x - 65536 if x >= 32768 else x


def _s32(lo, hi):
    v = hi * 65536 + lo
    return v - (1 << 32) if v >= 1 << 31 else v


def _epoch(text):
    return datetime.datetime.fromisoformat(text).timestamp()


# ---------- Laden ----------

class Verlaeufe:
    """Alles, was zu einem Tag geladen wurde."""

    def __init__(self):
        self.hybrid_letzte = None      # Zeit der letzten erfolgreich gelesenen Hybrid-Zeile (auch aus der noch offenen Runde)
        self.hybrid = []                                   # [(t, Messung)] sortiert
        self.antworten = collections.defaultdict(list)     # label -> sortierte Zeiten der Antworten
        self.mic_ac = []                                   # [(t, W)]
        self.datahub_schreiben = collections.defaultdict(list)   # label -> Zeiten der Schreibtelegramme
        self.pi_befehle = collections.defaultdict(list)    # werkzeug -> Zeiten
        self.hybrid_unnormal = []                          # [(t_von, t_bis)]
        self.zaehler = []                                  # [(t, W)] Netzleistung vom Zähler, Einspeisung positiv
        self.shelly_ac = []                                # [(t, W)] Erzeugung aller Shelly-Erzeuger (Vorzeichen der Einstellung angewandt)
        self.erzeuger_je_name = {}                         # {Name: [(t, W)]} dasselbe je einzelnem gemessenem Erzeuger (für die Karten je Gerät)
        self.akku_gx = {}                                  # {Name: [(t, W, SOC)]} Akkus hinter einem Gateway (Laden positiv), aus `poll/akku_<Tag>.jsonl`
        self.pro_ct = []                                   # [(t, W)] Netzleistung aus den CT-Klemmen des PRO (nur geladen, wenn als Netzzähler gewählt)
        self.dongle_ac = collections.defaultdict(list)     # 'pro'/'mic' -> [(t, W)] aus der Dongle-Abfrage (alle 30 s), nur noch zum Vergleich
        self.rs485_ac = collections.defaultdict(list)      # 'pro'/'mic' -> [(t, W)] AC-Leistung aus dem RS485-Abfrager (ab der Umstellung)
        self.ac = collections.defaultdict(list)            # 'pro'/'mic' -> [(t, W)] was Anzeige und Auswertung nutzen: Dongle VOR der Umstellung, danach RS485


def lade_capture(basis, tag, v, ab=None, tail=None):
    ymd = tag.replace("-", "")
    for pfad in sorted(glob.glob(os.path.join(basis, "capture", "*_%s_*.jsonl*" % ymd))):
        if ab is not None and os.path.getmtime(pfad) < ab - 60:
            continue                                   # Datei ist älter als das gewünschte Fenster
        _capture_datei(pfad, v, ab, tail)
    _poller_antworten(basis, tag, v, ab, tail)
    for l in v.antworten.values():
        l.sort()
    v.mic_ac.sort()


def _zaehler_aus_poller(zeilen, letzt=-1e18, ab=None):
    """Netzleistung vom Zähler aus Zeilen des Abfragers (`poll/zaehler_<Tag>.jsonl`, Block FC4 0x2000 mit 70 Registern).
    Gleiche Auswertung wie beim Mitschnitt: Gleitkommawert Nr. 9 = Gesamtwirkleistung in 0,1 W, Einspeisung negativ; höchstens alle 2 s ein Wert.
    Gibt ([(t, W)], Zeit des letzten übernommenen Werts) zurück, Einspeisung positiv."""
    out = []
    for zeile in zeilen:
        allgemein = '"netz_w"' in zeile                           # Zähler ohne Register (zum Beispiel Shelly, HTTP): Zeile mit `netz_w`, Bezug positiv
        if not allgemein and ('"addr": 8192' not in zeile or '"regs"' not in zeile):
            continue
        try:
            z = json.loads(zeile)
            t = float(z["ts"]) if "ts" in z else _epoch(z["t"])
            if t - letzt < 2.0 or (ab is not None and t < ab):
                continue
            if allgemein:
                if z.get("netz_w") is None:
                    continue
                out.append((t, -float(z["netz_w"])))              # intern: Einspeisung positiv
                letzt = t
                continue
            regs = z["regs"]
            if len(regs) < 20:
                continue
            pges = struct.unpack(">f", struct.pack(">HH", regs[18], regs[19]))[0]
        except (ValueError, KeyError, TypeError, struct.error):
            continue
        out.append((t, -pges / 10.0))
        letzt = t
    return out, letzt


def _poller_antworten(basis, tag, v, ab=None, tail=None):
    """Seit der DataHub PRO und MIC nicht mehr abfragt, melden die nur lesenden Abfrager (poll/pro_<Tag>, poll/mic_<Tag>) die Erreichbarkeit.
    Jede erfolgreich gelesene Antwort zählt wie ein Mitschnitt-Eintrag (Schlüssel `port3` = PRO, `mic` = MIC)."""
    for name, label in (("pro", "port3"), ("mic", "mic")):
        for pfad in speicherorte.dateien(basis, name, tag):
            with _oeffnen(pfad, tail) as f:
                for zeile in f:
                    if '"regs"' not in zeile:
                        continue
                    try:
                        t = _epoch(json.loads(zeile)["t"])
                    except (ValueError, KeyError):
                        continue
                    if ab is None or t >= ab:
                        v.antworten[label].append(t)
    # Netzzähler: seit der DataHub ihn nicht mehr abfragt, kommt er aus dem Abfrager (der Mitschnitt davor bleibt gültig)
    for pfad in speicherorte.dateien(basis, "zaehler", tag):
        with _oeffnen(pfad, tail) as f:
            liste, _ = _zaehler_aus_poller(f, ab=ab)
        v.zaehler.extend(liste)


def _capture_datei(pfad, v, ab=None, tail=None):
    """Liest eine Mitschnittdatei (Zustand wie Anfrage/Antwort gilt je Datei) und trägt die Werte in `v` ein."""
    label = os.path.basename(pfad).split("_")[0]
    mic_anfrage = False
    zaehler_anfrage = False
    letzter_z = -1e18
    with _oeffnen(pfad, tail) as f:
        for zeile in f:
            if '"type":"frame"' not in zeile and '"type": "frame"' not in zeile:
                continue
            try:
                t = float(zeile[5:zeile.index(",")])
            except ValueError:
                continue
            if ab is not None and t < ab:
                continue
            i = zeile.find('"hex":"')
            if i < 0:
                continue
            h = zeile[i + 7:zeile.index('"', i + 7)]
            if '"dir":"resp"' in zeile:
                v.antworten[label].append(t)
                if mic_anfrage and label == "mic" and len(h) == 14 and h[:6] == "010402":
                    v.mic_ac.append((t, int(h[6:10], 16)))
                mic_anfrage = False
                if zaehler_anfrage and label == "zaehler" and h.startswith("01048c") and len(h) >= 6 + 4 * 20 and t - letzter_z >= 2.0:
                    try:
                        pges = struct.unpack(">f", bytes.fromhex(h[6 + 72:6 + 80]))[0]
                    except (ValueError, struct.error):
                        pges = None
                    if pges is not None:
                        v.zaehler.append((t, -pges / 10.0))     # Zähler: negativ = Einspeisung, Einheit 0,1 W
                        letzter_z = t
                zaehler_anfrage = False
                continue
            zaehler_anfrage = label == "zaehler" and h.startswith("010420000046")
            mic_anfrage = label == "mic" and h.startswith("0104040e0001")
            if len(h) >= 12 and h[2:4] in ("06", "10") and int(h[4:8], 16) in SCHREIB_REGISTER:
                v.datahub_schreiben[label].append(t)


def _akku_felder(b1):
    """Spannung, Strom, Temperatur und BMS-Zustand aus dem Akkublock 0x0014 (rohe Register): Index 0 = 0,1 V, 1 = 0,1 A mit Vorzeichen, 3 = BMS, 4 = °C."""
    return {"akku_v": b1[0] / 10.0, "akku_a": _s16(b1[1]) / 10.0, "akku_temp_c": float(_s16(b1[4])), "bms_ok": b1[3] == 1}


def _probe_zu_messung_fest(p, nenn):
    """Die feste Dekodierung (Rückfall, wenn das Geräteprofil fehlt oder ein Block nicht passt)."""
    b = p["bloecke"]
    if (4, 0) not in b or (4, 0x14) not in b or (4, 0x40) not in b or p["fehler"] > 6:
        return Messung(zeit=p["t"], erreichbar=False)
    b0, b1, b2 = b[(4, 0)], b[(4, 0x14)], b[(4, 0x40)]
    spannungen = b.get((4, 0xC9), [0, 0, 0, 0])[:4]
    netz1 = b.get((4, 0x82))
    netz = any(x > 0 for x in spannungen)
    netz_w = float(sum(_s32(netz1[i], netz1[i + 1]) for i in (0, 2, 4))) if (netz and netz1) else None
    return Messung(zeit=p["t"], erreichbar=True, runmode=b0[9], fehler=any(b2[:6]), akku_vorhanden=(b1[3] == 1 and b1[0] > 0 and b1[8] > 0),
                   soc=float(b1[8]), bat_w=float(_s16(b1[2])), netzmessung_vorhanden=netz, netz_w=netz_w, ac_w=float(_s16(b0[2])),
                   pv_w=float(b0[10] + b0[11]), nennleistung_w=nenn, **_akku_felder(b1))


def _probe_zu_messung(p, nenn):
    """Wandelt eine vollständige Abfragerunde des Hybrid (`{"t", "bloecke", "fehler"}`) in eine Messung.
    Die Bedeutung der Register steht im Geräteprofil `solax-x3-hybrid-g4.toml`; fehlt es oder passt ein Block nicht, gilt die feste Dekodierung."""
    ht = treiberregister.treiber_fuer("hybrid")
    pr = ht.profil_paar() if ht else None
    b = p["bloecke"]
    if pr is None or (4, 0) not in b or (4, 0x14) not in b or (4, 0x40) not in b or p["fehler"] > 6:
        return _probe_zu_messung_fest(p, nenn)
    mod, prof = pr
    m0 = mod.dekodiere(prof, 4, 0, b[(4, 0)])
    m1 = mod.dekodiere(prof, 4, 0x14, b[(4, 0x14)])
    m2 = mod.dekodiere(prof, 4, 0x40, b[(4, 0x40)])
    m9 = mod.dekodiere(prof, 4, 0xC9, b[(4, 0xC9)]) if (4, 0xC9) in b else {}
    m82 = mod.dekodiere(prof, 4, 0x82, b[(4, 0x82)]) if (4, 0x82) in b else None
    if m0 is None or m1 is None or m2 is None or m9 is None:
        return _probe_zu_messung_fest(p, nenn)
    netz = any(m9.get("hybrid_netz_u_roh_%d" % i, 0) > 0 for i in range(4))
    netz_w = None
    if netz and m82:
        netz_w = float(sum(m82["hybrid_netz_l%d_w" % i] for i in (1, 2, 3)))
    return Messung(zeit=p["t"], erreichbar=True, runmode=int(m0["hybrid_runmode"]), fehler=any(m2["hybrid_fehler_%d" % i] for i in range(6)),
                   akku_vorhanden=(m1["hybrid_bms_roh"] == 1 and m1["hybrid_akku_v_roh"] > 0 and m1["hybrid_soc"] > 0),
                   soc=float(m1["hybrid_soc"]), bat_w=float(m1["hybrid_bat_w"]), netzmessung_vorhanden=netz, netz_w=netz_w,
                   ac_w=float(m0["hybrid_ac_w"]), pv_w=float(m0["hybrid_pv1_w"] + m0["hybrid_pv2_w"]), nennleistung_w=nenn, **_akku_felder(b[(4, 0x14)]))


UEBERNEHMEN_S = 330.0       # so lange gilt ein zuvor gelesener Block weiter (seltene Blöcke kommen über den Netzwerkstick nur alle paar Minuten)


def _probe_zeile(aktuell, z, fertig):
    """Ordnet eine Protokollzeile des Hybrid der laufenden Abfragerunde zu. Beginnt eine neue Runde, wird die alte an `fertig` gegeben.
    Gibt die (neue oder laufende) Runde zurück. Der Block 0 (Leistung) kommt alle paar Sekunden und damit öfter als eine ganze Runde: Die neue Runde
    übernimmt deshalb die übrigen Blöcke der vorigen, solange sie jünger als `UEBERNEHMEN_S` sind (über den Netzwerkstick dauert eine Runde weit länger)."""
    if z.get("fc") == 4 and z.get("addr") == 0 and z.get("n") == 12:
        vorige = aktuell
        aktuell = {"t": _epoch(z["t"]), "bloecke": {}, "zeiten": {}, "fehler": 0}
        if vorige:
            fertig(vorige)
            for k, ts in vorige.get("zeiten", {}).items():
                if k != (4, 0) and aktuell["t"] - ts <= UEBERNEHMEN_S:
                    aktuell["bloecke"][k], aktuell["zeiten"][k] = vorige["bloecke"][k], ts
    if aktuell is None:
        return None
    if "regs" in z:
        k = (z["fc"], z["addr"])
        aktuell["bloecke"][k] = z["regs"]
        aktuell.setdefault("zeiten", {})[k] = _epoch(z["t"]) if "t" in z else aktuell["t"]
    else:
        aktuell["fehler"] += 1
    return aktuell


def _runde_fertig_lesbar(p):
    """Die letzte Runde am Dateiende ist oft noch in Arbeit (der Abfrager schreibt Block für Block). Fehlen ihr noch die Hauptblöcke,
    würde sie als „nicht erreichbar“ mit SOC und Leistungen 0 gelten und „jetzt“ verfälschen (Befund 2026-12-12: etwa 4,5 % der Abfragen).
    Sie zählt erst, wenn die Hauptblöcke da sind oder so viele Fehler, dass sie wirklich als ausgefallen gilt."""
    b = p["bloecke"]
    return ((4, 0) in b and (4, 0x14) in b and (4, 0x40) in b) or p["fehler"] > 6


def lade_hybrid(basis, tag, v, konfig=None, tail=None):
    cfg = konfig or konfig_modul.standard_konfig()
    nenn = float(cfg.geraet("hybrid").nennleistung_w)
    pfade = speicherorte.dateien(basis, "hybrid", tag)
    aktuell = None

    def fertig(p):
        v.hybrid.append((p["t"], _probe_zu_messung(p, nenn)))      # sofort umwandeln: die Rohregister werden nicht gesammelt

    for pfad in pfade:
        with _oeffnen(pfad, tail) as f:
            for zeile in f:
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                aktuell = _probe_zeile(aktuell, z, fertig)
                if "regs" in z:
                    try:
                        v.hybrid_letzte = max(v.hybrid_letzte or 0.0, z.get("ts") or _epoch(z["t"]))
                    except (KeyError, ValueError):
                        pass
    if aktuell and _runde_fertig_lesbar(aktuell):
        fertig(aktuell)
    v.hybrid.sort(key=lambda x: x[0])
    # Lücken in der Aufzeichnung (Abfrager war gestoppt, z. B. bei eigenen Schreibtests) sind unsauber
    for (t1, _), (t2, _) in zip(v.hybrid, v.hybrid[1:]):
        if t2 - t1 > 30:
            v.hybrid_unnormal.append((t1 + 10, t2 - 10 if t2 - 10 > t1 + 10 else t2))
    # Hybrid nicht normal (zum Markieren)
    cur = None
    for t, m in v.hybrid:
        schlecht = (not m.erreichbar) or m.runmode not in (2,) or m.fehler
        if schlecht:
            if cur and t - cur[1] <= RAND_S:
                cur[1] = t
            else:
                if cur:
                    v.hybrid_unnormal.append(tuple(cur))
                cur = [t, t]
    if cur:
        v.hybrid_unnormal.append(tuple(cur))


def lade_pi_befehle(basis, tag, v):
    for pfad in speicherorte.dateien(basis, "*fernsteuerung", tag) + speicherorte.dateien(basis, "mic_regeln", tag):
        name = os.path.basename(pfad).split("_")[0]
        with _oeffnen(pfad) as f:
            for zeile in f:
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                if "p" in z or "prozent" in z:
                    v.pi_befehle[name].append(_epoch(z["t"]))


def lade_dongle_ac(basis, tag, v, tail=None):
    for pfad in speicherorte.dateien(basis, "dongle_ac", tag):
        with _oeffnen(pfad, tail) as f:
            for zeile in f:
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                if z.get("ok") and "ac_w" in z:
                    v.dongle_ac[z["dev"]].append((_epoch(z["t"]), float(max(0, z["ac_w"]))))
    for l in v.dongle_ac.values():
        l.sort()


ANTWORT_LABEL = {"pro": "port3"}      # Name der Antwortzeiten im Mitschnitt, wenn er vom Gerätenamen abweicht


def ac_arten(basis):
    """Bauarten der Anlage, deren AC-Leistung aus den Abfragedateien gelesen werden kann (der Treiber nennt einen Block mit AC-Leistung), ohne den Hybrid (eigene Messung)
    und ohne Shelly (eigener Leser). Ist die Anlage leer oder nicht lesbar, gilt die Ausstattung der Referenzanlage (PRO, MIC). Eine neue Bauart kommt hinzu,
    sobald ihr Treiber im Register einen solchen Block nennt."""
    from emm.kern import anlage, modell
    try:
        anl = anlage.lade(basis)
    except Exception:
        anl = None
    return [a for a in modell.arten_der_anlage(anl) if _ac_start(a) is not None]


def _ac_start(art):
    t = treiberregister.treiber_fuer(art)
    return t.ac_block_start() if t else None


def _ac_aus_poller(zeilen, dev, ab=None):
    """AC-Leistung (W) einer Bauart aus Zeilen des Abfragers: [(t, W)] aus dem Block, der das Leistungsregister enthält."""
    out = []
    start = _ac_start(dev)
    if start is None:
        return out
    treiber = treiberregister.treiber_fuer(dev)
    marke = '"addr": %d' % start
    for zeile in zeilen:
        if marke not in zeile or '"regs"' not in zeile:
            continue
        try:
            z = json.loads(zeile)
            x = treiber.leistung_w(z, "ac_w")
            if x is None:
                continue
            t = zeile_zeit(z)
        except (ValueError, KeyError, TypeError):
            continue
        if ab is None or t >= ab:
            out.append((t, x))
    return out


def _pro_ct_aus_poller(zeilen, ab=None):
    """Netzleistung (W, Einspeisung positiv) aus den CT-Klemmen des PRO (FC4 0x0082, drei 32-Bit-Werte) nach dem Geräteprofil: [(t, W)]."""
    pt = treiberregister.treiber_fuer("pro")
    pr = pt.profil_paar() if pt else None
    if pr is None:
        return []
    mod, p = pr
    namen = ("netz_ct_l1_w", "netz_ct_l2_w", "netz_ct_l3_w")
    out = []
    for zeile in zeilen:
        if '"addr": 130,' not in zeile or '"regs"' not in zeile:
            continue
        try:
            z = json.loads(zeile)
            if z.get("fc") != 4 or z.get("addr") != 0x82 or len(z["regs"]) != 6:
                continue
            m = mod.dekodiere(p, 4, 0x82, z["regs"], nur=namen)
            if not m or any(n not in m for n in namen):
                continue
            t = zeile_zeit(z)
        except (ValueError, KeyError, TypeError):
            continue
        if ab is None or t >= ab:
            out.append((t, float(sum(m[n] for n in namen))))
    return out


AUTO_SCHWELLE_W = 20.0


# Erzeuger, deren Leistung nur über ein Messgerät kommt (Shelly, Modbus-Zähler): Bauart -> Dateiname der Aufzeichnung (`poll/<Name>_<Tag>.jsonl`)
GEMESSENE_ERZEUGER = {"shelly": "shelly", "modbus-zaehler": "erzeugerzaehler", "opendtu": "opendtu", "http-stick": "wlanstick", "anker-cloud": "anker"}
ERZEUGER_DATEIEN = tuple(dict.fromkeys(GEMESSENE_ERZEUGER.values()))


def erzeuger_vorzeichen(basis):
    """{Name: Vorzeichen} der gemessenen Erzeuger (Shelly, Modbus-Zähler) aus `konfig/anlage.json` ("auto", "betrag", "positiv" oder "negativ"); leer, wenn es keine gibt."""
    try:
        with open(os.path.join(basis, "konfig", "anlage.json"), "r", encoding="utf-8") as f:
            return {x["name"]: x.get("vorzeichen") or "auto" for x in (json.load(f) or {}).get("wechselrichter", []) if x.get("art") in GEMESSENE_ERZEUGER}
    except (OSError, ValueError, AttributeError, KeyError):
        return {}


def auto_vorzeichen(werte):
    """Vorzeichen der Erzeugung aus gemessenen Rohwerten: Große Werte (über 20 W) sind Erzeugung, kleine mit anderem Vorzeichen nur Eigenverbrauch des
    Messgeräts. Überwiegen die großen Werte positiv, gilt "positiv", überwiegen sie negativ, "negativ"; ohne große Werte "betrag"."""
    s = sum(w for w in werte if w is not None and abs(w) > AUTO_SCHWELLE_W)
    return "positiv" if s > 0 else ("negativ" if s < 0 else "betrag")


def erzeuger_w(roh, vorzeichen):
    """Erzeugung in W aus dem gemessenen Wert: "betrag" = Betrag, "positiv" = Wert wie gemessen, "negativ" = Wert mit umgekehrtem Vorzeichen.
    Eine Erzeugung ist nie negativ. ("auto" muss vorher mit `auto_vorzeichen` aufgelöst sein; sonst gilt "betrag".)"""
    if roh is None:
        return None
    x = -roh if vorzeichen == "negativ" else (roh if vorzeichen == "positiv" else abs(roh))
    return max(0.0, float(x))


def _erzeuger_roh_aus_zeilen(zeilen, namen, ab=None):
    """[(t, {Name: roh W})] aus Zeilen von `poll/shelly_<Tag>.jsonl` (nur Erzeuger mit einem Namen aus `namen`)."""
    out = []
    for zeile in zeilen:
        if '"erzeuger"' not in zeile:
            continue
        try:
            z = json.loads(zeile)
            t = float(z["ts"])
            werte = {e["name"]: e.get("w") for e in z.get("erzeuger") or [] if e.get("name") in namen}
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if werte and (ab is None or t >= ab):
            out.append((t, werte))
    return out


def vorzeichen_aufloesen(roh, vz):
    """{Name: wirksames Vorzeichen}: "auto" wird aus den Rohwerten bestimmt."""
    return {n: (auto_vorzeichen([r.get(n) for _, r in roh]) if m == "auto" else m) for n, m in vz.items()}


ERZEUGER_HALTEN_S = 60.0           # Ein Erzeuger aus einer anderen Aufzeichnung gilt so lange weiter, bis sein nächster Wert kommt


def erzeuger_summe(roh, vz):
    """[(t, W)]: Summe der Erzeugung aller gemessenen Erzeuger je Zeitpunkt, mit aufgelöstem Vorzeichen. Die Erzeuger kommen aus verschiedenen Aufzeichnungen
    (Shelly, Modbus-Zähler) zu verschiedenen Zeiten: der letzte Wert jedes Erzeugers zählt bis zu `ERZEUGER_HALTEN_S` Sekunden weiter, damit sich ihre Werte
    nicht gegenseitig aus der Summe verdrängen."""
    wirk = vorzeichen_aufloesen(roh, vz)
    out, letzter = [], {}
    for t, r in roh:
        for n, w in r.items():
            letzter[n] = (t, w)
        x = [erzeuger_w(w, wirk.get(n, "betrag")) for n, (tn, w) in letzter.items() if t - tn <= ERZEUGER_HALTEN_S]
        x = [y for y in x if y is not None]
        if x:
            out.append((t, sum(x)))
    return out


def erzeuger_je_name(roh, vz):
    """{Name: [(t, W)]}: Erzeugung jedes gemessenen Erzeugers für sich (Vorzeichen aufgelöst), für die Anzeige je Gerät; `erzeuger_summe` bleibt die Summe aller."""
    wirk = vorzeichen_aufloesen(roh, vz)
    out = {}
    for t, r in roh:
        for n, w in r.items():
            x = erzeuger_w(w, wirk.get(n, "betrag"))
            if x is not None:
                out.setdefault(n, []).append((t, x))
    return out


def _akku_aus_zeilen(zeilen, ab=None):
    """[(t, Name, W, SOC)] aus Zeilen von `poll/akku_<Tag>.jsonl`; Zeilen ohne Leistung oder ohne Ladestand (Fehler) zählen nicht."""
    out = []
    for zeile in zeilen:
        if '"akkus"' not in zeile:
            continue
        try:
            z = json.loads(zeile)
            t = float(z["ts"])
            eintraege = [(a["name"], a.get("w"), a.get("soc")) for a in z.get("akkus") or [] if a.get("fehler") is None]
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if ab is None or t >= ab:
            out.extend((t, n, w, s) for n, w, s in eintraege if w is not None and s is not None)
    return out


def _akku_einsortieren(ziel, tupel):
    for t, n, w, s in tupel:
        ziel.setdefault(n, []).append((t, float(w), float(s)))


def lade_akku_gx(basis, tag, v, ab=None, tail=None):
    """Akkus hinter einem Gateway: `v.akku_gx`. Ohne Aufzeichnung bleibt es leer."""
    ziel = {}
    for pfad in speicherorte.dateien(basis, "akku", tag):
        try:
            with _oeffnen(pfad, tail) as f:
                _akku_einsortieren(ziel, _akku_aus_zeilen(f, ab))
        except OSError:
            continue
    for liste in ziel.values():
        liste.sort()
    v.akku_gx = ziel


def lade_shelly_erzeuger(basis, tag, v, ab=None, tail=None):
    vz = erzeuger_vorzeichen(basis)
    roh = []
    if vz:
        for datei in ERZEUGER_DATEIEN:
            for pfad in speicherorte.dateien(basis, datei, tag):
                with _oeffnen(pfad, tail) as f:
                    roh.extend(_erzeuger_roh_aus_zeilen(f, vz, ab))
        roh.sort(key=lambda x: x[0])
    v.shelly_ac = erzeuger_summe(roh, vz) if vz else []
    v.erzeuger_je_name = erzeuger_je_name(roh, vz) if vz else {}


def auto_aus_datei(basis, name, tail=300_000):
    """Wirksames Vorzeichen eines Erzeugers nach den letzten Aufzeichnungen von heute (für die Anzeige in den Einstellungen)."""
    roh = []
    for datei in ERZEUGER_DATEIEN:
        pfad = speicherorte.datei(basis, datei, datetime.date.today().isoformat())
        try:
            with _oeffnen(pfad, tail) as f:
                roh.extend(_erzeuger_roh_aus_zeilen(f, {name}))
        except OSError:
            continue
    return auto_vorzeichen([r.get(name) for _, r in roh])


def lade_rs485_ac(basis, tag, v, ab=None, tail=None):
    """AC-Leistung der Geräte der Anlage (`ac_arten`) aus den Dateien des Abfragers (`poll/<Bauart>_<Tag>`)."""
    for dev in ac_arten(basis):
        liste = []
        for pfad in speicherorte.dateien(basis, dev, tag):
            with _oeffnen(pfad, tail) as f:
                liste.extend(_ac_aus_poller(f, dev, ab))
        liste.sort()
        v.rs485_ac[dev] = liste
    if netzquelle(basis) == "ct_pro":
        liste = []
        for pfad in speicherorte.dateien(basis, "pro", tag):
            with _oeffnen(pfad, tail) as f:
                liste.extend(_pro_ct_aus_poller(f, ab))
        v.pro_ct = sorted(liste)


def ac_zusammenstellen(v):
    """`v.ac` = Dongle-Werte VOR der Umstellung auf RS485 plus die RS485-Werte danach. Fehlen die RS485-Werte nach der Umstellung, bleibt es leer (kein Rückfall auf den Dongle)."""
    for dev in sorted(set(v.dongle_ac) | set(v.rs485_ac) | set(treiberregister.standard_ac_arten())):
        ab = treiberregister.rs485_ab(dev) or 0.0
        v.ac[dev] = [x for x in v.dongle_ac.get(dev, []) if x[0] < ab] + [x for x in v.rs485_ac.get(dev, []) if x[0] >= ab]


def unterbrechungen(v, schwelle_s=None, erst_ab=None):
    """Zeitabschnitte, in denen ein Gerät länger als `schwelle_s` nicht geantwortet hat: {Gerät: [(von, bis)]}. Hybrid aus den Messungen, PRO und MIC aus
    der RS485-Leistung (nur ab der Umstellung). Die Lücke bis „jetzt“ gehört nicht dazu (die zeigt der Online-Punkt)."""
    schwelle_s = treiberregister.online_schwelle(ROLLE_WECHSELRICHTER) if schwelle_s is None else schwelle_s
    reihen = {"hybrid": [t for t, _ in v.hybrid]}
    for dev in sorted(set(v.rs485_ac) | set(treiberregister.standard_ac_arten())):
        reihen[dev] = [t for t, _ in v.rs485_ac.get(dev, [])]
    out = {}
    for dev, ts in reihen.items():
        ts = sorted(ts)
        out[dev] = [(a, b) for a, b in zip(ts, ts[1:]) if b - a > schwelle_s and (erst_ab is None or a >= erst_ab)]
    return out


def netzquelle(basis):
    """Gewählter Netzzähler der Anlage (`konfig/anlage.json`, Einstellungen): "ct" = CT-Klemmen des Hybrid, "ct_pro" = CT-Klemmen des PRO,
    sonst "extern" (Zähler am Adapter; gilt auch, solange nichts gewählt ist)."""
    try:
        with open(os.path.join(basis, "konfig", "anlage.json"), "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        q = (d.get("netzzaehler") or {}).get("quelle")
        if isinstance(q, str) and q.startswith("wr:"):
            w = next((x for x in d.get("wechselrichter", []) if x.get("schluessel") == q[3:]), None)
            if w is not None:                                      # ein entferntes Gerät gilt nicht mehr: Rückfall auf den externen Zähler
                return "ct_pro" if w.get("art") == "pro" else "ct"
    except (OSError, ValueError, AttributeError):
        pass
    return "extern"


def _zaehler_einsetzen(v, max_abstand=10.0, ab=0, bis=None, liste=None):
    """Netzleistung vom Zähler (genauer, Gesamtanlage) statt vom Hybrid-CT; der CT-Wert bleibt in `netz_ct_w` zur Gegenprobe.
    `ab` (Index in `v.hybrid`) und `bis` (Zeit) schränken auf einen Abschnitt ein; Rückgabe: Index, bis zu dem bearbeitet wurde."""
    liste = v.zaehler if liste is None else liste
    if not liste:
        return ab
    ts = [t for t, _ in liste]
    k = ab
    while k < len(v.hybrid):
        t, m = v.hybrid[k]
        if bis is not None and t > bis:
            break
        i = bisect.bisect_right(ts, t) - 1
        if i >= 0 and t - ts[i] <= max_abstand:
            m.netz_ct_w = m.netz_w
            m.netz_w = liste[i][1]
        k += 1
    return k


def zeitbasis_ohne_hybrid(v, ab_t=-1e18):
    """Hat die Anlage keinen Hybrid, bilden die Zählerwerte die Zeitachse der Auswertung: je Zählerwert eine leere Messung (alle Leistungen 0, keine
    Batterie), in die `_zaehler_einsetzen` die Netzleistung einträgt. Ergänzt nur Werte nach `ab_t`; gibt die Zeit des letzten ergänzten zurück.
    Gilt nur, solange keine echten Hybrid-Messungen da sind."""
    if v.hybrid and not getattr(v.hybrid[0][1], "ohne_hybrid", False):
        return ab_t
    letzt = ab_t
    for t, _ in v.zaehler:
        if t > ab_t:
            m = Messung(zeit=t)
            m.ohne_hybrid = True
            v.hybrid.append((t, m))
            letzt = t
    if letzt > ab_t:
        v.hybrid_letzte = letzt
    return letzt


def gegenprobe_ct(v):
    """Vergleich CT zu Zähler: (Anzahl, mittlere Abweichung, größte Abweichung) in W (CT minus Zähler)."""
    d = [m.netz_ct_w - m.netz_w for _, m in v.hybrid if getattr(m, "netz_ct_w", None) is not None and m.netz_w is not None]
    if not d:
        return (0, None, None)
    return (len(d), sum(d) / len(d), max(d, key=abs))


def lade_tag(basis, tag, konfig=None, ab=None, tail=None):
    """`ab` (epoch) lädt nur das letzte Stück des Tages (für den Schattenbetrieb); `tail` (Bytes je Datei) liest nur das Dateiende (schnell, für die Anzeige)."""
    v = Verlaeufe()
    lade_capture(basis, tag, v, ab, tail)
    lade_hybrid(basis, tag, v, konfig, tail)
    v.zaehler.sort()
    zeitbasis_ohne_hybrid(v)
    if netzquelle(basis) == "extern":
        _zaehler_einsetzen(v)
    if ab is not None:
        v.hybrid = [x for x in v.hybrid if x[0] >= ab]
        v.hybrid_unnormal = [x for x in v.hybrid_unnormal if x[1] >= ab]
    if not tail:
        lade_pi_befehle(basis, tag, v)
    lade_dongle_ac(basis, tag, v, tail)
    lade_rs485_ac(basis, tag, v, ab, tail)
    lade_shelly_erzeuger(basis, tag, v, ab, tail)
    lade_akku_gx(basis, tag, v, ab, tail)
    if netzquelle(basis) == "ct_pro":
        _zaehler_einsetzen(v, liste=v.pro_ct)
    ac_zusammenstellen(v)
    return v


def _ab_stand(pfad, off):
    """(neue Bytes ab `off`, neuer Stand, kleiner geworden) einer Tagesdatei. Nach Mitternacht liegt sie gepackt als `.gz` vor; der Stand zählt dann in
    entpackten Bytes. None, wenn es sie nicht gibt."""
    if not os.path.exists(pfad) and os.path.exists(pfad + ".gz"):
        with gzip.open(pfad + ".gz", "rb") as f:
            f.seek(off)
            daten = f.read()
        return daten, off + len(daten), False
    try:
        groesse = os.path.getsize(pfad)
    except OSError:
        return None
    if groesse < off:
        return b"", 0, True
    with open(pfad, "rb") as f:
        f.seek(off)
        daten = f.read()
    return daten, off + len(daten), False


class TagesLeser:
    """Liest den laufenden Tag für die Oberfläche fortlaufend und sparsam: Das Hybrid-Protokoll (heute rund 30 MB) wird nur ab dem letzten Stand
    gelesen, die Messungen werden sofort verdichtet (keine Rohregister im Speicher), vom Mitschnitt wird nur der Zähler gebraucht und abgeschlossene
    Stundendateien werden nur einmal gelesen. Die Dateien selbst bleiben unverändert. Die jüngste, noch unvollständige Abfragerunde fehlt bis zur nächsten."""

    BLOCK = 4_000_000

    def __init__(self, basis, tag, konfig=None):
        self.basis, self.tag = basis, tag
        self.quelle = netzquelle(basis)
        self._arten_ac = ac_arten(basis)
        self._nenn = float((konfig or konfig_modul.standard_konfig()).geraet("hybrid").nennleistung_w)
        self._zuruecksetzen()

    def _zuruecksetzen(self):
        self.v = Verlaeufe()
        self._offsets = {}            # Hybrid-Datei -> Byte-Stand der ausgewerteten Zeilen
        self._fertig_gz = set()
        self._letzte = None           # Zeit der letzten erfolgreichen Hybrid-Zeile
        self._aktuell = None          # laufende Abfragerunde
        self._za = {}                 # Zähler-Mitschnitt: Datei -> ((Größe, Änderungszeit), [(t, W)])
        self._zi = 0                  # bis hierher (Index in v.hybrid) ist der Zähler eingesetzt
        self._zp = {}                 # Zähler-Abfrager: Datei -> (Byte-Stand, Zeit des letzten Werts)
        self._zp_gz = set()
        self._zp_liste = []           # [(t, W)] aus dem Abfrager
        self._ap = {}                 # PRO/MIC-Abfrager: Datei -> Byte-Stand
        self._ap_gz = set()
        self._ap_liste = collections.defaultdict(list)    # Bauart -> [(t, W)], dazu "proct" (Netzleistung der PRO-CT-Klemmen)
        self._sh = self._neuer_stand(None)      # gemessene Erzeuger: Byte-Stand je Datei, Rohwerte, Einstellungs-Stand
        self._pi = 0                  # bis hierher (Index in v.hybrid) ist die Netzleistung des PRO-CT eingesetzt
        self._ak = {}                           # Akkus hinter einem Gateway: Byte-Stand je Datei des Tages

    def _fertig(self, p):
        self.v.hybrid.append((p["t"], _probe_zu_messung(p, self._nenn)))

    def _hybrid_zeilen(self, zeilen):
        for zeile in zeilen:
            try:
                z = json.loads(zeile)
            except ValueError:
                continue
            self._aktuell = _probe_zeile(self._aktuell, z, self._fertig)
            if "regs" in z:
                self._letzte = z.get("ts") or _epoch(z["t"])

    def _hybrid_lesen(self):
        for pfad in speicherorte.dateien(self.basis, "hybrid", self.tag):
            if pfad.endswith(".gz"):
                if pfad not in self._fertig_gz:
                    with _oeffnen(pfad) as f:
                        self._hybrid_zeilen(f)
                    self._fertig_gz.add(pfad)
                continue
            try:
                groesse = os.path.getsize(pfad)
            except OSError:
                continue
            ab = self._offsets.get(pfad, 0)
            if groesse < ab:                                    # Datei wurde ersetzt: von vorn beginnen
                self._zuruecksetzen()
                return self._hybrid_lesen()
            rest = b""
            with open(pfad, "rb") as f:
                f.seek(ab)
                while True:
                    blk = f.read(self.BLOCK)
                    if not blk:
                        break
                    puffer = rest + blk
                    ende = puffer.rfind(b"\n")
                    if ende < 0:
                        rest = puffer
                        continue
                    self._hybrid_zeilen(puffer[:ende + 1].decode("utf-8", "replace").splitlines())
                    ab += ende + 1
                    rest = puffer[ende + 1:]
            self._offsets[pfad] = ab

    def _zaehler_lesen(self):
        ymd = self.tag.replace("-", "")
        pfade = glob.glob(os.path.join(self.basis, "capture", "zaehler_%s_*.jsonl*" % ymd))
        for alt in set(self._za) - set(pfade):
            del self._za[alt]
        for pfad in pfade:
            try:
                st = os.stat(pfad)
            except OSError:
                continue
            schluessel = (st.st_size, st.st_mtime)
            if pfad in self._za and self._za[pfad][0] == schluessel:
                continue
            tmp = Verlaeufe()
            _capture_datei(pfad, tmp)
            self._za[pfad] = (schluessel, tmp.zaehler)
        if not self._zaehler_poller_lesen():
            return self._zaehler_lesen()                    # Datei wurde ersetzt: alles neu aufgebaut
        alle = [x for _, liste in self._za.values() for x in liste] + self._zp_liste
        alle.sort()
        self.v.zaehler = alle

    def _zaehler_poller_lesen(self):
        """Liest `poll/zaehler_<Tag>.jsonl` nur ab dem letzten Stand (die Datei wächst bei 1 s Takt auf viele MB). Gibt False zurück, wenn sie ersetzt wurde."""
        for pfad in speicherorte.dateien(self.basis, "zaehler", self.tag):
            if pfad.endswith(".gz"):
                if pfad not in self._zp_gz:
                    with _oeffnen(pfad) as f:
                        liste, _ = _zaehler_aus_poller(f)
                    self._zp_liste.extend(liste)
                    self._zp_gz.add(pfad)
                continue
            try:
                groesse = os.path.getsize(pfad)
            except OSError:
                continue
            ab, letzt = self._zp.get(pfad, (0, -1e18))
            if groesse < ab:
                self._zp, self._zp_liste, self._zp_gz = {}, [], set()
                return False
            rest = b""
            with open(pfad, "rb") as f:
                f.seek(ab)
                while True:
                    blk = f.read(self.BLOCK)
                    if not blk:
                        break
                    puffer = rest + blk
                    ende = puffer.rfind(b"\n")
                    if ende < 0:
                        rest = puffer
                        continue
                    liste, letzt = _zaehler_aus_poller(puffer[:ende + 1].decode("utf-8", "replace").splitlines(), letzt)
                    self._zp_liste.extend(liste)
                    ab += ende + 1
                    rest = puffer[ende + 1:]
            self._zp[pfad] = (ab, letzt)
        return True

    def _ac_lesen(self):
        """PRO und MIC aus den Dateien des Abfragers nur ab dem letzten Stand lesen. Gibt False zurück, wenn eine Datei ersetzt wurde (dann alles neu)."""
        for dev in tuple(self._arten_ac) + ("proct",):
            if dev == "proct" and self.quelle != "ct_pro":
                continue
            datei = "pro" if dev == "proct" else dev
            parser = (lambda zl: _pro_ct_aus_poller(zl)) if dev == "proct" else (lambda zl, d=dev: _ac_aus_poller(zl, d))
            for pfad in speicherorte.dateien(self.basis, datei, self.tag):
                sch = pfad + "|" + dev                       # PRO-Datei wird für Leistung und CT getrennt gelesen
                if pfad.endswith(".gz"):
                    if sch not in self._ap_gz:
                        with _oeffnen(pfad) as f:
                            self._ap_liste[dev].extend(parser(f))
                        self._ap_gz.add(sch)
                    continue
                try:
                    groesse = os.path.getsize(pfad)
                except OSError:
                    continue
                ab = self._ap.get(sch, 0)
                if groesse < ab:
                    self._ap, self._ap_gz, self._ap_liste = {}, set(), collections.defaultdict(list)
                    return False
                rest = b""
                with open(pfad, "rb") as f:
                    f.seek(ab)
                    while True:
                        blk = f.read(self.BLOCK)
                        if not blk:
                            break
                        puffer = rest + blk
                        ende = puffer.rfind(b"\n")
                        if ende < 0:
                            rest = puffer
                            continue
                        self._ap_liste[dev].extend(parser(puffer[:ende + 1].decode("utf-8", "replace").splitlines()))
                        ab += ende + 1
                        rest = puffer[ende + 1:]
                self._ap[sch] = ab
        return True

    def _neuer_stand(self, vz):
        return {"dateien": {}, "roh": [], "vz": dict(vz) if vz is not None else None}

    def _shelly_lesen(self):
        """Gemessene Erzeuger (Shelly, Modbus-Zähler) aus `poll/<Name>_<Tag>.jsonl` nur ab dem letzten Stand je Datei (Rohwerte); das Vorzeichen (auch "auto")
        wird bei jedem Durchlauf aus den Rohwerten gebildet, eine Änderung der Einstellung wirkt dadurch sofort auf den ganzen Tag."""
        vz = erzeuger_vorzeichen(self.basis)
        if not vz:
            self._sh = self._neuer_stand(None)
            self.v.shelly_ac = []
            self.v.erzeuger_je_name = {}
            return
        if set(self._sh["vz"] or ()) != set(vz):                 # andere Erzeuger: neu lesen
            self._sh = self._neuer_stand(vz)
        self._sh["vz"] = dict(vz)
        neue = False
        for pfad in [p for d in ERZEUGER_DATEIEN for p in (speicherorte.dateien(self.basis, d, self.tag) or [speicherorte.datei(self.basis, d, self.tag)])]:
            schluessel = pfad[:-3] if pfad.endswith(".gz") else pfad          # nach dem Packen zählt derselbe Stand weiter
            st = self._sh["dateien"].setdefault(schluessel, {"off": 0, "rest": b""})
            pfad = schluessel
            teil = _ab_stand(pfad, st["off"])
            if teil is None:
                continue
            if teil[2]:                                          # Datei kleiner geworden: alles neu lesen
                self._sh = self._neuer_stand(vz)
                return self._shelly_lesen()
            daten = st["rest"] + teil[0]
            ende = daten.rfind(b"\n")
            if ende >= 0:
                zeilen = _erzeuger_roh_aus_zeilen(daten[:ende + 1].decode("utf-8", "replace").splitlines(), vz)
                if zeilen:
                    self._sh["roh"].extend(zeilen)
                    neue = True
                st["rest"] = daten[ende + 1:]
            else:
                st["rest"] = daten
            st["off"] = teil[1]
        if neue:
            self._sh["roh"].sort(key=lambda x: x[0])
        self.v.shelly_ac = erzeuger_summe(self._sh["roh"], vz)
        self.v.erzeuger_je_name = erzeuger_je_name(self._sh["roh"], vz)

    def _akku_lesen(self):
        """Akkus hinter einem Gateway aus `poll/akku_<Tag>.jsonl` nur ab dem letzten Byte-Stand."""
        for pfad in speicherorte.dateien(self.basis, "akku", self.tag) or [speicherorte.datei(self.basis, "akku", self.tag)]:
            schluessel = pfad[:-3] if pfad.endswith(".gz") else pfad
            st = self._ak.setdefault(schluessel, {"off": 0, "rest": b""})
            teil = _ab_stand(schluessel, st["off"])
            if teil is None:
                continue
            if teil[2]:                                          # Datei kleiner geworden: alles neu lesen
                self._ak = {}
                self.v.akku_gx = {}
                return self._akku_lesen()
            daten = st["rest"] + teil[0]
            ende = daten.rfind(b"\n")
            if ende >= 0:
                _akku_einsortieren(self.v.akku_gx, _akku_aus_zeilen(daten[:ende + 1].decode("utf-8", "replace").splitlines()))
                st["rest"] = daten[ende + 1:]
            else:
                st["rest"] = daten
            st["off"] = teil[1]

    def aktualisieren(self):
        """Liest nach, was seit dem letzten Aufruf dazugekommen ist, und gibt die (gemeinsam genutzten) Verläufe des Tages zurück."""
        self._hybrid_lesen()
        self.v.hybrid_letzte = self._letzte
        self._zaehler_lesen()
        self._sy_t = zeitbasis_ohne_hybrid(self.v, getattr(self, "_sy_t", -1e18))
        if self.v.zaehler and self.quelle == "extern":
            self._zi = _zaehler_einsetzen(self.v, ab=self._zi, bis=self.v.zaehler[-1][0])
        self._shelly_lesen()
        self._akku_lesen()
        self._arten_ac = ac_arten(self.basis)                  # die Anlage kann sich ändern (Gerät hinzugefügt oder entfernt)
        self.v.dongle_ac = collections.defaultdict(list)
        lade_dongle_ac(self.basis, self.tag, self.v)
        if not self._ac_lesen():
            self._ac_lesen()
        self.v.rs485_ac = collections.defaultdict(list, {d: sorted(x) for d, x in self._ap_liste.items() if d != "proct"})
        if self.quelle == "ct_pro":
            self.v.pro_ct = sorted(self._ap_liste["proct"])
            if self.v.pro_ct:
                self._pi = _zaehler_einsetzen(self.v, ab=self._pi, bis=self.v.pro_ct[-1][0], liste=self.v.pro_ct)
        self.v.ac = collections.defaultdict(list)
        ac_zusammenstellen(self.v)
        return self.v


# ---------- Unsaubere Zeiträume ----------

def _gruppen(zeiten, luecke=60.0):
    out = []
    for t in sorted(zeiten):
        if out and t - out[-1][1] <= luecke:
            out[-1][1] = t
        else:
            out.append([t, t])
    return out


def unsaubere_fenster(v, manuell=()):
    """Gibt die zusammengeführten unsauberen Fenster [(von, bis, {Gründe})] zurück. `manuell`: [(von, bis, Grund)] als epoch-Zeiten."""
    roh = []
    for label, zeiten in v.datahub_schreiben.items():
        roh += [(a, b, "DataHub steuert %s" % label) for a, b in _gruppen(zeiten)]
    for name, zeiten in v.pi_befehle.items():
        roh += [(a, b, "Pi-Versuch %s" % name) for a, b in _gruppen(zeiten)]
    roh += [(a, b, "Hybrid nicht normal") for a, b in v.hybrid_unnormal]
    roh += list(manuell)
    roh.sort()
    out = []
    for a, b, g in roh:
        a -= RAND_S
        b += RAND_S
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
            out[-1][2].add(g)
        else:
            out.append([a, b, {g}])
    return [(a, b, s) for a, b, s in out]


def manuelle_ereignisse(pfad):
    """JSON-Datei: [{"von": "2026-11-29T10:59:00", "bis": "...", "grund": "..."}] (lokale Zeit)."""
    if not pfad or not os.path.exists(pfad):
        return []
    with open(pfad, encoding="utf-8") as f:
        return [(_epoch(e["von"]), _epoch(e["bis"]), e.get("grund", "von Hand")) for e in json.load(f)]


# ---------- Wiedergabe-Geräte ----------

class WiedergabeGeraet(Geraet):
    """Liefert Messungen aus der Aufzeichnung, nimmt Befehle nur auf (sie gehen nirgendwohin)."""

    def __init__(self, konfig, v, toleranz_s=30.0):
        super().__init__(konfig)
        self.v = v
        self.toleranz = toleranz_s
        self.befehle = []
        self.rolle = None
        if konfig.art == "hybrid":
            self._t = [t for t, _ in v.hybrid]
        else:
            self._t = v.antworten.get("port3" if konfig.art == "pro" else "mic", [])

    def messen(self, jetzt):
        k = self.konfig
        if k.art == "hybrid":
            i = bisect.bisect_right(self._t, jetzt) - 1
            if i < 0 or jetzt - self._t[i] > self.toleranz:
                return Messung(zeit=jetzt, erreichbar=False)
            m = self.v.hybrid[i][1]
            return Messung(**{**m.__dict__, "zeit": jetzt})
        i = bisect.bisect_right(self._t, jetzt) - 1
        da = i >= 0 and jetzt - self._t[i] <= 15.0
        ac = 0.0
        quelle = self.v.ac.get(k.art) or (self.v.mic_ac if k.art == "mic" else [])
        if quelle:
            ts = [t for t, _ in quelle]
            j = bisect.bisect_right(ts, jetzt) - 1
            ac = float(quelle[j][1]) if j >= 0 and jetzt - ts[j] <= 90 else 0.0
        return Messung(zeit=jetzt, erreichbar=da, ac_w=ac, nennleistung_w=float(k.nennleistung_w))

    def rolle_setzen(self, rolle, jetzt):
        self.rolle = rolle
        self.befehle.append((jetzt, "rolle", rolle.value))

    def vorgabe_setzen(self, watt, jetzt):
        self.befehle.append((jetzt, "vorgabe", watt))

    def herunterfahren(self, jetzt):
        self.befehle.append((jetzt, "herunter", None))

    def freigeben(self, jetzt):
        self.befehle.append((jetzt, "freigeben", None))


# ---------- Ablauf ----------

def wiedergabe(v, cfg=None, dt=5.0, manuell=(), von=None, bis=None):
    cfg = cfg or konfig_modul.standard_konfig()
    geraete = {g.name: WiedergabeGeraet(g, v) for g in cfg.geraete}
    meld = []
    regler = Regler(cfg, geraete, melder=lambda t: meld.append((cur[0], t)))
    cur = [0.0]
    zeiten = [t for t, _ in v.hybrid]
    if not zeiten:
        raise ValueError("keine Hybrid-Aufzeichnung")
    von = von or zeiten[0]
    bis = bis or zeiten[-1]
    fenster = [f for f in unsaubere_fenster(v, manuell) if f[1] >= von and f[0] <= bis]
    fa = [a for a, _, _ in fenster]
    fb = [b for _, b, _ in fenster]

    def unsauber(t):
        i = bisect.bisect_right(fa, t) - 1
        return i >= 0 and t <= fb[i]

    zustand_s = collections.Counter()
    haupt_s = collections.Counter()
    wechsel = []
    notzustaende = []
    in_sauber = collections.Counter()
    letzter_haupt, letzter_zustand, nz_start = None, None, None
    t = von
    takte = 0
    while t <= bis:
        cur[0] = t
        regler.takt(t)
        m = regler.manager
        zustand_s[m.zustand.value] += dt
        haupt_s[m.haupt or "keiner"] += dt
        if m.haupt != letzter_haupt:
            wechsel.append((t, letzter_haupt, m.haupt, unsauber(t)))
            letzter_haupt = m.haupt
        if m.zustand == Zustand.NOTZUSTAND and nz_start is None:
            nz_start = t
        if m.zustand != Zustand.NOTZUSTAND and nz_start is not None:
            notzustaende.append((nz_start, t, unsauber(nz_start)))
            nz_start = None
        if not unsauber(t):
            in_sauber["takte"] += 1
            if m.zustand == Zustand.NOTZUSTAND:
                in_sauber["notzustand_takte"] += 1
        letzter_zustand = m.zustand
        takte += 1
        t += dt
    if nz_start is not None:
        notzustaende.append((nz_start, bis, unsauber(nz_start)))
    befehle = collections.Counter()
    for g in geraete.values():
        for _, art, _ in g.befehle:
            befehle[art] += 1
    return {
        "zustand_ende": letzter_zustand.value if letzter_zustand else None, "haupt_ende": letzter_haupt,
        "von": von, "bis": bis, "takte": takte, "dauer_s": bis - von,
        "unsaubere_fenster": fenster,
        "zustand_s": dict(zustand_s), "hauptregler_s": dict(haupt_s),
        "wechsel": wechsel, "notzustaende": notzustaende, "meldungen": meld,
        "vorgaben": [(t, g.name, art, w) for g in geraete.values() for t, art, w in g.befehle if art in ("vorgabe", "freigeben")],
        "gegenprobe_ct": gegenprobe_ct(v),
        "befehle": dict(befehle), "sauber_takte": in_sauber["takte"], "sauber_notzustand_takte": in_sauber["notzustand_takte"],
    }


def bericht_text(r):
    def z(t):
        return datetime.datetime.fromtimestamp(t).strftime("%H:%M:%S")
    zeilen = ["Wiedergabe %s bis %s (%d min, %d Takte)" % (z(r["von"]), z(r["bis"]), round(r["dauer_s"] / 60), r["takte"])]
    zeilen.append("Zustände (min): " + ", ".join("%s %.0f" % (k, v / 60) for k, v in sorted(r["zustand_s"].items())))
    zeilen.append("Hauptregler (min): " + ", ".join("%s %.0f" % (k, v / 60) for k, v in sorted(r["hauptregler_s"].items())))
    zeilen.append("Unsaubere Fenster: %d, zusammen %.0f min" % (len(r["unsaubere_fenster"]), sum(b - a for a, b, _ in r["unsaubere_fenster"]) / 60))
    zeilen.append("Wechsel des Hauptreglers:")
    for t, alt, neu, uns in r["wechsel"]:
        zeilen.append("  %s %s -> %s%s" % (z(t), alt, neu, " (in unsauberem Fenster)" if uns else ""))
    zeilen.append("Notzustände:")
    for a, b, uns in r["notzustaende"]:
        zeilen.append("  %s bis %s (%.0f s)%s" % (z(a), z(b), b - a, " (in unsauberem Fenster)" if uns else ""))
    zeilen.append("In sauberen Fenstern: %d Takte, davon im Notzustand: %d" % (r["sauber_takte"], r["sauber_notzustand_takte"]))
    n, mittel, extrem = r["gegenprobe_ct"]
    zeilen.append("Netzmessung: Zähler als Quelle; Gegenprobe Hybrid-CT minus Zähler: %s" % ("keine Daten" if not n else "%d Werte, Mittel %.0f W, größte Abweichung %.0f W" % (n, mittel, extrem)))
    zeilen.append("Befehle (nur aufgenommen): %s" % r["befehle"])
    return "\n".join(zeilen)
