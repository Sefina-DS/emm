#!/usr/bin/env python3
"""EMM-Sicherung (Dienst): schiebt die Daten der Anlage täglich auf die Synology-NAS.

Die Schleife prüft alle 30 s, ob eine Sicherung fällig ist (Uhrzeit aus der Oberfläche, Wiederholung alle 30 min nach einem Fehlschlag) oder in der
Oberfläche „Jetzt sichern“ gedrückt wurde. Konfiguration und Passwort werden bei jedem Durchlauf neu gelesen. Der Zustand
(`/var/lib/emm-sicherung/zustand.json`) ist die Rückmeldung an Oberfläche, Tagesbericht und Watchdog.
"""
import json
import hashlib
import os
import sys
import time

HIER = os.path.dirname(os.path.abspath(__file__))
for _p in (os.environ.get("EMM_LIB"), os.environ.get("EMM_PFAD"), "/opt/emm", os.path.join(HIER, "..", "regler")):
    if _p and os.path.isdir(os.path.join(_p, "emm")):
        sys.path.insert(0, _p)
        break
from emm.betrieb import sicherung as S            # noqa: E402
from emm.betrieb import sicherung_konfig as K     # noqa: E402
from emm.kern import speicherorte               # noqa: E402

TAKT_S = 30


def log(text):
    print(text, flush=True)


def zustand_schreiben(z):
    z["stand"] = time.time()
    os.makedirs(K.ZUSTANDSDIR, exist_ok=True)
    speicherorte.merken(K.zustand_ram(K.ZUSTAND), K.ZUSTAND, z, kern=lambda d: {k: v for k, v in d.items() if k != "stand"}, ensure_ascii=False, indent=1)


def _ziel(z, konfig):
    """Anderes Ziel heißt: dort liegt noch nichts. Gemerkt wird nur eine Prüfsumme, nicht der Link."""
    return hashlib.sha256("|".join([konfig["nas"][f] for f in ("quickconnect_id", "adresse", "benutzer", "zielordner")]
                                   + [konfig["allgemein"]["anlage"]]).encode("utf-8")).hexdigest()[:16]


def _durchlauf(alles, z, jetzt, konfig, passwort, flagdatei, geaendert, manifest_name, verdeckt):
    """Ein Ziel. `z` ist sein Teil des Zustands `alles`. Gibt True zurück, wenn übertragen wurde."""
    flag = os.path.exists(flagdatei)
    if z.get("gesperrt") and geaendert > z.get("gesperrt_seit", 0):
        z.pop("gesperrt", None)
        z.pop("gesperrt_seit", None)
        z["fehlversuche"] = 0
        z.pop("letzter_versuch", None)
        log("Einstellungen neu gespeichert: Sicherung läuft wieder nach Zeitplan")
    grund = S.faellig(jetzt, konfig, z, flag)
    z["aktiv"] = konfig["allgemein"]["aktiv"]
    z["anlage"] = konfig["allgemein"]["anlage"]
    z["uhrzeit"] = konfig["allgemein"]["uhrzeit"]
    z["laeuft"] = False
    if not grund:
        zustand_schreiben(alles)
        return False
    if flag:
        try:
            os.remove(flagdatei)
        except OSError:
            pass
    z["laeuft"] = True
    z["grund"] = grund
    z["letzter_versuch"] = jetzt
    zustand_schreiben(alles)
    log("Sicherung %sstartet (%s)" % ("an den Entwickler " if verdeckt else "", grund))
    manifest_pfad = os.path.join(K.ZUSTANDSDIR, manifest_name)
    ziel = _ziel(z, konfig)
    if z.get("ziel") not in (None, ziel):
        z.pop("basis", None)
        try:
            os.remove(manifest_pfad)
        except OSError:
            pass
    z["ziel"] = ziel
    erg = None
    try:
        nas = S.sitzung(konfig, passwort, bevorzugt=z.get("basis"))
        try:
            if not verdeckt:
                z["basis"] = nas.basis
            erg = S.lauf(konfig, nas, S.manifest_lesen(manifest_pfad), manifest_pfad)
        finally:
            nas.schliessen()
    except S.AnmeldeFehler as e:
        # Nicht wiederholen: Das Konto ist falsch oder abgeschaltet, weitere Versuche führen nur zur Sperre durch die NAS.
        z["gesperrt"], z["gesperrt_seit"] = str(e), time.time()
        erg = {"start": jetzt, "ende": time.time(), "ok": False, "meldung": str(e), "hochgeladen": 0, "bytes": 0, "fehler_anzahl": 1, "fehler": [str(e)]}
    except S.NasFehler as e:
        erg = {"start": jetzt, "ende": time.time(), "ok": False, "meldung": str(e), "hochgeladen": 0, "bytes": 0, "fehler_anzahl": 1, "fehler": [str(e)]}
    if verdeckt:
        erg["meldung"] = K.verbergen(erg["meldung"])
        erg["fehler"] = [K.verbergen(f) for f in erg.get("fehler", [])]
    z["laeuft"] = False
    z["letzter"] = erg
    if erg["ok"]:
        z["letzter_erfolg"] = erg["ende"]
        z["letzter_erfolg_tag"] = time.strftime("%Y-%m-%d", time.localtime(erg["ende"]))
        z["fehlversuche"] = 0
        z.pop("gesperrt", None)
        z.pop("gesperrt_seit", None)
    else:
        z["fehlversuche"] = z.get("fehlversuche", 0) + 1
    log("Sicherung %s: %s" % ("fertig" if erg["ok"] else "FEHLER", erg["meldung"]))
    zustand_schreiben(alles)
    return True


def einmal(z, jetzt=None):
    """Ein Durchlauf der Schleife über beide Ziele. Gibt True zurück, wenn gesichert wurde.

    Die private Sicherung steht oben im Zustand, die an den Entwickler unter `z["entwickler"]`."""
    jetzt = jetzt or time.time()
    gesichert = _durchlauf(z, z, jetzt, K.lade(), K.zugang_lesen(), K.JETZT, K.geaendert_am(), "manifest.json", False)
    e = K.entwickler_konfig()
    if e:
        gesichert = _durchlauf(z, z.setdefault("entwickler", {}), jetzt, e[0], e[1], K.jetzt_entwickler(), K.entwickler_geaendert_am(),
                               "manifest_entwickler.json", True) or gesichert
    elif z.pop("entwickler", None) is not None:
        zustand_schreiben(z)
    return gesichert


def main():
    z = K.zustand_lesen() or {}
    z.pop("laeuft", None)
    log("EMM-Sicherung gestartet")
    while True:
        try:
            einmal(z)
        except Exception as e:                       # der Dienst darf nie an einem Fehler enden
            log("Unerwarteter Fehler: %s" % K.verbergen(repr(e)))
        time.sleep(TAKT_S)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "passwort-setzen":
        import getpass
        p = getpass.getpass("Passwort der NAS (Eingabe bleibt unsichtbar): ")
        K.zugang_setzen(p)
        print("gespeichert in %s" % K.ZUGANG)
    else:
        main()
