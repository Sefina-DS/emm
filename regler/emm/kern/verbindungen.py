"""Verbindungen: aus der Anlage die Konfigurationen der Kommunikator-Dienste für RS485 ableiten.

Wer in der Oberfläche einen gefundenen Wechselrichter einrichtet, trägt in `anlage.json` seinen Übertragungsweg ein (`transport`: `rs485`, Adapter, Baudrate,
Adresse). Dieses Modul macht daraus die Konfiguration, die der Dienst `emm-kommunikator@<name>` liest (`/etc/emm/kommunikator/<name>.toml`), ohne selbstgebaute Gerätenamen
(per Hand angelegte udev-Regeln): Der Anschluss ist der feste Name des Adapters unter `/dev/serial/by-id` (gleich für jeden Adapter, nach dessen Seriennummer, unabhängig vom USB-Anschluss).

Reine Funktionen, ohne Rechte und ohne systemd (die Umsetzung macht der Root-Helfer `emm_verbindungen.py`). Regeln:
  * Eine Datei, die dieses Modul erzeugt hat, trägt die Marke `MARKE` und die Zeile `# adapter: <Seriennummer>`. Nur solche Dateien werden geändert oder gelöscht.
  * Eine Datei ohne Marke (von Hand angelegt) wird nie angefasst. Zeigt sie auf denselben Adapter, gilt das Gerät als schon angebunden.
  * Fehlt ein Adapter nur (abgesteckt), bleibt seine Konfiguration stehen. Gelöscht wird nur, wenn kein Gerät der Anlage den Adapter mehr benutzt.
  * Das Modul sendet nie auf eine Leitung und schreibt nichts an ein Gerät. Die erzeugte Konfiguration lässt `schreiben` aus.
Der Kern nennt keinen Hersteller: Profil, Takt und Herstellername kommen aus dem Treiber der Bauart.
"""
import glob
import importlib
import json
import os
import re
import tomllib

from emm.kern import adapter as ad
from emm.kern import anlage, treiberregister

KOMM_ORDNER = "/etc/emm/kommunikator"
MARKE = "# Erzeugt von EMM (Verbindungen). Dateien ohne diese Zeile gehören dem Besitzer und werden nie verändert oder gelöscht."
ADAPTER_ZEILE = re.compile(r"^# adapter: ([A-Za-z0-9._-]+)$", re.M)
NAME = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
VORGABE_INTERVALL_S = 10.0
VORGABE_PAUSE_S = 0.25
TCP_INTERVALL_S = 20.0          # über den Netzwerkstick halb so oft wie über die Leitung: ihn nutzt auch die Cloud
TCP_PAUSE_S = 2.4               # Abstand zwischen zwei Anfragen an den Stick
MIN_PAUSE_S = 0.1


def _zahl(x):
    return str(int(x)) if float(x) == int(x) else repr(float(x))


def hersteller_name(t):
    """Kurzer Herstellername aus dem Paket des Treibers (`emm.hersteller.<name>`), sonst aus dem Treiber selbst; nur Kleinbuchstaben, Ziffern, `-`."""
    teile = type(t).__module__.split(".")
    roh = teile[2] if len(teile) > 2 and teile[:2] == ["emm", "hersteller"] else (t.hersteller or t.art or "geraet")
    return re.sub(r"[^a-z0-9-]", "", str(roh).lower()) or "geraet"


def hat_wartung(hersteller, art):
    """Nennt der Schreibweg des Herstellers für diese Bauart Wartungsaufgaben (zum Beispiel die Uhr täglich stellen)? Dann bekommt die Verbindung `wartung = true`.
    Was und wann, steht beim Hersteller, nicht hier."""
    try:
        modul = importlib.import_module("emm.hersteller.%s.schreibweg" % hersteller)
        f = getattr(modul, "wartung", None)
        return bool(f and f(art))
    except Exception:                                                       # kein Schreibweg oder Fehler dort: keine Wartung
        return False


