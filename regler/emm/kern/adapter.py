"""USB-RS485-Adapter finden, den daran hängenden Geräten zuordnen und neue Geräte vorsichtig erkennen (Geräte-Schicht, Abschnitt 10).

Adapter heißen nach ihrem USB-Treiber und der Seriennummer des Adapters: "USB RS485 Adapter – BH000DEMO". Quelle sind die festen Namen unter
`/dev/serial/by-id`, nicht der Aufkleber und nicht die Nummer des USB-Anschlusses.

Zwei Fälle:
  * Der Adapter gehört schon einem Abfrager-Dienst (`/etc/emm/poller/<satz>.env`): Es wird NICHT auf die Leitung gesendet (ein Master je Leitung).
    Das Gerät wird aus der Aufzeichnung erkannt (Kennung, Nennleistung, Zählerwerte), sonst nichts.
  * Der Adapter ist frei: Erst wird 2,5 s nur zugehört. Ist Verkehr auf der Leitung, bricht die Suche ab (ein anderer Master fragt). Sonst werden
    nur kleine FC3/FC4-Leseanfragen aus den Erkennungsregeln der Profile gestellt (`erkennung.py`), bei 19200 und 9600 Baud, Adresse 1.
Es wird nie geschrieben.
"""
import glob
import os
import re
import select
import threading
import time

from emm.kern import erkennung, geraetedaten, treiberregister
from emm.kern.treiber_schnittstelle import ROLLE_NETZZAEHLER, ROLLE_WECHSELRICHTER

BY_ID = "/dev/serial/by-id"
ENV_GLOB = "/etc/emm/poller/*.env"
KOMM_GLOB = "/etc/emm/kommunikator/*.toml"       # Kommunikator (PLAN_KOMMUNIKATOR.md): ein Dienst je Verbindung
BAUDRATEN = (19200, 9600)
LAUSCHEN_S = 2.5
ANTWORT_S = 0.7
PAUSE_S = 0.3
ALLE_ADRESSEN = tuple(range(1, 248))
WEITERE_ANTWORT_S = 0.3          # Wartezeit je Anfrage an die Adressen 2 bis 247: ein Gerät an der Leitung antwortet in wenigen zehn Millisekunden
WEITERE_PAUSE_S = 0.05
STILL_GENUG = 2                  # so viele unbeantwortete Anfragen, dann gilt eine weitere Adresse als unbesetzt


def _treiber(art):
    """Treiber einer Bauart aus dem Register; die Art `zaehler` meint den Netzzähler der Anlage."""
    return treiberregister.netzzaehler() if art == "zaehler" else treiberregister.treiber_fuer(art)


def _wechselrichter(art):
    t = treiberregister.treiber_fuer(art)
    return t if t is not None and t.rolle == ROLLE_WECHSELRICHTER else None


class _Tabelle:
    """Nur lesende Tabelle `Bauart -> Wert`, die aus den Treibern im Register gebildet wird (statt fester Namen im Kern)."""

    def __init__(self, wert):
        self._wert = wert

    def get(self, art, standard=None):
        t = _treiber(art) if isinstance(art, str) else None
        w = self._wert(t) if t is not None else None
        return standard if w is None else w

    def __getitem__(self, art):
        w = self.get(art)
        if w is None:
            raise KeyError(art)
        return w


KURZ = _Tabelle(lambda t: t.kurzname or t.art)
ART_ZU_PROFIL = _Tabelle(lambda t: t.profil_name())


def art_zu_profil_name(profilname):
    """Bauart (für den Zähler: `zaehler`) zu einem Profilnamen der Erkennung oder `None`."""
    for t in treiberregister.alle().values():
        if t.profil_name() == profilname:
            return "zaehler" if t.rolle == ROLLE_NETZZAEHLER else t.art
    return None

_schloss = threading.Lock()
_scan = {}          # adapter-id -> {"laeuft", "ergebnis", "fehler", "ende"}


