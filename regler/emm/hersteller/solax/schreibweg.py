"""Schreibaufträge für SolaX-Wechselrichter (Kommunikator, Phase 4: Uhr stellen).

Der Kommunikator (`betrieb/kommunikator.py`) kennt keinen Hersteller. Er lädt dieses Modul über den Namen `treiber = "solax"` der Konfiguration und ruft
`auftrag(art, parameter, k)` auf. Hier steht, WAS an ein SolaX-Gerät gesendet wird: Telegramme, Entsperren, Prüfung beim Hybrid, die Schreibgrenzen.
Der Kommunikator liefert den Bus, die Adresse und den Datenordner; jeder Schreibvorgang geht durch `kern/schreiblimit.py` (Whitelist, Tageslimit, Protokoll).

Arten in dieser Fassung: `regel` (Fernsteuerung, siehe unten), `einstellung` (Hybrid, Self Use: Min SOC, Netzladen, Laden bis) und `uhr_stellen` (Parameter `erzwingen` = auch bei kleiner Abweichung des Hybrid, `schwelle_s`, Vorgabe 5).
Ablauf wie der Tagesdienst `poller/uhr_taeglich.py` (der Vorläufer, bis Phase 6 daneben bestehen bleibt):
  * Hybrid: Uhr lesen (FC3 0x0085), nur bei mehr als `schwelle_s` Sekunden Abweichung stellen, danach prüfen. PRO und MIC: Uhr nicht lesbar, immer stellen.
  * zuerst OHNE Entsperren; lehnt das Gerät mit einer Ausnahme ab, genau einmal entsperren (FC6) und genau einmal wiederholen.
  * Das Telegramm entsteht unmittelbar vor dem Senden (Fehler vom 2026-12-18: eine früh berechnete Zielzeit ließ die Uhr nachgehen).
"""
import datetime
import os
import struct
import time
import tomllib

from emm.hersteller.solax import telegramme
from emm.kern import profilsuche, schreiblimit
from emm.transport.rs485 import BusFehler, crc16

ART_UHR = "uhr_stellen"
ART_REGEL = "regel"
ART_EINSTELLUNG = "einstellung"
ART_SCHUTZ = "schutz"
ARTEN = (ART_REGEL, ART_EINSTELLUNG, ART_UHR, ART_SCHUTZ)
# Ausfallschutz des MIC (MIC-Protokoll V4.0: Schreiben FC6 auf 0x1808/0x1809, Lesen FC3 0x037B/0x037C; DataHub-Handbuch: Abschaltung innerhalb von 10 s).
SCHUTZ_LESEN = 0x037B
SCHUTZ_AB, SCHUTZ_WIEDER = 0x1808, 0x1809
# Hybrid und PRO: RS485-Funktion (Protokoll V1.02, 485CommFunSelect: Schreiben 0x008F, Lesen 0x013E). Im Modus DataHub gingen beide am 2026-11-29 nach etwa 60 s
# ohne DataHub auf Fehler (0x0043 = 8 DataHubComErr, RunMode 3, AC 0 W). Ob die Abfrage durch EMM als Verbindung zählt, ist noch nicht geprüft.
FUNKTION_SCHREIBEN, FUNKTION_LESEN = 0x008F, 0x013E
FUNKTION_MODBUS, FUNKTION_DATAHUB = 0, 2
# Einstellungen des Hybrid (SolaX-Protokoll G4 V3.29): Schreibadressen (FC6) und Leseadresse zur Kontrolle sind GETRENNT (am 2026-12-16 an der Anlage geprüft).
EINSTELLUNGEN = {                                               # Name -> (Schreibregister, kleinster, größter Wert, Index in `gelesen_zerlegen`)
    "min_soc": (0x0061, 10, 100, 0),
    "netzladen": (0x0062, 0, 1, 1),
    "laden_bis": (0x0063, 10, 100, 2),
}
EINSTELLUNG_LESEN = 0x0093                                      # 0x0093 (Min SOC oben, Netzladen unten) und 0x0094 (Laden bis), nur lesen
HALTEN_S = 2.5                                                  # Erneuerung der Vorgabe (Hybrid und PRO fallen nach 5 s Zeitüberwachung zurück)
# Über den Netzwerkstick liegt zwischen zwei Anfragen eine Pause (die Cloud liest mit): seltener erneuern, sonst bliebe keine Zeit zum Lesen. Dazu muss das Gerät länger
# auf die nächste Vorgabe warten. Protokoll V3.29: „Time_of_Duration“ (0x0082) in Sekunden, „RemoteCtrlTimeOut“ (0x0088) 4 bis 65535 s. Über den Stick noch an keinem Gerät erprobt.
NETZ_HALTEN_S = 8.0
NETZ_HALTEN_MIC_S = 15.0                                        # der MIC behält die Begrenzung ohnehin
NETZ_DAUER_S, NETZ_TIMEOUT_S = 30, 20
REGEL_REGISTER = {"hybrid": 0x007C, "pro": 0x007C, "mic": 0x1800}
ENTSPERR_WERT = 0x1AD4
UHR_FELDER = ("sekunde", "minute", "stunde", "tag", "monat", "jahr_2")
PROFIL_DATEI = {"hybrid": "solax-x3-hybrid-g4.schreiben.toml", "pro": "solax-x3-hyb-g4-pro.schreiben.toml", "mic": "solax-x3-mic-g2.schreiben.toml"}
GERAETE_FEST = {                                                # Rückfall, wenn das Schreibprofil fehlt oder unbrauchbar ist (wie `poller/rs485_uhr.py`)
    "pro": {"uhr": 0x0000, "entsperr": 0x0000, "limit_uhr": 0x0000, "limit_entsperr": 0x10000},
    "mic": {"uhr": 0x1015, "entsperr": 0x0600, "limit_uhr": 0x1015, "limit_entsperr": 0x10600},
    "hybrid": {"uhr": 0x0000, "entsperr": 0x0000, "limit_uhr": 0x0000, "limit_entsperr": 0x10000, "lesen": 0x0085},
}
SCHWELLE_S = 5.0


