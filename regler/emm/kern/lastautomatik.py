"""Lastautomatik im SCHATTENBETRIEB: rechnet laufend, welche Lasten sie ein- oder ausschalten WÜRDE, und protokolliert es. SIE SCHALTET NICHTS.

Dieses Modul enthält keinen Schaltbefehl und ruft keine Schaltfunktion auf (ein Test prüft das). Die Lasten des Schattens sind virtuell:
Der Schatten merkt sich selbst, welche er „eingeschaltet“ hätte, und rechnet deren Leistung (gemessene Nennleistung) vom Überschuss ab.

Grundsätze (Ziel des Nutzers, 2026-11-30):
1. Der Akku hat Vorrang: Er soll bis Sonnenuntergang 100 % erreichen. Lasten bekommen nur den Überschuss darüber hinaus.
2. Netzbezug soll nicht vorkommen: Ein Bezug, den (virtuelle) Lasten verursachen würden, führt sofort zum Abschalten.
3. Die Mittagsspitze auffangen: Nähert sich die Einspeisung der Anlagengrenze, werden Lasten ohne Wartezeit zugeschaltet.
4. Nichts klappert: Haltezeiten vor dem Ein- und Ausschalten, Mindest-Ein- und Mindest-Aus-Zeiten je Last.
"""
import dataclasses
import datetime
import json
import os
import time

from emm.kern import akkuwerte
from emm.kern import einspeisung
from emm.kern import netzschalten
from emm.kern import speicherorte
from emm.kern import erzeuger_aus
from emm.kern import akkupuffer, anlage, ladedeckel, netzgrenze, prognose, sonne

STATUS_DATEI = "last_schatten_status.json"
LOG_PRAEFIX = "last_schatten_"


@dataclasses.dataclass
class Konfig:
    reserve_w: float = 200.0            # Sicherheitsabstand zum Überschuss
    marge_w: float = 100.0              # Zuschaltung nur, wenn die Stufe plus Marge in den Überschuss passt
    haltezeit_ein_s: float = 240.0      # So lange muss der Überschuss anhalten, bevor eine Stufe zugeschaltet wird
    haltezeit_aus_s: float = 90.0       # So lange muss das Defizit anhalten, bevor eine Stufe abgeschaltet wird
    min_an_s: float = 300.0
    min_aus_s: float = 300.0
    einspeise_grenze_w: float = einspeisung.KEINE_GRENZE_W     # aus konfig/einspeisung.json und der Steuerbox
    spitze_schwelle: float = 0.8            # Ab diesem Anteil der Grenze gilt die Einspeisung als Spitze
    import_toleranz_w: float = 100.0
    ladesicherheit: float = 1.15            # Zuschlag auf die nötige mittlere Ladeleistung (Wolken)
    soc_voll: float = 99.0
    max_alter_s: float = 60.0               # ältere Messwerte gelten als „keine Daten“
    kapazitaet_kwh: float = 22.0
    akku_entladen_erlaubt: bool = False                          # aus konfig/akkuregeln.json (Freigabe des Betreibers)
    akku_reserve_soc: int = akkupuffer.RESERVE_STANDARD
    ueberspringen: bool = True              # passt die erste Last nicht, darf eine kleinere weiter hinten zugeschaltet werden
    prog_max_alter_s: float = 8 * 3600.0    # ältere Prognosen werden nicht benutzt
    prog_start_faktor: float = 0.5          # vorsichtiger Faktor, solange es weder Tageswerte noch einen Abgleich gibt (1.12.: gemessen 0,49)
    netz_glaettung_s: float = 40.0          # Median über so viele Sekunden (bei 15 s Takt etwa 3 Werte) für die Abschaltung bei Netzbezug
    max_lade_w: float = 6000.0              # größte Ladeleistung, die für den Akkubedarf angesetzt wird
    ladeverlust: float = 1.05               # Zuschlag auf die Energie, die der Akku noch braucht
    min_laufzeit_h: float = 1.0             # So lange soll eine zugeschaltete Stufe nach der Prognose mindestens laufen können
    prog_reserve_kwh: float = 0.5           # Toleranz, bevor die Prognose zum Abschalten führt
    eigen_einschwing_s: float = 45.0        # So lange nach dem Einschalten (Echtbetrieb) gilt die Nennleistung, danach die gemessene Leistung
    ein_puffer_w: float = 300.0             # Zuschalten nur mit diesem Abstand mehr Überschuss als zum Weiterlaufen nötig (Hysterese gegen Pendeln)
    sperre_nach_aus_s: float = 1800.0       # Nach einer Abschaltung wegen zu wenig Überschuss oder Netzbezug wird diese Last so lange nicht wieder zugeschaltet
    ausblick_an: bool = False               # Bei vollem Akku nur zuschalten, wenn die Prognose für die nächste Stunde (`min_laufzeit_h`) die Last noch hergibt. Aus,
                                            # weil die Prognose zu ungenau ist (12.12.: sonniger Tag, Prognose für 13:30 nur 0,8 kWh in der Stunde, gemessen über 5 kW Überschuss)
    bestaendig_s: float = 300.0            # Zuschalten nur, wenn der Überschuss so lange durchgehend gereicht hat (kleinster Wert im Zeitfenster zählt); 0 = aus


TAGES_DATEI = "last_tageszaehler.json"      # überlebt Neustarts des Dienstes: PV-Energie heute (ist/soll) und Hausverbrauch-Glättung
TAGES_SPEICHERN_ALLE_S = 300.0         # selten, weil jedes Speichern die SD-Karte beschreibt


def _pfad_tag(daten):
    return os.path.join(daten, "bericht", TAGES_DATEI)


