"""Was die Oberfläche dem Dienst `emm-eebus` mitgibt (Ein/Aus, SKI der Steuerbox, „Trennen“; der Dienst liest das laufend) und das gemeinsame Protokoll."""
import datetime
import json
import os
import time

from emm.kern import einspeisung, netzgrenze, speicherorte

PROTOKOLL = "eebus_lpc_"             # dieselben Tagesdateien, in die der Dienst schreibt
LEBT_S = 30.0


def melde(daten, art, **werte):
    """Eine Zeile ins Protokoll."""
    jetzt = datetime.datetime.now().astimezone()
    ordner = os.path.join(daten, "bericht")
    os.makedirs(ordner, exist_ok=True)
    with open(os.path.join(ordner, PROTOKOLL + jetzt.strftime("%Y-%m-%d") + ".jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(dict(werte, t=jetzt.isoformat(timespec="seconds"), art=art), ensure_ascii=False) + "\n")


def protokoll(daten, anzahl=None):
    """Protokollzeilen, älteste zuerst; `anzahl`: nur die letzten."""
    ordner = os.path.join(daten, "bericht")
    try:
        namen = sorted(n for n in os.listdir(ordner) if n.startswith(PROTOKOLL) and n.endswith(".jsonl"))
    except OSError:
        return []
    erg = []
    for n in reversed(namen):
        teil = []
        try:
            with open(os.path.join(ordner, n), "r", encoding="utf-8") as f:
                for zeile in f:
                    try:
                        x = json.loads(zeile)
                    except ValueError:
                        continue
                    if isinstance(x, dict):
                        teil.append(x)
        except OSError:
            continue
        erg = teil + erg
        if anzahl and len(erg) >= anzahl:
            return erg[-anzahl:]
    return erg


def dienst_lebt(daten, t=None):
    """Meldet sich `emm-eebus` gerade? Er schreibt auch ausgeschaltet seine Statusdatei."""
    try:
        stand = _lesen(speicherorte.status_lesepfad(daten, "eebus_lpc.json"))["stand"]
        return abs((time.time() if t is None else t) - stand) <= LEBT_S
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _pfad(daten, *teile):
    return os.path.join(daten, "konfig", *teile)


def _lesen(pfad):
    with open(pfad, "r", encoding="utf-8-sig") as f:
        d = json.load(f)
    if not isinstance(d, dict):
        raise ValueError
    return d


def _konfig_schreiben(daten, **neu):
    pfad = _pfad(daten, "eebus.json")
    try:
        k = _lesen(pfad) if os.path.exists(pfad) else {"an": False, "port": 4712, "failsafe_w": netzgrenze.ERSATZ_W}
    except (OSError, ValueError):
        raise ValueError("eebus.json ist nicht lesbar und wird nicht überschrieben")
    k.update(neu)
    k["failsafe_w"] = netzgrenze.ersatz_w(daten)
    k.update(_einspeisewerte(daten))
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".tmp", "w", encoding="utf-8") as f:
        json.dump(k, f, indent=1)
    speicherorte.ersetze(pfad + ".tmp", pfad)


def _einspeisewerte(daten):
    """Was der Dienst für LPP braucht; `einspeise_w` None = LPP nicht anbieten."""
    return {"einspeise_w": einspeisung.fest_grenze_w(daten)[0], "einspeise_nenn_w": sum(e["wp"] for e in einspeisung.erzeuger(daten))}


def failsafe_abgleichen(daten):
    """Nach Änderungen an der Geräteliste: den Ersatzwert für den Dienst neu eintragen."""
    pfad = _pfad(daten, "eebus.json")
    try:
        if not os.path.exists(pfad):
            return
        k = _lesen(pfad)
        soll = dict(_einspeisewerte(daten), failsafe_w=netzgrenze.ersatz_w(daten))
        if any(k.get(n) != w for n, w in soll.items()):
            _konfig_schreiben(daten)
    except (OSError, ValueError):
        pass                                        # kaputte Datei bleibt unangetastet


def ski_setzen(daten, ski):
    """SKI der Steuerbox eintragen (Leerzeichen und Doppelpunkte sind erlaubt)."""
    rein = "".join(str(ski or "").split()).replace(":", "").replace("-", "").lower()
    if len(rein) != 40 or any(c not in "0123456789abcdef" for c in rein):
        raise ValueError("Die SKI besteht aus 40 Zeichen, nur 0 bis 9 und a bis f")
    _konfig_schreiben(daten, ski_steuerbox=rein)
    melde(daten, "ski_gespeichert", ski=rein)


def schalten(daten, an):
    """Empfang ein- oder ausschalten. Einschalten nur, wenn der Dienst läuft, sonst gälte dauerhaft der Ersatzwert."""
    if not isinstance(an, bool):
        raise ValueError("an: Ja oder Nein erwartet")
    if an and not dienst_lebt(daten):
        raise ValueError("Der Dienst emm-eebus läuft auf diesem Gerät nicht")
    _konfig_schreiben(daten, an=an)
    melde(daten, "schalter", an=an)


def trennen(daten):
    """Eingetragene und per QR gekoppelte Steuerbox vergessen."""
    if os.path.exists(_pfad(daten, "eebus.json")):
        _konfig_schreiben(daten, ski_steuerbox="")
    if os.path.exists(_pfad(daten, "eebus", "kopplung.json")):
        with open(_pfad(daten, "eebus", "trennen"), "w"):
            pass
    melde(daten, "trennen")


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
