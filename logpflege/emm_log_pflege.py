#!/usr/bin/env python3
"""Tägliche Log-Pflege und Tagesbericht für den Mehrtagesbetrieb (nur Lesen der Rohdaten, Komprimieren alter Dateien).

Aufgaben:
  1. Dateien des Abfragers (`poll/*.jsonl` und andere unkomprimierte Tagesdateien) und Mitschnitte (`capture/*.jsonl`), die älter als der heutige Tag
     bzw. älter als 3 Stunden sind, mit gzip komprimieren (Original wird erst nach erfolgreichem Schreiben gelöscht).
  2. Tagesbericht für einen Tag (Vorgabe: gestern) als eine JSON-Zeile in `data/bericht/tagesbericht.jsonl` und als Kurztext im Journal (Tag `emm-tagesbericht`):
     Rahmenzahlen je Port, Antwortquote, Schreibtelegramme des DataHub (ohne Anmeldefolge), Abfrager-Fehler, RunMode- und Fehlerregister-Statistik des Hybrid,
     Lücken im Abfrager, freier Speicher. Auffällig ist vor allem: Schreibtelegramme (der DataHub regelt dann), Fehlerregister 0x0040 bis 0x0045 ungleich 0, RunMode ungleich 2.
  3. Warnung (Journal), wenn weniger als 3 GB frei sind. Es wird nichts gelöscht.

Aufruf:  python3 emm_log_pflege.py                      (Pflege + Bericht für gestern)
         python3 emm_log_pflege.py --tag 2026-11-29 --nur-bericht    (nur Bericht, nichts komprimieren)
"""
import argparse, collections, datetime, glob, gzip, json, os, shutil, subprocess, sys, time

BASIS = os.environ.get("EMM_DATA", "/mnt/emmdata/data")


def _emm_pfad():
    """Ordner, der das Paket `emm` enthält: `EMM_PFAD`, dann `/opt/emm`."""
    for p in (os.environ.get("EMM_PFAD"), "/opt/emm"):
        if p and os.path.isdir(os.path.join(p, "emm")):
            return p
    return "/opt/emm"


def _emm(modul):
    """Ein Modul aus `emm.kern` oder None, wenn das installierte Paket es noch nicht hat."""
    try:
        sys.path.insert(0, _emm_pfad())
        return __import__("emm.kern." + modul, fromlist=[modul])
    except ImportError:
        return None


def roh_dateien(art, tag):
    """Rohdateien eines Geräts an einem Tag, auch wenn sie auf dem Stick oder als Stundendateien im Arbeitsspeicher liegen."""
    so = _emm("speicherorte")
    if so is not None:
        return so.dateien(BASIS, art, tag)
    return glob.glob(os.path.join(BASIS, "poll", "%s_%s.jsonl*" % (art, tag)))


def bericht_archiv(tag):
    """Aus dem Archiv: je Gerät Blöcke, Fehler und Lücken, dazu die Tagessummen und gesetzte Fehlerregister. None ohne Archiv."""
    db = _emm("archivdb")
    if db is None:
        return None
    c = db.lesend(BASIS, tag[:7])
    if c is None:
        return None
    try:
        geraete = {g: {"bloecke": n, "fehler": f, "groesste_luecke_s": l} for g, n, f, l in
                   c.execute("SELECT geraet, SUM(bloecke), SUM(fehler), MAX(luecke_s) FROM qualitaet5 WHERE tag=? GROUP BY geraet", (tag,))}
    finally:
        c.close()
    register = 0
    for _, _, w in db.werte(BASIS, tag):
        register += any(k.startswith("hybrid_fehler_") and v[2] for k, v in w.items())
    if not geraete:
        return None
    return {"geraete": geraete, "summen": db.tagessummen(BASIS).get(tag), "fenster_mit_fehlerregister": register}


def oeffnen(pfad):
    return gzip.open(pfad, "rt") if pfad.endswith(".gz") else open(pfad)


def komprimieren(pfad):
    ziel = pfad + ".gz"
    with open(pfad, "rb") as quelle, gzip.open(ziel + ".tmp", "wb", compresslevel=6) as z:
        shutil.copyfileobj(quelle, z)
    os.replace(ziel + ".tmp", ziel)
    os.remove(pfad)
    return os.path.getsize(ziel)


def pflege():
    """Komprimiert alte unkomprimierte Dateien. Gibt (Anzahl, gespartes Byte) zurück."""
    heute = datetime.date.today().isoformat()
    anzahl, gespart = 0, 0
    jetzt = time.time()
    so = _emm("speicherorte")
    ordner = so.roh_ordner(BASIS) if so is not None else [os.path.join(BASIS, "poll")]
    for pfad in [p for o in ordner + [os.path.join(BASIS, "dongle-log")] if not o.startswith("/run/") for p in glob.glob(os.path.join(o, "*.jsonl"))]:
        if heute in os.path.basename(pfad):
            continue
        vorher = os.path.getsize(pfad)
        gespart += vorher - komprimieren(pfad)
        anzahl += 1
    for pfad in glob.glob(os.path.join(BASIS, "capture", "*.jsonl")):
        if jetzt - os.path.getmtime(pfad) < 3 * 3600:
            continue
        vorher = os.path.getsize(pfad)
        gespart += vorher - komprimieren(pfad)
        anzahl += 1
    return anzahl, gespart


