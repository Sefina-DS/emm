"""Zählerausgang eines Kommunikators: Die Gegenstelle (zum Beispiel eine DTU) fragt EMM nach dem Netzwert. Nur GET, nur dieser eine Pfad, nur die Geräte des
Kommunikators (und der eigene Rechner); nimmt nichts entgegen. Jeder Abruf wird vermerkt (`bericht/netzabruf.json`), damit die Überwachung merkt, wenn er ausbleibt."""
import http.server
import json
import os
import threading
import time

from emm.kern import netzleistung, speicherorte

VERMERK_ALLE_S = 10.0


def _vermerke(daten, ip, t, stand, schloss):
    with schloss:
        if t - stand.get(ip, 0) < VERMERK_ALLE_S:
            return
        pfad = speicherorte.status_schreibpfad(daten, "netzabruf.json")
        try:
            with open(pfad, encoding="utf-8") as f:
                stand.update({k: v for k, v in json.load(f).items() if k != ip})
        except (OSError, ValueError, AttributeError):
            pass
        stand[ip] = t
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
        with open(pfad + ".tmp", "w", encoding="utf-8") as f:
            json.dump(stand, f)
        os.replace(pfad + ".tmp", pfad)


def starten(daten, erlaubte, pfad, port, anteil=lambda: 1.0, adresse="0.0.0.0", jetzt=time.time, wert=netzleistung.wert):
    """`erlaubte()` liefert die Adressen, die fragen dürfen, `anteil()` den Teil des Netzwerts für diese Gegenstelle (beides bei jeder Anfrage neu).
    Gibt den Server zurück, er läuft in eigenen Fäden."""
    stand, schloss = {}, threading.Lock()

    class Anfrage(http.server.BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *a):
            pass

        def do_GET(self):
            ip = self.client_address[0]
            if ip != "127.0.0.1" and ip not in erlaubte():
                return self._antworte(403, {"fehler": "nicht eingetragen"})
            if self.path.split("?")[0] != pfad:
                return self._antworte(404, {"fehler": "unbekannt"})
            t = jetzt()
            try:
                _vermerke(daten, ip, t, stand, schloss)
                n = wert(daten, t)
                if n and n.get("erlaubt_w") is not None:        # ohne Grenze bleibt „viel Bezug“ ungeteilt: dann soll jede ganz aufmachen
                    n = dict(n, power_w=round(n["power_w"] * anteil(), 1))
            except Exception as e:                              # nie den Faden mit einem Stapelbericht beenden
                print("Zählerausgang: %s: %s" % (type(e).__name__, e), flush=True)
                n = None
            self._antworte(200 if n else 503, n or {"fehler": "kein frischer Netzwert"})

        def _antworte(self, status, d):
            b = json.dumps(d).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    server = http.server.ThreadingHTTPServer((adresse, port), Anfrage)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Ausgaenge:
    """Ein Zählerausgang je geführter DTU dieses Kommunikators; `abgleichen` nach jeder Runde öffnet neue und schließt entfallene."""

    def __init__(self, daten, adresse="0.0.0.0"):
        self.daten, self.adresse, self.server, self.geraete = daten, adresse, {}, []

    def _anteil(self, ip):
        """Nach der Leistung der freigegebenen Wechselrichter, damit mehrere DTUs nicht dieselbe Abweichung doppelt wegregeln."""
        gefuehrt = netzleistung.fuehrung(self.daten)
        w = {}
        for g in self.geraete:
            x = str(g.get("ip", "")).split(":")[0]
            if x in gefuehrt and g.get("regelbar"):
                w[x] = w.get(x, 0.0) + float(g.get("nennleistung_w") or 0)
        summe = sum(w.values())
        return w.get(ip, 0.0) / summe if summe else 1.0

    def abgleichen(self, geraete):
        self.geraete = list(geraete)
        vorhanden = {str(g.get("ip", "")).split(":")[0] for g in self.geraete}
        soll = {ip: netzleistung.adresse(f["nummer"]) for ip, f in netzleistung.fuehrung(self.daten).items() if ip in vorhanden and f.get("nummer")}
        for ip in list(self.server):
            if soll.get(ip) != self.server[ip][0]:
                self._schliessen(ip)
        for ip, (port, pfad) in soll.items():
            if ip in self.server:
                continue
            try:
                s = starten(self.daten, lambda ip=ip: {ip}, pfad, port, anteil=lambda ip=ip: self._anteil(ip), adresse=self.adresse)
            except OSError as e:                                # Port belegt: weiter abfragen, nächste Runde neu; die Überwachung meldet den fehlenden Abruf
                print("Zählerausgang %d nicht gestartet: %s" % (port, e), flush=True)
                continue
            self.server[ip] = ((port, pfad), s)
            print("Zählerausgang %s auf Port %d geöffnet" % (pfad, port), flush=True)

    def _schliessen(self, ip):
        s = self.server.pop(ip)[1]
        s.shutdown()
        s.server_close()

    def schliessen(self):
        for ip in list(self.server):
            self._schliessen(ip)
