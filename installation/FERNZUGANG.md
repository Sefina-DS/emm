# Fernzugang einrichten

Mit dem Fernzugang kann ein Betreuer sich über einen verschlüsselten Tunnel (WireGuard) mit deinem EMM-Gerät verbinden, zum Beispiel für Updates, Fehlersuche und Einrichtung. Du brauchst ihn nur, wenn dir jemand aus der Ferne helfen soll. Er ist **standardmäßig aus** und nur du schaltest ihn ein, in den Einstellungen unter dem Reiter „Fernzugang“. Du kannst ihn jederzeit mit einem Klick wieder ausschalten.

## Was du dafür brauchst

- Ein laufendes EMM-Gerät (Raspberry Pi oder Linux-Rechner) mit Internetzugang. Die Oberfläche erreichst du im Browser unter der Adresse des Geräts.
- Einen **Betreuer**, der einen WireGuard-Server betreibt. Er schickt dir nach deiner Beitrittsdatei eine Antwortdatei zurück. Beides sind kleine Textdateien.
- Ein paar Minuten Zeit. Beim ersten Einschalten installiert das Gerät zwei kleine Pakete (`wireguard-tools` und `nftables`).

## Was der Fernzugang zulässt und was nicht

- Dein Gerät baut den Tunnel nach außen auf. Das ist seine einzige ausgehende Verbindung dafür.
- Zugreifen darf danach **nur dein Betreuer**, und nur auf SSH und die EMM-Oberfläche des Geräts. **Der Tunnel führt nicht in dein Heimnetz.** Erlaubst du zusätzlich den SSH-Zugang (siehe unten), arbeitet der Betreuer auf dem Gerät und kann von dort auch Geräte in deinem Heimnetz erreichen.
- Dein Gerät sieht im Tunnel **nichts**: keine anderen Geräte und nicht das Netz des Betreuers. Es baut im Tunnel selbst keine Verbindungen auf und leitet nichts weiter.
- Der geheime Schlüssel entsteht auf deinem Gerät und verlässt es nie. Die Beitrittsdatei enthält nur den öffentlichen Teil.
- EMM lehnt zu weite Freigaben ab: Als Zugriffsadressen sind nur einzelne Rechner erlaubt, nie ein ganzes Netz.
- Dein normales Netz (zu Wechselrichtern, Zählern, Shelly und dem Router) bleibt davon unberührt.

## Schritt für Schritt

Öffne die Oberfläche des Geräts, **Einstellungen**, Reiter **Fernzugang**.

**1. Freigabecode festlegen (nur beim ersten Mal).** Die Anmeldung der Oberfläche allein reicht dafür nicht: Damit nicht jeder im Heimnetz den Fernzugang einschalten kann, verlangt EMM zusätzlich einen Freigabecode. Lege ihn jetzt selbst fest (mindestens 8 Buchstaben oder Ziffern, Eingabe zweimal) und notiere ihn dir, zum Beispiel in deinem Passwortmanager. Wer als Erster im Heimnetz diese Seite öffnet, legt den Code fest: Mach das bitte selbst, bevor es ein anderer tut.

**2. Fernzugang vorbereiten.** Trage einen Namen für dein Gerät ein (zum Beispiel „Haus Mustermann“), den Freigabecode, setze den Haken und klicke auf **„Fernzugang vorbereiten“**. Das Gerät erzeugt einen Schlüssel und die Beitrittsdatei. Es wird noch **kein** Tunnel aufgebaut.

**3. Beitrittsdatei an den Betreuer schicken.** Der Text erscheint in einem Feld. Mit „Kopieren“ legst du ihn in die Zwischenablage, mit „Als Datei speichern“ wird eine Textdatei daraus. Schicke ihn deinem Betreuer. Er enthält nichts Geheimes.

**4. Antwortdatei einspielen.** Dein Betreuer legt dein Gerät auf seinem Server an und schickt dir die Antwortdatei zurück. Füge ihren Inhalt in das Feld ein und klicke auf **„Antwortdatei prüfen“**. EMM beschreibt dir in einem Satz, was darin steht: mit welchem Server das Gerät sich verbindet, welche Adresse es im Tunnel bekommt und wer zugreifen darf. Passt das zu dem, was du mit deinem Betreuer besprochen hast, gibst du den Freigabecode ein und klickst auf **„Bestätigen und Tunnel starten“**.

**5. Warten, bis es verbunden ist.** Der Stand springt auf **„Verbunden“**, sobald der Server antwortet. Das dauert wenige Sekunden.

**Ausschalten:** Der Knopf „Fernzugang ausschalten“ trennt den Tunnel sofort, ohne Code. „Wieder einschalten“ braucht den Freigabecode. Mit **„Zurücksetzen“** löschst du Schlüssel und Konfiguration; ein neuer Fernzugang beginnt dann wieder bei Schritt 2, und dein Betreuer muss dein Gerät auf dem Server neu eintragen.

**Freigabecode ändern:** Im Reiter unter „Freigabecode ändern“, mit dem bisherigen Code.

**Freigabecode vergessen:** Melde dich per SSH am Gerät an und führe aus: `sudo python3 /opt/emm-update/emm_fernzugang.py code`. Das erzeugt einen neuen Code und zeigt ihn dir an.

## Wenn etwas nicht klappt

