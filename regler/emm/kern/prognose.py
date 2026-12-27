"""PV-Prognose je Eingang aus der Wetterprognose (Open-Meteo, ohne Schlüssel), mit Aufzeichnung und Abgleich gegen den echten Ertrag.

Je Eingang (Neigung und Ausrichtung aus den Einstellungen) wird die Strahlung auf die geneigte Fläche (GTI, W/m²) abgerufen und daraus die Leistung
berechnet: P = kWp × GTI/1000 × PR × Temperaturfaktor × (1 − Verschattung), je Wechselrichter begrenzt auf dessen AC-Leistung.
Die Werte von Open-Meteo sind Mittel der VORANGEHENDEN Stunde (der Wert zu 12:00 gilt für 11:00 bis 12:00).
Nach außen gehen nur Breite und Länge (auf 0,01 Grad gerundet, siehe Einstellungen). Der Abruf ist lesend, es wird nichts an die Anlage gesendet.

Ausgabe in `<Daten>/bericht/`: `prognose_aktuell.json` (letzter Abruf), `prognose_<Tag>.jsonl` (jeder Abruf des Tages), `prognose_abgleich.jsonl`
(je Tag erwarteter und gemessener Ertrag je Wechselrichter).
"""
import datetime
import glob
import gzip
import json
import os
import time
import urllib.parse
import urllib.request

from emm.kern import archivdb
from emm.kern import speicherorte
from emm.kern import anlage, modell, sonne
from emm.kern import treiberregister
from emm.kern.treiber_schnittstelle import zeile_zeit

BASIS_URL = "https://api.open-meteo.com/v1/forecast"        # in Tests änderbar
PR_STANDARD = 0.88              # Systemwirkungsgrad ohne Temperatur (Wechselrichter, Leitungen, Verschmutzung), wird später aus dem Abgleich gelernt
TEMP_KOEFFIZIENT = -0.0035      # je Kelvin Zellentemperatur über 25 Grad
AC_GRENZE_W = {"hybrid": 8000.0, "pro": 15000.0, "mic": 5000.0}      # Rückfall; maßgeblich ist `nennleistung_w` des Wechselrichters in der Anlage
ABRUF_ALLE_S = 3 * 3600


def _om_azimut(kompass_grad):
    """Kompassrichtung (0 Nord, 90 Ost, 180 Süd, 270 West) in die Zählung von Open-Meteo (0 Süd, -90 Ost, 90 West)."""
    return ((kompass_grad - 180.0 + 180.0) % 360.0) - 180.0


def _epoch(zeit_iso):
    dt = datetime.datetime.fromisoformat(zeit_iso)
    return dt.replace(tzinfo=sonne.ORTSZEIT).timestamp()


def abrufen(breite, laenge, neigung, azimut_kompass, tage=5, basis=None, timeout=20):
    """Ein Abruf für eine Ausrichtung. Gibt {"zeiten", "gti", "wolken", "temp"} (Listen gleicher Länge) zurück."""
    p = {"latitude": breite, "longitude": laenge, "hourly": "global_tilted_irradiance,cloud_cover,temperature_2m", "tilt": neigung,
         "azimuth": _om_azimut(azimut_kompass), "timezone": "Europe/Berlin", "forecast_days": tage}
    with urllib.request.urlopen((basis or BASIS_URL) + "?" + urllib.parse.urlencode(p), timeout=timeout) as r:
        h = json.loads(r.read().decode("utf-8"))["hourly"]
    return {"zeiten": [_epoch(x) for x in h["time"]], "gti": [x or 0.0 for x in h["global_tilted_irradiance"]],
            "wolken": h.get("cloud_cover") or [None] * len(h["time"]), "temp": h.get("temperature_2m") or [10.0] * len(h["time"])}


