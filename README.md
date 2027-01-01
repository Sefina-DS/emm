# EMM – Energy Management Module

EMM ist ein Energiemanagement für Photovoltaik-Anlagen mit oder ohne Speicher. Es läuft auf einem Raspberry Pi oder einem anderen Linux-Rechner in deinem Heimnetz, liest Wechselrichter, Zähler und Shelly-Geräte aus und zeigt alles in einer Weboberfläche. Auf Wunsch schaltet es Verbraucher wie einen Heizstab oder eine Poolpumpe, wenn die Sonne mehr liefert, als das Haus braucht. Die Daten bleiben bei dir.

**Frei für alle.** EMM ist Open Source: Du darfst es kostenlos nutzen, verändern und weitergeben, auch gewerblich. Die Bedingungen stehen in der [Apache License 2.0](LICENSE).

**Stand: Vorabversion (Beta), ohne Gewähr.** EMM liest vor allem. Schalten und Begrenzen passiert nur, wenn du es ausdrücklich freigibst.

![Übersicht mit Stromfluss und Tageswerten](bilder/uebersicht.png)

*Alle Bilder zeigen eine erfundene Beispielanlage.*

## Wohin EMM will

Wechselrichter, Akkus, Wallboxen und Lasten **herstellerunabhängig** gemeinsam führen: sehen, welches Gerät was tut, und sie aufeinander abstimmen. Das ist das Ziel und noch nicht der heutige Stand. Mehr dazu: **[ZIEL.md](ZIEL.md)**.

## EMM achtet auf die Gesundheit deines Akkus

Ein LiFePO4-Akku, der wochenlang nie ganz voll wird, kann seine Zellen nicht angleichen, und der angezeigte Ladestand läuft davon. **Akkupflege** merkt sich, wann der Akku zuletzt voll war, gemessen an Spannung und Strom statt an Prozenten. Ist er überfällig (Vorgabe 30 Tage), lädt EMM ihn ganz voll und stellt danach alles so zurück, wie es war. In der Woche vor der Fälligkeit wird der Akku nicht entladen, damit zuerst die Sonne die Chance hat; erst danach hilft das Netz.

Stand: ab Werk aus, bisher nur für Akkus hinter einem Victron GX. Ladebefehl und Entladesperre sind an einer Anlage geprüft, der selbsttätige Ablauf noch nicht. Zum Vollladen wird auch Strom aus dem Netz genommen.

## Was EMM heute kann

- **Übersicht:** Stromfluss zwischen Erzeugung, Haus, Netz, Akku und geschalteten Lasten, dazu die Statistik für Tag, Woche, Monat und Jahr, am Tag auch mit dem Ladestand des Akkus.
- **Geräte finden:** Ein Knopf sucht im Netz und an den USB-Adaptern. Du entscheidest, was übernommen wird.
- **Anker SOLIX:** Zähler im Netzwerk lesen, Speicher über das Anker-Konto anzeigen (nur lesend, verzögert).
- **Lastautomatik:** schaltet freigegebene Shelly-Verbraucher bei Überschuss. Sie ist anfangs aus und meldet dann nur, was sie tun würde.
- **Leistung von Hand begrenzen:** Growatt mit WLAN-Stick, für eine gewählte Dauer.
- **Hoymiles über OpenDTU-OnBattery regeln:** EMM ist der Stromzähler der DTU, die DTU regelt ihre Wechselrichter selbst (bisher nur bei kleiner Leistung geprüft).
- **Akku über Victron:** Kapazität, Zellspannungen und Temperaturen vom Gerät lesen (LiFePO4), mit Hinweis, wenn der Ladestand nicht zum entnommenen Strom passt.
- **PV-Prognose:** aus der Wetterprognose, getrennt für jede Dachfläche. Nach außen geht nur dein auf zwei Stellen gerundeter Standort.
- **§14a und Einspeisung:** betroffene Geräte und ihre Reihenfolge eintragen, Ein/Aus-Geräte bei einer Begrenzung abschalten (nur mit Haken), eine Begrenzung zur Probe auslösen, Nachweis als PDF.
- **Speichern, auch ohne USB-Stick:** Verlauf und Tagesbilanzen stehen in einer Datenbank. Ein Stick (32 GB reichen für Jahre) hält zusätzlich die Sekundenwerte, ein zweiter kann als Sicherung dienen. Ein neuer Stick lässt sich in der Oberfläche formatieren. Auf Wunsch schreibt EMM seine Werte in eine eigene InfluxDB. Die SD-Karte wird dabei wenig beschrieben; bei einem Stromausfall können dafür bis zu 10 Minuten fehlen.
- **Datensicherung** auf ein NAS (Synology) und **Aktualisierung** aus GitHub-Releases, die bei einem Fehler selbst zum alten Stand zurückkehrt.
- **Fernzugang** über einen verschlüsselten Tunnel, standardmäßig aus.

![Geräteseite mit Erzeuger und schaltbaren Lasten](bilder/geraete.png)

## Eingebaut, aber noch nicht im Alltag erprobt

- **Regler für SolaX-Wechselrichter:** Ein Hauptgerät regelt, die anderen folgen. Er ist ab Werk aus und schreibt nur an Geräte, die du anhakst. Die einzelnen Befehle sind an den Geräten geprüft, das Zusammenspiel im Betrieb noch nicht.
- **Einspeisegrenze (§ 9 EEG):** Ist der Regler an, hält er die eingetragene Grenze ein.
- **Schutz bei Ausfall:** Ein SolaX-Wechselrichter kann abschalten, wenn EMM sich nicht mehr meldet. Was bei welchem Gerät geprüft ist, steht in der [Geräteliste](GERAETELISTE.md).
- **Hoymiles direkt begrenzen** (ohne den Regler der DTU), Überwachung der DTU und Abschalten von Wechselrichtern mit Firmware 2.0.4 bei einer Einspeisegrenze: nur gegen eine Nachbildung geprüft.
- **Schreiben über den SolaX-WLAN-Dongle:** eingebaut, aus EMM heraus noch nicht an einem Gerät erprobt.
- **EEBUS:** Der Dienst für die Steuerbox des Messstellenbetreibers ist ab Werk aus, nur gegen eine simulierte Steuerbox geprüft und nicht zertifiziert.

