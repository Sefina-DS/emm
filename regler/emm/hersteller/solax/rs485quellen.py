"""Welche RS485-Register liefern die Leistung von PRO und MIC, und ab wann gilt RS485 statt Dongle?

Seit 2026-12-05 gegen 09:42 Uhr liest der Pi PRO und MIC selbst (nur lesende Abfrager `emm-poller@pro` und `@mic`, Dateien
`poll/pro_<Tag>.jsonl` und `poll/mic_<Tag>.jsonl`). Die Dongles dienen nur noch zum Vergleich (`poll/dongle_ac_<Tag>.jsonl`).
Die Register wurden gegen die Dongle-Werte gefunden (Mittel über den Tag): PRO AC-Leistung FC4 0xF01F[9] (3,6 W mittlere Abweichung), MIC AC-Leistung
FC4 0xF01F[78] (2,4 W), MIC PV-Leistung FC4 0xF01F[15] (2,4 W). Für PRO gibt es kein Register für die PV-Leistung allein; sie liegt im Mittel
rund 33 W über der AC-Leistung, deshalb wird dort die AC-Leistung genommen.

Zeiten VOR der Umstellung gibt es nur aus den Dongles. Sie werden für frühere Zeiträume weiter verwendet, danach nie mehr (kein stilles Zurückfallen
auf den Dongle, wenn die RS485-Daten fehlen: dann fehlen sie in der Anzeige).
"""
import datetime
import os
import struct
import sys

from emm.kern import profilsuche

UMSTELLUNG_T = datetime.datetime(2026, 12, 5, 9, 42).timestamp()      # lokale Zeit des Pi (Europe/Berlin)

# Gerät -> (FC4-Startadresse des Blocks, Index im Block)
AC_REGISTER = {"pro": (0xF01F, 9), "mic": (0xF01F, 78)}
PV_REGISTER = {"pro": (0xF01F, 9), "mic": (0xF01F, 15)}                # PRO: nur die AC-Leistung (siehe oben)

ONLINE_SCHWELLE_S = 45.0                                               # der Abfrager liest alle 10 s, eine Runde dauert bis 10 s, die Anzeige holt alle 10 s; länger ohne Antwort = offline
ONLINE_SCHWELLE_ZAEHLER_S = 30.0                                      # Zähler wird jede Sekunde gelesen; die Anzeige kennt den Stand aber nur bis zu ~8 s verzögert und holt nur alle 10 s neu (10 s waren zu knapp)


def hybrid_profil():
    return _lade_profil("solax-x3-hybrid-g4.toml", _hybrid_zustand)


def watt(z, dev, tabelle=None):
    """Leistung in W aus einer Zeile des Abfragers (Dict) oder None, wenn die Zeile nicht den gesuchten Block enthält. Negative Werte werden 0.
    PRO und MIC werden über ihr Geräteprofil dekodiert (`ac_w`, bei `PV_REGISTER` `pv_w`); fehlt es, gilt die feste Tabelle."""
    if dev in ("pro", "mic") and (tabelle is None or tabelle is AC_REGISTER or tabelle is PV_REGISTER):
        pr = _pro_profil() if dev == "pro" else _mic_profil()
        if pr is not None:
            if z.get("fc") != 4 or z.get("addr") != 0xF01F or not isinstance(z.get("regs"), list):
                return None
            mod, p = pr
            m = mod.dekodiere(p, 4, 0xF01F, z["regs"], nur=("pv_w",) if tabelle is PV_REGISTER else ("ac_w",))
            if m:
                return float(next(iter(m.values())))
    return _watt_fest(z, dev, tabelle)


def _watt_fest(z, dev, tabelle=None):
    """Die feste Dekodierung von `watt` (Register und Index aus den Tabellen `AC_REGISTER`/`PV_REGISTER`)."""
    start, idx = (tabelle or AC_REGISTER).get(dev, (None, None))
    if start is None or z.get("fc") != 4 or z.get("addr") != start:
        return None
    regs = z.get("regs")
    if not isinstance(regs, list) or len(regs) <= idx:
        return None
    v = regs[idx]
    if v >= 32768:
        v -= 65536
    return float(max(0, v))


