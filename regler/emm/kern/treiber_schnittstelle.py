"""Schnittstelle der Messtreiber (P4 Schritt 2d, `PLAN.md` §6b).

Ein Messtreiber gehört zu einer **Bauart** (`art`, zum Beispiel ein bestimmter Wechselrichter oder Zähler) und wandelt die Rohzeilen des Abfragers in die
Messpunkte des einheitlichen Modells um (`ac_w`, `pv_w`, `netz_w`, `netz_u_l1_v`, ...; Namen und Vorzeichen wie in `GERAETE_SCHICHT.md` §3). Der Kern kennt nur diese
Schnittstelle und das Register (`treiberregister`), nie einen Hersteller. Hersteller-Pakete liefern ihre Treiber in `emm/hersteller/<name>/__init__.py` als `TREIBER`.

Ein Treiber liest nur. Schreiben (Regeltelegramme, Whitelist) gehört nicht hierher.

Optionale Fähigkeiten (Vorgabe: `None`, der Kern fragt nur, was er braucht): `profil_paar`, `leistung_w`, `ac_block_start`, `kennung_block`, `nennleistung_block`, `rs485_ab` (Wechselrichter);
`zaehler_werte`, `zaehler_spannungen`, `zaehler_staende` (Netzzähler).
"""
import datetime
import os

from emm.kern import geraeteprofil, profilsuche

ROLLE_WECHSELRICHTER = "wechselrichter"
ROLLE_NETZZAEHLER = "netzzaehler"


def zeile_zeit(z):
    """Zeitpunkt einer Abfrager-Zeile (epoch), herstellerneutral."""
    return float(z["ts"]) if "ts" in z else datetime.datetime.fromisoformat(z["t"]).timestamp()


class Messtreiber:
    """Basisklasse. Unterklassen setzen `art`, `hersteller`, `rolle` und `messpunkte` und überschreiben `dekodiere_zeile` (und bei Bedarf die optionalen Fähigkeiten)."""

    art = None                     # Bauart, gleich dem Eintrag `art` in `anlage.json`, zum Beispiel "hybrid"
    hersteller = None              # nur für Anzeige und Diagnose
    rolle = ROLLE_WECHSELRICHTER   # ROLLE_WECHSELRICHTER oder ROLLE_NETZZAEHLER
    messpunkte = frozenset()       # Namen der Messpunkte, die `dekodiere_zeile` liefern kann
    kurzname = None                # kurzer Name für Listen ("Hybrid", "PRO"); ohne Angabe gilt die Bauart
    modell_vorgabe = None          # Modellname, wenn das Gerät keinen meldet
    standard_rollen = None         # Rollen, wenn `anlage.json` keine nennt, zum Beispiel ("erzeuger", "speicher")
    eingaenge_standard = 2         # Zahl der PV-Eingänge (MPPT), wenn die Anlage keine nennt
    ct_muster = None               # Messpunkt-Muster der eigenen Netzmessung (CT-Klemmen), zum Beispiel "netz_ct_l%d_w"; `None`: keine
    online_schwelle_s = 45.0       # Sekunden ohne Antwort, ab denen das Gerät als offline gilt (das Profil kann es überschreiben)
    abfrage_intervall_s = 10.0     # Takt der Abfrage über RS485 (Kommunikator), Sekunden
    abfrage_pause_s = 0.25         # Pause zwischen zwei Anfragen an dieses Gerät, Sekunden (mindestens 0,1)

    def dekodiere_zeile(self, zeile, nur=None):
        """Rohzeile des Abfragers (Dict mit `fc`, `addr`, `regs`, ...) -> `{messpunkt: wert}` oder `None`, wenn die Zeile nichts Passendes enthält.
        `nur`: Menge von Messpunkten, die gewünscht sind (darf zur Beschleunigung ausgewertet werden)."""
        raise NotImplementedError

    def runde_zu_messung(self, runde, nennleistung):
        """Für Geräte, deren Messung aus mehreren Blöcken einer Runde entsteht (heute der Hybrid): komplette Messung oder `None`, wenn nicht unterstützt."""
        return None

    # --- optionale Fähigkeiten -------------------------------------------------------------------------------------------------------
    def profil_paar(self):
        """(Dekodiermodul, Profil) zum Dekodieren einzelner Blöcke (`modul.dekodiere(profil, fc, start, regs, nur=...)`) oder `None` (kein Profil)."""
        return None

    def leistung_w(self, zeile, name):
        """Leistung `name` (`"ac_w"` oder `"pv_w"`) in W aus einer Zeile des Abfragers (negativ wird 0) oder `None`."""
        return None

    def ac_block_start(self):
        """Startadresse des Blocks, der die AC-Leistung enthält (zum schnellen Vorfiltern der Zeilen), oder `None`, wenn die Bauart aus den Abfragedateien keine AC-Leistung liefert."""
        return None

    def nennleistung_block(self):
        """(Funktionscode, Adresse) des Registers mit der Nennleistung oder `None`."""
        return None

    def kennung_block(self):
        """(Funktionscode, Startadresse) des Blocks mit der Gerätekennung (21 Register: Seriennummer, Hersteller, Modul) oder `None`."""
        return None

    def rs485_ab(self):
        """Zeitpunkt (epoch), ab dem die Werte aus RS485 statt aus dem Dongle gelten (nur Anlagen mit Geschichte), sonst `None`."""
        return None

    def zaehler_werte(self, regs):
        return None

    def zaehler_spannungen(self, regs):
        return None

    def zaehler_staende(self, regs):
        return None


class ProfilTreiber(Messtreiber):
    """Allgemeiner Treiber, der Rohzeilen nach einem Geräteprofil (TOML) dekodiert. Ein Hersteller gibt nur Bauart und Profildatei an."""

    def __init__(self, art, profil_datei, hersteller=None, online_schwelle_s=None):
        self.art = art
        self.profil_datei = profil_datei
        self.hersteller = hersteller
        if online_schwelle_s is not None:
            self.online_schwelle_s = online_schwelle_s
        self._profil = None
        self._versucht = False

    def profil(self):
        """Das geladene Profil oder `None` (nicht gefunden oder fehlerhaft; es wird nur einmal gesucht)."""
        if not self._versucht:
            self._versucht = True
            for ordner in profilsuche.SUCHE:
                pfad = os.path.join(ordner, self.profil_datei) if ordner else None
                if pfad and os.path.exists(pfad):
                    try:
                        self._profil = geraeteprofil.lade_profil(pfad)
                        break
                    except Exception:
                        self._profil = None
        return self._profil

    def profil_name(self):
        """Name des Profils ohne Endung (Schlüssel in der Erkennung)."""
        return self.profil_datei[:-5] if self.profil_datei.endswith(".toml") else self.profil_datei

    def profil_paar(self):
        p = self.profil()
        return (geraeteprofil, p) if p is not None else None

    @property
    def messpunkte(self):
        p = self.profil()
        if not p:
            return frozenset()
        return frozenset(f.get("messpunkt") for b in p.get("block", []) for f in b.get("feld", []) if f.get("messpunkt"))

    def dekodiere_zeile(self, zeile, nur=None):
        pr = self.profil_paar()
        if pr is None or not isinstance(zeile.get("regs"), list) or zeile.get("fc") is None or zeile.get("addr") is None:
            return None
        mod, p = pr
        return mod.dekodiere(p, zeile["fc"], zeile["addr"], zeile["regs"], nur=nur)