def hat_beobachten(hersteller, art):
    """Nennt der Schreibweg des Herstellers Register, deren Änderung protokolliert werden soll? Dann bekommt die Verbindung `beobachten = true`."""
    try:
        modul = importlib.import_module("emm.hersteller.%s.schreibweg" % hersteller)
        f = getattr(modul, "beobachten", None)
        return bool(f and f(art))
    except Exception:
        return False


def _netzzaehler(anlage_daten, nach_id, gruppen, hinweise):
    """Der gewählte Netzzähler an einem RS485-Adapter (`netzzaehler.quelle = "adapter:<id>"`) braucht eine eigene Verbindung. Er heißt immer `zaehler`, weil die Aufzeichnung
    `poll/zaehler_<Tag>.jsonl` und alle, die sie lesen, diesen Namen kennen. Baudrate und Adresse stammen aus der Erkennung am Adapter."""
    quelle = (anlage_daten.get("netzzaehler") or {}).get("quelle") or ""
    if not quelle.startswith("adapter:"):
        return
    aid = quelle[len("adapter:"):]
    treiber = treiberregister.netzzaehler()
    a = nach_id.get(aid)
    g = (a or {}).get("gerat") or {}
    nz = anlage_daten.get("netzzaehler") or {}
    if not g and nz.get("baud"):                                          # bei der Auswahl oder Suche gespeichert (eine neue Anlage hat noch keine Aufzeichnung)
        g = {"art": "zaehler", "baud": nz["baud"], "adresse": nz.get("adresse")}
    if treiber is None:
        hinweise.append("Netzzähler: für die Bauart gibt es keinen Treiber")
    elif a is None:
        hinweise.append("Netzzähler: Adapter %s ist nicht gesteckt" % aid)
    elif g.get("art") != "zaehler" or not g.get("baud"):
        hinweise.append("Netzzähler: am Adapter %s wurde kein Zähler erkannt" % aid)
    elif aid in gruppen:
        hinweise.append("Netzzähler: Adapter %s wird schon für Wechselrichter benutzt" % aid)
    else:
        gruppen[aid] = {"adapter": aid, "baud": int(g["baud"]), "treiber": [treiber],
                        "geraete": [{"art": "zaehler", "adresse": int(g.get("adresse") or 1), "profil": treiber.profil_name(), "name": "zaehler", "treiber": hersteller_name(treiber),
                                     "intervall_s": float(getattr(treiber, "abfrage_intervall_s", VORGABE_INTERVALL_S)),
                                     "pause_s": max(MIN_PAUSE_S, float(getattr(treiber, "abfrage_pause_s", VORGABE_PAUSE_S)))}]}


def _live(treiber):
    """Eigener Takt für die Leistungsblöcke, wenn der Treiber einen nennt."""
    s = getattr(treiber, "live_s", None)
    return {"live_s": float(s)} if s else {}


def _tcp(anlage_daten, hinweise):
    """Wechselrichter über ihren Netzwerkstick (`transport.art = "modbus-tcp"`): je Adresse eine eigene Verbindung. Takt und Abstand nennt der Treiber."""
    gruppen = {}
    for w in anlage_daten.get("wechselrichter") or []:
        t = anlage.transport_von(w)
        if t.get("art") != "modbus-tcp" or not t.get("aktiv", True):
            continue
        name = w.get("name") or w.get("art") or "Gerät"
        treiber = treiberregister.treiber_fuer(w.get("art"))
        if treiber is None:
            hinweise.append("%s: für die Bauart gibt es keinen Treiber" % name)
            continue
        host, port = str(t.get("host") or ""), int(t.get("port") or 502)
        if not re.match(r"^[A-Za-z0-9.-]{1,253}$", host):
            hinweise.append("%s: keine gültige Adresse im Netz eingetragen" % name)
            continue
        kennung = "tcp-%s-%d" % (host, port)
        g = gruppen.setdefault(kennung, {"adapter": kennung, "host": host, "tcp_port": port, "geraete": [], "treiber": [],
                                         "anfrage_pause_s": float(getattr(treiber, "tcp_anfrage_pause_s", TCP_PAUSE_S))})
        eintrag = {"art": w["art"], "adresse": int(t.get("adresse") or 1), "profil": treiber.profil_name(), "intervall_s": float(getattr(treiber, "tcp_intervall_s", TCP_INTERVALL_S)),
                   "pause_s": MIN_PAUSE_S, "treiber": hersteller_name(treiber), **_live(treiber)}
        ab = getattr(treiber, "tcp_langsam_ab", None)
        if ab is not None:
            eintrag["langsam_ab"] = int(ab)
        g["geraete"].append(eintrag)
        g["treiber"].append(treiber)
    return gruppen