def adapter_liste(by_id=BY_ID):
    """Alle USB-Seriell-Adapter: [{id, name, treiber, port, real}]; id ist die Seriennummer des Adapters."""
    erg = []
    try:
        namen = sorted(os.listdir(by_id))
    except OSError:
        return erg
    for n in namen:
        m = re.match(r"usb-(.+)_([^_]+)-if\d+-port\d+$", n)
        if not m:
            continue
        pfad = os.path.join(by_id, n)
        erg.append({"id": m.group(2), "name": "USB RS485 Adapter – %s" % m.group(2), "treiber": m.group(1), "port": pfad, "real": os.path.realpath(pfad)})
    return erg


def poller_belegung(env_glob=None, komm_glob=None):
    """{realpath des Ports: {"dienst", "satz", "baud"}} nach den Einstellungen der Abfrager-Dienste.
    Ohne Angabe: `/etc/emm/poller/*.env`.
    Dazu gehören die Verbindungen des Kommunikators (`komm_glob`, Vorgabe `/etc/emm/kommunikator/*.toml`, nur wenn `env_glob` nicht vorgegeben ist): auch ihre Anschlüsse sind belegt."""
    muster = [env_glob] if env_glob else [ENV_GLOB]
    if komm_glob is None and not env_glob:
        komm_glob = KOMM_GLOB
    erg, gesehen = {}, set()
    for m in muster:
        for pfad in sorted(glob.glob(m)):
            satz_name = os.path.basename(pfad)[:-4]
            if satz_name in gesehen:
                continue
            werte = {}
            try:
                with open(pfad, encoding="utf-8") as f:
                    for z in f:
                        if "=" in z and not z.lstrip().startswith("#"):
                            k, v = z.strip().split("=", 1)
                            werte[k] = v
                dienst = "emm-poller@%s" % satz_name
                erg[os.path.realpath(werte["PORT"])] = {"dienst": dienst, "satz": werte.get("SATZ"), "baud": int(werte.get("BAUD", "19200"))}
                gesehen.add(satz_name)
            except (OSError, KeyError, ValueError):
                continue
    if komm_glob:
        import tomllib
        for pfad in sorted(glob.glob(komm_glob)):
            try:
                with open(pfad, "rb") as f:
                    d = tomllib.load(f)
                name = os.path.splitext(os.path.basename(pfad))[0]
                geraete = d.get("geraet") or []
                if not isinstance(d["port"], str):                 # Verbindung über das Netz (TCP-Port als Zahl): belegt keinen Adapter
                    continue
                erg[os.path.realpath(d["port"])] = {"dienst": "emm-kommunikator@%s" % name, "satz": (geraete[0].get("name") if geraete else None),
                                                     "baud": int(d.get("baud", 19200))}
            except (OSError, KeyError, ValueError):
                continue
    return erg


def standardname(g):
    """Vorschlag für den Namen eines neuen Geräts: Gerätetyp und Leistung, zum Beispiel "X3-Hybrid G4 8 kW"."""
    teile = [g.get("modell") or KURZ.get(g.get("art"), "Gerät")]
    if g.get("nennleistung_w"):
        teile.append("%g kW" % (g["nennleistung_w"] / 1000.0))
    return " ".join(teile)


def kurzform(g):
    """Kurze Beschreibung für die Zuordnungsliste, zum Beispiel: Hybrid · X3-Hybrid G4 · 8 kW · 19200 Bd · Adr. 1."""
    teile = [KURZ.get(g.get("art"), g.get("art") or "Gerät")]
    if g.get("modell"):
        teile.append(g["modell"])
    if g.get("nennleistung_w"):
        teile.append(("%g kW" % (g["nennleistung_w"] / 1000.0)))
    if g.get("baud"):
        teile.append("%d Bd" % g["baud"])
    if g.get("adresse"):
        teile.append("Adr. %d" % g["adresse"])
    return " · ".join(teile)


