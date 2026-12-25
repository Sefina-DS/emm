"""Regelung der Folger: hält die Einspeisung am Netzanschluss unter der harten Grenze (Entwurf 10.x).

Grundsatz (Nutzer, 2026-11-29): Eigenverbrauch zuerst. Der Hauptregler (Hybrid mit Akku und CT) regelt das Netz auf 0 und kennt seine
Akkugrenzen selbst, wir lassen ihn machen. Die Folger (PRO, MIC) laufen frei, solange die Einspeisung unter Grenze minus Puffer bleibt.
Wird sie überschritten, werden PRO und MIC gleichzeitig und im Verhältnis ihrer Nennleistung zurückgenommen; es gibt EINEN Regler für die
Summe der Folger (nicht je Gerät einen), sonst regeln sich die Folger gegeneinander. Rückgabe an die Folger erst, wenn die Einspeisung
deutlich unter dem Sollwert liegt (Fenster), in Rampen und nach der Totzeit der Geräte.

Einschränkung: PRO ist nur im geprüften Bereich 0 bis 5000 W begrenzbar. Liegt die gewünschte Grenze darüber, bleibt PRO frei und der MIC
nimmt die Rücknahme auf. Eine Erweiterung des PRO-Bereichs braucht einen eigenen Test mit Go.
Hybrid als Folger (PRO ist Hauptregler) wird hier nicht geführt (Treiber hält 0 W am AC-Anschluss).
"""
from emm.kern.geraete import Aktion, Rolle

PRO_MAX_BEGRENZUNG_W = 5000


class FolgerRegelung:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cap = {}                    # Gerät -> Obergrenze in W, nicht vorhanden = frei
        self.letzte = -1e9

    def zuruecksetzen(self, jetzt=None):
        self.cap.clear()
        if jetzt is not None:
            self.letzte = jetzt

    def _ausdrueckbar(self, g, ziel_w):
        return g.art == "mic" or g.prozent or ziel_w <= PRO_MAX_BEGRENZUNG_W

    def schritt(self, jetzt, mess, haupt, rollen):
        c = self.cfg
        mh = mess.get(haupt)
        if mh is None or not mh.erreichbar or mh.netz_w is None:
            return []
        folger = [g for g in c.geraete if (g.art in ("pro", "mic") or g.prozent) and rollen.get(g.name) == Rolle.FOLGER
                  and mess.get(g.name) is not None and mess[g.name].erreichbar]
        if not folger or jetzt - self.letzte < max([c.regel_totzeit_s] + [g.totzeit_s for g in folger if g.name in self.cap]):
            return []
        e = mh.netz_w - (c.einspeise_grenze_w - c.einspeise_puffer_w)
        alt = dict(self.cap)
        if e > 100:                                      # Totband gegen ständige Kleinstkorrekturen
            self._reduzieren(folger, mess, e)
        elif e < -c.regel_fenster_w and self.cap:
            self._freigeben(folger, min(-e - c.regel_fenster_w, c.regel_rampe_w))
        akt = []
        for g in folger:
            if self.cap.get(g.name) == alt.get(g.name):
                continue
            neu = self.cap.get(g.name)
            if neu is None:
                akt.append(Aktion("freigeben", g.name, None, "Einspeisung unter dem Sollwert"))
            elif g.art == "pro":
                akt.append(Aktion("vorgabe", g.name, -int(round(neu)), "Einspeisegrenze"))
            else:
                akt.append(Aktion("vorgabe", g.name, round(max(0.0, min(100.0, neu / g.nennleistung_w * 100.0)), 1), "Einspeisegrenze"))
        if akt:
            self.letzte = jetzt
        return akt

    def _reduzieren(self, folger, mess, e):
        ist = {g.name: max(0.0, mess[g.name].ac_w) for g in folger}
        gesamt = sum(g.nennleistung_w for g in folger)
        anteil = {g.name: e * g.nennleistung_w / gesamt for g in folger}
        ziel = {g.name: max(0.0, ist[g.name] - anteil[g.name]) for g in folger}
        fest = [g for g in folger if not self._ausdrueckbar(g, ziel[g.name])]
        if fest:                                         # PRO nicht begrenzbar: Rest geht an die übrigen
            frei = [g for g in folger if g not in fest]
            if not frei:
                return
            rest = e
            gesamt2 = sum(g.nennleistung_w for g in frei)
            for g in frei:
                ziel[g.name] = max(0.0, ist[g.name] - rest * g.nennleistung_w / gesamt2)
            for g in fest:
                ziel[g.name] = None
        for g in folger:
            z = ziel[g.name]
            if z is None:
                continue
            bisher = self.cap.get(g.name)
            self.cap[g.name] = z if bisher is None else min(bisher, z)

    def _freigeben(self, folger, plus):
        begrenzt = [g for g in folger if g.name in self.cap]
        if not begrenzt:
            return
        gesamt = sum(g.nennleistung_w for g in begrenzt)
        for g in begrenzt:
            neu = self.cap[g.name] + plus * g.nennleistung_w / gesamt
            if neu >= g.nennleistung_w or not self._ausdrueckbar(g, neu):
                del self.cap[g.name]
            else:
                self.cap[g.name] = neu