def soll(anlage_daten, adapter_liste=None, schreiben_adapter=()):
    """Welche Verbindungen (RS485 und Netzwerkstick) die Anlage braucht.

    Rückgabe `(verbindungen, hinweise)`. Eine Verbindung: `{"adapter", "port", "real", "baud", "hersteller", "geraete": [..], "vorhanden": bool}`.
    `vorhanden` ist falsch, wenn der Adapter gerade nicht gesteckt ist (dann hat die Verbindung `port` aus der Konvention und keine Gerätedatei zum Prüfen).
    Geräte mit dem Weg HTTP kommen nicht vor; Geräte ohne Adapter, ohne Baudrate oder ohne Treiber erscheinen in den Hinweisen."""
    liste = ad.adapter_liste() if adapter_liste is None else adapter_liste
    nach_id = {a["id"]: a for a in liste}
    gruppen, hinweise = {}, []
    for w in anlage_daten.get("wechselrichter") or []:
        t = anlage.transport_von(w)
        if t.get("art") != "rs485" or not t.get("aktiv", True):
            continue
        name = w.get("name") or w.get("art") or "Gerät"
        treiber = treiberregister.treiber_fuer(w.get("art"))
        if treiber is None:
            hinweise.append("%s: für die Bauart gibt es keinen Treiber" % name)
            continue
        if not t.get("adapter"):
            hinweise.append("%s: kein Adapter eingetragen" % name)
            continue
        if not t.get("baud"):
            hinweise.append("%s: Baudrate unbekannt" % name)
            continue
        g = gruppen.setdefault(t["adapter"], {"adapter": t["adapter"], "baud": int(t["baud"]), "geraete": [], "treiber": []})
        if g["baud"] != int(t["baud"]):
            hinweise.append("%s: andere Baudrate (%s) als die übrigen Geräte am selben Adapter (%s)" % (name, t["baud"], g["baud"]))
            continue
        g["geraete"].append({"art": w["art"], "adresse": int(t.get("adresse") or 1), "profil": treiber.profil_name(),
                             "intervall_s": float(getattr(treiber, "abfrage_intervall_s", VORGABE_INTERVALL_S)),
                             "pause_s": max(MIN_PAUSE_S, float(getattr(treiber, "abfrage_pause_s", VORGABE_PAUSE_S))), "treiber": hersteller_name(treiber),
                             **_live(treiber)})
        g["treiber"].append(treiber)
    _netzzaehler(anlage_daten, nach_id, gruppen, hinweise)
    gruppen.update(_tcp(anlage_daten, hinweise))
    erg = []
    for aid, g in sorted(gruppen.items()):
        namen = [x["art"] for x in g["geraete"]]
        for x in g["geraete"]:
            x["name"] = x["art"] if namen.count(x["art"]) == 1 else "%s%d" % (x["art"], x["adresse"])
        if "host" in g:
            erg.append({"adapter": aid, "port": None, "real": None, "baud": None, "host": g["host"], "tcp_port": g["tcp_port"], "anfrage_pause_s": g["anfrage_pause_s"],
                        "hersteller": g["geraete"][0]["treiber"], "geraete": g["geraete"], "vorhanden": True, "schreiben": aid in set(schreiben_adapter), "wartung": False,
                        "beobachten": any(hat_beobachten(x["treiber"], x["art"]) for x in g["geraete"])})
            continue
        a = nach_id.get(aid)
        port = a["port"] if a else None
        erg.append({"adapter": aid, "port": port, "real": a["real"] if a else None, "baud": g["baud"], "hersteller": g["geraete"][0]["treiber"],
                    "geraete": g["geraete"], "vorhanden": a is not None,
                    "schreiben": aid in set(schreiben_adapter),                    # nur wenn der Besitzer es für diesen Adapter freigegeben hat (oder der Umsteiger es übernommen hat)
                    "wartung": any(hat_wartung(x["treiber"], x["art"]) for x in g["geraete"]),
                    "beobachten": any(hat_beobachten(x["treiber"], x["art"]) for x in g["geraete"])})
        if a is None:
            hinweise.append("Adapter %s ist nicht gesteckt" % aid)
    return erg, hinweise


