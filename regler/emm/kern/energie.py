"""Aus den Messverläufen eines Tages: Leistungsfluss je Zeitpunkt, Tagessummen und Tageskurve. Genutzt von Oberfläche und Archiv-Dienst."""
import bisect
import datetime
import json
import os

from emm.kern import anlage
from emm.kern import geraeteregister
from emm.kern import modell
from emm.kern import treiberregister
from emm.kern import wiedergabe as w


def _letzter(liste, t, max_alter, ts=None):
    """Letzter Wert (t_i, wert) mit t_i <= t und nicht älter als max_alter, sonst None. `ts`: die Zeiten der Liste, wenn schon berechnet."""
    if ts is None:
        ts = [x[0] for x in liste]
    i = bisect.bisect_right(ts, t) - 1
    if i < 0 or t - ts[i] > max_alter:
        return None
    return liste[i][1]


def _punkt_geraete(m, ac_w, shelly_w=0.0):
    """Leistungsfluss aus einer Hybrid-Messung und den AC-Leistungen der übrigen Wechselrichter (W, `ac_w`: Bauart -> W oder None) sowie dem Shelly.
    Vorzeichen: Netz + = Einspeisung, Akku + = Laden. „pro“ und „mic“ stehen immer im Ergebnis (None, wenn es das Gerät nicht gibt), weil die Oberfläche
    sie so liest."""
    summe_ac = 0.0
    pv = m.pv_w                                      # Reihenfolge der Summanden wie bisher (gleiche Rundung)
    for x in ac_w.values():
        summe_ac += x or 0.0
        pv += x or 0.0
    shelly = shelly_w or 0.0
    netz = m.netz_w if m.netz_w is not None else 0.0
    haus = max(0.0, summe_ac + shelly + m.ac_w - netz)
    p = {"pv": round(pv + shelly), "shelly": round(shelly), "haus": round(haus), "netz": round(netz), "akku": round(m.bat_w), "soc": m.soc,
         "hybrid": round(m.ac_w)}
    for art, x in ac_w.items():
        p[art] = round(x or 0.0)
    p.setdefault("pro", None)
    p.setdefault("mic", None)
    return p


def _punkt(m, pro_w, mic_w, shelly_w=0.0):
    """Wie `_punkt_geraete` für PRO und MIC (die Ausstattung der Referenzanlage)."""
    return _punkt_geraete(m, {"pro": pro_w, "mic": mic_w}, shelly_w)


def _rollen_karte(daten):
    """Rollen je Bauart für die Summen aus `anlage.json` (Feld `rollen`, Feld `in_summen = false` schließt aus) oder die Standardrolle (unbekannte Bauart eines Wechselrichter-Eintrags: Erzeuger); ohne
    lesbare Anlage gelten die Standardrollen der festen Bauarten (Hybrid, PRO, MIC, Shelly, Zähler, Lasten)."""
    fehlt = True
    try:
        anl = anlage.lade(daten) if daten is not None else {}
        eintraege = {x.get("art"): x for x in anl.get("wechselrichter", [])}
        fehlt = not anl or bool(anl.get("_fehlt"))                 # ohne Anlagendatei gelten die Standardrollen
    except Exception:
        eintraege = {}
    wr_arten = treiberregister.wechselrichter_arten()
    karte = {art: modell.summen_rollen(art, eintraege.get(art)) for art in wr_arten + tuple(w.GEMESSENE_ERZEUGER) + ("zaehler", "lasten")}
    if not fehlt:
        for art in wr_arten + tuple(w.GEMESSENE_ERZEUGER):    # gibt es das Gerät in der Anlage nicht, hat es keine Rolle (Anlage ohne Hybrid)
            if art not in eintraege:
                karte[art] = ()
    for art, e in eintraege.items():
        if isinstance(art, str) and art not in karte:
            karte[art] = modell.summen_rollen(art, e)
    return karte


