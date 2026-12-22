"""Schalten von Lasten über den HTTP-Kommunikator (Plan, Abschnitt 8, Phase S5).

`lasten._schalten` (Lastautomatik, Handschaltung, Analyse) schaltet nicht mehr selbst, sondern legt einen Auftrag `schalten` beim Kommunikator ab. Der Kommunikator
ist dann der einzige Schreibweg zu den Shelly-Geräten (Whitelist, Schaltlimit, Rücklesen, Protokoll `bericht/schalten_<Tag>.jsonl`).

Rückfall: ist kein Kommunikator mit `schreiben = true` eingerichtet oder sein Status veraltet, wird wie bisher direkt geschaltet (damit ein ausgefallener Dienst
das Abschalten von Lasten nicht verhindert). Eine Ablehnung durch den Kommunikator (Limit, Zustand stimmt nicht) ist ein Fehler und wird nie umgangen.
Beim AUSSCHALTEN gibt es zusätzlich einen Rückfall nach einer Zeitüberschreitung (Ausschalten ist wiederholbar und immer sicher).
"""
import glob
import itertools
import json
import os
import time
import tomllib

from emm.betrieb import kommunikator as komm

KOMM_ORDNER = "/etc/emm/kommunikator"
LAUF_BASIS = "/run/emm/kommunikator"
STATUS_MAX_ALTER_S = 15.0
WARTE_S = 8.0
_zaehler = itertools.count(1)


def lauf_finden(ordner=KOMM_ORDNER, basis=LAUF_BASIS, jetzt=time.time):
    """Laufordner des HTTP-Kommunikators mit Schreibfreigabe und frischem Status, sonst None."""
    for pfad in sorted(glob.glob(os.path.join(ordner, "*.toml"))):
        try:
            with open(pfad, "rb") as f:
                d = tomllib.load(f)
        except (OSError, ValueError):
            continue
        if d.get("transport") != "http-rpc" or d.get("schreiben") is not True or d.get("treiber", "shelly") != "shelly":
            continue
        lauf = d.get("lauf") or os.path.join(basis, os.path.splitext(os.path.basename(pfad))[0])
        try:
            with open(os.path.join(lauf, "status.json")) as f:
                st = json.load(f)
            if st.get("schreiben_erlaubt") is True and jetzt() - float(st["ts"]) <= STATUS_MAX_ALTER_S:
                return lauf
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def schalter(direkt, ordner=KOMM_ORDNER, basis=LAUF_BASIS, von="lastautomatik", jetzt=time.time, schlaf=time.sleep):
    """Gibt eine Funktion `schalten(ip, ausgang, an, auto_aus_s=None)` zurück. `direkt` ist der bisherige Weg (Rückfall)."""
    def schalten(ip, ausgang, an, auto_aus_s=None):
        lauf = lauf_finden(ordner, basis, jetzt)
        if lauf is None:
            return direkt(ip, ausgang, an, auto_aus_s)
        parameter = {"an": bool(an)}
        if an and auto_aus_s:
            parameter["auto_aus_s"] = int(auto_aus_s)
        auftrag = {"art": "schalten", "geraet": "%s#%d" % (ip, int(ausgang)), "parameter": parameter, "von": von}
        kennung = ("%s-%d-%d" % (von, int(jetzt() * 1000) % 10**10, next(_zaehler)))[:64]
        try:
            antwort = komm.auftrag_senden(lauf, kennung, auftrag, warte_s=WARTE_S, jetzt=jetzt, schlaf=schlaf)
        except TimeoutError:
            if not an:
                return direkt(ip, ausgang, an, None)          # Ausschalten darf nie an einem hängenden Dienst scheitern
            raise
        if not antwort.get("ok"):
            raise RuntimeError("Kommunikator hat das Schalten abgelehnt: %s" % antwort.get("fehler", "unbekannt"))
        return antwort
    return schalten


def einrichten(lasten, von="lastautomatik", **kw):
    """Hängt den Kommunikator-Weg in `lasten` ein (Aufruf beim Start von Lastautomatik und Oberfläche)."""
    lasten.schaltweg_setzen(schalter(lasten._schalten_direkt, von=von, **kw))