class SchreibwegFehler(Exception):
    pass


def uhr_angaben(art):
    """Uhr- und Entsperr-Register für `art` (hybrid, pro, mic): aus `<profil>.schreiben.toml`, sonst fest. Streng geprüft wie bei `rs485_uhr.py`."""
    if art not in GERAETE_FEST:
        raise SchreibwegFehler("unbekannte Geräteart %r (hybrid, pro, mic)" % (art,))
    for ordner in profilsuche.SUCHE:
        pfad = os.path.join(ordner, PROFIL_DATEI[art]) if ordner else None
        if not (pfad and os.path.exists(pfad)):
            continue
        try:
            with open(pfad, "rb") as f:
                t = tomllib.load(f)["schreiben"]
            u, e = t["uhr"], t["entsperren"]
            if t["geraet"] != art or u["fc"] != 16 or e["fc"] != 6 or sorted(u["felder"]) != sorted(UHR_FELDER) or len(u["felder"]) != 6:
                raise ValueError("Angaben passen nicht")
            for k in (u["start"], e["register"], e["wert"]):
                if not isinstance(k, int) or isinstance(k, bool) or not 0 <= k <= 0xFFFF:
                    raise ValueError("Zahl außerhalb 0 bis 65535")
            r = {"uhr": u["start"], "entsperr": e["register"], "limit_uhr": int(u["limit_schluessel"], 0), "limit_entsperr": int(e["limit_schluessel"], 0),
                 "felder": list(u["felder"]), "entsperr_wert": e["wert"]}
            if "lesen_start" in u:
                r["lesen"] = u["lesen_start"]
            return r
        except Exception:
            break                                                # unbrauchbares Profil: fester Rückfall
    return dict(GERAETE_FEST[art], felder=list(UHR_FELDER), entsperr_wert=ENTSPERR_WERT)


def _rahmen(nutz):
    return nutz + crc16(nutz).to_bytes(2, "little")


def uhr_rahmen(angaben, adresse, zeit):
    """FC16 mit 6 Registern: Sekunde, Minute, Stunde, Tag, Monat, Jahr (zweistellig), jeweils als 16-Bit-Wert."""
    alle = {"sekunde": zeit.second, "minute": zeit.minute, "stunde": zeit.hour, "tag": zeit.day, "monat": zeit.month, "jahr_2": zeit.year % 100}
    werte = [alle[n] for n in angaben["felder"]]
    return _rahmen(struct.pack(">BBHHB", adresse, 16, angaben["uhr"], 6, 12) + b"".join(struct.pack(">H", w) for w in werte))


def entsperr_rahmen(angaben, adresse):
    return _rahmen(struct.pack(">BBHH", adresse, 6, angaben["entsperr"], angaben["entsperr_wert"]))