def _zaehler_werte_fest(regs):
    """Alle Werte aus dem Zählerblock FC4 0x2000 (70 Register = 35 Gleitkommawerte, CHINT DTSU666, Reihenfolge AB CD) in Einheiten.
    Rohwerte: Spannung 0,1 V, Strom 0,001 A, Leistung 0,1 W/var/VA, Leistungsfaktor 0,001, Frequenz 0,01 Hz (Handbuch, Mitschnitt 2026-12-05).
    Leistungen wie in der Anzeige: Einspeisung positiv, Bezug negativ (der Zähler meldet es umgekehrt). Blindleistung, Scheinleistung und
    Leistungsfaktor stehen so, wie der Zähler sie meldet. Gleitkommawerte 25 bis 27 (ohne Bezeichnung im Handbuch) werden nicht ausgewertet."""
    if not isinstance(regs, list) or len(regs) < 70:
        return None
    f = [struct.unpack(">f", struct.pack(">HH", regs[i], regs[i + 1]))[0] for i in range(0, 70, 2)]

    def liste(a, b, k, vz=1):
        return [round(vz * k * x, 3) for x in f[a:b]]
    return {
        "u_leiter_v": liste(3, 6, 0.1), "u_aussen_v": liste(0, 3, 0.1), "i_a": liste(6, 9, 0.001),
        "p_w": liste(9, 13, 0.1, -1),             # [gesamt, L1, L2, L3]
        "q_var": liste(13, 17, 0.1), "s_va": liste(17, 21, 0.1), "pf": liste(21, 25, 0.001),
        "f_hz": round(f[34] * 0.01, 2),
    }


def _zaehler_staende_fest(regs):
    """Zählerstände in kWh aus dem Block FC4 0x101E (12 Register = 6 Gleitkommawerte, AB CD). Die Zuordnung ist aus dem Verhalten am 2026-12-05 abgeleitet
    (nicht aus dem Handbuch, das ImpEp/ExpEp bei 0x401E/0x4028 nennt): Wert 0 wächst bei Netzbezug (gesamt, wie die Leistung saldierend), Werte 1 bis 3 wachsen
    bei Bezug je Phase L1 bis L3 und ergeben zusammen Wert 4, Wert 5 wächst nur bei Einspeisung. Ein Wert wird nur ausgegeben, wenn er sinnvoll aussieht."""
    if not isinstance(regs, list) or len(regs) < 12:
        return None
    f = [struct.unpack(">f", struct.pack(">HH", regs[i], regs[i + 1]))[0] for i in range(0, 12, 2)]
    if not all(0.0 <= x < 1e7 for x in f):
        return None
    return {"bezug_gesamt_kwh": round(f[0], 3), "bezug_phase_kwh": [round(x, 3) for x in f[1:4]], "bezug_summe_phasen_kwh": round(f[4], 3),
            "einspeisung_gesamt_kwh": round(f[5], 3)}


# --- Zählerdekodierung über das Geräteprofil (Geräte-Schicht, ab 2026-12-06) ----------------------------------------------------------
# Die Bedeutung der Zählerregister steht im Profil `chint-dtsu666.toml`. Ist es nicht auffindbar oder fehlerhaft, rechnet der Code mit den
# festen Werten weiter (`_zaehler_*_fest`, ein Hinweis kommt einmal auf die Fehlerausgabe); die Ergebnisse sind in beiden Wegen dieselben (Test).
_PROFIL_SUCHE = profilsuche.SUCHE                       # gemeinsame Liste (emm.kern.profilsuche)
_profil_zustand = {"p": None, "versucht": False}
_pro_zustand = {"p": None, "versucht": False}
_mic_zustand = {"p": None, "versucht": False}
_hybrid_zustand = {"p": None, "versucht": False}


def _lade_profil(dateiname, zustand):
    """Sucht das Profil in `_PROFIL_SUCHE`, lädt es einmal und merkt sich (Modul, Profil) oder `None` (dann gilt die feste Dekodierung)."""
    if not zustand["versucht"]:
        zustand["versucht"] = True
        for ordner in _PROFIL_SUCHE:
            pfad = os.path.join(ordner, dateiname) if ordner else None
            if pfad and os.path.exists(pfad):
                try:
                    from emm.kern import geraeteprofil
                    zustand["p"] = (geraeteprofil, geraeteprofil.lade_profil(pfad))
                    break
                except Exception as e:                                   # fehlerhaftes Profil: nicht abstürzen, fest weiterrechnen
                    print("Profil %s unbrauchbar (%s), feste Dekodierung" % (pfad, e), file=sys.stderr)
        if zustand["p"] is None:
            print("Profil %s nicht gefunden, feste Dekodierung" % dateiname, file=sys.stderr)
    return zustand["p"]