def s16(x):
    return x - 65536 if x >= 32768 else x


def bericht_capture(tag):
    ymd = tag.replace("-", "")
    ergebnis = {}
    for pfad in sorted(glob.glob(os.path.join(BASIS, "capture", "*_%s_*.jsonl*" % ymd))):
        label = os.path.basename(pfad).split("_")[0]
        d = ergebnis.setdefault(label, {"req": 0, "resp": 0, "andere": 0, "schreib": collections.Counter(), "anmeldung": 0})
        with oeffnen(pfad) as f:
            for zeile in f:
                if '"type":"frame"' not in zeile and '"type": "frame"' not in zeile:
                    d["andere"] += 1
                    continue
                if '"dir":"resp"' in zeile or '"dir": "resp"' in zeile:
                    d["resp"] += 1
                    continue
                d["req"] += 1
                i = zeile.find('"hex":"')
                if i < 0:
                    i = zeile.find('"hex": "')
                    off = 8
                else:
                    off = 7
                h = zeile[i + off:i + off + 20]
                if len(h) >= 12 and h[2:4] in ("05", "06", "0f", "10"):
                    fc = int(h[2:4], 16)
                    reg = int(h[4:8], 16)
                    if reg == 0 and fc in (6, 16):
                        d["anmeldung"] += 1
                    else:
                        d["schreib"]["adr%s FC%d 0x%04x" % (int(h[0:2], 16), fc, reg)] += 1
    for d in ergebnis.values():
        d["schreib"] = dict(d["schreib"])
        d["antwortquote"] = round(d["resp"] / d["req"], 4) if d["req"] else None
    return ergebnis


HYBRID_RUNMODE_UNAUFFAELLIG = {0, 1, 2, 9}      # Waiting, Checking, Normal, Idle (nachts bei Akku auf Min SOC)


def hybrid_auffaellig(poll):
    """Sätze nur für das, was wirklich nicht stimmt: gesetzte Fehlerregister oder ein RunMode außerhalb des Betriebs."""
    erg = []
    if poll["fehlerregister_ungleich_0"]:
        erg.append("Hybrid: Fehlerregister %d mal ungleich 0" % poll["fehlerregister_ungleich_0"])
    andere = {m: n for m, n in poll["runmode"].items() if m not in HYBRID_RUNMODE_UNAUFFAELLIG}
    if andere:
        erg.append("Hybrid: ungewöhnlicher RunMode %s" % ", ".join("%s (%d mal)" % x for x in sorted(andere.items())))
    return erg


def shelly_spannung_text(ph, d):
    """Ohne Vergleichspaare mit dem Zähler entfällt die Abweichung, statt „+nan“ zu zeigen."""
    zaehler = "" if d["diff_mittel_v"] is None else ", Zähler %+.1f" % d["diff_mittel_v"]
    return "%s %.0f-%.0f V (Ø %.0f%s)" % (ph, d["min_v"], d["max_v"], d["mittel_v"], zaehler)


def bericht_poll(tag):
    pfade = roh_dateien("hybrid", tag)
    if not pfade:
        return None
    n = fehler = 0
    modi, bat, ac, nichtnull = collections.Counter(), [], [], 0
    zeiten = []
    for pfad in pfade:
        with oeffnen(pfad) as f:
            for zeile in f:
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                n += 1
                if "fehler" in z:
                    fehler += 1
                    continue
                r = z.get("regs")
                if not r:
                    continue
                if z["fc"] == 4 and z["addr"] == 0 and z["n"] == 12:
                    modi[r[9]] += 1
                    ac.append(s16(r[2]))
                    zeiten.append(z["t"])
                elif z["fc"] == 4 and z["addr"] == 0x14:
                    bat.append(s16(r[2]))
                elif z["fc"] == 4 and z["addr"] == 0x40 and any(r[:6]):
                    nichtnull += 1
    luecken = 0
    if zeiten:
        t = [datetime.datetime.fromisoformat(x).timestamp() for x in zeiten]
        luecken = sum(1 for a, b in zip(t, t[1:]) if b - a > 60)
    return {"bloecke": n, "fehler": fehler, "runmode": dict(modi), "fehlerregister_ungleich_0": nichtnull,
            "batterie_w": [min(bat), max(bat)] if bat else None, "ac_w": [min(ac), max(ac)] if ac else None, "luecken_ueber_60s": luecken}


