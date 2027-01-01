"""Kommunikator: ein Dienst je Verbindung, mehrere Geräte an derselben Leitung (`PLAN_KOMMUNIKATOR.md`).

Der Dienst besitzt die Schnittstelle allein (ein Master je Leitung) und fragt die Geräte der Verbindung nacheinander ab. Welche Blöcke ein Gerät hat, steht in seinem
Geräteprofil (TOML, nur FC3/FC4); das Modul kennt keinen Hersteller und keine Register. Die Ausgabe ist dieselbe wie beim bisherigen Abfrager (`rs485_poller.py`):
je Gerät eine Datei `<out>/<gerät>_<Tag>.jsonl` mit den Feldern `t`, `ts`, `dev`, `fc`, `addr`, `n` und `regs` oder `fehler`. Auswertung und Oberfläche bleiben unverändert.

Konfiguration (`/etc/emm/kommunikator/<name>.toml`, `<name>` = `<hersteller>-<schnittstelle>-<nr>`):

    transport = "rs485"
    port = "/dev/ttyUSB1"
    baud = 19200
    out = "/mnt/emmdata/data/poll"       # optional
    schreiben = false                    # optional, Vorgabe false: Schreibaufträge dieser Verbindung werden abgelehnt
    daten = "/mnt/emmdata/data"          # optional (Schreiblimit, Protokolle), Vorgabe: Ordner über `out`

    [[geraet]]
    name = "hybrid"                      # Dateiname und Feld "dev"
    adresse = 1
    profil = "solax-x3-hybrid-g4"        # Profil (Name ohne .toml, gesucht über `profilsuche.SUCHE`) oder Pfad
    intervall_s = 10                     # optional, Vorgabe 10
    pause_s = 0.25                       # optional, Pause zwischen zwei Anfragen, mindestens 0,1
    treiber = "solax"                    # optional: Hersteller-Treiber `emm.hersteller.<treiber>.schreibweg` für Schreibaufträge
    art = "hybrid"                       # optional (Vorgabe: name): Geräteart für den Treiber und das Schreiblimit

Auftragsweg (Phase 2): andere Programme legen kleine JSON-Dateien in `<lauf>/auftraege/` und lesen die Antwort aus `<lauf>/antworten/<id>.json`
(`lauf` = `/run/emm/kommunikator/<name>`, flüchtig). Der Dienst arbeitet sie ZWISCHEN zwei Leseblöcken ab, nach Priorität und Eingang, und schreibt alle paar
Sekunden `<lauf>/status.json`. Auftrag: `{"geraet", "art", "parameter", "von", "frist_s"}`, die Kennung ist der Dateiname (`<id>.json`, nur Buchstaben, Ziffern, `_`, `-`).
Anlegen atomar: erst `<id>.tmp` schreiben, dann in `<id>.json` umbenennen. Arten in dieser Phase: `lesen` (ein Block FC3/FC4). Schreibende Arten (`uhr_stellen`,
`einstellung`, `regel`) gehen NUR über `<lauf>/schreiben/` (eigener Ordner, Gruppenrecht), nur wenn die Verbindung `schreiben = true` hat und das Gerät einen `treiber`
hat; sonst gibt es eine Fehlerantwort. Was gesendet wird, bestimmt allein der Treiber des Herstellers (`auftrag(art, parameter, k)`), jeder Vorgang geht durch das
Schreiblimit. Ein Schreibauftrag ohne `frist_s` verfällt nach 30 s (ein liegengebliebener Auftrag darf nicht später ausgeführt werden), höchstens 120 s.

Regelung (Art `regel`): die Vorgabe wird einmal gesendet und dann vom Dienst alle `halten_s` (vom Treiber, SolaX 2,5 s) erneuert, zwischen den Leseblöcken, bis
`ttl_s` (Vorgabe 10 s, höchstens 60 s) ohne neuen Auftrag abgelaufen sind, ein Auftrag `{"frei": true}` kommt oder das Halten dreimal hintereinander scheitert. Beim Ablauf
und beim Beenden des Dienstes wird die Vorgabe freigegeben (der MIC hat keine Zeitüberwachung und bliebe sonst begrenzt).
Geräte ohne eigenen Rückfall (`schreibweg.bleibt_begrenzt(art)`) bekommen vor jeder Begrenzung einen Merker `<daten>/bericht/offene_vorgabe_<gerät>.json`. Er bleibt, bis
eine Freigabe bestätigt ist: Nach Leitungsausfall, Absturz oder Stromausfall gibt der Dienst selbst frei, alle 30 s bis es gelingt (nur mit `schreiben = true`).

Wartung (`wartung = true`, Vorgabe aus): Was ein Gerät regelmäßig selbst braucht (zum Beispiel die Uhr täglich stellen), weiß der Treiber des Herstellers, nicht dieser Dienst:
`schreibweg.wartung(art)` nennt Aufgaben `{"name", "art", "zeit": "HH:MM", "parameter"}`. Der Dienst führt sie einmal am Tag nach dieser Uhrzeit aus (auch nachgeholt, wenn er zur
Uhrzeit nicht lief), nur wenn die Systemzeit per NTP stimmt, höchstens dreimal am Tag und mit einer Stunde Abstand zwischen zwei Versuchen. Ausgeführt wird zwischen zwei Leseblöcken
über denselben Schreibweg wie ein Auftrag (Whitelist und Schreiblimit des Treibers gelten), ohne die Leitung zu verlassen. Der Zustand je Aufgabe liegt in `<daten>/bericht/wartung_<gerät>_<aufgabe>.json`,
jedes Ergebnis als Zeile in `<daten>/bericht/wartung.jsonl`. `schreiben` ist davon unabhängig: Aufträge anderer Programme bleiben abgelehnt, solange es `false` ist.

Beobachten (`beobachten = true`, Vorgabe aus, nur lesend): `schreibweg.beobachten(art)` nennt Blöcke `(fc, start, anzahl)` und Namen der Register, deren Änderung
(zum Beispiel am Gerät selbst verstellt) protokolliert werden soll (`kern/aenderungswaechter.py`). Der Dienst nutzt dafür nur Werte, die er ohnehin liest.

Gelesen wird über `Bus.lesen`; geschrieben nur über `Bus.schreiben` und nur durch den Treiber (Fehler `OSError` der Schnittstelle beenden den Dienst).
"""
import datetime
import importlib
import json
import os
import re
import subprocess
import threading
import time
import tomllib
import types