def _gemessene_rollen(karte):
    """Rollen der gemessenen Erzeuger (ihre Leistung kommt als eine Summe, `shelly_w`): die Rollen der Bauart Shelly und die der Bauart Modbus-Zähler zusammen. Eine Anlage nur mit
    Modbus-Zählern als Erzeuger (ohne Shelly-Eintrag) hat sonst keine Erzeuger-Rolle, und Solar und Haus blieben 0."""
    rollen = []
    for art in tuple(w.GEMESSENE_ERZEUGER):
        rollen.extend(r for r in karte.get(art, ()) if r not in rollen)
    return tuple(rollen)


def _geraeteliste(karte, m, ac_w, shelly_w, online=None):
    """Die Geräte der Anlage im einheitlichen Modell (modell.py) aus der Hybrid-Messung `m` und den AC-Leistungen `ac_w` (Bauart -> W).
    `online`: Bauart -> bool; ohne Angabe gelten alle als online (Verläufe)."""
    on = (lambda k: True) if online is None else (lambda k: online[k])
    liste = [modell.geraet("hybrid", "hybrid", on("hybrid"), ac_w=m.ac_w, pv_w=m.pv_w, akku_w=m.bat_w, soc=m.soc, rollen=karte["hybrid"])]
    for art, x in ac_w.items():
        liste.append(modell.geraet(art, art, on(art), ac_w=x, pv_w=x, rollen=karte.get(art, modell.rollen_von(art, {}))))
    return liste


def _akkus_vorbereiten(v):
    """Verläufe der Akkus hinter einem Gateway für die Abfrage je Zeitpunkt: `{Name: (Zeiten, [(t, (W, SOC))])}` (einmal je Berechnung, nicht je Punkt)."""
    return {n: ([x[0] for x in l], [(x[0], (x[1], x[2])) for x in l]) for n, l in (getattr(v, "akku_gx", None) or {}).items()}


def _akkus_zum_zeitpunkt(vorb, t):
    """Akkus hinter einem Gateway zum Zeitpunkt `t`: `[{"name", "w", "soc"}]` (Wert höchstens 120 s alt; ein Akku ohne Wert zu dieser Zeit fehlt)."""
    erg = []
    for name, (ts, liste) in vorb.items():
        x = _letzter(liste, t, 120, ts)
        if x is not None:
            erg.append({"name": name, "w": x[0], "soc": x[1]})
    return erg


def _akku_kapazitaeten(daten):
    """{Name: kWh} der Akkus hinter einem Gateway, für den nach Größe gewichteten Gesamt-Ladestand; ohne lesbare Angaben leer."""
    try:
        return {a.get("name"): a.get("kapazitaet_kwh") for a in geraeteregister.akku_paket(daten)["akkus"] if a.get("kapazitaet_kwh")}
    except Exception:
        return {}


def _soc_gesamt(akkus, kap, sonst):
    """Gesamt-Ladestand wie in der Übersicht: nach Größe gewichtet, wenn jeder Akku Ladestand und Größe hat, sonst `sonst`."""
    if sonst is None or not akkus or not all(a["soc"] is not None and kap.get(a["name"]) for a in akkus):
        return sonst
    return round(sum(a["soc"] * kap[a["name"]] for a in akkus) / sum(kap[a["name"]] for a in akkus), 1)


def _punkt_rollen(rollen, m, ac_w, shelly_w=0.0, lasten_w=None, akkus=None):
    """Wie `_punkt_geraete` (für Tageskurven und Tagessummen, ohne Offline-Behandlung: fehlende Werte zählen 0), aber Solar, Haus, Netz, Akku und SOC werden
    über die Rollen der Geräte gebildet (modell.py) statt über feste Gerätenamen. `ac_w`: Bauart -> W. Mit `lasten_w` werden die Lasten vom Haus abgezogen."""
    p = _punkt_geraete(m, ac_w, shelly_w)
    liste = _geraeteliste(rollen, m, ac_w, shelly_w)
    liste.append(modell.geraet("shelly", "shelly", True, ac_w=shelly_w, pv_w=shelly_w, rollen=_gemessene_rollen(rollen)))
    liste.append(modell.geraet("netz", "zaehler", True, netz_w=m.netz_w if m.netz_w is not None else 0.0, rollen=rollen["zaehler"]))
    if lasten_w is not None:
        liste.append(modell.geraet("lasten", "lasten", True, last_w=lasten_w, rollen=rollen["lasten"]))
    for a in akkus or []:                                      # Akkus hinter einem Gateway: dieselbe Rolle Speicher wie der Akku des Hybrids
        liste.append(modell.geraet("akku:%s" % a["name"], "akku", True, akku_w=a["w"], soc=a["soc"], rollen=("speicher",), akku_ac=True))
    sm = modell.summen(liste)
    p["pv"], p["haus"], p["akku"], p["soc"], p["netz"] = sm["pv"], sm["haus"], sm["akku"], sm["soc"], sm["netz"]
    return p