def leistung_w(kwp, gti, temp, verschattung_prozent=0.0, pr=PR_STANDARD):
    zelle = (temp if temp is not None else 10.0) + 0.025 * gti                # grobe Zellentemperatur
    faktor = max(0.5, 1.0 + TEMP_KOEFFIZIENT * (zelle - 25.0))
    return max(0.0, kwp * 1000.0 * gti / 1000.0 * pr * faktor * (1.0 - verschattung_prozent / 100.0))


def profil_prozent(profil, hoehe, azimut):
    """Verschattung in Prozent aus einem Profil nach Sonnenrichtung (Reihen hintereinander, gegenseitige Verschattung).
    `profil` = {"punkte": [[azimut_grad, prozent], ...], "hoehe_voll": 17, "hoehe_null": 35}. Zwischen den Punkten wird linear gerechnet, außerhalb
    gilt der Randwert. Bis `hoehe_voll` (Sonnenhöhe in Grad) gilt das Profil voll, bis `hoehe_null` läuft es linear auf 0 aus (hohe Sonne wirft
    kaum Schatten auf die nächste Reihe). Ohne gültiges Profil: 0."""
    if not profil or not profil.get("punkte"):
        return 0.0
    pts = sorted((float(a), float(x)) for a, x in profil["punkte"])
    az = float(azimut)
    if az <= pts[0][0]:
        pct = pts[0][1]
    elif az >= pts[-1][0]:
        pct = pts[-1][1]
    else:
        pct = pts[-1][1]
        for (a1, x1), (a2, x2) in zip(pts, pts[1:]):
            if a1 <= az <= a2:
                pct = x1 + (x2 - x1) * ((az - a1) / (a2 - a1) if a2 > a1 else 0.0)
                break
    voll, null = float(profil.get("hoehe_voll", 17.0)), float(profil.get("hoehe_null", 35.0))
    if hoehe <= voll:
        faktor = 1.0
    elif hoehe >= null or null <= voll:
        faktor = 0.0
    else:
        faktor = (null - hoehe) / (null - voll)
    return max(0.0, min(100.0, pct * faktor))


def verschattung_je_stunde(e, zeiten, breite, laenge):
    """Verschattung (Prozent) je Stunde für einen Eingang: fester Wert `verschattung_prozent` und Profil (falls vorhanden) zusammen.
    Die Werte von Open-Meteo sind Mittel der vorangehenden Stunde, die Sonnenstellung gilt für die Stundenmitte."""
    fest = float(e.get("verschattung_prozent") or 0.0)
    profil = e.get("verschattung_profil")
    if not profil:
        return [fest] * len(zeiten)
    out = []
    for t in zeiten:
        mitte = datetime.datetime.fromtimestamp(t - 1800, sonne.ORTSZEIT)
        hoehe, az = sonne._stand(mitte, breite, laenge)
        pp = profil_prozent(profil, hoehe, az)
        out.append(100.0 * (1.0 - (1.0 - fest / 100.0) * (1.0 - pp / 100.0)))
    return out