def _erkannt_aus_aufzeichnung(daten, satz, baud, mit_serie=False):
    """Gerät an einem Adapter, der einem Abfrager gehört, nach der Aufzeichnung. None, wenn nichts Passendes aufgezeichnet ist."""
    wr = _wechselrichter(satz)
    if wr is not None:
        info = geraetedaten.aus_aufzeichnung(daten, satz, mit_serie=mit_serie)
        if not info:
            return None
        g = {"art": satz, "profil": ART_ZU_PROFIL[satz], "modell": info.get("modell") or wr.modell_vorgabe,
             "nennleistung_w": info.get("nennleistung_w"), "baud": baud, "adresse": 1, "quelle": "Aufzeichnung"}
        if info.get("akku_vorhanden") is not None:                      # nur Geräte mit Akku-Angaben (Hybrid)
            g["akku_erkannt"] = bool(info["akku_vorhanden"])
            g["soc"] = info.get("soc")
        if mit_serie and info.get("seriennr"):
            g["seriennr"] = info["seriennr"]
        return g
    if satz == "zaehler":
        regs = geraetedaten.letzte_regs(daten, "zaehler", 4, 0x2000, 70)
        profile = erkennung.lade_profile()
        zt = treiberregister.netzzaehler()
        p = profile.get(zt.profil_name()) if zt else None
        if regs and p and all(erkennung.sonde_passt(s, regs[:s["anzahl"]]) for s in p["erkennung"]["sonde"]):
            return {"art": "zaehler", "profil": zt.profil_name(), "modell": zt.modell_vorgabe, "nennleistung_w": None, "baud": baud, "adresse": 1, "quelle": "Aufzeichnung"}
    return None


def status(daten, by_id=BY_ID, env_glob=None):
    """Liste für die Oberfläche: je Adapter Name, Belegung, erkanntes Gerät (Kurzform), laufender oder letzter Suchlauf."""
    belegung = poller_belegung(env_glob)
    erg = []
    for a in adapter_liste(by_id):
        b = belegung.get(a["real"])
        eintrag = {"id": a["id"], "name": a["name"], "treiber": a["treiber"], "port": a["port"], "belegt_von": b["dienst"] if b else None}
        if b:
            g = _erkannt_aus_aufzeichnung(daten, b["satz"], b["baud"])
            eintrag["gerat"] = dict(g, kurz=kurzform(g), name_vorschlag=standardname(g)) if g else None
            eintrag["hinweis"] = None if g else "Dienst %s fragt ab, aber es liegt noch keine passende Aufzeichnung vor." % b["dienst"]
        else:
            with _schloss:
                s = dict(_scan.get(a["id"]) or {})
            eintrag["scan"] = {"laeuft": bool(s.get("laeuft")), "fehler": s.get("fehler"), "ende": s.get("ende")}
            g = s.get("ergebnis")
            eintrag["gerat"] = dict(g, kurz=kurzform(g), name_vorschlag=standardname(g)) if g else None
            eintrag["hinweis"] = "Frei: nicht von einem Dienst belegt. „Suchen“ horcht erst und fragt nur lesend." if not g and not s.get("laeuft") and not s.get("fehler") else None
        erg.append(eintrag)
    return erg


# ---------- aktive, vorsichtige Suche an einem freien Adapter ----------

def _lauschen(fd, sekunden):
    """Zuhören: gibt die Anzahl der gehörten Bytes zurück (0 = Leitung still)."""
    ende = time.time() + sekunden
    n = 0
    while time.time() < ende:
        r, _, _ = select.select([fd], [], [], 0.1)
        if r:
            n += len(os.read(fd, 512))
            if n:
                break
    return n


