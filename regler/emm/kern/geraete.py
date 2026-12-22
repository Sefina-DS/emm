"""Gemeinsame Typen: Messung, Rolle, Aktion und die Basisklasse der Gerätetreiber.

Die echten Treiber (RS485) kommen später und verwenden die geprüften Telegramme aus `werkzeuge/poller/`. Hier gibt es nur die Schnittstelle,
einen lesenden Treiber über die Dongles (`dongle.py`) und eine Simulation (`sim.py`).
"""
import enum
from dataclasses import dataclass


class Rolle(enum.Enum):
    HAUPT = "hauptregler"   # regelt das Netz selbst (Modbus 485, Self-Use), wird vom Pi nicht übersteuert
    FOLGER = "folger"       # hält Vorgaben des Pi (Hub/Smart Ctrl, fährt bei Verbindungsverlust herunter)


@dataclass
class Messung:
    zeit: float
    erreichbar: bool = True
    runmode: int = 2                  # 2 Normal, 20 Fernsteuerung (NormalMode R), 3 Störung
    fehler: bool = False              # Fehlerregister 0x0040 bis 0x0045 ungleich 0
    akku_vorhanden: bool = False      # BMS verbunden, Batteriespannung > 0, SOC > 0
    soc: float = 0.0
    bat_w: float = 0.0                # Laden positiv
    netzmessung_vorhanden: bool = False   # CT oder Zähler liefert Werte
    netz_w: float | None = None       # Einspeisung positiv (in der Wiedergabe vom Zähler)
    netz_ct_w: float | None = None    # Hybrid-CT, nur zur Gegenprobe gegen den Zähler
    ac_w: float = 0.0
    pv_w: float = 0.0
    nennleistung_w: float | None = None   # gelesen, zur Gegenprobe der Konfiguration
    akku_v: float | None = None           # Akkuspannung in V (nur Hybrid über RS485: 0x0014; nachts bei Tiefentladegrenze 0)
    akku_a: float | None = None           # Akkustrom in A, Laden positiv (0x0015)
    akku_temp_c: float | None = None      # Akkutemperatur in °C (0x0018, Wert plausibel: 15 bis 22 °C am 16.12., steigt beim Laden)
    bms_ok: bool | None = None            # BMS-Zustand (0x0017) = 1: verbunden

    def gesund(self):
        return self.erreichbar and not self.fehler and self.runmode in (2, 20)


@dataclass
class Aktion:
    art: str            # "rolle" | "vorgabe" | "herunter" | "freigeben" | "meldung"
    geraet: str | None
    wert: object = None
    grund: str = ""


class Geraet:
    """Basisklasse eines Gerätetreibers. Alle Methoden, die senden, werden nur nach Prüfung durch den Wächter aufgerufen."""

    def __init__(self, konfig):
        self.konfig = konfig
        self.name = konfig.name

    def messen(self, jetzt):
        raise NotImplementedError

    def rolle_setzen(self, rolle, jetzt):
        raise NotImplementedError

    def vorgabe_setzen(self, watt, jetzt):
        raise NotImplementedError

    def herunterfahren(self, jetzt):
        """Folger-Zustand „herunter“: Erzeugung auf 0 (PRO 0 W, MIC 0 %, Hybrid 0 W am AC-Anschluss)."""
        raise NotImplementedError

    def freigeben(self, jetzt):
        raise NotImplementedError
