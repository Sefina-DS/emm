"""Regler: verbindet Treiber, Rollenmanager und Wächter. Ein Aufruf von `takt` ist ein Regeltakt."""
from emm.kern import waechter
from emm.kern.geraete import Messung, Rolle
from emm.kern.regelung import FolgerRegelung
from emm.kern.rollen import RollenManager, Zustand


class Regler:
    def __init__(self, cfg, geraete, melder=print):
        self.cfg = cfg
        self.geraete = geraete                  # dict name -> Geraet
        self.manager = RollenManager(cfg)
        self.rollen = {g.name: None for g in cfg.geraete}
        self.melder = melder
        self.letzte_messungen = {}
        self.regelung = FolgerRegelung(cfg)

    def messen(self, jetzt):
        mess = {}
        for n, g in self.geraete.items():
            try:
                mess[n] = g.messen(jetzt)
            except Exception:                   # Treiberfehler = Gerät nicht erreichbar
                mess[n] = Messung(zeit=jetzt, erreichbar=False)
        self.letzte_messungen = mess
        return mess

    def takt(self, jetzt):
        mess = self.messen(jetzt)
        akt = self.manager.schritt(jetzt, mess)
        verstoesse = waechter.pruefe(akt, self.cfg, self.rollen)
        if verstoesse:
            raise waechter.WaechterFehler("; ".join(verstoesse))   # nichts wird ausgeführt
        self.anwenden(akt, jetzt)
        if self.manager.zustand != Zustand.NORMAL or any(a.art in ("rolle", "herunter") for a in akt):
            self.regelung.zuruecksetzen(jetzt)                      # nach Rollenwechsel oder im Notzustand beginnt die Regelung neu (Folger frei)
        else:
            akt2 = self.regelung.schritt(jetzt, mess, self.manager.haupt, self.rollen)
            verstoesse = waechter.pruefe(akt2, self.cfg, self.rollen)
            if verstoesse:
                raise waechter.WaechterFehler("; ".join(verstoesse))
            self.anwenden(akt2, jetzt)
            akt = akt + akt2
        return akt

    def anwenden(self, akt, jetzt):
        for a in akt:
            if a.art == "meldung":
                self.melder(a.wert)
            elif a.art == "rolle":
                self.geraete[a.geraet].rolle_setzen(a.wert, jetzt)
                self.rollen[a.geraet] = a.wert
            elif a.art == "herunter":
                self.geraete[a.geraet].herunterfahren(jetzt)
            elif a.art == "freigeben":
                self.geraete[a.geraet].freigeben(jetzt)
            elif a.art == "vorgabe":
                self.geraete[a.geraet].vorgabe_setzen(a.wert, jetzt)