def _an_adresse(bus, profile, sonden, baud, adresse, pause_s):
    """Fragt eine Adresse ab: `("gerat", g)`, `("fehler", Text)` oder `None`, wenn dort nichts Bekanntes antwortet. An Adresse 1 werden alle Sonden gestellt; jede
    weitere gilt als unbesetzt, sobald `STILL_GENUG` Anfragen ganz ohne Antwort blieben (eine abgelehnte Anfrage ist eine Antwort)."""
    erste = adresse == 1
    warten, pause = (ANTWORT_S, pause_s) if erste else (min(ANTWORT_S, WEITERE_ANTWORT_S), min(pause_s, WEITERE_PAUSE_S))
    antworten, still, gehoert = {}, 0, False
    for fc, start, anzahl in sonden:
        try:
            antworten[(fc, start, anzahl)] = bus.lesen(adresse, fc, start, anzahl, timeout=warten)
            gehoert = True
        except Exception as ex:
            antworten[(fc, start, anzahl)] = None
            if getattr(ex, "ausnahme", False):
                gehoert = True
            else:
                still += 1
        time.sleep(pause)
        if not erste and not gehoert and still >= STILL_GENUG:
            return None
    st, treffer = erkennung.erkenne(profile, lambda fc, s, a: antworten.get((fc, s, a)))
    if st == "mehrdeutig":
        return "fehler", "Mehrere Profile passen an Adresse %d (%s). Es wird nicht geraten." % (adresse, ", ".join(treffer))
    if st != "erkannt":
        return None
    art = art_zu_profil_name(treffer[0])
    g = {"art": art, "profil": treffer[0], "baud": baud, "adresse": adresse, "modell": None, "nennleistung_w": None, "quelle": "Suche"}
    wr = _wechselrichter(art)
    if wr is not None:
        kstart = wr.kennung_block()[1]
        leist = wr.nennleistung_block()[1]
        try:
            k = bus.lesen(adresse, 3, kstart, 21, timeout=ANTWORT_S)
            g["modell"] = geraetedaten.text(k[14:21]) or wr.modell_vorgabe
            g["seriennr"] = geraetedaten.text(k[0:7]) or None
            time.sleep(pause_s)
            g["nennleistung_w"] = geraetedaten.nennleistung_aus_regs(art, 3, leist, bus.lesen(adresse, 3, leist, 1, timeout=ANTWORT_S))
        except Exception:
            pass
    else:
        zt = _treiber(art)
        g["modell"] = zt.modell_vorgabe if zt else None
    return "gerat", g


def suche_an_adapter(port, oeffnen, bus_klasse, profile=None, lauschen_s=LAUSCHEN_S, pause_s=PAUSE_S, baudraten=BAUDRATEN, lauscher=None, adressen=(1,),
                     fortschritt=None):
    """Eine Suche an einem freien Adapter. Gibt ein Dict mit "gerat" (das erste erkannte) und "gerate" (alle) oder mit "fehler" zurück. An einer Leitung gilt eine
    Baudrate: Antwortet bei der ersten etwas, wird die zweite nicht mehr versucht. `oeffnen(port, baud)` und `bus_klasse(fd=...)` sind einsetzbar, damit die
    Suche ohne echte Schnittstelle getestet werden kann. Sendet nur FC3/FC4-Lesetelegramme."""
    profile = profile or erkennung.lade_profile()
    if not profile:
        return {"fehler": "Keine Geräteprofile mit Erkennungsregeln gefunden."}
    sonden = erkennung.sonden_aller_profile(profile)
    fd = oeffnen(port, baudraten[0])
    try:
        if (lauscher or _lauschen)(fd, lauschen_s):
            return {"fehler": "Auf der Leitung ist Verkehr. Ein anderer Master fragt bereits, deshalb wird nichts gesendet."}
    finally:
        os.close(fd)
    gefunden, fehler = [], None
    for baud in baudraten:
        fd = oeffnen(port, baud)
        bus = bus_klasse(fd=fd)
        try:
            for n, adresse in enumerate(adressen):
                if fortschritt:
                    fortschritt(baud, n + 1, len(adressen), len(gefunden))
                r = _an_adresse(bus, profile, sonden, baud, adresse, pause_s)
                if r is None:
                    continue
                if r[0] == "gerat":
                    gefunden.append(r[1])
                else:
                    fehler = r[1]
        finally:
            bus.schliessen()
        if gefunden or fehler:
            break
    if gefunden:
        return {"gerat": gefunden[0], "gerate": gefunden}
    return {"fehler": fehler or "Kein bekanntes Gerät hat geantwortet (19200 und 9600 Baud, %s)." % ("Adresse 1" if len(adressen) == 1 else "%d Adressen" % len(adressen))}