# Leistungsregister von PRO und MIC im Block FC4 0xF01F (gefunden am 2026-12-05 im Abgleich mit den Dongle-Werten, siehe emm/hersteller/solax/rs485quellen.py)
VERGLEICH = {"pro": [("ac", 9, "ac_w")], "mic": [("ac", 78, "ac_w"), ("pv", 15, "pv_w")]}
ONLINE_SCHWELLE_S = 45


def bericht_vergleich(tag):
    """Prüft jeden Tag, ob die RS485-Werte von PRO und MIC zu den Dongle-Werten passen (Dongles sind nur noch Vergleich), und zählt die Abbrüche der Abfrager.
    Je Größe: Zahl der Vergleichspunkte, mittlere und größte Abweichung (RS485 minus Dongle, in W), größte Leistung; je Gerät: Abfragerunden und Lücken über 35 s."""
    import bisect
    dongle = collections.defaultdict(list)
    for pfad in roh_dateien("dongle_ac", tag):
        with oeffnen(pfad) as f:
            for zeile in f:
                try:
                    z = json.loads(zeile)
                except ValueError:
                    continue
                if z.get("ok") and z.get("dev") in VERGLEICH:
                    dongle[z["dev"]].append((datetime.datetime.fromisoformat(z["t"]).timestamp(), z))
    out = {}
    for dev, groessen in VERGLEICH.items():
        pfade = roh_dateien(dev, tag)
        if not pfade:
            continue
        reihen = {name: [] for name, _, _ in groessen}
        zyklen = []
        for pfad in pfade:
            with oeffnen(pfad) as f:
                for zeile in f:
                    if '"addr": 61471' not in zeile or '"regs"' not in zeile:
                        continue
                    try:
                        z = json.loads(zeile)
                        t = float(z["ts"]) if "ts" in z else datetime.datetime.fromisoformat(z["t"]).timestamp()
                        regs = z["regs"]
                    except (ValueError, KeyError):
                        continue
                    zyklen.append(t)
                    for name, idx, _ in groessen:
                        if len(regs) > idx:
                            reihen[name].append((t, float(max(0, s16(regs[idx])))))
        zyklen.sort()
        d = {"abfragerunden": len(zyklen), "luecken_ueber_%ds" % ONLINE_SCHWELLE_S: sum(1 for a, b in zip(zyklen, zyklen[1:]) if b - a > ONLINE_SCHWELLE_S), "groessen": {}}
        for name, idx, feld in groessen:
            r = sorted(reihen[name])
            ts = [t for t, _ in r]
            abw = []
            for t, z in dongle.get(dev, []):
                if z.get(feld) is None:
                    continue
                i = bisect.bisect_left(ts, t)
                kand = [j for j in (i - 1, i) if 0 <= j < len(ts) and abs(ts[j] - t) <= 20]
                if not kand:
                    continue
                j = min(kand, key=lambda k: abs(ts[k] - t))
                abw.append((r[j][1] - max(0, z[feld]), t))
            if abw:
                mx = max(abw, key=lambda x: abs(x[0]))
                d["groessen"][name] = {"punkte": len(abw), "mittel_abw_w": round(sum(x for x, _ in abw) / len(abw), 1), "mittel_betrag_w": round(sum(abs(x) for x, _ in abw) / len(abw), 1),
                                       "groesste_abw_w": round(mx[0]), "groesste_abw_um": datetime.datetime.fromtimestamp(mx[1]).strftime("%H:%M"),
                                       "max_leistung_w": round(max(v for _, v in r))}
        out[dev] = d
    return out or None


def bericht_spannung(tag):
    """Netzspannung je Phase aus den Zählerdaten des Tages (Min, Mittel, Max mit Uhrzeit, Zeit außerhalb 207..253 V, Unsymmetrie). Nutzt das Modul
    `emm.kern.netzspannung` des Reglers (nur lesen); gibt None zurück, wenn es fehlt oder keine Zählerdaten da sind."""
    try:
        sys.path.insert(0, _emm_pfad())
        from emm.kern import netzspannung
        leser = netzspannung.SpannungsLeser(BASIS, tag).aktualisieren()
        k = leser.kennzahlen()
        return (dict(k, zaehlerstaende=leser.zaehlerstaende()) if k else None)
    except Exception:
        return None


USB_MUSTER = [          # (Schlüssel, Kennzeichen, Beschreibung)
    ("fsm_timeouts", ("Timed out waiting for FSM",), "dwc_otg: FSM-Transfer-Zeitüberschreitung (Verdacht FIQ-FSM)"),
    ("ftdi_fehler", ("ftdi_sio",), "FTDI-Adapter melden Fehler"),
    ("usb_ausfaelle", ("device descriptor read", "unable to enumerate", "USB disconnect", "device not accepting address", "Cannot enable"), "USB-Geräte getrennt oder nicht erkannt"),
    ("dateisystem_fehler", ("EXT4-fs error", "I/O error", "Remounting filesystem read-only", "EXT4-fs (sda1): Remounting", "Buffer I/O error"), "Dateisystem- oder Plattenfehler am Stick"),
]


