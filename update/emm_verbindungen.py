#!/usr/bin/env python3
"""Verbindungen (Root-Helfer): hält die RS485-Dienste des Kommunikators passend zur Anlage.

Läuft im Update-Dienst (root) und gleicht alle `TAKT_S` Sekunden `anlage.json` mit `/etc/emm/kommunikator/*.toml` ab (Regeln und Namen: `emm.kern.verbindungen`):
wer in der Oberfläche einen RS485-Wechselrichter einrichtet, bekommt eine Konfiguration mit dem festen by-id-Namen des Adapters und einen laufenden Dienst
`emm-kommunikator@<name>`; wird das Gerät aus der Anlage genommen, verschwindet beides wieder. Es werden nur Dateien mit der Marke von EMM angefasst, von Hand angelegte
nie. Der Dienst fragt nur ab; `schreiben` bekommt er nur, wenn der Besitzer das Gerät unter „Regler“ angehakt oder den Adapter im Schalter eingetragen hat.

Ein Schalter `/etc/emm/verbindungen.json` (`{"aktiv": true}`) legt fest, ob das Abgleichen überhaupt läuft. Er fehlt bei einem Update einer bestehenden Anlage und ist
dann aus (nichts ändert sich ungefragt); der Installer setzt ihn bei einer frischen Installation auf `true`. Fehler hier dürfen das Aktualisieren nie stören.
"""
import json
import os
import subprocess
import sys
import time

HIER = os.path.dirname(os.path.abspath(__file__))
for kandidat in (os.path.join(HIER, "..", "regler"), "/opt/emm"):
    if os.path.isdir(os.path.join(kandidat, "emm")):
        sys.path.insert(0, kandidat)
        break
from emm.kern import adapter as ad, anlage, verbindungen as v         # noqa: E402
from emm.kern import speicherorte                                     # noqa: E402

TAKT_S = 30
SCHALTER = "/etc/emm/verbindungen.json"
PROTOKOLL = "/var/lib/emm-verbindungen/protokoll.log"
DATEN = "/mnt/emmdata/data"
PROTOKOLL_MAX = 256 * 1024


def _systemctl(args, timeout=60):
    try:
        return subprocess.run(["systemctl"] + list(args), capture_output=True, text=True, timeout=timeout).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


