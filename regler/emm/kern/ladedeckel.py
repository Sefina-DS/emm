"""Ladedeckel (Schattenrechnung): Wie viel Überschuss über der Einspeisegrenze entsteht heute, und würde eine Obergrenze für den Ladestrom
des Hybrid (Register 0x0024) ihn verkleinern?

Idee: Der Hybrid lädt den Akku morgens mit voller Leistung und ist oft voll, bevor die Anlage ihre Spitze erreicht. Was dann über Hauslast und
Einspeisegrenze (eingetragen unter „Netzbetreiber“) hinausgeht, kann niemand mehr aufnehmen, die Wechselrichter müssen drosseln (Ertragsverlust). Ein Deckel (oder Sperre)
auf den Ladestrom VOR der Spitze hält Platz im Akku frei, den er in der Spitze mit voller Leistung füllt. Ein Deckel IN der Spitze wäre
schädlich (er nähme dort weniger auf). Darum sucht die Rechnung das beste Fenster selbst: Beginn und Dauer, und gibt außerhalb des Fensters 30 A frei.

Diese Datei RECHNET NUR. Sie sendet nichts und ruft nichts auf, was senden könnte. Das Ergebnis wird als `ladedeckel` im Status der
Lastautomatik abgelegt und mitprotokolliert. Das Schreiben später läuft nur über `treiber.py` und die Prüfung in `schreiblimit.py`.

Vereinfachungen (bewusst, solange nichts gemessen ist): Hauslast konstant (geglättete Grundlast), Ladeleistung = Strom × Batteriespannung
(`spannung_v`, Umrechnung Ampere in Watt ist NICHT gemessen), Wirkungsgrad 100 %, die Prognose der Stunde gilt für die ganze Stunde.
"""
import dataclasses
import datetime

from emm.kern import prognose, sonne


@dataclasses.dataclass
class Konfig:
    stufen_a: tuple = (0, 5, 10, 16)        # mögliche Deckel (Ampere); 0 = Laden gesperrt; 300 (= 30 A) heißt „kein Deckel“
    spannung_v: float = 480.0               # Batteriespannung zur Umrechnung (beobachtet 477 bis 495 V)
    max_lade_w: float = 8000.0              # größte Ladeleistung des Hybrid ohne Deckel (gemessen bis 8,05 kW)
    kapazitaet_kwh: float = 22.0
    einspeise_grenze_w: float = 1e9             # die Lastautomatik reicht die eingetragene Grenze durch
    beginn_von_h: float = 7.0               # frühester und spätester Beginn des Fensters (Ortszeit, volle Stunden)
    beginn_bis_h: float = 12.0
    dauer_h: tuple = (1, 2, 3, 4, 5, 6)
    min_gewinn_kwh: float = 0.3             # kleiner als dieser Gewinn lohnt der Eingriff nicht
    max_soc_verlust_pp: float = 3.0         # der Akku darf zum Sonnenuntergang höchstens so viel Prozentpunkte weniger haben als ohne Deckel
    schritt_s: float = 900.0
    haus_standard_w: float = 400.0


def _stunde(t):
    d = datetime.datetime.fromtimestamp(t, sonne.ORTSZEIT)
    return d.hour + d.minute / 60.0 + d.second / 3600.0


def _schritte(p, faktor, t0, t_ende, schritt_s):
    """Zeitschritte (Stunde der Schrittmitte, Dauer s, PV-Leistung W) von `t0` bis `t_ende`."""
    out, t = [], t0
    while t < t_ende:
        dt = min(schritt_s, t_ende - t)
        out.append((_stunde(t + dt / 2.0), dt, prognose.leistung_bei(p, t + dt / 2.0) * faktor))
        t += dt
    return out


def simuliere(schritte, soc0, haus_w, cfg, deckel_a=None, fenster=None):
    """Rechnet die Schritte durch. `deckel_a` gilt nur im `fenster` (von_h, bis_h), sonst lädt der Hybrid mit voller Leistung.
    Gibt (Überschuss über der Einspeisegrenze in kWh, SoC am Ende in %, Spitze des Überschusses in W) zurück."""
    soc = float(soc0)
    ueber_kwh, spitze = 0.0, 0.0
    deckel_w = None if deckel_a is None else min(cfg.max_lade_w, deckel_a * cfg.spannung_v)
    for h, dt, pv in schritte:
        frei_w = max(0.0, pv - haus_w)                                  # was nach dem Haus übrig ist
        grenze_w = cfg.max_lade_w
        if deckel_w is not None and fenster is not None and fenster[0] <= h < fenster[1]:
            grenze_w = deckel_w
        platz_w = max(0.0, (100.0 - soc) / 100.0 * cfg.kapazitaet_kwh * 1000.0 * 3600.0 / dt)    # was in diesem Schritt noch hineinpasst
        lade_w = min(frei_w, grenze_w, platz_w)
        soc = min(100.0, soc + lade_w * dt / 3600.0 / 1000.0 / cfg.kapazitaet_kwh * 100.0)
        ein_w = frei_w - lade_w                                         # geht ins Netz
        if ein_w > cfg.einspeise_grenze_w:
            ueber_kwh += (ein_w - cfg.einspeise_grenze_w) * dt / 3600.0 / 1000.0
            spitze = max(spitze, ein_w - cfg.einspeise_grenze_w)
    return ueber_kwh, soc, spitze


