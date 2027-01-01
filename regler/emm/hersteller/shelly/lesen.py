"""Shelly lesen (HTTP-RPC, nur GET) für den HTTP-Kommunikator: Geräteliste, Abfragepfad und Zeilenformat.

Das Zeilenformat ist das der bisherigen Aufzeichnung `poller/shelly_spannung.py` (`poll/shelly_<Tag>.jsonl`), damit Anzeige, Log-Pflege und Sicherung unverändert
bleiben: {"t", "ts", "dev": "shelly", "lasten": [{"name", "phase", "v", "w", "an", "a", "fehler"?}], "erzeuger"?: [{"name", "w", "v", "wh", "rueck_wh", "fehler"?}]}.
Netzzähler (Shelly 3EM Gen1, Pro 3EM / EM Gen2 und neuer) liest eine eigene Verbindung mit `quellen["nur"] = "zaehler"` (Vorlage `shelly-zaehler-01.toml`, Intervall 3 s) und schreibt
`poll/zaehler_<Tag>.jsonl`: {"t", "ts", "dev": "zaehler", "quelle": "shelly", "netz_w" (Bezug positiv), "l", "v", "i", "pf", "f" (nur Gen2), "bezug_wh", "einsp_wh"} oder
{"t", "ts", "dev", "quelle", "fehler"}. Welcher Zähler gelesen wird, steht in `anlage.json`: `netzzaehler.quelle = "shelly:<ip>"` (Auswahl in den Einstellungen), Name aus `shelly_zaehler`.
Der Kommunikator kennt keinen Hersteller; er lädt dieses Modul über `treiber = "shelly"` (`emm.hersteller.<treiber>.lesen`).
"""
import datetime
import json

DEV = "shelly"


