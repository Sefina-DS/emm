"""Einfache Web-Oberfläche, Aufbau wie die Übersicht der SolaX Cloud.

Übersicht: liest nur die vorhandenen Dateien (Hybrid-Abfrage, Dongle-Abfrage, Status des Reglers), greift nicht auf die Anlage zu und sendet nichts.
Einstellungen (ab 2026-12-01): Standort, Akkukapazität, Wechselrichter (Suche über die Dongles, nur Lesen) mit PV-Eingängen (Leistung, Dachneigung, Ausrichtung).
Lastautomatik (ab 2026-12-01, SCHATTENBETRIEB): zeigt nur, was ein eigener Dienst (`lastautomatik`) berechnet hat. Es wird nichts dadurch geschaltet.
Lasten (ab 2026-11-30): sucht Shellys im Netz, übernimmt sie in `lasten.json`, zeigt ihre Messwerte und kann sie zur Analyse kurz einschalten
(Leistung und Phase messen) und von Hand ein- und ausschalten (jedes Einschalten mit Auto-Aus im Shelly). Mehr wird nicht geschaltet.
Die Oberfläche schreibt NIE auf Wechselrichter.
Aufruf: python -m emm gui [--port 8080] [--daten /mnt/emmdata/data]
Seiten: /  (Übersicht), /lasten (Lasten), /api/jetzt, /api/tag (JSON), /api/lasten, /api/lasten/suche (JSON), POST /api/lasten/{suchen,uebernehmen,umbenennen,entfernen,analyse,analyse_abbrechen,schalten}, /einstellungen, /api/einstellungen, POST /api/einstellungen/{anlage,wr_suchen,wr_uebernehmen,wr_speichern,wr_entfernen,adapter_suchen,adapter_uebernehmen,netzzaehler_waehlen,erzeuger_uebernehmen,erzeuger_einstellen,watchdog_speichern,sicherung_speichern}, GET /api/erzeuger, GET /api/watchdog, GET /api/sicherung, POST /api/sicherung/{testen,jetzt}.
"""
import bisect
import datetime
import glob
import http.server
import json
import os
import socket
import threading
import time

from emm import version
from emm.kern import adapter
from emm.kern import akkupuffer
from emm.kern import erzeuger
from emm.kern import geraeteregister
from emm.kern import geraetesuche
from emm.kern import zugaenge
from emm.kern import modbus_suche
from emm.kern import anlage
from emm.kern import dienstnamen
from emm.kern import lastautomatik
from emm.kern import netzzaehler
from emm.kern import netzgrenze
from emm.kern import eebus_konfig
from emm.betrieb import aktualisierung
from emm.betrieb import speicher as speicher_dienst
from emm.betrieb import fernzugang as fernzugang_dienst
from emm.kern import fernzugang as fernzugang_kern
from emm.kern import anmeldung
from emm.kern import systemstatus
from emm.betrieb import konsistenz
from emm.betrieb import lasthinweis
from emm.betrieb import regler_ampel
from emm.betrieb import regler_dienst
from emm.betrieb import watchdog_konfig
from emm.betrieb import sicherung
from emm.betrieb import sicherung_konfig
from emm.kern import nachweis_pdf
from emm.kern import stammdaten
from emm.kern import einspeisung
from emm.kern import netzschalten
from emm.kern import netzprobe
from emm.kern import akkupflege, akkuwerte, netzleistung, ports, stoerungen
from emm.kern import lasttreiber
from emm.kern import lasten
from emm.kern import modell
from emm.kern import netzspannung
from emm.kern import prognose
from emm.kern import treiberregister
from emm.kern.treiber_schnittstelle import ROLLE_NETZZAEHLER, ROLLE_WECHSELRICHTER
from emm.kern import wiedergabe as w

SEITE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stromfluss_seite.html")      # die Übersicht (früher „Stromfluss“; die alte Übersicht gui_seite.html gibt es nicht mehr)
SYMBOL_ORDNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "symbole")
SYMBOLE = {"/favicon.ico": ("favicon.ico", "image/x-icon"), "/icon-32.png": ("icon-32.png", "image/png"),
           "/icon-192.png": ("icon-192.png", "image/png"), "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png")}
SEITE_EINSTELLUNGEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "einstellungen_seite.html")
SEITE_INFORMATIONEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "informationen_seite.html")
SEITE_GERAETE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "geraete_seite.html")
SEITE_NETZBETREIBER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "netzbetreiber_seite.html")
LEISTE_JS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "leiste.js")                # Hinweisleiste am oberen Rand jeder Seite
SCHWANZ_BYTES = 250_000          # reicht für rund eine Minute Mitschnitt von PRO (das meiste Verkehr) und viele Hybrid-Runden
FENSTER_JETZT_S = 150.0           # die Werte „jetzt“ brauchen nur die letzten Minuten (PRO und MIC bis 120 s, Antworten bis 60 s)
_cache = {"t": 0.0, "tag": None, "v": None}
_lock = threading.Lock()


def _tag():
    return datetime.date.today().isoformat()


def _lade(daten, max_alter=5.0):
    """Schnelle Sicht (nur Dateiende) für die Werte jetzt; lädt höchstens alle `max_alter` Sekunden neu."""
    with _lock:
        if _cache["v"] is None or _cache["tag"] != _tag() or time.time() - _cache["t"] > max_alter:
            _cache["v"] = w.lade_tag(daten, _tag(), ab=time.time() - FENSTER_JETZT_S, tail=SCHWANZ_BYTES)
            _cache["tag"], _cache["t"] = _tag(), time.time()
        return _cache["v"]


_voll = {"tag": None, "antwort": None}


def _voll_aktualisieren(daten):
    """Hintergrund: Tageskurve (ganzer Tag) alle 2 Minuten neu berechnen; Anfragen warten nie darauf.
    Der Tag wird fortlaufend gelesen (`TagesLeser`): nur neue Zeilen, ohne Rohregister im Speicher."""
    leser = None
    while True:
        try:
            t0 = time.time()
            heute = _tag()
            if leser is None or leser.tag != heute or leser.quelle != w.netzquelle(daten):          # neuer Tag oder anderer Netzzähler gewählt
                leser = w.TagesLeser(daten, heute)
            v = leser.aktualisieren()
            _voll["antwort"], _voll["tag"] = _tag_berechnen(v, daten=daten), heute
            dauer = time.time() - t0
        except Exception:
            dauer = 0.0
        time.sleep(max(20.0, 120.0 - dauer))


def _automatik_mit_betrieb(daten):
    """Status der Lastautomatik, ergänzt um die Betriebsart (`aktiv`: schaltet sie oder nur Hinweise)."""
    st = lastautomatik.status_lesen(daten)
    if st is not None:
        st["aktiv"] = lasttreiber.konfig_lesen(daten)["aktiv"]
    return st


def _anlagenname():
    """Name aus der Sicherung, sonst aus dem Fernzugang, sonst der Rechnername."""
    try:
        name = sicherung_konfig.lade()["allgemein"]["anlage"]
    except (OSError, ValueError, KeyError, TypeError):
        name = ""
    return name or sicherung_konfig.name_vorschlag() or socket.gethostname()


def _netzbetreiber_antwort(daten):
    """Alles für den Reiter Netzbetreiber: nur lesen. `rechnung` stammt aus der laufenden Lastautomatik."""
    t = time.time()
    grenze, quellen = netzgrenze.grenze_lesen(daten, t)
    geraete, fehler = netzgrenze.geraete_lesen(daten)

    def lies(ordner, name):
        try:
            with open(os.path.join(daten, ordner, name), "r", encoding="utf-8-sig") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    k = lies("konfig", "eebus.json")
    s = lies("bericht", netzgrenze.QUELLEN["eebus"])
    st = lastautomatik.status_lesen(daten)
    rechnung = None if st is None or st.get("veraltet") else (st.get("entscheidung") or {}).get("netzgrenze")
    fest, fehlt = einspeisung.fest_grenze_w(daten)
    lpp = lies("bericht", einspeisung.STATUS)
    einsp = dict(einspeisung.lesen(daten), erzeuger=einspeisung.erzeuger(daten), grenze_w=fest, fehlt=fehlt, box_w=einspeisung.box_grenze_w(daten, t), zustand=(lpp or {}).get("zustand"))
    return {"probe": netzprobe.stand(daten, t), "automatik_laeuft": st is not None and not st.get("veraltet"), "schalten": netzschalten.eingeschaltet(daten), "ausgeschaltet": [m.get("name") for m in netzschalten.gemerkt(daten).values()], "einspeisung": einsp, "jetzt": t, "mindest": netzgrenze.mindestleistung(geraete), "grenze_w": grenze, "quellen": quellen, "geraete": geraete, "fehler": fehler, "rechnung": rechnung,
            "eebus": {"eingerichtet": k is not None, "an": bool(k and k.get("an") is True), "failsafe_w": (s or k or {}).get("failsafe_w"),
                      "ski_steuerbox": (k or {}).get("ski_steuerbox"), "gekoppelt": eebus_konfig.kopplung(daten), "zustand": (s or {}).get("zustand"), "stand": (s or {}).get("stand"), "lebt": eebus_konfig.dienst_lebt(daten, t)},
            "protokoll": eebus_konfig.protokoll(daten, 40),
            "lasten": [{"schluessel": x["schluessel"], "name": x["name"]} for x in lasten.lade(daten)["lasten"]],
            "nachweis": netzgrenze.nachweis(daten, 30)}


def _letzter(liste, t, max_alter, ts=None):
    """Letzter Wert (t_i, wert) mit t_i <= t und nicht älter als max_alter, sonst None. `ts`: die Zeiten der Liste, wenn schon berechnet."""
    if ts is None:
        ts = [x[0] for x in liste]
    i = bisect.bisect_right(ts, t) - 1
    if i < 0 or t - ts[i] > max_alter:
        return None
    return liste[i][1]


def _drei(x):
    """Liste mit genau drei Zahlen oder None."""
    if isinstance(x, list) and len(x) >= 3 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in x[:3]):
        return [float(v) for v in x[:3]]
    return None


def _zaehler_shelly(zeilen):
    """Letzter gültiger Messwertblock eines Shelly-Zählers (HTTP, Zeile mit `netz_w`) in der Form des CHINT-Zählers: Einspeisung positiv, Leistung
    `p_w` = [L1, L2, L3, gesamt]. Strom, Frequenz und Zählerstände nur, wenn das Gerät sie liefert (Gen1 meldet keine Frequenz)."""
    for zeile in reversed(zeilen):
        if ('"quelle": "shelly"' not in zeile and '"quelle": "modbus"' not in zeile) or '"netz_w"' not in zeile:
            continue
        try:
            z = json.loads(zeile)
            t = float(z["ts"]) if "ts" in z else w._epoch(z["t"])
        except (ValueError, KeyError, TypeError):
            continue
        phasen, gesamt = _drei(z.get("l")), z.get("netz_w")
        if phasen is None or not isinstance(gesamt, (int, float)) or isinstance(gesamt, bool):
            continue
        werte = {"p_w": [-x for x in phasen] + [-float(gesamt)], "u_leiter_v": _drei(z.get("v")), "i_a": _drei(z.get("i")),
                 "pf": _drei(z.get("pf")), "f_hz": z.get("f") if isinstance(z.get("f"), (int, float)) else None}
        out = {"zeit": time.time(), "alter_s": round(time.time() - t, 1), "werte": werte}
        bezug, einsp = z.get("bezug_wh"), z.get("einsp_wh")
        if isinstance(bezug, (int, float)) and isinstance(einsp, (int, float)):
            out["staende"] = {"bezug_gesamt_kwh": bezug / 1000.0, "einspeisung_gesamt_kwh": einsp / 1000.0}
        return out
    return None


