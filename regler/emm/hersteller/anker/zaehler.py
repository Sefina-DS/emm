"""Anker SOLIX Smart Meter Gen 2 (AE1X0): Erkennen und Lesen über Modbus TCP, nur lesend (Funktionscode 3, Unit 1).

Adressen wie in Ankers Home-Assistant-Integration (`anker-charging/ha-anker-solix-official`), am Gerät gelesen am 2026-12-29 (dreiphasig). 32-Bit-Werte stehen mit dem
hohen Wort zuerst. Leistung: Bezug positiv. Die Gesamtzähler 10656 und 10664 saldieren über die Phasen. Eine Netzfrequenz liefert der Zähler nicht."""
import re

from emm.transport import modbus_tcp

TYP = "Anker SOLIX Smart Meter Gen 2"
TREIBER = "anker"
UNIT = 1
MODELL_ANFANG = "AE1X"
ADR_MODELL, ADR_FIRMWARE, ADR_SERIE, N_TEXT = 10620, 10696, 10702, 10
BLOCK_ADR, BLOCK_N = 10632, 34                            # 10632 bis 10665 in einer Abfrage
SERIE_MUSTER = re.compile(r"^[A-Za-z0-9]{8,20}$")


def _text(regs):
    b = b"".join(r.to_bytes(2, "big") for r in regs)
    return b.decode("ascii", "replace").strip("\x00 ").strip()


def werte(regs):
    """Dekodiert den Block ab 10632 in Einheiten: Leistung W, Spannung V, Strom A, Energie Wh."""
    if len(regs) < BLOCK_N:
        raise ValueError("zu wenige Register")

    def wort(a):
        return regs[a - BLOCK_ADR]

    def s16(a):
        v = wort(a)
        return v - 0x10000 if v & 0x8000 else v

    def u32(a):
        return (wort(a) << 16) | wort(a + 1)

    def s32(a):
        v = u32(a)
        return v - (1 << 32) if v & 0x80000000 else v

    return {"w": float(s32(10644)), "l": [float(s32(a)) for a in (10638, 10640, 10642)], "v": [wort(a) / 10.0 for a in (10632, 10633, 10634)],
            "i": [s16(a) / 100.0 for a in (10635, 10636, 10637)], "pf": s16(10648) / 1000.0, "f": None,
            "bezug_wh": u32(10656) * 100, "einsp_wh": u32(10664) * 100}


def lese_netz(host, port=502, unit=UNIT, timeout=3.0):
    """Ein Lesevorgang (eine Verbindung, eine Abfrage). Gibt das Werte-Dictionary zurück."""
    with modbus_tcp.Verbindung(host, port, unit, timeout) as v:
        return werte(v.lesen(BLOCK_ADR, BLOCK_N))


def erkennen(host, port=502, timeouts=2.0):
    """Prüft, ob an `host` ein Anker Smart Meter antwortet: Register 10620 nennt ein Modell `AE1X…`, die Seriennummer besteht aus Buchstaben und Ziffern und die
    Spannungen sind plausibel. Gibt das Fund-Dictionary oder `None` zurück."""
    try:
        with modbus_tcp.Verbindung(host, port, UNIT, timeouts) as v:
            modell = _text(v.lesen(ADR_MODELL, N_TEXT))
            if not modell.startswith(MODELL_ANFANG):
                return None
            serie = _text(v.lesen(ADR_SERIE, N_TEXT))
            spannung = werte(v.lesen(BLOCK_ADR, BLOCK_N))["v"]
            if not SERIE_MUSTER.match(serie) or not all(0 <= u <= 500 for u in spannung):
                return None
            try:
                fw = v.lesen(ADR_FIRMWARE, 2)
                firmware = ".".join(str(b) for w in fw for b in (w >> 8, w & 0xFF))        # Deutung der zwei Wörter als vier Bytes (angenommen)
            except (OSError, modbus_tcp.ModbusFehler):
                firmware = None
    except (OSError, modbus_tcp.ModbusFehler, ValueError):
        return None
    return {"typ": TYP, "modell": modell, "seriennr": serie, "firmware": firmware, "unit": UNIT, "port": port, "treiber": TREIBER, "angebot": ["netzzaehler"],
            "erkannt_ueber": "Modell %s in Register %d, Seriennummer und Spannungen plausibel" % (modell, ADR_MODELL)}
