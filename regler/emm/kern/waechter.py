"""Wächter: prüft jede Aktionsfolge, bevor sie ausgeführt wird. Ein Verstoß ist ein Programmfehler, dann wird nichts gesendet.

Geprüft wird (Entwurf Abschnitt 7 und 10.5):
  * zu keinem Zeitpunkt der Aktionsfolge zwei Hauptregler
  * nur Geräte mit Fähigkeit „kann_hauptregler“ dürfen Hauptregler werden
  * Vorgaben nur an Folger und nur im erlaubten Bereich des Geräts
  * „herunter“ und „freigeben“ nie an den Hauptregler (er wird nicht übersteuert)
Später ergänzen: Stellratenbegrenzung, Wiederholrate, Plausibilität der Messwerte.
"""
from emm.kern.geraete import Rolle


class WaechterFehler(Exception):
    pass


def rollen_nach(aktionen, rollen_ist):
    r = dict(rollen_ist)
    for a in aktionen:
        if a.art == "rolle":
            r[a.geraet] = a.wert
    return r


def pruefe(aktionen, cfg, rollen_ist):
    """Gibt eine Liste der Verstöße zurück (leer = in Ordnung)."""
    v = []
    r = dict(rollen_ist)
    for a in aktionen:
        if a.art == "rolle":
            g = cfg.geraet(a.geraet)
            if a.wert == Rolle.HAUPT and not g.kann_hauptregler:
                v.append("%s darf nicht Hauptregler sein" % a.geraet)
            r[a.geraet] = a.wert
            if sum(1 for x in r.values() if x == Rolle.HAUPT) > 1:
                v.append("zwei Hauptregler nach der Aktion für %s" % a.geraet)
        elif a.art == "vorgabe":
            g = cfg.geraet(a.geraet)
            if r.get(a.geraet) != Rolle.FOLGER:
                v.append("Vorgabe an %s, der kein Folger ist" % a.geraet)
            if not (g.min_vorgabe_w <= a.wert <= g.max_vorgabe_w):
                v.append("Vorgabe %r an %s außerhalb %d..%d" % (a.wert, a.geraet, g.min_vorgabe_w, g.max_vorgabe_w))
        elif a.art in ("herunter", "freigeben"):
            if r.get(a.geraet) == Rolle.HAUPT:
                v.append("%s an den Hauptregler %s" % (a.art, a.geraet))
    return v
