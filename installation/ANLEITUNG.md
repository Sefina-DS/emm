# EMM auf einem Raspberry Pi einrichten (für Einsteiger)

Diese Anleitung bringt Sie von einer leeren SD-Karte zur laufenden Oberfläche von EMM. Sie brauchen dafür keine Vorkenntnisse, nur einen Raspberry Pi (ab Modell 3), eine SD-Karte, ein Netzwerkkabel oder WLAN und einen zweiten Rechner.

**Stand der Prüfung:** Das Startskript ist in einer Testumgebung mit Debian 13 geprüft. Auf einem frischen Raspberry Pi mit der SD-Karte aus dieser Anleitung ist es noch nicht durchgespielt worden. Berichten Sie bitte, wenn etwas anders läuft.

## 1. Betriebssystem auf die SD-Karte

1. Laden Sie den „Raspberry Pi Imager“ von raspberrypi.com herunter und starten Sie ihn.
2. Wählen Sie als Betriebssystem **Raspberry Pi OS Lite (64-bit)** (unter „Raspberry Pi OS (other)“). Debian 12 oder neuer und Ubuntu 22.04 oder neuer gehen auch.
3. Öffnen Sie vor dem Schreiben die Einstellungen (Zahnrad): Rechnername (zum Beispiel `emm`), Benutzername und Passwort, **SSH aktivieren**, und wenn Sie kein Kabel nutzen, Ihr WLAN eintragen.
4. Schreiben Sie die Karte, stecken Sie sie in den Pi und schalten Sie ihn ein. Nach etwa zwei Minuten ist er im Netzwerk.

## 2. Mit dem Pi verbinden und aktualisieren

Auf Ihrem Rechner (Windows: PowerShell, Mac und Linux: Terminal):

```
ssh <Ihr Benutzername>@emm.local
```

Dann das System aktualisieren und neu starten:

```
sudo apt update && sudo apt full-upgrade -y
sudo reboot
```

Nach einer Minute wieder mit `ssh` verbinden.

## 3. EMM installieren (zwei Zeilen)

```
wget https://raw.githubusercontent.com/Sefina-DS/emm/main/installation/emm-start.sh
sudo sh emm-start.sh
```

Das Skript zeigt zuerst, welche Version es installieren würde und was es tun wird, und fragt einmal nach. Mit `j` geht es weiter. Es lädt das Release herunter, vergleicht die Prüfsumme, legt den Benutzer `emm` und die Ordner an, spielt EMM ein und startet die Dienste. Am Ende steht die Adresse der Oberfläche.

Möchten Sie vorher nur sehen, was passieren würde: `sudo sh emm-start.sh --pruefen`. Dabei wird nichts verändert.

### Speicher: SD-Karte genügt, ein USB-Stick wird empfohlen

EMM läuft auch nur mit der SD-Karte: Die Messwerte im Sekundentakt liegen dann im Arbeitsspeicher, dauerhaft gespeichert werden Fünf-Minuten-Werte und Tagesbilanzen in einer Datenbank. Wer die Sekundenwerte sieben Tage behalten will, steckt einen USB-Stick ein (**32 GB** reichen für Jahre) und richtet ihn nach der Installation in der Oberfläche ein, siehe „Netzwerk und Datenspeicher“.

Außerdem legt die Installation eine Journal-Begrenzung an (höchstens 1 GB, drei Monate, bleibt nach einem Neustart) und setzt bei Zeitzonen in Deutschland, Österreich und der Schweiz die WLAN-Region (`WLAN_REGION=DE`, wirkt nach dem nächsten Start; nur wenn ein WLAN-Gerät vorhanden ist). Prognose, Lastautomatik, Sicherung und Log-Pflege werden mit eingeschaltet (`ZUSATZDIENSTE=nein` lässt sie aus). Sie tun zunächst nichts: Die Prognose wartet auf den Standort, die Lastautomatik schaltet nichts ohne Ihr Einschalten und freigegebene Lasten, die Sicherung überträgt erst mit „Sicherung aktiv“ und Ihren NAS-Angaben, die Log-Pflege komprimiert nachts alte Dateien. Stand: nur mit Attrappen getestet, noch nicht auf einem frisch aufgesetzten Pi.

Hat der Rechner ein WLAN-Gerät, macht die Installation das WLAN robuster: Er verbindet sich unbegrenzt oft neu (statt viermal), das Stromsparen ist aus, und beim WLAN des Raspberry Pi wechselt die Firmware nicht selbst die Funkzelle und übernimmt nicht die WPA-Anmeldung. Das wirkt nach dem nächsten Start. Geht der Netzzugang über WLAN, ist bei einer frischen Installation auch die WLAN-Überwachung im Watchdog eingeschaltet. Abschalten: `WLAN_STABIL=nein` oder die Dateien `90-emm-wlan.conf` und `emm-wlan-stabil.conf` entfernen. Ein Kabel bleibt die stabilere Lösung.

