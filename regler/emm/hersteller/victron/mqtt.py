"""Batteriewerte eines Victron GX, für die die Modbus-Registerliste nichts hat (installierte Kapazität, Ladestand des BMS): über den MQTT-Server des GX, nur lesend.
Themen `N/<Portal>/battery/<Instanz>/<Pfad>`, Nutzlast `{"value": ...}`; der GX sendet erst nach `R/<Portal>/keepalive`. Die Instanz ist die Unit-Id des Akkus (siehe `gx`).
Ohne MQTT am GX (aus, oder mit Passwort) bleibt alles wie bisher: leeres Ergebnis, nie ein Fehler nach außen."""
import json
import time

from emm.transport import mqtt_lesen

PORT = 1883
ABSTAND_S = 60.0               # so oft wird gelesen (jede Aufforderung lässt den GX alles neu senden, öfter lohnt nicht)
ABSTAND_FEHLER_S = 60.0
WARTEN_S = 5.0
NENNSPANNUNG_ZELLE_V = 3.2     # LiFePO4
LADESCHLUSS_ZELLE_V = (3.4, 3.65)    # nur in diesem Bereich je Zelle wird LiFePO4 angenommen; sonst wird keine kWh-Zahl gebildet
PFADE = {"InstalledCapacity": "installiert_ah", "ConsumedAmphours": "entnommen_ah", "SocBms": "soc_bms", "System/NrOfCellsPerBattery": "zellen",
         "Info/MaxChargeVoltage": "ladeschluss_v", "System/MinCellVoltage": "zelle_min_v", "System/MaxCellVoltage": "zelle_max_v",
         "System/MinVoltageCellId": "zelle_min", "System/MaxVoltageCellId": "zelle_max", "System/MinCellTemperature": "temp_min_c",
         "System/MaxCellTemperature": "temp_max_c", "System/NrOfModulesBlockingCharge": "sperrt_laden", "System/NrOfModulesBlockingDischarge": "sperrt_entladen"}
TEXTE = ("zelle_min", "zelle_max")
_cache = {}


def _wert(name, nutzlast):
    try:
        w = json.loads(nutzlast.decode("utf-8"))["value"]
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        return None
    if name in TEXTE:
        return w[:12] if isinstance(w, str) else None
    return float(w) if isinstance(w, (int, float)) and not isinstance(w, bool) else None


def installiert_kwh(installiert_ah, zellen, ladeschluss_v):
    """Ah × Zellenzahl × 3,2 V, nur wenn alles gelesen ist und die Ladeschlussspannung je Zelle zu LiFePO4 passt; sonst `None` (nichts wird geraten)."""
    if not installiert_ah or not zellen or not ladeschluss_v or installiert_ah <= 0 or zellen <= 0:
        return None
    if not LADESCHLUSS_ZELLE_V[0] <= ladeschluss_v / zellen <= LADESCHLUSS_ZELLE_V[1]:
        return None
    return round(installiert_ah * zellen * NENNSPANNUNG_ZELLE_V / 1000.0, 2)


def lese(host, instanz, port=PORT, warten_s=WARTEN_S):
    """Einmal lesen: die Werte aus `PFADE` und `installiert_kwh`, nur die gelieferten."""
    werte = {}
    with mqtt_lesen.Verbindung(host, port) as v:
        v.abonniere("N/+/system/0/Serial")
        portal = next((t.split("/")[1] for t, _ in v.nachrichten(warten_s)), None)
        if not portal:
            return {}
        v.abonniere(*["N/%s/battery/%d/%s" % (portal, instanz, p) for p in PFADE])
        v.sende("R/%s/keepalive" % portal)
        for thema, nutzlast in v.nachrichten(warten_s):
            name = PFADE.get("/".join(thema.split("/")[4:]))
            w = _wert(name, nutzlast) if name else None
            if w is not None:
                werte[name] = w
                if len(werte) == len(PFADE):
                    break
    kwh = installiert_kwh(werte.get("installiert_ah"), werte.get("zellen"), werte.get("ladeschluss_v"))
    if kwh is not None:
        werte["installiert_kwh"] = kwh
    return werte


def zusatz(host, instanz, jetzt=None):
    """Wie `lese`, zwischengespeichert; bei jedem Fehler `{}`."""
    jetzt = time.monotonic() if jetzt is None else jetzt
    eintrag = _cache.get((host, instanz))
    if eintrag and jetzt < eintrag[0]:
        return eintrag[1]
    try:
        werte = lese(host, instanz)
    except (OSError, mqtt_lesen.MqttFehler, ValueError, IndexError):
        werte = {}
    _cache[(host, instanz)] = (jetzt + (ABSTAND_S if werte else ABSTAND_FEHLER_S), werte)
    return werte