def _zaehler_profil():
    return _lade_profil("chint-dtsu666.toml", _profil_zustand)


def _pro_profil():
    return _lade_profil("solax-x3-hyb-g4-pro.toml", _pro_zustand)


def _mic_profil():
    return _lade_profil("solax-x3-mic-g2.toml", _mic_zustand)


_NAMEN_4 = {"p_w": ("netz_w", "netz_l1_w", "netz_l2_w", "netz_l3_w"), "q_var": ("netz_q_var", "netz_q_l1_var", "netz_q_l2_var", "netz_q_l3_var"),
            "s_va": ("netz_s_va", "netz_s_l1_va", "netz_s_l2_va", "netz_s_l3_va"), "pf": ("netz_pf", "netz_pf_l1", "netz_pf_l2", "netz_pf_l3")}


def zaehler_werte(regs):
    """Wie `_zaehler_werte_fest`, aber über das Geräteprofil (Messpunkte -> die bekannten Namen). Fehlt das Profil oder ein Messpunkt, gilt die feste Dekodierung."""
    pr = _zaehler_profil()
    if pr is not None and isinstance(regs, list) and len(regs) >= 70:
        mod, p = pr
        m = mod.dekodiere(p, 4, 0x2000, regs)
        try:
            if m is not None:
                out = {"u_leiter_v": [m["netz_u_l%d_v" % i] for i in (1, 2, 3)], "u_aussen_v": [m["netz_u_%s_v" % k] for k in ("ab", "bc", "ca")],
                       "i_a": [m["netz_i_l%d_a" % i] for i in (1, 2, 3)]}
                for name, ms in _NAMEN_4.items():
                    out[name] = [m[x] for x in ms]
                out["f_hz"] = m["netz_f_hz"]
                return out
        except KeyError:
            pass
    return _zaehler_werte_fest(regs)


_SPANNUNGEN = frozenset(["netz_u_ab_v", "netz_u_bc_v", "netz_u_ca_v", "netz_u_l1_v", "netz_u_l2_v", "netz_u_l3_v"])


def zaehler_spannungen(regs):
    """Nur die sechs Spannungen: ([Uab, Ubc, Uca], [U1, U2, U3]) in V oder None. Schneller als `zaehler_werte`, gedacht für das Durchlesen ganzer Tage."""
    pr = _zaehler_profil()
    if pr is not None and isinstance(regs, list) and len(regs) >= 70:
        mod, p = pr
        m = mod.dekodiere(p, 4, 0x2000, regs, nur=_SPANNUNGEN)
        try:
            if m is not None:
                return [m["netz_u_%s_v" % k] for k in ("ab", "bc", "ca")], [m["netz_u_l%d_v" % i] for i in (1, 2, 3)]
        except KeyError:
            pass
    w = _zaehler_werte_fest(regs)
    return (list(w["u_aussen_v"]), list(w["u_leiter_v"])) if w else None


def zaehler_staende(regs):
    """Wie `_zaehler_staende_fest`, aber über das Geräteprofil. Eine Fehllesung (Wert außerhalb der Grenzen im Profil) ergibt `None`."""
    pr = _zaehler_profil()
    if pr is not None and isinstance(regs, list) and len(regs) >= 12:
        mod, p = pr
        m = mod.dekodiere(p, 4, 0x101E, regs)
        if m is None:
            return None
        try:
            return {"bezug_gesamt_kwh": m["zaehler_bezug_kwh"], "bezug_phase_kwh": [m["zaehler_bezug_l%d_kwh" % i] for i in (1, 2, 3)],
                    "bezug_summe_phasen_kwh": m["zaehler_bezug_summe_phasen_kwh"], "einspeisung_gesamt_kwh": m["zaehler_einspeisung_kwh"]}
        except KeyError:
            pass
    return _zaehler_staende_fest(regs)


def zeit(z):
    """Zeitpunkt einer Abfrager-Zeile (epoch)."""
    return float(z["ts"]) if "ts" in z else datetime.datetime.fromisoformat(z["t"]).timestamp()
