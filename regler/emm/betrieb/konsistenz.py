"""Warnhinweise zur Konfiguration (Release-Plan R1.4): Passt, was eingestellt ist, zu dem, was läuft?

Die Instanz entscheidet selbst, was sie benutzt (ihre Konfigurationen werden nie überschrieben, ein Update aktiviert keine neuen Dienste). Diese Prüfung
meldet nur, wenn beides nicht zusammenpasst, und ändert nie etwas:
  * eine Kommunikator-Verbindung ist konfiguriert, der Dienst läuft aber nicht;
  * ein Kommunikator-Dienst läuft ohne Konfiguration;
  * eine Konfiguration enthält ein unbekanntes Feld (zum Beispiel nach einem Update, das ein Feld umbenannt hat, oder ein Tippfehler);
  * Lastautomatik im Echtbetrieb eingeschaltet, ihr Dienst läuft nicht; Regler eingeschaltet, sein Dienst läuft nicht;
  * Sicherung eingeschaltet, ihr Dienst läuft nicht;
  * unbekannte Felder in den Einstellungen der Aktualisierung.
Systemzugriffe sind austauschbar (`laeuft_fn`: Dienstname -> True/False/None, `instanzen_fn`: laufende Kommunikator-Instanzen), damit alles ohne systemd testbar ist.
"""
import glob
import json
import os
import subprocess
import tomllib

KONFIG_DIR = "/etc/emm/kommunikator"
KOMM_PRAEFIX = "emm-kommunikator@"

OBEN = {"zaehlerausgang", "transport", "port", "baud", "out", "lauf", "schreiben", "daten", "geraet", "treiber", "intervall_s", "timeout_s", "arbeiter", "quellen",
        "wartung", "beobachten", "host", "anfrage_pause_s"}
GERAET = {"name", "adresse", "profil", "intervall_s", "pause_s", "treiber", "art", "langsam_ab", "live_s"}
QUELLEN = {"lasten", "anlage", "nur"}


def systemd_laeuft(name):
    """True/False, None wenn nicht feststellbar (zum Beispiel ohne systemd)."""
    try:
        r = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True, timeout=3)
        return r.stdout.strip() in ("active", "activating")
    except Exception:
        return None


def systemd_instanzen():
    """Namen der Kommunikator-Instanzen, deren Dienst aktiv oder im Start ist; None, wenn nicht feststellbar."""
    try:
        r = subprocess.run(["systemctl", "list-units", "--no-legend", "--plain", "--all", KOMM_PRAEFIX + "*.service"], capture_output=True, text=True, timeout=3)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    erg = set()
    for z in r.stdout.splitlines():
        t = z.split()
        if len(t) >= 4 and t[0].startswith(KOMM_PRAEFIX) and t[0].endswith(".service") and t[2] in ("active", "activating"):
            erg.add(t[0][len(KOMM_PRAEFIX):-len(".service")])
    return erg


def _unbekannt_in_toml(name, d):
    erg = []
    for k in sorted(set(d) - OBEN):
        erg.append("%s: unbekanntes Feld „%s“ in der Konfiguration" % (name, k))
    quellen = d.get("quellen")
    if isinstance(quellen, dict):
        for k in sorted(set(quellen) - QUELLEN):
            erg.append("%s: unbekanntes Feld „quellen.%s“ in der Konfiguration" % (name, k))
    for i, g in enumerate(d.get("geraet") if isinstance(d.get("geraet"), list) else [], 1):
        if isinstance(g, dict):
            for k in sorted(set(g) - GERAET):
                erg.append("%s: unbekanntes Feld „%s“ bei Gerät %s (%s)" % (name, k, i, g.get("name", "ohne Namen")))
    return erg


def pruefe(daten, konfig_dir=KONFIG_DIR, laeuft_fn=systemd_laeuft, instanzen_fn=systemd_instanzen, sicherung_pfad=None, aktualisierung_pfad=None):
    """Liste von Hinweistexten (leer = alles passt). Nicht Feststellbares wird übersprungen, nie als Fehler gemeldet."""
    hinweise = []
    konfiguriert, kaputt = {}, set()
    for f in sorted(glob.glob(os.path.join(konfig_dir, "*.toml"))):
        name = os.path.basename(f)[:-5]
        try:
            with open(f, "rb") as fh:
                d = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError):
            hinweise.append("%s: Die Konfiguration ist nicht lesbar oder fehlerhaft." % name)
            kaputt.add(name)
            continue
        konfiguriert[name] = d
        hinweise.extend(_unbekannt_in_toml(name, d))
    laufend = instanzen_fn()
    if laufend is not None:
        for name in sorted(set(konfiguriert) | kaputt):
            if name not in laufend:
                hinweise.append("%s: Die Verbindung ist konfiguriert, aber der Dienst %s%s läuft nicht." % (name, KOMM_PRAEFIX, name))
        for name in sorted(laufend - set(konfiguriert) - kaputt):
            hinweise.append("Der Dienst %s%s läuft, aber es gibt keine Konfiguration %s/%s.toml." % (KOMM_PRAEFIX, name, konfig_dir, name))
    try:
        from emm.kern import lasten, lasttreiber
        cfg = lasttreiber.konfig_lesen(daten)
        vorhanden = {x["schluessel"] for x in lasten.lade(daten)["lasten"]}
        if cfg.get("aktiv") and vorhanden and not vorhanden & set(cfg.get("freigegeben") or []):
            hinweise.append("Die Lastautomatik ist eingeschaltet, aber keine Last ist für sie freigegeben (Einstellungen, Lasten).")
        if cfg.get("aktiv") and vorhanden and laeuft_fn("emm-lastautomatik.service") is False:
            hinweise.append("Die Lastautomatik ist im Echtbetrieb eingeschaltet, aber der Dienst emm-lastautomatik läuft nicht: Es werden keine Lasten geschaltet.")
    except Exception:
        pass
    try:
        from emm.betrieb import regler_dienst
        if regler_dienst.lade(daten).get("an") and laeuft_fn("emm-regler.service") is False:
            hinweise.append("Der Regler ist eingeschaltet, aber der Dienst emm-regler läuft nicht: Es wird nichts geregelt.")
    except Exception:
        pass
    try:
        from emm.betrieb import sicherung_konfig
        if (sicherung_konfig.lade(sicherung_pfad)["allgemein"]["aktiv"] or (sicherung_pfad is None and sicherung_konfig.entwickler_lesen().get("aktiv"))) and laeuft_fn("emm-sicherung.service") is False:
            hinweise.append("Die Sicherung ist eingeschaltet, aber der Dienst emm-sicherung läuft nicht.")
    except Exception:
        pass
    try:
        from emm.betrieb import aktualisierung
        with open(aktualisierung_pfad or aktualisierung.PFAD, encoding="utf-8") as f:
            roh = json.load(f)
        if isinstance(roh, dict):
            for k in sorted(set(roh) - set(aktualisierung.VORGABE)):
                hinweise.append("Einstellungen der Aktualisierung: unbekanntes Feld „%s“." % k)
    except (OSError, ValueError, ImportError):
        pass
    return hinweise
