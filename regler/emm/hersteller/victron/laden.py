"""Ladeschalter eines Victron GX für die Akkupflege (`emm.kern.akkupflege`): „voll laden“ ist die ESS-Betriebsart „Akkus geladen halten“ (BatteryLife-Zustand 9).

Register (Victron, `attributes.csv` von dbus_modbustcp): Unit 100, 2900 BatteryLife-Zustand (schreibbar, 9 = Keep batteries charged), 2902 Hub4Mode (1/2 = ESS, 3 = externe
Steuerung); 2720-2721 höchste Entladeleistung des ESS (int32 in W, -1 = ohne Grenze, 0 = nicht entladen); Batterie-Unit, 305 Ladeschlussspannung (/10), 1291 höchste
Zellspannung (/100). Geschrieben werden **nur** 2900 und 2720. Am 25. und 26.12.2026 an einem GX geprüft: 2900 = 9 lädt mit voller Leistung des MultiPlus, 2720 = 0 sperrt das
Entladen (das Netz versorgt das Haus, geladen wird nicht), Zurückschreiben des alten Werts beendet beides. Den Mindestladestand (2901) dafür **nicht** nehmen: auf 100 % lädt
der GX aus dem Netz."""
import struct

from emm.transport import modbus_tcp

UNIT_ANLAGE = 100
REG_ZUSTAND, REG_HUB4 = 2900, 2902
GELADEN_HALTEN = 9
ESS = (1, 2)
REG_LADESCHLUSS, REG_ZELLE_MAX = 305, 1291
REG_ENTLADEGRENZE = 2720


class Ladeschalter:
    def __init__(self, host, port=502, unit=None, timeout=2.0):
        self.host, self.port, self.unit, self.timeout = host, port, unit, timeout

    def _lies(self, unit, adresse):
        with modbus_tcp.Verbindung(self.host, self.port, unit, self.timeout) as v:
            return v.lesen(adresse, 1)[0]

    def _schreibe(self, wert):
        with modbus_tcp.SchreibVerbindung(self.host, self.port, UNIT_ANLAGE, self.timeout) as v:
            v.senden(struct.pack(">BHH", 6, REG_ZUSTAND, wert))

    def grenzen(self):
        erg = {"ladeschluss_v": None, "zelle_max_v": None}
        for name, adresse, teiler in (("ladeschluss_v", REG_LADESCHLUSS, 10.0), ("zelle_max_v", REG_ZELLE_MAX, 100.0)):
            try:
                w = self._lies(self.unit, adresse)
            except (OSError, modbus_tcp.ModbusFehler):
                continue
            if 0 < w < 0xFFFF:
                erg[name] = w / teiler
        return erg

    def stand(self):
        """Der jetzige Zustand zum Zurückstellen; `None`, wenn der GX nicht im ESS-Betrieb ist (dann wirkt 2900 nicht)."""
        if self._lies(UNIT_ANLAGE, REG_HUB4) not in ESS:
            return None
        return self._lies(UNIT_ANLAGE, REG_ZUSTAND)

    def ist_an(self):
        return self._lies(UNIT_ANLAGE, REG_ZUSTAND) == GELADEN_HALTEN

    def an(self):
        self._schreibe(GELADEN_HALTEN)

    def aus(self, vorher):
        """Nur zurückschreiben, wenn noch „geladen halten“ steht: eine Änderung von Hand bleibt stehen."""
        if self.ist_an() and vorher != GELADEN_HALTEN:
            self._schreibe(vorher)

    def _entladegrenze(self):
        with modbus_tcp.Verbindung(self.host, self.port, UNIT_ANLAGE, self.timeout) as v:
            hoch, tief = v.lesen(REG_ENTLADEGRENZE, 2)
        w = hoch << 16 | tief
        return w - (1 << 32) if w >= 1 << 31 else w

    def _schreibe_entladegrenze(self, watt):
        with modbus_tcp.SchreibVerbindung(self.host, self.port, UNIT_ANLAGE, self.timeout) as v:
            v.senden(struct.pack(">BHHBi", 16, REG_ENTLADEGRENZE, 2, 4, watt))

    def sperre_stand(self):
        """Die jetzige Entladegrenze zum Zurückstellen; `None`, wenn der GX nicht im ESS-Betrieb ist oder das Entladen schon von Hand gesperrt ist."""
        if self._lies(UNIT_ANLAGE, REG_HUB4) not in ESS:
            return None
        watt = self._entladegrenze()
        return None if watt == 0 else watt

    def sperre_an(self):
        self._schreibe_entladegrenze(0)

    def sperre_aus(self, vorher):
        """Nur zurückschreiben, wenn noch 0 steht: eine Änderung von Hand bleibt stehen."""
        if self._entladegrenze() == 0:
            self._schreibe_entladegrenze(vorher)