def usb_auswerten(zeilen):
    """Zählt Kernel-Meldungen (Zeilen im Format `journalctl -o short-iso`) nach USB-Kategorien. Gibt {Schlüssel: {"anzahl", "erste", "letzte"}} und `neustarts`."""
    erg = {k: {"anzahl": 0, "erste": None, "letzte": None} for k, _, _ in USB_MUSTER}
    neustarts = 0
    for z in zeilen:
        if "Linux version" in z and "kernel:" in z:
            neustarts += 1
            continue
        for k, kennz, _ in USB_MUSTER:
            if any(x in z for x in kennz):
                if k == "ftdi_fehler" and not any(w in z for w in ("failed", "error", "Error", "fail")):
                    continue
                e = erg[k]
                e["anzahl"] += 1
                zeit = z[:19]
                e["erste"] = e["erste"] or zeit
                e["letzte"] = zeit
                break
    return erg, neustarts


def watchdog_auswerten(zeilen, tag):
    """Zählt die Protokollzeilen des Daten-Watchdogs (`/var/lib/energy-watchdog/watchdog.log`) für einen Tag."""
    d = {"defekt_erkannt": 0, "neustarts": 0, "limit_erreicht": 0, "wieder_ok": 0}
    for z in zeilen:
        if not z.startswith(tag):
            continue
        if "Datenträger defekt:" in z:
            d["defekt_erkannt"] += 1
        elif "Neustart Nr." in z:
            d["neustarts"] += 1
        elif "Neustart-Limit" in z:
            d["limit_erreicht"] += 1
        elif "wieder in Ordnung" in z:
            d["wieder_ok"] += 1
    return d


def _journal_kernel(tag, bis, run=None):
    """Kernel-Zeilen des Tages aus dem Journal oder None. Zuerst ohne `sudo` (der Dienst läuft mit der Gruppe `systemd-journal`); fehlen die Rechte,
    bleibt als Rückfall `sudo -n` (nur für Altinstallationen, in denen der Dienst noch unter einem Benutzer mit sudo läuft)."""
    run = run or subprocess.run
    basis = ["journalctl", "_TRANSPORT=kernel", "--since", tag + " 00:00:00", "--until", bis + " 00:00:00", "-o", "short-iso", "--no-pager"]
    for vorsatz in ([], ["sudo", "-n"]):
        r = run(vorsatz + basis, capture_output=True, text=True, timeout=120)
        fehlt = "not seeing messages" in (r.stderr or "") or "insufficient permissions" in (r.stderr or "")
        if r.returncode == 0 and not fehlt:
            return [z for z in r.stdout.splitlines() if not z.startswith("-- ")]
    return None


def bericht_usb(tag):
    """USB-Gesundheit des Tages: Kernel-Meldungen (nur lesen, über `journalctl`, ohne Rechte-Erhöhung), Neustarts, Auslösungen des Daten-Watchdogs, Zustand des Sticks.
    Fehlende Quellen führen zu `None` im jeweiligen Teil, nie zum Abbruch des Berichts."""
    erg = {"kernel": None, "neustarts": None, "watchdog": None, "stick_optionen_jetzt": None}
    try:
        bis = (datetime.date.fromisoformat(tag) + datetime.timedelta(days=1)).isoformat()
        r = _journal_kernel(tag, bis)
        if r is not None:
            erg["kernel"], erg["neustarts"] = usb_auswerten(r)
    except Exception:
        pass
    try:
        pfad = os.environ.get("EMM_WATCHDOG_LOG", "/var/lib/energy-watchdog/watchdog.log")
        with open(pfad, encoding="utf-8", errors="replace") as f:
            erg["watchdog"] = watchdog_auswerten(f.read().splitlines(), tag)
    except Exception:
        pass
    try:
        erg["stick_optionen_jetzt"] = subprocess.run(["findmnt", "-no", "OPTIONS", "/mnt/emmdata"], capture_output=True, text=True, timeout=10).stdout.strip() or None
    except Exception:
        pass
    return erg


def _zeilen_tag(prefix, tag):
    """Alle Zeilen von `poll/<prefix>_<tag>.jsonl` und `.jsonl.gz` (nur lesen)."""
    for pfad in sorted(roh_dateien(prefix, tag)):
        try:
            with (gzip.open(pfad, "rt", encoding="utf-8", errors="replace") if pfad.endswith(".gz") else open(pfad, encoding="utf-8", errors="replace")) as f:
                for z in f:
                    yield z
        except OSError:
            continue


