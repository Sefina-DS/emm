"""Lasten (Shelly): Suchen, Übernehmen, Anzeigen. STUFE 1 (Suchen, Übernehmen, Anzeigen) liest nur; STUFE 2 (Analyse) und STUFE 3 (Handschaltung) schalten Lasten.

Lokal per HTTP (RPC der Shelly Gen2 und neuer), ohne Cloud, ohne MQTT. Die Namen der Lasten stehen in `<Daten>/konfig/lasten.json`,
nicht im Gerät (die Namen der Shelly-App liegen nur in deren Cloud). Schlüssel einer Last ist `<Kennung>#<Ausgang>`, nicht die IP-Adresse.
Das Schalten folgt in Stufen: Analyse (Stufe 2, unten in dieser Datei, kurz einschalten und messen), später Handschaltung und Automatik.
"""
import concurrent.futures as cf
import datetime
import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.parse
import urllib.request
from emm.kern import speicherorte

DATEI_NAME = "lasten.json"
PORT = 80                       # in Tests änderbar
MAX_AUSGAENGE = 4
_such = {"laeuft": False, "start": None, "ende": None, "netz": None, "ergebnis": [], "nachgefunden": [], "fehler": None}
_such_lock = threading.Lock()
_datei_lock = threading.Lock()
_live = {"t": 0.0, "v": None}


class LastenFehler(Exception):
    pass


