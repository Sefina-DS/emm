"""Akkupuffer (Schattenrechnung): Platz im Akku für die Mittagsspitze schaffen, notfalls durch Entladen am Morgen.

Was über Hauslast und Einspeisegrenze hinausgeht, geht verloren, wenn der Akku es nicht aufnehmen kann. Die Regel kennt vier Zustände:
  "frei"      nichts tun, der Hybrid arbeitet wie eingestellt (auch an jedem Tag, an dem nichts verloren ginge)
  "entladen"  vor der Spitze reicht der freie Platz nicht: nur die fehlende Menge abgeben, verteilt über die Zeit bis zur Spitze
  "halten"    der Platz reicht, er würde aber vor der Spitze vollgeladen
  "laden"     in der Spitze: genau den Teil über der Grenze aufnehmen
Die Grenze wird um `puffer_w` früher angesetzt; entladen wird nie so stark, dass die Einspeisung darüber käme, und nie unter `reserve_soc`.
Entladen nur, wenn der Betreiber es erlaubt hat (Einstellungen, Karte „Akkuregeln“; ab Werk aus). Gespeichert in `konfig/akkuregeln.json`.

Diese Datei RECHNET NUR. Sie sendet nichts und ruft nichts auf, was senden könnte. Das Ergebnis steht als `akkupuffer` im Status der Lastautomatik.
Vereinfachungen: Hauslast konstant (Grundlast, zugeschaltete Lasten nicht mitgerechnet, darum eher zu viel Platz verlangt), Wirkungsgrad 100 %,
Bedarf an Platz mit `sicherheit` mal Prognose (lieber zu wenig entladen als den Akku ohne Sonne leer stehen lassen). Kein Ersatz für die Sicherung am Anschluss.
"""
import dataclasses
import json
import os

from emm.kern import speicherorte
from emm.kern import ladedeckel

DATEI = "akkuregeln.json"
RESERVE_STANDARD, RESERVE_VON, RESERVE_BIS = 30, 10, 90   # Prozent; darunter gilt ohnehin der Min-SoC des Geräts


@dataclasses.dataclass
class Konfig:
    kapazitaet_kwh: float = 22.0
    einspeise_grenze_w: float = 1e9             # die Lastautomatik reicht die eingetragene Grenze durch
    puffer_w: float = 1000.0                    # Abstand zur Grenze
    max_w: float = 8000.0                       # Nennleistung des Hybrid (im Betrieb kürzt der Treiber zusätzlich nach Gerät, BMS und PV)
    reserve_soc: float = RESERVE_STANDARD       # tiefer wird am Morgen nie entladen
    entladen_erlaubt: bool = False              # nur mit Freigabe des Betreibers
    sicherheit: float = 0.85                    # so viel der prognostizierten PV wird für den Platzbedarf angenommen
    min_gewinn_kwh: float = 0.3                 # darunter lohnt der Eingriff nicht
    haus_standard_w: float = 400.0


def _pfad(daten):
    return os.path.join(daten, "konfig", DATEI)


def lade(daten):
    """Die Regeln des Betreibers. Fehlt die Datei oder ist sie unbrauchbar, ist Entladen nicht erlaubt."""
    erg = {"entladen_erlaubt": False, "reserve_soc": RESERVE_STANDARD}
    try:
        with open(_pfad(daten), "r", encoding="utf-8") as f:
            d = json.load(f)["akkupuffer"]
        r = d["reserve_soc"]
        if type(r) is int and RESERVE_VON <= r <= RESERVE_BIS:
            erg = {"entladen_erlaubt": d.get("entladen_erlaubt") is True, "reserve_soc": r}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return erg


def speichern(daten, entladen_erlaubt, reserve_soc):
    try:
        r = float(str(reserve_soc).replace(",", "."))
    except ValueError:
        r = None
    if r is None or not RESERVE_VON <= r <= RESERVE_BIS or r != int(r):
        raise ValueError("Die Reserve muss eine ganze Zahl von %d bis %d Prozent sein" % (RESERVE_VON, RESERVE_BIS))
    if not isinstance(entladen_erlaubt, bool):
        raise ValueError("Die Freigabe muss Ja oder Nein sein")
    os.makedirs(os.path.dirname(_pfad(daten)), exist_ok=True)
    tmp = _pfad(daten) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "akkupuffer": {"entladen_erlaubt": entladen_erlaubt, "reserve_soc": int(r)}}, f)
    speicherorte.ersetze(tmp, _pfad(daten))


def _kwh(w, dt):
    return w * dt / 3600.0 / 1000.0


