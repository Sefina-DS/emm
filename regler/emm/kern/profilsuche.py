"""Wo liegen die Geräteprofile (TOML)? Eine gemeinsame Suchliste für alle Module, damit der Kern keinen Hersteller-Modul dafür braucht.

Reihenfolge: Umgebungsvariable `EMM_PROFILE`, der Ordner der installierten Instanz (`/opt/emm-poller/profile`), danach der Projektordner
`werkzeuge/geraeteschicht/profile`. Die Liste wird in-place verändert (Tests), darum immer dieselbe Liste verwenden: `profilsuche.SUCHE`.
"""
import os

SUCHE = [os.environ.get("EMM_PROFILE", ""), "/opt/emm-poller/profile",
         os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "geraeteschicht", "profile")]