def rechne(p, faktor, t, soc, haus_w, untergang, cfg=None):
    """Schattenrechnung für den Rest des Tages. `p`: aktuelle Prognose (wie `prognose.aktuell_lesen`), `faktor`: erwartetes Verhältnis Ist/Prognose,
    `soc` in Prozent, `haus_w`: Grundlast, `untergang`: Zeitstempel. Gibt ein Dict für den Status zurück (oder eines mit `grund`, warum nichts gerechnet wurde)."""
    cfg = cfg or Konfig()
    if not p or faktor is None or soc is None or untergang is None or untergang <= t:
        return {"gerechnet": False, "grund": "Keine Prognose, kein Faktor, kein SoC oder die Sonne ist schon untergegangen."}
    haus_w = cfg.haus_standard_w if haus_w is None else float(haus_w)
    schritte = _schritte(p, faktor, t, untergang, cfg.schritt_s)
    ohne_kwh, ohne_soc, ohne_spitze = simuliere(schritte, soc, haus_w, cfg)
    h_jetzt = _stunde(t)
    erg = {"gerechnet": True, "faktor": round(faktor, 2), "haus_w": round(haus_w),
           "ohne": {"ueber_kwh": round(ohne_kwh, 2), "soc_ende": round(ohne_soc, 1), "spitze_w": round(ohne_spitze)}, "empfehlung": None}
    best = None
    if ohne_kwh >= cfg.min_gewinn_kwh:
        beginn = cfg.beginn_von_h
        while beginn <= cfg.beginn_bis_h:
            von = max(beginn, h_jetzt)                                  # ein Fenster, das schon läuft, beginnt jetzt
            for dauer in cfg.dauer_h:
                bis = beginn + dauer
                if bis <= von:
                    continue
                for a in cfg.stufen_a:
                    kwh, soc_e, spitze = simuliere(schritte, soc, haus_w, cfg, deckel_a=a, fenster=(von, bis))
                    if ohne_kwh - kwh >= cfg.min_gewinn_kwh and soc_e >= ohne_soc - cfg.max_soc_verlust_pp:
                        # wenig Eingriff zuerst: erst der kleinste Überschuss, dann das kürzeste Fenster, dann der lockerste Deckel
                        schluessel = (round(kwh, 1), bis - von, -a)
                        if best is None or schluessel < best[0]:
                            best = (schluessel, a, von, bis, kwh, soc_e, spitze)
            beginn += 1.0
    if best is not None:
        _, a, von, bis, kwh, soc_e, spitze = best
        erg["empfehlung"] = {"a": a, "w": round(min(cfg.max_lade_w, a * cfg.spannung_v)), "von_h": von, "bis_h": bis, "ueber_kwh": round(kwh, 2),
                             "soc_ende": round(soc_e, 1), "spitze_w": round(spitze), "gewinn_kwh": round(ohne_kwh - kwh, 2)}
    im_fenster = best is not None and best[2] <= h_jetzt < best[3]
    # Was der Pi jetzt schreiben WÜRDE (nur Anzeige): Deckel im Fenster, sonst frei (300 = 30 A)
    erg["jetzt_a"] = best[1] if im_fenster else 300
    erg["jetzt_ist_deckel"] = bool(im_fenster)
    erg["text"] = _text(erg, cfg, im_fenster)
    return erg


def _uhr(h):
    return "%d:%02d" % (int(h), round((h - int(h)) * 60))


def _text(e, cfg, im_fenster):
    def zahl(x, n=1):
        return (("%." + str(n) + "f") % x).replace(".", ",")
    z = ("Ohne Deckel würden heute noch etwa %s kWh über der Einspeisegrenze von %s kW entstehen (Faktor %s, Akku am Ende %d %%)."
         % (zahl(e["ohne"]["ueber_kwh"]), zahl(cfg.einspeise_grenze_w / 1000.0, 2), zahl(e["faktor"], 2), round(e["ohne"]["soc_ende"])))
    r = e["empfehlung"]
    if r is None:
        return z + " Ein Ladedeckel würde nichts Nennenswertes bringen, es bliebe bei 30 A. Schattenrechnung, es wird nichts geschrieben."
    s = (" Besser wäre %s von %s bis %s Uhr: dann blieben %s kWh, der Akku hätte am Ende %d %%."
         % (("ein Deckel von %d A (etwa %s kW)" % (r["a"], zahl(r["w"] / 1000.0))) if r["a"] > 0 else "Laden gesperrt (0 A)",
            _uhr(r["von_h"]), _uhr(r["bis_h"]), zahl(r["ueber_kwh"]), round(r["soc_ende"])))
    s += " Jetzt wäre der Deckel aktiv." if im_fenster else " Jetzt außerhalb des Fensters: keiner (30 A)."
    return z + s + " Schattenrechnung, es wird nichts geschrieben."
