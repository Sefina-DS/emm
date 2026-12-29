"""Suche nach Modbus-TCP-Geräten im Netz (nur lesend). Port 502 sagt nur „da lauscht etwas“; erkannt wird ein Gerät erst, wenn eine **Kennungsprobe** des Herstellers
(in `emm/hersteller/<name>/`, die sich hier mit `PROBEN.append(funktion)` anmeldet) es eindeutig benennt. Eine Probe bekommt `(host, port)` und gibt ein Dictionary
mit mindestens `typ`, `ip` (ergänzt die Suche) und `seriennr` oder `None` zurück. Funde gehen ins Geräteregister (`geraeteregister.fund_modbus_zaehler`)."""
import concurrent.futures as cf
import ipaddress
import json
import socket
import threading
import time

PORT = 502
PROBEN = []                                   # melden die Hersteller-Pakete an
PROBEN_ZUERST = []                            # vor allen anderen (auch vor dem Stick): nur Proben mit eindeutiger Kennung, für Geräte, die nach fremden Abfragen Verbindungen abweisen
HTTP_PROBEN = []                              # Kennungsproben für Geräte mit Weboberfläche (Port 80, nur GET); jede bekommt `(ip, faktor)`
_such_lock = threading.Lock()
_such = {"laeuft": False, "start": None, "ende": None, "netz": None, "ergebnis": [], "unbekannt": [], "fehler": None, "offene_ports": 0, "nachgefunden": [], "http": []}


class SucheFehler(Exception):
    pass


def _pruefen(ip, faktor=1.0):
    """(Fund oder None, Port offen) für eine Adresse. Antwortet der Port, passt aber keine Probe, ist der Fund `{"ip", "port", "unbekannt": True}`."""
    try:
        socket.create_connection((ip, PORT), timeout=0.8 * faktor).close()
    except OSError:
        return None, False
    from emm.kern import anlage
    for probe in list(PROBEN_ZUERST) + [anlage.dongle_probe] + list(PROBEN):         # dann der Stick eines Wechselrichters: er zeigt Register, die auch zu anderen Geräten passen
        try:
            r = probe(ip, PORT)
        except Exception:                                          # eine fehlerhafte Probe darf die Suche nicht beenden
            r = None
        if r:
            return dict(r, ip=ip), True
    return {"ip": ip, "port": PORT, "unbekannt": True}, True


def _funde_melden(daten, gefunden):
    """Trägt die Funde ins Register ein; ein Fehler stört die Suche nie."""
    if daten is None or not gefunden:
        return
    try:
        from emm.kern import geraeteregister as gr
        gr.funde_eintragen(daten, [f for g in gefunden for f in gr.funde_modbus(g)])
    except Exception:
        pass


def _http_suche(hosts, bekannte):
    """Zweiter Durchgang über das Netz mit den HTTP-Proben (zum Beispiel OpenDTU). Ein Fund je Adresse, sortiert; eine fehlerhafte Probe stört nie."""
    if not HTTP_PROBEN:
        return []
    from emm.kern import suchlauf

    def _einzeln(ip, faktor):
        for probe in list(HTTP_PROBEN):
            try:
                r = probe(ip, faktor)
            except Exception:
                r = None
            if r:
                return dict(r, ip=ip)
        return None
    treffer, _ = suchlauf.mehrfach(hosts, _einzeln, bekannte=bekannte)
    return sorted(treffer.values(), key=lambda x: tuple(int(p) for p in x["ip"].split(".")))


def _http_melden(daten, http):
    if daten is None or not http:
        return
    try:
        from emm.kern import geraeteregister as gr
        gr.funde_eintragen(daten, [f for g in http for f in gr.funde_http(g)])
    except Exception:
        pass


def _suche_lauf(netz, daten, mit_modbus=True, mit_http=True):
    try:
        net = ipaddress.ip_network(netz, strict=False)
        hosts = [str(h) for h in net.hosts()] or [str(net.network_address)]
        gefunden, unbekannt, offen = [], [], 0
        from emm.kern import geraeteregister as _gr, suchlauf
        bekannt_ips = _gr.bekannte_adressen(daten) if daten is not None else set()

        def _einzeln(ip, faktor):                                  # der Port-Test liefert (Fund, offen); nur ein Fund zählt als Treffer
            fund, port_offen = _pruefen(ip, faktor)
            return {"fund": fund, "offen": port_offen} if fund else None
        treffer, nachgefunden = suchlauf.mehrfach(hosts, _einzeln, bekannte=bekannt_ips) if mit_modbus else ({}, [])
        for ip, t in treffer.items():
            offen += 1
            if t["fund"].get("unbekannt"):
                unbekannt.append(t["fund"])
            else:
                gefunden.append(t["fund"])
        if daten is not None:                                      # ein Gerät, das schon unter anderer Art bekannt ist (zum Beispiel Shelly Gen4), zählt nicht als unbekannt
            try:
                from emm.kern import geraeteregister as gr
                bekannt = gr._adressen_anderer_geraete(daten, gr.lade(daten))
                unbekannt = [u for u in unbekannt if u["ip"] not in bekannt]
            except Exception:
                pass
        http = _http_suche(hosts, bekannt_ips) if mit_http else []
        gefunden.sort(key=lambda x: tuple(int(p) for p in x["ip"].split(".")))
        unbekannt.sort(key=lambda x: tuple(int(p) for p in x["ip"].split(".")))
        with _such_lock:
            _such.update({"ergebnis": gefunden, "unbekannt": unbekannt, "fehler": None, "offene_ports": offen, "nachgefunden": sorted(nachgefunden), "http": http})
        _funde_melden(daten, gefunden + unbekannt)
        _http_melden(daten, http)
    except Exception as e:                                         # die Anzeige darf nie abstürzen
        with _such_lock:
            _such["fehler"] = str(e)
    finally:
        with _such_lock:
            _such["laeuft"] = False
            _such["ende"] = time.time()


def suche_starten(daten, netz=None, modbus=True, http=True):
    """Startet die Suche im Hintergrund; `False`, wenn schon eine läuft. Ohne `netz` gilt das eigene Netz mit seiner echten Maske (höchstens /22)."""
    from emm.kern import lasten, treiberregister
    treiberregister.lade_hersteller()                              # meldet die Proben an
    netz = netz or lasten.eigenes_netz()
    try:
        ipaddress.ip_network(netz, strict=False)
    except ValueError:
        raise SucheFehler("Ungültiges Netz")
    with _such_lock:
        if _such["laeuft"]:
            return False
        _such.update({"laeuft": True, "start": time.time(), "ende": None, "netz": netz, "fehler": None})
    threading.Thread(target=_suche_lauf, args=(netz, daten, modbus, http), daemon=True).start()
    return True


def suche_status():
    with _such_lock:
        return json.loads(json.dumps(_such))