from emm.kern import speicherorte
from emm import version
from emm.kern import aenderungswaechter, geraeteprofil, profilsuche, zeitabgleich

VORGABE_INTERVALL_S = 10.0
VORGABE_PAUSE_S = 0.25
MIN_PAUSE_S = 0.1
VORGABE_OUT = "/mnt/emmdata/data/poll"
STATUS_ALLE_S = 2.0
WARTUNG_PRUEFEN_S = 30.0
WARTUNG_VERSUCHE = 3
WARTUNG_ABSTAND_S = 3600.0
ANTWORT_BEHALTEN_S = 600.0
ID_MUSTER = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PRIORITAET = {"regel": 0, "schalten": 1, "uhr_stellen": 1, "einstellung": 2, "schutz": 2, "lesen": 3}          # kleiner = früher
SCHREIBENDE_ARTEN = ("regel", "uhr_stellen", "einstellung", "schalten", "schutz")
SCHREIB_FRIST_S = 30.0
SCHREIB_FRIST_ART_S = {"regel": 5.0, "schalten": 10.0}                        # eine alte Regelvorgabe darf nicht mehr gelten (die Regelung schickt alle paar Sekunden eine neue)
SCHREIB_FRIST_MAX_S = 120.0
OFFEN_WIEDERHOLEN_S = 30.0
HALTE_TTL_S = 10.0                                          # so lange wird eine Regelvorgabe ohne Erneuerung gehalten (der Absender erneuert in der Hälfte der Zeit)
HALTE_TTL_MAX_S = 60.0
HALTE_FEHLER_MAX = 3                                        # so viele Fehler in Folge beim Halten, dann wird das Halten aufgegeben (das Gerät fällt selbst zurück)
TCP_REGISTER = "modbus-tcp-register"                      # dieselben Register wie über RS485, aber über den Netzwerkstick des Geräts
NETZ_REGEL_FRIST_S = 10.0                                  # über den Stick liegen Abstände zwischen den Anfragen, eine Regelvorgabe wartet länger
TRANSPORTE = ("rs485", TCP_REGISTER)


class KonfigFehler(ValueError):
    pass


def profil_pfad(name):
    """Profil über Name (ohne `.toml`) in der Suchliste oder als Pfad finden."""
    if os.path.sep in name or name.endswith(".toml"):
        if os.path.exists(name):
            return name
        raise KonfigFehler("Profil nicht gefunden: %s" % name)
    for ordner in profilsuche.SUCHE:
        if ordner and os.path.exists(os.path.join(ordner, name + ".toml")):
            return os.path.join(ordner, name + ".toml")
    raise KonfigFehler("Profil %r nicht gefunden (gesucht in %s)" % (name, [o for o in profilsuche.SUCHE if o]))


def bloecke_aus_profil(pfad):
    """([(fc, start, anzahl), ...], {(fc, start, anzahl): Sekunden}) aus einem Profil. Nur FC3/FC4 (`geraeteprofil.pruefe_profil` lehnt anderes ab)."""
    p = geraeteprofil.lade_profil(pfad)
    bloecke = [(int(b["fc"]), int(b["start"]), int(b["anzahl"])) for b in p.get("block", [])]
    if not bloecke:
        raise KonfigFehler("Profil %s enthält keine Blöcke" % pfad)
    intervalle = {(int(b["fc"]), int(b["start"]), int(b["anzahl"])): float(b["alle_s"]) for b in p.get("block", []) if b.get("alle_s")}
    return bloecke, intervalle


class Geraet:
    def __init__(self, name, adresse, bloecke, intervalle, intervall_s, pause_s, treiber=None, art=None):
        self.name, self.adresse = name, adresse
        self.treiber, self.art = treiber, art or name
        self.bloecke, self.intervalle = bloecke, intervalle
        self.intervall_s, self.pause_s = intervall_s, pause_s
        self.faellig = 0.0                                # Zeitpunkt der nächsten Runde
        self.zuletzt = {}                                 # Block -> Zeit der letzten Abfrage (Blöcke mit Intervall und Leistungsblöcke)
        self.live, self.live_s = [], 0.0                  # Leistungsblöcke und ihr eigener, kürzerer Takt


class Konfig:
    def __init__(self, transport, port, baud, out, geraete, lauf=None, schreiben=False, daten=None, wartung=False, beobachten=False):
        self.transport, self.port, self.baud, self.out, self.geraete = transport, port, baud, out, geraete
        self.schreiben = bool(schreiben)
        self.wartung = bool(wartung)
        self.beobachten = bool(beobachten)
        self.daten = daten or os.path.dirname(out.rstrip("/\\")) or out
        self.lauf = lauf                                  # Ordner für Aufträge, Antworten und Status (None: ohne Auftragsweg)