def vorhandene(ordner=KOMM_ORDNER):
    """Bestehende Konfigurationen: `{name: {"pfad", "port", "real", "text", "unsere", "adapter"}}`. Nicht lesbare Dateien zählen als fremd und werden nicht angefasst."""
    erg = {}
    for pfad in sorted(glob.glob(os.path.join(ordner, "*.toml"))):
        name = os.path.splitext(os.path.basename(pfad))[0]
        try:
            with open(pfad, "r", encoding="utf-8") as f:
                text = f.read()
            d = tomllib.loads(text)
        except (OSError, ValueError):
            erg[name] = {"pfad": pfad, "port": None, "real": None, "text": "", "unsere": False, "adapter": None}
            continue
        port = d.get("port") if isinstance(d.get("port"), str) else None
        m = ADAPTER_ZEILE.search(text)
        erg[name] = {"pfad": pfad, "port": port, "real": os.path.realpath(port) if port else None, "text": text,
                     "unsere": text.startswith(MARKE) and m is not None, "adapter": m.group(1) if m else None,
                     "geraete": [str(g.get("name")) for g in d.get("geraet") or [] if isinstance(g, dict)],
                     "schreiben": d.get("schreiben") is True}
    return erg


def regler_auswahl(daten):
    """Die Geräte, die der Besitzer in der Oberfläche zum Regeln angehakt hat (`konfig/regler.json`, Schlüssel `geraete`)."""
    try:
        with open(os.path.join(daten, "konfig", "regler.json"), "r", encoding="utf-8") as f:
            liste = json.load(f).get("geraete")
    except (OSError, ValueError, AttributeError):
        liste = None
    wahl = {x for x in liste if isinstance(x, str)} if isinstance(liste, list) else set()
    try:                                                                   # im Gerätefenster die Überwachung geschaltet: auch dafür braucht es die Freigabe
        with open(os.path.join(daten, "konfig", "ueberwachung.json"), "r", encoding="utf-8") as f:
            wahl |= {x for x in json.load(f).get("geraete") or [] if isinstance(x, str)}
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    for pfad in glob.glob(os.path.join(daten, "bericht", "offene_vorgabe_*.json")):    # eine liegengebliebene Begrenzung muss noch freigegeben werden können
        wahl.add(os.path.basename(pfad)[len("offene_vorgabe_"):-len(".json")])
    return wahl


def mit_freigabe(verbindungen, auswahl):
    """Schreibfreigabe zusätzlich für jede Verbindung, an der ein ausgewähltes Gerät hängt. Über den Netzwerkstick gibt es die Wartung des Treibers (Uhr stellen)
    erst mit dieser Freigabe: Ohne Häkchen wird darüber nichts von selbst geschrieben."""
    for v in verbindungen:
        if any(g.get("name") in auswahl for g in v.get("geraete") or []):
            v["schreiben"] = True
        if v.get("host") and v.get("schreiben"):
            v["wartung"] = any(hat_wartung(g.get("treiber"), g.get("art")) for g in v.get("geraete") or [])
    return verbindungen


