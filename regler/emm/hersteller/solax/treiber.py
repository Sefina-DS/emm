"""Echte RS485-Treiber für Hybrid, PRO und MIC (schreibend, nur mit festen Telegrammen aus `rs485.py`).

Wichtig:
  * Es darf nur ein Master pro RS485-Schnittstelle geben. Der DataHub-Port des Geräts muss deaktiviert sein, der Abfrager `emm-poller@hybrid`
    und die Mitschnitt-Dienste dieser Schnittstelle müssen gestoppt sein, solange dieser Treiber läuft.
  * Der Treiber ändert die RS485-Betriebsart („Modbus 485“ oder „Hub/Smart Ctrl“) NICHT. Sie wird von Hand (Display) oder später per Test T4 umgestellt.
    `rolle_setzen` steuert nur die Fernsteuerung (Vorgaben halten oder freigeben).
  * Hauptregler: es wird nichts gesendet, außer einmal „aus“ beim Übergang (der Hauptregler regelt allein).
  * Folger halten ihre Vorgabe: PRO und Hybrid brauchen eine Auffrischung alle 2,5 s (Rückfall nach 5 bis 15 s), der MIC behält die letzte Begrenzung.
    `halten_schritt` wird dafür regelmäßig aufgerufen (Hilfsfaden `start_halten` oder der Regeltakt).
  * Standard als Folger: PRO frei (keine Fernsteuerung), MIC 100 %, Hybrid 0 W am AC-Anschluss (sonst würde er per CT mitregeln).
  * `herunterfahren` (Notzustand): PRO 0 W, MIC 0 %, Hybrid 0 W am AC-Anschluss.
"""
import threading
import time

from emm.hersteller.solax import telegramme
from emm.transport import rs485 as transport_rs485
from emm.kern import schreiblimit
from emm.kern.geraete import Geraet, Messung, Rolle

TAKT = 2.5
FEHLER_SERIE_MAX = 3


def _s16(x):
    return x - 65536 if x >= 32768 else x


def _s32(lo, hi):
    v = hi * 65536 + lo
    return v - (1 << 32) if v >= 1 << 31 else v