def berechnen(daten, abruf_fn=None, t=None, pr=PR_STANDARD):
    """Holt die Prognose für alle belegten Eingänge und berechnet die Leistung je Eingang, je Wechselrichter und gesamt."""
    a = anlage.lade(daten)
    b, l = a["standort"]["breite"], a["standort"]["laenge"]
    if b is None or l is None:
        raise ValueError("Der Standort fehlt in den Einstellungen")
    abruf_fn = abruf_fn or abrufen
    cache = {}
    eingaenge, zeiten, wolken = [], None, None
    for w in a["wechselrichter"]:
        for e in w["eingaenge"]:
            if not e.get("belegt") or None in (e.get("module"), e.get("modul_wp"), e.get("neigung_grad"), e.get("azimut_grad")):
                continue
            key = (round(float(e["neigung_grad"])), round(float(e["azimut_grad"])))
            if key not in cache:
                cache[key] = abruf_fn(b, l, key[0], key[1])
            r = cache[key]
            zeiten = zeiten or r["zeiten"]
            wolken = wolken or r["wolken"]
            kwp = e["module"] * e["modul_wp"] / 1000.0
            sh = verschattung_je_stunde(e, r["zeiten"], b, l)
            eingaenge.append({"wr": w["name"], "art": w["art"], "nr": e["nr"], "kwp": round(kwp, 3), "neigung": key[0], "azimut": key[1],
                              "gti": [round(x, 1) for x in r["gti"]],
                              "w": [round(leistung_w(kwp, g, tp, v, pr)) for g, tp, v in zip(r["gti"], r["temp"], sh)]})
    if not eingaenge:
        raise ValueError("Keine vollständig eingestellten Eingänge")
    n = len(zeiten)
    wr_w = {}
    for e in eingaenge:
        s = wr_w.setdefault(e["wr"], {"art": e["art"], "w": [0.0] * n})
        s["w"] = [x + y for x, y in zip(s["w"], e["w"])]
    nenn = {w["name"]: w.get("nennleistung_w") for w in a["wechselrichter"]}
    for name, s in wr_w.items():
        grenze = float(nenn.get(name) or AC_GRENZE_W.get(s["art"], 1e9))
        s["w"] = [round(min(x, grenze)) for x in s["w"]]
    gesamt = [round(sum(s["w"][i] for s in wr_w.values())) for i in range(n)]
    return {"abruf": t if t is not None else time.time(), "quelle": "open-meteo", "pr": pr, "zeiten": zeiten, "wolken": wolken, "eingaenge": eingaenge,
            "wr_w": {k: v["w"] for k, v in wr_w.items()}, "gesamt_w": gesamt}


def _pfade(daten):
    d = os.path.join(daten, "bericht")
    return d, os.path.join(d, "prognose_aktuell.json")


def speichern(daten, p):
    d, aktuell = _pfade(daten)
    os.makedirs(d, exist_ok=True)
    tmp = aktuell + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(p, f, ensure_ascii=False)
    os.replace(tmp, aktuell)
    tag = datetime.datetime.fromtimestamp(p["abruf"], sonne.ORTSZEIT).date().isoformat()
    with open(os.path.join(d, "prognose_%s.jsonl" % tag), "a", encoding="utf-8") as f:
        f.write(json.dumps(p, ensure_ascii=False) + "\n")


def aktuell_lesen(daten):
    try:
        with open(_pfade(daten)[1], "r", encoding="utf-8") as f:
            p = json.load(f)
    except (OSError, ValueError):
        return None
    p["alter_s"] = round(time.time() - p.get("abruf", 0))
    return p


def tagessumme(p, tag):
    """(kWh, Spitze W, Zeit der Spitze) der Gesamtprognose für einen Tag. Der Wert zu Stunde h gilt für die Stunde davor, also h-1 bis h."""
    kwh, spitze, zs = 0.0, 0.0, None
    for t, w in zip(p["zeiten"], p["gesamt_w"]):
        dt = datetime.datetime.fromtimestamp(t - 1, sonne.ORTSZEIT)          # eine Sekunde zurück: 00:00 gehört noch zum Vortag
        if dt.date().isoformat() != tag:
            continue
        kwh += w / 1000.0
        if w > spitze:
            spitze, zs = w, t
    return round(kwh, 2), round(spitze), zs


def leistung_bei(p, t):
    """Erwartete Gesamtleistung (W) zum Zeitpunkt `t`: der Wert der Stunde, die `t` enthält (er gilt für die Stunde davor)."""
    for te, w in zip(p["zeiten"], p["gesamt_w"]):
        if te - 3600 < t <= te:
            return float(w)
    return 0.0


def rest_kwh(p, t_von, t_bis):
    """Erwartete Energie (kWh) der Gesamtprognose zwischen `t_von` und `t_bis`, stundenanteilig."""
    kwh = 0.0
    for te, w in zip(p["zeiten"], p["gesamt_w"]):
        a, b = max(te - 3600, t_von), min(te, t_bis)
        if b > a:
            kwh += w / 1000.0 * (b - a) / 3600.0
    return kwh


