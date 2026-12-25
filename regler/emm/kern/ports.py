"""Welche Ports sind auf diesem Rechner von außen erreichbar, und wofür? Für die Anzeige unter „Netzwerk“. Gelesen aus `/proc/net` (nur Linux), ohne Sonderrechte.
Was EMM nicht selbst öffnet, wird auch nicht als EMM ausgegeben."""
import json
import os

from emm.kern import netzleistung

EEBUS_PORT, MDNS_PORT, SSH_PORT = 4712, 5353, 22


def _offene(proc="/proc/net"):
    """{(Protokoll, Port)} aller lauschenden Sockets, ohne die nur vom eigenen Rechner erreichbaren."""
    erg = set()
    for name in ("tcp", "tcp6", "udp", "udp6"):
        try:
            with open(os.path.join(proc, name), encoding="ascii") as f:
                zeilen = f.read().splitlines()[1:]
        except OSError:
            continue
        for z in zeilen:
            t = z.split()
            ip, port = t[1].split(":")
            lauscht = t[3] == "0A" if name.startswith("tcp") else int(t[2].split(":")[1], 16) == 0
            eigen = (len(ip) == 8 and ip.endswith("7F")) or ip == "00000000000000000000000001000000"
            if lauscht and not eigen:
                erg.add((name[:3].upper(), int(port, 16)))
    return erg


def liste(daten, gui_port, tunnel_port=None, proc="/proc/net"):
    """[{"protokoll", "port", "wofuer", "offen"}]: was EMM öffnet (auch wenn es gerade zu ist) und was sonst offen ist."""
    try:
        with open(os.path.join(daten, "konfig", "eebus.json"), encoding="utf-8-sig") as f:
            eebus = json.load(f)
    except (OSError, ValueError):
        eebus = {}
    eigene = {("TCP", gui_port): "EMM: diese Weboberfläche", ("TCP", eebus.get("port") or EEBUS_PORT): "EMM: EEBUS (Steuerbox), nur wenn eingeschaltet",
              ("UDP", MDNS_PORT): "Bekanntgabe im Heimnetz (mDNS), braucht EEBUS zum Gefundenwerden"}
    for ip, f in sorted(netzleistung.fuehrung(daten).items(), key=lambda x: x[1].get("nummer") or 0):
        if f.get("nummer"):
            eigene[("TCP", netzleistung.adresse(f["nummer"])[0])] = "EMM: Netzwert für die DTU dtu-%02d, antwortet nur ihr (%s)" % (f["nummer"], ip)
    if tunnel_port:
        eigene[("UDP", tunnel_port)] = "EMM: Fernzugang-Tunnel (verschlüsselt, Zufallsport; EMM baut die Verbindung selbst nach außen auf)"
    offen = _offene(proc)
    erg = [{"protokoll": p, "port": n, "wofuer": w, "offen": (p, n) in offen} for (p, n), w in eigene.items()]
    for p, n in sorted(offen - set(eigene), key=lambda x: (x[1], x[0])):
        w = "Fernwartung (SSH) des Betriebssystems" if (p, n) == ("TCP", SSH_PORT) else "nicht von EMM zugeordnet (Betriebssystem oder anderes Programm)"
        erg.append({"protokoll": p, "port": n, "wofuer": w, "offen": True})
    return sorted(erg, key=lambda x: (x["port"], x["protokoll"]))