def zaehler(daten):
    """Letzter vollständiger Messwertblock des Netzzählers aus `poll/zaehler_<Tag>.jsonl` (nur lesen) für die Detailansicht der Kachel „Netz“."""
    if w.netzquelle(daten) in ("ct", "ct_pro"):
        return {"fehler": "Als Netzzähler sind CT-Klemmen eines Wechselrichters gewählt. Zählerdetails (Spannung, Strom, Zählerstände) gibt es nur beim externen Zähler."}
    pfad = os.path.join(daten, "poll", "zaehler_%s.jsonl" % _tag())
    try:
        with open(pfad, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 20000))
            zeilen = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return {"fehler": "keine Zählerdaten heute"}
    if zeilen and ('"quelle": "shelly"' in zeilen[-1] or '"quelle": "modbus"' in zeilen[-1]):                      # die letzte Zeile entscheidet (der Zähler kann im Lauf des Tages gewechselt worden sein)
        return _zaehler_shelly(zeilen) or {"fehler": "keine aktuellen Zählerdaten"}
    for zeile in reversed(zeilen):
        if '"addr": 8192' not in zeile or '"regs"' not in zeile:
            continue
        try:
            z = json.loads(zeile)
            t = float(z["ts"]) if "ts" in z else w._epoch(z["t"])
            zt = treiberregister.netzzaehler()
            werte = zt.zaehler_werte(z["regs"]) if zt else None
        except (ValueError, KeyError, TypeError):
            continue
        if werte:
            out = {"zeit": time.time(), "alter_s": round(time.time() - t, 1), "werte": werte}
            for zl in reversed(zeilen):                                  # Zählerstände (kWh): letzter Block 0x101E
                if '"addr": 4126' in zl and '"regs"' in zl:
                    try:
                        out["staende"] = zt.zaehler_staende(json.loads(zl)["regs"])
                    except (ValueError, KeyError, TypeError):
                        pass
                    break
            return out
    return {"fehler": "keine aktuellen Zählerdaten"}


_spannung = {"leser": None, "t": 0.0}
_spannung_lock = threading.Lock()


def spannung(daten):
    """Netzspannung je Phase von heute (Zähler, nur lesen): Verlauf in 2-Minuten-Abschnitten und Tageskennzahlen. Liest nur neue Zeilen, höchstens alle 20 s."""
    with _spannung_lock:
        leser = _spannung["leser"]
        if leser is None or leser.tag != _tag():
            leser = _spannung["leser"] = netzspannung.SpannungsLeser(daten, _tag())
            _spannung["t"] = 0.0
        if time.time() - _spannung["t"] > 20.0:
            leser.aktualisieren()
            _spannung["t"] = time.time()
        k = leser.kennzahlen()
        if k is None:
            return {"fehler": "noch keine Spannungswerte heute"}
        return {"zeit": time.time(), "kennzahlen": k, "verlauf": leser.verlauf(), "grenzen": {"unten": netzspannung.UNTEN_V, "oben": netzspannung.OBEN_V}}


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


GUELTIG_MAX_ALTER_S = 60.0


def _letzte_gueltige(hybrid):
    """Letzte Hybrid-Messung für „jetzt“. Ist die allerletzte Runde unvollständig (nicht erreichbar, SOC und Leistungen stehen dann auf 0),
    gilt die letzte vollständige der letzten Runden, solange sie jünger als `GUELTIG_MAX_ALTER_S` ist. Sonst die letzte Runde (Hybrid gilt dann als offline)."""
    t, m = hybrid[-1]
    if m.erreichbar:
        return t, m
    for t2, m2 in reversed(hybrid[-6:-1]):
        if m2.erreichbar and time.time() - t2 < GUELTIG_MAX_ALTER_S:
            return t2, m2
    return t, m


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


AKKU_GX_MAX_ALTER_S = 120.0


def _akkus_gx(daten, jetzt_t=None):
    """Akkus hinter einem Gateway (Victron GX) aus der letzten Zeile von `poll/akku_<Tag>.jsonl`: `[{"name", "soc", "w", "v", "a", "temp_c", "online"}]`. `online` heißt: die Zeile ist
    höchstens `AKKU_GX_MAX_ALTER_S` alt und der Akku meldete keinen Fehler. Keine Datei, keine Zeile oder nicht lesbar: leere Liste."""
    jetzt_t = time.time() if jetzt_t is None else jetzt_t
    try:
        pfad = os.path.join(daten, "poll", "akku_%s.jsonl" % _tag())
        with open(pfad, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 8192))
            zeilen = [x for x in f.read().decode("utf-8", "replace").splitlines() if x.strip()]
        z = json.loads(zeilen[-1])
        frisch = jetzt_t - float(z["ts"]) <= AKKU_GX_MAX_ALTER_S
        return [{"name": a.get("name"), "soc": a.get("soc"), "w": a.get("w"), "v": a.get("v"), "a": a.get("a"), "temp_c": a.get("temp_c"),
                 "ladestrom_max_a": a.get("ladestrom_max_a"), "online": bool(frisch and a.get("fehler") is None and a.get("soc") is not None)} for a in z.get("akkus") or []]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return []


def _summen_ueber_rollen(daten, p, m, online, netzquelle, ac_w, shelly_w, lasten_w=None, akkus_gx=None):
    """Solar, Haus, Netz, Akku, SOC und Lasten des Leistungsflusses aus den Rollen der Geräte (modell.py) statt aus festen Gerätenamen.
    Quellen der Werte bleiben die bisherigen (Hybrid-Messung, AC-Leistungen der übrigen Wechselrichter `ac_w`, Shelly, gewählter Netz-Messpunkt, Protokoll
    der Lastautomatik); die Rolle je Bauart kommt aus `anlage.json` (`rollen`) oder der Standardrolle. Der Netz-Messpunkt ist der gewählte (`netzquelle`:
    Zähler, CT Hybrid, CT PRO). Lasten und Netz fehlen als Messpunkt (None), wenn ihre Quelle ohne aktuelle Daten ist."""
    karte = _rollen_karte(daten)
    liste = _geraeteliste(karte, m, ac_w, shelly_w, online)
    if p.get("shelly"):
        liste.append(modell.geraet("shelly", "shelly", True, ac_w=shelly_w, pv_w=shelly_w, rollen=_gemessene_rollen(karte)))
    netz_online = {"ct": online["hybrid"], "ct_pro": online.get("pro", False)}.get(netzquelle, online["zaehler"])
    liste.append(modell.geraet("netz:" + str(netzquelle), "zaehler", netz_online, netz_w=(m.netz_w if m.netz_w is not None else 0.0), rollen=karte["zaehler"]))
    liste.append(modell.geraet("lasten", "lasten", lasten_w is not None, last_w=lasten_w, rollen=karte["lasten"]))
    for a in akkus_gx or []:                                   # Akku hinter dem Gateway: Rolle Speicher, Laden positiv
        liste.append(modell.geraet("akku:%s" % a["name"], "akku", a["online"], akku_w=a["w"], soc=a["soc"], rollen=("speicher",), akku_ac=True))
    sm = modell.summen(liste)
    p["pv"], p["haus"], p["netz"], p["akku"], p["soc"], p["lasten"] = sm["pv"], sm["haus"], sm["netz"], sm["akku"], sm["soc"], sm["lasten"]


def _offline_unbekannt(p, online, netzquelle):
    """Ein Gerät ohne aktuelle Daten hat keinen Wert von 0 W, sondern gar keinen: seine Werte werden `None` (die Oberfläche zeigt „–“, die
    Lastautomatik entscheidet dann nicht). Summen aus mehreren Geräten (PV, Haus) sind unbekannt, sobald ein Wechselrichter fehlt.
    Netz: je nach Quelle hängt es am Zähler, an den CT-Klemmen des Hybrid oder an denen des PRO. `online`: Gerät -> bool (Hybrid, die übrigen
    Wechselrichter, „zaehler“)."""
    wr = [k for k in online if k != "zaehler"]
    if not online["hybrid"]:
        for k in ("soc", "akku", "hybrid"):
            p[k] = None
    for k in wr:
        if k != "hybrid" and not online[k]:
            p[k] = None
    if not all(online[k] for k in wr):
        p["pv"] = None
        p["haus"] = None
    netz_quelle_online = {"ct": online["hybrid"], "ct_pro": online.get("pro", False)}.get(netzquelle, online["zaehler"])
    if not netz_quelle_online:
        p["netz"] = None
        p["haus"] = None


ENTLADEGRENZE_SOC = 25.0      # Mindest-SOC des Hybrid (Auskunft des Herstellers per Mail, nachts bleibt der SOC bei 25 %). Wird noch nicht live gelesen.
                              # Rückfallwert, wenn der echte Wert nicht gelesen werden kann (siehe _hybrid_einstellung).
EINSTELLUNG_MAX_ALTER_S = 7200.0     # der Einstellungs-Wächter stempelt den Stand mindestens stündlich
_einst = {"mtime": None, "obj": None}