def faktor_aus_abgleich(daten, tage=7, unten=0.2, oben=1.2):
    """Mittelwert (Median) des Verhältnisses gemessen/erwartet der letzten Tage, oder None ohne Daten."""
    v = sorted(z["gesamt"]["verhaeltnis"] for z in abgleich_lesen(daten, tage)
               if z.get("gesamt") and z["gesamt"].get("verhaeltnis") is not None and z["gesamt"].get("erwartet_kwh", 0) >= 2.0)
    if not v:
        return None
    m = v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2.0
    return max(unten, min(oben, m))

# --- Korrektur nach Wetterklasse -----------------------------------------------------------------------------------------------
# Die Strahlung von Open-Meteo trifft bei dichter Bewölkung schlecht (am 3. und 4.12. bei 100 % Wolken: 79 % und 37 % des erwarteten Ertrags, real beide
# Tage 5,4 bis 5,5 kWh). Darum wird der Abgleich nach Wetterklasse getrennt gelernt: mittlere Bewölkung 8 bis 15 Uhr des Tages.
KLASSEN = (("klar", 0.0), ("wechselhaft", 35.0), ("bedeckt", 80.0))      # ab dieser mittleren Bewölkung (Prozent)
KLASSEN_VORLAST_KWH = 5.0                                               # so viel „Erwartung“ zieht die Klasse zum Gesamtmittel (wenige Tage geben keine Extreme)


def wolken_mittel(p, tag, von=8, bis=15):
    """Mittlere Bewölkung (Prozent) der Stunden `von` bis `bis` (Stundenindex wie bei der Messung) für `tag` aus einer Prognose, sonst None."""
    werte = []
    for t, x in zip(p.get("zeiten") or [], p.get("wolken") or []):
        dt = datetime.datetime.fromtimestamp(t - 1, sonne.ORTSZEIT)
        if x is not None and dt.date().isoformat() == tag and von <= dt.hour <= bis:
            werte.append(float(x))
    return sum(werte) / len(werte) if werte else None


def klasse_aus_wolken(wolken):
    if wolken is None:
        return None
    k = KLASSEN[0][0]
    for name, ab in KLASSEN:
        if wolken >= ab:
            k = name
    return k


def _klasse_des_tages(daten, z):
    """Wetterklasse eines Abgleich-Eintrags: gespeichert, sonst aus der ersten Prognose des Tages."""
    if z.get("klasse"):
        return z["klasse"]
    for pz in _zeilen(os.path.join(_pfade(daten)[0], "prognose_%s.jsonl" % z.get("tag"))):
        return klasse_aus_wolken(wolken_mittel(pz, z["tag"]))
    return None


def faktor_je_klasse(daten, klasse, tage=14, unten=0.2, oben=1.2):
    """Gelernter Faktor (gemessen/erwartet) für eine Wetterklasse aus den letzten `tage` Abgleichen: Energiesummen der Tage dieser Klasse, mit
    einer Vorlast aus dem Gesamtmittel (wenige Tage geben keine Extreme). Rückgabe (Faktor, Anzahl Tage der Klasse) oder (None, 0) ohne Daten."""
    ok = [z for z in abgleich_lesen(daten, tage) if z.get("gesamt") and z["gesamt"].get("erwartet_kwh", 0) >= 2.0]
    if not ok:
        return None, 0
    e_alle = sum(z["gesamt"]["erwartet_kwh"] for z in ok)
    g_alle = sum(z["gesamt"]["gemessen_kwh"] for z in ok)
    mittel = g_alle / e_alle
    gleiche = [z for z in ok if klasse and _klasse_des_tages(daten, z) == klasse]
    e = sum(z["gesamt"]["erwartet_kwh"] for z in gleiche)
    g = sum(z["gesamt"]["gemessen_kwh"] for z in gleiche)
    f = (g + KLASSEN_VORLAST_KWH * mittel) / (e + KLASSEN_VORLAST_KWH)
    return max(unten, min(oben, f)), len(gleiche)


