"""Migration 2 (`PLAN_GERAETE.md`, Schritt 2): Das Geräteregister `konfig/geraete.json` wird aus `anlage.json` und `lasten.json` aufgebaut.

Nur ergänzend: die bisherigen Dateien bleiben unverändert und gelten weiter (ein älterer Programmstand liest sie wie bisher). Der Akku des ersten Akku-fähigen
Wechselrichters bekommt die bisherige Anlagenkapazität. Es wird kein Gerät geschaltet. Wiederholbar: ein vorhandenes Register wird nur ergänzt.
"""
import os

NR = 2


def schritt(konfig_ordner, daten_ordner, ausgabe=print):
    from emm.kern import geraeteregister
    if not os.path.isdir(os.path.join(daten_ordner, "konfig")):
        ausgabe("  Kein Konfigurationsordner, nichts aufzubauen.")
        return []
    reg = geraeteregister.aufbauen(daten_ordner)
    namen = sorted(k for k in reg["geraete"])
    ausgabe("  Geräteregister: %d Gerät(e) %s" % (len(namen), ", ".join(namen)))
    return namen