def _tag_ram(daten):
    return os.path.join(speicherorte.STATUS_RAM, TAGES_DATEI) if speicherorte.ist_standard(daten) and os.path.isdir(speicherorte.STATUS_RAM) else None


def tageszaehler_speichern(daten, z, t):
    """Schreibt ist_kwh, soll_kwh, Tag und Hausverbrauch-Glättung (atomar), höchstens alle `TAGES_SPEICHERN_ALLE_S` Sekunden. Fehler werden verschluckt."""
    if z.get("tag") is None or t - z.get("gesp_t", 0.0) < TAGES_SPEICHERN_ALLE_S:
        return
    z["gesp_t"] = t
    try:
        speicherorte.merken(_tag_ram(daten), _pfad_tag(daten), {"tag": z["tag"], "ist_kwh": z["ist_kwh"], "soll_kwh": z["soll_kwh"], "haus_ema": z.get("haus_ema"), "stand": t},
                            kern=lambda d: d["tag"])          # auf die Karte: neuer Tag, sonst stündlich
    except OSError:
        pass


def tageszaehler_laden(daten, z, t=None):
    """Übernimmt die gespeicherten Tageszähler in `z`, aber nur, wenn sie von HEUTE (Ortszeit) sind. Gibt True zurück, wenn etwas übernommen wurde."""
    t = t if t is not None else time.time()
    try:
        ram = _tag_ram(daten)
        with open(speicherorte.neuere(ram, _pfad_tag(daten)) if ram else _pfad_tag(daten), "r", encoding="utf-8") as f:
            d = json.load(f)
        heute = datetime.datetime.fromtimestamp(t, sonne.ORTSZEIT).date().isoformat()
        if d.get("tag") != heute:
            return False
        z.update({"tag": heute, "ist_kwh": float(d["ist_kwh"]), "soll_kwh": float(d["soll_kwh"]), "t_alt": None})
        if d.get("haus_ema") is not None:
            z["haus_ema"] = float(d["haus_ema"])
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def neuer_zustand():
    return {"virt_an": {}, "aus_seit": {}, "kand": None, "abw_seit": None, "haus_ema": None, "ist_kwh": 0.0, "soll_kwh": 0.0, "tag": None, "t_alt": None}


def _bilanz(e, z, cfg, rest_h, fehlt_kwh):
    """Energiebilanz bis Sonnenuntergang aus der Prognose, oder None ohne brauchbare Prognose.
    frei_kwh = erwarteter Restertrag (mit Faktor) − Hausverbrauch − was der Akku noch braucht."""
    pr = e.get("prog")
    if not pr or pr.get("p") is None or pr.get("alter_s") is None or pr["alter_s"] > cfg.prog_max_alter_s or rest_h is None or rest_h <= 0:
        return None
    t = e["t"]
    roh = prognose.rest_kwh(pr["p"], t, e["untergang"])
    if z.get("soll_kwh", 0.0) >= 1.0:
        faktor, quelle = max(0.2, min(1.3, z["ist_kwh"] / z["soll_kwh"])), "heute bisher"
    elif pr.get("faktor_hist") is not None:
        faktor, quelle = pr["faktor_hist"], "letzte Tage"
    else:
        faktor, quelle = cfg.prog_start_faktor, "Startwert"
    haus_w = z.get("haus_ema") if z.get("haus_ema") is not None else (e.get("haus_grund_w", e.get("haus_w")) or 400.0)
    haus_kwh = haus_w / 1000.0 * rest_h
    akku_kwh = fehlt_kwh * cfg.ladeverlust
    return {"rest_pv_roh_kwh": round(roh, 2), "faktor": round(faktor, 2), "faktor_quelle": quelle, "rest_pv_kwh": round(roh * faktor, 2),
            "haus_kwh": round(haus_kwh, 2), "akku_kwh": round(akku_kwh, 2), "frei_kwh": round(roh * faktor - haus_kwh - akku_kwh, 2)}


def _fmt_w(w):
    return ("%.1f kW" % (w / 1000.0)).replace(".", ",") if abs(w) >= 1000 else "%d W" % round(w)


def _uhr(t):
    return datetime.datetime.fromtimestamp(t, sonne.ORTSZEIT).strftime("%H:%M")