def korrektur(daten, p):
    """Korrigierte Tagessummen für alle Tage der Prognose: {tag: {"klasse", "wolken", "faktor", "tage_klasse", "roh_kwh", "kwh"}}."""
    tage = []
    for t in p.get("zeiten") or []:
        k = datetime.datetime.fromtimestamp(t - 1, sonne.ORTSZEIT).date().isoformat()
        if k not in tage:
            tage.append(k)
    out = {}
    for tag in tage:
        roh = tagessumme(p, tag)[0]
        wolken = wolken_mittel(p, tag)
        if wolken is None:
            continue                                            # Tag nur angeschnitten (zum Beispiel der Vortag um Mitternacht)
        klasse = klasse_aus_wolken(wolken)
        f, n = faktor_je_klasse(daten, klasse)
        out[tag] = {"klasse": klasse, "wolken": None if wolken is None else round(wolken), "faktor": None if f is None else round(f, 2), "tage_klasse": n,
                    "roh_kwh": roh, "kwh": None if f is None else round(roh * f, 1)}
    return out


def faktor_heute(daten, p, tag=None):
    """Faktor für die Lastautomatik: gelernt für die Wetterklasse des heutigen Tages (aus der aktuellen Prognose), sonst das alte Mittel der letzten Tage."""
    if p:
        tag = tag or datetime.datetime.now(sonne.ORTSZEIT).date().isoformat()
        f, n = faktor_je_klasse(daten, klasse_aus_wolken(wolken_mittel(p, tag)))
        if f is not None:
            return f
    return faktor_aus_abgleich(daten)


# --- Abgleich mit dem echten Ertrag -----------------------------------------------------------------------------------------

def _zeilen(pfad):
    for fn in (pfad, pfad + ".gz"):
        if os.path.exists(fn):
            with (gzip.open(fn, "rt", encoding="utf-8") if fn.endswith(".gz") else open(fn, "r", encoding="utf-8")) as f:
                for z in f:
                    try:
                        yield json.loads(z)
                    except ValueError:
                        continue
            return


def _roh(daten, art, tag):
    """Alle Zeilen der Rohdateien eines Geräts an einem Tag."""
    for pfad in speicherorte.dateien(daten, art, tag):
        yield from _zeilen(pfad[:-3] if pfad.endswith(".gz") else pfad)


# Wie die PV-Leistung einer Bauart aus einer Zeile ihrer Abfragedatei gelesen wird. Eine Bauart ohne Eintrag hat keine gemessene Leistung (None),
# sie verursacht keinen Fehler; ein neues Gerät bekommt hier seinen Eintrag (später aus dem Geräteprofil).
def _pv_aus_zeile(art):
    """Funktion `zeile -> W` der Bauart (PV-Leistung aus dem Treiber im Register) oder `None`, wenn es keinen Treiber gibt."""
    t = treiberregister.treiber_fuer(art)
    return (lambda z: t.leistung_w(z, "pv_w")) if t else None


def _rs485_ab(art):
    """Davor gibt es nur Dongle-Werte (alte Tage); Bauarten ohne Eintrag lasen schon immer über RS485."""
    return treiberregister.rs485_ab(art)