def entscheide(schritte, soc, haus_w, cfg):
    """(Zustand, Akkuleistung in W: positiv laden, negativ entladen, None bei frei, Werte) für den ersten der `schritte` (Stunde, Dauer s, PV W)."""
    grenze = cfg.einspeise_grenze_w - cfg.puffer_w
    ueber = [max(0.0, pv - haus_w - grenze) for _, _, pv in schritte]                   # was wirklich kommen soll
    bedarf = sum(_kwh(min(max(0.0, pv * cfg.sicherheit - haus_w - grenze), cfg.max_w), dt) for _, dt, pv in schritte)
    frei = max(0.0, (100.0 - soc) / 100.0 * cfg.kapazitaet_kwh)
    werte = {"bedarf_kwh": round(bedarf, 2), "frei_kwh": round(frei, 2), "fehlt_kwh": round(max(0.0, bedarf - frei), 2)}
    if not schritte or not any(ueber):
        return "frei", None, werte
    if ueber[0] > 0:
        return ("laden", round(min(ueber[0], cfg.max_w)), werte) if frei > 0 else ("frei", None, werte)
    if bedarf < cfg.min_gewinn_kwh:
        return "frei", None, werte
    bis_spitze = next(i for i, u in enumerate(ueber) if u > 0)
    h_bis = sum(dt for _, dt, _ in schritte[:bis_spitze]) / 3600.0
    ueberschuss = max(0.0, schritte[0][2] - haus_w)
    fehlt = min(bedarf - frei, max(0.0, (soc - cfg.reserve_soc) / 100.0 * cfg.kapazitaet_kwh))
    if cfg.entladen_erlaubt and fehlt > 0.05:
        w = min(fehlt * 1000.0 / h_bis, cfg.max_w, max(0.0, grenze - ueberschuss))
        if w >= 100:
            return "entladen", -round(w), werte
    vorher = sum(_kwh(min(max(0.0, pv - haus_w), cfg.max_w), dt) for _, dt, pv in schritte[:bis_spitze])   # so viel würde vor der Spitze geladen
    if ueberschuss > 0 and frei - vorher < bedarf:
        return "halten", 0, werte
    return "frei", None, werte


def plane(schritte, soc, haus_w, cfg):
    """Entscheidung für jetzt und was der ganze restliche Tag damit brächte, verglichen mit dem Betrieb ohne Eingriff."""
    deckel_cfg = ladedeckel.Konfig(kapazitaet_kwh=cfg.kapazitaet_kwh, einspeise_grenze_w=cfg.einspeise_grenze_w, max_lade_w=cfg.max_w)
    ohne_kwh, ohne_soc, _ = ladedeckel.simuliere(schritte, soc, haus_w, deckel_cfg)
    erg = {"gerechnet": True, "zustand": "frei", "akku_w": None, "ohne_kwh": round(ohne_kwh, 2), "mit_kwh": round(ohne_kwh, 2), "soc_ende": round(ohne_soc, 1)}
    if ohne_kwh < cfg.min_gewinn_kwh:
        erg["text"] = "Heute ginge nichts Nennenswertes über die Einspeisegrenze, der Akku wird nicht angerührt."
        return erg
    zustand, akku_w, werte = entscheide(schritte, soc, haus_w, cfg)
    s, verloren = float(soc), 0.0
    for i, (_, dt, pv) in enumerate(schritte):                                          # dieselbe Regel Schritt für Schritt durchrechnen
        z, w, _ = entscheide(schritte[i:], s, haus_w, cfg)
        rest = max(0.0, pv - haus_w)
        platz_w = (100.0 - s) / 100.0 * cfg.kapazitaet_kwh * 1000.0 * 3600.0 / dt
        lade = min(rest, cfg.max_w, platz_w) if z == "frei" else min(w, platz_w)
        s = min(100.0, s + _kwh(lade, dt) / cfg.kapazitaet_kwh * 100.0)
        verloren += _kwh(max(0.0, rest - lade - cfg.einspeise_grenze_w), dt)
    erg.update(werte, zustand=zustand, akku_w=akku_w, mit_kwh=round(verloren, 2), soc_ende=round(s, 1))
    tun = {"frei": "Jetzt kein Eingriff.", "halten": "Jetzt würde der Akku gehalten.",
           "laden": "Jetzt würde mit %d W geladen." % (akku_w or 0), "entladen": "Jetzt würde mit %d W entladen." % -(akku_w or 0)}[zustand]
    if not cfg.entladen_erlaubt and erg.get("fehlt_kwh"):
        tun += " Entladen ist nicht erlaubt (Einstellungen, Akkuregeln)."
    erg["text"] = ("Ohne Eingriff gingen heute etwa %s kWh über die Einspeisegrenze, mit Akkupuffer %s kWh. %s Schattenrechnung, es wird nichts gesendet."
                   % (("%.1f" % ohne_kwh).replace(".", ","), ("%.1f" % verloren).replace(".", ","), tun))
    return erg


def rechne(p, faktor, t, soc, haus_w, untergang, cfg=None, schritt_s=900.0):
    """Wie `ladedeckel.rechne`: `p` Prognose, `faktor` Ist/Prognose, `soc` in Prozent, `haus_w` Grundlast, `untergang` Zeitstempel."""
    cfg = cfg or Konfig()
    if not p or faktor is None or soc is None or untergang is None or untergang <= t:
        return {"gerechnet": False, "grund": "Keine Prognose, kein Faktor, kein SoC oder die Sonne ist schon untergegangen."}
    haus_w = cfg.haus_standard_w if haus_w is None else float(haus_w)
    return plane(ladedeckel._schritte(p, faktor, t, untergang, schritt_s), soc, haus_w, cfg)
