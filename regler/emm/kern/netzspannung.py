"""Netzspannung je Phase aus den Zählerdaten (nur lesen): Verlauf des Tages und Kennzahlen für die Anzeige.

Quelle: `poll/zaehler_<Tag>.jsonl[.gz]` (Abfrager `emm-poller@zaehler`, jede Sekunde), Block FC4 0x2000: Gleitkommawert 0..2 = Spannung zwischen den
Leitern (Uab, Ubc, Uca), 3..5 = Leiter gegen Neutral (Ua, Ub, Uc), Rohwert 0,1 V. Der Tag wird fortlaufend gelesen (nur neue Zeilen).
Die Unsymmetrie ist der Anteil der Gegensystemspannung in Prozent, berechnet aus den drei Leiterspannungen (EN 50160 nennt 2 % für 95 % der Zeit, in
manchen Netzen bis 3 %).
"""
import datetime
import glob
import gzip
import json
import math
import os
import struct
from emm.kern import speicherorte

UNTEN_V = 207.0           # 230 V minus 10 %
OBEN_V = 253.0            # 230 V plus 10 %
BUCKET_S = 120            # Verlauf in 2-Minuten-Abschnitten


def unsymmetrie_prozent(uab, ubc, uca):
    """Gegensystem-Anteil in % aus den drei Spannungen zwischen den Leitern (Dreieckformel). 0 bei einem symmetrischen Netz."""
    a2, b2, c2 = uab * uab, ubc * ubc, uca * uca
    s = a2 + b2 + c2
    if s <= 0:
        return None
    beta = (a2 * a2 + b2 * b2 + c2 * c2) / (s * s)
    r = math.sqrt(max(0.0, 3.0 - 6.0 * beta))
    return 100.0 * math.sqrt(max(0.0, (1.0 - r) / (1.0 + r)))


def _werte(zeile):
    """(t, [Ua, Ub, Uc], [Uab, Ubc, Uca]) aus einer Abfrager-Zeile oder None."""
    if '"addr": 8192' not in zeile or '"regs"' not in zeile:
        return None
    try:
        from emm.kern import treiberregister
        z = json.loads(zeile)
        zt = treiberregister.netzzaehler()
        w = zt.zaehler_spannungen(z["regs"]) if zt else None          # Dekodierung über das Geräteprofil des Zählers (nur die Spannungen)
        if w is None:
            return None
        t = float(z["ts"]) if "ts" in z else None
        if t is None:
            t = datetime.datetime.fromisoformat(z["t"]).timestamp()
        f = list(w[0]) + list(w[1])                    # Uab, Ubc, Uca, Ua, Ub, Uc
    except (ValueError, KeyError, TypeError, struct.error, ImportError):
        return None
    if not all(100.0 < x < 500.0 for x in f):
        return None                                   # Fehllesung (Müll auf der Leitung)
    return t, f[3:6], f[0:3]


