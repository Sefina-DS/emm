"""SolaX-Telegramme für Hybrid, PRO und MIC (nur FC16, feste Register, feste Wertebereiche).

Die Telegramme sind aus den Werkzeugen `werkzeuge/poller/rs485_*_regeln.py` übernommen. Sie wurden am 2026-11-29 gegen echte DataHub-Telegramme
byte-genau geprüft (Hybrid 26, PRO 58, MIC 245 Rahmen) und an der Anlage mit Go des Nutzers getestet. Die Wertebereiche stehen im Code:
  Hybrid: Wirkleistungsziel am AC-Anschluss -2000 bis +2000 W (positiv = laden, negativ = abgeben)
  PRO:    Ausgangsleistung -5000 bis 0 W (Betrag) oder genau +30 W (frei)
  MIC:    Begrenzung 0 bis 100 %
Dazu beim Hybrid die Akkuleistung direkt (0x00A0, siehe unten).
Es gibt hier absichtlich keine Funktion für andere Register oder Funktionscodes zum Schreiben.
Der allgemeine Bus (öffnen, lesen, senden) liegt in `emm.transport.rs485`.
"""
import struct

from emm.transport.rs485 import crc16


def _fernsteuerung(adresse, p_watt, an):
    """13 Register ab 0x007C: Modus, Typ, Wirkleistungsziel (int32, niedriges Wort zuerst), Blindleistung, Dauer 10 s, ..., Zeitüberwachung 5 s."""
    p = (p_watt if an else 0) & 0xFFFFFFFF
    regs = [1 if an else 0, 1, p & 0xFFFF, p >> 16, 0, 0, 10, 0, 0, 0, 0, 0, 5]
    nutz = struct.pack(">BBHHB", adresse, 0x10, 0x007C, 13, 26) + b"".join(struct.pack(">H", r) for r in regs)
    return nutz + crc16(nutz).to_bytes(2, "little")


def _profil_telegramm(geraet):
    """Beschreibung des Regeltelegramms aus dem Geräteprofil (`schreibtelegramm.py`) oder None (dann gilt der feste Weg unten)."""
    from emm.kern import schreibtelegramm
    return schreibtelegramm.telegramm_beschreibung(geraet, "fernsteuerung" if geraet != "mic" else "leistungsbegrenzung")


def _baue(t, adresse, wert, an=True):
    from emm.kern import schreibtelegramm
    return schreibtelegramm.baue(t, adresse, wert, an)


def hybrid_telegramm(adresse, p_watt, an=True):
    t = _profil_telegramm("hybrid")
    if t is not None:
        return _baue(t, adresse, p_watt, an)
    return _hybrid_telegramm_fest(adresse, p_watt, an)


# Akkuleistung direkt: VPP-Modus 4 (SolaX-Protokoll V001.00, Abschnitt 3.5.8), nur Hybrid. Am 2026-12-23 an der Anlage mit 500 W laden und entladen getestet.
# NUR mit FC16: mit FC6 sind 0x00A0 bis 0x00A3 Zählereinstellungen. Die Register des Abschnitts tragen im Protokoll keinen Stern (kein EEPROM).
AKKU_REGISTER = 0x00A0
AKKU_LESEN = 0x01A0                 # FC3, erstes Register = aktiver Modus (bleibt nach Ablauf der Wartezeit stehen)
AKKU_MODUS = 4
AKKU_MAX_W = 15000                  # Obergrenze des Telegramms; die wirkliche Grenze rechnet `schreibweg.akku_grenzen` je Gerät aus
AKKU_WARTEZEIT_S = 20               # ohne neuen Befehl endet der Modus von selbst
AKKU_DANACH = 0xA0                  # danach wieder der eingestellte Arbeitsmodus


def _vpp(adresse, regs):
    nutz = struct.pack(">BBHHB", adresse, 0x10, AKKU_REGISTER, len(regs), 2 * len(regs)) + b"".join(struct.pack(">H", r) for r in regs)
    return nutz + crc16(nutz).to_bytes(2, "little")


def hybrid_akku_telegramm(adresse, akku_w):
    """`akku_w` wie im Kern: positiv = laden, negativ = entladen. Das Gerät zählt umgekehrt, darum das Vorzeichen."""
    if not -AKKU_MAX_W <= akku_w <= AKKU_MAX_W:
        raise ValueError("Hybrid: Akkuleistung %r nicht erlaubt (-%d bis %d W)" % (akku_w, AKKU_MAX_W, AKKU_MAX_W))
    p = (-akku_w) & 0xFFFFFFFF
    return _vpp(adresse, [AKKU_MODUS, p & 0xFFFF, p >> 16, AKKU_WARTEZEIT_S, AKKU_DANACH])


def hybrid_akku_aus(adresse):
    return _vpp(adresse, [0])


def pro_telegramm(adresse, p_watt, an=True):
    t = _profil_telegramm("pro")
    if t is not None:
        return _baue(t, adresse, p_watt, an)
    return _pro_telegramm_fest(adresse, p_watt, an)


def mic_telegramm(adresse, prozent):
    t = _profil_telegramm("mic")
    if t is not None:
        return _baue(t, adresse, float(prozent))
    return _mic_telegramm_fest(adresse, prozent)


# Die festen Wege: Rückfall und Vergleichsmaßstab der Tests (die Profile müssen dieselben Bytes liefern).

def _hybrid_telegramm_fest(adresse, p_watt, an=True):
    if an and not (-2000 <= p_watt <= 2000):
        raise ValueError("Hybrid: Wirkleistungsziel %r nicht erlaubt (-2000 bis 2000 W)" % p_watt)
    return _fernsteuerung(adresse, p_watt, an)


def _pro_telegramm_fest(adresse, p_watt, an=True):
    if an and not ((-5000 <= p_watt <= 0) or p_watt == 30):
        raise ValueError("PRO: Wirkleistungsziel %r nicht erlaubt (-5000 bis 0 W oder 30 W für frei)" % p_watt)
    return _fernsteuerung(adresse, p_watt, an)


def _mic_telegramm_fest(adresse, prozent):
    p = float(prozent)
    if not 0.0 <= p <= 100.0:
        raise ValueError("MIC: Begrenzung %r nicht erlaubt (0 bis 100 %%)" % prozent)
    wert = int(round(p * 1000))
    nutz = struct.pack(">BBHHBI", adresse, 0x10, 0x1800, 2, 4, wert)
    return nutz + crc16(nutz).to_bytes(2, "little")
