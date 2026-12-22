"""Simulation: Geräte mit einstellbaren Fähigkeiten und ein Zeitablauf für die Tests. Es wird nichts gesendet."""
import copy

from emm.kern.geraete import Geraet, Messung, Rolle


class SimGeraet(Geraet):
    def __init__(self, konfig, akku=False, netz=False, soc=0.0):
        super().__init__(konfig)
        self.m = Messung(zeit=0.0, akku_vorhanden=akku, soc=soc if akku else 0.0, netzmessung_vorhanden=netz,
                         netz_w=0.0 if netz else None, nennleistung_w=konfig.nennleistung_w)
        self.erreichbar = True
        self.rolle = None
        self.heruntergefahren = False
        self.vorgabe = None
        self.log = []

    def messen(self, jetzt):
        if not self.erreichbar:
            raise OSError("nicht erreichbar")
        m = copy.copy(self.m)
        m.zeit = jetzt
        return m

    def rolle_setzen(self, rolle, jetzt):
        self.rolle = rolle
        self.heruntergefahren = False
        self.vorgabe = None
        self.log.append((jetzt, "rolle", rolle))

    def vorgabe_setzen(self, watt, jetzt):
        self.vorgabe = watt
        self.log.append((jetzt, "vorgabe", watt))

    def herunterfahren(self, jetzt):
        self.heruntergefahren = True
        self.log.append((jetzt, "herunter", None))

    def freigeben(self, jetzt):
        self.heruntergefahren = False
        self.vorgabe = None
        self.log.append((jetzt, "freigeben", None))


def referenzanlage(cfg, hybrid_akku=True, hybrid_netz=True, pro_akku=False, pro_netz=False):
    """Geräte wie an der Referenzanlage (Hybrid mit Akku und CT, PRO ohne beides, MIC), Fähigkeiten einstellbar."""
    return {
        "hybrid": SimGeraet(cfg.geraet("hybrid"), akku=hybrid_akku, netz=hybrid_netz, soc=87.0),
        "pro": SimGeraet(cfg.geraet("pro"), akku=pro_akku, netz=pro_netz, soc=60.0),
        "mic": SimGeraet(cfg.geraet("mic")),
    }


def lauf(regler, von, bis, dt=10.0, vor=None):
    """Lässt den Regler von `von` bis `bis` im Takt `dt` laufen. `vor(jetzt)` darf die Simulation vor jedem Takt verändern.
    Gibt die Liste aller Aktionen zurück (jeweils mit Zeit)."""
    ergebnis = []
    t = von
    while t <= bis:
        if vor:
            vor(t)
        for a in regler.takt(t):
            ergebnis.append((t, a))
        t += dt
    return ergebnis


class Anlage:
    """Einfaches Anlagenmodell für Tests der Folger-Regelung (Totzeit und Trägheit der Geräte, Hybrid fängt Überschuss mit dem Akku auf).

    Einspeisung = PRO + MIC + Hybrid-PV - Last - Akkuladung des Hybrid (Hybrid regelt das Netz auf 0, solange Akku Platz hat).
    Die Folger folgen ihrer Begrenzung mit `verzoegerung_s` Totzeit und `tau_s` Trägheit."""

    def __init__(self, geraete, pv_pro=0.0, pv_mic=0.0, last=0.0, hybrid_aufnahme_w=0.0, verzoegerung_s=7.0, tau_s=3.0, dt=1.0):
        self.g = geraete
        self.pv = {"pro": pv_pro, "mic": pv_mic}
        self.last = last
        self.aufnahme = hybrid_aufnahme_w          # was der Hybrid (Akku) noch aufnehmen kann
        self.vz, self.tau, self.dt = verzoegerung_s, tau_s, dt
        self.aus = {"pro": 0.0, "mic": 0.0}
        self.warte = {"pro": [], "mic": []}
        self.t = 0.0
        self.einspeisung = 0.0
        self.max_einspeisung = 0.0

    def _grenze(self, name):
        g = self.g[name]
        if g.heruntergefahren:
            return 0.0
        v = g.vorgabe
        nenn = float(g.konfig.nennleistung_w)
        if v is None:
            return nenn
        return -float(v) if name == "pro" else nenn * float(v) / 100.0

    def schritt(self):
        self.t += self.dt
        for n in ("pro", "mic"):
            self.warte[n].append((self.t + self.vz, self._grenze(n)))
            wirksam = None
            while self.warte[n] and self.warte[n][0][0] <= self.t:
                wirksam = self.warte[n].pop(0)[1]
            if wirksam is not None:
                self._ziel = getattr(self, "_ziel", {})
                self._ziel[n] = wirksam
            ziel = min(self.pv[n], getattr(self, "_ziel", {}).get(n, float(self.g[n].konfig.nennleistung_w)))
            self.aus[n] += (ziel - self.aus[n]) * min(1.0, self.dt / self.tau)
        ueberschuss = self.aus["pro"] + self.aus["mic"] - self.last
        aufgenommen = max(0.0, min(ueberschuss, self.aufnahme))
        self.einspeisung = ueberschuss - aufgenommen
        self.max_einspeisung = max(self.max_einspeisung, self.einspeisung)
        for n in ("pro", "mic"):
            self.g[n].m.ac_w = self.aus[n]
        self.g["hybrid"].m.netz_w = self.einspeisung
