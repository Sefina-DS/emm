"""Fernzugang, Seite der Oberfläche und gemeinsame Pfade: Status lesen, Anforderungen ablegen.

Die Oberfläche läuft als Benutzer `emm` und ändert selbst nichts am System (kein Schlüssel, keine Tunnelkonfiguration, keine Firewall). Sie schreibt nur Anforderungen nach
`/var/lib/emm-fernzugang/gui/anforderung.json`; der Helfer (root, `werkzeuge/update/emm_fernzugang.py`, läuft im Update-Dienst) führt sie aus und schreibt `status.json`,
`beitritt.json` (nur Nichtgeheimes) und `protokoll.log`. Zum **Einschalten** verlangt der Helfer einen Freigabecode, den nur ansieht, wer sich auf dem Pi anmeldet
(`sudo python3 /opt/emm-update/emm_fernzugang.py code`): Die Oberfläche hat keine Anmeldung, jeder im Heimnetz könnte sonst einen Tunnel zu einem fremden Server einrichten.
Ausschalten und Zurücksetzen gehen immer ohne Code.
"""
import json
import os
import re
import time

from emm.kern import fernzugang as fz
from emm.kern import speicherorte

ZUSTAND = "/var/lib/emm-fernzugang"
GEHEIM = "/etc/emm/fernzugang"                                      # nur root: Schlüssel, Code-Hash, Konfiguration
ARTEN = ("aktivieren", "antwort", "abschalten", "einschalten", "zuruecksetzen", "code_setzen")
MIT_CODE = ("aktivieren", "antwort", "einschalten")
CODE = re.compile(r"^[A-Za-z0-9 -]{4,40}$")
CODE_NEU = re.compile(r"^[A-Za-z0-9 -]{8,40}$")                  # selbst gewählter Code: mindestens 8 Zeichen
OFFEN_MAX_S = 120


class FernzugangDienstFehler(Exception):
    pass


def pfade(zustand=None):
    z = zustand or ZUSTAND
    return {"status": z + "/status.json", "beitritt": z + "/beitritt.json", "protokoll": z + "/protokoll.log", "gui": z + "/gui", "anforderung": z + "/gui/anforderung.json", "code_marke": z + "/code_gesetzt"}


def lies(pfad, vorgabe=None):
    try:
        with open(pfad, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else vorgabe
    except (OSError, ValueError):
        return vorgabe


def status_lesepfad(karte):
    """Der alle paar Sekunden erneuerte Status liegt im Arbeitsspeicher (nur beim echten Zustandsordner)."""
    if os.path.dirname(karte) != ZUSTAND:
        return karte
    return speicherorte.neuere(os.path.join(speicherorte.STATUS_ROOT, "fernzugang.json"), karte)


def status_schreibpfad(karte):
    if os.path.dirname(karte) != ZUSTAND:
        return karte
    return speicherorte.root_schreibpfad("fernzugang.json", karte)


def schreibe(pfad, inhalt):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(inhalt, f, ensure_ascii=False, indent=1)
    speicherorte.ersetze(tmp, pfad)


def status(zustand=None, jetzt=time.time):
    """Was die Oberfläche anzeigt: Zustand, Beitrittsdatei (Text), letzte Protokollzeilen und ob eine Anforderung noch unbearbeitet liegt."""
    p = pfade(zustand)
    s = lies(status_lesepfad(p["status"]), {"zustand": "aus", "meldung": ""})
    b = lies(p["beitritt"], None)
    a = lies(p["anforderung"], None)
    zeilen = []
    try:
        with open(p["protokoll"], "r", encoding="utf-8") as f:
            zeilen = f.read().splitlines()[-15:]
    except OSError:
        pass
    offen = None
    if a:
        alter = jetzt() - float(a.get("ts") or 0)
        offen = {"art": a.get("art"), "alter_s": int(alter), "haengt": alter > OFFEN_MAX_S}
    return {"status": s, "beitritt": (b or {}).get("text"), "protokoll": zeilen, "offen": offen, "code_gesetzt": os.path.exists(p["code_marke"])}


def anfordern(art, daten, zustand=None, jetzt=time.time):
    """Legt eine Anforderung für den Helfer ab. Prüft vorab, was sich ohne Systemzugriff prüfen lässt (Form des Namens, der Antwortdatei und des Codes)."""
    if art not in ARTEN:
        raise FernzugangDienstFehler("Unbekannte Anforderung")
    p = pfade(zustand)
    alt = lies(p["anforderung"], None)
    if alt and jetzt() - float(alt.get("ts") or 0) < OFFEN_MAX_S:
        raise FernzugangDienstFehler("Eine frühere Anforderung ist noch in Arbeit; bitte einen Moment warten")
    a = {"art": art, "ts": jetzt()}
    try:
        if art in MIT_CODE:
            c = daten.get("code")
            if not isinstance(c, str) or not CODE.match(c):
                raise FernzugangDienstFehler("Bitte den Freigabecode eingeben.")
            a["code"] = c
        if art == "code_setzen":
            n = daten.get("code_neu")
            if not isinstance(n, str) or not CODE_NEU.match(n) or len("".join(c for c in n if c.isalnum())) < 8:
                raise FernzugangDienstFehler("Der Freigabecode braucht mindestens 8 Buchstaben oder Ziffern.")
            a["code_neu"] = n
            alt_code = daten.get("code_alt")
            if alt_code:
                if not isinstance(alt_code, str) or not CODE.match(alt_code):
                    raise FernzugangDienstFehler("Der bisherige Freigabecode hat ein ungültiges Format.")
                a["code_alt"] = alt_code
            elif os.path.exists(p["code_marke"]):
                raise FernzugangDienstFehler("Zum Ändern bitte den bisherigen Freigabecode eingeben.")
        if art == "aktivieren":
            a["name"] = fz.name_pruefen(daten.get("name"))
        if art == "antwort":
            fz.antwort_lesen(daten.get("text"))                      # frühe, verständliche Ablehnung; der Helfer prüft nochmals
            a["text"] = daten["text"]
    except fz.FernzugangFehler as e:
        raise FernzugangDienstFehler(str(e))
    schreibe(p["anforderung"], a)
    return {"ok": True}