def hybrid_abweichung_s(regs, jetzt):
    """Uhr des Hybrid (Register ab 0x0085) minus Ortszeit des Pi in Sekunden; None bei unsinnigen Werten."""
    if not regs or len(regs) < 6:
        return None
    s, mi, h, d, mo, j = regs[:6]
    try:
        t = datetime.datetime(2000 + j, mo, d, h, mi, s)
    except ValueError:
        return None
    return (t - jetzt).total_seconds()


def _uhr_lesen(k, angaben):
    if "lesen" not in angaben:
        return None
    try:
        return k.bus.lesen(k.adresse, 3, angaben["lesen"], 6)
    except BusFehler:
        return None


def uhr_stellen(parameter, k):
    """Gibt ein Ergebnis-Dict zurück (`ok`, `ergebnis`, ...). Wirft nur bei einem Fehler der Schnittstelle selbst (OSError)."""
    angaben = uhr_angaben(k.art)
    erg = {"ok": False}
    jetzt = k.jetzt
    if k.art == "hybrid":
        abw0 = hybrid_abweichung_s(_uhr_lesen(k, angaben), datetime.datetime.fromtimestamp(jetzt()))
        erg["abweichung_vorher_s"] = abw0
        schwelle = float(parameter.get("schwelle_s", SCHWELLE_S))
        if not parameter.get("erzwingen") and abw0 is not None and abs(abw0) <= schwelle:
            erg.update(ok=True, ergebnis="nicht nötig", geschrieben=False)
            return erg
    try:
        schreiblimit.erlaube(k.daten, k.art, angaben["limit_uhr"], None, quelle="kommunikator:" + str(k.von))
    except Exception as ex:
        erg["ergebnis"] = "Schreiblimit: %s" % ex
        return erg
    entsperrt = False
    try:
        try:
            k.bus.schreiben(k.adresse, uhr_rahmen(angaben, k.adresse, datetime.datetime.fromtimestamp(jetzt())))   # Telegramm erst jetzt bauen
        except BusFehler as e:
            if not e.ausnahme:
                raise
            try:
                schreiblimit.erlaube(k.daten, k.art, angaben["limit_entsperr"], angaben["entsperr_wert"], quelle="kommunikator:" + str(k.von))
            except Exception as ex:
                erg["ergebnis"] = "Schreiblimit Entsperren: %s" % ex
                return erg
            k.bus.schreiben_fc6(k.adresse, entsperr_rahmen(angaben, k.adresse))
            entsperrt = True
            k.schlaf(0.4)
            k.bus.schreiben(k.adresse, uhr_rahmen(angaben, k.adresse, datetime.datetime.fromtimestamp(jetzt())))
    except BusFehler as e:
        erg["ergebnis"] = "Fehler: %s" % e
        erg["geschrieben"] = False
        return erg
    erg.update(ok=True, geschrieben=True, entsperrt=entsperrt)
    if k.art == "hybrid":
        k.schlaf(2.0)
        abw1 = hybrid_abweichung_s(_uhr_lesen(k, angaben), datetime.datetime.fromtimestamp(jetzt()))
        erg["abweichung_nachher_s"] = abw1
        erg["ergebnis"] = "gestellt, Abweichung nachher %s s" % ("?" if abw1 is None else "%.0f" % abw1)
    else:
        erg["ergebnis"] = "gestellt (Bestätigung erhalten, Uhr nicht lesbar)"
    return erg


def einstellung_rahmen(adresse, register, wert):
    """FC6 auf genau eines der drei Einstellungsregister (0x0061 bis 0x0063)."""
    if register not in [e[0] for e in EINSTELLUNGEN.values()]:
        raise ValueError("Register 0x%04X nicht erlaubt" % register)
    return _rahmen(struct.pack(">BBHH", adresse, 6, register, wert))


def einstellung_gelesen(regs):
    """Aus den Registern 0x0093/0x0094: (Min SOC, Netzladen, Laden bis)."""
    return regs[0] >> 8, regs[0] & 0xFF, regs[1]


def _einstellung_lesen(k):
    for _ in range(3):
        try:
            return k.bus.lesen(k.adresse, 3, EINSTELLUNG_LESEN, 2)
        except BusFehler:
            k.schlaf(0.4)
    return None