class SpannungsLeser:
    def __init__(self, basis, tag):
        self.basis, self.tag = basis, tag
        self._offsets = {}
        self._gz = set()
        self.buckets = {}                              # Abschnitt -> [n, [Summe]*3, [min]*3, [max]*3]
        self.n = 0
        self.summe = [0.0] * 3
        self.minmax = [[1e9, None], [1e9, None], [1e9, None]]       # je Phase: [Minimum, Zeit], Maximum folgt in self.maxima
        self.maxima = [[-1e9, None], [-1e9, None], [-1e9, None]]
        self.unten = [0, 0, 0]
        self.oben = [0, 0, 0]
        self.unsym_summe = 0.0
        self.unsym_max = [0.0, None]
        self.unsym_ueber2 = 0
        self.staende = [None, None]                     # [erster, letzter] Zählerstand des Tages: (t, Werte)

    def _eintragen(self, t, u, ll):
        self.n += 1
        b = self.buckets.setdefault(int(t // BUCKET_S), [0, [0.0] * 3, [1e9] * 3, [-1e9] * 3])
        b[0] += 1
        for k in range(3):
            x = u[k]
            self.summe[k] += x
            b[1][k] += x
            b[2][k] = min(b[2][k], x)
            b[3][k] = max(b[3][k], x)
            if x < self.minmax[k][0]:
                self.minmax[k] = [x, t]
            if x > self.maxima[k][0]:
                self.maxima[k] = [x, t]
            if x < UNTEN_V:
                self.unten[k] += 1
            if x > OBEN_V:
                self.oben[k] += 1
        us = unsymmetrie_prozent(*ll)
        if us is not None:
            self.unsym_summe += us
            if us > self.unsym_max[0]:
                self.unsym_max = [us, t]
            if us > 2.0:
                self.unsym_ueber2 += 1

    def _staende(self, zeile):
        """Zählerstände (kWh) aus einer Zeile des Blocks 0x101E; merkt sich den ersten und den letzten des Tages."""
        try:
            z = json.loads(zeile)
            from emm.kern import treiberregister
            zt = treiberregister.netzzaehler()
            werte = zt.zaehler_staende(z["regs"]) if zt else None
            t = float(z["ts"]) if "ts" in z else datetime.datetime.fromisoformat(z["t"]).timestamp()
        except (ValueError, KeyError, TypeError, ImportError):
            return
        if werte:
            if self.staende[0] is None:
                self.staende[0] = (t, werte)
            self.staende[1] = (t, werte)

    def _zeilen(self, zeilen):
        for zeile in zeilen:
            if '"addr": 4126' in zeile and '"regs"' in zeile:
                self._staende(zeile)
                continue
            w = _werte(zeile)
            if w:
                self._eintragen(*w)

    def zaehlerstaende(self):
        """Zählerstände am ersten und letzten Messzeitpunkt des Tages und der Unterschied (kWh); `None` ohne Daten."""
        if self.staende[0] is None:
            return None
        (t0, a), (t1, b) = self.staende
        return {"von": t0, "bis": t1, "anfang": a, "ende": b,
                "bezug_kwh": round(b["bezug_gesamt_kwh"] - a["bezug_gesamt_kwh"], 3),
                "einspeisung_kwh": round(b["einspeisung_gesamt_kwh"] - a["einspeisung_gesamt_kwh"], 3),
                "bezug_phase_kwh": [round(y - x, 3) for x, y in zip(a["bezug_phase_kwh"], b["bezug_phase_kwh"])]}

    def aktualisieren(self):
        for pfad in speicherorte.dateien(self.basis, "zaehler", self.tag):
            if pfad.endswith(".gz"):
                if pfad not in self._gz:
                    with gzip.open(pfad, "rt", encoding="utf-8", errors="replace") as f:
                        self._zeilen(f)
                    self._gz.add(pfad)
                continue
            try:
                groesse = os.path.getsize(pfad)
            except OSError:
                continue
            ab = self._offsets.get(pfad, 0)
            if groesse < ab:                                           # Datei wurde ersetzt: von vorn
                self.__init__(self.basis, self.tag)
                return self.aktualisieren()
            with open(pfad, "rb") as f:
                f.seek(ab)
                roh = f.read()
            ende = roh.rfind(b"\n")
            if ende < 0:
                continue
            self._zeilen(roh[:ende + 1].decode("utf-8", "replace").splitlines())
            self._offsets[pfad] = ab + ende + 1
        return self

    def kennzahlen(self):
        """Tageswerte je Phase (L1..L3) und Unsymmetrie; `None`, wenn noch keine Messwerte da sind."""
        if not self.n:
            return None
        return {
            "punkte": self.n,
            "phasen": [{"min_v": round(self.minmax[k][0], 1), "min_um": self.minmax[k][1], "mittel_v": round(self.summe[k] / self.n, 1),
                        "max_v": round(self.maxima[k][0], 1), "max_um": self.maxima[k][1],
                        "unter_%d_v" % UNTEN_V: self.unten[k], "ueber_%d_v" % OBEN_V: self.oben[k]} for k in range(3)],
            "unsymmetrie_mittel_prozent": round(self.unsym_summe / self.n, 2), "unsymmetrie_max_prozent": round(self.unsym_max[0], 2),
            "unsymmetrie_max_um": self.unsym_max[1], "unsymmetrie_ueber_2_prozent_anteil": round(self.unsym_ueber2 / self.n, 3),
        }

    def verlauf(self):
        """[[t, mittel1, mittel2, mittel3, min1, min2, min3, max1, max2, max3]] je 2-Minuten-Abschnitt, Spannungen in V."""
        out = []
        for k in sorted(self.buckets):
            n, s, mi, ma = self.buckets[k]
            out.append([k * BUCKET_S] + [round(x / n, 1) for x in s] + [round(x, 1) for x in mi] + [round(x, 1) for x in ma])
        return out