def _json(pfad):
    try:
        with open(pfad, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def geraete(quellen):
    """Geräte aus `quellen = {"lasten": Pfad, "anlage": Pfad}`; jeder Durchlauf neu (IP-Wechsel gelten sofort). Jedes: {"schluessel", "name", "ip", "art", ...}.
    Lasten: `konfig/lasten.json` (Schlüssel `lasten`, Einträge mit `ip`); Erzeuger: `konfig/anlage.json` (Schlüssel `wechselrichter`, `art` = shelly, `ip`, `abfrage`)."""
    erg, benutzt = [], set()
    if quellen.get("nur") == "zaehler":                              # eigene Verbindung für den Netzzähler (kurzer Takt), keine Lasten und Erzeuger
        a = _json(quellen.get("anlage") or "") or {}
        q = (a.get("netzzaehler") or {}).get("quelle")
        if isinstance(q, str) and q.startswith("shelly:"):
            ip = q[len("shelly:"):]
            z = next((x for x in a.get("shelly_zaehler", []) if isinstance(x, dict) and x.get("ip") == ip), {})
            return [{"art": "zaehler", "name": z.get("name") or "Shelly-Zähler", "ip": ip, "schluessel": "zaehler:%s" % ip}]
        return []

    def aufnehmen(g):
        s, n = "%s:%s" % (g["art"], g["name"]), 2
        while s in benutzt:
            s = "%s:%s#%d" % (g["art"], g["name"], n)
            n += 1
        benutzt.add(s)
        g["schluessel"] = s
        erg.append(g)

    d = _json(quellen.get("lasten") or "") or {}
    for l in d.get("lasten", []):
        if isinstance(l, dict) and l.get("ip"):
            try:
                ausgang = int(l.get("ausgang", 0))
            except (TypeError, ValueError):
                continue
            aufnehmen({"art": "last", "name": l.get("name"), "ip": str(l["ip"]), "phase": l.get("phase"), "ausgang": ausgang, "messkanal": l.get("messkanal", 0)})
    d = _json(quellen.get("anlage") or "") or {}
    for m in d.get("messpunkte") or []:                              # Zähler im Haus: im normalen Takt mitgelesen
        q = m.get("quelle") if isinstance(m, dict) else None
        if isinstance(q, str) and q.startswith("shelly:"):
            erg.append({"art": "messpunkt", "name": m.get("name") or "Zähler", "ip": q[len("shelly:"):], "quelle": q, "schluessel": "messpunkt:%s" % q})
    for w in d.get("wechselrichter", []):
        if isinstance(w, dict) and w.get("art") == "shelly" and w.get("ip") and w.get("abfrage"):
            aufnehmen({"art": "erzeuger", "name": w.get("name"), "ip": str(w["ip"]), "abfrage": str(w["abfrage"])})
    return erg


def lese_zaehler(g, abfrage, timeout):
    """Ein Zähler lesen (nur GET). Gen2 und neuer: `EM.GetStatus` und `EMData.GetStatus` (Zählerstände), Gen1: `/status` (emeters). Gibt die Messwerte der Zeile zurück."""
    ip = g["ip"]
    try:
        st = abfrage(ip, "/rpc/EM.GetStatus?id=0", timeout)
        if not isinstance(st, dict) or "total_act_power" not in st and "a_act_power" not in st:
            raise ValueError("keine EM-Antwort")
        e = {"netz_w": st.get("total_act_power"), "l": [st.get("a_act_power"), st.get("b_act_power"), st.get("c_act_power")],
             "v": [st.get("a_voltage"), st.get("b_voltage"), st.get("c_voltage")], "i": [st.get("a_current"), st.get("b_current"), st.get("c_current")],
             "pf": [st.get("a_pf"), st.get("b_pf"), st.get("c_pf")]}
        if st.get("a_freq") is not None:
            e["f"] = st.get("a_freq")
        try:
            ed = abfrage(ip, "/rpc/EMData.GetStatus?id=0", timeout)
            e.update(bezug_wh=ed.get("total_act"), einsp_wh=ed.get("total_act_ret"))
        except Exception:
            pass
        return e
    except Exception:
        pass
    st = abfrage(ip, "/status", timeout)                                   # Gen1 (zum Beispiel 3EM)
    em = (st or {}).get("emeters") or []
    if not em:
        raise ValueError("keine Zählerdaten")
    w = [x.get("power") for x in em]
    total = st.get("total_power")
    if total is None and all(x is not None for x in w):
        total = sum(w)
    return {"netz_w": None if total is None else round(total, 1), "l": [None if x is None else round(x, 1) for x in w], "v": [x.get("voltage") for x in em],
            "i": [x.get("current") for x in em], "pf": [x.get("pf") for x in em],                # Gen1 meldet keine Netzfrequenz
            "bezug_wh": sum(x.get("total", 0) for x in em), "einsp_wh": sum(x.get("total_returned", 0) for x in em)}


def zaehler_zeile(e, jetzt, fehler=None):
    """Zeile des Netzzählers (`poll/zaehler_<Tag>.jsonl`) aus den Messwerten `e` oder dem Fehlertext."""
    z = {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": "zaehler", "quelle": "shelly"}
    if fehler:
        z["fehler"] = fehler
    else:
        z.update(e)
    return z


def messpunkt_zeile(g, e, jetzt, fehler=None):
    """Zeile eines Zählers im Haus (`poll/messpunkt_<Tag>.jsonl`)."""
    z = {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": "messpunkt", "messpunkt": g["quelle"]}
    if fehler:
        z["fehler"] = fehler
    else:
        z.update(e)
    return z


def pfad(g):
    """Abfragepfad (nur GET): Switch.GetStatus der Last oder die konfigurierte Abfrage des Erzeugers."""
    return "/rpc/Switch.GetStatus?id=%d" % g["ausgang"] if g["art"] == "last" else g["abfrage"]


def nachlesen(g, status, abfrage, timeout):
    """Manche Shelly (EM Gen3) schalten über ein Relais, messen aber in eigenen Messkanälen (`em1:N`): dann fehlt dem Schalter die Leistung. In dem Fall wird der Messkanal
    der Last (`messkanal`, ohne Angabe 0) dazugelesen (nur GET). Ohne Messkanal bleibt die Antwort, wie sie ist."""
    if g["art"] != "last" or not isinstance(status, dict) or "apower" in status:
        return status
    try:
        em = abfrage(g["ip"], "/rpc/EM1.GetStatus?id=%d" % int(g.get("messkanal") or 0), timeout)
        if "act_power" not in em:
            return status
        return dict(status, apower=em["act_power"], voltage=em.get("voltage"), current=em.get("current"))
    except Exception:
        return status


def eintrag(g, status, fehler=None):
    """Ein Eintrag der Zeile aus der Antwort (`status`, ein Dict) oder dem Fehlertext; bei Fehler Messwerte `None` und `fehler`."""
    if g["art"] == "last":
        e = {"name": g["name"], "phase": g.get("phase"), "v": None, "w": None, "an": None, "a": None}
        if fehler is None:
            e.update(v=status.get("voltage"), w=status.get("apower"), an=status.get("output"), a=status.get("current"))
    else:
        e = {"name": g["name"], "w": None, "v": None, "wh": None, "rueck_wh": None}
        if fehler is None:
            w = status.get("apower")
            e.update(w=None if w is None else round(w, 1), v=status.get("voltage"), wh=(status.get("aenergy") or {}).get("total"),
                     rueck_wh=(status.get("ret_aenergy") or {}).get("total"))
    if fehler is not None:
        e["fehler"] = fehler
    return e


def zeile(lasten, erzeuger, jetzt):
    z = {"t": datetime.datetime.fromtimestamp(jetzt).isoformat(timespec="seconds"), "ts": round(jetzt, 3), "dev": DEV, "lasten": lasten}
    if erzeuger:
        z["erzeuger"] = erzeuger
    return z