def text_fuer(name, v):
    """Der Inhalt der Konfigurationsdatei einer Verbindung."""
    if not NAME.match(name):
        raise ValueError("Ungültiger Name der Verbindung")
    z = [MARKE, "# adapter: %s" % v["adapter"], "", 'transport = "rs485"', 'port = "%s"' % v["port"], "baud = %d" % (v["baud"] or 0),
         'lauf = "/run/emm/kommunikator/%s"' % name]
    if v.get("host"):
        z[3:6] = ['transport = "modbus-tcp-register"', 'host = "%s"' % v["host"], "port = %d" % v["tcp_port"], "anfrage_pause_s = %s" % _zahl(v["anfrage_pause_s"])]
        if v.get("beobachten"):
            z.insert(4, "beobachten = true")

    def stelle():                                   # hinter den Angaben zur Verbindung
        return next(i for i, x in enumerate(z) if x.startswith("lauf = "))

    if v.get("wartung"):
        z.insert(stelle(), "wartung = true")                           # Wartung des Treibers (Uhr stellen) darf der Dienst selbst ausführen
    if v.get("schreiben"):
        z.insert(stelle(), "schreiben = true")                         # Schreibfreigabe für Aufträge (Whitelist und Limit des Treibers gelten weiter)
    if v.get("beobachten") and not v.get("host"):
        z.insert(z.index('transport = "rs485"') + 3, "beobachten = true")                        # Änderungen der vom Treiber genannten Einstellungsregister protokollieren
    for g in v["geraete"]:
        z += ["", "[[geraet]]", 'name = "%s"' % g["name"], "adresse = %d" % g["adresse"], 'profil = "%s"' % g["profil"],
              "intervall_s = %s" % _zahl(g["intervall_s"]), "pause_s = %s" % _zahl(g["pause_s"]), 'treiber = "%s"' % g["treiber"], 'art = "%s"' % g["art"]]
        if g.get("langsam_ab") is not None:
            z.append("langsam_ab = %d" % g["langsam_ab"])
        if g.get("live_s"):
            z.append("live_s = %s" % _zahl(g["live_s"]))
    return "\n".join(z) + "\n"


def _freier_name(hersteller, belegt, weg="rs485"):
    n = 1
    while "%s-%s-%02d" % (hersteller, weg, n) in belegt:
        n += 1
    return "%s-%s-%02d" % (hersteller, weg, n)


def abgleich(verbindungen, vorh):
    """Was zu tun ist: Liste von `{"art": "neu"|"aendern"|"entfernen", "name", "text"}` (bei `entfernen` ohne Text) und Liste von Hinweisen.
    Ändert nichts; die Umsetzung (Datei schreiben, Dienst starten) liegt beim Aufrufer."""
    aktionen, hinweise = [], []
    belegt = set(vorh)
    gewollt = {v["adapter"] for v in verbindungen}
    for v in verbindungen:
        if not v["vorhanden"]:
            continue
        eigene = [(n, x) for n, x in vorh.items() if x["unsere"] and x["adapter"] == v["adapter"]]
        fremde = [n for n, x in vorh.items() if not x["unsere"] and x["real"] and x["real"] == v["real"]]
        if fremde:
            hinweise.append("Adapter %s: schon durch die Konfiguration %s angebunden (von Hand angelegt, bleibt unberührt)" % (v["adapter"], fremde[0]))
            continue
        if eigene:
            name = eigene[0][0]
            neu = text_fuer(name, v)
            if neu != eigene[0][1]["text"]:
                aktionen.append({"art": "aendern", "name": name, "text": neu})
            continue
        name = _freier_name(v["hersteller"], belegt, "tcp" if v.get("host") else "rs485")
        belegt.add(name)
        aktionen.append({"art": "neu", "name": name, "text": text_fuer(name, v)})
    for n, x in vorh.items():
        if x["unsere"] and x["adapter"] not in gewollt:
            aktionen.append({"art": "entfernen", "name": n, "text": None})
    return aktionen, hinweise