def _hybrid_einstellung(daten):
    """Entladegrenze aus dem Hybrid, gelesen vom Einstellungs-Wächter (konfig/einstellungen_hybrid.json, nur Lesen, nichts wird geschrieben).
    Register (bestätigt 2026-12-16, REGISTER_VERIFIZIERT.md): Arbeitsmodus 0x008B; Min SOC Self Use 0x0093 oberes Byte, Feed-in 0x0095 unteres Byte,
    Backup 0x0096 unteres Byte. Antwort: {"min_soc": Zahl oder None, "modus": 0..5, "alter_s": Sekunden seit der letzten Prüfung} oder None."""
    pfad = os.path.join(daten, "konfig", "einstellungen_hybrid.json")
    try:
        mt = os.path.getmtime(pfad)
        if _einst["mtime"] != mt:
            with open(pfad, "r", encoding="utf-8") as f:
                _einst["obj"] = json.load(f)
            _einst["mtime"] = mt
        o = _einst["obj"]
        reg = o["register"]
        modus = reg["0x008B"]
        wort = {0: lambda: reg["0x0093"] >> 8, 1: lambda: reg["0x0095"] & 0xFF, 2: lambda: reg["0x0096"] & 0xFF}.get(modus)
        soc = wort() if wort else None
        if soc is not None and not 10 <= soc <= 100:
            soc = None
        return {"min_soc": soc, "modus": modus, "alter_s": time.time() - o["geprueft"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


MODI = {0: "Self Use", 1: "Feed-in Priority", 2: "Backup", 3: "Manual", 4: "Peak Shaving", 5: "TOU"}


def _beschreibe_aenderung(adr, alt, neu):
    """Lesbarer Text zu einer Änderung eines Einstellungsregisters (nur die bestätigten Register, sonst allgemein)."""
    hi, lo = lambda x: x >> 8, lambda x: x & 0xFF
    teile = []
    if adr == "0x008B":
        teile.append("Arbeitsmodus: %s -> %s" % (MODI.get(alt, alt), MODI.get(neu, neu)))
    elif adr == "0x0093":
        if hi(alt) != hi(neu):
            teile.append("Min SOC (Self Use): %d %% -> %d %%" % (hi(alt), hi(neu)))
        if lo(alt) != lo(neu):
            teile.append("Netzladen: %s -> %s" % ("an" if lo(alt) else "aus", "an" if lo(neu) else "aus"))
    elif adr == "0x0094":
        teile.append("Laden aus dem Netz bis (Self Use): %d %% -> %d %%" % (alt, neu))
    elif adr == "0x0095":
        teile.append("Feed-in: Laden bis %d %% -> %d %%, Min SOC %d %% -> %d %%" % (hi(alt), hi(neu), lo(alt), lo(neu)))
    elif adr == "0x0096":
        teile.append("Backup: Laden bis %d %% -> %d %%, Min SOC %d %% -> %d %%" % (hi(alt), hi(neu), lo(alt), lo(neu)))
    elif adr == "0x00A0":
        teile.append("Min ESC SOC: %d %% -> %d %%" % (alt, neu))
    elif adr == "0x00B8":
        teile.append("EPS Min SOC: %d %% -> %d %%" % (alt, neu))
    return "; ".join(teile) if teile else "Register %s: %s -> %s" % (adr, alt, neu)


def geraete_einstellungen(daten, tage=7, maximal=60):
    """Aktuelle wichtige Einstellungen und die letzten Änderungen der Wechselrichter, gelesen vom Einstellungs-Wächter (nur Lesen)."""
    out = {"zeit": time.time(), "geraete": {}, "aenderungen": []}
    arten = sorted(os.path.basename(x)[len("einstellungen_"):-len(".json")] for x in glob.glob(os.path.join(daten, "konfig", "einstellungen_*.json")))
    for g in sorted(arten, key=lambda a: (a != "hybrid", a)):          # Hybrid zuerst
        try:
            with open(os.path.join(daten, "konfig", "einstellungen_%s.json" % g), "r", encoding="utf-8") as f:
                o = json.load(f)
            r = o["register"]
            hi, lo = lambda x: x >> 8, lambda x: x & 0xFF
            out["geraete"][g] = {"geprueft_vor_s": round(time.time() - o["geprueft"]), "arbeitsmodus": MODI.get(r["0x008B"], r["0x008B"]),
                                 "min_soc": hi(r["0x0093"]), "netzladen": bool(lo(r["0x0093"])), "laden_bis": r["0x0094"],
                                 "feedin_laden_bis": hi(r["0x0095"]), "feedin_min_soc": lo(r["0x0095"]),
                                 "backup_laden_bis": hi(r["0x0096"]), "backup_min_soc": lo(r["0x0096"]),
                                 "min_esc_soc": r["0x00A0"], "eps_min_soc": r["0x00B8"]}
        except (OSError, ValueError, KeyError, TypeError):
            out["geraete"][g] = None
    zeilen = []
    for pfad in sorted(glob.glob(os.path.join(daten, "bericht", "einstellungen_aenderungen_*.jsonl")))[-tage:]:
        try:
            with open(pfad, "r", encoding="utf-8") as f:
                for z in f:
                    try:
                        e = json.loads(z)
                        if isinstance(e.get("alt"), int) and isinstance(e.get("neu"), int):
                            e["text"] = _beschreibe_aenderung(e["adresse"], e["alt"], e["neu"])
                        else:
                            e["text"] = e.get("hinweis") or "Register %s geändert" % e.get("adresse")
                        pi = e.get("pi_schrieb_vor_s")
                        e["herkunft"] = "pi" if pi is not None and pi < 120 else "extern"      # Pi schrieb kurz davor, sonst Cloud, Display oder anderes Gerät
                        zeilen.append(e)
                    except (ValueError, KeyError, TypeError):
                        continue
        except OSError:
            continue
    zeilen.sort(key=lambda e: e.get("t", 0), reverse=True)
    out["aenderungen"] = zeilen[:maximal]
    return out


_dienst_cache = {}


def _dienst_aktiv(name, max_alter=15.0):
    """Läuft der systemd-Dienst `name`? True/False, None wenn es sich nicht feststellen lässt (zum Beispiel ohne systemd). Nur Lesen, kurz zwischengespeichert."""
    z = _dienst_cache.get(name)
    if z and time.time() - z[0] < max_alter:
        return z[1]
    try:
        import subprocess
        r = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True, timeout=3)
        erg = r.stdout.strip() == "active"
    except Exception:
        erg = None
    _dienst_cache[name] = (time.time(), erg)
    return erg


def dienste_abgleich(daten, aktiv_fn=None):
    """Soll und Ist der Abfrager-Dienste je Gerät der Anlage und Hinweise bei Abweichungen:
    {"geraete": {schluessel: {"weg", "weg_text", "soll", "aktiv"}}, "hinweise": [Text]}. Es wird nichts gestartet oder gestoppt."""
    aktiv_fn = aktiv_fn or _dienst_aktiv
    try:
        wrs = anlage.lade(daten)["wechselrichter"]
    except Exception:
        wrs = []
    out, hinweise = {}, []
    for w in wrs:
        t = anlage.transport_von(w)
        soll = anlage.dienst_soll(w)
        akt = dienstnamen.aktiv(soll, aktiv_fn) if soll else None            # neuer oder bisheriger Name
        out[w.get("schluessel") or w.get("name")] = {"weg": t["art"], "weg_text": anlage.WEGE[t["art"]], "soll": soll, "aktiv": akt}
        if soll and akt is False:
            hinweise.append("%s: Der Dienst %s läuft nicht." % (w.get("name"), soll))
        elif not soll and t.get("aktiv", True) and t["art"] == "modbus-tcp":
            hinweise.append("%s: Für den Weg %s gibt es noch keinen Abfrager-Dienst, das Gerät liefert keine Werte an die Anlage." % (w.get("name"), anlage.WEGE[t["art"]]))
    return {"geraete": out, "hinweise": hinweise}


def _akku_info(daten, m, h_aus):
    """Angaben zum Akku für die Anzeige: Kapazität, Entladegrenze, woran er hängt, Spannung, Strom, Temperatur, BMS. Alles aus dem Hybrid; ohne Hybrid-Antwort None."""
    try:
        a = anlage.lade(daten)
    except Exception:
        a = {}
    kap = akkuwerte.kapazitaet_kwh(daten) or (a.get("akku") or {}).get("kapazitaet_kwh")
    sp = next((w for w in a.get("wechselrichter", []) if "speicher" in modell.rollen_von(w.get("art"), w)), None)       # das Gerät mit der Rolle Speicher
    hyb = sp.get("name") if sp else None
    info = {"kapazitaet_kwh": kap, "entlade_min_soc": ENTLADEGRENZE_SOC, "entlade_quelle": "fest", "arbeitsmodus": None, "entlade_stand_s": None,
            "haengt_an": hyb, "art": (sp.get("art") if sp else None) or "hybrid", "spannung_v": None, "strom_a": None, "temp_c": None, "bms_ok": None}
    e = _hybrid_einstellung(daten)
    if e and e["alter_s"] <= EINSTELLUNG_MAX_ALTER_S:
        info.update(arbeitsmodus=e["modus"], entlade_stand_s=round(e["alter_s"]))
        if e["min_soc"] is not None:
            info.update(entlade_min_soc=float(e["min_soc"]), entlade_quelle="hybrid")
        else:
            info.update(entlade_min_soc=None, entlade_quelle="modus")                   # Manual, Peak Shaving, TOU: keine eindeutige Grenze
    if not h_aus and m is not None:
        info.update(spannung_v=getattr(m, "akku_v", None), strom_a=getattr(m, "akku_a", None), temp_c=getattr(m, "akku_temp_c", None), bms_ok=getattr(m, "bms_ok", None))
    return info


def _zugangsgeraet(daten, schluessel):
    """Schlüssel eines Geräts, für das Zugangsdaten gelten können (ein Fund oder Gerät mit Anmeldung, bisher nur HTTP-Geräte wie die OpenDTU)."""
    g = geraeteregister.lade(daten)["geraete"].get(schluessel)
    if g is None or g.get("art") != "http-geraet":
        raise zugaenge.ZugangFehler("Für dieses Gerät lassen sich keine Zugangsdaten hinterlegen")
    return schluessel


def _zugang_setzen(daten, d):
    zugaenge.setzen(_zugangsgeraet(daten, d.get("schluessel")), d.get("benutzer"), d.get("passwort"), zugaenge.pfad_fuer(daten))
    return zugaenge.gesetzt(d["schluessel"], zugaenge.pfad_fuer(daten))


def _zugang_pruefen(daten, schluessel):
    s = _zugangsgeraet(daten, schluessel)
    z = zugaenge.lesen(s, zugaenge.pfad_fuer(daten))
    if z is None:
        raise zugaenge.ZugangFehler("Es sind noch keine Zugangsdaten gespeichert")
    opendtu = treiberregister.dienst("opendtu-http")
    if opendtu is None:
        raise zugaenge.ZugangFehler("Für dieses Gerät gibt es keine Prüfung")
    ip = (geraeteregister.lade(daten)["geraete"][s].get("fund") or {}).get("adresse")
    return opendtu.zugang_pruefen(ip, z[0], z[1])


def _warte_auf_port(port, sekunden=15.0):
    ende = time.time() + sekunden
    while time.time() < ende:
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return
        except OSError:
            time.sleep(0.5)


def _dtu_einrichten(daten, d):
    """Richtet die DTU des Wechselrichters `schluessel` so ein, dass EMM sie führt (ohne `bestaetigt` nur die Vorschau)."""
    alle = anlage.lade(daten)["wechselrichter"]
    wr = next((x for x in alle if x.get("schluessel") == d.get("schluessel") and x.get("art") == "opendtu"), None)
    dienst = treiberregister.dienst("opendtu-zaehler")
    if wr is None or dienst is None:
        raise zugaenge.ZugangFehler("Dieses Gerät hängt an keiner DTU")
    ip = wr["ip"]
    z = zugaenge.lesen("http-geraet:%s" % ip, zugaenge.pfad_fuer(daten))
    if z is None:
        raise zugaenge.ZugangFehler("Zuerst die Anmeldung an der DTU speichern (bei der DTU unter den Geräten)")
    if netzleistung.wert(daten) is None:
        raise zugaenge.ZugangFehler("EMM hat gerade keinen Netzwert: zuerst den Netzzähler einrichten")
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, 80))                                    # nur um die eigene Adresse zur DTU hin zu erfahren, es wird nichts gesendet
        eigene = s.getsockname()[0]
    finally:
        s.close()
    daran = [{"serial": str(x["seriennr"]), "name": x.get("name"), "nennleistung_w": x.get("nennleistung_w"), "regelbar": x.get("regelbar") is True}
             for x in alle if x.get("art") == "opendtu" and x.get("ip") == ip]
    nummer = netzleistung.nummer_fuer(daten, ip)
    port, pfad = netzleistung.adresse(nummer)
    url = "http://%s:%d%s" % (eigene, port, pfad)
    bestaetigt = d.get("bestaetigt") is True
    wache = treiberregister.dienst("opendtu-ueberwachung")
    vorher = netzleistung.fuehrung(daten).get(ip)
    if bestaetigt and wache is not None:                       # erst vormerken: der Kommunikator öffnet dann den Port, den die DTU gleich testet
        wache.merke_fuehrung(daten, ip, url, [x["serial"] for x in daran if x["regelbar"]], time.time(), nummer)
        _warte_auf_port(port)
    r = dienst.einrichten(ip, z, url, daran, bestaetigt, erlaubt_w=netzleistung.wert(daten)["erlaubt_w"])
    if wache is not None:
        if r.get("ok") and (bestaetigt or not r.get("vorschau")):
            wache.merke_fuehrung(daten, ip, url, r.get("serials") or [], time.time(), nummer)   # ab jetzt überwacht EMM, ob sie wirklich regelt
        elif bestaetigt:
            wache.vergiss_fuehrung(daten, ip, vorher)
    return r


_dtu_updates = {}                    # IP -> {"laeuft", "schritt", "ergebnis"}
_dtu_schloss = threading.Lock()


