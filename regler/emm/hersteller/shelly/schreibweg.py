"""Schaltaufträge für Shelly (HTTP-RPC) im HTTP-Kommunikator (Plan, Abschnitt 8, Phase S4).

Der Kommunikator (`betrieb/kommunikator_http.py`) kennt keinen Hersteller; er lädt dieses Modul über `treiber = "shelly"` und ruft `auftrag(art, parameter, k)`.
Art `schalten`: `Switch.Set` auf genau einer Last der Geräteliste (`konfig/lasten.json`), optional mit Auto-Aus im Gerät (`toggle_after`).
Parameter: `an` (true/false), `auto_aus_s` (ganze Sekunden 1 bis 86400, nur beim Einschalten; das Gerät schaltet danach selbst wieder aus, auch ohne den Pi).

Sicherheit (im Code festgelegt):
  * nur Geräte der Art `last` (aus `lasten.json` übernommene Lasten); Erzeuger werden nie geschaltet
  * genau ein Befehl `Switch.Set`, keine anderen Schreibbefehle, keine Wiederholung bei einem Fehler
  * höchstens `MAX_PRO_MINUTE` Schaltbefehle je Last und Minute (Schutz vor Endlosschleifen, die ein Relais zerstören würden)
  * danach wird der Zustand zurückgelesen (`Switch.GetStatus`); stimmt er nicht, ist der Auftrag fehlgeschlagen
  * jeder Befehl steht in `bericht/schalten_<Tag>.jsonl` (Name der Last, nie die Adresse)
"""
import collections
import datetime
import json
import os
import threading

ART_SCHALTEN = "schalten"
ARTEN = (ART_SCHALTEN,)
MAX_PRO_MINUTE = 40
AUTO_AUS_MAX_S = 86400
_schloss = threading.Lock()
_zeiten = collections.defaultdict(lambda: collections.deque(maxlen=200))        # Last -> Zeiten der letzten Schaltbefehle (nur im Speicher)


def _protokoll(k, name, an, auto_aus_s, ok, was_on, fehler):
    try:
        ordner = os.path.join(k.daten, "bericht")
        os.makedirs(ordner, exist_ok=True)
        t = k.jetzt()
        zeile = {"t": datetime.datetime.fromtimestamp(t).isoformat(timespec="seconds"), "ts": round(t, 3), "last": name, "an": an, "auto_aus_s": auto_aus_s,
                 "von": str(k.von), "ok": ok, "was_on": was_on}
        if fehler:
            zeile["fehler"] = fehler
        with open(os.path.join(ordner, "schalten_%s.jsonl" % zeile["t"][:10]), "a", encoding="utf-8") as f:
            f.write(json.dumps(zeile, ensure_ascii=False) + "\n")
    except OSError:
        pass                                                  # das Protokoll darf das Schalten (vor allem das Ausschalten) nicht verhindern


def schalten(parameter, k):
    g = k.geraet
    if g.get("art") != "last":
        return {"ok": False, "fehler": "nur Lasten werden geschaltet (Gerät ist %s)" % g.get("art")}
    an = parameter.get("an")
    if not isinstance(an, bool):
        return {"ok": False, "fehler": "an muss true oder false sein"}
    auto = parameter.get("auto_aus_s")
    if auto is not None:
        if isinstance(auto, bool) or not isinstance(auto, int) or not 1 <= auto <= AUTO_AUS_MAX_S:
            return {"ok": False, "fehler": "auto_aus_s muss eine ganze Zahl von 1 bis %d sein" % AUTO_AUS_MAX_S}
        if not an:
            return {"ok": False, "fehler": "auto_aus_s gibt es nur beim Einschalten"}
    t = k.jetzt()
    with _schloss:
        z = _zeiten[g["schluessel"]]
        if len([x for x in z if t - x < 60.0]) >= MAX_PRO_MINUTE:
            _protokoll(k, g["name"], an, auto, False, None, "Schaltlimit: mehr als %d Befehle pro Minute" % MAX_PRO_MINUTE)
            return {"ok": False, "fehler": "Schaltlimit: mehr als %d Befehle pro Minute für diese Last" % MAX_PRO_MINUTE}
        z.append(t)                                           # vor dem Senden gezählt
    pfad = "/rpc/Switch.Set?id=%d&on=%s" % (g["ausgang"], "true" if an else "false")
    if an and auto:
        pfad += "&toggle_after=%d" % auto
    try:
        antwort = k.get(g["ip"], pfad, k.timeout)
    except Exception as e:
        _protokoll(k, g["name"], an, auto, False, None, "%s: %s" % (getattr(e, "art", type(e).__name__), e))
        return {"ok": False, "fehler": "%s: %s" % (getattr(e, "art", type(e).__name__), e)}
    was_on = antwort.get("was_on") if isinstance(antwort, dict) else None
    try:
        st = k.get(g["ip"], "/rpc/Switch.GetStatus?id=%d" % g["ausgang"], k.timeout)
        output = st.get("output") if isinstance(st, dict) else None
    except Exception:
        output = None
    if output is not None and output != an:
        _protokoll(k, g["name"], an, auto, False, was_on, "Zustand nach dem Befehl: %s" % output)
        return {"ok": False, "fehler": "Zustand nach dem Befehl ist %s, erwartet %s" % (output, an), "was_on": was_on, "output": output}
    _protokoll(k, g["name"], an, auto, True, was_on, None)
    return {"ok": True, "was_on": was_on, "output": output, "ergebnis": "%s%s" % ("an" if an else "aus", " mit Auto-Aus %d s" % auto if an and auto else "")}


def auftrag(art, parameter, k):
    """Einstieg für den HTTP-Kommunikator. `k` hat: geraet (Eintrag der Geräteliste), get(ip, pfad, timeout), timeout, daten, von, jetzt, schlaf."""
    if art == ART_SCHALTEN:
        return schalten(parameter or {}, k)
    return {"ok": False, "fehler": "unbekannte Art %r für Shelly (bekannt: %s)" % (art, ", ".join(ARTEN))}