def _hole(ip, pfad, timeout=1.5):
    with urllib.request.urlopen("http://%s:%d%s" % (ip, PORT, pfad), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


MAX_SUCH_PRAEFIX = 22          # größtes Suchnetz: /22 (1022 Adressen); ein größeres Netz wird auf das /22 um die eigene Adresse begrenzt


def _netz_aus_routen(ip, routen_text):
    """Das tatsächliche Netz der eigenen Adresse aus /proc/net/route (längste passende Maske); None, wenn nichts passt."""
    eigen = int(ipaddress.ip_address(ip))
    bester = None
    for zeile in routen_text.splitlines()[1:]:
        f = zeile.split()
        if len(f) < 8:
            continue
        try:
            ziel = int.from_bytes(bytes.fromhex(f[1]), "little")
            maske = int.from_bytes(bytes.fromhex(f[7]), "little")
        except ValueError:
            continue
        if ziel == 0 or maske == 0 or (eigen & maske) != ziel:          # Standardroute und fremde Netze überspringen
            continue
        laenge = bin(maske).count("1")
        if bester is None or laenge > bester:
            bester = laenge
    return bester


def eigenes_netz():
    """Das Netz, in dem das Gerät steht, mit seiner echten Maske (höchstens /22, mindestens /24 wenn unbekannt); ohne etwas zu senden.
    Sonst das Standardnetz einer Fritz!Box."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.0.2.1", 9))
        ip = s.getsockname()[0]
        s.close()
        praefix = 24
        try:
            with open("/proc/net/route", encoding="ascii") as f:
                praefix = _netz_aus_routen(ip, f.read()) or 24
        except OSError:
            pass
        return str(ipaddress.ip_network("%s/%d" % (ip, max(praefix, MAX_SUCH_PRAEFIX)), strict=False))
    except OSError:
        return "192.168.178.0/24"


def _ausgaenge(ip, anzahl_max=MAX_AUSGAENGE):
    out = []
    for i in range(anzahl_max):
        try:
            st = _hole(ip, "/rpc/Switch.GetStatus?id=%d" % i)
        except Exception:
            break
        try:                                                     # der im Shelly vergebene Name des Ausgangs
            name = _hole(ip, "/rpc/Switch.GetConfig?id=%d" % i).get("name")
        except Exception:
            name = None
        out.append({"id": i, "an": st.get("output"), "leistung_w": st.get("apower"), "name": name})
    return out


def _pruefen(ip, faktor=1.0):
    try:
        s = socket.create_connection((ip, PORT), timeout=0.6 * faktor)
        s.close()
    except OSError:
        return None
    try:
        info = _hole(ip, "/shelly", timeout=1.5 * faktor)
    except Exception:
        return None
    if not isinstance(info, dict) or "mac" not in info:
        return None
    gen = info.get("gen", 1)
    e = {"ip": ip, "name": info.get("name"), "mac": info.get("mac"), "kennung": info.get("id") or ("shelly-" + str(info.get("mac")).lower()),
         "modell": info.get("model") or info.get("type") or info.get("app"), "gen": gen, "fw": info.get("ver") or info.get("fw"),
         "schutz": bool(info.get("auth_en") if "auth_en" in info else info.get("auth")),
         "unterstuetzt": gen >= 2, "ausgaenge": []}
    if e["unterstuetzt"]:
        e["ausgaenge"] = _ausgaenge(ip)
        if not e["ausgaenge"]:
            e["unterstuetzt"] = False          # kein Schalter (zum Beispiel Sensor)
    e.update(_profil_angaben(ip, e["modell"]))
    return e


def _profil_angaben(ip, modell):
    """Was der Shelly nach den Geräteprofilen kann (`shellyprofil.py`): Komponenten mit Profil und das Modell mit Prüfstand. Nur lesen (GET
    Shelly.GetStatus); fehlt das Profil oder die Antwort, bleibt die Liste leer und die Suche läuft wie bisher."""
    try:
        from emm.kern import treiberregister
        shellyprofil = treiberregister.dienst("shelly-rpc-http")
        profile = shellyprofil.lade_profile()
        komps = shellyprofil.komponenten(profile, _hole(ip, "/rpc/Shelly.GetStatus"))
    except Exception:
        return {"komponenten": [], "profil_modell": None}
    modell_info = None
    for k in komps:
        modell_info = shellyprofil.modell_info(profile[k["profil"]], modell)
        if modell_info:
            break
    return {"komponenten": komps, "profil_modell": modell_info}


def _suche_lauf(netz, daten):
    try:
        hosts = [str(h) for h in ipaddress.ip_network(netz, strict=False).hosts()] or [str(ipaddress.ip_network(netz, strict=False).network_address)]
        from emm.kern import geraeteregister, suchlauf
        bekannt = geraeteregister.bekannte_adressen(daten) if daten is not None else set()
        treffer, nachgefunden = suchlauf.mehrfach(hosts, _pruefen, bekannte=bekannt)
        gefunden = list(treffer.values())
        gefunden.sort(key=lambda x: tuple(int(p) for p in x["ip"].split(".")))
        with _such_lock:
            _such["ergebnis"] = gefunden
            _such["nachgefunden"] = sorted(nachgefunden)
            _such["fehler"] = None
        _ips_nachfuehren(daten, gefunden)
        _funde_melden(daten, gefunden)
    except Exception as e:                                      # die Anzeige darf nie abstürzen
        with _such_lock:
            _such["fehler"] = str(e)
    finally:
        with _such_lock:
            _such["laeuft"] = False
            _such["ende"] = time.time()


def suche_starten(daten, netz=None):
    netz = netz or eigenes_netz()
    try:
        ipaddress.ip_network(netz, strict=False)
    except ValueError:
        raise LastenFehler("Ungültiges Netz")
    with _such_lock:
        if _such["laeuft"]:
            return False
        _such.update({"laeuft": True, "start": time.time(), "ende": None, "netz": netz, "fehler": None})
    threading.Thread(target=_suche_lauf, args=(netz, daten), daemon=True).start()
    return True


def suche_status(daten):
    """Stand der Suche; die Ausgänge tragen, ob sie schon übernommen sind."""
    with _such_lock:
        s = json.loads(json.dumps(_such))
    uebernommen = {x["schluessel"] for x in lade(daten)["lasten"]}
    for g in s["ergebnis"]:
        for a in g["ausgaenge"]:
            a["schluessel"] = "%s#%d" % (g["kennung"], a["id"])
            a["uebernommen"] = a["schluessel"] in uebernommen
    return s


# --- lasten.json -------------------------------------------------------------------------------------------------------

def _pfad(daten):
    return os.path.join(daten, "konfig", DATEI_NAME)


def lade(daten):
    with _datei_lock:
        try:
            with open(_pfad(daten), "r", encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or not isinstance(d.get("lasten"), list):
                raise ValueError
            return _ordnen(d)
        except (OSError, ValueError):
            return {"version": 1, "lasten": []}


def _ordnen(d):
    """Sortiert nach Priorität (0 = zuerst) und nummeriert lückenlos; Lasten ohne Priorität kommen ans Ende in Listenreihenfolge."""
    def schl(ix):
        p = d["lasten"][ix].get("prioritaet")
        return (p if isinstance(p, (int, float)) and not isinstance(p, bool) else 1e9, ix)
    d["lasten"] = [d["lasten"][i] for i in sorted(range(len(d["lasten"])), key=schl)]
    for i, x in enumerate(d["lasten"]):
        x["prioritaet"] = i
    return d


def prioritaet_speichern(daten, reihenfolge):
    """Setzt die Reihenfolge je einzelner Last: `reihenfolge` = Liste aller Schlüssel, erste Last wird zuerst eingeschaltet."""
    d = lade(daten)
    bekannt = [x["schluessel"] for x in d["lasten"]]
    if not isinstance(reihenfolge, list) or not all(isinstance(s, str) for s in reihenfolge)             or sorted(reihenfolge) != sorted(bekannt):
        raise LastenFehler("Die Reihenfolge muss alle Lasten genau einmal enthalten")
    for i, s in enumerate(reihenfolge):
        next(x for x in d["lasten"] if x["schluessel"] == s)["prioritaet"] = i
    _speichere(daten, _ordnen(d))


def _speichere(daten, d):
    pfad = _pfad(daten)
    tmp = pfad + ".tmp"
    with _datei_lock:
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        speicherorte.ersetze(tmp, pfad)


def _name_pruefen(name):
    if not isinstance(name, str):
        raise LastenFehler("Name fehlt")
    n = re.sub(r"\s+", " ", name).strip()
    if not 1 <= len(n) <= 40 or re.search(r"[\x00-\x1f<>]", n):
        raise LastenFehler("Der Name muss 1 bis 40 Zeichen haben")
    return n


def namensvorschlag(angaben, ausgang):
    """Der Name, den der Besitzer im Shelly vergeben hat: der des Ausgangs, sonst der des Geräts (bei mehreren Ausgängen mit Nummer). Ohne Namen: None."""
    ausg = angaben.get("ausgaenge") or []
    eigen = next((a.get("name") for a in ausg if a.get("id") == ausgang and a.get("name")), None)
    geraet = angaben.get("geraetename")
    if not eigen and geraet:
        eigen = geraet if len(ausg) <= 1 else "%s %d" % (geraet[:37], (ausgang or 0) + 1)
    return str(eigen).strip()[:40] or None if eigen else None


def uebernehmen(daten, kennung, ausgang, name=None, auf_shelly=False):
    """Übernimmt einen Ausgang aus dem letzten Suchergebnis in `lasten.json` (Schlüssel `<Kennung>#<Ausgang>`)."""
    try:
        ausgang = int(ausgang)
    except (TypeError, ValueError):
        raise LastenFehler("Ausgang ungültig")
    with _such_lock:
        geraet = next((g for g in _such["ergebnis"] if g["kennung"] == kennung), None)
    if geraet is None:
        raise LastenFehler("Gerät nicht im Suchergebnis, bitte erst suchen")
    if not geraet["unterstuetzt"]:
        raise LastenFehler("Dieses Gerät wird noch nicht unterstützt (nur Shelly der Generation 2 und neuer mit Schalter)")
    if not any(a["id"] == ausgang for a in geraet["ausgaenge"]):
        raise LastenFehler("Ausgang nicht vorhanden")
    schluessel = "%s#%d" % (kennung, ausgang)
    d = lade(daten)
    if any(x["schluessel"] == schluessel for x in d["lasten"]):
        raise LastenFehler("Ist schon übernommen")
    n = _name_pruefen(name) if name else "Last %s" % str(geraet["mac"])[-4:].upper()
    if any(x["name"].lower() == n.lower() for x in d["lasten"]):
        raise LastenFehler("Der Name ist schon vergeben")
    d["lasten"].append({"schluessel": schluessel, "kennung": kennung, "ausgang": ausgang, "name": n, "ip": geraet["ip"], "mac": geraet["mac"],
                        "modell": geraet["modell"], "gen": geraet["gen"], "uebernommen": datetime.datetime.now().isoformat(timespec="seconds"),
                        "phase": None, "nennleistung_w": None, "prioritaet": len(d["lasten"])})
    d["version"] = 1
    _speichere(daten, d)
    if auf_shelly and name:
        _name_auf_shelly(d["lasten"][-1], n)
    return schluessel


def uebernehmen_aus_fund(daten, schluessel, fund, ausgang=None, name=None, auf_shelly=False):
    """Richtet einen Ausgang eines gefundenen Shellys als Last ein (aus dem Fund im Geräteregister). Die Freigabe bleibt aus, geschaltet wird nichts.
    Ohne Angabe gilt der erste Ausgang, der noch nicht übernommen ist."""
    ang = fund.get("angaben") or {}
    ids = [a["id"] for a in ang.get("ausgaenge", [])]
    if "last" not in (fund.get("angebot") or []) or not ids:
        raise LastenFehler("Dieses Gerät wird noch nicht unterstützt (nur Shelly der Generation 2 und neuer mit Schalter)")
    d = lade(daten)
    if ausgang in (None, ""):
        frei = [i for i in ids if not any(x["schluessel"] == "%s#%d" % (schluessel, i) for x in d["lasten"])]
        if not frei:
            raise LastenFehler("Ist schon übernommen")
        ausgang = frei[0]
    try:
        ausgang = int(ausgang)
    except (TypeError, ValueError):
        raise LastenFehler("Ausgang ungültig")
    if ausgang not in ids:
        raise LastenFehler("Ausgang nicht vorhanden")
    sl = "%s#%d" % (schluessel, ausgang)
    if any(x["schluessel"] == sl for x in d["lasten"]):
        raise LastenFehler("Ist schon übernommen")
    from emm.kern import anlage
    if any(w.get("kennung") == schluessel for w in anlage.lade(daten)["wechselrichter"]):
        raise LastenFehler("Dieser Shelly ist als Erzeuger übernommen und kann nicht zugleich Last sein")
    mac = ang.get("mac")
    vorschlag = namensvorschlag(ang, ausgang)
    if vorschlag and any(x["name"].lower() == vorschlag.lower() for x in d["lasten"]):
        vorschlag = None
    n = _name_pruefen(name) if name else (_name_pruefen(vorschlag) if vorschlag else "Last %s" % str(mac or schluessel)[-4:].upper())
    if any(x["name"].lower() == n.lower() for x in d["lasten"]):
        raise LastenFehler("Der Name ist schon vergeben")
    d["lasten"].append({"schluessel": sl, "kennung": schluessel, "ausgang": ausgang, "name": n, "ip": fund.get("adresse"), "mac": mac,
                        "modell": fund.get("modell"), "gen": fund.get("generation"), "uebernommen": datetime.datetime.now().isoformat(timespec="seconds"),
                        "phase": None, "nennleistung_w": None, "prioritaet": len(d["lasten"])})
    d["version"] = 1
    _speichere(daten, d)
    if auf_shelly and name:
        _name_auf_shelly(d["lasten"][-1], n)
    return sl


def _name_auf_shelly(last, name):
    """Schreibt den Namen als Kanalnamen in den Shelly (Konfiguration, schaltet nichts). Nur auf ausdrücklichen Wunsch."""
    cfg = urllib.parse.quote(json.dumps({"name": name}, ensure_ascii=False, separators=(",", ":")))
    try:
        _hole(last["ip"], "/rpc/Switch.SetConfig?id=%d&config=%s" % (int(last["ausgang"]), cfg), timeout=3.0)
    except Exception:
        raise LastenFehler("Der Name ist lokal gespeichert, ließ sich aber nicht auf den Shelly schreiben (nicht erreichbar oder mit Passwort geschützt)")


def umbenennen(daten, schluessel, name, auf_shelly=False):
    n = _name_pruefen(name)
    d = lade(daten)
    last = next((x for x in d["lasten"] if x["schluessel"] == schluessel), None)
    if last is None:
        raise LastenFehler("Last nicht gefunden")
    if any(x["name"].lower() == n.lower() and x is not last for x in d["lasten"]):
        raise LastenFehler("Der Name ist schon vergeben")
    last["name"] = n
    _speichere(daten, d)
    if auf_shelly:
        _name_auf_shelly(last, n)


def _gruppe_pruefen(gruppe):
    if gruppe is None or (isinstance(gruppe, str) and not gruppe.strip()):
        return None
    return _name_pruefen(gruppe)


def gruppe_zuweisen(daten, schluessel, gruppe):
    """Ordnet Lasten einer Gruppe zu (zum Beispiel die drei Stufen eines Ofens). `gruppe` leer oder None löst die Zuordnung."""
    g = _gruppe_pruefen(gruppe)
    if not isinstance(schluessel, list) or not schluessel or not all(isinstance(x, str) for x in schluessel):
        raise LastenFehler("Ungültige Anfrage")
    d = lade(daten)
    if g is not None and any(x["name"].lower() == g.lower() for x in d["lasten"] if x["schluessel"] not in schluessel):
        raise LastenFehler("Der Name des Verbunds ist schon der Name einer Last")
    for k in schluessel:
        last = next((x for x in d["lasten"] if x["schluessel"] == k), None)
        if last is None:
            raise LastenFehler("Last nicht gefunden")
        if g is None:
            last.pop("gruppe", None)
        else:
            last["gruppe"] = g
    _speichere(daten, d)


def gruppe_umbenennen(daten, alt, neu):
    n = _name_pruefen(neu)
    d = lade(daten)
    treffer = [x for x in d["lasten"] if x.get("gruppe") == alt]
    if not treffer:
        raise LastenFehler("Verbund nicht gefunden")
    if any(x["name"].lower() == n.lower() for x in d["lasten"]):
        raise LastenFehler("Der Name des Verbunds ist schon der Name einer Last")
    for x in treffer:
        x["gruppe"] = n
    _speichere(daten, d)


def nennleistung_setzen(daten, schluessel, watt):
    """Nennleistung von Hand eintragen (für Geräte ohne Leistungsmessung oder wenn die Analyse nichts messen kann)."""
    if isinstance(watt, bool) or not isinstance(watt, (int, float)) or not 10 <= watt <= 10000:
        raise LastenFehler("Die Nennleistung muss zwischen 10 und 10000 W liegen")
    d = lade(daten)
    last = next((x for x in d["lasten"] if x["schluessel"] == schluessel), None)
    if last is None:
        raise LastenFehler("Last nicht gefunden")
    last["nennleistung_w"] = round(float(watt))
    last["messung"] = {"datum": datetime.datetime.now().isoformat(timespec="seconds"), "quelle": "von Hand eingetragen"}
    _speichere(daten, d)


def entfernen(daten, schluessel):
    d = lade(daten)
    neu = [x for x in d["lasten"] if x["schluessel"] != schluessel]
    if len(neu) == len(d["lasten"]):
        raise LastenFehler("Last nicht gefunden")
    d["lasten"] = neu
    _speichere(daten, d)
    pfad = os.path.join(daten, "konfig", "lasttreiber.json")          # auch aus der Freigabe der Automatik nehmen
    try:
        with open(pfad, encoding="utf-8") as f:
            t = json.load(f)
        if schluessel in (t.get("freigegeben") or []):
            t["freigegeben"] = [x for x in t["freigegeben"] if x != schluessel]
            with open(pfad + ".tmp", "w", encoding="utf-8") as f:
                json.dump(t, f)
            speicherorte.ersetze(pfad + ".tmp", pfad)
    except (OSError, ValueError, AttributeError):
        pass


def _ips_nachfuehren(daten, gefunden):
    """Hat sich die IP eines übernommenen Geräts geändert, wird sie (über die Kennung) nachgeführt."""
    d = lade(daten)
    ip_von = {g["kennung"]: g["ip"] for g in gefunden}
    geaendert = False
    for x in d["lasten"]:
        neu = ip_von.get(x["kennung"])
        if neu and neu != x.get("ip"):
            x["ip"] = neu
            geaendert = True
    if geaendert:
        _speichere(daten, d)


def _funde_melden(daten, gefunden):
    """Trägt die gefundenen Shellys ins Geräteregister ein (Schritt 4b). Ein Fehler dabei stört die Suche nie."""
    try:
        from emm.kern import geraeteregister
        geraeteregister.funde_eintragen(daten, [geraeteregister.fund_shelly(g) for g in gefunden])
    except Exception:
        pass


# --- Anzeige ------------------------------------------------------------------------------------------------------------

def _status(last):
    try:
        st = _hole(last["ip"], "/rpc/Switch.GetStatus?id=%d" % last["ausgang"], timeout=1.5)
    except Exception:
        return {"erreichbar": False}
    if "apower" not in st:                                       # EM Gen3: das Relais misst nicht, die Leistung steht im Messkanal
        try:
            em = _hole(last["ip"], "/rpc/EM1.GetStatus?id=%d" % int(last.get("messkanal") or 0), timeout=1.5)
            if "act_power" in em:
                st = dict(st, apower=em["act_power"], voltage=em.get("voltage"), current=em.get("current"))
        except Exception:
            pass
    return {"erreichbar": True, "an": st.get("output"), "leistung_w": st.get("apower"), "spannung_v": st.get("voltage"),
            "strom_a": st.get("current"), "temp_c": (st.get("temperature") or {}).get("tC"),
            "energie_wh": (st.get("aenergy") or {}).get("total")}


def live(daten, max_alter=3.0):
    """Übernommene Lasten mit Messwerten (nur lesen, höchstens alle `max_alter` Sekunden neu)."""
    if _live["v"] is not None and time.time() - _live["t"] < max_alter and _live.get("daten") == daten:
        return _live["v"]
    lasten = lade(daten)["lasten"]
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        stati = list(ex.map(_status, lasten))
    out = [dict(l, **s) for l, s in zip(lasten, stati)]
    jetzt = time.time()
    for x in out:
        bis = _hand.get(x["schluessel"])
        if bis and bis > jetzt and x.get("an"):
            x["hand_rest_s"] = round(bis - jetzt)
        elif bis:
            _hand.pop(x["schluessel"], None)               # abgelaufen oder von Hand (App) ausgeschaltet
    _live.update({"t": time.time(), "v": out, "daten": daten})
    return out


# --- Analyse (STUFE 2): kurz einschalten, Leistung und Phase messen ---------------------------------------------------------
# Das ist die einzige Stelle, die einen Shelly SCHALTET. Sicherungen: eine Last zur Zeit, nur wenn alle Lasten aus sind, Auto-Aus im
# Gerät (toggle_after, schaltet auch bei Ausfall des Pi ab), Abbruch bei zu hoher Leistung, Strom oder Temperatur, Abbrechen-Knopf,
# am Ende Kontrolle, dass alles aus ist.
ANALYSE_AN_S = 25.0
ANALYSE_TIMER_S = 5                     # Auto-Aus im Gerät während der Analyse (kurz, damit der Test das Nachtriggern und das Selbstabschalten prüft)
ANALYSE_TRIGGER_S = 1.0                 # so oft wird der Einschaltbefehl wiederholt (setzt den Timer im Gerät neu)
ANALYSE_VOR_S = 8.0
ANALYSE_NACH_S = 8.0
ANALYSE_RUHE_S = 20.0
ANALYSE_EINSCHWING_S = 5.0              # so lange nach dem Einschalten werden Messwerte nicht gewertet
ANALYSE_TAKT_S = 0.6
MAX_W, MAX_A, MAX_T = 3500.0, 15.0, 65.0
MIN_MESS_W = 50.0                       # darunter gilt die Last als „nimmt nichts auf“
CAPTURE_ORDNER = "/mnt/emmdata/data/capture"
_ana = {"laeuft": False, "aktuell": None, "schritt": "", "ergebnisse": {}, "abbruch": False, "fehler": None, "start": None, "ende": None}
_ana_lock = threading.Lock()


def _schalten_direkt(ip, ausgang, an, auto_aus_s=None):
    """Direkter Schaltbefehl (Switch.Set) ohne Kommunikator; Rückfall, wenn keiner mit Schreibfreigabe läuft. Mit `auto_aus_s` schaltet das Gerät nach dieser Zeit selbst wieder aus."""
    pfad = "/rpc/Switch.Set?id=%d&on=%s" % (int(ausgang), "true" if an else "false")
    if an and auto_aus_s:
        pfad += "&toggle_after=%d" % int(auto_aus_s)
    return _hole(ip, pfad, timeout=3.0)


_schaltweg = None                                         # Kommunikator-Weg (`betrieb/lastschalter.py`), vom Startprogramm gesetzt; None = direkt


def schaltweg_setzen(fn):
    global _schaltweg
    _schaltweg = fn


def _schalten(ip, ausgang, an, auto_aus_s=None):
    """Einziger Schaltaufruf dieses Moduls: über den Kommunikator, wenn eingerichtet, sonst direkt."""
    return (_schaltweg or _schalten_direkt)(ip, ausgang, an, auto_aus_s)


_hy = {"daten": None, "ts": None, "ab": 0.0}          # Datenordner, Zeit der zuletzt gelieferten Zeile, frühester Messzeitpunkt
HYBRID_PHASEN_MAX_ALTER_S = 25.0                          # der Abfrager liest den Block alle ca. 10 s


def _hybrid_phasen():
    """Wirkleistung je Phase am Hybrid aus den Abfragedateien des RS485-Abfragers (FC4 0x006A, 12 Register, nur Lesen), Liste [L1, L2, L3] oder None.
    Die Zeile kommt etwa alle 10 s. Es wird jede Zeile nur einmal geliefert (None, solange keine neue da ist), und nur solche, die nicht älter als
    `HYBRID_PHASEN_MAX_ALTER_S` sind und nach `_hy["ab"]` gemessen wurden. Keine eigene Verbindung zum Gerät, kein Dongle."""
    import struct
    from emm.kern import geraetedaten
    if not _hy["daten"]:
        return None
    try:
        zeilen = geraetedaten.letzte_zeilen(_hy["daten"], "hybrid", 4, 0x006A, 12, n=1)
    except Exception:
        return None
    if not zeilen:
        return None
    z = zeilen[0]
    ts = z.get("ts")
    if not isinstance(ts, (int, float)) or ts < _hy["ab"] or time.time() - ts > HYBRID_PHASEN_MAX_ALTER_S:
        return None
    if _hy["ts"] is not None and ts <= _hy["ts"]:
        return None
    _hy["ts"] = ts
    sg = lambda v: v - 65536 if v > 32767 else v
    g = z["regs"]
    return [sg(g[2]), sg(g[6]), sg(g[10])]


def _phase_aus_deltas(deltas, p_last, anteil=0.5):
    """Phase 1 bis 3, wenn genau eine Phase deutlich steigt (mindestens `anteil` der Last) und die anderen kaum, sonst None."""
    if not deltas or p_last <= 0:
        return None
    i = max(range(3), key=lambda k: abs(deltas[k]))
    if deltas[i] >= anteil * p_last and all(abs(deltas[k]) <= 0.3 * p_last for k in range(3) if k != i):
        return i + 1
    return None


def _poll_ordner(capture_ordner):
    """Der Ordner `poll` liegt neben `capture`."""
    return os.path.join(os.path.dirname(os.path.normpath(capture_ordner)), "poll")


def _zaehler_phasen_sprung(t_ein, p_last, ordner=None):
    """Phase aus dem Zähler (FC4 0x2000, Wirkleistung je Phase, aus dem Mitschnitt und aus dem Abfrager): Sprung in den ersten 3 s nach dem Einschalten.
    Der Mitschnitt schreibt mit Verzug (bis 30 s), deshalb wird dies erst nach der Messung gerufen."""
    import glob
    import gzip
    import struct
    ordner = ordner or CAPTURE_ORDNER
    vor, nach = [], []
    letzt = None
    for fn in sorted(glob.glob(os.path.join(ordner, "zaehler_*.jsonl*")))[-3:]:
        try:
            f = gzip.open(fn, "rt") if fn.endswith(".gz") else open(fn, "r")
            with f:
                for zeile in f:
                    try:
                        r = json.loads(zeile)
                    except ValueError:
                        continue
                    if r.get("type") != "frame":
                        continue
                    b = bytes.fromhex(r["hex"])
                    if r["dir"] == "req":
                        if len(b) >= 6 and b[1] == 4:
                            letzt = (b[2] << 8 | b[3], b[4] << 8 | b[5])
                        continue
                    t = r["t"]
                    if t < t_ein - 12 or t > t_ein + 4:
                        continue
                    if letzt == (0x2000, 70) and len(b) >= 143 and b[1] == 4 and b[2] == 140:
                        p = [struct.unpack(">f", b[3 + i * 4:7 + i * 4])[0] / 10 for i in (10, 11, 12)]
                        (vor if t < t_ein else nach).append((t, p))
        except OSError:
            continue
    # Seit der DataHub den Zähler nicht mehr abfragt, kommt er aus dem Abfrager (poll/zaehler_<Tag>.jsonl, rund 1 s Takt, "ts" mit Sekundenbruchteilen)
    daten = os.path.dirname(_poll_ordner(ordner))
    for fn in [p for t in sorted(speicherorte.tage(daten, "zaehler"))[-2:] for p in speicherorte.dateien(daten, "zaehler", t)][-2:]:
        try:
            f = gzip.open(fn, "rt") if fn.endswith(".gz") else open(fn, "r")
            with f:
                for zeile in f:
                    if '"addr": 8192' not in zeile or '"regs"' not in zeile:
                        continue
                    try:
                        r = json.loads(zeile)
                        t = float(r["ts"]) if "ts" in r else datetime.datetime.fromisoformat(r["t"]).timestamp()
                        regs = r["regs"]
                        if t < t_ein - 12 or t > t_ein + 4 or len(regs) < 26:
                            continue
                        p = [struct.unpack(">f", struct.pack(">HH", regs[2 * i], regs[2 * i + 1]))[0] / 10 for i in (10, 11, 12)]
                    except (ValueError, KeyError, TypeError, struct.error):
                        continue
                    (vor if t < t_ein else nach).append((t, p))
        except OSError:
            continue
    vor = [p for t, p in vor if t > t_ein - 10]
    nach = [p for t, p in nach if t_ein + 0.3 < t < t_ein + 3.0]
    if len(vor) < 3 or not nach:
        return None
    mv = [sum(p[k] for p in vor) / len(vor) for k in range(3)]
    mn = [sum(p[k] for p in nach) / len(nach) for k in range(3)]
    return _phase_aus_deltas([mn[k] - mv[k] for k in range(3)], p_last, anteil=0.25)

def analyse_status():
    with _ana_lock:
        return json.loads(json.dumps(_ana))


def analyse_abbrechen():
    with _ana_lock:
        if _ana["laeuft"]:
            _ana["abbruch"] = True
            return True
    return False


def analyse_starten(daten, schluessel):
    """Startet die Analyse der angegebenen Lasten nacheinander. Voraussetzung: alle übernommenen Lasten sind erreichbar und aus."""
    if not schluessel:
        raise LastenFehler("Keine Last angegeben")
    alle = lade(daten)["lasten"]
    ziele = []
    for s in schluessel:
        l = next((x for x in alle if x["schluessel"] == s), None)
        if l is None:
            raise LastenFehler("Last nicht gefunden")
        ziele.append(l)
    for l in alle:
        st = _status(l)
        if not st["erreichbar"]:
            raise LastenFehler("%s ist nicht erreichbar" % l["name"])
        if st.get("an"):
            raise LastenFehler("%s ist an. Die Analyse startet nur, wenn alle Lasten aus sind" % l["name"])
    with _ana_lock:
        if _ana["laeuft"]:
            raise LastenFehler("Es läuft schon eine Analyse")
        _ana.update({"laeuft": True, "aktuell": None, "schritt": "startet", "ergebnisse": {}, "abbruch": False, "fehler": None,
                     "start": time.time(), "ende": None})
    threading.Thread(target=_analyse_lauf, args=(daten, ziele), daemon=True).start()


def _schritt(text, aktuell=None):
    with _ana_lock:
        _ana["schritt"] = text
        if aktuell is not None:
            _ana["aktuell"] = aktuell


def _abbruch():
    with _ana_lock:
        return _ana["abbruch"]


def _zaehler_reihe(daten, t_ein):
    """[(Zeit, [L1, L2, L3])] des Netzzählers aus `poll/zaehler_<Tag>.jsonl`: fertige Werte je Phase (`l`, zum Beispiel Shelly oder EM24) oder die Register des
    Chint (Block ab 0x2000). Nur Lesen."""
    import struct
    erg = []
    pfad = speicherorte.datei(daten, "zaehler", datetime.date.fromtimestamp(t_ein).isoformat())
    try:
        with open(pfad, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 4_000_000))
            for zeile in f:
                try:
                    r = json.loads(zeile)
                    if "l" in r:
                        l = [float(x) for x in r["l"]]
                    elif r.get("addr") == 0x2000 and len(r.get("regs", [])) >= 26:
                        l = [struct.unpack(">f", struct.pack(">HH", r["regs"][2 * i], r["regs"][2 * i + 1]))[0] / 10 for i in (10, 11, 12)]
                    else:
                        continue
                    if len(l) == 3:
                        erg.append((float(r["ts"]), l))
                except (ValueError, KeyError, TypeError, struct.error):
                    continue
    except OSError:
        pass
    return erg


def _zaehler_aenderung(daten, t_ein, dauer_s):
    """Änderung je Phase am Netzzähler: Median während die Last an war minus Median kurz davor. Zu wenige Werte: None."""
    import statistics
    reihe = _zaehler_reihe(daten, t_ein)
    vor = [l for ts, l in reihe if t_ein - 15.0 <= ts < t_ein]
    an = [l for ts, l in reihe if t_ein + min(ANALYSE_EINSCHWING_S, 4.0) <= ts <= t_ein + dauer_s]
    if len(vor) < 2 or len(an) < 2:
        return None
    return [statistics.median(x[k] for x in an) - statistics.median(x[k] for x in vor) for k in range(3)]


def _analyse_eine(daten, last):
    ip, ausgang, name = last["ip"], last["ausgang"], last["name"]
    erg = {"name": name, "ok": False, "meldung": "", "nennleistung_w": None, "phase": None}
    samples, hy_vor, hy_an = [], [], []
    t_ein = None
    _hy.update(daten=daten, ts=None, ab=0.0)
    try:
        _schritt("misst den Ausgangszustand", last["schluessel"])
        t0 = time.time()
        while time.time() - t0 < ANALYSE_VOR_S and not _abbruch():
            st = _status(last)
            if not st["erreichbar"]:
                raise LastenFehler("nicht erreichbar")
            if st.get("an"):
                raise LastenFehler("Ausgang ist schon an")
            h = _hybrid_phasen()
            if h:
                hy_vor.append(h)
            time.sleep(ANALYSE_TAKT_S)
        if _abbruch():
            erg["meldung"] = "abgebrochen"
            return erg
        _schritt("eingeschaltet, misst die Leistung")
        t_ein = time.time()
        _schalten(ip, ausgang, True, auto_aus_s=ANALYSE_TIMER_S)
        t1 = t_trig = time.time()
        _hy["ab"] = t1 + ANALYSE_EINSCHWING_S + 1.0          # nur Zeilen, die nach dem Einschwingen gemessen wurden
        n_trig, trig_fehler, t_aus = 1, 0, None
        while time.time() - t1 < ANALYSE_AN_S + ANALYSE_TIMER_S + 3.0:
            if _abbruch():
                erg["meldung"] = "abgebrochen"
                break
            if time.time() - t1 < ANALYSE_AN_S and time.time() - t_trig >= ANALYSE_TRIGGER_S:
                try:
                    _schalten(ip, ausgang, True, auto_aus_s=ANALYSE_TIMER_S)         # Nachtriggern: Timer im Gerät beginnt von vorn
                    n_trig += 1
                except Exception:
                    trig_fehler += 1
                t_trig = time.time()
            st = _status(last)
            if not st["erreichbar"]:
                erg["meldung"] = "Gerät nicht mehr erreichbar, es schaltet über das Auto-Aus selbst ab"
                break
            if time.time() - t1 < ANALYSE_AN_S or st.get("an"):
                samples.append((time.time(), st))
            if (st.get("leistung_w") or 0) > MAX_W or (st.get("strom_a") or 0) > MAX_A or (st.get("temp_c") or 0) > MAX_T:
                erg["meldung"] = "Grenze überschritten, ausgeschaltet"
                break
            if time.time() - t1 > 2 and not st.get("an"):
                t_aus = time.time()
                break                                   # Auto-Aus oder von Dritten ausgeschaltet
            h = _hybrid_phasen()
            if h and time.time() - t1 > ANALYSE_EINSCHWING_S + 1.0:
                hy_an.append(h)
            time.sleep(ANALYSE_TAKT_S)
    except LastenFehler as e:
        erg["meldung"] = str(e)
        return erg
    finally:
        if t_ein is not None:
            for _ in range(3):
                try:
                    _schalten(ip, ausgang, False)
                    break
                except Exception:
                    time.sleep(0.5)
    if t_aus is not None and not erg["meldung"]:
        if t_aus - t1 < ANALYSE_AN_S:
            erg["meldung"] = "Nachtriggern hat nicht gehalten: nach %.0f s ausgegangen, obwohl alle %.0f s neu getriggert wurde (oder von Dritten ausgeschaltet)" % (t_aus - t1, ANALYSE_TRIGGER_S)
            return erg
        erg["nachtriggern"] = {"ok": True, "triggers": n_trig, "fehler": trig_fehler, "timer_s": ANALYSE_TIMER_S,
                               "aus_nach_letztem_trigger_s": round(t_aus - t_trig, 1)}
    elif not erg["meldung"]:
        erg["meldung"] = "Gerät hat sich nach dem letzten Trigger nicht selbst ausgeschaltet (Auto-Aus unwirksam), wurde von Hand ausgeschaltet"
        return erg
    _schritt("ausgeschaltet, wertet aus")
    t2 = time.time()
    while time.time() - t2 < ANALYSE_NACH_S and not _abbruch():
        time.sleep(ANALYSE_TAKT_S)
    # Zwei Blickwinkel: erst der Netzzähler; gleicht der Akku die Last sofort aus, sieht er nichts, dann zeigt es der Wechselrichter
    wr = None
    if hy_vor and hy_an:
        wr = [sum(h[k] for h in hy_an) / len(hy_an) - sum(h[k] for h in hy_vor) / len(hy_vor) for k in range(3)]
    stabil = [s for t, s in samples if t > t_ein + ANALYSE_EINSCHWING_S and s.get("an") and s.get("leistung_w") is not None]
    laufend = [s for t, s in samples if t > t_ein + ANALYSE_EINSCHWING_S and s.get("an")]
    if not stabil and laufend:
        # Das Gerät hat keine Leistungsmessung: Die Leistung wird aus der Änderung am Netzzähler, sonst am Wechselrichter geschätzt (alle drei Phasen zusammen).
        p, quelle = None, None
        d_zaehler = _zaehler_aenderung(daten, t_ein, ANALYSE_AN_S)
        for name_q, d_q in (("Netzzähler", d_zaehler), ("Wechselrichter", wr)):
            if d_q and sum(d_q) >= MIN_MESS_W:
                p, quelle = sum(d_q), name_q
                break
        if p is None:
            erg["meldung"] = ("Das Gerät hat keine Leistungsmessung, und weder am Netzzähler noch am Wechselrichter war eine eindeutige Änderung zu sehen. "
                              "Bitte die Nennleistung von Hand eintragen.")
            return erg
        erg["nennleistung_w"] = round(p)
        erg["nennleistung_quelle"] = "%s (Gerät ohne Leistungsmessung, geschätzt)" % quelle
        erg["spannung_v"] = erg["strom_a"] = None
    elif not stabil:
        erg["meldung"] = erg["meldung"] or "keine Messwerte"
        return erg
    else:
        p = sum(s["leistung_w"] for s in stabil) / len(stabil)
        if p < MIN_MESS_W:
            erg["meldung"] = ("Keine Leistung gemessen (%.0f W). Ist die Last durch einen Thermostat gesperrt, zum Beispiel weil der Speicher warm ist? "
                              "Bitte später noch einmal versuchen." % p)
            return erg
        erg["nennleistung_w"] = round(p)
        erg["spannung_v"] = round(sum(s.get("spannung_v") or 0 for s in stabil) / len(stabil), 1)
        erg["strom_a"] = round(sum(s.get("strom_a") or 0 for s in stabil) / len(stabil), 2)
    phase = None
    aenderung = _zaehler_aenderung(daten, t_ein, ANALYSE_AN_S)
    if aenderung:
        phase = _phase_aus_deltas(aenderung, p)
        if phase:
            erg["phasen_quelle"] = "Netzzähler"
    if phase is None and wr:
        phase = _phase_aus_deltas(wr, p)
        if phase:
            erg["phasen_quelle"] = "Wechselrichter"
    if phase is None and not _abbruch() and (os.path.isdir(CAPTURE_ORDNER) or os.path.isdir(_poll_ordner(CAPTURE_ORDNER))):
        _schritt("sucht die Phase im Zählermitschnitt")
        warte_bis = time.time() + 38
        while time.time() < warte_bis and not _abbruch():
            time.sleep(2.0)
            phase = _zaehler_phasen_sprung(t_ein, p)
            if phase:
                erg["phasen_quelle"] = "Netzzähler"
                break
    erg["phase"] = phase
    erg["ok"] = True
    erg["meldung"] = erg["meldung"] or ("gemessen: %d W, Phase L%d" % (erg["nennleistung_w"], phase) if phase else
                                         "gemessen: %d W, Phase nicht eindeutig erkannt" % erg["nennleistung_w"])
    d = lade(daten)
    for x in d["lasten"]:
        if x["schluessel"] == last["schluessel"]:
            x["nennleistung_w"] = erg["nennleistung_w"]
            if phase:
                x["phase"] = phase
            x["messung"] = {"datum": datetime.datetime.now().isoformat(timespec="seconds"), "quelle": "Analyse-Knopf",
                            "spannung_v": erg["spannung_v"], "strom_a": erg["strom_a"], "phasen_quelle": erg.get("phasen_quelle"),
                            "leistung_quelle": erg.get("nennleistung_quelle", "Gerät"),
                            "nachtriggern": erg.get("nachtriggern")}
    _speichere(daten, d)
    return erg


def _analyse_lauf(daten, ziele):
    try:
        for i, last in enumerate(ziele):
            if _abbruch():
                break
            erg = _analyse_eine(daten, last)
            with _ana_lock:
                _ana["ergebnisse"][last["schluessel"]] = erg
            if i < len(ziele) - 1 and not _abbruch():
                _schritt("Pause zwischen den Lasten")
                t = time.time()
                while time.time() - t < ANALYSE_RUHE_S and not _abbruch():
                    time.sleep(0.3)
        # Endkontrolle: alles aus
        for l in lade(daten)["lasten"]:
            st = _status(l)
            if st.get("an"):
                try:
                    _schalten(l["ip"], l["ausgang"], False)
                except Exception:
                    pass
    except Exception as e:
        with _ana_lock:
            _ana["fehler"] = str(e)
    finally:
        with _ana_lock:
            _ana["laeuft"] = False
            _ana["aktuell"] = None
            _ana["schritt"] = "abgebrochen" if _ana["abbruch"] else "fertig"
            _ana["ende"] = time.time()


# --- Handschaltung (STUFE 3): Lasten von Hand ein- und ausschalten --------------------------------------------------------
# Jedes Einschalten trägt ein Auto-Aus im Gerät (toggle_after), das auch ohne den Pi abschaltet. Ausschalten ist immer möglich.
MIN_MINUTEN, MAX_MINUTEN = 1, 720
MAX_GESAMT_W = 9000.0                   # Summe der gemessenen Nennleistungen aller eingeschalteten Lasten
_hand = {}                              # Schlüssel -> Ende der Handschaltung (Unix-Zeit), Vorrang vor einer späteren Automatik


def fehlertext(last, ex):
    """Was beim Schalten schiefging, in Worten: Antwortet der Shelly nicht, ist er offline; alles andere bleibt, wie es ist."""
    t = str(ex)
    if any(x in t.lower() for x in ("timed out", "time out", "timeout", "urlopen", "unreachable", "refused", "no route")):
        return "%s: Der Shelly ist offline (keine Antwort). Bitte Strom und WLAN am Gerät prüfen." % last.get("name")
    return "%s: %s" % (last.get("name"), t)


def handschalten(daten, schluessel, an, minuten=None):
    """Schaltet die angegebenen Lasten ein (mit Auto-Aus nach `minuten`) oder aus. Gibt je Last "ok" oder den Fehlertext zurück."""
    if not isinstance(schluessel, list) or not schluessel or len(schluessel) > 10 or not all(isinstance(s, str) for s in schluessel):
        raise LastenFehler("Ungültige Anfrage")
    if analyse_status()["laeuft"]:
        raise LastenFehler("Eine Analyse läuft, bitte warten oder abbrechen")
    alle = lade(daten)["lasten"]
    ziele = []
    for s in schluessel:
        l = next((x for x in alle if x["schluessel"] == s), None)
        if l is None:
            raise LastenFehler("Last nicht gefunden")
        ziele.append(l)
    an = bool(an)
    if an:
        try:
            minuten = int(minuten)
        except (TypeError, ValueError):
            raise LastenFehler("Dauer fehlt")
        if not MIN_MINUTEN <= minuten <= MAX_MINUTEN:
            raise LastenFehler("Die Dauer muss zwischen %d und %d Minuten liegen" % (MIN_MINUTEN, MAX_MINUTEN))
        schluessel_ziel = {z["schluessel"] for z in ziele}
        jetzt_an = {x["schluessel"]: x for x in live(daten, max_alter=0)}
        schon = sum((x.get("nennleistung_w") or 0) for x in alle if x["schluessel"] not in schluessel_ziel and jetzt_an.get(x["schluessel"], {}).get("an"))
        dazu = sum((z.get("nennleistung_w") or 0) for z in ziele)
        if schon + dazu > MAX_GESAMT_W:
            raise LastenFehler("Zusammen wären das etwa %d W, erlaubt sind höchstens %d W" % (schon + dazu, MAX_GESAMT_W))
    ergebnis = {}
    for l in ziele:
        try:
            _schalten(l["ip"], l["ausgang"], an, auto_aus_s=(minuten * 60) if an else None)
            if an:
                _hand[l["schluessel"]] = time.time() + minuten * 60
            else:
                _hand.pop(l["schluessel"], None)
            ergebnis[l["schluessel"]] = "ok"
        except Exception as e:
            ergebnis[l["schluessel"]] = fehlertext(l, e)
        time.sleep(0.3)
    _live["t"] = 0.0                                          # Anzeige beim nächsten Abruf neu lesen
    return ergebnis