def scan_starten(adapter_id, by_id=BY_ID, env_glob=None, **kw):
    """Startet die Suche an einem FREIEN Adapter im Hintergrund. Gibt (ok, Text) zurück."""
    a = next((x for x in adapter_liste(by_id) if x["id"] == adapter_id), None)
    if a is None:
        return False, "Adapter nicht gefunden."
    if a["real"] in poller_belegung(env_glob):
        return False, "Dieser Adapter gehört einem Abfrager-Dienst. Dort wird nichts gesendet, das Gerät wird aus der Aufzeichnung erkannt."
    with _schloss:
        if any(s.get("laeuft") for s in _scan.values()):
            return False, "Es läuft schon eine Suche."
        _scan[adapter_id] = {"laeuft": True, "ergebnis": None, "fehler": None, "ende": None}

    def lauf():
        try:
            from emm.transport import rs485
            r = suche_an_adapter(a["port"], kw.get("oeffnen") or rs485.oeffnen, kw.get("bus_klasse") or rs485.Bus,
                                 fortschritt=lambda *x, i=adapter_id: _stand_melden(i, x),
                                 **{k: kw[k] for k in ("lauscher", "lauschen_s", "pause_s", "adressen") if k in kw})
        except Exception as ex:
            r = {"fehler": "Fehler bei der Suche: %s" % ex}
        with _schloss:
            _scan[adapter_id] = {"laeuft": False, "ergebnis": r.get("gerat"), "fehler": r.get("fehler"), "ende": time.time()}
        for g in r.get("gerate") or []:
            _fund_melden(kw.get("daten"), g, adapter_id)

    t = threading.Thread(target=lauf, daemon=True)
    t.start()
    if kw.get("warten"):
        t.join(30)
    return True, "Suche gestartet."


def _stand_melden(adapter_id, x):
    with _schloss:
        if adapter_id in _scan:
            _scan[adapter_id]["fortschritt"] = {"baud": x[0], "nummer": x[1], "von": x[2], "gefunden": x[3]}


def fortschritt(adapter_id):
    """Stand der laufenden Suche an einem Adapter (`{"baud", "nummer", "von", "gefunden"}`) oder `None`."""
    with _schloss:
        s = _scan.get(adapter_id) or {}
        return dict(s["fortschritt"]) if s.get("laeuft") and s.get("fortschritt") else None


def _fund_melden(daten, gerat, adapter_id):
    """Trägt das an einem Adapter gefundene Gerät ins Geräteregister ein (Schritt 4b); ohne Datenordner, ohne Seriennummer oder bei einem Fehler geschieht nichts."""
    if not daten or not gerat:
        return
    try:
        from emm.kern import anlage
        anlage.netzzaehler_merken(daten, adapter_id, gerat)
    except Exception:
        pass
    try:
        from emm.kern import geraeteregister
        f = geraeteregister.fund_rs485(gerat, adapter_id)
        if f:
            geraeteregister.funde_eintragen(daten, [f])
    except Exception:
        pass


def gefundenes_geraet(daten, adapter_id, by_id=BY_ID, env_glob=None):
    """Das erkannte Gerät an einem Adapter MIT Seriennummer des Wechselrichters (nur für das Übernehmen in die Anlage) oder None."""
    a = next((x for x in adapter_liste(by_id) if x["id"] == adapter_id), None)
    if a is None:
        return None
    b = poller_belegung(env_glob).get(a["real"])
    if b:
        g = _erkannt_aus_aufzeichnung(daten, b["satz"], b["baud"], mit_serie=True)
        return dict(g, adapter_id=adapter_id, port=a["port"], real=a["real"]) if g else None
    with _schloss:
        g = (_scan.get(adapter_id) or {}).get("ergebnis")
    return dict(g, adapter_id=adapter_id, port=a["port"], real=a["real"]) if g else None