def konfig_aus_dict(d):
    """Prüft und baut die Konfiguration. Fehler werden als `KonfigFehler` gemeldet, der Dienst startet dann nicht."""
    transport = d.get("transport", "rs485")
    if transport not in TRANSPORTE:
        raise KonfigFehler("transport %r wird nicht unterstützt (bekannt: %s)" % (transport, list(TRANSPORTE)))
    tcp = transport == TCP_REGISTER
    if tcp:
        if not d.get("host"):
            raise KonfigFehler("host fehlt")
    elif not d.get("port"):
        raise KonfigFehler("port fehlt")
    baud = int(d.get("baud", 19200))
    if baud not in (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200):
        raise KonfigFehler("baud %s nicht erlaubt" % baud)
    liste = d.get("geraet") or []
    if not liste:
        raise KonfigFehler("mindestens ein [[geraet]] nötig")
    geraete, namen, adressen = [], set(), set()
    for g in liste:
        name = str(g.get("name", ""))
        if not name or not name.replace("_", "").replace("-", "").isalnum():
            raise KonfigFehler("Gerätename fehlt oder enthält ungültige Zeichen: %r" % name)
        adresse = int(g.get("adresse", 1))
        if not 1 <= adresse <= 247:
            raise KonfigFehler("Gerät %s: adresse %s außerhalb 1 bis 247" % (name, adresse))
        if name in namen:
            raise KonfigFehler("Gerätename doppelt: %s" % name)
        if adresse in adressen:
            raise KonfigFehler("Adresse %d doppelt an derselben Leitung (Gerät %s)" % (adresse, name))
        namen.add(name)
        adressen.add(adresse)
        if not g.get("profil"):
            raise KonfigFehler("Gerät %s: profil fehlt" % name)
        bloecke, intervalle = bloecke_aus_profil(profil_pfad(str(g["profil"])))
        pause = float(g.get("pause_s", VORGABE_PAUSE_S))
        if pause < MIN_PAUSE_S:
            raise KonfigFehler("Gerät %s: pause_s muss mindestens %s sein" % (name, MIN_PAUSE_S))
        intervall = float(g.get("intervall_s", VORGABE_INTERVALL_S))
        if intervall <= 0:
            raise KonfigFehler("Gerät %s: intervall_s muss größer als 0 sein" % name)
        treiber = g.get("treiber")
        if treiber is not None and not re.match(r"^[a-z0-9_]{1,32}$", str(treiber)):
            raise KonfigFehler("Gerät %s: treiber %r ungültig" % (name, treiber))
        geraet = Geraet(name, adresse, bloecke, intervalle, intervall, pause, treiber, g.get("art"))
        ab = g.get("langsam_ab")                              # Register ab hier werden über TCP nur selten gelesen (Kennungen, Zelldaten)
        geraet.langsam = [b for b in bloecke if b in intervalle or (ab is not None and b[1] >= int(ab))]
        live_s = float(g.get("live_s", 0.0))
        if live_s > 0:                                        # im Profil mit `live = true` markierte Blöcke
            pfad = profil_pfad(str(g["profil"]))
            geraet.live = [(int(b["fc"]), int(b["start"]), int(b["anzahl"])) for b in geraeteprofil.lade_profil(pfad).get("block", []) if b.get("live")]
            geraet.live_s = live_s if geraet.live else 0.0
        geraete.append(geraet)
    if d.get("schreiben") is not None and not isinstance(d["schreiben"], bool):
        raise KonfigFehler("schreiben muss true oder false sein")
    if d.get("wartung") is not None and not isinstance(d["wartung"], bool):
        raise KonfigFehler("wartung muss true oder false sein")
    if d.get("beobachten") is not None and not isinstance(d["beobachten"], bool):
        raise KonfigFehler("beobachten muss true oder false sein")
    k = Konfig(transport, str(d["host"] if tcp else d["port"]), baud, str(d.get("out", VORGABE_OUT)), geraete, d.get("lauf"), d.get("schreiben", False), d.get("daten"),
               d.get("wartung", False), d.get("beobachten", False))
    if tcp:
        k.tcp_port = int(d.get("port") or 502)
        k.anfrage_pause_s = float(d.get("anfrage_pause_s", 2.4))
        if k.anfrage_pause_s < 1.2:
            raise KonfigFehler("anfrage_pause_s muss mindestens 1.2 sein")
    return k


def bus_fuer(k):
    """Der Bus passend zum Transport der Konfiguration."""
    if k.transport == TCP_REGISTER:
        from emm.betrieb import registerbus_tcp
        bus = registerbus_tcp.Bus(k.port, k.tcp_port, k.anfrage_pause_s, schreiben=k.schreiben or k.wartung)
        for g in k.geraete:
            bus.planen(g.adresse, g.bloecke, g.langsam, g.live, g.live_s)
        if k.schreiben:
            bus.starten()                               # beim Regeln darf kein Auftrag hinter den Pausen zum Stick warten
        return bus
    from emm.transport import rs485
    return rs485.Bus(k.port, k.baud)


def konfig_laden(pfad):
    with open(pfad, "rb") as f:
        return konfig_aus_dict(tomllib.load(f))


def _ntp_synchron():
    return zeitabgleich.synchron()


