"""Konfiguration des Reglers (Vorgaben für die Referenzanlage, überschreibbar per TOML-Datei).

Alle Zeiten in Sekunden, alle Leistungen in Watt. Keine Geheimnisse in dieser Datei oder in der Konfiguration ablegen.
"""
import dataclasses
import tomllib
from dataclasses import dataclass


@dataclass(frozen=True)
class GeraetKonfig:
    name: str
    art: str                       # "hybrid" | "pro" | "mic"
    nennleistung_w: int
    kann_hauptregler: bool         # Hybrid und PRO ja, MIC nie
    rueckfall_s: float | None = None   # Zeit bis zum Rückfall ohne neue Vorgabe (MIC: None = bleibt begrenzt; in TOML einfach weglassen)
    min_vorgabe_w: int = 0         # erlaubter Bereich für Vorgaben an dieses Gerät als Folger (W am AC-Anschluss, siehe Treiber)
    max_vorgabe_w: int = 0
    host: str = ""                 # Dongle (nur Lesen, zum Probieren)
    port: str = ""                 # RS485-Schnittstelle des Pi
    baud: int = 19200              # Hybrid und PRO 19200, MIC 9600 (je 8N1)
    prozent: bool = False          # Vorgaben als Folger sind Prozent der Nennleistung statt Watt
    totzeit_s: float = 0.0         # braucht länger als `regel_totzeit_s`, bis eine Vorgabe wirkt


def kann_auswahl_fuehren(g):
    """Ob mit diesem Gerät allein geregelt werden darf: führen braucht einen Akku, und den hat nur der Hybrid. Ohne so eines wartet der Regler; sonst fände er
    keinen Führer, ginge in den Notzustand und führe alle ausgewählten Geräte herunter."""
    return g.kann_hauptregler and g.art == "hybrid"


@dataclass(frozen=True)
class ReglerKonfig:
    haupt_regler: str = "auto"         # "auto" oder der Name eines Geräts
    start_stabilitaet_s: int = 60      # Beobachtung nach dem Programmstart, bevor Rollen vergeben werden
    stabilitaet_s: int = 600           # so lange muss ein Gerät die Anforderungen erfüllen, bevor es Hauptregler werden darf
    pruefzeit_s: int = 60              # Prüfzeit nach einem Wechsel, bei Schwingen geht es zurück
    ausfall_wartezeit_s: int = 30      # so lange muss der Hauptregler dauerhaft ausfallen, bevor ein Ersatz gewählt wird
    wechsel_bestaetigen: bool = True   # Aufstieg eines größeren Geräts nur nach Bestätigung
    sperre_nach_rueckfall_s: int = 3600
    schwing_vorzeichenwechsel: int = 3
    schwing_fenster_s: int = 60
    schwing_min_w: int = 200
    einspeise_grenze_w: int = 20000    # harte Grenze am Netzanschluss (Annahme Referenzanlage: etwas über 20 kW, einstellbar)
    einspeise_puffer_w: int = 1000     # Sollwert = Grenze minus Puffer
    regel_fenster_w: int = 500         # Folger werden erst wieder freigegeben, wenn die Einspeisung so weit unter dem Sollwert liegt
    regel_rampe_w: int = 1000          # größte Freigabe je Regelschritt
    regel_totzeit_s: float = 10.0      # nach einem Eingriff so lange abwarten (Geräte brauchen 5 bis 9 s)
    entladegrenze_soc: int = 25        # Akku-Entladegrenze, setzt später der Hybrid selbst (Register noch offen), Hysterese bis ...
    entlade_freigabe_soc: int = 27
    geraete: tuple = ()

    def geraet(self, name):
        for g in self.geraete:
            if g.name == name:
                return g
        raise KeyError(name)


KONFIG_PFAD_STANDARD = "/etc/emm/konfig.toml"      # eigene Werte der Anlage (Geräteadressen, Schnittstellen); nie im Code oder im Repository ablegen
ENV_KONFIG = "EMM_KONFIG"


def vorgabe():
    """Eingebaute Vorgabe: neutrale Beispielwerte (Dokumentationsadressen), Aufbau der Referenzanlage (Stand 2026-11-29)."""
    return ReglerKonfig(geraete=(
        GeraetKonfig("hybrid", "hybrid", 8000, True, 15, -2000, 2000, host="192.0.2.212", port="/dev/ttyUSB1"),
        GeraetKonfig("pro", "pro", 15000, True, 5, -5000, 30, host="192.0.2.213", port="/dev/ttyUSB3"),
        GeraetKonfig("mic", "mic", 5000, False, None, 0, 100, host="192.0.2.214", port="/dev/ttyUSB2", baud=9600),
    ))


def konfig_pfad():
    """Pfad der Konfigurationsdatei oder None. Reihenfolge: Umgebungsvariable `EMM_KONFIG` (gesetzt, aber leer = ausdrücklich keine Datei), dann
    `/etc/emm/konfig.toml`, wenn sie existiert."""
    import os
    p = os.environ.get(ENV_KONFIG)
    if p is not None:
        return p or None
    return KONFIG_PFAD_STANDARD if os.path.isfile(KONFIG_PFAD_STANDARD) else None


def standard_konfig():
    """Die gültige Konfiguration: die Datei aus `konfig_pfad()` über der Vorgabe. Ist ein Pfad ausdrücklich genannt (`EMM_KONFIG`, `--konfig`), aber
    nicht lesbar, gibt es einen Fehler statt stiller Vorgaben (sonst liefen Geräte mit falschen Adressen)."""
    p = konfig_pfad()
    return vorgabe() if p is None else laden(p)


def laden(pfad):
    """Lädt eine TOML-Datei: Abschnitt [regler] und beliebig viele [[geraet]]. Fehlende Werte kommen aus der Vorgabe."""
    with open(pfad, "rb") as f:
        d = tomllib.load(f)
    basis = vorgabe()
    felder = {f.name for f in dataclasses.fields(ReglerKonfig)} - {"geraete"}
    regler = {k: v for k, v in d.get("regler", {}).items() if k in felder}
    geraete = basis.geraete
    if "geraet" in d:
        gf = {f.name for f in dataclasses.fields(GeraetKonfig)}
        geraete = tuple(GeraetKonfig(**{k: v for k, v in g.items() if k in gf}) for g in d["geraet"])
    return dataclasses.replace(basis, geraete=geraete, **regler)