class Rs485Geraet(Geraet):
    LIMIT_GERAET = None                  # Name der Schreiblimit-Datei (hybrid, pro, mic)
    LIMIT_REGISTER = None                # Register, in das die Regeltelegramme schreiben

    def __init__(self, konfig, bus, adresse=1, limit_daten=None):
        super().__init__(konfig)
        self.bus = bus
        self.adresse = adresse
        self.limit_daten = limit_daten   # Datenordner mit konfig/schreiblimit_*.json; None = keine Prüfung (nur Tests)
        self.rolle = None
        self.ziel = None                 # aktuell gehaltene Vorgabe (Wert), None = keine Fernsteuerung
        self.fehlserie = 0
        self.letzter_fehler = ""
        self._faden = None
        self._stopp = threading.Event()

    # ---- gerätespezifisch ----
    def _frame(self, wert):
        raise NotImplementedError

    def _frame_frei(self):
        raise NotImplementedError

    def _standard_folger(self):
        raise NotImplementedError

    def _wert_herunter(self):
        raise NotImplementedError

    # ---- Senden mit einer Wiederholung bei fehlender Antwort ----
    @property
    def kommunikation_ok(self):
        return self.fehlserie < FEHLER_SERIE_MAX

    def _senden(self, rahmen):
        if self.limit_daten is not None:
            try:
                schreiblimit.erlaube(self.limit_daten, self.LIMIT_GERAET, self.LIMIT_REGISTER, quelle="treiber:" + self.name)
            except schreiblimit.SchreibLimitFehler as e:
                self.letzter_fehler = str(e)
                self.fehlserie += 1
                return False
        for versuch in (1, 2):
            try:
                self.bus.schreiben(self.adresse, rahmen)
                self.fehlserie = 0
                return True
            except transport_rs485.BusFehler as e:
                self.letzter_fehler = str(e)
                if e.ausnahme or versuch == 2:          # bei einer Ausnahme des Geräts keine Wiederholung
                    break
                time.sleep(0.3)
        self.fehlserie += 1
        return False

    def _frei_senden(self, anzahl=1):
        for i in range(anzahl):
            self._senden(self._frame_frei())
            if i + 1 < anzahl:
                time.sleep(0.3)

    # ---- Schnittstelle des Reglers ----
    def rolle_setzen(self, rolle, jetzt):
        if rolle == Rolle.HAUPT:
            if not self.konfig.kann_hauptregler:
                raise ValueError("%s darf nicht Hauptregler sein" % self.name)
            self.ziel = None
            self.rolle = Rolle.HAUPT
            self._frei_senden(2)
        else:
            self.rolle = Rolle.FOLGER
            wert = self._standard_folger()
            if wert is None:
                self.ziel = None
                self._frei_senden(1)
            else:
                self.ziel = wert
                self._senden(self._frame(wert))

    def vorgabe_setzen(self, wert, jetzt):
        if self.rolle != Rolle.FOLGER:
            raise RuntimeError("Vorgabe an %s, der kein Folger ist" % self.name)
        rahmen = self._frame(wert)                      # prüft den Wertebereich, bevor etwas gesetzt wird
        self.ziel = wert
        self._senden(rahmen)

    def herunterfahren(self, jetzt):
        if self.rolle == Rolle.HAUPT:
            raise RuntimeError("herunterfahren am Hauptregler %s" % self.name)
        self.rolle = Rolle.FOLGER
        self.ziel = self._wert_herunter()
        self._senden(self._frame(self.ziel))

    def freigeben(self, jetzt):
        if self.rolle == Rolle.HAUPT:
            raise RuntimeError("freigeben am Hauptregler %s" % self.name)
        self.ziel = None
        self._frei_senden(3)

    def halten_schritt(self, jetzt):
        """Erneuert die gehaltene Vorgabe (alle 2,5 s aufrufen)."""
        if self.ziel is not None and self.rolle == Rolle.FOLGER:
            self._senden(self._frame(self.ziel))

    def start_halten(self):
        def lauf():
            while not self._stopp.wait(TAKT):
                self.halten_schritt(time.time())
        self._stopp.clear()
        self._faden = threading.Thread(target=lauf, daemon=True)
        self._faden.start()

    def stoppen(self):
        """Beim Beenden des Programms: Vorgaben freigeben (der MIC bleibt sonst begrenzt)."""
        self._stopp.set()
        if self._faden:
            self._faden.join(timeout=TAKT + 1)
        self.ziel = None
        self._frei_senden(3)


class HybridRs485(Rs485Geraet):
    LIMIT_GERAET, LIMIT_REGISTER = "hybrid", 0x007C

    def _frame(self, wert):
        return telegramme.hybrid_telegramm(self.adresse, int(wert))

    def _frame_frei(self):
        return telegramme.hybrid_telegramm(self.adresse, 0, an=False)

    def _standard_folger(self):
        return 0                                         # AC-Anschluss auf 0 W, damit er nicht per CT mitregelt

    def _wert_herunter(self):
        return 0

    def messen(self, jetzt):
        return _messen_wechselrichter(self, jetzt)


class ProRs485(Rs485Geraet):
    LIMIT_GERAET, LIMIT_REGISTER = "pro", 0x007C

    def _frame(self, wert):
        return telegramme.pro_telegramm(self.adresse, int(wert))

    def _frame_frei(self):
        return telegramme.pro_telegramm(self.adresse, 0, an=False)

    def _standard_folger(self):
        return None                                      # frei, keine Fernsteuerung nötig

    def _wert_herunter(self):
        return 0

    def messen(self, jetzt):
        return _messen_wechselrichter(self, jetzt)


class MicRs485(Rs485Geraet):
    LIMIT_GERAET, LIMIT_REGISTER = "mic", 0x1800

    def _frame(self, wert):
        return telegramme.mic_telegramm(self.adresse, wert)

    def _frame_frei(self):
        return telegramme.mic_telegramm(self.adresse, 100)

    def _standard_folger(self):
        return None                                      # 100 %

    def _wert_herunter(self):
        return 0

    def messen(self, jetzt):
        try:
            ac = self.bus.lesen(self.adresse, 4, 0x040E, 1)[0]
        except transport_rs485.BusFehler:
            return Messung(zeit=jetzt, erreichbar=False)
        return Messung(zeit=jetzt, erreichbar=True, runmode=2, ac_w=float(ac), nennleistung_w=float(self.konfig.nennleistung_w))