def einstellung(parameter, k):
    """Eine Einstellung des Hybrid setzen. Parameter: `name` (min_soc, netzladen, laden_bis), `wert`, optional `auch_gleich` (Gleichwert-Test: schreibt den gelesenen Wert
    zurück) und `mit_entsperren` (genau einmal vorher entsperren). Ablauf wie `poller/rs485_einstellung.py`: lesen, bei gleichem Wert nichts senden, Schreiblimit, ein Befehl
    ohne Wiederholung, Rücklesen bis zu 4 s. Bei Fehler, Ausnahme oder fehlender Bestätigung Abbruch ohne weiteren Versuch."""
    erg = {"ok": False}
    if k.art != "hybrid":
        erg["fehler"] = "einstellung gibt es nur für den Hybrid (Gerät ist %s)" % k.art
        return erg
    name = parameter.get("name")
    if name not in EINSTELLUNGEN:
        erg["fehler"] = "name muss min_soc, netzladen oder laden_bis sein"
        return erg
    register, kleinster, groesster, index = EINSTELLUNGEN[name]
    wert = parameter.get("wert")
    if isinstance(wert, bool) or not isinstance(wert, int) or not kleinster <= wert <= groesster:
        erg["fehler"] = "wert für %s muss eine ganze Zahl von %d bis %d sein" % (name, kleinster, groesster)
        return erg
    vorher = _einstellung_lesen(k)
    if vorher is None:
        erg["fehler"] = "Gerät antwortet vor dem Schreiben nicht, es wird nichts gesendet"
        return erg
    aktuell = einstellung_gelesen(vorher)[index]
    erg.update(vorher=aktuell, register="0x%04X" % register)
    if aktuell == wert and not parameter.get("auch_gleich"):
        erg.update(ok=True, geschrieben=False, ergebnis="steht schon so (%d)" % wert)
        return erg
    von = "kommunikator:" + str(k.von)
    try:
        schreiblimit.erlaube(k.daten, "hybrid", register, wert, quelle=von)
    except Exception as ex:
        erg.update(ergebnis="Schreiblimit: %s" % ex, fehler="Schreiblimit: %s" % ex, geschrieben=False)
        return erg
    angaben = uhr_angaben("hybrid")
    try:
        if parameter.get("mit_entsperren"):
            try:
                schreiblimit.erlaube(k.daten, "hybrid", angaben["limit_entsperr"], angaben["entsperr_wert"], quelle=von + " (Entsperren)")
            except Exception as ex:
                erg.update(ergebnis="Schreiblimit Entsperren: %s" % ex, fehler="Schreiblimit Entsperren: %s" % ex, geschrieben=False)
                return erg
            k.bus.schreiben_fc6(k.adresse, entsperr_rahmen(angaben, k.adresse))
            erg["entsperrt"] = True
            k.schlaf(0.3)
        k.bus.schreiben_fc6(k.adresse, einstellung_rahmen(k.adresse, register, wert))
    except BusFehler as e:
        erg.update(ergebnis="Fehler: %s" % e, fehler="Fehler: %s" % e, geschrieben=False)
        return erg
    erg["geschrieben"] = True
    nachher = None
    for _ in range(4):
        k.schlaf(1.0)
        nachher = _einstellung_lesen(k)
        if nachher and einstellung_gelesen(nachher)[index] == wert:
            break
    erg["nachher"] = None if not nachher else einstellung_gelesen(nachher)[index]
    if erg["nachher"] != wert:
        erg.update(fehler="gelesener Wert entspricht nicht dem Befehl (nachher %s)" % (erg["nachher"],), ergebnis="Warnung: gelesener Wert entspricht nicht dem Befehl")
        return erg
    erg.update(ok=True, ergebnis="%s: %d -> %d übernommen" % (name, aktuell, wert))
    return erg


def _regel_rahmen(art, adresse, parameter):
    """(Rahmen, Wert oder None bei frei). Wertebereiche prüft `telegramme` (Hybrid -2000..2000 W, PRO -5000..0 W oder 30, MIC 0..100 %)."""
    if parameter.get("frei"):
        rahmen = telegramme.mic_telegramm(adresse, 100) if art == "mic" else getattr(telegramme, art + "_telegramm")(adresse, 0, an=False)
        return rahmen, None
    if "wert" not in parameter:
        raise ValueError("regel braucht wert oder frei")
    w = parameter["wert"]
    if isinstance(w, bool) or not isinstance(w, (int, float)):
        raise ValueError("wert muss eine Zahl sein")
    if art == "mic":
        return telegramme.mic_telegramm(adresse, float(w)), w
    return getattr(telegramme, art + "_telegramm")(adresse, int(w)), w


