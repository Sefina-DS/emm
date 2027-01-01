"""SolaX-Messtreiber für das Treiber-Register (P4 Schritt 2d, D2/D3). Dünne Hülle um `rs485quellen`: dekodiert nach dem Geräteprofil, bei fehlendem Profil gilt
die feste Dekodierung (wie bisher). Die Profil-Zustände (`_pro_zustand` usw.) bleiben in `rs485quellen`. Nur Lesen; Schreiben bleibt in `treiber.py` und `telegramme.py`."""
from emm.hersteller.solax import rs485quellen as rq
from emm.kern.treiber_schnittstelle import ProfilTreiber


class SolaxTreiber(ProfilTreiber):
    def _zustand(self):
        return {"hybrid": rq._hybrid_zustand, "pro": rq._pro_zustand, "mic": rq._mic_zustand}[self.art]

    def profil_paar(self):
        return rq._lade_profil(self.profil_datei, self._zustand())

    def profil(self):
        pr = self.profil_paar()
        return pr[1] if pr else None

    def dekodiere_zeile(self, zeile, nur=None):
        m = super().dekodiere_zeile(zeile, nur=nur)
        if m:
            return m
        if self.art in ("pro", "mic") and self.profil_paar() is None:       # feste Rückfälle wie `rq.watt`
            erg = {}
            for name, tab in (("ac_w", rq.AC_REGISTER), ("pv_w", rq.PV_REGISTER)):
                if nur is None or name in nur:
                    w = rq._watt_fest(zeile, self.art, tab)
                    if w is not None:
                        erg[name] = w
            return erg or None
        return m

    def leistung_w(self, zeile, name):
        if self.art in ("pro", "mic"):
            return rq.watt(zeile, self.art, rq.PV_REGISTER if name == "pv_w" else rq.AC_REGISTER)
        if self.art == "hybrid" and name == "pv_w":                          # PV1 + PV2 aus dem Messblock FC4 0x0000
            if zeile.get("fc") == 4 and zeile.get("addr") == 0 and isinstance(zeile.get("regs"), list) and len(zeile["regs"]) >= 12:
                return zeile["regs"][10] + zeile["regs"][11]
        return None

    def ac_block_start(self):
        e = rq.AC_REGISTER.get(self.art)
        return e[0] if e else None

    def nennleistung_block(self):
        return (3, 0x034E) if self.art == "mic" else (3, 0x00BA)

    def kennung_block(self):
        return (3, 0x0300) if self.art == "mic" else (3, 0x0000)

    def rs485_ab(self):
        return rq.UMSTELLUNG_T if self.art in ("pro", "mic") else None


def _akku_da(regs):
    """BMS verbunden und Ladestand > 0. Die Spannung zählt nicht: ein am Mindest-Ladestand ruhender Akku meldet 0 V und ist trotzdem da."""
    return regs[3] == 1 and regs[8] > 0


def _akku_werte(regs):
    """(Ladestand in %, Leistung in W, laden positiv): [8] Ladestand, [2] Leistung mit Vorzeichen."""
    return regs[8], regs[2] - 65536 if regs[2] >= 32768 else regs[2]


def treiber():
    s = rq.ONLINE_SCHWELLE_S
    h, p, m = (SolaxTreiber("hybrid", "solax-x3-hybrid-g4.toml", "SolaX", s), SolaxTreiber("pro", "solax-x3-hyb-g4-pro.toml", "SolaX", s),
               SolaxTreiber("mic", "solax-x3-mic-g2.toml", "SolaX", s))
    h.kurzname, p.kurzname, m.kurzname = "Hybrid", "PRO", "MIC"
    h.eingaenge_standard, p.eingaenge_standard, m.eingaenge_standard = 2, 3, 2
    h.ct_muster, p.ct_muster = "hybrid_netz_l%d_w", "netz_ct_l%d_w"
    m.modell_vorgabe = "X3-MIC G2"
    for t in (h, p, m):                 # Weg über den WLAN-Dongle (Modbus TCP): Takt, Abstand (doppelte Vorgabe des Protokolls, die Cloud liest mit) und selten gelesene Register
        t.tcp_intervall_s, t.tcp_anfrage_pause_s, t.tcp_langsam_ab = 20.0, 2.4, 0xF000
        t.live_s = 5.0                                          # Leistungswerte (im Profil `live = true`), über Kabel und Stick
    h.standard_rollen = ("erzeuger", "speicher")
    p.standard_rollen = m.standard_rollen = ("erzeuger",)           # PRO: der Akku wird nur angeboten, wenn das Gerät einen meldet
    for t in (h, p):                    # FC4 0x0014, 9 Register: [0] Akkuspannung, [3] BMS verbunden, [8] Ladestand
        t.akku_block, t.akku_da, t.akku_werte = (4, 0x0014, 9), _akku_da, _akku_werte
    return [h, p, m]