def shelly_auswerten(shelly_zeilen, zaehler_reihe, max_abstand_s=3.0):
    """Je Phase: Messungen, Ausfälle, Spannung der Shellys (min/Mittel/max) und Unterschied zum Zähler derselben Phase.
    `zaehler_reihe`: nach Zeit sortierte Liste (ts, [L1, L2, L3]) in V. Gibt None ohne Shelly-Daten zurück."""
    import bisect
    zt = [t for t, _ in zaehler_reihe]
    ph = {}
    for zeile in shelly_zeilen:
        try:
            z = json.loads(zeile)
            ts = float(z["ts"])
            eintraege = z["lasten"]
        except (ValueError, KeyError, TypeError):
            continue
        i = bisect.bisect_left(zt, ts)
        nah = [j for j in (i - 1, i) if 0 <= j < len(zt)]
        zz = None
        if nah:
            j = min(nah, key=lambda j: abs(zt[j] - ts))
            if abs(zt[j] - ts) <= max_abstand_s:
                zz = zaehler_reihe[j][1]
        for e in eintraege:
            k = e.get("phase")
            if k not in (1, 2, 3):
                continue
            d = ph.setdefault(k, {"messungen": 0, "ausfaelle": 0, "v": [], "diff": [], "name": e.get("name")})
            d["messungen"] += 1
            v = e.get("v")
            if not isinstance(v, (int, float)) or v < 100:
                d["ausfaelle"] += 1
                continue
            d["v"].append(v)
            if zz:
                d["diff"].append(v - zz[k - 1])
    if not ph:
        return None
    erg = {}
    for k in sorted(ph):
        d = ph[k]
        v, df = d["v"], d["diff"]
        erg["L%d" % k] = {
            "name": d["name"], "messungen": d["messungen"], "ausfaelle": d["ausfaelle"],
            "min_v": round(min(v), 1) if v else None, "mittel_v": round(sum(v) / len(v), 1) if v else None, "max_v": round(max(v), 1) if v else None,
            "paare_mit_zaehler": len(df),
            "diff_mittel_v": round(sum(df) / len(df), 2) if df else None,
            "diff_streuung_v": round((sum((x - sum(df) / len(df)) ** 2 for x in df) / len(df)) ** 0.5, 2) if df else None,
            "diff_groesste_v": round(max(df, key=abs), 1) if df else None,
        }
    return erg


def bericht_sicherung():
    """Zustand der EMM-Sicherung (NAS). None, wenn nicht eingerichtet oder ausgeschaltet."""
    try:
        with open("/var/lib/emm-sicherung/zustand.json", "r", encoding="utf-8") as fh:
            z = json.load(fh)
    except (OSError, ValueError):
        return None
    if not z.get("aktiv"):
        return None
    l = z.get("letzter") or {}
    erfolg = z.get("letzter_erfolg")
    return {"letzter_erfolg": datetime.datetime.fromtimestamp(erfolg).isoformat(timespec="seconds") if erfolg else None,
            "alter_h": round((time.time() - erfolg) / 3600, 1) if erfolg else None, "letzter_ok": l.get("ok"), "meldung": l.get("meldung"),
            "dateien": l.get("hochgeladen"), "mb": round((l.get("bytes") or 0) / 1e6, 1), "fehlversuche": z.get("fehlversuche", 0)}


def bericht_lastautomatik(tag):
    """Was die Lastautomatik im Schattenbetrieb an diesem Tag geschaltet hätte (aus `bericht/last_schatten_<Tag>.jsonl`, eine Zeile je Minute und je Ereignis)."""
    pfad = os.path.join(BASIS, "bericht", "last_schatten_%s.jsonl" % tag)
    zeilen = []
    try:
        with open(pfad, "r", encoding="utf-8") as fh:
            for l in fh:
                try:
                    zeilen.append(json.loads(l))
                except ValueError:
                    pass
    except OSError:
        return None
    if not zeilen:
        return None
    zeilen.sort(key=lambda r: r.get("t", 0))
    minuten = collections.Counter()
    virt_kwh = 0.0
    ueber_max = None
    erz_aus_min = 0
    ereignisse = []
    for i, r in enumerate(zeilen):
        dt = min((zeilen[i + 1]["t"] - r["t"]) if i + 1 < len(zeilen) else 60.0, 120.0)
        minuten[r.get("zustand", "?")] += dt / 60.0
        virt_kwh += (r.get("p_virt_w") or 0.0) * dt / 3.6e6
        u = r.get("ueberschuss_w")
        if isinstance(u, (int, float)) and (ueber_max is None or u > ueber_max):
            ueber_max = u
        if (r.get("erzeuger_aus") or {}).get("würde_aus"):
            erz_aus_min += dt / 60.0
        for e in r.get("ereignisse") or []:
            ereignisse.append({"zeit": datetime.datetime.fromtimestamp(e.get("t", r["t"])).strftime("%H:%M"), "art": e.get("art"), "last": e.get("last"), "w": e.get("w"), "grund": e.get("grund")})
    socs = [r["soc"] for r in zeilen if isinstance(r.get("soc"), (int, float))]
    return {"zeilen": len(zeilen), "zustaende_min": {k: round(v) for k, v in minuten.items()}, "haette_geschaltet": sum(1 for e in ereignisse if e["art"] == "EIN"),
            "virtuelle_kwh": round(virt_kwh, 2), "ueberschuss_max_w": ueber_max, "soc_min": min(socs) if socs else None, "soc_max": max(socs) if socs else None,
            "erzeuger_aus_min": round(erz_aus_min), "ereignisse": ereignisse[:30]}