def gemessen_je_stunde(daten, tag):
    """Mittlere gemessene PV-Leistung je Stunde (Stundenindex 0 bis 23, gilt für Stunde h bis h+1) je Wechselrichterart aus den Aufzeichnungen.
    Welche Bauarten gelesen werden, steht in der Anlage; für jede gibt es einen Treiber im Register."""
    arten = [x for x in modell.arten_der_anlage(anlage.lade(daten)) if _pv_aus_zeile(x) is not None]
    summe = {k: [0.0] * 24 for k in arten}
    anzahl = {k: [0] * 24 for k in arten}
    # Alte Tage (vor dem 2026-12-05 09:42): PRO und MIC nur aus den Dongle-Werten, nur Geschichte
    for z in _roh(daten, "dongle_ac", tag):
        if not z.get("ok") or _rs485_ab(z.get("dev")) is None or z.get("dev") not in summe:
            continue
        w = z.get("pv_w") if z.get("pv_w") is not None else z.get("ac_w")
        if w is None:
            continue
        if datetime.datetime.fromisoformat(z["t"]).timestamp() >= _rs485_ab(z["dev"]):
            continue
        h = datetime.datetime.fromisoformat(z["t"]).hour
        summe[z["dev"]][h] += w
        anzahl[z["dev"]][h] += 1
    for art in arten:
        ab = _rs485_ab(art)
        pv = _pv_aus_zeile(art)
        for z in _roh(daten, art, tag):
            w = pv(z)
            if w is None:
                continue
            t = zeile_zeit(z) if ab is not None else None
            if ab is not None and t < ab:
                continue
            h = datetime.datetime.fromtimestamp(t).hour if t is not None else datetime.datetime.fromisoformat(z["t"]).hour
            summe[art][h] += w
            anzahl[art][h] += 1
    erg = {k: [(summe[k][h] / anzahl[k][h]) if anzahl[k][h] else None for h in range(24)] for k in summe}
    for art in arten:                                              # ohne (vollständige) Rohwerte zählen die 5-Minuten-Werte des Archivs
        if None in erg[art]:
            aus_archiv = _stunden_aus_archiv(daten, tag, art)
            erg[art] = [a if a is not None and aus_archiv[h][1] <= 1 else (aus_archiv[h][0] if aus_archiv[h][0] is not None else a) for h, a in enumerate(erg[art])]
    return erg


def _stunden_aus_archiv(daten, tag, art):
    """Je Stunde (mittlere PV-Leistung oder None, Zahl der 5-Minuten-Fenster)."""
    summe, anzahl = [0.0] * 24, [0] * 24
    for t, _, w in archivdb.werte(daten, tag, art):
        if "pv_w" in w:
            x = w["pv_w"][0]
        elif art + "_pv1_w" in w:
            x = w[art + "_pv1_w"][0] + w.get(art + "_pv2_w", [0])[0]
        else:
            continue
        h = datetime.datetime.fromtimestamp(t).hour
        summe[h] += max(x, 0)
        anzahl[h] += 1
    return [(summe[h] / anzahl[h] if anzahl[h] else None, anzahl[h]) for h in range(24)]


def _art_aus_name(name, art_von):
    """Älteren Prognosen fehlt der heutige Anlagenname (zum Beispiel 'Hybrid 8 kW' statt 'X3-Hybrid G4 8 kW'): Art dann am Namen erkennen."""
    n = name.lower()
    for art in ("pro", "mic", "hybrid"):               # pro zuerst: 'X3-HYB-G4 PRO' enthält nur 'hyb'
        if art in n:
            return art
    return None