class Kommunikator:
    """Arbeitet die Geräte einer Verbindung nacheinander ab. `bus` braucht nur `lesen(adresse, fc, start, anzahl)` (wirft eine Ausnahme mit Text bei Fehlern)."""

    def __init__(self, konfig, bus, probe=False, jetzt=time.time, schlaf=time.sleep, zeit_ok=None):
        self.k, self.bus, self.probe = konfig, bus, probe
        self.jetzt, self.schlaf = jetzt, schlaf
        self.zeit_ok = zeit_ok or _ntp_synchron                 # darf die Systemzeit als richtig gelten (NTP)? Nur dann wird Wartung ausgeführt
        self._plaene = {}                                       # Gerät -> geprüfte Wartungsaufgaben des Treibers
        self._wartung_naechste = 0.0
        self._waechter = {}                                     # Gerät -> (beobachtete Blöcke, Änderungswächter) oder None
        self.halt = threading.Event()
        self.letzte_zeilen = []                           # nur Probe: die Zeilen des letzten Durchlaufs
        self.statistik = {g.name: {"ok": 0, "fehler": 0, "fehler_serie": 0, "letzte_antwort_ts": None} for g in konfig.geraete}
        self.auftraege_erledigt = 0
        self.wartezeit_max_s = 0.0
        self.halten = {}                                  # Gerät -> {"parameter", "bis", "naechste", "takt", "fehler"}: Regelvorgaben, die der Dienst selbst erneuert
        self._offen_naechste = {}                         # Gerät -> frühester nächster Versuch, eine liegengebliebene Begrenzung freizugeben
        self._status_ts = 0.0
        self.name = "kommunikator"

    def _lesen(self, g, fc, adr, n):
        """(Register, None) oder (None, Fehlertext); bei einem Fehler außer „keine Antwort“ genau eine Wiederholung wie beim bisherigen Abfrager."""
        for versuch in (1, 2):
            try:
                return self.bus.lesen(g.adresse, fc, adr, n), None
            except Exception as e:                         # BusFehler und Verbindungsprobleme des Busses gleich behandeln: Fehlerzeile statt Absturz
                if isinstance(e, (OSError, ValueError)):
                    raise                                   # Schnittstelle weg oder Programmfehler: Dienst beenden, systemd startet neu
                text = str(e)
                if versuch == 1 and "keine Antwort" not in text:
                    self.schlaf(0.3)
                    continue
                return None, text

    def _datei(self, g, jetzt):
        return speicherorte.schreib_datei(self.k.out, g.name, jetzt)

    def runde(self, g):
        """Ein Durchlauf aller fälligen Blöcke eines Geräts. Gibt die Zeilen zurück."""
        zeilen = []
        for fc, adr, n in g.bloecke:
            if self.halt.is_set():
                break                                       # Dienst endet: die Runde nicht zu Ende lesen (über den Stick dauert sie Minuten)
            if not self.probe:
                self.live_schritt(zeilen)                   # Leistungsblöcke warten nicht auf das Ende der Runde
            iv = g.intervalle.get((fc, adr, n)) or ((fc, adr, n) in g.live and g.live_s)
            if iv and not self.probe and self.jetzt() - g.zuletzt.get((fc, adr, n), 0.0) < iv:
                continue                                    # noch nicht wieder fällig
            self._block(g, fc, adr, n, zeilen)
        return zeilen

    def live_schritt(self, zeilen=None):
        """Liest an allen Geräten die Leistungsblöcke, die nach ihrem Takt wieder an der Reihe sind."""
        zeilen = [] if zeilen is None else zeilen
        for g in self.k.geraete:
            for block in g.live:
                if not self.halt.is_set() and block in g.zuletzt and self.jetzt() - g.zuletzt[block] >= g.live_s:
                    self._block(g, *block, zeilen)
        return zeilen

    def _block(self, g, fc, adr, n, zeilen):
        g.zuletzt[(fc, adr, n)] = self.jetzt()
        regs, fehler = self._lesen(g, fc, adr, n)
        t = self.jetzt()
        z = {"t": datetime.datetime.fromtimestamp(t).isoformat(timespec="seconds"), "ts": round(t, 3), "dev": g.name, "fc": fc, "addr": adr, "n": n}
        st = self.statistik[g.name]
        if fehler:
            z["fehler"] = fehler
            st["fehler"] += 1
            st["fehler_serie"] += 1
        else:
            z["regs"] = regs
            st["ok"] += 1
            st["fehler_serie"] = 0
            st["letzte_antwort_ts"] = round(t, 3)
            self._beobachten(g, fc, adr, n, regs, t)
        zeilen.append(z)
        if not self.probe:                              # sofort schreiben: die Anzeige sieht das echte Alter der Antwort
            with open(self._datei(g, t), "a") as f:
                f.write(json.dumps(z) + "\n")
        self.auftraege_abarbeiten()                     # zwischen zwei Leseblöcken
        self.schlaf(g.pause_s)

    # ---- Auftragsweg ----
    def _ordner(self, unter):
        return os.path.join(self.k.lauf, unter) if self.k.lauf else None

    def _atomar(self, pfad, daten):
        tmp = pfad + ".tmp"
        with open(tmp, "w") as f:
            json.dump(daten, f)
        speicherorte.ersetze(tmp, pfad)

    def _eingang(self):
        """Offene Aufträge als [(Eingangszeit, id, Pfad, Quelle)]. Quelle: `auftraege` oder `schreiben`. Dateien mit ungültigem Namen und `.tmp` werden ignoriert."""
        liste = []
        for quelle in ("auftraege", "schreiben"):
            ordner = self._ordner(quelle)
            if not ordner or not os.path.isdir(ordner):
                continue
            for f in os.listdir(ordner):
                kennung = f[:-5]
                if not f.endswith(".json") or not ID_MUSTER.match(kennung):
                    continue
                pfad = os.path.join(ordner, f)
                try:
                    liste.append((os.path.getmtime(pfad), kennung, pfad, quelle))
                except OSError:
                    continue
        return liste

    def _antworten(self, kennung, daten):
        ordner = self._ordner("antworten")
        os.makedirs(ordner, exist_ok=True)
        daten.update({"id": kennung, "fertig_ts": round(self.jetzt(), 3)})
        self._atomar(os.path.join(ordner, kennung + ".json"), daten)

    def _treiber_aufruf(self, g, art, parameter, von, wiederholung=False):
        modul = importlib.import_module("emm.hersteller.%s.schreibweg" % g.treiber)
        k = types.SimpleNamespace(bus=self.bus, adresse=g.adresse, art=g.art, name=g.name, daten=self.k.daten, von=von, jetzt=self.jetzt, schlaf=self.schlaf,
                                  wiederholung=wiederholung)
        return modul.auftrag(art, parameter or {}, k)

    def _offen_pfad(self, g):
        return os.path.join(self.k.daten, "bericht", "offene_vorgabe_%s.json" % g.name) if self.k.daten else None

    def _braucht_merker(self, g):
        """Bleibt das Gerät ohne neuen Befehl begrenzt? Das weiß nur der Treiber des Herstellers."""
        try:
            modul = importlib.import_module("emm.hersteller.%s.schreibweg" % g.treiber)
        except ImportError:
            return False
        f = getattr(modul, "bleibt_begrenzt", None)
        return bool(f and f(g.art))

    def _merker(self, g, offen, von="?"):
        pfad = self._offen_pfad(g)
        if not pfad:
            return
        try:
            if offen:
                if not os.path.exists(pfad):
                    os.makedirs(os.path.dirname(pfad), exist_ok=True)
                    self._atomar(pfad, {"seit": round(self.jetzt()), "von": von})
            elif os.path.exists(pfad):
                os.remove(pfad)
        except OSError as e:
            print("Merker für %s nicht schreibbar: %s" % (g.name, e), flush=True)

    def offene_freigeben(self):
        """Gibt Begrenzungen frei, die niemand mehr hält (Leitung war weg, Dienst abgestürzt, Strom ausgefallen)."""
        if not self.k.schreiben or self.probe:
            return
        for g in self.k.geraete:
            pfad = self._offen_pfad(g)
            if not g.treiber or g.name in self.halten or not pfad or not os.path.exists(pfad) or self.jetzt() < self._offen_naechste.get(g.name, 0):
                continue
            self._offen_naechste[g.name] = self.jetzt() + OFFEN_WIEDERHOLEN_S
            self._freigeben({"g": g, "von": "rueckfall"}, "niemand hält die Begrenzung mehr")

    def _halten_merken(self, g, a, erg):
        """Nach einem Regelauftrag: Halten einrichten (Treiber meldet `halten_s`) oder beenden."""
        if a.get("art") != "regel":
            return
        takt = erg.get("halten_s") if erg.get("ok") else None
        if not takt:
            if erg.get("ok"):
                self.halten.pop(g.name, None)
            return                                           # bei einem Fehler bleibt das bisherige Halten bestehen und läuft aus
        p = a.get("parameter") or {}
        try:
            ttl = min(float(p.get("ttl_s", HALTE_TTL_S)), HALTE_TTL_MAX_S)
        except (TypeError, ValueError):
            ttl = HALTE_TTL_S
        ttl = max(ttl, float(takt))
        jetzt = self.jetzt()
        self.halten[g.name] = {"parameter": p, "bis": jetzt + ttl, "naechste": jetzt + float(takt), "takt": float(takt), "fehler": 0, "von": a.get("von", "?"), "g": g}

    def _freigeben(self, h, grund):
        """Vorgabe freigeben (Ablauf, Fehler, Beenden). Ohne Rückgabe: Fehler hier dürfen nichts weiter beschädigen."""
        g = h["g"]
        print("Regelvorgabe %s endet (%s), Freigabe" % (g.name, grund), flush=True)
        try:
            erg = self._treiber_aufruf(g, "regel", {"frei": True}, h.get("von", "?"))
            if erg.get("ok"):
                self._merker(g, False)
            else:
                print("Freigabe %s fehlgeschlagen: %s" % (g.name, erg.get("fehler") or erg.get("ergebnis")), flush=True)
        except Exception as e:
            print("Freigabe %s fehlgeschlagen: %s" % (g.name, e), flush=True)

    def halten_schritt(self):
        """Erneuert fällige Regelvorgaben. Wird zwischen den Leseblöcken und in den Wartezeiten aufgerufen. OSError der Schnittstelle beendet den Dienst."""
        for name in list(self.halten):
            h = self.halten[name]
            jetzt = self.jetzt()
            if jetzt >= h["bis"]:
                del self.halten[name]
                self._freigeben(h, "ttl abgelaufen")
                continue
            if jetzt < h["naechste"]:
                continue
            h["naechste"] = jetzt + h["takt"]
            try:
                erg = self._treiber_aufruf(h["g"], "regel", h["parameter"], h["von"], wiederholung=True)
            except OSError:
                raise
            except Exception as e:
                erg = {"ok": False, "fehler": "%s: %s" % (type(e).__name__, e)}
            if erg.get("ok"):
                h["fehler"] = 0
            else:
                h["fehler"] += 1
                print("Halten %s: %s (%d)" % (name, erg.get("fehler") or erg.get("ergebnis"), h["fehler"]), flush=True)
                if h["fehler"] >= HALTE_FEHLER_MAX:
                    del self.halten[name]                      # das Gerät fällt nach seiner Zeitüberwachung selbst zurück; ein erneutes Senden hilft hier nicht

    def beenden(self):
        """Beim Beenden des Dienstes: alle gehaltenen Vorgaben freigeben."""
        for name in list(self.halten):
            self._freigeben(self.halten.pop(name), "Dienst endet")

    def _schreibauftrag(self, kennung, a, g, quelle):
        """Schreibauftrag über den Treiber des Herstellers. Gibt (Antwort, Schnittstellenfehler oder None) zurück."""
        art = a.get("art")
        if quelle != "schreiben":
            return {"ok": False, "fehler": "schreibende Aufträge nur im Ordner schreiben/ (%s)" % art}, None
        if not self.k.schreiben:
            return {"ok": False, "fehler": "Schreiben ist für diese Verbindung nicht freigegeben (schreiben = false)"}, None
        if not g.treiber:
            return {"ok": False, "fehler": "Gerät %s hat keinen treiber, es kann nichts geschrieben werden" % g.name}, None
        try:
            importlib.import_module("emm.hersteller.%s.schreibweg" % g.treiber)
        except ImportError as e:
            return {"ok": False, "fehler": "Treiber %s hat keinen Schreibweg (%s)" % (g.treiber, e)}, None
        p = a.get("parameter") or {}
        if art == "regel" and "wert" in p and not p.get("frei") and self._braucht_merker(g):
            self._merker(g, True, a.get("von", "?"))                  # vor dem Senden: ein Absturz danach darf die Begrenzung nicht vergessen
        try:
            erg = self._treiber_aufruf(g, art, a.get("parameter"), a.get("von", "?"))
        except OSError as e:
            return {"ok": False, "fehler": "Schnittstelle: %s" % e}, e
        except Exception as e:                                      # Fehler des Treibers sind eine Antwort, kein Absturz des Dienstes
            return {"ok": False, "fehler": "%s: %s" % (type(e).__name__, e)}, None
        self._halten_merken(g, a, erg)
        if art == "regel" and p.get("frei") and erg.get("ok"):
            self._merker(g, False)
        if art != "regel" or not erg.get("ok") or not erg.get("halten_s"):          # laufende Regelvorgaben nicht jedes Mal ins Journal
            print("Schreibauftrag %s von %s: %s an %s (%s): ok=%s %s" % (kennung, a.get("von", "?"), art, g.name, g.art, erg.get("ok"), erg.get("ergebnis") or erg.get("fehler") or ""), flush=True)
        return erg, None

    def _ausfuehren(self, kennung, a, quelle="auftraege"):
        """Gibt (Antwort, Schnittstellenfehler oder None) zurück."""
        art = a.get("art")
        if art in SCHREIBENDE_ARTEN:
            g = next((x for x in self.k.geraete if x.name == a.get("geraet")), None)
            if g is None:
                return {"ok": False, "fehler": "unbekanntes Gerät %r" % (a.get("geraet"),)}, None
            return self._schreibauftrag(kennung, a, g, quelle)
        if art != "lesen":
            return {"ok": False, "fehler": "unbekannte Art %r" % (art,)}, None
        g = next((x for x in self.k.geraete if x.name == a.get("geraet")), None)
        if g is None:
            return {"ok": False, "fehler": "unbekanntes Gerät %r" % (a.get("geraet"),)}, None
        p = a.get("parameter") or {}
        try:
            fc, start, anzahl = int(p["fc"]), int(p["start"]), int(p["anzahl"])
        except (KeyError, TypeError, ValueError):
            return {"ok": False, "fehler": "parameter braucht fc, start, anzahl"}, None
        if fc not in (3, 4) or not 0 <= start <= 0xFFFF or not 1 <= anzahl <= 125:
            return {"ok": False, "fehler": "fc 3/4, start 0 bis 65535, anzahl 1 bis 125"}, None
        try:
            return {"ok": True, "regs": self.bus.lesen(g.adresse, fc, start, anzahl)}, None
        except OSError as e:
            return {"ok": False, "fehler": "Schnittstelle: %s" % e}, e
        except ValueError:
            raise
        except Exception as e:
            return {"ok": False, "fehler": str(e)}, None

    def _beobachten(self, g, fc, adr, n, regs, t):
        """Reicht gelesene Register dem Änderungswächter, wenn der Treiber sie nennt. Fehler hier stören das Lesen nie."""
        if not self.k.beobachten or self.probe or not self.k.daten or not g.treiber:
            return
        try:
            if g.name not in self._waechter:
                self._waechter[g.name] = None
                modul = importlib.import_module("emm.hersteller.%s.schreibweg" % g.treiber)
                angabe = modul.beobachten(g.art) if hasattr(modul, "beobachten") else None
                if angabe and angabe.get("bloecke"):
                    bloecke = {tuple(b) for b in angabe["bloecke"]}
                    adressen = {s + i for _, s, c in bloecke for i in range(c)}
                    self._waechter[g.name] = (bloecke, aenderungswaechter.Aenderungen(self.k.daten, g.name, adressen, angabe.get("namen"), angabe.get("ohne_schreiblog", ())))
            w = self._waechter.get(g.name)
            if w and (fc, adr, n) in w[0] and len(regs) == n:
                for ev in w[1].pruefen({adr + i: v for i, v in enumerate(regs)}, t):
                    print("%s AENDERUNG %s: %s -> %s %s" % (g.name, ev["adresse"], ev["alt"], ev["neu"], ev.get("name", "")), flush=True)
        except Exception as e:
            print("Beobachten %s: %s" % (g.name, e), flush=True)

    # --- Wartung (Aufgaben, die der Treiber nennt) ---------------------------------------------------------------------------------
    def _wartungsplan(self, g):
        """Geprüfte Aufgaben des Treibers für dieses Gerät (ungültige werden verworfen). Fehlt der Schreibweg oder `wartung`, gibt es keine."""
        if g.name in self._plaene:
            return self._plaene[g.name]
        plan = []
        if g.treiber:
            try:
                modul = importlib.import_module("emm.hersteller.%s.schreibweg" % g.treiber)
                roh = modul.wartung(g.art) if hasattr(modul, "wartung") else []
            except ImportError:
                roh = []
            for a in roh or []:
                try:
                    h, m = str(a["zeit"]).split(":")
                    if (ID_MUSTER.match(str(a["name"])) and a["art"] in SCHREIBENDE_ARTEN and 0 <= int(h) < 24 and 0 <= int(m) < 60):
                        plan.append({"name": str(a["name"]), "art": a["art"], "zeit": (int(h), int(m)), "parameter": dict(a.get("parameter") or {})})
                except (KeyError, ValueError, TypeError):
                    continue
        self._plaene[g.name] = plan
        return plan

    def _wartung_pfad(self, g, aufgabe):
        return os.path.join(self.k.daten, "bericht", "wartung_%s_%s.json" % (g.name, aufgabe["name"]))

    def _wartung_zustand(self, g, aufgabe):
        try:
            with open(self._wartung_pfad(g, aufgabe)) as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def wartung_schritt(self):
        """Führt fällige Wartungsaufgaben aus. Gibt die Zahl der Versuche zurück. Wirft die Ausnahme der Schnittstelle (der Dienst wird dann neu gestartet)."""
        if not self.k.wartung or self.probe or not self.k.daten:
            return 0
        jetzt = self.jetzt()
        if jetzt < self._wartung_naechste:
            return 0
        self._wartung_naechste = jetzt + WARTUNG_PRUEFEN_S
        lokal = datetime.datetime.fromtimestamp(jetzt)
        tag = lokal.strftime("%Y-%m-%d")
        versuche = 0
        for g in self.k.geraete:
            for a in self._wartungsplan(g):
                if (lokal.hour, lokal.minute) < a["zeit"]:
                    continue
                z = self._wartung_zustand(g, a)
                if z.get("tag") != tag:
                    z = {"tag": tag, "versuche": 0, "ok": False, "ts": 0}
                if z["ok"] or z["versuche"] >= WARTUNG_VERSUCHE or jetzt - float(z.get("ts") or 0) < WARTUNG_ABSTAND_S:
                    continue
                if not self.zeit_ok():
                    continue                                         # mit einer ungeprüften Systemzeit wird nichts gestellt; der Versuch zählt nicht
                versuche += 1
                schnittstelle = None
                try:
                    erg = self._treiber_aufruf(g, a["art"], a["parameter"], "wartung")
                except OSError as e:
                    erg, schnittstelle = {"ok": False, "fehler": "Schnittstelle: %s" % e}, e
                except Exception as e:                               # Fehler des Treibers sind ein Ergebnis, kein Absturz des Dienstes
                    erg = {"ok": False, "fehler": "%s: %s" % (type(e).__name__, e)}
                z.update(versuche=z["versuche"] + 1, ok=bool(erg.get("ok")), ts=jetzt)
                try:
                    os.makedirs(os.path.join(self.k.daten, "bericht"), exist_ok=True)
                    self._atomar(self._wartung_pfad(g, a), z)
                    with open(os.path.join(self.k.daten, "bericht", "wartung.jsonl"), "a", encoding="utf-8") as f:
                        f.write(json.dumps({"t": lokal.isoformat(timespec="seconds"), "geraet": g.name, "aufgabe": a["name"], "versuch": z["versuche"],
                                            "ok": z["ok"], "ergebnis": erg.get("ergebnis") or erg.get("fehler")}, ensure_ascii=False) + "\n")
                except OSError:
                    pass
                print("Wartung %s an %s: ok=%s %s" % (a["name"], g.name, erg.get("ok"), erg.get("ergebnis") or erg.get("fehler") or ""), flush=True)
                if schnittstelle is not None:
                    raise schnittstelle
        return versuche

    def auftraege_abarbeiten(self):
        """Arbeitet alle jetzt offenen Aufträge ab (Priorität, dann Eingang). Wird zwischen zwei Leseblöcken aufgerufen."""
        if self.halten:
            self.halten_schritt()
        self.offene_freigeben()
        if not self.k.lauf:
            return 0
        n = 0
        paare = []
        for mtime, kennung, pfad, quelle in self._eingang():
            try:
                with open(pfad) as f:
                    a = json.load(f)
                if not isinstance(a, dict):
                    raise ValueError
            except (OSError, ValueError):
                a = None
            paare.append((PRIORITAET.get((a or {}).get("art"), 9), mtime, kennung, pfad, quelle, a))
        for _, mtime, kennung, pfad, quelle, a in sorted(paare, key=lambda x: (x[0], x[1], x[2])):
            wartezeit = max(0.0, self.jetzt() - mtime)
            schnittstelle = None
            frist = None if a is None else a.get("frist_s")
            if a is not None and a.get("art") in SCHREIBENDE_ARTEN:
                try:
                    frist = min(float(frist), SCHREIB_FRIST_MAX_S) if frist is not None else SCHREIB_FRIST_ART_S.get(a.get("art"), SCHREIB_FRIST_S)
                    if a.get("art") == "regel" and self.k.transport == TCP_REGISTER:
                        frist = max(frist, NETZ_REGEL_FRIST_S)
                except (TypeError, ValueError):
                    frist = SCHREIB_FRIST_ART_S.get(a.get("art"), SCHREIB_FRIST_S)
            if a is None:
                ergebnis = {"ok": False, "fehler": "Auftrag unlesbar"}
            elif frist is not None and wartezeit > float(frist):
                ergebnis = {"ok": False, "fehler": "Frist abgelaufen (%.1f s)" % wartezeit}
            else:
                ergebnis, schnittstelle = self._ausfuehren(kennung, a, quelle)
            ergebnis["wartezeit_s"] = round(wartezeit, 3)
            self.wartezeit_max_s = max(self.wartezeit_max_s, wartezeit)
            self._antworten(kennung, ergebnis)
            try:
                os.remove(pfad)
            except OSError:
                pass
            self.auftraege_erledigt += 1
            n += 1
            if schnittstelle is not None:
                raise schnittstelle                                  # Schnittstelle weg: erst antworten, dann den Dienst beenden (systemd startet neu)
        return n

    def aufraeumen(self):
        """Alte Antworten entfernen (der Absender holt sie in Sekunden ab)."""
        ordner = self._ordner("antworten")
        if not ordner or not os.path.isdir(ordner):
            return
        for f in os.listdir(ordner):
            pfad = os.path.join(ordner, f)
            try:
                if self.jetzt() - os.path.getmtime(pfad) > ANTWORT_BEHALTEN_S:
                    os.remove(pfad)
            except OSError:
                pass

    def status_schreiben(self, erzwingen=False):
        if not self.k.lauf or (not erzwingen and self.jetzt() - self._status_ts < STATUS_ALLE_S):
            return
        self._status_ts = self.jetzt()
        os.makedirs(self.k.lauf, exist_ok=True)
        self._atomar(os.path.join(self.k.lauf, "status.json"), {
            "verbindung": self.name, "version": version.lese(), "pid": os.getpid(), "ts": round(self.jetzt(), 3), "port": self.k.port,
            "geraete": self.statistik, "schreiben_erlaubt": self.k.schreiben,
            "halten": {n: {"bis": round(h["bis"], 1), "von": h["von"], "fehler": h["fehler"]} for n, h in self.halten.items()}, "warteschlange": len(self._eingang()),
            "auftraege_erledigt": self.auftraege_erledigt, "auftrag_wartezeit_max_s": round(self.wartezeit_max_s, 3)})
        self.aufraeumen()

    def schritt(self):
        """Bearbeitet alle jetzt fälligen Geräte, eines nach dem anderen. Gibt die Anzahl bearbeiteter Geräte zurück."""
        n = 0
        for g in self.k.geraete:
            if self.jetzt() >= g.faellig:
                start = self.jetzt()
                z = self.runde(g)
                self.letzte_zeilen += z if self.probe else []
                g.faellig = start + g.intervall_s
                n += 1
        self.status_schreiben()
        return n

    def lauf(self):
        if not self.probe:
            os.makedirs(self.k.out, exist_ok=True)
            if self.k.lauf:
                for u in ("auftraege", "antworten", "schreiben"):
                    os.makedirs(self._ordner(u), exist_ok=True)
                os.chmod(self._ordner("schreiben"), 0o770)             # Schreibaufträge nur für die Gruppe des Dienstes
        try:
            while not self.halt.is_set():
                self.schritt()
                if self.probe:
                    return
                naechste = min(g.faellig for g in self.k.geraete)
                rest = naechste - self.jetzt()
                if rest > 0:
                    self.live_schritt()
                    self.wartung_schritt()
                    self.auftraege_abarbeiten()
                    self.status_schreiben()
                    self.halt.wait(min(rest, 0.1))
        finally:
            self.beenden()


