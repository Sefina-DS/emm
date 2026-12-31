"""Wie viel die Anlage ins Netz einspeisen darf (§ 9 EEG). Eingetragen in `konfig/einspeisung.json`:
je Wechselrichter der Anteil seiner Modulleistung in Prozent, oder ein fester Wert in Watt. Die Vorgabe der Steuerbox (EEBUS LPP) kommt dazu."""
import datetime
import json
import os
import time

from emm.kern import anlage, speicherorte

KEINE_GRENZE_W = 1e9                    # nichts eingetragen: Die Rechnungen behandeln die Einspeisung als unbegrenzt
STATUS = "eebus_lpp.json"
VERALTET_S = 30.0


def _zahl(w):
    return isinstance(w, (int, float)) and not isinstance(w, bool) and 0 <= w < KEINE_GRENZE_W


def lesen(daten):
    try:
        with open(os.path.join(daten, "konfig", "einspeisung.json"), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        d = d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        d = {}
    anteile = d.get("anteile") if isinstance(d.get("anteile"), dict) else {}
    erg = {"anteile": {k: v for k, v in anteile.items() if _zahl(v) and v <= 100}, "fest_w": d["fest_w"] if _zahl(d.get("fest_w")) else None}
    r = d.get("solange_speicher_platz")
    if isinstance(r, dict) and _zahl(r.get("wert_w")) and _zahl(r.get("voll_prozent")) and r["voll_prozent"] <= 100:
        erg["solange_speicher_platz"] = r
    return erg


def speichern(daten, anteile, fest_w, speicher=None):
    """`speicher`: None lässt die Regel „mehr, solange der Speicher Platz hat“ wie sie ist, False entfernt sie, {"wert_w", "voll_prozent"} setzt sie."""
    if not isinstance(anteile, dict) or not all(isinstance(k, str) and _zahl(v) and v <= 100 for k, v in anteile.items()):
        raise ValueError("Je Wechselrichter ein Anteil zwischen 0 und 100 Prozent")
    if fest_w is not None and not _zahl(fest_w):
        raise ValueError("Der feste Wert ist eine Zahl in Watt")
    pfad = os.path.join(daten, "konfig", "einspeisung.json")
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    neu = {"anteile": anteile, "fest_w": fest_w}
    regel = lesen(daten).get("solange_speicher_platz")
    if speicher is False:
        regel = None
    elif speicher is not None:
        if not (isinstance(speicher, dict) and _zahl(speicher.get("wert_w")) and _zahl(speicher.get("voll_prozent")) and speicher["voll_prozent"] <= 100):
            raise ValueError("Für die Speicher-Regel braucht es einen Wert in Watt und einen Ladestand bis 100 Prozent")
        regel = dict(regel or {}, wert_w=speicher["wert_w"], voll_prozent=speicher["voll_prozent"])          # von Hand ergänzte Felder bleiben
    if regel:
        neu["solange_speicher_platz"] = regel
    with open(pfad + ".tmp", "w", encoding="utf-8") as f:
        json.dump(neu, f, indent=1, ensure_ascii=False)
    speicherorte.ersetze(pfad + ".tmp", pfad)


def erzeuger(daten):
    """Die Wechselrichter mit Modulleistung: [{schluessel, name, wp, prozent}]. Shelly-Erzeuger (Balkonkraftwerke) zählen nicht."""
    anteile = lesen(daten)["anteile"]
    erg = []
    for w in anlage.lade(daten)["wechselrichter"]:
        if w.get("art") == "shelly":
            continue
        wp = sum(e["module"] * e["modul_wp"] for e in w.get("eingaenge", []) if e.get("belegt") and e.get("module") and e.get("modul_wp"))
        erg.append({"schluessel": w["schluessel"], "name": w["name"], "wp": wp, "prozent": anteile.get(w["schluessel"])})
    return erg


def fest_grenze_w(daten):
    """(Grenze in Watt oder None, [Namen, denen dafür die Modulangaben fehlen])."""
    k = lesen(daten)
    if k["fest_w"] is not None:
        return k["fest_w"], []
    if not k["anteile"]:
        return None, []
    liste = erzeuger(daten)
    fehlt = [e["name"] for e in liste if not e["wp"]]
    if fehlt or not liste:
        return None, fehlt
    return round(sum(e["wp"] * (100 if e["prozent"] is None else e["prozent"]) / 100.0 for e in liste)), []


def box_grenze_w(daten, t=None):
    """Vorgabe der Steuerbox in Watt oder None (keine, ausgeschaltet oder Dienst meldet sich nicht)."""
    try:
        with open(speicherorte.status_lesepfad(daten, STATUS), "r", encoding="utf-8") as f:
            s = json.load(f)
        if abs((time.time() if t is None else t) - s["stand"]) > VERALTET_S:
            return None
        return s["grenze_w"] if _zahl(s.get("grenze_w")) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


SPEICHER_ALT_S = 180.0


def speicher_hat_platz(daten, regel, t):
    """Ist mindestens einer der beachteten Speicher unter `voll_prozent`? Ohne frischen Ladestand aller beachteten Speicher: nein."""
    try:
        with open(speicherorte.datei(daten, "akku", datetime.date.fromtimestamp(t).isoformat()), "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 8000))
            d = json.loads(f.read().splitlines()[-1])
        if not -5 <= t - d["ts"] <= SPEICHER_ALT_S:
            return False
        soc = [a.get("soc") for a in d["akkus"] if a.get("name") not in (regel.get("ohne") or [])]
        return bool(soc) and all(isinstance(s, (int, float)) for s in soc) and min(soc) < regel["voll_prozent"]
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return False


def fuer_fremdregler_w(daten, t=None):
    """Wie `wirksam_w`, für den Regler einer DTU: Solange ein Speicher Platz hat, gilt statt der festen Grenze der höhere Wert aus
    `solange_speicher_platz`, damit die Wechselrichter offen bleiben und der Speicher den Überschuss nimmt. Die Steuerbox gilt immer."""
    t = time.time() if t is None else t
    regel = lesen(daten).get("solange_speicher_platz")
    if regel:
        fest = fest_grenze_w(daten)[0]
        if fest is not None and speicher_hat_platz(daten, regel, t):
            offen, box = max(fest, regel["wert_w"]), box_grenze_w(daten, t)
            return offen if box is None else min(offen, box)
    return wirksam_w(daten, t)


def wirksam_w(daten, t=None):
    """Die strengere der beiden Grenzen; KEINE_GRENZE_W, wenn es keine gibt."""
    werte = [w for w in (fest_grenze_w(daten)[0], box_grenze_w(daten, t)) if w is not None]
    return min(werte) if werte else KEINE_GRENZE_W
