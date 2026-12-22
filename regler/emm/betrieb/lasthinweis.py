"""Hinweis „Lastautomatik ist aus: hätte … eingeschaltet“ für die Leiste der Oberfläche (Release-Plan R3.5/R4).

Die Lastautomatik kennt nur zwei Betriebsarten: an (schaltet die freigegebenen Lasten) und aus (schaltet nichts). Ist sie aus, rechnet sie trotzdem mit und die Oberfläche sagt,
was sie getan hätte: der jüngste Einschaltwunsch der letzten halben Stunde, mit Uhrzeit und Grund. Das ist nur ein Hinweis aus dem aktuellen Status (letzte Einträge):
Es wird nichts an Geräte gesendet und kein eigenes, dauerhaftes Protokoll geschrieben.
"""
import datetime
import time

from emm.kern import lastautomatik, lasttreiber

MAX_ALTER_S = 1800.0


def hinweis(daten, jetzt=None, max_alter_s=MAX_ALTER_S):
    """`{"stufe": "info", "text", "t"}` oder None (Automatik an, kein Status, Status veraltet oder kein Einschaltwunsch im Zeitraum)."""
    jetzt = time.time() if jetzt is None else jetzt
    if lasttreiber.konfig_lesen(daten)["aktiv"]:
        return None
    st = lastautomatik.status_lesen(daten)
    if not st or jetzt - st.get("stand", 0) > 120:
        return None
    ein = [e for e in st.get("ereignisse", []) if isinstance(e, dict) and e.get("art") == "EIN" and isinstance(e.get("t"), (int, float)) and 0 <= jetzt - e["t"] <= max_alter_s]
    if not ein:
        return None
    e = max(ein, key=lambda x: x["t"])
    uhr = datetime.datetime.fromtimestamp(e["t"]).strftime("%H:%M")
    grund = str(e.get("grund") or "").strip()
    text = "Lastautomatik ist aus: hätte %s eingeschaltet (%s%s)." % (e.get("last", "eine Last"), uhr, ", " + grund if grund else "")
    return {"stufe": "info", "text": text, "t": e["t"]}