def _arten_der_anlage():
    """Bauarten der Wechselrichter aus `konfig/anlage.json`; ohne lesbare Anlage die Ausstattung der Referenzanlage (hybrid, pro, mic). Shelly hat keinen Kennungsblock."""
    try:
        with open(os.path.join(BASIS, "konfig", "anlage.json"), "r", encoding="utf-8") as f:
            arten = []
            for w in (json.load(f) or {}).get("wechselrichter", []):
                a = w.get("art")
                if isinstance(a, str) and a and a != "shelly" and a not in arten:
                    arten.append(a)
        return arten or ["hybrid", "pro", "mic"]
    except (OSError, ValueError, AttributeError):
        return ["hybrid", "pro", "mic"]


def bericht_abfrager(tag):
    """Je Gerät der Anlage (und Zähler): Zahl der Blöcke, Fehler, Lücken über 60 s zwischen zwei Antworten und Zeit der letzten Antwort aus `poll/<gerät>_<Tag>.jsonl`.
    Allgemein für jede Bauart; die Einzelheiten des Hybrid stehen weiter unter `abfrager_hybrid`."""
    erg = {}
    for art in _arten_der_anlage() + ["zaehler"]:
        pfade = roh_dateien(art, tag)
        if not pfade:
            continue
        n = fehler = 0
        zeiten = []
        for pfad in pfade:
            with oeffnen(pfad) as f:
                for zeile in f:
                    try:
                        z = json.loads(zeile)
                    except ValueError:
                        continue
                    n += 1
                    if "fehler" in z:
                        fehler += 1
                    elif isinstance(z.get("ts"), (int, float)):
                        zeiten.append(z["ts"])
        zeiten.sort()
        erg[art] = {"bloecke": n, "fehler": fehler, "luecken_ueber_60s": sum(1 for a, b in zip(zeiten, zeiten[1:]) if b - a > 60),
                    "letzte_antwort": datetime.datetime.fromtimestamp(zeiten[-1]).isoformat(timespec="seconds") if zeiten else None}
    return erg or None


def bericht_geraete(tag):
    """Modell und Nennleistung der drei Wechselrichter nach der RS485-Aufzeichnung des Tages (`emm.kern.geraetedaten`, nur lesen) im Vergleich mit der
    festen Konfiguration der Referenzanlage; `stimmt` ist falsch, wenn Gerät und Konfiguration abweichen. Die Seriennummer wird nicht ausgegeben. None, wenn das Modul fehlt."""
    try:
        sys.path.insert(0, _emm_pfad())
        from emm.kern import geraetedaten, konfig
        k = konfig.standard_konfig()
        erg = {}
        ende = datetime.datetime.strptime(tag, "%Y-%m-%d") + datetime.timedelta(hours=23, minutes=59)
        for art in _arten_der_anlage():
            info = geraetedaten.aus_aufzeichnung(BASIS, art, jetzt=ende, tief=True)
            if not info:
                continue
            try:
                soll = k.geraet(art).nennleistung_w
            except KeyError:                                   # Bauart ohne Eintrag in der festen Konfiguration
                soll = None
            erg[art] = {"modell": info.get("modell"), "nennleistung_w": info.get("nennleistung_w"), "konfig_w": soll,
                        "stimmt": (info.get("nennleistung_w") == soll) if info.get("nennleistung_w") else None}
        return erg or None
    except Exception:
        return None


