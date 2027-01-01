# EMM: ein Kopf für deine ganze Anlage

**Zwei Wechselrichter, zwei Akkus, drei Apps – und keine weiß, was die anderen tun.**

EMM soll das ändern: Wechselrichter, Akkus, Wallboxen und Verbraucher **verschiedener Hersteller** an einer Stelle sehen und gemeinsam führen.

![Schaubild: EMM misst und steuert Wechselrichter, Akkus, Zähler, Gebäudeteile, Wallboxen und dynamische Lasten](bilder/ziel.svg)

## Was du davon hast

| | |
|---|---|
| **Alles sehen** | Welcher Wechselrichter liefert, welcher Akku lädt, welcher Gebäudeteil verbraucht. |
| **Frei kaufen** | Du bist nicht an eine Marke gebunden. Neues passt zum Vorhandenen. |
| **Zusammen statt gegeneinander** | Die Akkus stimmen sich ab, statt sich gegenseitig leerzuräumen. |
| **Sonne nutzen** | Heizung, Wärmepumpe und andere Lasten laufen, wenn genug da ist. |
| **Auto laden** | Wallboxen verschiedener Hersteller laden dynamisch mit dem, was gerade übrig ist. |
| **Vorgaben einhalten** | Einspeisegrenze und §14a für die Anlage als Ganzes. |
| **Daheim bleiben** | EMM läuft auf einem kleinen Rechner bei dir. |

## Wie weit wir sind

Das Schaubild zeigt das **Ziel**. Gebaut ist davon schon ein Teil:

| Baustein | Stand |
|---|---|
| Geräte finden und gezielt einbinden | in Arbeit |
| Zähler am Netz und beliebig viele im Haus | als Nächstes |
| Übersicht je Wechselrichter | offen |
| Leistung und Akku steuern | SolaX: Leistungsvorgabe eingebaut, im Betrieb noch nicht erprobt. Victron: Akku laden und Entladung sperren. Hoymiles: über OpenDTU-OnBattery, bei kleiner Leistung geprüft |
| Verbraucher bei Überschuss schalten | für Shelly-Geräte eingebaut |
| Wallboxen dynamisch laden | geplant: Recherche und Entwurf, noch nichts gebaut |
| Mehrere Wechselrichter und Akkus gemeinsam regeln | offen |

## Ehrlich gesagt

- Am Netzanschluss mischt sich der Strom. Welcher Akku welche Last deckt, ist dort Regelung und Rechnung.
- Bei Stromausfall zählt allein die Verdrahtung.
- EMM ersetzt keine Schutzeinrichtung und keine Elektrofachkraft.

## Mitmachen

EMM ist kostenlos und Open Source. Du hast ein Gerät, das noch fehlt? Dann hilf mit: [Geräteliste](GERAETELISTE.md) und [github.com/Sefina-DS/emm](https://github.com/Sefina-DS/emm).