def auftrag_senden(lauf, kennung, auftrag, warte_s=5.0, jetzt=time.time, schlaf=time.sleep):
    """Legt einen Auftrag atomar ab und wartet auf die Antwort. Gibt die Antwort zurück oder wirft `TimeoutError`. Für andere Programme."""
    if not ID_MUSTER.match(kennung):
        raise ValueError("ungültige Kennung")
    ein = os.path.join(lauf, "schreiben" if auftrag.get("art") in SCHREIBENDE_ARTEN else "auftraege")
    antwort = os.path.join(lauf, "antworten", kennung + ".json")
    os.makedirs(ein, exist_ok=True)
    tmp = os.path.join(ein, kennung + ".tmp")
    with open(tmp, "w") as f:
        json.dump(auftrag, f)
    os.replace(tmp, os.path.join(ein, kennung + ".json"))
    ende = jetzt() + warte_s
    while jetzt() < ende:
        if os.path.exists(antwort):
            try:
                with open(antwort) as f:
                    return json.load(f)
            except PermissionError:
                pass                        # Windows: die Datei wird gerade ersetzt, gleich noch einmal
        schlaf(0.02)
    raise TimeoutError("keine Antwort des Kommunikators auf %s" % kennung)


def main(argv):
    import argparse
    import signal
    ap = argparse.ArgumentParser(prog="emm kommunikator", description="Kommunikator: ein Dienst je Verbindung")
    ap.add_argument("--konfig", required=True, help="Konfiguration der Verbindung (TOML)")
    ap.add_argument("--out", default=None, help="Ausgabeordner statt `out` der Konfiguration")
    ap.add_argument("--probe", action="store_true", help="Ein Durchlauf je Gerät, Ausgabe auf dem Bildschirm, ohne Datei")
    a = ap.parse_args(argv)
    try:
        with open(a.konfig, "rb") as f:
            transport = tomllib.load(f).get("transport")
    except (OSError, tomllib.TOMLDecodeError) as e:
        print("Konfiguration fehlerhaft: %s" % e)
        return 2
    if transport == "http-rpc":                            # Geräte mit eigener Verbindung je Gerät: eigener Ablauf mit Pool
        from emm.betrieb import kommunikator_http
        return kommunikator_http.main(a)
    if transport == "modbus-tcp":                          # Modbus-TCP-Zähler: wie HTTP, aber über Modbus gelesen
        from emm.betrieb import kommunikator_modbus
        return kommunikator_modbus.main(a)
    try:
        k = konfig_laden(a.konfig)
    except KonfigFehler as e:
        print("Konfiguration fehlerhaft: %s" % e)
        return 2
    if a.out:
        k.out = a.out
    name = os.path.splitext(os.path.basename(a.konfig))[0]
    if a.probe:
        k.lauf = None                                      # Probe: nichts auf den Datenträger, kein Auftragsweg
    elif k.lauf is None:
        k.lauf = os.path.join("/run/emm/kommunikator", name)
    bus = bus_fuer(k)
    kom = Kommunikator(k, bus, probe=a.probe)
    kom.name = name
    signal.signal(signal.SIGTERM, lambda *_: kom.halt.set())
    print("Kommunikator %s: %d Gerät(e) an %s" % (os.path.basename(a.konfig), len(k.geraete),
                                                  "%s:%d (Modbus TCP, Schreiben %s)" % (k.port, k.tcp_port, "frei" if k.schreiben else "gesperrt") if k.transport == TCP_REGISTER else "%s mit %d Baud" % (k.port, k.baud)), flush=True)
    try:
        kom.lauf()
        if a.probe:
            for z in kom.letzte_zeilen:
                print(" %-8s FC%d 0x%04X (%d): %s" % (z["dev"], z["fc"], z["addr"], z["n"], z.get("fehler") or str(z["regs"][:6]) + ("…" if z["n"] > 6 else "")))
    except KeyboardInterrupt:
        pass
    finally:
        bus.schliessen()
    return 0