def _summen_namen(v):
    """Namen der Tagessummen: Referenzanlage (PRO und MIC stehen immer darin) plus die Bauarten aus den Verläufen."""
    arten = sorted(set(v.ac) | set(treiberregister.standard_ac_arten()))
    return arten, ["produktion", "hybrid", *arten, "shelly", "einspeisung", "bezug", "haus", "akku_laden", "akku_entladen"]


def _beitraege(v, max_luecke_s=30.0, rollen=None):
    """(Zeit, {Name: kWh}, Sekunden) je Hybrid-Messung. Je Messung gilt der Wert bis zur nächsten, höchstens `max_luecke_s` Sekunden (Lücken zählen nicht mit)."""
    arten, _ = _summen_namen(v)
    rollen = rollen or _rollen_karte(None)
    mess = [(t, m) for t, m in v.hybrid if m.erreichbar]
    ts_ac = {a: [x[0] for x in v.ac.get(a, [])] for a in arten}
    ts_sh = [x[0] for x in getattr(v, "shelly_ac", [])]
    akku_vorb = _akkus_vorbereiten(v)
    for i in range(len(mess) - 1):
        t, m = mess[i]
        dt = min(mess[i + 1][0] - t, max_luecke_s)
        if dt <= 0:
            continue
        ac = {a: _letzter(v.ac.get(a, []), t, 120, ts_ac[a]) or 0.0 for a in arten}
        sh = _letzter(getattr(v, "shelly_ac", []), t, 120, ts_sh) or 0.0
        p = _punkt_rollen(rollen, m, ac, sh, None, _akkus_zum_zeitpunkt(akku_vorb, t))
        f = dt / 3600.0 / 1000.0
        b = {"produktion": p["pv"] * f, "hybrid": m.pv_w * f, "shelly": sh * f, "haus": p["haus"] * f, "einspeisung": max(p["netz"], 0) * f,
             "bezug": max(-p["netz"], 0) * f, "akku_laden": max(p["akku"] or 0, 0) * f, "akku_entladen": max(-(p["akku"] or 0), 0) * f}
        for a in arten:
            b[a] = ac[a] * f
        yield t, b, dt, p


def _summen(v, max_luecke_s=30.0, rollen=None):
    """Tagesenergien in kWh aus allen Hybrid-Messungen (volle Auflösung, damit kurze Spitzen nicht fehlen)."""
    s = {k: 0.0 for k in _summen_namen(v)[1]}
    for _, b, _, _ in _beitraege(v, max_luecke_s, rollen):
        for k, x in b.items():
            s[k] += x
    return {k: round(x, 2) for k, x in s.items()}


def _lasten_gesamt(r):
    """Gemessene Leistung aller besonderen Lasten (Shellys) in einer Protokollzeile: von uns geschaltete plus von außen eingeschaltete
    (zum Beispiel jemand per Shelly-App). Das Protokoll führt beide getrennt (`p_lasten_real_w` ohne, `p_fremd_w` die Fremdschaltung)."""
    p = r.get("p_lasten_real_w")
    if p is None:
        return None
    return float(p) + float(r.get("p_fremd_w") or 0.0)