def abgleich(daten, tag, p=None):
    """Erwarteter und gemessener Ertrag (kWh) je Wechselrichter für `tag`.
    Als Prognose gilt die ERSTE Prognose des Tages (kennt den Vormittag noch nicht), sonst die letzte vom Vortag (die zwei Tage vorausschaut)."""
    if p is None:
        for z in _zeilen(os.path.join(_pfade(daten)[0], "prognose_%s.jsonl" % tag)):
            p = z
            break
        if p is None:
            vortag = (datetime.date.fromisoformat(tag) - datetime.timedelta(days=1)).isoformat()
            for z in _zeilen(os.path.join(_pfade(daten)[0], "prognose_%s.jsonl" % vortag)):
                p = z
    if p is None:
        return None
    gem = gemessen_je_stunde(daten, tag)
    a = anlage.lade(daten)
    art_von = {w["name"]: w["art"] for w in a["wechselrichter"]}
    erg = {"tag": tag, "abruf": p["abruf"], "wechselrichter": {}}
    wm = wolken_mittel(p, tag)
    if wm is not None:
        erg["wolken_mittel"], erg["klasse"] = round(wm), klasse_aus_wolken(wm)
    for name, w in p["wr_w"].items():
        erw, mess, n = 0.0, 0.0, 0
        art = art_von.get(name) or _art_aus_name(name, art_von)
        for t, x in zip(p["zeiten"], w):
            dt = datetime.datetime.fromtimestamp(t - 1, sonne.ORTSZEIT)
            if dt.date().isoformat() != tag:
                continue
            m = gem.get(art, [None] * 24)[dt.hour]
            erw += x / 1000.0
            if m is not None:
                mess += m / 1000.0
                n += 1
        erg["wechselrichter"][name] = {"erwartet_kwh": round(erw, 2), "gemessen_kwh": round(mess, 2), "stunden_mit_messung": n,
                                       "verhaeltnis": round(mess / erw, 2) if erw > 0.05 else None}
    e = sum(v["erwartet_kwh"] for v in erg["wechselrichter"].values())
    g = sum(v["gemessen_kwh"] for v in erg["wechselrichter"].values())
    erg["gesamt"] = {"erwartet_kwh": round(e, 2), "gemessen_kwh": round(g, 2), "verhaeltnis": round(g / e, 2) if e > 0.05 else None}
    return erg


def abgleich_speichern(daten, tag):
    erg = abgleich(daten, tag)
    if erg is None:
        return None
    d = _pfade(daten)[0]
    os.makedirs(d, exist_ok=True)
    pfad = os.path.join(d, "prognose_abgleich.jsonl")
    bestehend = [z for z in _zeilen(pfad) if z.get("tag") != tag]
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for z in bestehend + [erg]:
            f.write(json.dumps(z, ensure_ascii=False) + "\n")
    os.replace(tmp, pfad)
    return erg


def abgleich_lesen(daten, anzahl=7):
    return list(_zeilen(os.path.join(_pfade(daten)[0], "prognose_abgleich.jsonl")))[-anzahl:]


def main(args):
    import argparse
    ap = argparse.ArgumentParser(prog="emm prognose")
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    ap.add_argument("--einmal", action="store_true", help="Ein Abruf, Ausgabe der Tagessumme, schreibt die Dateien")
    a = ap.parse_args(args)

    def lauf_einmal():
        p = berechnen(a.daten)
        speichern(a.daten, p)
        heute = datetime.datetime.now(sonne.ORTSZEIT).date().isoformat()
        return p, tagessumme(p, heute)
    if a.einmal:
        p, (kwh, spitze, zs) = lauf_einmal()
        print("Heute erwartet: %.1f kWh, Spitze %d W um %s" % (kwh, spitze, datetime.datetime.fromtimestamp(zs, sonne.ORTSZEIT).strftime("%H:%M") if zs else "-"))
        return 0
    print("Prognose-Dienst: Abruf alle %d Stunden, Abgleich um 23:50" % (ABRUF_ALLE_S // 3600), flush=True)
    letzter, abgleich_tag = 0.0, None
    while True:
        try:
            now = datetime.datetime.now(sonne.ORTSZEIT)
            if time.time() - letzter >= ABRUF_ALLE_S:
                p, s = lauf_einmal()
                letzter = time.time()
                print("Abruf ok, heute erwartet %.1f kWh" % s[0], flush=True)
            if now.hour == 23 and now.minute >= 50 and abgleich_tag != now.date().isoformat():
                abgleich_speichern(a.daten, now.date().isoformat())
                abgleich_tag = now.date().isoformat()
                gestern = (now.date() - datetime.timedelta(days=1)).isoformat()
                abgleich_speichern(a.daten, gestern)               # holt Lücken nach (zum Beispiel nach einem Neustart)
        except Exception as ex:                                       # der Dienst darf nie abstürzen, bei Fehlern wird später erneut versucht
            print("Fehler:", type(ex).__name__, ex, flush=True)
            letzter = time.time() - ABRUF_ALLE_S + 600             # in 10 Minuten wieder
        time.sleep(300)