def _regel_senden(k, rahmen, wiederholt):
    """Sendet einen Regelrahmen, bei fehlender Antwort einmal erneut (nicht bei einer Ausnahme des Geräts)."""
    for versuch in (1, 2):
        try:
            k.bus.schreiben(k.adresse, rahmen)
            return None
        except BusFehler as e:
            if e.ausnahme or versuch == 2 or wiederholt:
                return str(e)
            k.schlaf(0.3)


def _lesen(k, fc, start, anzahl):
    try:
        return k.bus.lesen(k.adresse, fc, start, anzahl)
    except BusFehler:
        return None


def _akku_beenden(k):
    """Schaltet die Akkuvorgabe ab, wenn das Gerät sie als Modus führt. Gibt None oder den Fehlertext zurück. Antwortet es nicht oder kennt es das
    Register nicht, wird nichts gesendet: ohne neuen Befehl endet der Modus nach `AKKU_WARTEZEIT_S` von selbst."""
    r = _lesen(k, 3, telegramme.AKKU_LESEN, 1)
    if not r or r[0] != telegramme.AKKU_MODUS:
        return None
    try:
        schreiblimit.erlaube(k.daten, "hybrid", telegramme.AKKU_REGISTER, None, quelle="kommunikator:" + str(k.von))
    except Exception as ex:
        return "Schreiblimit: %s" % ex
    return _regel_senden(k, telegramme.hybrid_akku_aus(k.adresse), False)


