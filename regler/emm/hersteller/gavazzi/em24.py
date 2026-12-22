"""EM24-DIN E1 (Ethernet): Erkennen und Lesen über Modbus TCP, nur lesend (Registerblatt `REGISTER_EM24.md`).

Alle Adressen sind nullbasierte Wortadressen. 32-Bit-Werte stehen mit dem niedrigen Wort zuerst (Herstellerdokument; am Gerät zu prüfen)."""
import re

from emm.transport import modbus_tcp

TYP = "Carlo Gavazzi EM24"
KENNUNGEN = {0x670: "EM24DINAV23XE1X", 0x671: "EM24DINAV23XE1PFA", 0x672: "EM24DINAV23XE1PFB",
             0x673: "EM24DINAV53XE1X", 0x674: "EM24DINAV53XE1PFA", 0x675: "EM24DINAV53XE1PFB"}
ADR_KENNUNG, ADR_SERIE, N_SERIE, ADR_FIRMWARE = 0x000B, 0x5000, 7, 0x0302
BLOCK_ADR, BLOCK_N = 0x0000, 0x0050                       # Summentabelle 0x0000 bis 0x004F in einer Abfrage
UNITS = (1, 255)


def _int32(lo, hi):
    v = (hi << 16) | lo
    return v - (1 << 32) if v & 0x80000000 else v


def _int16(v):
    return v - 0x10000 if v & 0x8000 else v


def _text(regs):
    b = b"".join(r.to_bytes(2, "big") for r in regs)
    return b.decode("ascii", "replace").strip("\x00 ").strip()


SERIE_MUSTER = re.compile(r"^[A-Za-z0-9]{6,20}$")


def plausibel(regs):
    """Passen die Werte der Summentabelle zu einem Zähler am Netz? Spannung je Phase 0 bis 500 V und Frequenz 0 (keine Spannung) oder 45 bis 65 Hz. Ein fremdes Gerät,
    das zufällig die Kennung liefert, besteht das nur, wenn es auch solche Werte in diesen Registern hat."""
    if len(regs) < BLOCK_N:
        return False
    for a in (0x00, 0x02, 0x04):
        if not 0 <= _int32(regs[a], regs[a + 1]) / 10.0 <= 500:
            return False
    return regs[0x33] == 0 or 450 <= regs[0x33] <= 650


def erkennen(host, port=502, timeouts=2.0):
    """Prüft, ob an `host` ein EM24 antwortet, und liest Seriennummer und Firmware. Nur lesend. Das Gerät nennt keinen Namen; der Typ ist **abgeleitet**: Kennung 0x000B im Bereich
    0x670 bis 0x675 (Herstellerdokument), eine Seriennummer aus Buchstaben und Ziffern (Register 0x5000) und plausible Spannungs- und Frequenzwerte (Summentabelle).
    Gibt `{"typ", "modell", "seriennr", "firmware", "unit", "port", "kennung", "erkannt_ueber"}` oder `None` zurück."""
    for unit in UNITS:
        try:
            with modbus_tcp.Verbindung(host, port, unit, timeouts) as v:
                kennung = v.lesen(ADR_KENNUNG, 1)[0]
                if kennung not in KENNUNGEN:
                    return None
                serie = _text(v.lesen(ADR_SERIE, N_SERIE))
                if not SERIE_MUSTER.match(serie) or not plausibel(v.lesen(BLOCK_ADR, BLOCK_N)):
                    return None                              # Kennung stimmt, der Rest nicht: kein EM24
                try:
                    fw = v.lesen(ADR_FIRMWARE, 1)[0]
                    firmware = "%d.%d.%d" % (fw >> 12 & 0xF, fw >> 8 & 0xF, fw & 0xFF)
                except (OSError, modbus_tcp.ModbusFehler):
                    firmware = None
        except (OSError, modbus_tcp.ModbusFehler):
            continue
        return {"typ": TYP, "modell": KENNUNGEN[kennung], "seriennr": serie, "firmware": firmware, "unit": unit, "port": port, "kennung": kennung,
                "erkannt_ueber": "Kennung 0x%04X in Register 0x%04X (Herstellerdokument), Seriennummer und Messwerte plausibel" % (kennung, ADR_KENNUNG)}
    return None


def werte(regs):
    """Dekodiert die Summentabelle (80 Wörter ab 0x0000) in Einheiten: Leistung W, Spannung V, Strom A, Energie Wh. Vorzeichen wie beim Gerät."""
    if len(regs) < BLOCK_N:
        raise ValueError("zu wenige Register")
    def i32(a):
        return _int32(regs[a], regs[a + 1])
    return {"w": i32(0x28) / 10.0, "l": [i32(a) / 10.0 for a in (0x12, 0x14, 0x16)], "v": [i32(a) / 10.0 for a in (0x00, 0x02, 0x04)],
            "i": [i32(a) / 1000.0 for a in (0x0C, 0x0E, 0x10)], "pf": _int16(regs[0x31]) / 1000.0, "f": regs[0x33] / 10.0,
            "bezug_wh": i32(0x34) * 100, "einsp_wh": i32(0x4E) * 100}


def lese(host, port=502, unit=1, timeout=3.0):
    """Ein Lesevorgang (eine Verbindung, eine Abfrage). Gibt das Werte-Dictionary zurück."""
    with modbus_tcp.Verbindung(host, port, unit, timeout) as v:
        return werte(v.lesen(BLOCK_ADR, BLOCK_N))
