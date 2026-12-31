"""Was der Betreiber rund um die Netzbegrenzung jetzt wissen muss, als kurze Sätze für die Oberfläche. Nur lesen.
Stufen: „stoerung“ (etwas geht nicht), „hinweis“ (läuft wie vorgesehen, aber gerade wichtig)."""
import datetime
import glob
import json
import os
import time

from emm.kern import akkupflege, akkuwerte, eebus_konfig, lastautomatik, netzgrenze, netzprobe, netzschalten, speicherorte

SEIT_FEHLSCHLAG_S = 3600.0


def _lies(daten, ordner, name):
    try:
        with open(os.path.join(daten, ordner, name), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _uhr(t):
    return datetime.datetime.fromtimestamp(t).strftime("%d.%m. %H:%M")


def _seit(daten, zustand):
    """Beginn des jetzigen Zustands aus dem Protokoll des Dienstes, sonst None."""
    for x in reversed(eebus_konfig.protokoll(daten, 200)):
        if x.get("art") == "zustand":
            if (x.get("status") or {}).get("zustand") != zustand:
                return None
            try:
                return datetime.datetime.fromisoformat(x["t"]).timestamp()
            except (KeyError, ValueError, TypeError):
                return None
    return None


def aktuell(daten, t=None):
    t = time.time() if t is None else t
    erg = []

    def melde(stufe, text):
        erg.append({"stufe": stufe, "text": text})

    an = _lies(daten, "konfig", "eebus.json").get("an") is True
    if an:
        if not eebus_konfig.dienst_lebt(daten, t):
            melde("stoerung", "Der EEBUS-Dienst läuft nicht. Vorgaben des Netzbetreibers kommen nicht an, es gilt der Ersatzwert.")
        else:
            ordner, datei = os.path.split(speicherorte.status_lesepfad(daten, netzgrenze.QUELLEN["eebus"]))
            zustand = _lies(daten, ordner, datei).get("zustand")
            if zustand in ("failsafe", "autonom"):
                seit = _seit(daten, zustand)
                melde("stoerung", "Keine Verbindung zur Steuerbox%s%s." % ("" if seit is None else " seit " + _uhr(seit),
                                                                       ", es gilt der Ersatzwert" if zustand == "failsafe" else ""))
    probe = netzprobe.stand(daten, t)
    if probe:
        melde("hinweis", "Probe-Begrenzung auf %d W läuft bis %s Uhr." % (probe["grenze_w"], datetime.datetime.fromtimestamp(probe["bis"]).strftime("%H:%M")))
    grenze, quellen = netzgrenze.grenze_lesen(daten, t)
    if grenze is not None and any(q["quelle"] != "probe" and q["grenze_w"] is not None for q in quellen):
        melde("hinweis", "Der Netzbetreiber begrenzt: höchstens %d W Bezug für steuerbare Geräte (eigener Strom zählt nicht mit)." % grenze)
    aus = [m.get("name", "?") for m in netzschalten.gemerkt(daten).values()]
    if aus:
        melde("hinweis", "Wegen der Begrenzung ausgeschaltet: %s." % ", ".join(aus))
    if netzschalten.eingeschaltet(daten) and netzgrenze.geraete_lesen(daten)[0]:
        st = lastautomatik.status_lesen(daten)
        if st is None or st.get("veraltet"):
            melde("stoerung", "Die Lastautomatik läuft nicht. Bei einer Begrenzung wird nichts geschaltet.")
    fehl = {}
    for x in netzschalten.protokoll(daten):
        if x.get("art") in ("AUS", "WIEDER_EIN") and t - x.get("t", 0) <= SEIT_FEHLSCHLAG_S:
            fehl[x.get("name", "?")] = x                                 # nur der letzte Befehl je Gerät zählt
    for name, x in sorted(fehl.items()):
        if not x.get("ok"):
            melde("stoerung", "%s ließ sich um %s nicht %s." % (name, _uhr(x["t"]), "ausschalten" if x["art"] == "AUS" else "wieder einschalten"))
    if speicherorte.ist_standard(daten) and os.path.isdir("/run/systemd/system") and not os.path.isdir(speicherorte.STATUS_RAM):
        melde("hinweis", "Der Ordner für Statusdateien im Arbeitsspeicher fehlt (%s), sie werden auf die SD-Karte geschrieben. Ein Neustart des Geräts legt ihn an." % speicherorte.STATUS_RAM)
    ordner = [os.path.join(daten, "bericht")] + ([speicherorte.STATUS_RAM] if speicherorte.ist_standard(daten) else [])
    namen = {os.path.basename(p) for o in ordner for p in glob.glob(os.path.join(glob.escape(o), "meldungen_*.json"))}
    for name in sorted(namen):                                                        # Überwachungen der Geräte-Dienste
        d = _lies(daten, *os.path.split(speicherorte.status_lesepfad(daten, name)))
        if t - d.get("t", 0) <= 180:
            erg.extend(m for m in d.get("meldungen") or [] if isinstance(m, dict) and m.get("text"))
    pflege = akkupflege.zeichen(daten, t)
    knopf = "start" if pflege["schaltbar"] and not (pflege["laedt"] or pflege["von_hand"]) else None
    for text in akkuwerte.hinweise(daten, t):                                          # steht zusätzlich am Akku selbst (Übersicht)
        melde("hinweis", text)
    if pflege["laedt"]:
        melde("hinweis", "Akkupflege: Der Akku wird aus dem Netz ganz vollgeladen.")
    elif pflege["gesperrt_bis"]:
        melde("hinweis", "Akkupflege: Entladen gesperrt. Die Sonne hat bis %s Zeit, den Akku vollzumachen, sonst lädt EMM aus dem Netz."
              % datetime.datetime.fromtimestamp(pflege["gesperrt_bis"]).strftime("%d.%m. %H:%M"))
        if knopf:                                                                       # nicht abwarten müssen: direkt aus dem Netz
            erg[-1]["vollladen"] = knopf
    if pflege["von_hand"]:
        if not (pflege["laedt"] or pflege["gesperrt_bis"]):
            melde("hinweis", "Akkupflege: Vollladen angefordert.")
        erg[-1]["vollladen"] = "stopp"
    if pflege["abgebrochen"]:
        melde("hinweis", "Akkupflege: Vollladen abgebrochen (%s)." % pflege["abgebrochen"])
    return erg
