# EMM – Energy Management Module

EMM ist ein Energiemanagement für Photovoltaik-Anlagen mit oder ohne Speicher. Es läuft auf einem Raspberry Pi oder einem anderen Linux-Rechner in deinem Heimnetz, liest Wechselrichter, Zähler und Shelly-Geräte aus und zeigt alles in einer Weboberfläche. Auf Wunsch schaltet es Verbraucher wie einen Heizstab oder eine Poolpumpe, wenn die Sonne mehr liefert, als das Haus braucht. Die Daten bleiben bei dir.

**Frei für alle.** EMM ist Open Source: Du darfst es kostenlos nutzen, verändern und weitergeben, auch gewerblich. Die Bedingungen stehen in der [Apache License 2.0](LICENSE).

**Stand: Vorabversion (Beta), ohne Gewähr.** EMM liest vor allem. Schalten und Begrenzen passiert nur, wenn du es ausdrücklich freigibst.

![Übersicht mit Stromfluss und Tageswerten](bilder/uebersicht.png)

*Alle Bilder zeigen eine erfundene Beispielanlage.*

## Was EMM kann

- **Übersicht:** Stromfluss zwischen Erzeugung, Haus, Netz, Akku und geschalteten Lasten, dazu die Statistik für Tag, Woche, Monat und Jahr.
- **Geräte finden:** Ein Knopf sucht im Netz und an den USB-Adaptern. Du entscheidest, was übernommen wird.
- **Lastautomatik:** schaltet freigegebene Shelly-Verbraucher bei Überschuss. Sie ist anfangs aus und meldet dann nur, was sie tun würde.
- **PV-Prognose:** aus der Wetterprognose, getrennt für jede Dachfläche. Nach außen geht nur dein auf zwei Stellen gerundeter Standort.
- **Datensicherung** auf ein NAS (Synology) und **Aktualisierung** aus GitHub-Releases, die bei einem Fehler selbst zum alten Stand zurückkehrt.
- **Fernzugang** über einen verschlüsselten Tunnel, standardmäßig aus.

![Geräteseite mit Erzeuger und schaltbaren Lasten](bilder/geraete.png)

## Unterstützte Geräte

Die vollständige Liste mit allen Anschlusswegen und dem Prüfstand je Gerät steht in der **[Geräteliste](GERAETELISTE.md)**. Hier die Kurzfassung:

| Gerät | Anschluss | Stand |
|---|---|---|
| SolaX X3-Hybrid G4, X3-PRO G2, X3-MIC G2 | USB-RS485 (Kabel) | läuft an einer echten Anlage |
| SolaX-Wechselrichter über WLAN-Dongle | Modbus TCP | Lesen läuft an einer echten Anlage |
| Growatt über WLAN-Stick mit [OpenInverterGateway](#growatt-über-den-wlan-stick) | WLAN (HTTP) | läuft an einer echten Anlage, Leistung begrenzbar |
| Hoymiles und andere über OpenDTU | WLAN (HTTP) | Lesen läuft an einer echten Anlage, Regeln noch nicht geprüft |
| Shelly-Schalter und -Steckdosen (mit Leistungsmessung) | WLAN | läuft an echten Anlagen |
| Shelly 3EM und Pro 3EM als Netzzähler | WLAN | läuft an einer echten Anlage |
| Chint DTSU666 (Netzzähler) | USB-RS485 | läuft an einer echten Anlage |
| Carlo Gavazzi EM24 (Netzzähler) | Modbus TCP | Lesen getestet |
| Victron GX (Akku und Werte hinter dem Gateway) | Modbus TCP | Lesen läuft an einer echten Anlage |

Als USB-RS485-Adapter ist der Waveshare „USB TO RS485 (C)“ (isoliert, FT232) geprüft. Weitere Geräte lassen sich ergänzen, siehe [ENTWICKLUNG.md](ENTWICKLUNG.md).

## Growatt über den WLAN-Stick

EMM liest Growatt-Wechselrichter über einen WLAN-Stick mit der freien Firmware **[OpenInverterGateway](https://github.com/OpenInverterGateway/OpenInverterGateway)**. Welche Sticks passen und wie man die Firmware aufspielt, steht auf der Projektseite. Geprüft haben wir EMM mit einem **ShineWiFi-X**.

- Das ist ein fremdes Projekt. Das Aufspielen geschieht auf eigenes Risiko und kann Garantie oder Gewährleistung berühren.
- Mit der freien Firmware sendet der Stick nichts mehr an die Hersteller-Cloud.
- Ist der Stick eingerichtet, findet ihn die Gerätesuche von EMM im Heimnetz. Gib ihm im Router eine feste Adresse.
- **Leistung begrenzen** geht nur, wenn du es beim Gerät freigibst. Jede Begrenzung hat eine Dauer, danach gilt wieder 100 %.

## Akku laden und entladen (SolaX Hybrid, in Arbeit)

**Noch in keiner veröffentlichten Version.** Woran wir arbeiten:

- EMM kann den Akku eines SolaX-Hybrid **gezielt laden, entladen oder anhalten**, mit vorgegebener Leistung. An einem X3-Hybrid G4 mit 8 kW haben wir das über RS485 gemessen: Laden und Entladen bis 8 kW, Halten bei 0 W.
- Die Vorgabe gilt nur kurz. Bleiben die Befehle aus, arbeitet der Wechselrichter nach etwa 20 Sekunden wieder wie eingestellt.
- Die Leistung bleibt innerhalb dessen, was Wechselrichter, Batteriesystem und gerade anliegende PV-Leistung zulassen.
- **Akkupuffer:** Ist mittags mehr Sonne zu erwarten, als Haus, Einspeisegrenze und Akku aufnehmen, soll vorher Platz geschaffen werden. Entladen nur, wenn du es erlaubst, und nie unter den Ladestand, den du einstellst (Vorschlag 30 %). Zurzeit wird das nur gerechnet, nichts gesendet.

Beim Entladen kann Akkustrom ins Netz fließen. Kläre vorher, ob dein Anschluss und deine Verträge das zulassen.

## Netzbetreiber: §14a EnWG, Einspeisegrenze und EEBUS

Netzbetreiber dürfen steuerbare Verbraucher wie Wallbox oder Wärmepumpe bei Engpässen begrenzen. Dafür gibt es in EMM den Reiter **Netzbetreiber**:

- **Geräte und Priorität:** Du trägst ein, was betroffen ist und was zuerst zurücktreten soll.
- **Schalten:** Ab Werk rechnet EMM nur mit. Setzt du den Haken, schaltet es verknüpfte Ein/Aus-Geräte bei einer Begrenzung wirklich aus. Stufen oder eine Leistungsvorgabe kann es noch nicht.
- **Probe:** Du kannst eine Begrenzung für einige Minuten selbst auslösen und sehen, ob die richtigen Geräte reagieren.
- **Einspeisegrenze (§ 9 EEG):** Du trägst ein, wie viel du einspeisen darfst. EMM drosselt damit noch nichts.
- **Nachweis:** Vorgaben und Störungen werden mitgeschrieben, als PDF herunterladbar.
- **EEBUS:** Der Dienst für die Steuerbox des Messstellenbetreibers wird mitinstalliert, der Empfang ist ab Werk aus. Er ist bisher **nur gegen eine simulierte Steuerbox geprüft** und nicht zertifiziert.

Verlass dich dafür noch nicht auf EMM. Ob es deine Pflichten gegenüber dem Netzbetreiber erfüllt, ist nicht geprüft.

![Reiter Netzbetreiber](bilder/netzbetreiber.png)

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