Verlass dich bei §14a und Einspeisegrenze noch nicht auf EMM. Ob es deine Pflichten gegenüber dem Netzbetreiber erfüllt, ist nicht geprüft.

![Reiter Netzbetreiber](bilder/netzbetreiber.png)

## Noch in Arbeit

- **Akku gezielt laden, entladen oder halten (SolaX Hybrid):** Der Befehl ist eingebaut und an einem X3-Hybrid G4 mit bis zu 8 kW gemessen. Weder Oberfläche noch Automatik benutzen ihn bisher.
- **Akkupuffer:** vor einem sonnigen Mittag Platz im Akku schaffen. Zurzeit wird nur gerechnet, nichts gesendet. Entladen wird nur mit deiner Erlaubnis, und beim Entladen kann Akkustrom ins Netz fließen: Kläre vorher, ob dein Anschluss und deine Verträge das zulassen.
- **§14a:** Stufen oder eine Leistungsvorgabe für Geräte, nicht nur Ein/Aus.

## Unterstützte Geräte

Welche Wechselrichter, Zähler und Verbraucher gehen, über welchen Anschluss und was davon am echten Gerät geprüft ist, steht nur an einer Stelle: in der **[Geräteliste](GERAETELISTE.md)**. Weitere Geräte lassen sich ergänzen, siehe [ENTWICKLUNG.md](ENTWICKLUNG.md).

### Growatt über den WLAN-Stick

EMM liest Growatt-Wechselrichter über einen WLAN-Stick mit der freien Firmware **[OpenInverterGateway](https://github.com/OpenInverterGateway/OpenInverterGateway)**. Welche Sticks passen und wie man die Firmware aufspielt, steht auf der Projektseite. Geprüft haben wir EMM mit einem **ShineWiFi-X**.

- Das ist ein fremdes Projekt. Das Aufspielen geschieht auf eigenes Risiko und kann Garantie oder Gewährleistung berühren.
- Mit der freien Firmware sendet der Stick nichts mehr an die Hersteller-Cloud.
- Ist der Stick eingerichtet, findet ihn die Gerätesuche von EMM im Heimnetz. Gib ihm im Router eine feste Adresse.
- **Leistung begrenzen** geht nur, wenn du es beim Gerät freigibst. Jede Begrenzung hat eine Dauer, danach gilt wieder 100 %.

## Installation

Du brauchst einen Raspberry Pi 3 oder neuer (oder einen anderen Linux-Rechner) mit Debian 12 oder neuer beziehungsweise Ubuntu 22.04 oder neuer im selben Netz wie deine Geräte.

```
wget https://raw.githubusercontent.com/Sefina-DS/emm/main/installation/emm-start.sh
sudo sh emm-start.sh
```

Die ausführliche Anleitung von der leeren SD-Karte bis zur laufenden Oberfläche: **[installation/ANLEITUNG.md](installation/ANLEITUNG.md)**.

## Erste Schritte

1. Öffne im Browser die Adresse, die die Installation am Ende nennt.
2. **Ändere das Passwort.** Ansehen geht ohne Anmeldung, zum Einstellen und Schalten meldest du dich mit `emm` / `emm@2026` an. Dieses Passwort ist öffentlich bekannt.
3. **Einstellungen, Anlage:** Standort und Akku eintragen.
4. **Einstellungen, Geräte:** „Gerät hinzufügen“, „Geräte suchen“ und übernehmen, was zu deiner Anlage gehört.

Betreibe EMM nur in deinem Heimnetz und gib die Oberfläche nie per Portfreigabe ins Internet frei.

## Fernzugang: Hilfe und gemeinsame Entwicklung

Mit dem Fernzugang (WireGuard) kann sich ein Betreuer auf dein Gerät verbinden. Er ist **aus, bis du ihn selbst einschaltest**, und du kannst ihn jederzeit wieder ausschalten. Anleitung: **[installation/FERNZUGANG.md](installation/FERNZUGANG.md)**.

**Für die Weiterentwicklung empfehlen wir ihn:** Wer ein Gerät hat, das EMM noch nicht oder nur teilweise kann, hilft am meisten, wenn ein Entwickler für eine Weile darauf zugreifen darf. So lassen sich Fehler an der echten Anlage nachvollziehen und neue Geräte anbinden, ohne hin und her zu schreiben.

Überlege dir, wem du das erlaubst. Mit dem optionalen SSH-Zugang arbeitet der Betreuer auf deinem Gerät und kann von dort auch Geräte in deinem Heimnetz erreichen. Schalte den Zugang nach der Arbeit wieder aus.

## Für Entwickler

Aufbau des Projekts, Tests und wie ein neues Gerät angebunden wird: [ENTWICKLUNG.md](ENTWICKLUNG.md). Fehlermeldungen und Wünsche bitte als Issue. Entferne vorher Passwörter, Adressen und Seriennummern aus Protokollen und Bildern.

## Lizenz

Apache License 2.0, siehe `LICENSE` und `NOTICE`. Hersteller- und Produktnamen sind Marken ihrer Inhaber.