def _dtu_update(daten, d):
    """Fassung der DTU anzeigen (`aktion` "stand"), nach Bestätigung einspielen ("start") und den Fortschritt melden ("fortschritt")."""
    wr = next((x for x in anlage.lade(daten)["wechselrichter"] if x.get("schluessel") == d.get("schluessel") and x.get("art") == "opendtu"), None)
    dienst = treiberregister.dienst("opendtu-firmware")
    if wr is None or dienst is None:
        raise zugaenge.ZugangFehler("Dieses Gerät hängt an keiner DTU")
    ip, aktion = wr["ip"], d.get("aktion")
    if aktion == "fortschritt":
        return dict(_dtu_updates.get(ip) or {"laeuft": False, "schritt": "", "ergebnis": None})
    z = zugaenge.lesen("http-geraet:%s" % ip, zugaenge.pfad_fuer(daten))
    if z is None:
        raise zugaenge.ZugangFehler("Zuerst die Anmeldung an der DTU speichern (bei der DTU unter den Geräten)")
    if aktion != "start":
        return dienst.stand(ip, z)
    if d.get("bestaetigt") is not True:
        raise zugaenge.ZugangFehler("Das Update braucht die ausdrückliche Bestätigung")
    with _dtu_schloss:
        if (_dtu_updates.get(ip) or {}).get("laeuft"):
            raise zugaenge.ZugangFehler("Für diese DTU läuft schon ein Update")
        st = _dtu_updates[ip] = {"laeuft": True, "schritt": "Start", "ergebnis": None}

    def tun():
        try:
            st["ergebnis"] = dienst.aktualisieren(ip, z, os.path.join(daten, zugaenge.UNTERORDNER, "dtu_sicherung"), lambda t: st.update(schritt=t))
        except Exception as e:                                  # noqa: BLE001 - der Fortschritt darf nicht hängen bleiben
            st["ergebnis"] = {"ok": False, "fehler": "%s: %s" % (type(e).__name__, e)}
        finally:
            st["laeuft"] = False
    threading.Thread(target=tun, daemon=True).start()
    return {"ok": True}


def _regel_warnung(daten, schluessel):
    """Beim Erlauben des Begrenzens: Warnungen, bevor geregelt wird (heute: Firmware der Wechselrichter an einer DTU). Leer, wenn es nichts zu sagen gibt."""
    wr = next((x for x in anlage.lade(daten)["wechselrichter"] if x.get("schluessel") == schluessel and x.get("art") == "opendtu"), None)
    dienst = treiberregister.dienst("opendtu-zaehler")
    if wr is None or dienst is None:
        return ""
    z = zugaenge.lesen("http-geraet:%s" % wr["ip"], zugaenge.pfad_fuer(daten))
    if z is None:
        return "Die Firmware ist noch nicht geprüft: dafür die Anmeldung an der DTU speichern."
    w = {"serial": str(wr["seriennr"]), "name": wr.get("name"), "nennleistung_w": wr.get("nennleistung_w")}
    erlaubt = einspeisung.wirksam_w(daten)
    return " ".join(dienst.pruefen(wr["ip"], [w], z, None if erlaubt >= einspeisung.KEINE_GRENZE_W else erlaubt)[1])


def _ladegrenzen(daten, akkus_gx):
    """Mögliche Ladeleistung je eingerichtetem Akku hinter einem Gateway (`geraeteregister.ladegrenze`) mit der aktuellen Akkuspannung und der Grenze, die der Akku meldet; nur Akkus, denen
    ein Laderegler zugewiesen ist. Nicht lesbar: leere Liste."""
    try:
        reg = geraeteregister.lade(daten)
        erg = []
        for k, g in reg["geraete"].items():
            if "akku" not in g or g["akku"].get("zustand") != "aktiv":
                continue
            live = next((a for a in akkus_gx or [] if a["name"] == g.get("name") and a["online"]), None)
            r = geraeteregister.ladegrenze(daten, k, live["v"] if live else None, live["ladestrom_max_a"] if live else None, reg)
            if r["laderegler"]:
                erg.append(dict(r, schluessel=k, name=g.get("name")))
        return erg
    except Exception:
        return []


def _akku_gx_info(info, akkus_gx):
    """Ergänzt die Akku-Angaben um Spannung, Strom und Temperatur des Akkus hinter dem Gateway, wenn der Hybrid keine liefert (Anlage ohne Hybrid)."""
    a = next((x for x in akkus_gx or [] if x["online"]), None)
    if a is not None and info.get("spannung_v") is None:
        info.update(spannung_v=a["v"], strom_a=a["a"], temp_c=a["temp_c"], haengt_an=info.get("haengt_an") or a["name"])
    return info


def _erzeuger_liste(daten, m, p, online, alter_g, ub, arten, je_name=None):
    """Die Geräte mit der Rolle Erzeuger aus der Anlage für die Oberfläche, in der Reihenfolge der Anlage: Bauart, Name, Rollen, Verbindung, Leistung (W, None =
    unbekannt), ob das Gerät einen Fehler meldet, und die Zahl der Verbindungsunterbrechungen heute. Beim Hybrid ist die Leistung die PV-Leistung
    (die AC-Leistung enthält den Akku). Leer oder nicht lesbar: der Hybrid und die übrigen Wechselrichter in `arten`."""
    fehlt = True
    try:
        anl = anlage.lade(daten)
        eintraege = [e for e in anl.get("wechselrichter", []) if isinstance(e, dict) and e.get("art")]
        fehlt = bool(anl.get("_fehlt"))
    except Exception:
        eintraege = []
    if not eintraege and fehlt:
        eintraege = [{"art": a, "name": a.upper()} for a in ("hybrid", *arten)]
    out = []
    for e in eintraege:
        art = e["art"]
        if "erzeuger" not in modell.rollen_von(art, e):
            continue
        if art in w.GEMESSENE_ERZEUGER:                  # nur über ein Messgerät gemessen (Balkon-PV am Shelly, Anlage hinter einem Zähler): keine eigene Verbindungsprüfung
            ok, fehler = True, False
            leistung = je_name[e.get("name")] if je_name and e.get("name") in je_name else p.get("shelly")      # je Gerät; ohne Einzelwert die Summe wie bisher
        elif art == "hybrid":
            ok = online["hybrid"]
            leistung = None if not ok else round(m.pv_w)
            fehler = bool(ok and (m.fehler or m.runmode in (3, 4)))
        else:
            ok = bool(online.get(art, False))
            leistung = p.get(art) if ok else None
            fehler = False
        out.append({"art": art, "name": e.get("name") or art.upper(), "rollen": list(modell.rollen_von(art, e)), "in_summen": modell.in_summen(e), "ok": ok, "leistung_w": leistung,
                    "fehler": fehler, "alter_s": None if alter_g.get(art) is None else round(alter_g[art]), "unterbrechungen": len(ub.get(art, []))})
    return out


def jetzt(daten):
    _SCHWELLE_WR = treiberregister.online_schwelle(ROLLE_WECHSELRICHTER)             # Online-Schwellen kommen aus den Treibern (Profil/Hersteller)
    _SCHWELLE_ZAEHLER = treiberregister.online_schwelle(ROLLE_NETZZAEHLER, 30.0)
    v = _lade(daten, 5.0)
    if not v.hybrid:
        return {"fehler": "keine Messwerte heute"}
    t, m = _letzte_gueltige(v.hybrid)
    alter = time.time() - (v.hybrid_letzte if v.hybrid_letzte and v.hybrid_letzte > t else t)      # Antwort der noch offenen Runde zählt mit
    arten = w.ac_arten(daten)                                      # übrige Wechselrichter der Anlage (heute PRO und MIC)
    ac = {dev: _letzter(v.ac.get(dev, []), time.time(), 120) for dev in arten}
    jetzt_t = time.time()
    # Verbindung je Gerät: Alter der letzten Antwort des RS485-Abfragers (Hybrid: letzte Messung, übrige: letzter Leistungswert)
    alter_g = {"hybrid": alter}
    for dev in arten:
        r = v.rs485_ac.get(dev) or []
        a = v.antworten.get(w.ANTWORT_LABEL.get(dev, dev)) or []          # jede erfolgreich gelesene Zeile zählt, nicht nur der Leistungsblock (der kommt nur alle 10 s)
        spaet = max(([r[-1][0]] if r else []) + ([max(a)] if a else []), default=None)
        alter_g[dev] = (jetzt_t - spaet) if spaet else None
    alter_g["zaehler"] = (jetzt_t - v.zaehler[-1][0]) if v.zaehler else None
    online = {k: (a is not None and a < (_SCHWELLE_ZAEHLER if k == "zaehler" else _SCHWELLE_WR)) for k, a in alter_g.items()}
    online["hybrid"] = online["hybrid"] and m.erreichbar
    ub = (_voll["antwort"] or {}).get("unterbrechungen", {}) if _voll["tag"] == _tag() else {}
    rs = regler_dienst.status_lesen(daten)
    shelly_w = _letzter(getattr(v, "shelly_ac", []), time.time(), 120)
    p = _punkt_geraete(m, ac, shelly_w)
    lasten_w, lasten_namen = _lasten_jetzt(daten)
    p["lasten_namen"] = lasten_namen
    netzquelle = w.netzquelle(daten)
    _offline_unbekannt(p, online, netzquelle)
    akkus_gx = _akkus_gx(daten, jetzt_t)
    _summen_ueber_rollen(daten, p, m, online, netzquelle, ac, shelly_w, lasten_w, akkus_gx)
    h_aus = not online["hybrid"]
    ohne_hybrid = bool(getattr(m, "ohne_hybrid", False))             # Zeitachse nur aus den Zählerwerten: die Anlage hat keinen Hybrid, also auch keine Anzeige dafür
    return {
        "zeit": time.time(), "fluss": p, "alter_hybrid_s": round(alter), "netzquelle": netzquelle, "akku": dict(_akku_gx_info(_akku_info(daten, m, h_aus), akkus_gx), ladegrenzen=_ladegrenzen(daten, akkus_gx), hinweise=akkuwerte.hinweise(daten), details=akkuwerte.details(daten), pflege=akkupflege.zeichen(daten, time.time())),
        "geraete": {
            **({} if ohne_hybrid else {"hybrid": {"ok": online["hybrid"], "runmode": None if h_aus else m.runmode, "fehler": None if h_aus else m.fehler, "leistung_w": p["hybrid"],
                                                  "soc": p["soc"], "pv_w": None if h_aus else round(m.pv_w), "akku_w": p["akku"]}}),
            **{dev: {"ok": online[dev], "leistung_w": p[dev]} for dev in arten},
        },
        "erzeuger": _erzeuger_liste(daten, m, p, online, alter_g, ub, arten,
                                    {n: _letzter(l, time.time(), 120) for n, l in (getattr(v, "erzeuger_je_name", None) or {}).items()}),
        "online_schwelle_s": _SCHWELLE_WR, "online_schwelle_zaehler_s": _SCHWELLE_ZAEHLER,
        "verbindung": {k: {"online": online[k], "alter_s": None if alter_g[k] is None else round(alter_g[k]),
                           "letzte_antwort": None if alter_g[k] is None else round(jetzt_t - alter_g[k]),
                           "unterbrechungen": len(ub.get(k, [])), "letzte_unterbrechung": list(ub[k][-1]) if ub.get(k) else None}
                       for k in (*(() if ohne_hybrid else ("hybrid",)), *arten, "zaehler")},
        "regler": ({"an": rs.get("an"), "dienst": rs.get("dienst"), "zustand": rs.get("zustand"), "haupt": rs.get("haupt"), "fehler": rs.get("fehler"),
                    "lebt": rs.get("lebt"), "alter_s": rs.get("alter_s")} if rs else None),
    }