def entscheide(e, lasten, z, cfg):
    """Eine Entscheidung. `e`: Eingabe (siehe `baue_eingabe`), `lasten`: Liste der Lasten, `z`: Zustand. Gibt (Entscheidung, Zustand) zurück.
    Es wird nichts geschaltet, nur der virtuelle Zustand in `z` fortgeschrieben."""
    t = e["t"]
    ent = {"t": t, "zustand": "normal", "ereignisse": [], "hinweise": []}
    nach_prio = sorted(lasten, key=lambda l: (l.get("prioritaet") is None, l.get("prioritaet") or 0))
    namen = {l["schluessel"]: l["name"] for l in lasten}
    nenn = {l["schluessel"]: (l.get("nennleistung_w") or 0.0) for l in lasten}

    def aus(key, grund, sperren=True):
        z["virt_an"].pop(key, None)
        z["aus_seit"][key] = t
        if sperren:                                    # Pendeln verhindern: Die Last kommt erst nach der Sperrzeit wieder in Frage
            z.setdefault("sperre_bis", {})[key] = t + cfg.sperre_nach_aus_s
        ent["ereignisse"].append({"t": t, "art": "AUS", "last": namen.get(key, key), "w": nenn.get(key, 0), "grund": grund})

    def ein(key, grund):
        z["virt_an"][key] = t
        z["kand"] = None
        z["frei_hist"] = []                            # Das Beständigkeitsfenster beginnt neu: Die nächste Last kommt erst nach einem vollen Fenster
        ent["ereignisse"].append({"t": t, "art": "EIN", "last": namen.get(key, key), "w": nenn.get(key, 0), "grund": grund})

    # Offline: nicht einplanen, und sagen warum
    offline = [l for l in lasten if l.get("offline")]
    for l in offline:
        if l["schluessel"] in z["virt_an"]:
            aus(l["schluessel"], "Shelly offline", sperren=False)
    if offline:
        ent["hinweise"].append("Offline, wird ausgelassen: %s. Bitte Strom und WLAN am Shelly prüfen." % ", ".join(l["name"] for l in offline))

    # Lasten, die es nicht mehr gibt, aus dem virtuellen Zustand nehmen
    for key in list(z["virt_an"]):
        if key not in nenn:
            z["virt_an"].pop(key)
    # Echtbetrieb: Eine Last, die wir selbst eingeschaltet haben („eigen“), zählt nach dem Einschwingen mit ihrer GEMESSENEN Leistung.
    # So belegt ein Ofen, der warm ist und nichts mehr zieht, nichts, und die nächste Last in der Reihenfolge kommt dran.
    for l in lasten:
        k = l["schluessel"]
        if l.get("eigen") and k in z["virt_an"] and l.get("an_real") and l.get("messbar", True) and "leistung_w" in l and t - z["virt_an"][k] >= cfg.eigen_einschwing_s:
            nenn[k] = float(l.get("leistung_w") or 0.0)

    # 1. Sind die Daten aktuell?
    if not e.get("ok") or e.get("alter_s") is None or e["alter_s"] > cfg.max_alter_s or any(e.get(k) is None for k in ("soc", "netz_w", "akku_w")):
        for key in list(z["virt_an"]):
            aus(key, "keine aktuellen Messwerte", sperren=False)
        z["kand"] = None
        z["abw_seit"] = None
        ent.update({"zustand": "keine_daten", "p_virt_w": 0.0, "virt_an": [],
                    "erklaerung": "Es liegen keine aktuellen Messwerte vor. Die Lastautomatik würde alle Lasten aus lassen."})
        return ent, z

    soc, netz, akku = float(e["soc"]), float(e["netz_w"]), float(e["akku_w"])
    p_real = float(e.get("p_lasten_real_w") or 0.0)
    # Fremdschaltung: Läuft eine Last, die wir nicht selbst (von Hand über die Oberfläche) geschaltet haben, etwa jemand über die Shelly-App,
    # ist sie ein fester Verbraucher. Ihre Leistung gehört nicht zum Überschuss, den die Automatik verteilen darf.
    fremd_l = [l for l in lasten if l.get("an_real") and not l.get("hand") and not l.get("eigen")]
    p_fremd = sum(float(l.get("leistung_w") or 0.0) for l in fremd_l if "leistung_w" in l)
    if p_fremd > 0:
        p_real = max(0.0, p_real - p_fremd)
        ent["hinweise"].append("Von außen eingeschaltet (nicht von uns): %s, zusammen %s. Das zählt als fester Verbraucher, die Automatik schaltet es nicht." %
                               (", ".join(l["name"] for l in fremd_l if l.get("leistung_w")), _fmt_w(p_fremd)))
    # Netzwert glätten (Median über etwa 40 s): Einzelne Messpunkte lösen keine Abschaltung aus.
    # `ausgleich` = Einspeisung plus Akku-Ladeleistung: Das ist die Leistung, die eine neue Last auffangen kann, ohne dass Netzbezug entsteht
    # (der Hybrid lädt dann weniger in den Akku, statt aus dem Netz zu beziehen). Dieselbe Größe steckt im Überschuss weiter unten.
    hist = z.setdefault("netz_hist", [])
    hist.append((t, float(e["netz_w"]), max(float(e["akku_w"]), 0.0)))
    hist[:] = [h for h in hist if t - h[0] <= cfg.netz_glaettung_s]
    werte = sorted(h[1] for h in hist)
    netz_glatt = werte[len(werte) // 2]
    ausgleich_werte = sorted(h[1] + h[2] for h in hist)
    ausgleich_glatt = ausgleich_werte[len(ausgleich_werte) // 2]
    # Hausverbrauch glätten (etwa eine Stunde) und PV-Energie heute gegen die Prognose mitzählen (für den Faktor)
    tag = datetime.datetime.fromtimestamp(t, sonne.ORTSZEIT).date().isoformat()
    if z.get("tag") != tag:
        z.update({"tag": tag, "ist_kwh": 0.0, "soll_kwh": 0.0, "t_alt": None})
    grund = e.get("haus_grund_w", e.get("haus_w"))        # ohne schaltbare Lasten (Zusatzlast)
    if grund is not None:
        z["haus_ema"] = float(grund) if z.get("haus_ema") is None else z["haus_ema"] + (float(grund) - z["haus_ema"]) * min(1.0, 15.0 / 3600.0)
    dt = 0.0 if z.get("t_alt") is None else max(0.0, min(60.0, t - z["t_alt"]))
    z["t_alt"] = t
    pr_ = e.get("prog")
    if dt > 0 and pr_ and pr_.get("p") is not None and e.get("pv_w") is not None and e.get("hoehe", 1.0) > 0:
        z["ist_kwh"] += float(e["pv_w"]) / 1000.0 * dt / 3600.0
        z["soll_kwh"] += prognose.leistung_bei(pr_["p"], t) / 1000.0 * dt / 3600.0
    p_virt = sum(nenn.get(k, 0.0) for k in z["virt_an"])
    # Läuft eine eigene Last wirklich, steckt ihr Verbrauch schon im gemessenen Netzwert: Nur der Rest (noch nicht laufende, virtuelle Lasten) wird abgezogen.
    p_noch = sum(nenn.get(k, 0.0) for k in z["virt_an"] if not any(l["schluessel"] == k and l.get("eigen") and l.get("an_real") for l in lasten))
    netz_virt = netz - p_noch                                   # Das würde der Zähler bei vollem Akku zeigen, wenn die virtuellen Lasten liefen (für die Spitze)
    # Bezug nur, wenn die Lasten mehr brauchen als Einspeisung plus Akku-Ladeleistung hergeben (sonst lädt der Hybrid einfach weniger).
    # Vorher wurde nur `netz - p_virt` geprüft: Bei 3,8 kW Ladung und +260 W Netz galt eine 1,4-kW-Last als Bezug und wurde 15 s nach dem Einschalten
    # wieder abgeschaltet (Pendeln am 2.12.).
    netz_virt_glatt = ausgleich_glatt - p_noch

    # 2. Akkubedarf bis Sonnenuntergang
    fehlt_kwh = max(0.0, (100.0 - soc) / 100.0 * cfg.kapazitaet_kwh)
    untergang = e.get("untergang")
    rest_h = None if untergang is None else (untergang - t) / 3600.0
    bedarf = 0.0
    if soc < cfg.soc_voll and rest_h is not None and rest_h > 0:
        bedarf = min(fehlt_kwh * 1000.0 / max(rest_h, 0.25) * cfg.ladesicherheit, cfg.max_lade_w)   # mehr kann der Akku real nicht laden
    kein_standort = untergang is None and soc < cfg.soc_voll
    ueberschuss = netz + max(akku, 0.0) - bedarf + p_real       # verfügbar für schaltbare Lasten, vor den virtuellen
    if kein_standort:
        ueberschuss = min(ueberschuss, 0.0)                     # ohne Sonnenuntergang kann der Akkubedarf nicht gerechnet werden: Akku zuerst
        ent["hinweise"].append("Der Standort fehlt in den Einstellungen, der Sonnenuntergang ist unbekannt. Solange der Akku nicht voll ist, bleiben die Lasten aus.")
    frei = ueberschuss - cfg.reserve_w
    # Beständigkeit: Verlauf des freien Überschusses über `bestaendig_s`. Der kleinste Wert im Fenster entscheidet über das Zuschalten, so schaltet ein kurzer
    # Anstieg nach einem Einbruch (Wolke) nichts zu. Nach einem Neustart des Dienstes füllt sich das Fenster erst wieder (bis dahin nicht zuschalten).
    fh = z.setdefault("frei_hist", [])
    fh.append((t, frei))
    fh[:] = [h for h in fh if t - h[0] <= cfg.bestaendig_s + 30.0]
    if cfg.bestaendig_s <= 0:
        frei_min, fenster_voll = frei, True
    else:
        fenster = [h[1] for h in fh if t - h[0] <= cfg.bestaendig_s]
        frei_min = min(fenster) if fenster else frei
        fenster_voll = bool(fh) and t - fh[0][0] >= cfg.bestaendig_s * 0.9
    bilanz = _bilanz(e, z, cfg, rest_h, fehlt_kwh)
    if bilanz is None and not (e.get("hoehe") is not None and e["hoehe"] < 0) and soc < cfg.soc_voll:
        ent["hinweise"].append("Keine brauchbare Prognose, es gilt nur der aktuelle Überschuss.")
    prog_gilt = bilanz is not None and soc < cfg.soc_voll                      # bei vollem Akku zählt nur der aktuelle Überschuss
    laufzeit = min(rest_h, cfg.min_laufzeit_h) if rest_h is not None and rest_h > 0 else 0.0
    nacht = e.get("hoehe") is not None and e["hoehe"] < 0
    spitze = netz_virt > cfg.einspeise_grenze_w * cfg.spitze_schwelle
    # Ausblick bei vollem Akku: Der aktuelle Überschuss kann am Nachmittag oder bei Wolken schnell wegbrechen. Nur zuschalten, wenn die Prognose für die
    # nächste Stunde (erwarteter Ertrag mit Tagesfaktor, abzüglich Hausverbrauch) noch Platz für die Last lässt.
    ausblick = None
    pr_a = e.get("prog")
    if cfg.ausblick_an and bilanz is not None and soc >= cfg.soc_voll and laufzeit > 0 and pr_a and pr_a.get("p") is not None and untergang is not None and not nacht:
        bis = min(untergang, t + laufzeit * 3600.0)
        pv_k = prognose.rest_kwh(pr_a["p"], t, bis) * bilanz["faktor"]
        haus_w_a = z.get("haus_ema") if z.get("haus_ema") is not None else (e.get("haus_grund_w", e.get("haus_w")) or 400.0)
        haus_k = haus_w_a / 1000.0 * (bis - t) / 3600.0
        ausblick = {"stunden": round((bis - t) / 3600.0, 2), "pv_kwh": round(pv_k, 2), "haus_kwh": round(haus_k, 2), "frei_kwh": round(pv_k - haus_k, 2)}
    ausblick_sperrt = False

    # 3. Abschalten
    if netz_virt_glatt < -cfg.import_toleranz_w and z["virt_an"]:
        # Netzbezug durch virtuelle Lasten (geglättet): sofort, die niedrigste Priorität zuerst, bis der Bezug weg ist
        for l in reversed(nach_prio):
            if l["schluessel"] in z["virt_an"] and nenn[l["schluessel"]] > 0 and netz_virt_glatt < -cfg.import_toleranz_w:
                aus(l["schluessel"], "Netzbezug von %s wäre die Folge" % _fmt_w(-netz_virt_glatt))
                netz_virt_glatt += nenn[l["schluessel"]]
                netz_virt += nenn[l["schluessel"]]
                p_virt -= nenn[l["schluessel"]]
        ent["zustand"] = "import"
        z["abw_seit"] = None
    else:
        zu_viel = z["virt_an"] and (p_virt > frei + cfg.marge_w or (prog_gilt and bilanz["frei_kwh"] - p_virt / 1000.0 * laufzeit < -cfg.prog_reserve_kwh))
        if zu_viel:
            z["abw_seit"] = z["abw_seit"] if z["abw_seit"] is not None else t
            if t - z["abw_seit"] >= cfg.haltezeit_aus_s:
                for l in reversed(nach_prio):
                    k = l["schluessel"]
                    if k in z["virt_an"] and nenn[k] > 0 and t - z["virt_an"][k] >= cfg.min_an_s:
                        if p_virt > frei + cfg.marge_w:
                            aus(k, "der Überschuss (%s) reicht nicht mehr für %s" % (_fmt_w(max(frei, 0)), _fmt_w(p_virt)))
                        else:
                            aus(k, "nach der Prognose würde der Akku bis Sonnenuntergang nicht voll (es fehlen etwa %s kWh)" % ("%.1f" % -(bilanz["frei_kwh"] - p_virt / 1000.0 * laufzeit)).replace(".", ","))
                        p_virt -= nenn[k]
                        z["abw_seit"] = None
                        break
        else:
            z["abw_seit"] = None

        # 4. Zuschalten (nur wenn nicht gerade abgeschaltet wurde)
        if not [x for x in ent["ereignisse"] if x["art"] == "AUS"]:
            kandidaten = []
            gesperrt_bis = []
            for l in nach_prio:
                k = l["schluessel"]
                if k in z["virt_an"] or nenn.get(k, 0) <= 0 or l.get("an_real") or l.get("hand") or l.get("gesperrt"):
                    continue
                if t - z["aus_seit"].get(k, -1e18) < cfg.min_aus_s:
                    continue
                bis = z.get("sperre_bis", {}).get(k)
                if bis is not None and t < bis and not spitze:      # in der Einspeisespitze hat das Auffangen Vorrang vor der Sperre
                    gesperrt_bis.append((l["name"], bis))
                    continue
                kandidaten.append(l)
            if gesperrt_bis and not nacht:
                ent["hinweise"].append("Nach einer Abschaltung gesperrt (gegen Pendeln): %s." %
                                       ", ".join("%s bis %s" % (n, _uhr(b)) for n, b in gesperrt_bis))
            erste = None
            verdraengt = []                                            # niedrigere Prioritäten, die für `erste` weichen müssen
            unbestaendig = False
            rang = {l["schluessel"]: i for i, l in enumerate(nach_prio)}

            def pruefe(k, p):
                """Passt die Last `k`, wenn die anderen laufenden Lasten zusammen `p` brauchen? Rückgabe (passt, unbestaendig, ausblick_sperrt)."""
                bedarf_w = p + nenn[k] + cfg.marge_w + cfg.ein_puffer_w
                ub = sp = False
                ok = bedarf_w <= frei_min
                if not ok and bedarf_w <= frei:
                    ub = True                                          # jetzt reicht der Überschuss, aber nicht durchgehend im Fenster
                if ok and not fenster_voll:
                    ok, ub = False, True
                if ok and prog_gilt and bilanz["frei_kwh"] - (p + nenn[k]) / 1000.0 * laufzeit < 0:
                    ok = False                                         # der Überschuss reicht jetzt, aber die Prognose sagt: Der Akku wird sonst nicht voll
                if ok and ausblick is not None and ausblick["frei_kwh"] - (p + nenn[k]) / 1000.0 * ausblick["stunden"] < 0:
                    ok, sp = False, True                               # der Akku ist voll und der Überschuss reicht jetzt, aber die Prognose für die nächste Stunde nicht mehr
                return ok, ub, sp

            for l in kandidaten:
                k = l["schluessel"]
                if spitze:
                    erste = (l, "Spitze")
                    break
                ok, ub, sp = pruefe(k, p_virt)
                unbestaendig = unbestaendig or ub
                ausblick_sperrt = ausblick_sperrt or sp
                if ok:
                    erste = (l, "Überschuss")
                    break
                # Die Reihenfolge der Liste gilt: Passt die Last, wenn weniger wichtige Lasten (niedrigere Priorität, die schon lange genug laufen) weichen,
                # dann weichen sie, die unwichtigste zuerst, und die wichtigere kommt dran.
                weichen, p = [], p_virt
                for x in reversed(nach_prio):
                    kx = x["schluessel"]
                    if kx in z["virt_an"] and rang[kx] > rang[k] and nenn.get(kx, 0) > 0 and t - z["virt_an"][kx] >= cfg.min_an_s:
                        weichen.append(kx)
                        p -= nenn[kx]
                        ok, ub, sp = pruefe(k, p)
                        if ok:
                            break
                if weichen and ok:
                    erste, verdraengt = (l, "Überschuss"), weichen
                    break
                if not cfg.ueberspringen:
                    break
            if erste is None:
                z["kand"] = None
                if unbestaendig and not ausblick_sperrt:
                    ent["hinweise"].append("Der Überschuss reicht jetzt, war aber in den letzten %d Minuten nicht durchgehend groß genug. Es wird erst zugeschaltet, wenn er so lange gehalten hat." % round(cfg.bestaendig_s / 60.0))
                if ausblick_sperrt:
                    ent["hinweise"].append("Ausblick: Der Akku ist voll und der Überschuss reicht jetzt, aber nach der Prognose bleiben in der nächsten %s Stunde(n) nur %s kWh nach dem Haushalt (%s kWh), das reicht für die Last nicht. Es wird nicht zugeschaltet."
                                           % (("%.1f" % ausblick["stunden"]).replace(".", ","), ("%.1f" % max(ausblick["frei_kwh"], 0.0)).replace(".", ","), ("%.1f" % ausblick["pv_kwh"]).replace(".", ",")))
            else:
                l, grund = erste
                k = l["schluessel"]
                if grund == "Spitze":
                    ein(k, "Einspeisung %s liegt nahe an der Grenze von %s" % (_fmt_w(netz_virt), _fmt_w(cfg.einspeise_grenze_w)))
                    ent["zustand"] = "spitze"
                else:
                    if not z["kand"] or z["kand"][0] != k:
                        z["kand"] = (k, t)
                    if t - z["kand"][1] >= (0.0 if cfg.bestaendig_s >= cfg.haltezeit_ein_s else cfg.haltezeit_ein_s):      # das Beständigkeitsfenster ersetzt die Haltezeit
                        for kx in verdraengt:
                            aus(kx, "Platz für %s (höhere Priorität)" % l["name"], sperren=False)
                            p_virt -= nenn[kx]
                        ein(k, "Überschuss von %s reicht für %s und hält an%s" % (_fmt_w(frei), _fmt_w(p_virt + nenn[k]),
                                                                              (", die Prognose lässt noch %s kWh für Lasten" % ("%.1f" % bilanz["frei_kwh"]).replace(".", ",")) if prog_gilt else ""))
        if spitze and ent["zustand"] == "normal":
            ent["zustand"] = "spitze"

    p_virt = sum(nenn.get(k, 0.0) for k in z["virt_an"])
    if ent["zustand"] == "normal":
        if nacht:
            ent["zustand"] = "nacht"
        elif soc < cfg.soc_voll and bedarf > 0 and frei - cfg.marge_w < min([nenn[l["schluessel"]] for l in nach_prio if nenn.get(l["schluessel"], 0) > 0] or [1e9]):
            ent["zustand"] = "akku_vorrang"

    # 5. Erklärung in ganzen Sätzen
    s = []
    if nacht:
        s.append("Es ist Nacht, die Lasten bleiben aus.")
    elif soc >= cfg.soc_voll:
        s.append("Der Akku ist voll (%d %%). Was über den Hausverbrauch hinaus erzeugt wird, darf in die Lasten gehen." % round(soc))
    elif rest_h is not None and rest_h > 0:
        s.append("Der Akku hat Vorrang: Es fehlen %s kWh bis 100 %%, bis Sonnenuntergang um %s sind es noch %s Stunden, dafür braucht er im Mittel %s."
                 % (("%.1f" % fehlt_kwh).replace(".", ","), _uhr(untergang), ("%.1f" % rest_h).replace(".", ","), _fmt_w(bedarf)))
    elif rest_h is not None:
        s.append("Die Sonne ist untergegangen, der Akku hat %d %%." % round(soc))
    s.append("Überschuss für die Lasten: %s." % _fmt_w(max(frei, 0)))
    if bilanz is not None and not nacht:
        s.append("Nach der Prognose kommen bis Sonnenuntergang noch %s kWh (bisher heute %d %% der Prognose, Faktor %s aus: %s), der Haushalt braucht etwa %s kWh, der Akku %s kWh, bleiben %s kWh für Lasten."
                 % (("%.1f" % bilanz["rest_pv_kwh"]).replace(".", ","), round(100 * z["ist_kwh"] / z["soll_kwh"]) if z.get("soll_kwh", 0) >= 0.5 else 0,
                    ("%.2f" % bilanz["faktor"]).replace(".", ","), bilanz["faktor_quelle"], ("%.1f" % bilanz["haus_kwh"]).replace(".", ","),
                    ("%.1f" % bilanz["akku_kwh"]).replace(".", ","), ("%.1f" % max(bilanz["frei_kwh"], 0)).replace(".", ",")))
    if ent["zustand"] == "spitze":
        s.append("Die Einspeisung (%s) nähert sich der Anlagengrenze, deshalb werden Lasten ohne Wartezeit zugeschaltet." % _fmt_w(netz_virt))
    if ent["zustand"] == "import":
        s.append("Die Lasten würden Netzbezug verursachen, deshalb werden sie abgeschaltet.")
    if z["virt_an"]:
        s.append("Eingeschaltet wären: %s (zusammen %s)." % (", ".join(namen[k] for k in z["virt_an"] if k in namen), _fmt_w(p_virt)))
    else:
        s.append("Es wäre keine Last eingeschaltet.")
    if z["kand"]:
        s.append("%s würde zugeschaltet, wenn der Überschuss noch %d Sekunden anhält." % (namen.get(z["kand"][0], z["kand"][0]),
                                                                                       max(0, round(cfg.haltezeit_ein_s - (t - z["kand"][1])))))
    deckel = puffer = None
    pr_d = e.get("prog")
    if not nacht and pr_d and pr_d.get("p") is not None and soc is not None:
        fk = bilanz["faktor"] if bilanz is not None else (pr_d.get("faktor_hist") if pr_d.get("faktor_hist") is not None else cfg.prog_start_faktor)
        try:
            dcfg = ladedeckel.Konfig(kapazitaet_kwh=cfg.kapazitaet_kwh, einspeise_grenze_w=cfg.einspeise_grenze_w)
            deckel = ladedeckel.rechne(pr_d["p"], fk, t, soc, z.get("haus_ema"), untergang, dcfg)
        except Exception as ex:                                   # die Schattenrechnung darf die Lastautomatik nie stören
            deckel = {"gerechnet": False, "grund": "Fehler in der Rechnung: %s" % ex}
        try:
            puffer = akkupuffer.rechne(pr_d["p"], fk, t, soc, z.get("haus_ema"), untergang,
                                       akkupuffer.Konfig(kapazitaet_kwh=cfg.kapazitaet_kwh, einspeise_grenze_w=cfg.einspeise_grenze_w,
                                                         entladen_erlaubt=cfg.akku_entladen_erlaubt, reserve_soc=cfg.akku_reserve_soc))
        except Exception as ex:
            puffer = {"gerechnet": False, "grund": "Fehler in der Rechnung: %s" % ex}
    ent.update({"ladedeckel": deckel, "akkupuffer": puffer, "soc": soc, "fehlt_kwh": round(fehlt_kwh, 2), "rest_h": None if rest_h is None else round(rest_h, 2), "bedarf_w": round(bedarf),
                "netz_w": round(netz), "netz_virt_w": round(netz_virt), "akku_w": round(akku), "p_lasten_real_w": round(p_real),
                "ueberschuss_w": round(frei), "p_virt_w": round(p_virt), "virt_an": [namen[k] for k in z["virt_an"] if k in namen],
                "lasten_w": e.get("lasten_w") or {}, "netz_glatt_w": round(netz_glatt), "p_fremd_w": round(p_fremd), "prognose": bilanz, "ausblick": ausblick, "pv_heute_ist_kwh": round(z.get("ist_kwh", 0.0), 2), "pv_heute_soll_kwh": round(z.get("soll_kwh", 0.0), 2),
                "erklaerung": " ".join(s)})
    return ent, z


# --- Anbindung an die Messwerte und Dateien ---------------------------------------------------------------------------------

def _pfad_status(daten):
    return speicherorte.status_lesepfad(daten, STATUS_DATEI)


def baue_eingabe(daten, jetzt_fn=None, live_fn=None, anlage_d=None, t=None, eigen=None, gesperrt=None):
    """Sammelt die Eingaben aus Messwerten (nur Lesen). Rückgabe: (Eingabe, Lastenliste, Anlagen-Einstellungen)."""
    from emm.oberflaeche import gui
    from emm.kern import lasten
    t = t if t is not None else time.time()
    jetzt_fn = jetzt_fn or gui.jetzt
    live_fn = live_fn or (lambda d: lasten.live(d, max_alter=5.0))
    a = anlage_d if anlage_d is not None else anlage.lade(daten)
    try:
        j = jetzt_fn(daten)
    except Exception:
        j = None
    e = {"t": t, "ok": False}
    if isinstance(j, dict) and "fluss" in j:
        f = j["fluss"]
        e.update({"ok": True, "alter_s": j.get("alter_hybrid_s"), "soc": f.get("soc"), "netz_w": f.get("netz"), "akku_w": f.get("akku"),
                  "pv_w": f.get("pv"), "haus_w": f.get("haus")})
    b, l = a["standort"]["breite"], a["standort"]["laenge"]
    if b is not None and l is not None:
        dt = datetime.datetime.fromtimestamp(t, sonne.ORTSZEIT)
        _, untergang = sonne.auf_untergang(dt.date(), b, l)
        e["untergang"] = untergang.timestamp() if untergang else None
        e["hoehe"] = sonne.hoehe_grad(dt, b, l)
    try:
        live = live_fn(daten)
    except Exception:
        live = []
    p_real = 0.0
    loads = []
    for i, x in enumerate(live):
        # Ohne Leistungsmessung im Gerät (leistung_w fehlt) gilt die Nennleistung als Verbrauch, solange die Last an ist.
        messbar = x.get("leistung_w") is not None
        w_an = float(x.get("leistung_w")) if messbar else float(x.get("nennleistung_w") or 0.0)
        if x.get("erreichbar") and x.get("an"):
            p_real += w_an
        loads.append({"schluessel": x["schluessel"], "name": x["name"], "nennleistung_w": x.get("nennleistung_w"), "messbar": messbar,
                      "prioritaet": x.get("prioritaet", i), "an_real": bool(x.get("an")), "leistung_w": w_an if x.get("an") else 0.0, "hand": bool(x.get("hand_rest_s")),
                      "eigen": x["schluessel"] in (eigen or ()), "offline": not x.get("erreichbar", True),
                      "gesperrt": x["schluessel"] in (gesperrt or ()) or not x.get("erreichbar", True)})
    e["p_lasten_real_w"] = p_real
    e["lasten_w"] = {x["name"]: round(float(x["leistung_w"]) if x.get("leistung_w") is not None else float(x.get("nennleistung_w") or 0.0))
                     for x in live if x.get("erreichbar") and x.get("an")}
    # Grundlast = gemessene Hauslast ohne die schaltbaren Lasten (Ofen, Radiatoren): Die sind Zusatzlast, nicht Haushalt.
    if e.get("haus_w") is not None:
        e["haus_grund_w"] = max(0.0, float(e["haus_w"]) - p_real)
    try:
        aktuell = prognose.aktuell_lesen(daten)
        e["prog"] = {"p": aktuell, "alter_s": aktuell["alter_s"] if aktuell else None, "faktor_hist": prognose.faktor_heute(daten, aktuell)}
    except Exception:
        e["prog"] = None
    return e, loads, a


def konfig_aus_anlage(a, daten=None):
    cfg = Konfig()
    if daten:
        cfg.einspeise_grenze_w = einspeisung.fest_grenze_w(daten)[0] or einspeisung.KEINE_GRENZE_W
        regeln = akkupuffer.lade(daten)
        cfg.akku_entladen_erlaubt, cfg.akku_reserve_soc = regeln["entladen_erlaubt"], regeln["reserve_soc"]
    try:
        cfg.kapazitaet_kwh = float((akkuwerte.kapazitaet_kwh(daten) if daten else None) or a["akku"]["kapazitaet_kwh"])
    except (KeyError, TypeError, ValueError):
        pass
    return cfg


def schreibe_status(daten, ent, z, ereignisse_liste, cfg):
    os.makedirs(os.path.join(daten, "bericht"), exist_ok=True)
    pfad = speicherorte.status_schreibpfad(daten, STATUS_DATEI)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"stand": ent["t"], "entscheidung": ent, "ereignisse": ereignisse_liste[-30:], "konfig": dataclasses.asdict(cfg),
                   "hinweis": "Schattenbetrieb: Es wird nichts geschaltet."}, f, ensure_ascii=False)
    os.replace(tmp, pfad)