**Anmeldung:** Ansehen geht ohne Anmeldung, zum Einstellen und Schalten meldest du dich als `emm` an. Das Standardpasswort ist `emm@2026`; es steht öffentlich in der Anleitung, **ändere es** unter Einstellungen, „System“, „Anmeldung“. Mit „Angemeldet bleiben“ fragt derselbe Browser nicht mehr (je Adresse einmal anmelden). Dort lässt sich der Passwortschutz auch ganz ausschalten. Passwort vergessen: die Datei `zugaenge/anmeldung.json` im Datenordner löschen.

## 4. Einrichten

1. Öffnen Sie die genannte Adresse im Browser (zum Beispiel `http://emm.local/`).
2. **Einstellungen, Anlage:** Standort eintragen.
3. **Einstellungen, Geräte:** „Gerät hinzufügen“, dann „Geräte suchen“. Unter „Was gibt es bei dir?“ haken Sie an, was Sie haben (USB-RS485-Adapter, Shellys, Modbus TCP, OpenDTU). Gefundene Geräte erscheinen unter „Neu“ und lassen sich dort einrichten.
4. Der **Regler ist nach der Installation aus.** Er sendet erst etwas, wenn Sie ihn in den Einstellungen einschalten.

## RS485-Adapter für Wechselrichter und Zähler

Für die Abfrage über RS485 empfehlen wir den **Waveshare „USB TO RS485 (C)“** (Industrial Grade, isoliert, Chip FT232RNL). Mit diesem Adapter ist EMM geprüft. Andere USB-RS485-Adapter können funktionieren, sind aber nicht geprüft.

- Stecken Sie den Adapter an und verdrahten Sie ihn mit dem Gerät (A, B und Masse). Mehrere Adapter sind möglich, jeder erkennt EMM an seiner Seriennummer, nicht an der Nummer des USB-Anschlusses. Die Reihenfolge des Einsteckens spielt keine Rolle.
- Unter **Einstellungen, Geräte** den Adapter suchen lassen und das gefundene Gerät einrichten. EMM legt die Verbindung selbst an und startet den Abfrage-Dienst. Sie müssen nichts von Hand eintragen. Nimmt man das Gerät wieder aus der Anlage, verschwindet die Verbindung ebenfalls.
- Der Installer legt für Adapter mit FTDI-Chip eine kurze Latenz fest (`/etc/udev/rules.d/99-emm-rs485.rules`, ohne Seriennummern). Sie wirkt beim nächsten Einstecken.
- Der Abfrage-Dienst fragt nur ab. Es wird nichts an das Gerät gesendet.

**Stand:** Das Anlegen der Verbindung ist in Tests mit Attrappen geprüft, an einem echten Adapter noch nicht. Eine Anlage, in der Sie die Verbindung schon von Hand angelegt haben (`/etc/emm/kommunikator/*.toml`), bleibt unberührt.

## Wechselrichter über den WLAN-Dongle (ohne Kabel)

Ein Wechselrichter mit WLAN-Dongle lässt sich statt über RS485 auch über das Heimnetz lesen (Modbus TCP, Port 502). Geben Sie dem Dongle im Router eine feste Adresse, suchen Sie unter „Geräte“ mit angehaktem „Modbus TCP“ und richten Sie den gefundenen Wechselrichter ein. Wird er zugleich über einen RS485-Adapter gefunden, wählen Sie beim Einrichten bei „Gelesen über“ einen der beiden Wege: Jedes Gerät wird über genau einen Weg gelesen. Zum Wechseln entfernen Sie das Gerät und richten es neu ein, die Angaben zu den Modulen bleiben erhalten.

Über den Dongle wird nur gelesen: Einstellungen am Wechselrichter ändern, ihn regeln oder seine Uhr stellen geht nur über RS485. Gelesen wird etwa alle 20 Sekunden mit Pausen zwischen den Anfragen, damit auch die Cloud des Herstellers zum Zug kommt. Wo möglich, ist das Kabel die bessere Wahl.

## Lasten und Lastautomatik

1. **Gerät suchen und einrichten:** Einstellungen, Geräte, „Gerät hinzufügen“, den Shelly als Last einrichten.
2. **Freigeben:** Unter Einstellungen, Lasten, jede Last ankreuzen, die die Automatik schalten darf. Ohne Freigabe schaltet sie nichts.
3. **Einschalten:** dort „Automatik aktiv“. Der Dienst startet dann von selbst (spätestens nach einer halben Minute).

Ohne eingerichtete Last läuft die Lastautomatik nicht, und das ist richtig so: Unter „Informationen“ steht dann „läuft noch nicht“.

