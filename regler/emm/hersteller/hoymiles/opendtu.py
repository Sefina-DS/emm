"""OpenDTU (Hoymiles-Gateway, ESP32): Kennungsprobe über die HTTP-Schnittstelle, nur lesend (GET).

Quelle: Dokumentation der OpenDTU (Web-API) und die erste Abfrage an einer echten OpenDTU (20.12.2026, nur GET): `/api/system/status` und `/api/livedata/status` antworten ohne
Anmeldung, `/api/inverter/list` verlangt eine Anmeldung (401). Die Probe meldet jede JSON-Antwort von `/api/system/status` und hält fest, ob die erwarteten Schlüssel dabei waren
(`erkannt`) und welche Schlüssel die Antwort hatte (`schluessel`); die Wechselrichter kommen aus `/api/livedata/status` (`inverters`)."""
import json
import socket
import urllib.request

PORT = 80
ERWARTET = ("git_hash", "pioenv", "hostname")           # Schlüssel von /api/system/status laut Dokumentation (nicht am Gerät gelesen)
MAX_WR = 20


def _hole(ip, pfad, timeout):
    with urllib.request.urlopen("http://%s:%d%s" % (ip, PORT, pfad), timeout=timeout) as r:
        return json.loads(r.read(200000).decode("utf-8", "replace"))


def _hole_mit_anmeldung(ip, pfad, benutzer, passwort, timeout):
    """GET mit Anmeldung (Basic). Gibt (Statuscode, JSON oder None) zurück; ein Fehlercode ist ein Ergebnis, keine Ausnahme."""
    import base64
    import urllib.error
    kopf = {"Authorization": "Basic " + base64.b64encode(("%s:%s" % (benutzer, passwort)).encode("utf-8")).decode("ascii")}
    req = urllib.request.Request("http://%s:%d%s" % (ip, PORT, pfad), headers=kopf, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read(200000).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return e.code, None


def zugang_pruefen(ip, benutzer, passwort, timeout=4.0):
    """Prüft die Anmeldung mit einem lesenden Aufruf (`GET /api/inverter/list`, braucht eine Anmeldung) und liest den Begrenzungsstand (`GET /api/limit/status`).
    SCHREIBT NICHTS. Ergebnis: `{"anmeldung": "ok" | "abgelehnt" | "nicht_erreichbar" | "unklar", "wechselrichter": [{name, seriennr, typ, limit_relativ, leistung_max_w, limit_status}], "hinweis"}`.
    Ob die Begrenzung selbst funktioniert, ist damit NICHT geprüft (das ist ein Schreiben und braucht ein eigenes Go)."""
    try:
        code, liste = _hole_mit_anmeldung(ip, "/api/inverter/list", benutzer, passwort, timeout)
    except Exception:
        return {"anmeldung": "nicht_erreichbar", "wechselrichter": [], "hinweis": "Die OpenDTU antwortet nicht."}
    if code in (401, 403):
        return {"anmeldung": "abgelehnt", "wechselrichter": [], "hinweis": "Benutzer oder Passwort wurden von der OpenDTU abgelehnt."}
    if code != 200 or not isinstance(liste, dict):
        return {"anmeldung": "unklar", "wechselrichter": [], "hinweis": "Unerwartete Antwort der OpenDTU (Code %s)." % code}
    try:
        limit = _hole(ip, "/api/limit/status", timeout)
    except Exception:
        limit = {}
    wr = []
    for x in (liste.get("inverter") or [])[:MAX_WR]:
        if not isinstance(x, dict):
            continue
        l = limit.get(str(x.get("serial"))) if isinstance(limit, dict) else None
        l = l if isinstance(l, dict) else {}
        wr.append({"name": str(x.get("name")), "seriennr": str(x.get("serial")), "typ": x.get("type"), "limit_relativ": l.get("limit_relative"),
                   "leistung_max_w": l.get("max_power"), "limit_status": l.get("limit_set_status")})
    return {"anmeldung": "ok", "wechselrichter": wr,
            "hinweis": "Die Anmeldung funktioniert. Es wurde nichts geschrieben; ob sich die Leistung begrenzen lässt, ist damit nicht geprüft."}


def erkennen(ip, faktor=1.0):
    """Fund `{"ip", "typ", "erkannt", "schluessel", "hostname", "firmware", "wechselrichter": [{"name", "seriennr"}]}` oder `None`, wenn Port 80 nichts liefert, das wie die
    Statusantwort einer OpenDTU aussieht (JSON-Objekt). Nur GET."""
    try:
        socket.create_connection((ip, PORT), timeout=0.6 * faktor).close()
    except OSError:
        return None
    try:
        s = _hole(ip, "/api/system/status", 1.5 * faktor)
    except Exception:
        return None
    if not isinstance(s, dict) or not s:
        return None
    treffer = sum(1 for k in ERWARTET if k in s)
    fund = {"ip": ip, "typ": "OpenDTU" if treffer >= 2 else "HTTP-Gerät mit /api/system/status", "erkannt": treffer >= 2,
            "schluessel": sorted(str(k) for k in s)[:40], "hostname": s.get("hostname") if isinstance(s.get("hostname"), str) else None,
            "firmware": s.get("git_hash") if isinstance(s.get("git_hash"), str) else None, "wechselrichter": []}
    try:
        liste = _hole(ip, "/api/livedata/status", 1.5 * faktor).get("inverters") or []
        fund["wechselrichter"] = [_wechselrichter(ip, x, faktor) for x in liste[:MAX_WR] if isinstance(x, dict)]
    except Exception:
        pass
    return fund


def _wechselrichter(ip, x, faktor):
    """Ein Wechselrichter an der DTU: Name, Seriennummer, Erreichbarkeit, Modell und Nennleistung (`/api/devinfo/status`) und Zahl der DC-Eingänge (`/api/livedata/status?inv=`);
    was sich nicht lesen lässt, bleibt `None`."""
    r = {"name": str(x.get("name")), "seriennr": str(x.get("serial")), "erreichbar": x.get("reachable"), "modell": None, "nennleistung_w": None, "eingaenge": None}
    try:
        d = _hole(ip, "/api/devinfo/status?inv=%s" % r["seriennr"], 1.5 * faktor)
        r["modell"] = d.get("hw_model_name") if isinstance(d.get("hw_model_name"), str) else None
        mp = d.get("max_power")
        r["nennleistung_w"] = mp if isinstance(mp, (int, float)) and not isinstance(mp, bool) and mp > 0 else None
    except Exception:
        pass
    try:
        dc = (_hole(ip, "/api/livedata/status?inv=%s" % r["seriennr"], 1.5 * faktor).get("inverters") or [{}])[0].get("DC") or {}
        r["eingaenge"] = len(dc) or None
    except Exception:
        pass
    return r