def bericht_shelly(tag):
    """Shelly-Spannungen des Tages (Aufzeichnung `poll/shelly_<Tag>.jsonl`) gegen die Zählerspannung derselben Phase; None ohne Daten oder bei Fehlern."""
    try:
        sys.path.insert(0, _emm_pfad())
        from emm.kern import netzspannung
        reihe = []
        for z in _zeilen_tag("zaehler", tag):
            w = netzspannung._werte(z)
            if w:
                reihe.append((w[0], w[1]))
        reihe.sort(key=lambda x: x[0])
        return shelly_auswerten(_zeilen_tag("shelly", tag), reihe)
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=(datetime.date.today() - datetime.timedelta(days=1)).isoformat())
    ap.add_argument("--nur-bericht", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    komp = (0, 0)
    if not a.nur_bericht:
        komp = pflege()
    cap = bericht_capture(a.tag)
    poll = bericht_poll(a.tag)
    vergleich = bericht_vergleich(a.tag)
    spannung = bericht_spannung(a.tag)
    usb = bericht_usb(a.tag)
    shelly = bericht_shelly(a.tag)
    geraete = bericht_geraete(a.tag)
    abfrager = bericht_abfrager(a.tag)
    archiv = bericht_archiv(a.tag)
    sicherung = bericht_sicherung()
    last_schatten = bericht_lastautomatik(a.tag)
    frei = shutil.disk_usage(BASIS).free
    bericht = {"tag": a.tag, "erstellt": datetime.datetime.now().isoformat(timespec="seconds"), "capture": cap, "abfrager_hybrid": poll, "abfrager": abfrager, "archiv": archiv, "vergleich_rs485_dongle": vergleich, "netzspannung": spannung, "usb": usb, "shelly_spannung": shelly, "geraete": geraete, "sicherung": sicherung, "lastautomatik_schatten": last_schatten,
               "frei_gb": round(frei / 1e9, 1), "komprimiert": {"dateien": komp[0], "gespart_mb": round(komp[1] / 1e6, 1)}, "dauer_s": round(time.time() - t0, 1)}
    os.makedirs(os.path.join(BASIS, "bericht"), exist_ok=True)
    with open(os.path.join(BASIS, "bericht", "tagesbericht.jsonl"), "a") as f:
        f.write(json.dumps(bericht) + "\n")
    auffaellig = []
    if sicherung and (sicherung["alter_h"] is None or sicherung["alter_h"] > 36 or sicherung["letzter_ok"] is False):
        auffaellig.append("NAS-Sicherung: %s (letzter Erfolg %s)" % (sicherung["meldung"] or "noch nie gelaufen", sicherung["letzter_erfolg"] or "nie"))
    for art, g in (geraete or {}).items():
        if g.get("stimmt") is False:
            auffaellig.append("%s: Nennleistung laut Gerät %s W, in der Konfiguration %s W" % (art.upper(), g.get("nennleistung_w"), g.get("konfig_w")))
    for label, d in cap.items():
        if d["schreib"]:
            auffaellig.append("%s: %d Schreibtelegramme (%s)" % (label, sum(d["schreib"].values()), ", ".join("%s x%d" % kv for kv in list(d["schreib"].items())[:3])))
    if poll:
        auffaellig.extend(hybrid_auffaellig(poll))
    elif archiv and archiv["fenster_mit_fehlerregister"]:
        auffaellig.append("Hybrid: Fehlerregister in %d Fenstern ungleich 0" % archiv["fenster_mit_fehlerregister"])
    kurz = []
    for dev, d in sorted((vergleich or {}).items()):
        teile = []
        for name, g in d["groessen"].items():
            teile.append("%s Abweichung im Mittel %.0f W (größte %+d W um %s bei bis zu %d W)" % (name.upper(), g["mittel_betrag_w"], g["groesste_abw_w"], g["groesste_abw_um"], g["max_leistung_w"]))
            if g["punkte"] >= 20 and g["mittel_betrag_w"] > 20:
                auffaellig.append("%s %s: RS485 weicht im Mittel %.0f W vom Dongle ab" % (dev.upper(), name.upper(), g["mittel_betrag_w"]))
        luecken = d["luecken_ueber_%ds" % ONLINE_SCHWELLE_S]
        if luecken:
            auffaellig.append("%s: %d Lücken über %d s im RS485-Abfrager" % (dev.upper(), luecken, ONLINE_SCHWELLE_S))
        kurz.append("%s %s" % (dev.upper(), ", ".join(teile) if teile else "kein Dongle-Vergleich"))
    usb_kurz = ""
    if usb and usb.get("kernel") is not None:
        kz = usb["kernel"]
        if kz["dateisystem_fehler"]["anzahl"]:
            auffaellig.append("Stick: %d Dateisystem-/Plattenfehler im Kernel-Log (erste %s)" % (kz["dateisystem_fehler"]["anzahl"], kz["dateisystem_fehler"]["erste"]))
        if kz["usb_ausfaelle"]["anzahl"] > 0:
            auffaellig.append("USB: %d Trennungen/nicht erkannte Geräte (erste %s)" % (kz["usb_ausfaelle"]["anzahl"], kz["usb_ausfaelle"]["erste"]))
        if usb["neustarts"] and usb["neustarts"] > 0:
            auffaellig.append("Pi: %d Neustart(s) an diesem Tag" % usb["neustarts"])
        usb_kurz = " | USB: FSM-Zeitüberschreitungen %d, FTDI-Fehler %d, Trennungen %d, Plattenfehler %d, Neustarts %s" % (
            kz["fsm_timeouts"]["anzahl"], kz["ftdi_fehler"]["anzahl"], kz["usb_ausfaelle"]["anzahl"], kz["dateisystem_fehler"]["anzahl"], usb["neustarts"])
    if usb and usb.get("watchdog") and (usb["watchdog"]["defekt_erkannt"] or usb["watchdog"]["neustarts"]):
        w = usb["watchdog"]
        auffaellig.append("Daten-Watchdog: Defekt %dx erkannt, %d Neustart(s), Limit %dx erreicht" % (w["defekt_erkannt"], w["neustarts"], w["limit_erreicht"]))
    if usb and usb.get("stick_optionen_jetzt") and ("ro," in "," + usb["stick_optionen_jetzt"] + "," or "emergency_ro" in usb["stick_optionen_jetzt"]):
        auffaellig.append("Stick ist nur lesbar eingehängt (%s)" % usb["stick_optionen_jetzt"])
    shelly_kurz = ""
    if shelly:
        teile = []
        for ph, d in shelly.items():
            if d["messungen"] >= 100 and d["ausfaelle"] / d["messungen"] > 0.05:
                auffaellig.append("Shelly %s (%s): %.0f %% der Messungen ohne Antwort" % (ph, d["name"], 100.0 * d["ausfaelle"] / d["messungen"]))
            if d["paare_mit_zaehler"] >= 100 and abs(d["diff_mittel_v"]) > 3.0:
                auffaellig.append("Shelly %s: Spannung im Mittel %+.1f V gegen den Zähler" % (ph, d["diff_mittel_v"]))
            if d["mittel_v"] is not None:
                teile.append(shelly_spannung_text(ph, d))
        shelly_kurz = " | Shelly-Spannung " + "; ".join(teile) if teile else ""
    sp_kurz = ""
    if spannung:
        for i, ph in enumerate(spannung["phasen"], 1):
            aussen = ph["unter_207_v"] + ph["ueber_253_v"]
            if aussen >= 60:
                auffaellig.append("Netzspannung L%d: %d Messpunkte außerhalb 207..253 V" % (i, aussen))
        if spannung["unsymmetrie_ueber_2_prozent_anteil"] > 0.05:
            auffaellig.append("Spannungsunsymmetrie über 2 %% an %.0f %% der Zeit (Spitze %.1f %%)" % (100 * spannung["unsymmetrie_ueber_2_prozent_anteil"], spannung["unsymmetrie_max_prozent"]))
        sp_kurz = " | Netzspannung " + "; ".join("L%d %.0f-%.0f V (Ø %.0f)" % (i, ph["min_v"], ph["max_v"], ph["mittel_v"]) for i, ph in enumerate(spannung["phasen"], 1))             + ", Unsymmetrie Ø %.1f %% (Spitze %.1f %%)" % (spannung["unsymmetrie_mittel_prozent"], spannung["unsymmetrie_max_prozent"])
        st = spannung.get("zaehlerstaende")
        if st:
            sp_kurz += " | Zähler: Bezug %.2f kWh, Einspeisung %.2f kWh (Stand Ende: %.1f / %.1f kWh)" % (st["bezug_kwh"], st["einspeisung_kwh"], st["ende"]["bezug_gesamt_kwh"], st["ende"]["einspeisung_gesamt_kwh"])
    la_kurz = ""
    if last_schatten:
        la_kurz = " | Lastautomatik (Schatten): %s, hätte %dx eingeschaltet (%.2f kWh), Überschuss max. %s W, Akku %s-%s %%" % (
            ", ".join("%s %d min" % kv for kv in sorted(last_schatten["zustaende_min"].items(), key=lambda kv: -kv[1])[:3]), last_schatten["haette_geschaltet"],
            last_schatten["virtuelle_kwh"], last_schatten["ueberschuss_max_w"], last_schatten["soc_min"], last_schatten["soc_max"])
    text = "Tagesbericht %s: %s | frei %.1f GB | %s%s" % (a.tag, ", ".join("%s %d/%d" % (k, v["resp"], v["req"]) for k, v in sorted(cap.items())),
                                                        frei / 1e9, ("AUFFÄLLIG: " + "; ".join(auffaellig)) if auffaellig else "keine Auffälligkeiten",
                                                        (" | RS485 gegen Dongle: " + "; ".join(kurz)) if kurz else "") + sp_kurz + usb_kurz + shelly_kurz + la_kurz
    print(text)
    try:
        subprocess.run(["logger", "-t", "emm-tagesbericht", text], check=False)
        if frei < 3e9:
            subprocess.run(["logger", "-t", "emm-tagesbericht", "-p", "user.warning", "WENIG SPEICHER: nur %.1f GB frei" % (frei / 1e9)], check=False)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