def _messen_wechselrichter(g, jetzt):
    """Fähigkeiten und Messwerte eines Hybrid oder PRO über RS485 (nur Lesen, FC3/FC4)."""
    a, b = g.adresse, g.bus
    try:
        b0 = b.lesen(a, 4, 0x0000, 12)       # AC 0x0002, RunMode 0x0009, PV 0x000A/0x000B
        b1 = b.lesen(a, 4, 0x0014, 9)        # Batterie 0x0014 bis 0x0016, BMS 0x0017, SOC 0x001C
        fehler = any(b.lesen(a, 4, 0x0040, 6))
        spannungen = b.lesen(a, 4, 0x00C9, 4)
        netz1 = b.lesen(a, 4, 0x0082, 6)
    except transport_rs485.BusFehler:
        return Messung(zeit=jetzt, erreichbar=False)
    nenn = getattr(g, "_nennleistung", None)             # ändert sich nicht: nur einmal lesen
    if nenn is None:
        try:
            nenn = g._nennleistung = float(b.lesen(a, 3, 0x00BA, 1)[0])
        except transport_rs485.BusFehler:
            nenn = None
    akku = b1[3] == 1 and b1[0] > 0 and b1[8] > 0
    netz = any(v > 0 for v in spannungen)
    netz_w = float(sum(_s32(netz1[i], netz1[i + 1]) for i in (0, 2, 4))) if netz else None
    return Messung(zeit=jetzt, erreichbar=True, runmode=b0[9], fehler=fehler, akku_vorhanden=akku, soc=float(b1[8]),
                   bat_w=float(_s16(b1[2])), netzmessung_vorhanden=netz, netz_w=netz_w, ac_w=float(_s16(b0[2])),
                   pv_w=float(b0[10] + b0[11]), nennleistung_w=nenn)


def erzeuge(cfg, busse=None, limit_daten=None, modus="auto", komm_ordner=None, komm_basis=None):
    """Baut die drei Treiber aus der Konfiguration. `busse` erlaubt, fertige Busse (z. B. für Tests) mitzugeben.
    `limit_daten`: Datenordner für die Schreiblimit-Dateien; die Dateien werden hier geprüft (fehlerhaft = Abbruch), bei Bedarf angelegt.
    `modus`: "auto" (Vorgabe): bedient ein Kommunikator das Gerät mit freigegebenem Schreiben (`/etc/emm/kommunikator/*.toml`, `schreiben = true`), geht alles über
    Aufträge (`auftragsregler`), sonst öffnet das Gerät die Schnittstelle selbst; "auftrag": immer über den Kommunikator, ohne Kommunikator ein Fehler (nie eine zweite
    Schnittstelle neben dem Dienst); "direkt": immer die eigene Schnittstelle (nur wenn kein Dienst die Leitung hat). Mitgegebene `busse` gehen immer vor."""
    if modus not in ("auto", "auftrag", "direkt"):
        raise ValueError("modus muss auto, auftrag oder direkt sein")
    from emm.hersteller.solax import auftragsregler
    klassen = {"hybrid": HybridRs485, "pro": ProRs485, "mic": MicRs485}
    geraete = {}
    if limit_daten is not None:
        for g in cfg.geraete:
            schreiblimit.lade(limit_daten, klassen[g.art].LIMIT_GERAET)
    for g in cfg.geraete:
        bus = (busse or {}).get(g.name)
        lauf = None
        if bus is None and modus != "direkt":
            lauf = auftragsregler.kommunikator_fuer(g.name, komm_ordner or auftragsregler.KOMM_ORDNER, komm_basis or auftragsregler.LAUF_BASIS)
            if lauf is None and modus == "auftrag":
                raise ValueError("Kein Kommunikator mit Schreibfreigabe für %s (modus=auftrag)" % g.name)
        if lauf is not None:
            geraete[g.name] = auftragsregler.geraet_fuer(g, lauf, auftragsregler.ttl_fuer(g.name, komm_ordner or auftragsregler.KOMM_ORDNER))
            continue
        bus = bus or transport_rs485.Bus(g.port, g.baud)
        geraete[g.name] = klassen[g.art](g, bus, limit_daten=limit_daten)
    return geraete