class Verbindungen:
    def __init__(self, daten=DATEN, ordner=v.KOMM_ORDNER, schalter=SCHALTER, protokoll=PROTOKOLL, sc=_systemctl, adapter=None, jetzt=time.time, takt_s=TAKT_S):
        self.daten, self.ordner, self.schalter, self.protokoll = daten, ordner, schalter, protokoll
        self.sc, self.adapter, self.jetzt, self.takt_s = sc, adapter, jetzt, takt_s
        self._naechster = 0.0
        self._letzte_hinweise = None

    def _schalter(self):
        try:
            with open(self.schalter, "r", encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def schreiben_adapter(self):
        """Adapter, für die der Besitzer das Schreiben freigegeben hat (`/etc/emm/verbindungen.json`, Schlüssel `schreiben`: Liste von Adapter-IDs)."""
        liste = self._schalter().get("schreiben")
        return [str(x) for x in liste] if isinstance(liste, list) else []

    def adapter_liste(self):
        """Gesteckte Adapter (Name, Port, realer Pfad) und, wo ein Dienst den Adapter abfragt, das aus der Aufzeichnung erkannte Gerät (`gerat`, für den Netzzähler nötig)."""
        if self.adapter:
            return self.adapter()
        liste = ad.adapter_liste()
        try:
            erkannt = {e["id"]: e.get("gerat") for e in ad.status(self.daten)}
        except Exception:                                                      # ohne Erkennung bleibt es bei den Adaptern; Geräte ohne Erkennung melden einen Hinweis
            erkannt = {}
        return [dict(a, gerat=erkannt.get(a["id"])) for a in liste]

    # --- Hilfen ---------------------------------------------------------------------------------------------------------------------
    def aktiv(self):
        try:
            with open(self.schalter, "r", encoding="utf-8") as f:
                return json.load(f).get("aktiv") is True
        except (OSError, ValueError, AttributeError):
            return False

    def log(self, text):
        try:
            os.makedirs(os.path.dirname(self.protokoll), exist_ok=True)
            if os.path.exists(self.protokoll) and os.path.getsize(self.protokoll) > PROTOKOLL_MAX:
                os.replace(self.protokoll, self.protokoll + ".1")
            with open(self.protokoll, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.jetzt())), text))
        except OSError:
            pass

    def _schreibe(self, name, text):
        os.makedirs(self.ordner, exist_ok=True)
        pfad = os.path.join(self.ordner, name + ".toml")
        tmp = pfad + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        speicherorte.ersetze(tmp, pfad)

    # --- Abgleich -------------------------------------------------------------------------------------------------------------------
    def plan(self):
        """(Aktionen, Hinweise) ohne etwas zu tun; `None`, wenn die Anlage nicht lesbar ist (dann wird nichts angefasst, auch nichts gelöscht)."""
        a = anlage.lade(self.daten)
        if a.get("_fehlt"):
            return None
        verb, h1 = v.soll(a, self.adapter_liste(), self.schreiben_adapter())
        v.mit_freigabe(verb, v.regler_auswahl(self.daten))                    # in der Oberfläche unter „Regler“ angehakte Geräte
        akt, h2 = v.abgleich(verb, v.vorhandene(self.ordner))
        return akt, h1 + h2

    def umstieg_plan(self):
        """Von Hand angelegte Konfigurationen, für die die Anlage eine eigene Verbindung vorsieht (gleicher Adapter). Rückgabe: Liste von
        `{"name", "adapter", "alt_geraete", "neu_geraete"}`; `None`, wenn die Anlage nicht lesbar ist. Ändert nichts."""
        a = anlage.lade(self.daten)
        if a.get("_fehlt"):
            return None
        verb, _ = v.soll(a, self.adapter_liste(), self.schreiben_adapter())
        erg = []
        for n, x in v.vorhandene(self.ordner).items():
            if x["unsere"] or not x["real"]:
                continue
            w = next((y for y in verb if y["vorhanden"] and y["real"] == x["real"]), None)
            if w is not None:
                erg.append({"name": n, "adapter": w["adapter"], "alt_geraete": x.get("geraete"), "neu_geraete": [g["name"] for g in w["geraete"]],
                            "schreiben": bool(x.get("schreiben"))})
        return erg

    def umsteigen(self):
        """Stoppt die von Hand angelegten Dienste aus `umstieg_plan` und legt ihre Dateien nach `<ordner>/umgestiegen/` (nicht mehr gelesen, jederzeit zurückzulegen).
        Danach legt der nächste Abgleich die Verbindungen der Anlage an. Nur ausführen, wenn der Abgleich aktiv ist (sonst bliebe der Adapter unbedient)."""
        if not self.aktiv():
            raise RuntimeError("Der Abgleich ist nicht aktiv (%s), ohne ihn würde nichts neu angelegt" % self.schalter)
        plan = self.umstieg_plan()
        if not plan:
            return []
        frei = sorted(set(self.schreiben_adapter()) | {x["adapter"] for x in plan if x.get("schreiben")})       # eine bisherige Schreibfreigabe geht nicht verloren
        d = self._schalter()
        if frei != self.schreiben_adapter():
            d["schreiben"] = frei
            tmp = self.schalter + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f)
            speicherorte.ersetze(tmp, self.schalter)
            self.log("Umstieg: Schreibfreigabe der bisherigen Konfiguration übernommen für Adapter %s" % ", ".join(frei))
        ziel = os.path.join(self.ordner, "umgestiegen")
        os.makedirs(ziel, exist_ok=True)
        getan = []
        for x in plan:
            self.sc(["disable", "--now", "emm-kommunikator@%s.service" % x["name"]])
            os.replace(os.path.join(self.ordner, x["name"] + ".toml"), os.path.join(ziel, x["name"] + ".toml"))
            self.log("Umstieg: von Hand angelegte Verbindung %s stillgelegt (Datei in umgestiegen/); die Anlage legt Adapter %s neu an" % (x["name"], x["adapter"]))
            getan.append(x["name"])
        self._naechster = 0.0
        self.durchlauf()
        return getan

    def durchlauf(self):
        jetzt = self.jetzt()
        if jetzt < self._naechster:
            return []
        self._naechster = jetzt + self.takt_s
        if not self.aktiv():
            return []
        p = self.plan()
        if p is None:
            return []
        akt, hinweise = p
        if hinweise != self._letzte_hinweise:
            self._letzte_hinweise = hinweise
            for h in hinweise:
                self.log("Hinweis: " + h)
        getan = []
        for x in akt:
            einheit = "emm-kommunikator@%s.service" % x["name"]
            try:
                if x["art"] == "entfernen":
                    self.sc(["disable", "--now", einheit])
                    os.remove(os.path.join(self.ordner, x["name"] + ".toml"))
                    self.log("Verbindung %s entfernt (kein Gerät der Anlage nutzt den Adapter mehr)" % x["name"])
                else:
                    self._schreibe(x["name"], x["text"])
                    rc = self.sc(["enable", "--now", einheit]) if x["art"] == "neu" else self.sc(["restart", einheit])
                    self.log("Verbindung %s %s%s" % (x["name"], "angelegt" if x["art"] == "neu" else "geändert",
                                                      "" if rc == 0 else " (Dienst startet nicht, systemctl Rückgabe %s)" % rc))
                getan.append((x["art"], x["name"]))
            except OSError as ex:
                self.log("Fehler bei %s %s: %s" % (x["art"], x["name"], ex))
        return getan


if __name__ == "__main__":
    if "--umsteigen" in sys.argv:                  # `--umsteigen` zeigt nur den Plan, `--umsteigen --ausfuehren` setzt ihn um (nur mit Go des Besitzers)
        vb = Verbindungen(takt_s=0)
        if "--ausfuehren" in sys.argv:
            print(json.dumps({"umgestiegen": vb.umsteigen()}, ensure_ascii=False))
        else:
            print(json.dumps({"plan": vb.umstieg_plan()}, ensure_ascii=False))
        sys.exit(0)
    # Probelauf ohne etwas zu ändern: zeigt, was der Abgleich tun würde (zum Beispiel `sudo python3 emm_verbindungen.py`)
    p = Verbindungen(takt_s=0).plan()
    print("Anlage nicht lesbar, nichts zu tun" if p is None else json.dumps({"aktionen": [(a["art"], a["name"]) for a in p[0]], "hinweise": p[1]}, ensure_ascii=False))