def _summen(v, max_luecke_s=30.0, rollen=None):
    """Tagesenergien in kWh aus allen Hybrid-Messungen (volle Auflösung, damit kurze Spitzen nicht fehlen).
    Je Messung gilt der Wert bis zur nächsten, höchstens `max_luecke_s` Sekunden (Lücken zählen nicht mit)."""
    arten = sorted(set(v.ac) | set(treiberregister.standard_ac_arten()))                     # Referenzanlage: PRO und MIC stehen immer in den Summen; weitere Bauarten kommen aus den Verläufen
    s = {"produktion": 0.0, "hybrid": 0.0, **{a: 0.0 for a in arten}, "shelly": 0.0, "einspeisung": 0.0, "bezug": 0.0, "haus": 0.0, "akku_laden": 0.0, "akku_entladen": 0.0}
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
        s["produktion"] += p["pv"] * f
        s["hybrid"] += m.pv_w * f
        for a in arten:
            s[a] += ac[a] * f
        s["shelly"] += sh * f
        s["haus"] += p["haus"] * f
        s["einspeisung"] += max(p["netz"], 0) * f
        s["bezug"] += max(-p["netz"], 0) * f
        s["akku_laden"] += max(p["akku"] or 0, 0) * f
        s["akku_entladen"] += max(-(p["akku"] or 0), 0) * f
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


def _lasten_jetzt(daten, max_alter=180.0):
    """Aktuelle Leistung der besonderen Lasten (W) und Namen der laufenden, aus der letzten Protokollzeile; None, wenn zu alt oder nicht lesbar."""
    pfad = os.path.join(daten, "bericht", "last_schatten_%s.jsonl" % _tag())
    try:
        with open(pfad, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8192))
            r = json.loads(f.read().decode("utf-8", "replace").strip().splitlines()[-1])
    except (OSError, ValueError, IndexError):
        return None, []
    g = _lasten_gesamt(r)
    if g is None or r.get("t") is None or time.time() - r["t"] > max_alter:
        return None, []
    lw = r.get("lasten_w") if isinstance(r.get("lasten_w"), dict) else {}
    return g, sorted(n for n, x in lw.items() if x and x > 50)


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
    tag_iso = tag_iso or _tag()
    lv = _lasten_verlauf(daten, tag_iso) if daten is not None else []
    lt = [x[0] for x in lv]
    rollen = _rollen_karte(daten)
    arten = sorted(set(v.ac) | set(treiberregister.standard_ac_arten()))
    ts_ac = {a: [x[0] for x in v.ac.get(a, [])] for a in arten}
    ts_sh = [x[0] for x in getattr(v, "shelly_ac", [])]
    akku_vorb = _akkus_vorbereiten(v)
    for t, m in v.hybrid:
        if t - letzte < schritt_s or not m.erreichbar:
            continue
        letzte = t
        i = bisect.bisect_right(lt, t) - 1
        last = round(lv[i][1]) if i >= 0 and t - lt[i] <= 150 else 0
        ac = {a: _letzter(v.ac.get(a, []), t, 120, ts_ac[a]) for a in arten}
        p = _punkt_rollen(rollen, m, ac, _letzter(getattr(v, "shelly_ac", []), t, 120, ts_sh), last, _akkus_zum_zeitpunkt(akku_vorb, t))
        out.append([round(t), p["pv"], p["haus"], p["netz"], p["akku"], p["soc"], last])
    antwort = {"spalten": ["t", "pv", "haus", "netz", "akku", "soc", "lasten"], "daten": out, "summen": _summen(v, rollen=rollen),
               "unterbrechungen": {k: [[round(a), round(b)] for a, b in x] for k, x in w.unterbrechungen(v).items()}}
    if daten is not None:
        antwort["summen"]["lasten"] = _lasten_summe(daten, tag_iso)
    return antwort


def tag(daten):
    if _voll["antwort"] is None or _voll["tag"] != _tag():
        return {"spalten": ["t", "pv", "haus", "netz", "akku", "soc"], "daten": [], "laedt": True}
    return _voll["antwort"]


# ---- Statistik: fertige Tage einmal berechnen und ablegen (`statistik/tag_<Tag>.json` mit Kurve und Summen, `statistik/tage.json` als Verzeichnis der Summen).
# Nur Tage, an denen Hybrid, PRO, MIC und Netzzähler aufgezeichnet wurden (vorher fehlen Werte und die Summen wären falsch).
_stat = {"rechnet": None, "lock": threading.Lock()}
def _stat_geraete(daten):
    """Welche Aufzeichnungen an einem Tag vollständig vorliegen müssen: die Wechselrichter der Anlage und, wenn der Netzzähler ein Zähler am Adapter ist,
    der Zähler (bei CT-Klemmen als Netzquelle stecken die Netzwerte in den Aufzeichnungen des Wechselrichters)."""
    try:
        arten = list(modell.arten_der_anlage(anlage.lade(daten)))
    except Exception:
        arten = list(modell.arten_der_anlage(None))
    if "shelly" in arten:
        arten.remove("shelly")                      # Balkon-PV am Shelly gehört nicht zu den Pflicht-Aufzeichnungen (fehlt es, gilt 0 W)
    arten = [w.GEMESSENE_ERZEUGER.get(a, a) for a in arten]   # die Aufzeichnung heißt nicht immer wie die Geräteart (WLAN-Stick: `wlanstick_…`)
    if w.netzquelle(daten) == "extern":
        arten.append("zaehler")
    return tuple(arten)


def _stat_ordner(daten):
    return os.path.join(daten, "statistik")


def _stat_tage_lesen(daten):
    try:
        with open(os.path.join(_stat_ordner(daten), "tage.json"), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _stat_schreiben(pfad, obj):
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, pfad)


def _stat_vollstaendige_tage(daten):
    """Tage (ISO), für die alle Aufzeichnungen (`_stat_geraete`) vorliegen, ohne den heutigen."""
    tage = None
    try:
        namen = os.listdir(os.path.join(daten, "poll"))
    except OSError:
        return []
    for g in _stat_geraete(daten):
        s = set()
        for n in namen:
            if n.startswith(g + "_20") and ".jsonl" in n:
                s.add(n[len(g) + 1:len(g) + 11])
        tage = s if tage is None else tage & s
    return sorted(t for t in (tage or ()) if t < _tag())


def _stat_tag_berechnen(daten, tag_iso):
    leser = w.TagesLeser(daten, tag_iso)
    antwort = _tag_berechnen(leser.aktualisieren(), daten=daten, tag_iso=tag_iso)
    antwort.pop("unterbrechungen", None)
    antwort["tag"] = tag_iso
    ordner = _stat_ordner(daten)
    os.makedirs(ordner, exist_ok=True)
    _stat_schreiben(os.path.join(ordner, "tag_%s.json" % tag_iso), antwort)
    s = dict(antwort["summen"])
    s["lasten"] = (s.get("lasten") or {}).get("kwh")
    index = _stat_tage_lesen(daten)
    index[tag_iso] = s
    _stat_schreiben(os.path.join(ordner, "tage.json"), index)


def _statistik_aktualisieren(daten):
    """Hintergrund: fehlende fertige Tage nacheinander berechnen (rund eine halbe Minute je Tag), danach stündlich nach neuen Tagen sehen."""
    while True:
        try:
            for t in _stat_vollstaendige_tage(daten):
                if t in _stat_tage_lesen(daten):
                    continue
                _stat["rechnet"] = t
                try:
                    _stat_tag_berechnen(daten, t)
                except Exception:
                    pass                                       # der Tag wird in der nächsten Runde nochmals versucht
                time.sleep(5.0)
        except Exception:
            pass
        _stat["rechnet"] = None
        time.sleep(1800.0)


def statistik(daten):
    """Summen je Tag (fertige Tage aus der Ablage plus der laufende Tag live)."""
    tage = dict(_stat_tage_lesen(daten))
    live = _voll["antwort"] if _voll["tag"] == _tag() else None
    if live and live.get("summen"):
        s = dict(live["summen"])
        s["lasten"] = (s.get("lasten") or {}).get("kwh")
        tage[_tag()] = s
    return {"heute": _tag(), "tage": tage, "rechnet": _stat["rechnet"], "zeit": time.time()}


def statistik_kurve(daten, tag_iso):
    if tag_iso == _tag():
        return tag(daten)
    if len(tag_iso) != 10 or not all(c.isdigit() or c == "-" for c in tag_iso):
        return {"fehler": "ungültiger Tag"}
    try:
        with open(os.path.join(_stat_ordner(daten), "tag_%s.json" % tag_iso), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"fehler": "für diesen Tag gibt es keine Kurve"}


def _aktualisierung_sperre():
    """Sperrgrund für Einspielen und Zurückrollen oder None. Bisher: eine laufende Lastanalyse (der Dienst ist dann kurz nicht zu erreichen)."""
    try:
        if lasten.analyse_status().get("laeuft"):
            return "Eine Lastanalyse läuft"
    except Exception:
        pass
    return None


_konfig_cache = [0.0, []]


def _konfig_hinweise(daten, max_alter=20.0):
    """Hinweise zur Konfiguration (Konsistenzprüfung plus Abgleich der Abfrager-Dienste), kurz zwischengespeichert. Nur Lesen."""
    if time.time() - _konfig_cache[0] < max_alter:
        return _konfig_cache[1]
    try:
        erg = konsistenz.pruefe(daten) + dienste_abgleich(daten)["hinweise"]
    except Exception:
        erg = []
    _konfig_cache[0], _konfig_cache[1] = time.time(), erg
    return erg


# Lesen geht ohne Anmeldung; diese Abfragen gehören zu den Einstellungen und brauchen sie.
NUR_ANGEMELDET = ("/api/sicherung", "/api/watchdog", "/api/fernzugang", "/api/regler", "/api/system", "/api/geraete/einstellungen", "/api/netzbetreiber/qr", "/api/netzbetreiber/nachweis.pdf", "/api/stammdaten")
# Ohne Anmeldung ist nicht zu sehen, was man nicht darf: die Seite bekommt die Marke `emm-gast`; alles mit der Klasse `nur-angemeldet` und der Menüpunkt „Einstellungen“ sind weg.
GAST_KOPF = (b"<head><script>document.documentElement.classList.add('emm-gast')</script>"
             b"<style>.emm-gast .nur-angemeldet,.emm-gast nav.menue a[href^='/einstellungen']{display:none!important}</style>")
ANMELDESEITE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "anmelden_seite.html")