| Meldung oder Stand | Was es bedeutet und was du tust |
| --- | --- |
| „Der Freigabecode stimmt nicht.“ | Code falsch eingegeben. Nach fünf Fehlern ist das Einschalten zehn Minuten gesperrt. |
| „Es gibt noch keinen Freigabecode.“ | Lege zuerst einen fest (Schritt 1). |
| „Die Pakete … lassen sich nicht installieren.“ | Das Gerät hat keine Internetverbindung oder keinen Zugriff auf die Paketquellen. Verbindung prüfen und noch einmal versuchen. |
| „Der Tunnel startet nicht.“ | Endpoint oder Schlüssel in der Antwortdatei stimmen nicht, oder das System erlaubt keinen WireGuard-Tunnel (bei Containern muss der Verwalter des Hosts das freigeben). Frag deinen Betreuer. |
| „Erlaubte Adresse … ist keine gültige Adresse“ oder „muss eine einzelne Adresse sein“ | In der Antwortdatei steht bei `Erlaubt:` ein Netz oder ein Tippfehler. Dein Betreuer muss die Datei korrigieren. |
| „Der Fernzugang ist schon eingerichtet.“ | Für einen Neubeginn zuerst „Zurücksetzen“. |
| Stand „Eingeschaltet, aber nicht verbunden“ | Der Server antwortet nicht. Meist stimmt die Adresse (Endpoint) nicht, der Betreuer hat das Gerät noch nicht eingetragen oder der Router leitet den Port nicht weiter. |
| „Der Helfer antwortet nicht.“ | Der Dienst `emm-update` läuft nicht. Auf dem Gerät: `sudo systemctl status emm-update`. |

Eine Spur im Protokoll findest du am Ende der Seite im Abschnitt „Protokoll“.

## Was auf deinem Gerät entsteht

| Was | Wo | Rechte |
| --- | --- | --- |
| privater Schlüssel | `/etc/emm/fernzugang/schluessel.key` und `/etc/wireguard/emm0.conf` | nur root |
| Freigabecode (nur ein Hash) | `/etc/emm/fernzugang/code.json` | nur root |
| Firewallregeln | `/etc/emm/fernzugang/regeln.nft`, Tabelle `inet emm_fernzugang` | nur root |
| Beitrittsdatei, Status, Protokoll | `/var/lib/emm-fernzugang/` | lesbar |

Der Tunnel läuft als Dienst `wg-quick@emm0`. Die Oberfläche legt nur Anforderungen ab; ein Helfer im Update-Dienst (root) führt sie aus. Das Protokoll `/var/lib/emm-fernzugang/protokoll.log` zeigt Ein- und Ausschalten und fehlgeschlagene Versuche.

## Für den Betreuer: die Dateiformate (Version 1)

Beitrittsdatei (Gerät an Betreuer):

```
EMM-Fernzugang-Beitritt 1
Instanz: 123e4567-e89b-42d3-a456-426614174000
Name: Haus Mustermann
Oeffentlicher-Schluessel: <44 Zeichen>
```

Antwortdatei (Betreuer an Gerät), eine Angabe je Zeile:

```
EMM-Fernzugang-Antwort 1
Server-Schluessel: <öffentlicher Schlüssel des Servers, 44 Zeichen>
Endpoint: vpn.example.org:51820
Adresse: 198.51.100.23/32
Erlaubt: 198.51.100.2/32
Preshared: <optional, 44 Zeichen>
SSH-Benutzer: <Benutzer auf dem Gerät, optional>
SSH-Schluessel-1: <öffentlicher SSH-Schlüssel, optional>
SSH-Schluessel-2: <ein weiterer Rechner, optional, bis -4>
```

`Adresse` ist die Tunnel-Adresse des Geräts (`/32`). `Erlaubt` sind die Verwaltungsadressen des Betreuers (bis zu vier, mit Komma getrennt, jeweils `/32` oder `/128`); nur von dort kommen SSH und die Oberfläche herein. Ein Netz oder `0.0.0.0/0` wird abgelehnt. `Preshared` ist optional und muss zum Server passen.

**SSH-Zugang für den Betreuer (optional):** `SSH-Benutzer` und mindestens ein `SSH-Schluessel-N` gehören zusammen (bis zu vier Schlüssel, einer je Rechner). Es sind die **öffentlichen** SSH-Schlüssel (`ssh-ed25519`, `ecdsa-sha2-nistp256/384/521` oder `ssh-rsa`, ohne Optionen). EMM trägt sie beim Einschalten des Tunnels für den genannten Benutzer in `~/.ssh/authorized_keys` ein, zulässig nur von den Verwaltungsadressen, mit dem Kennzeichen `emm-fernzugang-` im Kommentar. Beim Ausschalten und Zurücksetzen entfernt EMM genau diese Zeilen wieder, fremde Einträge bleiben unberührt. Den Benutzer muss es auf dem Gerät geben. Die Prüfung der Antwortdatei nennt dem Besitzer in Klartext, wer sich als welcher Benutzer anmelden darf. Es werden keine Passwörter übertragen.

## Stand

Der Ablauf ist in Tests und an einem Gerät in einem Container mit einem echten WireGuard-Server durchgespielt (Tunnel mit Handshake, Zugriff nur von der Verwaltungsadresse). Nicht geprüft sind der Ablauf auf einem Raspberry Pi, die Verbindung aus einem fremden Netz über das Internet und das Verhalten nach einem Neustart des Geräts.