def akku_grenzen(k, block=None):
    """(Laden, Entladen) in Watt, wie es Gerät und Batterie gerade zulassen, oder None, wenn ein Wert fehlt. Kleinster Wert aus der Nennleistung des
    Wechselrichters (FC3 0x00BA) und Batteriespannung mal Strom, wobei der Strom der kleinere aus dem BMS (FC4 0x0024/0x0025) und der Einstellung am Gerät
    (FC3 0x0090/0x0091, geschrieben über 0x0024/0x0025) ist; alle Ströme und die Spannung in Zehnteln. Beim Entladen wird zusätzlich die PV-Leistung (FC4
    0x000A/0x000B) von der Nennleistung abgezogen: Akku und PV gehen über denselben Wechselrichter. Geschrieben wird hier nichts."""
    nenn = _lesen(k, 3, 0x00BA, 1)
    block = block or _lesen(k, 4, 0x0014, 9)
    bms, eingestellt = _lesen(k, 4, 0x0024, 2), _lesen(k, 3, 0x0090, 2)
    pv = _lesen(k, 4, 0x000A, 2)
    if not (nenn and block and bms and eingestellt and pv) or not nenn[0] or not block[0]:
        return None
    laden, entladen = (block[0] * min(bms[i], eingestellt[i]) // 100 for i in (0, 1))
    return min(nenn[0], laden), max(0, min(nenn[0] - sum(pv), entladen))


def _akku(parameter, k):
    """Akkuleistung direkt halten (`akku_w`: positiv = laden, negativ = entladen), unabhängig von der PV. Nur Hybrid. Mehr als `akku_grenzen` wird auf die Grenze
    gekürzt (bei jeder Erneuerung neu gerechnet, das BMS nimmt den Strom bei vollem oder kaltem Akku zurück). Beim Entladen gilt als Untergrenze
    der höhere Wert aus dem am Gerät eingestellten Min SOC und `soc_min`; geprüft wird bei jeder Erneuerung."""
    def nein(text):
        return {"ok": False, "fehler": text, "ergebnis": text}

    w, grenze = parameter.get("akku_w"), parameter.get("soc_min", 0)
    if k.art != "hybrid":
        return nein("akku_w gibt es nur für den Hybrid (Gerät ist %s)" % k.art)
    if "wert" in parameter:
        return nein("entweder wert oder akku_w, nicht beides")
    if isinstance(w, bool) or not isinstance(w, int) or isinstance(grenze, bool) or not isinstance(grenze, int) or not 0 <= grenze <= 100:
        return nein("akku_w muss eine ganze Zahl sein, soc_min eine von 0 bis 100")
    wiederholt = bool(getattr(k, "wiederholung", False))
    if not wiederholt:                                                  # die Protokollfassung ändert sich nicht während des Haltens
        fassung = _lesen(k, 3, 0x0082, 1)
        if not fassung or fassung[0] < 100:
            return nein("Protokollfassung %s, die Akkuvorgabe braucht 100 oder höher" % (fassung[0] if fassung else "nicht lesbar"))
    soll, block = w, None
    if w < 0:
        block, eingestellt = _lesen(k, 4, 0x0014, 9), _lesen(k, 3, EINSTELLUNG_LESEN, 2)
        if not block or not eingestellt:
            return nein("Ladestand oder Min SOC nicht lesbar, es wird nicht entladen")
        unten = max(grenze, einstellung_gelesen(eingestellt)[0])
        if block[8] <= unten:
            return nein("Ladestand %d %% ist an der Untergrenze %d %%, es wird nicht entladen" % (block[8], unten))
    if w:
        grenzen = akku_grenzen(k, block)
        if grenzen is None:
            return nein("Lade- und Entladegrenze nicht lesbar, es wird nichts gesendet")
        soll = min(w, grenzen[0]) if w > 0 else max(w, -grenzen[1])
    rahmen = telegramme.hybrid_akku_telegramm(k.adresse, soll)
    try:
        schreiblimit.erlaube(k.daten, "hybrid", telegramme.AKKU_REGISTER, None, quelle="kommunikator:" + str(k.von))
    except Exception as ex:
        return nein("Schreiblimit: %s" % ex)
    fehler = _regel_senden(k, rahmen, wiederholt)
    if fehler:
        return nein(fehler)
    text = "Akku %s %d W" % ("entladen" if w < 0 else "laden", abs(soll))
    if soll != w:
        text += " (begrenzt, gewünscht %d W)" % abs(w)
    return {"ok": True, "ergebnis": text, "wert": soll, "halten_s": halten_s(k)}


def halten_s(k):
    if not getattr(k.bus, "netz", False):
        return HALTEN_S
    return NETZ_HALTEN_MIC_S if k.art == "mic" else NETZ_HALTEN_S


def _fuer_netz(k, rahmen):
    """Fernsteuerung 0x007C (13 Register) über den Netzwerkstick: Dauer und Zeitüberwachung verlängern. Andere Rahmen bleiben, wie sie sind."""
    if not getattr(k.bus, "netz", False) or len(rahmen) != 35 or rahmen[1:6] != struct.pack(">BHH", 16, 0x007C, 13):
        return rahmen
    regs = list(struct.unpack(">13H", rahmen[7:33]))
    regs[6], regs[12] = NETZ_DAUER_S, NETZ_TIMEOUT_S
    return _rahmen(rahmen[:7] + struct.pack(">13H", *regs))


def regel(parameter, k):
    """Regelvorgabe. Parameter: `wert` (W, beim MIC %), `akku_w` (nur Hybrid, siehe `_akku`) oder `frei` (true), `ttl_s` (wertet der Kommunikator aus). Gibt `halten_s` zurück, wenn die Vorgabe zu erneuern ist.
    `k.wiederholung` ist wahr, wenn der Kommunikator selbst erneuert (ein Versuch, keine Wartezeit). Freigeben sendet dreimal wie `Rs485Geraet.freigeben`."""
    if k.art not in REGEL_REGISTER:
        return {"ok": False, "fehler": "unbekannte Geräteart %r" % (k.art,)}
    if "akku_w" in parameter and not parameter.get("frei"):
        return _akku(parameter, k)
    try:
        rahmen, wert = _regel_rahmen(k.art, k.adresse, parameter)
        rahmen = _fuer_netz(k, rahmen)
    except (ValueError, TypeError) as e:
        return {"ok": False, "fehler": str(e)}
    wiederholt = bool(getattr(k, "wiederholung", False))
    anzahl = 1 if wert is not None or wiederholt else 3
    akku_fehler = None
    if k.art == "hybrid" and not wiederholt:                            # frei oder neue Vorgabe am AC-Anschluss: eine Akkuvorgabe zuerst beenden
        akku_fehler = _akku_beenden(k)
    for i in range(anzahl):
        try:
            schreiblimit.erlaube(k.daten, k.art, REGEL_REGISTER[k.art], None, quelle="kommunikator:" + str(k.von))
        except Exception as ex:
            return {"ok": False, "fehler": "Schreiblimit: %s" % ex, "ergebnis": "Schreiblimit: %s" % ex}
        fehler = _regel_senden(k, rahmen, wiederholt)
        if fehler:
            return {"ok": False, "fehler": fehler, "ergebnis": fehler}
        if i + 1 < anzahl:
            k.schlaf(0.3)
    if akku_fehler:
        return {"ok": False, "fehler": "Akkuvorgabe nicht beendet: %s" % akku_fehler, "ergebnis": akku_fehler}
    if wert is None:
        return {"ok": True, "ergebnis": "frei"}
    return {"ok": True, "ergebnis": "Vorgabe %s" % (wert,), "wert": wert, "halten_s": halten_s(k)}


WARTUNG_UHR_ZEIT = "03:30"
# Einstellungsregister, deren Änderung protokolliert wird (Namen wie beim früheren Einstellungs-Wächter). Die Blöcke stehen in den Geräteprofilen.
BEOBACHTET = [(3, 0x008B, 1), (3, 0x008C, 11), (3, 0x00A0, 25), (3, 0x011E, 2), (3, 0x016E, 6)]
BEOBACHTET_NAMEN = {
    0x008B: "Arbeitsmodus (0 Self Use, 1 Feed-in, 2 Backup, 3 Manual, 4 Peak Shaving, 5 TOU)", 0x008C: "Manual-Modus (0 Stopp, 1 Laden, 2 Entladen)",
    0x0093: "Self Use: Min SOC (oberes Byte) und Netzladen (unteres Byte)", 0x0094: "Self Use: Laden aus dem Netz bis (%)",
    0x0095: "Feed-in: Laden bis (oben) und Min SOC (unten)", 0x0096: "Backup: Laden bis (oben) und Min SOC (unten)",
    0x00A0: "Min ESC SOC (EpsRestartSoc)", 0x00B8: "EPS Min SOC", 0x011E: "Self-Use-Backup an", 0x011F: "Self-Use-Backup SOC",
}


def bleibt_begrenzt(art):
    """Der MIC hat keine Zeitüberwachung: Eine Begrenzung bleibt, bis 100 % kommt. Hybrid und PRO fallen nach einigen Sekunden selbst zurück."""
    return art == "mic"


def ausfallschutz(art):
    """Was das Gerät tut, wenn niemand mehr mit ihm spricht: "einstellbar" (lässt sich am Gerät einschalten) oder None."""
    return "einstellbar" if art in REGEL_REGISTER else None


def ausfallschutz_hinweis(art):
    """Was der Besitzer vor dem Einschalten wissen muss."""
    if art == "mic":
        return ("Der Wechselrichter schaltet ab, wenn rund 10 Sekunden niemand mit ihm spricht, auch bei einem Neustart von EMM. Im Versuch blieb er nach dem "
                "Ende einer Drosselung abgeschaltet, bis ein weiterer Befehl kam. Zusammen mit dem Regler noch nicht einschalten.")
    return ("Die RS485-Schnittstelle wird auf DataHub gestellt. Fehlt die Verbindung rund 60 Sekunden, geht der Wechselrichter auf Fehler und liefert nichts "
            "mehr, auch nicht ins Haus." + (" Im ersten Versuch hat ein Hybrid dabei nicht reagiert." if art == "hybrid" else ""))


def _schutz_lesen(k):
    fc_adr_n = (SCHUTZ_LESEN, 2) if k.art == "mic" else (FUNKTION_LESEN, 1)
    for _ in range(3):
        r = _lesen(k, 3, *fc_adr_n)
        if r:
            return r
        k.schlaf(0.4)
    return None


def _schutz_schreiben(k, register, wert):
    """Ein FC6-Befehl; lehnt das Gerät mit einer Ausnahme ab (Schreibsperre), genau einmal entsperren und wiederholen. Gibt None oder den Fehlertext."""
    von = "kommunikator:" + str(k.von)
    rahmen = _rahmen(struct.pack(">BBHH", k.adresse, 6, register, wert))
    try:
        schreiblimit.erlaube(k.daten, k.art, register, wert, quelle=von)
        try:
            k.bus.schreiben_fc6(k.adresse, rahmen)
        except BusFehler as e:
            if not e.ausnahme:
                raise
            angaben = uhr_angaben(k.art)
            schreiblimit.erlaube(k.daten, k.art, angaben["limit_entsperr"], angaben["entsperr_wert"], quelle=von + " (Entsperren)")
            k.bus.schreiben_fc6(k.adresse, entsperr_rahmen(angaben, k.adresse))
            k.schlaf(0.4)
            k.bus.schreiben_fc6(k.adresse, rahmen)
    except (BusFehler, schreiblimit.SchreibLimitFehler) as e:
        return str(e)
    return None


def schutz(parameter, k):
    """Ausfallschutz lesen (ohne `an`) oder ein- und ausschalten (`an`: wahr oder falsch). Das Ergebnis nennt den am Gerät GELESENEN Stand (`an`)."""
    def nein(text):
        return {"ok": False, "fehler": text, "ergebnis": text}

    if ausfallschutz(k.art) != "einstellbar":
        return nein("Für dieses Gerät ist kein Ausfallschutz einzustellen")
    an = parameter.get("an")
    if an is not None and not isinstance(an, bool):
        return nein("an muss wahr oder falsch sein")
    if an and getattr(k.bus, "netz", False):
        return nein("Der Ausfallschutz überwacht die RS485-Buchse. Über den WLAN-Stick spricht dort niemand, das Gerät ginge auf Störung. Er wird nicht eingeschaltet.")
    stand = _schutz_lesen(k)
    if stand is None:
        return nein("Stand nicht lesbar, es wird nichts gesendet")
    if an is not None:
        if k.art == "mic":
            ziel = [int(an), int(an)]
            # Einschalten: erst den Wiederanlauf, dann die Abschaltung. Ausschalten: erst die Abschaltung.
            folge = [(SCHUTZ_WIEDER, 1), (SCHUTZ_AB, 0)] if an else [(SCHUTZ_AB, 0), (SCHUTZ_WIEDER, 1)]
        else:
            if stand[0] not in (FUNKTION_MODBUS, FUNKTION_DATAHUB):
                return nein("Die RS485-Schnittstelle wird für etwas anderes genutzt (Einstellung %d), sie wird nicht geändert" % stand[0])
            ziel = [FUNKTION_DATAHUB if an else FUNKTION_MODBUS]
            folge = [(FUNKTION_SCHREIBEN, 0)]
        for register, index in folge:
            if stand[index] == ziel[index]:
                continue
            fehler = _schutz_schreiben(k, register, ziel[index])
            if fehler:
                return nein(fehler)
            k.schlaf(0.5)
        stand = _schutz_lesen(k)
        if stand is None or list(stand) != ziel:
            return nein("Das Gerät hat die Einstellung nicht übernommen (gelesen: %s)" % (stand,))
    erg = {"ok": True, "an": stand[0] == (1 if k.art == "mic" else FUNKTION_DATAHUB)}
    erg["ergebnis"] = "Ausfallschutz %s" % ("an" if erg["an"] else "aus")
    return erg


def beobachten(art):
    """Register, deren Änderung der Kommunikator protokollieren soll (nur Hybrid und PRO haben diese Einstellungen). Gelesen wird nur, was die Profile ohnehin abfragen."""
    if art in ("hybrid", "pro"):
        return {"bloecke": BEOBACHTET, "namen": BEOBACHTET_NAMEN, "ohne_schreiblog": ["uhr_taeglich.py", "kommunikator:wartung"]}
    return None


def wartung(art):
    """Aufgaben, die der Kommunikator für ein Gerät dieser Bauart selbst erledigt: die Uhr täglich auf die Ortszeit stellen (Hybrid nur bei Abweichung, PRO und MIC immer).
    Wann und wie, steht hier beim Hersteller; der Kommunikator führt nur aus, wenn die Verbindung `wartung = true` hat."""
    if art in PROFIL_DATEI:
        return [{"name": "uhr", "art": ART_UHR, "zeit": WARTUNG_UHR_ZEIT, "parameter": {}}]
    return []


def auftrag(art, parameter, k):
    """Einstieg für den Kommunikator. `k` hat: bus, adresse, art (hybrid, pro, mic), daten, von, jetzt, schlaf."""
    if art == ART_UHR:
        return uhr_stellen(parameter or {}, k)
    if art == ART_REGEL:
        return regel(parameter or {}, k)
    if art == ART_EINSTELLUNG:
        return einstellung(parameter or {}, k)
    if art == ART_SCHUTZ:
        return schutz(parameter or {}, k)
    return {"ok": False, "fehler": "unbekannte Art %r für SolaX (bekannt: %s)" % (art, ", ".join(ARTEN))}