| Meldung | Bedeutung und was zu tun ist |
|---|---|
| „offline (Shelly antwortet nicht)“ | Strom und WLAN am Shelly prüfen. Die Automatik lässt ihn so lange aus und nimmt die anderen Lasten. |
| „keine Last ist für sie freigegeben“ | Schritt 2 |
| „Dienst emm-lastautomatik läuft nicht“ | Eine halbe Minute warten. Bleibt der Hinweis, den Rechner neu starten. |

## Netzwerk und Datenspeicher

Unter Einstellungen, System, stehen die Verbindung (WLAN-Name, IP-Adresse, Subnetzmaske, Gateway) und die Laufwerke. Die Schnittstellen erkennt EMM selbst; bei der „Fehlerbehandlung“ werden nur Ein/Aus und Zeiten eingestellt.

**USB-Stick** (schont die SD-Karte): Stick einstecken, unter System, Speicher eine Rolle wählen. Er muss mit ext4 formatiert und leer sein (oder schon von EMM stammen). Ein neuer Stick ist meist anders formatiert: dann „Formatieren als Daten-Stick“ oder „… als Sicherungs-Stick“ wählen. EMM zeigt vorher, was verloren geht, und formatiert erst, wenn du „löschen“ eintippst; von selbst formatiert es nie. Konfiguration und Datenbank bleiben auf der SD-Karte.

- **Daten-Stick:** Die Messwerte im Sekundentakt werden auf den Stick geschrieben, dazu täglich eine Kopie der Datenbank. Wird er gezogen, ist voll oder defekt, schreibt EMM in den Arbeitsspeicher weiter; ist er wieder da, werden die noch vorhandenen Stunden (höchstens die letzten zwei bis drei) nachgetragen. Vor dem Abziehen „Entfernen“ wählen.
- **Sicherungs-Stick:** täglich eine Sicherung von Einstellungen, Berichten und Datenbank, ohne Zugangsdaten. Nach einer Neuinstallation: Stick einstecken, „Als Sicherungs-Stick verwenden“, dann „Sicherung einspielen“.

**Externe Datenbank** (freiwillig): unter System, Speicher kann EMM seine Werte zusätzlich in eine eigene InfluxDB schreiben, je 5 Minuten, Stunde oder Tag. War sie nicht erreichbar, wird nachgeholt.

**Liegen bei dir noch alle Daten auf dem Stick** (ältere Installation mit `DATENTRAEGER`)? Alles läuft so weiter. Wer auf die neue Aufteilung wechseln möchte (Einstellungen und Datenbank auf die SD-Karte, Stick nur noch für die Sekundenwerte), prüft zuerst:

```
sudo python3 /opt/emm-update/emm_umhaengen.py
```

Meldet die Prüfung „Bereit“, hängt `--ausfuehren` um. EMM hält dabei kurz an, geschaltete Lasten gehen aus. Scheitert ein Schritt, wird der alte Zustand wiederhergestellt; `--zurueck` macht den Umzug auch später rückgängig. Auf dem Stick wird nichts gelöscht.

## Wenn etwas nicht klappt

| Meldung | Was tun |
| --- | --- |
| „Bitte als root ausführen“ | Den Befehl mit `sudo` davor starten. |
| „Die Release-Liste lässt sich nicht laden“ | Internetverbindung des Pi prüfen (`ping 1.1.1.1`, `ping github.com`). |
| „Python 3.11 oder neuer ist nötig“ | Das System ist zu alt; Raspberry Pi OS Bookworm oder neuer verwenden. |
| „Es gibt kein passendes Release“ | Es gibt noch kein stabiles Release. Mit `sudo KANAL=beta sh emm-start.sh` ein Beta installieren. |
| „Die Prüfsumme des Archivs stimmt nicht“ | Es wird nichts installiert. Später noch einmal starten; bleibt es so, bitte melden. |
| Etwas anderes | Das Skript lässt sich gefahrlos erneut starten. Die Meldungen davor zeigen, wo es hing. |

## Aktualisieren

EMM meldet neue Versionen selbst (Leiste am oberen Rand und Einstellungen, Reiter „Aktualisierung“). Das Startskript ein zweites Mal auszuführen ist ebenfalls ein Update; Daten und Einstellungen bleiben erhalten.

## Was das Skript bewusst nicht tut

- Es richtet **keinen Fernzugang und keinen Tunnel** ein. Wer einen Betreuer Zugriff geben möchte, schaltet das später in den Einstellungen selbst ein (Reiter „Fernzugang“, Anleitung: [FERNZUGANG.md](FERNZUGANG.md)).
- Es schaltet keine Geräte und trägt keine Zugangsdaten ein.
- Es installiert nur, was in der Release-Prüfsumme steht. Eine falsche Prüfsumme bricht ab.