def status_lesen(daten, max_alter_s=120.0):
    try:
        with open(_pfad_status(daten), "r", encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        return None
    s["veraltet"] = time.time() - s.get("stand", 0) > max_alter_s
    return s


def _erzeuger_aus(z, t, e, a, cfg, ereignisse_liste):
    """Haken „Erzeuger ausschalten“: Schattenbetrieb, protokolliert nur, was getan würde."""
    zz = z.setdefault("erzeuger_aus", erzeuger_aus.neuer_zustand())
    ez = [w for w in a.get("wechselrichter", []) if w.get("art") == "shelly"]
    zz, namen = erzeuger_aus.entscheide(zz, t, e.get("netz_w"), cfg.einspeise_grenze_w, ez)
    for n in namen:
        ereignisse_liste.append({"t": t, "text": "Erzeuger %s würde ausgeschaltet (Einspeisung über der Grenze, Regelung kann nicht mehr kompensieren) - Schattenbetrieb, nichts geschaltet" % n})
    return {"würde_aus": namen, "schon_aus": list(zz["abgeschaltet"])}


def _netzgrenze(daten, z, e, loads, ent):
    """Haken Netzgrenze (§14a): rechnet und protokolliert nur, was begrenzt würde. Geschaltet wird nichts, die Entscheidung bleibt unverändert."""
    try:
        erg = netzgrenze.rechne(daten, e, loads, set(z["virt_an"]) | set(netzschalten.gemerkt(daten)))     # ausgeschaltete wollen weiter an
        if erg is not None:
            ent["netzgrenze"] = erg
            netzgrenze.protokolliere(daten, erg, ent["t"], z)
    except Exception as ex:                                       # darf die Lastautomatik nie stören
        ent["netzgrenze"] = {"fehler": str(ex), "schaltet": False}


def schritt(daten, z, ereignisse_liste, letzte_zeile, jetzt_fn=None, live_fn=None, t=None, log_alle_s=60.0, eigen=None, gesperrt=None):
    """Ein Durchlauf: Eingaben sammeln, entscheiden, Status und Protokoll schreiben. Gibt (Zustand, letzte Protokollzeit) zurück."""
    e, loads, a = baue_eingabe(daten, jetzt_fn, live_fn, t=t, eigen=eigen, gesperrt=gesperrt)
    cfg = konfig_aus_anlage(a, daten)
    ent, z = entscheide(e, loads, z, cfg)
    ereignisse_liste.extend(ent["ereignisse"])
    ent["erzeuger_aus"] = _erzeuger_aus(z, ent["t"], e, a, cfg, ereignisse_liste)
    _netzgrenze(daten, z, e, loads, ent)
    schreibe_status(daten, ent, z, ereignisse_liste, cfg)
    if ent["ereignisse"] or ent["t"] - letzte_zeile >= log_alle_s:
        os.makedirs(os.path.join(daten, "bericht"), exist_ok=True)
        tag = datetime.datetime.fromtimestamp(ent["t"]).date().isoformat()
        with open(os.path.join(daten, "bericht", LOG_PRAEFIX + tag + ".jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(ent, ensure_ascii=False) + "\n")
        letzte_zeile = ent["t"]
    tageszaehler_speichern(daten, z, ent["t"])
    return z, letzte_zeile


def main(args):
    import argparse
    ap = argparse.ArgumentParser(prog="emm lastautomatik")
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    ap.add_argument("--takt", type=float, default=15.0)
    ap.add_argument("--einmal", action="store_true", help="Ein Durchlauf, Ausgabe auf dem Bildschirm, ohne Protokoll")
    a = ap.parse_args(args)
    z, letzte, ereignisse = neuer_zustand(), 0.0, []
    tageszaehler_laden(a.daten, z)
    if a.einmal:
        e, loads, an = baue_eingabe(a.daten)
        ent, z = entscheide(e, loads, z, konfig_aus_anlage(an, a.daten))
        print(json.dumps(ent, ensure_ascii=False, indent=1))
        return 0
    print("Lastautomatik im Schattenbetrieb (schaltet nichts), Takt %.0f s" % a.takt, flush=True)
    while True:
        t0 = time.time()
        try:
            z, letzte = schritt(a.daten, z, ereignisse, letzte)
        except Exception as ex:                      # der Schatten darf nie abstürzen
            print("Fehler im Durchlauf:", ex, flush=True)
        time.sleep(max(1.0, a.takt - (time.time() - t0)))