def _lasten_verlauf(daten, tag_iso):
    """Liste (t, W) der besonderen Lasten je Protokollzeile (für die Kurve)."""
    out = []
    try:
        with open(os.path.join(daten, "bericht", "last_schatten_%s.jsonl" % tag_iso), "r", encoding="utf-8") as f:
            for zeile in f:
                try:
                    r = json.loads(zeile)
                except ValueError:
                    continue
                g = _lasten_gesamt(r)
                if r.get("t") is not None and g is not None:
                    out.append((r["t"], g))
    except OSError:
        pass
    return out


def _lasten_summe(daten, tag_iso):
    """Besondere Lasten (Shellys): Energie und Laufzeit aus dem Protokoll der Lastautomatik (je Minute die gemessene Leistung)."""
    pfad = os.path.join(daten, "bericht", "last_schatten_%s.jsonl" % tag_iso)
    kwh, min_an, vorher = 0.0, 0.0, None
    je = {}                                     # je Last: [kWh, Minuten], nur aus Zeilen, die die Einzelwerte enthalten
    try:
        with open(pfad, "r", encoding="utf-8") as f:
            for zeile in f:
                try:
                    r = json.loads(zeile)
                except ValueError:
                    continue
                t, p = r.get("t"), _lasten_gesamt(r)
                if t is None or p is None:
                    continue
                if vorher is not None:
                    dt = min(t - vorher[0], 150.0)
                    if dt > 0:
                        kwh += vorher[1] * dt / 3600.0 / 1000.0
                        if vorher[1] > 50:
                            min_an += dt / 60.0
                        for name, wv in (vorher[2] or {}).items():
                            x = je.setdefault(name, [0.0, 0.0])
                            x[0] += wv * dt / 3600.0 / 1000.0
                            if wv > 50:
                                x[1] += dt / 60.0
                lw = r.get("lasten_w")
                vorher = (t, float(p), lw if isinstance(lw, dict) else None)
    except OSError:
        return {"kwh": None, "minuten": None, "je_last": []}
    liste = sorted(({"name": n, "kwh": round(x[0], 2), "minuten": round(x[1])} for n, x in je.items()), key=lambda y: -y["kwh"])
    return {"kwh": round(kwh, 2), "minuten": round(min_an), "je_last": liste}


def _tag_berechnen(v, schritt_s=120, daten=None, tag_iso=None):
    out = []
    letzte = -1e18
    tag_iso = tag_iso or datetime.date.today().isoformat()
    lv = _lasten_verlauf(daten, tag_iso) if daten is not None else []
    lt = [x[0] for x in lv]
    rollen = _rollen_karte(daten)
    arten = sorted(set(v.ac) | set(treiberregister.standard_ac_arten()))
    ts_ac = {a: [x[0] for x in v.ac.get(a, [])] for a in arten}
    ts_sh = [x[0] for x in getattr(v, "shelly_ac", [])]
    akku_vorb = _akkus_vorbereiten(v)
    kap = _akku_kapazitaeten(daten) if daten is not None and akku_vorb else {}
    for t, m in v.hybrid:
        if t - letzte < schritt_s or not m.erreichbar:
            continue
        letzte = t
        i = bisect.bisect_right(lt, t) - 1
        last = round(lv[i][1]) if i >= 0 and t - lt[i] <= 150 else 0
        ac = {a: _letzter(v.ac.get(a, []), t, 120, ts_ac[a]) for a in arten}
        akkus = _akkus_zum_zeitpunkt(akku_vorb, t)
        p = _punkt_rollen(rollen, m, ac, _letzter(getattr(v, "shelly_ac", []), t, 120, ts_sh), last, akkus)
        out.append([round(t), p["pv"], p["haus"], p["netz"], p["akku"], _soc_gesamt(akkus, kap, p["soc"]), last])
    antwort = {"spalten": ["t", "pv", "haus", "netz", "akku", "soc", "lasten"], "daten": out, "summen": _summen(v, rollen=rollen),
               "unterbrechungen": {k: [[round(a), round(b)] for a, b in x] for k, x in w.unterbrechungen(v).items()}}
    if daten is not None:
        antwort["summen"]["lasten"] = _lasten_summe(daten, tag_iso)
    return antwort
