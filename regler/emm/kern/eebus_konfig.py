"""Was die Oberfläche dem Dienst `emm-eebus` mitgibt: SKI der Steuerbox und „Trennen“. Der Dienst liest beides laufend."""
import json
import os


def _pfad(daten, *teile):
    return os.path.join(daten, "konfig", *teile)


def _lesen(pfad):
    with open(pfad, "r", encoding="utf-8-sig") as f:
        d = json.load(f)
    if not isinstance(d, dict):
        raise ValueError
    return d


def _konfig_schreiben(daten, ski):
    pfad = _pfad(daten, "eebus.json")
    try:
        k = _lesen(pfad) if os.path.exists(pfad) else {"an": False, "port": 4712, "failsafe_w": 4200}
    except (OSError, ValueError):
        raise ValueError("eebus.json ist nicht lesbar und wird nicht überschrieben")
    k["ski_steuerbox"] = ski
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".tmp", "w", encoding="utf-8") as f:
        json.dump(k, f, indent=1)
    os.replace(pfad + ".tmp", pfad)


def ski_setzen(daten, ski):
    """SKI der Steuerbox eintragen (Leerzeichen und Doppelpunkte sind erlaubt)."""
    rein = "".join(str(ski or "").split()).replace(":", "").replace("-", "").lower()
    if len(rein) != 40 or any(c not in "0123456789abcdef" for c in rein):
        raise ValueError("Die SKI besteht aus 40 Zeichen, nur 0 bis 9 und a bis f")
    _konfig_schreiben(daten, rein)


def trennen(daten):
    """Eingetragene und per QR gekoppelte Steuerbox vergessen."""
    if os.path.exists(_pfad(daten, "eebus.json")):
        _konfig_schreiben(daten, "")
    if os.path.exists(_pfad(daten, "eebus", "kopplung.json")):
        with open(_pfad(daten, "eebus", "trennen"), "w"):
            pass


def kopplung(daten):
    """Die per QR gekoppelte Steuerbox oder None."""
    if os.path.exists(_pfad(daten, "eebus", "trennen")):
        return None
    try:
        return _lesen(_pfad(daten, "eebus", "kopplung.json"))
    except (OSError, ValueError):
        return None


def qr(daten):
    """QR-Text, -Bild und eigene SKI, wie der Dienst sie abgelegt hat, sonst None. Enthält das Geheimnis."""
    try:
        return _lesen(_pfad(daten, "eebus", "qr.json"))
    except (OSError, ValueError):
        return None
