"""Messtreiber des CHINT DTSU666. Dekodiert über das Profil `chint-dtsu666.toml`; die Zähler-Funktionen mit festem Rückfall liegen vorerst noch in
`emm.hersteller.solax.rs485quellen` (D4 zieht sie hierher)."""
from emm.hersteller.solax import rs485quellen as rq
from emm.kern.treiber_schnittstelle import ROLLE_NETZZAEHLER, ProfilTreiber


class ChintTreiber(ProfilTreiber):
    rolle = ROLLE_NETZZAEHLER
    abfrage_intervall_s = 1.0                       # der Zähler wird jede Sekunde gelesen (Regelung), wie bisher am Pi
    abfrage_pause_s = 0.15

    def profil_paar(self):
        return rq._zaehler_profil()

    def profil(self):
        pr = self.profil_paar()
        return pr[1] if pr else None

    def dekodiere_zeile(self, zeile, nur=None):
        m = super().dekodiere_zeile(zeile, nur=nur)
        if m or self.profil_paar() is not None:
            return m
        if zeile.get("fc") == 4 and zeile.get("addr") == 0x2000:         # Profil fehlt: feste Dekodierung der Netzleistung
            w = rq._zaehler_werte_fest(zeile.get("regs"))
            if w:
                p = w["p_w"]
                return {"netz_w": p[0], "netz_l1_w": p[1], "netz_l2_w": p[2], "netz_l3_w": p[3]}
        return None

    def zaehler_werte(self, regs):
        return rq.zaehler_werte(regs)

    def zaehler_spannungen(self, regs):
        return rq.zaehler_spannungen(regs)

    def zaehler_staende(self, regs):
        return rq.zaehler_staende(regs)


def treiber():
    t = ChintTreiber("chint-dtsu666", "chint-dtsu666.toml", "CHINT", rq.ONLINE_SCHWELLE_ZAEHLER_S)
    t.kurzname = "Netzzähler"
    t.modell_vorgabe = "CHINT DTSU666"
    return [t]