class Handler(http.server.BaseHTTPRequestHandler):
    anmeldung = True            # nur Tests schalten die Anmeldung ab

    def _kennzeichen(self):
        for teil in (self.headers.get("Cookie") or "").split(";"):
            name, _, wert = teil.strip().partition("=")
            if name == anmeldung.COOKIE:
                return wert
        return ""

    def _angemeldet(self):
        return not self.anmeldung or anmeldung.abgeschaltet(self.daten) or anmeldung.gueltig(self.daten, self._kennzeichen())

    def _seite(self, datei):
        with open(datei, "rb") as f:
            inhalt = f.read()
        if not self._angemeldet():
            inhalt = inhalt.replace(b"<head>", GAST_KOPF, 1)
        self._senden(200, "text/html; charset=utf-8", inhalt)

    def _cookie(self, kennzeichen, dauer):
        """dauer None: gilt bis der Browser geschlossen wird; 0: löschen."""
        return "%s=%s; Path=/; HttpOnly; SameSite=Strict%s" % (anmeldung.COOKIE, kennzeichen, "" if dauer is None else "; Max-Age=%d" % dauer)

    def _sitzung_antwort(self, code, inhalt, kennzeichen, dauer):
        b = json.dumps(inhalt).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Set-Cookie", self._cookie(kennzeichen, dauer))
        self.end_headers()
        self.wfile.write(b)

    def _anmeldung_post(self, pfad, d):
        """Anmelden, abmelden, Passwort ändern."""
        try:
            if pfad == "/api/anmeldung":
                bleiben = d.get("bleiben") is True
                k = anmeldung.anmelden(self.daten, d.get("benutzer"), d.get("passwort"), self.client_address[0], bleiben=bleiben)
                return self._sitzung_antwort(200, {"ok": True}, k, anmeldung.DAUER_S if bleiben else None)
            if pfad == "/api/abmelden":
                anmeldung.abmelden(self.daten, self._kennzeichen())
                return self._sitzung_antwort(200, {"ok": True}, "", 0)
            if not self._angemeldet():
                return self._senden(401, "application/json", json.dumps({"fehler": "Bitte anmelden"}))
            if pfad == "/api/anmeldung/schutz":
                if not isinstance(d.get("aktiv"), bool):
                    raise anmeldung.AnmeldeFehler("Ungültige Anfrage")
                anmeldung.schutz_setzen(self.daten, d["aktiv"])
                return self._senden(200, "application/json", json.dumps({"ok": True}))
            anmeldung.aendern(self.daten, d.get("alt"), d.get("neu"), behalten=self._kennzeichen())
            return self._senden(200, "application/json", json.dumps({"ok": True}))
        except anmeldung.AnmeldeFehler as e:
            return self._senden(400, "application/json", json.dumps({"fehler": str(e)}))

    daten = "/mnt/emmdata/data"

    def _prognose_antwort(self):
        aktuell = prognose.aktuell_lesen(self.daten)
        try:
            korr = prognose.korrektur(self.daten, aktuell) if aktuell else None
        except Exception:
            korr = None
        return {"aktuell": aktuell, "abgleich": prognose.abgleich_lesen(self.daten, 7), "korrektur": korr}

    def _senden(self, code, typ, body, cache=None):
        b = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", typ)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", cache or "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        pfad = self.path.split("?")[0]
        try:
            if pfad in NUR_ANGEMELDET and not self._angemeldet():
                return self._senden(401, "application/json", json.dumps({"fehler": "Bitte anmelden"}))
            if pfad == "/einstellungen" and not self._angemeldet():
                self.send_response(302)
                self.send_header("Location", "/anmelden?weiter=einstellungen")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if pfad == "/anmelden":
                with open(ANMELDESEITE, "rb") as f:
                    self._senden(200, "text/html; charset=utf-8", f.read())
            elif pfad == "/api/anmeldung":
                an = self._angemeldet()
                antwort = {"angemeldet": an}
                if self.anmeldung and anmeldung.abgeschaltet(self.daten):
                    antwort["aus"] = True
                elif an:
                    try:
                        antwort["standard"] = anmeldung.ist_standard(self.daten)
                    except anmeldung.AnmeldeFehler as e:
                        antwort["fehler"] = str(e)
                if an and self.anmeldung and anmeldung.verlaengern(self.daten, self._kennzeichen()):
                    return self._sitzung_antwort(200, antwort, self._kennzeichen(), anmeldung.DAUER_S)
                self._senden(200, "application/json", json.dumps(antwort))
            elif pfad in ("/", "/start", "/index.html"):
                self._seite(SEITE)
            elif pfad in SYMBOLE:
                datei, typ = SYMBOLE[pfad]
                with open(os.path.join(SYMBOL_ORDNER, datei), "rb") as f:
                    self._senden(200, typ, f.read(), cache="public, max-age=86400")
            elif pfad == "/api/jetzt":
                self._senden(200, "application/json", json.dumps(jetzt(self.daten)))
            elif pfad == "/api/spannung":
                self._senden(200, "application/json", json.dumps(spannung(self.daten)))
            elif pfad == "/api/zaehler":
                self._senden(200, "application/json", json.dumps(zaehler(self.daten)))
            elif pfad == "/api/tag":
                self._senden(200, "application/json", json.dumps(tag(self.daten)))
            elif pfad == "/api/statistik":
                self._senden(200, "application/json", json.dumps(statistik(self.daten)))
            elif pfad == "/api/statistik/kurve":
                abfrage = dict(p.split("=", 1) for p in (self.path.split("?", 1) + [""])[1].split("&") if "=" in p)
                self._senden(200, "application/json", json.dumps(statistik_kurve(self.daten, abfrage.get("tag", ""))))
            elif pfad == "/stromfluss":                       # alter Name der Übersicht: weiterleiten (ein #woche u. ä. bleibt im Browser erhalten)
                self.send_response(302)
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif pfad == "/geraete":
                self._seite(SEITE_GERAETE)
            elif pfad == "/api/geraete/einstellungen":
                self._senden(200, "application/json", json.dumps(geraete_einstellungen(self.daten)))
            elif pfad == "/lasten":                           # alte Lasten-Seite: ist in „Geräte“ aufgegangen
                self.send_response(302)
                self.send_header("Location", "/geraete")
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif pfad == "/informationen":
                self._seite(SEITE_INFORMATIONEN)
            elif pfad == "/netzbetreiber":
                self._seite(SEITE_NETZBETREIBER)
            elif pfad == "/api/netzbetreiber":
                self._senden(200, "application/json", json.dumps(_netzbetreiber_antwort(self.daten)))
            elif pfad == "/api/netzbetreiber/qr":
                self._senden(200, "application/json", json.dumps(eebus_konfig.qr(self.daten) or {}))
            elif pfad == "/api/netzbetreiber/protokoll":
                self._senden(200, "application/x-ndjson; charset=utf-8", "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in eebus_konfig.protokoll(self.daten)))
            elif pfad == "/api/stoerungen":
                self._senden(200, "application/json", json.dumps({"meldungen": stoerungen.aktuell(self.daten)}))
            elif pfad == "/api/netzbetreiber/nachweis.pdf":
                pdf = nachweis_pdf.erzeugen(self.daten, _anlagenname(), os.path.join(SYMBOL_ORDNER, "icon-192.png"))
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Disposition", 'attachment; filename="emm_nachweis_%s.pdf"' % _tag())
                self.send_header("Content-Length", str(len(pdf)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(pdf)
            elif pfad == "/api/netzbetreiber/nachweis":
                self._senden(200, "application/x-ndjson; charset=utf-8", "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in netzgrenze.nachweis(self.daten)))
            elif pfad == "/einstellungen":
                with open(SEITE_EINSTELLUNGEN, "rb") as f:
                    self._senden(200, "text/html; charset=utf-8", f.read())
            elif pfad == "/api/einstellungen":
                try:
                    anlage.leistung_uebernehmen(self.daten)         # Nennleistung aus der RS485-Aufzeichnung der Geräte
                except Exception:
                    pass                                             # darf die Anzeige nie verhindern
                try:
                    anlage.adapter_verknuepfen(self.daten)          # Gerät der Anlage <-> USB-RS485-Adapter nach Seriennummer
                except Exception:
                    pass
                try:
                    anlage.transport_ergaenzen(self.daten)          # Übertragungsweg je Gerät (`transport`) eintragen, wo er noch fehlt
                except Exception:
                    pass
                a_daten = anlage.lade(self.daten)
                adapter_liste, nz = _adapter_netz(self.daten, a_daten)
                try:
                    ek = erzeuger.kandidaten(self.daten)
                except Exception:
                    ek = []
                self._senden(200, "application/json", json.dumps({"anlage": a_daten, "suche": anlage.suche_status(self.daten), "akkuregeln": akkupuffer.lade(self.daten), "akkupflege": akkupflege.anzeige(self.daten, time.time()),
                                                                   "zusammenfassung": anlage.zusammenfassung(self.daten), "adapter": adapter_liste, "netzzaehler": nz,
                                                                   "erzeuger_kandidaten": ek, "lasten_suche_laeuft": bool(lasten.suche_status(self.daten).get("laeuft")),
                                                                   "modbus_suche": modbus_suche.suche_status(), "dienste": dienste_abgleich(self.daten)}))
            elif pfad == "/api/version":
                v = version.lese()
                self._senden(200, "application/json", json.dumps({"version": v, "kanal": version.kanal(v)}))
            elif pfad == "/leiste.js":
                with open(LEISTE_JS, "rb") as f:
                    self._senden(200, "application/javascript; charset=utf-8", f.read())
            elif pfad == "/api/aktualisierung":
                self._senden(200, "application/json", json.dumps(dict(aktualisierung.uebersicht(konfig_hinweise=_konfig_hinweise(self.daten)), gesperrt=_aktualisierung_sperre())))
            elif pfad == "/api/stammdaten":
                d = stammdaten.lesen(self.daten)
                self._senden(200, "application/json", json.dumps({"werte": d, "vorschlag": "" if d["anlage"] else sicherung_konfig.name_vorschlag(),
                                                                "eebus": stammdaten.eebus_kennung(self.daten)}))
            elif pfad == "/api/fernzugang":
                self._senden(200, "application/json", json.dumps(fernzugang_dienst.status()))
            elif pfad == "/api/lasthinweis":
                self._senden(200, "application/json", json.dumps({"hinweis": lasthinweis.hinweis(self.daten)}))
            elif pfad == "/api/regler":
                self._senden(200, "application/json", json.dumps({"einstellung": regler_dienst.lade(self.daten), "status": regler_dienst.status_lesen(self.daten),
                                                                  "geraete": regler_ampel.zeilen(self.daten), "jetzt": time.time()}))
            elif pfad == "/api/system":
                self._senden(200, "application/json", json.dumps(dict(systemstatus.lesen(self.daten), speicher_status=speicher_dienst.status(), ports=ports.liste(self.daten, self.server.server_address[1], (fernzugang_dienst.status().get("status") or {}).get("wg_port")))))
            elif pfad == "/api/watchdog":
                self._senden(200, "application/json", json.dumps({"schema": watchdog_konfig.schema_json(), "werte": watchdog_konfig.lade(), "zustand": watchdog_konfig.zustand_lesen(), "jetzt": time.time()}))
            elif pfad == "/api/sicherung":
                self._senden(200, "application/json", json.dumps({"schema": sicherung_konfig.schema_json(), "werte": sicherung_konfig.lade(),
                                                                   "passwort_gesetzt": sicherung_konfig.zugang_gesetzt(),
                                                                   "name_vorschlag": sicherung_konfig.name_vorschlag(),
                                                                   "entwickler": {k: v for k, v in sicherung_konfig.entwickler_lesen().items() if k != "code"}
                                                                   if sicherung_konfig.code_daten() is not None else None,
                                                                   "zustand": sicherung_konfig.zustand_lesen(), "jetzt": time.time()}))
            elif pfad == "/api/geraete":
                self._senden(200, "application/json", json.dumps(_geraete_antwort(self.daten)))
            elif pfad == "/api/geraete/suche":
                self._senden(200, "application/json", json.dumps(geraetesuche.status(self.daten)))
            elif pfad == "/api/erzeuger":
                self._senden(200, "application/json", json.dumps(erzeuger.live(self.daten)))
            elif pfad == "/api/lasten":
                self._senden(200, "application/json", json.dumps({"lasten": lasten.live(self.daten), "suche": lasten.suche_status(self.daten),
                                                                   "analyse": lasten.analyse_status(), "automatik": _automatik_mit_betrieb(self.daten),
                                                                   "treiber": dict(lasttreiber.konfig_lesen(self.daten), eigen=sorted(lasttreiber.zustand_lesen(self.daten)["eigen"]))}))
            elif pfad == "/api/prognose":
                self._senden(200, "application/json", json.dumps(self._prognose_antwort()))
            elif pfad == "/api/lasten/automatik":
                self._senden(200, "application/json", json.dumps(_automatik_mit_betrieb(self.daten)))
            elif pfad == "/api/lasten/suche":
                self._senden(200, "application/json", json.dumps(lasten.suche_status(self.daten)))
            else:
                self._senden(404, "text/plain; charset=utf-8", "nicht gefunden")
        except Exception as e:                       # die Anzeige darf nie abstürzen
            self._senden(500, "application/json", json.dumps({"fehler": str(e)}))

    def do_POST(self):
        """Nur die Lasten-Verwaltung (suchen, übernehmen, umbenennen, entfernen). Es gibt hier KEINEN Weg zu den Wechselrichtern."""
        pfad = self.path.split("?")[0]
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 10_000:
                return self._senden(413, "application/json", json.dumps({"fehler": "Anfrage zu groß"}))
            roh = self.rfile.read(n) if n else b"{}"
            d = json.loads(roh.decode("utf-8")) if roh.strip() else {}
            if not isinstance(d, dict):
                raise lasten.LastenFehler("Ungültige Anfrage")
            if pfad in ("/api/anmeldung", "/api/abmelden", "/api/anmeldung/passwort", "/api/anmeldung/schutz"):
                return self._anmeldung_post(pfad, d)
            if not self._angemeldet():
                return self._senden(401, "application/json", json.dumps({"fehler": "Bitte anmelden"}))
            if pfad == "/api/stammdaten":
                try:
                    return self._senden(200, "application/json", json.dumps({"ok": True, "werte": stammdaten.speichern(self.daten, d)}))
                except ValueError as e:
                    return self._senden(400, "application/json", json.dumps({"fehler": str(e)}))
            if pfad == "/api/netzbetreiber/probe":
                try:
                    if d.get("ende") is True:
                        netzprobe.beenden(self.daten)
                        eebus_konfig.melde(self.daten, "probe_ende")
                    else:
                        st = lastautomatik.status_lesen(self.daten)
                        if st is None or st.get("veraltet"):
                            raise ValueError("Die Lastautomatik läuft nicht, die Probe hätte keine Wirkung")
                        netzprobe.starten(self.daten, d.get("grenze_w"), d.get("minuten"))
                        eebus_konfig.melde(self.daten, "probe_start", grenze_w=d.get("grenze_w"), minuten=d.get("minuten"))
                except ValueError as e:
                    return self._senden(400, "application/json", json.dumps({"fehler": str(e)}))
                return self._senden(200, "application/json", json.dumps({"ok": True}))
            if pfad == "/api/netzbetreiber/schalten":
                try:
                    netzschalten.schalten_setzen(self.daten, d.get("an"))
                except ValueError as e:
                    return self._senden(400, "application/json", json.dumps({"fehler": str(e)}))
                return self._senden(200, "application/json", json.dumps({"ok": True}))
            if pfad == "/api/netzbetreiber/einspeisung":
                try:
                    einspeisung.speichern(self.daten, d.get("anteile"), d.get("fest_w"))
                except ValueError as e:
                    return self._senden(400, "application/json", json.dumps({"fehler": str(e)}))
                eebus_konfig.failsafe_abgleichen(self.daten)
                return self._senden(200, "application/json", json.dumps({"ok": True}))
            if pfad in ("/api/netzbetreiber/geraet", "/api/netzbetreiber/entfernen"):
                if pfad.endswith("geraet"):
                    netzgrenze.geraet_setzen(self.daten, d.get("geraet"), d.get("alt"))
                else:
                    netzgrenze.geraet_entfernen(self.daten, d.get("name"))
                eebus_konfig.failsafe_abgleichen(self.daten)
                return self._senden(200, "application/json", json.dumps({"ok": True}))
            if pfad in ("/api/netzbetreiber/ski", "/api/netzbetreiber/trennen", "/api/netzbetreiber/an"):
                if pfad.endswith("ski"):
                    eebus_konfig.ski_setzen(self.daten, d.get("ski"))
                elif pfad.endswith("/an"):
                    eebus_konfig.schalten(self.daten, d.get("an"))
                else:
                    eebus_konfig.trennen(self.daten)
                return self._senden(200, "application/json", json.dumps({"ok": True}))
            if pfad == "/api/lasten/suchen":
                gestartet = lasten.suche_starten(self.daten, d.get("netz"))
                self._senden(200, "application/json", json.dumps({"ok": True, "gestartet": gestartet}))
            elif pfad == "/api/lasten/uebernehmen":
                s = lasten.uebernehmen(self.daten, d.get("kennung"), d.get("ausgang", 0), d.get("name"), d.get("auf_shelly") is True)
                self._senden(200, "application/json", json.dumps({"ok": True, "schluessel": s}))
            elif pfad == "/api/lasten/umbenennen":
                lasten.umbenennen(self.daten, d.get("schluessel"), d.get("name"), d.get("auf_shelly") is True)
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/lasten/gruppe":
                lasten.gruppe_zuweisen(self.daten, d.get("schluessel"), d.get("gruppe"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/lasten/gruppe_umbenennen":
                lasten.gruppe_umbenennen(self.daten, d.get("alt"), d.get("neu"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/lasten/nennleistung":
                lasten.nennleistung_setzen(self.daten, d.get("schluessel"), d.get("watt"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/lasten/treiber":
                lasttreiber.konfig_speichern(self.daten, d.get("aktiv"), d.get("freigegeben"), d.get("timer_s"), d.get("retrigger_s"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/lasten/prioritaet":
                lasten.prioritaet_speichern(self.daten, d.get("reihenfolge"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/lasten/entfernen":
                lasten.entfernen(self.daten, d.get("schluessel"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/lasten/analyse":
                s = d.get("schluessel")
                if not isinstance(s, list) or not all(isinstance(x, str) for x in s) or len(s) > 20:
                    raise lasten.LastenFehler("Ungültige Anfrage")
                lasten.analyse_starten(self.daten, s)
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/lasten/schalten":
                erg = lasten.handschalten(self.daten, d.get("schluessel"), d.get("an"), d.get("minuten"))
                self._senden(200, "application/json", json.dumps({"ok": all(v == "ok" for v in erg.values()), "ergebnis": erg}))
            elif pfad == "/api/einstellungen/anlage":
                anlage.anlage_speichern(self.daten, d.get("breite"), d.get("laenge"), d.get("kapazitaet_kwh"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/einstellungen/akkupflege/jetzt":
                try:
                    akkupflege.auftrag(self.daten, d.get("an"), time.time(), d.get("art", "netz"))
                except ValueError as e:
                    return self._senden(400, "application/json", json.dumps({"fehler": str(e)}))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/einstellungen/akkupflege":
                try:
                    akkupflege.einstellungen_speichern(self.daten, d)
                except ValueError as e:
                    return self._senden(400, "application/json", json.dumps({"fehler": str(e)}))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/einstellungen/akkuregeln":
                try:
                    akkupuffer.speichern(self.daten, d.get("entladen_erlaubt"), d.get("reserve_soc"))
                except ValueError as e:
                    raise anlage.AnlageFehler(str(e))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/einstellungen/wr_suchen":
                self._senden(200, "application/json", json.dumps({"ok": True, "gestartet": anlage.suche_starten(d.get("netz"), self.daten)}))
            elif pfad == "/api/einstellungen/wr_uebernehmen":
                wieder = anlage.uebernehmen(self.daten, d.get("seriennr"), d.get("name"))
                self._senden(200, "application/json", json.dumps({"ok": True, "wiederhergestellt": bool(wieder)}))
            elif pfad == "/api/einstellungen/adapter_suchen":
                ok, text = adapter.scan_starten(str(d.get("adapter") or ""), daten=self.daten)
                self._senden(200, "application/json", json.dumps({"ok": ok, "text": text}))
            elif pfad == "/api/einstellungen/adapter_uebernehmen":
                wieder = anlage.adapter_uebernehmen(self.daten, str(d.get("adapter") or ""), d.get("name"))
                self._senden(200, "application/json", json.dumps({"ok": True, "wiederhergestellt": bool(wieder)}))
            elif pfad == "/api/einstellungen/netzzaehler_waehlen":
                a_daten = anlage.lade(self.daten)
                erlaubt = [k["id"] for k in _adapter_netz(self.daten, a_daten)[1]["kandidaten"] if k.get("nutzbar")]
                anlage.netzzaehler_waehlen(self.daten, d.get("quelle"), erlaubt)
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/einstellungen/erzeuger_uebernehmen":
                erzeuger.uebernehmen(self.daten, d.get("kennung"), d.get("komponente"), d.get("name"), d.get("nennleistung_w"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/einstellungen/watchdog_speichern":
                _, fehler = watchdog_konfig.speichern(d.get("werte"))
                if fehler:
                    raise anlage.AnlageFehler("; ".join(fehler))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/einstellungen/sicherung_speichern":
                _, fehler = sicherung_konfig.speichern(d.get("werte"))
                if fehler:
                    raise anlage.AnlageFehler("; ".join(fehler))
                if d.get("passwort"):
                    try:
                        sicherung_konfig.zugang_setzen(d["passwort"])
                    except ValueError as e:
                        raise anlage.AnlageFehler(str(e))
                self._senden(200, "application/json", json.dumps({"ok": True, "passwort_gesetzt": sicherung_konfig.zugang_gesetzt()}))
            elif pfad in ("/api/sicherung/code_erstellen", "/api/sicherung/code_uebernehmen", "/api/sicherung/code_entfernen",
                          "/api/sicherung/entwickler_schalten"):
                erg = {"ok": True}
                try:
                    if pfad.endswith("erstellen"):
                        erg["code"] = sicherung_konfig.code_erstellen(d.get("werte"), d.get("passwort"), d.get("anlage"))
                    elif pfad.endswith("uebernehmen"):
                        sicherung_konfig.code_uebernehmen(d.get("code"), d.get("anlage"))
                    elif pfad.endswith("entfernen"):
                        sicherung_konfig.code_entfernen()
                    else:
                        sicherung_konfig.entwickler_schalten(d.get("an") is True)
                except ValueError as e:
                    raise anlage.AnlageFehler(str(e))
                self._senden(200, "application/json", json.dumps(erg))
            elif pfad == "/api/sicherung/testen":
                if d.get("ziel") == "entwickler":
                    e = sicherung_konfig.entwickler_konfig()
                    if not e:
                        raise anlage.AnlageFehler("Zuerst den Zugangscode eintragen")
                    erg = sicherung.verbindung_testen(*e)
                    erg = {"ok": erg["ok"], "meldung": sicherung_konfig.verbergen(erg["meldung"]), "basis": None}
                else:
                    erg = sicherung.verbindung_testen(sicherung_konfig.lade(), sicherung_konfig.zugang_lesen())
                self._senden(200, "application/json", json.dumps(erg))
            elif pfad == "/api/regler/geraete":
                namen = d.get("geraete")
                neu = set(namen if isinstance(namen, list) else ()) - set(regler_dienst.lade(self.daten).get("geraete") or ())
                if neu and d.get("bestaetigt") is not True:
                    raise anlage.AnlageFehler("Zum Regeln freigeben braucht die ausdrückliche Bestätigung (bestaetigt)")
                regler_dienst.speichern_wahl(self.daten, namen)
                self._senden(200, "application/json", json.dumps({"ok": True, "einstellung": regler_dienst.lade(self.daten)}))
            elif pfad == "/api/regler/schutz":
                an = d.get("an")
                if an is not None and (not isinstance(an, bool) or d.get("bestaetigt") is not True):
                    raise anlage.AnlageFehler("Den Schutz schalten braucht Ja oder Nein und die ausdrückliche Bestätigung (bestaetigt)")
                geraet = str(d.get("geraet"))
                if geraet not in {z["geraet"] for z in regler_ampel.zeilen(self.daten) if z["schutz"]["art"] == "einstellbar"}:
                    raise anlage.AnlageFehler("Für dieses Gerät ist kein Ausfallschutz einzustellen")
                self._senden(200, "application/json", json.dumps(regler_ampel.schutz_setzen(self.daten, geraet, an)))
            elif pfad == "/api/regler/schalten":
                an = d.get("an")
                if an is True and d.get("bestaetigt") is not True:
                    raise anlage.AnlageFehler("Einschalten braucht die ausdrückliche Bestätigung (bestaetigt)")
                regler_dienst.speichern(self.daten, an)
                self._senden(200, "application/json", json.dumps({"ok": True, "einstellung": regler_dienst.lade(self.daten)}))
            elif pfad == "/api/fernzugang/pruefen":
                a = fernzugang_kern.antwort_lesen(d.get("text"))
                self._senden(200, "application/json", json.dumps({"ok": True, "beschreibung": fernzugang_kern.beschreibung(a)}))
            elif pfad == "/api/fernzugang/anfordern":
                self._senden(200, "application/json", json.dumps(fernzugang_dienst.anfordern(d.get("art"), d)))
            elif pfad == "/api/aktualisierung/speichern":
                _, fehler = aktualisierung.speichern(d.get("werte"))
                if fehler:
                    raise anlage.AnlageFehler("; ".join(fehler))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/aktualisierung/anfordern":
                aktualisierung.anfordern(d.get("art"), aktualisierung.lade(), gesperrt=_aktualisierung_sperre())
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/system/speicher":
                try:
                    speicher_dienst.anfordern(d.get("uuid"), systemstatus.laufwerke(self.daten))
                    self._senden(200, "application/json", json.dumps({"ok": True}))
                except speicher_dienst.SpeicherFehler as e:
                    self._senden(400, "application/json", json.dumps({"fehler": str(e)}))
            elif pfad == "/api/aktualisierung/erinnern":
                aktualisierung.erinnern(d.get("stunden"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/aktualisierung/quittieren":
                aktualisierung.quittieren()
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/sicherung/jetzt":
                sicherung_konfig.jetzt_anfordern(sicherung_konfig.jetzt_entwickler() if d.get("ziel") == "entwickler" else None)
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/einstellungen/erzeuger_begrenzen":
                from emm.betrieb import begrenzen
                e = regler_dienst.lade(self.daten)
                if e["an"] and d.get("schluessel") in (e.get("geraete") or ()):            # nie zwei, die dasselbe Gerät steuern
                    raise anlage.AnlageFehler("Dieses Gerät führt gerade der Regler. Zum Begrenzen von Hand erst dort abwählen.")
                erg = begrenzen.senden(d.get("schluessel"), d.get("prozent"), d.get("dauer_s"))
                self._senden(200 if erg.get("ok") else 400, "application/json", json.dumps(erg))
            elif pfad == "/api/einstellungen/erzeuger_einstellen":
                erzeuger.einstellen(self.daten, d.get("schluessel"), d.get("vorzeichen"), d.get("abschalten"), d.get("regelbar"))
                warnung = _regel_warnung(self.daten, d.get("schluessel")) if d.get("regelbar") is True else ""
                self._senden(200, "application/json", json.dumps({"ok": True, "warnung": warnung}))
            elif pfad == "/api/einstellungen/wr_speichern":
                anlage.eingaenge_speichern(self.daten, d.get("schluessel"), d.get("name"), d.get("eingaenge"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/einstellungen/wr_entfernen":
                anlage.entfernen(self.daten, d.get("schluessel"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/geraete/hinweis":
                self._senden(200, "application/json", json.dumps({"ok": True, "hinweis": geraeteregister.hinweis(
                    self.daten, d.get("schluessel"), d.get("funktion"), d.get("aktiv"))}))
            elif pfad == "/api/geraete/schalten":
                if d.get("bestaetigt") is not True:                      # Umschalten nur nach dem Hinweistext, nie ohne ausdrückliche Bestätigung
                    raise geraeteregister.RegisterFehler("Bitte zuerst den Hinweis lesen und bestätigen")
                self._senden(200, "application/json", json.dumps(dict(geraeteregister.schalten(
                    self.daten, d.get("schluessel"), d.get("funktion"), d.get("aktiv")), ok=True)))
            elif pfad == "/api/einstellungen/modbus_suchen":
                self._senden(200, "application/json", json.dumps({"ok": True, "gestartet": modbus_suche.suche_starten(self.daten, d.get("netz"))}))
            elif pfad == "/api/geraete/einrichten":
                self._senden(200, "application/json", json.dumps(dict(geraeteregister.einrichten(
                    self.daten, d.get("schluessel"), d.get("funktion"), d.get("name"), d.get("komponente"), d.get("ausgang"), d.get("nennleistung_w"),
                    d.get("auf_shelly") is True, d.get("weg") or None), ok=True)))
            elif pfad == "/api/geraete/adapter_fund":
                self._senden(200, "application/json", json.dumps({"ok": True, "schluessel": geraeteregister.adapter_erkennen(self.daten, str(d.get("adapter") or ""))}))
            elif pfad == "/api/geraete/fund_status":
                n = geraeteregister.fund_status_setzen(self.daten, d.get("schluessel") if "schluessel" in d else None, d.get("status") or "gesehen")
                self._senden(200, "application/json", json.dumps({"ok": True, "geaendert": n}))
            elif pfad == "/api/geraete/entfernen":
                if d.get("bestaetigt") is not True:
                    raise geraeteregister.RegisterFehler("Bitte zuerst den Hinweis lesen und bestätigen")
                geraeteregister.entfernen(self.daten, d.get("schluessel"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/geraete/laderegler":
                geraeteregister.laderegler_setzen(self.daten, d.get("schluessel"), d.get("max_ladestrom_a"), d.get("akku"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/geraete/akku_grenze":
                geraeteregister.akku_grenze_setzen(self.daten, d.get("schluessel"), d.get("max_ladestrom_a"))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/geraete/suche_starten":
                self._senden(200, "application/json", json.dumps({"ok": True, "gestartet": geraetesuche.starten(self.daten)}))
            elif pfad == "/api/geraete/suchauswahl":
                self._senden(200, "application/json", json.dumps({"ok": True, "auswahl": geraetesuche.speichere_auswahl(self.daten, d.get("auswahl"))}))
            elif pfad == "/api/einstellungen/dtu_einrichten":
                self._senden(200, "application/json", json.dumps(_dtu_einrichten(self.daten, d)))
            elif pfad == "/api/einstellungen/dtu_abschaltung":
                dienst = treiberregister.dienst("opendtu-abschaltung")
                self._senden(200, "application/json", json.dumps({"text": dienst.text(self.daten, d.get("schluessel")) if dienst else ""}))
            elif pfad == "/api/einstellungen/dtu_update":
                self._senden(200, "application/json", json.dumps(_dtu_update(self.daten, d)))
            elif pfad == "/api/geraete/zugang":
                self._senden(200, "application/json", json.dumps(dict(_zugang_setzen(self.daten, d), ok=True)))
            elif pfad == "/api/geraete/zugang_pruefen":
                self._senden(200, "application/json", json.dumps(dict(_zugang_pruefen(self.daten, d.get("schluessel")), ok=True)))
            elif pfad == "/api/geraete/zugang_loeschen":
                zugaenge.loeschen(_zugangsgeraet(self.daten, d.get("schluessel")), zugaenge.pfad_fuer(self.daten))
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/geraete/kapazitaet":
                geraeteregister.kapazitaet_setzen(self.daten, d.get("schluessel"), d.get("kwh"), d.get("quelle") or "manuell")
                self._senden(200, "application/json", json.dumps({"ok": True}))
            elif pfad == "/api/lasten/analyse_abbrechen":
                self._senden(200, "application/json", json.dumps({"ok": True, "abgebrochen": lasten.analyse_abbrechen()}))
            else:
                self._senden(404, "application/json", json.dumps({"fehler": "nicht gefunden"}))
        except (fernzugang_kern.FernzugangFehler, fernzugang_dienst.FernzugangDienstFehler, geraetesuche.SuchFehler, zugaenge.ZugangFehler, lasten.LastenFehler, geraeteregister.RegisterFehler, anlage.AnlageFehler, aktualisierung.AktualisierungFehler, modbus_suche.SucheFehler, regler_dienst.ReglerDienstFehler) as e:
            self._senden(400, "application/json", json.dumps({"fehler": str(e)}))
        except UnicodeDecodeError:
            self._senden(400, "application/json", json.dumps({"fehler": "Ungültige Anfrage"}))
        except ValueError as e:
            self._senden(400, "application/json", json.dumps({"fehler": str(e) if self.path.startswith("/api/netzbetreiber/") else "Ungültige Anfrage"}))
        except Exception as e:
            self._senden(500, "application/json", json.dumps({"fehler": str(e)}))

    def log_message(self, *a):
        pass


def _geraete_antwort(daten):
    """Geräteliste mit Funktionen und Akkupaket. Fehlt das Register oder ein Gerät, wird es aus den Konfigurationsdateien ergänzt (ändert diese nie)."""
    try:
        geraeteregister.aufbauen(daten)
    except OSError:
        pass                                                     # schreibgeschützt: die Anzeige nutzt das Vorhandene
    return {"geraete": geraeteregister.geraete(daten), "akku": geraeteregister.akku_paket(daten)}


_AN_CACHE = {"t": 0.0, "daten": None, "wert": None}
_AN_LOCK = threading.Lock()


def _adapter_netz(daten, a_daten):
    """Adapterliste und Netzzähler-Kandidaten; die Auswertung der Aufzeichnungen kostet auf dem Pi einige Sekunden, darum 10 s zwischengespeichert."""
    with _AN_LOCK:
        if _AN_CACHE["wert"] is not None and _AN_CACHE["daten"] == daten and time.time() - _AN_CACHE["t"] < 10:
            adapter_liste, kand = _AN_CACHE["wert"]
        else:
            try:
                adapter_liste = adapter.status(daten)
            except Exception:
                adapter_liste = []
            try:
                kand = netzzaehler.kandidaten(daten, a_daten, adapter_liste)
            except Exception:
                kand = []
            _AN_CACHE.update({"t": time.time(), "daten": daten, "wert": (adapter_liste, kand)})
    return adapter_liste, {"kandidaten": kand, "gewaehlt": netzzaehler.gewaehlt(a_daten)}


def _nachweise_ablegen(daten):
    """Hintergrund: stündlich die Tagesnachweise für den Netzbetreiber nachholen (nur Tage mit eingeschaltetem Empfang)."""
    while True:
        try:
            nachweis_pdf.ablegen(daten, _anlagenname(), os.path.join(SYMBOL_ORDNER, "icon-192.png"))
        except Exception as e:                                      # darf die Oberfläche nie stören
            print("Nachweis ablegen: %s" % e, flush=True)
        time.sleep(3600)


def main(args):
    import argparse
    ap = argparse.ArgumentParser(prog="emm gui")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--daten", default="/mnt/emmdata/data")
    ap.add_argument("--host", default="0.0.0.0")
    a = ap.parse_args(args)
    Handler.daten = a.daten
    threading.Thread(target=_voll_aktualisieren, args=(a.daten,), daemon=True).start()
    threading.Thread(target=_statistik_aktualisieren, args=(a.daten,), daemon=True).start()
    threading.Thread(target=_nachweise_ablegen, args=(a.daten,), daemon=True).start()
    srv = http.server.ThreadingHTTPServer((a.host, a.port), Handler)
    print("GUI auf %s:%d (Anzeige und Lasten-Verwaltung, schreibt nie auf Wechselrichter)" % (a.host, a.port), flush=True)
    srv.serve_forever()
    return 0
