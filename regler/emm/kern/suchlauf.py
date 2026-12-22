"""Gemeinsamer Ablauf der Netzsuchen (Shelly, Modbus): mehrere Durchläufe, Ergebnisse werden zusammengelegt.

Eine einzelne Suche kann ein Gerät verpassen (Zeitüberschreitung bei vielen gleichzeitigen Anfragen, kurzer Aussetzer des Geräts). Darum läuft die Suche
mehrmals, und gezielt wird bei Adressen nachgefragt, die schon im Register stehen, aber nicht geantwortet haben (dann mit längerer Wartezeit).
Alles nur lesend."""
import concurrent.futures as cf

LAEUFE = 2
LANGSAM = 3.0                                   # Faktor für die Wartezeit der gezielten Nachfrage
THREADS = 64


def _lauf(hosts, pruefen, faktor=1.0):
    """{ip: Ergebnis} für die Adressen, bei denen `pruefen(ip, faktor)` etwas liefert."""
    erg = {}
    if not hosts:
        return erg
    with cf.ThreadPoolExecutor(max_workers=THREADS) as ex:
        for ip, res in zip(hosts, ex.map(lambda h: _sicher(pruefen, h, faktor), hosts)):
            if res:
                erg[ip] = res
    return erg


def _sicher(pruefen, ip, faktor):
    try:
        return pruefen(ip, faktor)
    except Exception:                           # eine Adresse darf die Suche nie beenden
        return None


def mehrfach(hosts, pruefen, bekannte=(), laeufe=LAEUFE):
    """Sucht `laeufe`-mal über `hosts`; ab dem zweiten Lauf nur noch bei Adressen ohne Antwort. Danach wird bei `bekannte` Adressen ohne Antwort
    gezielt mit langer Wartezeit nachgefragt. Rückgabe: (`{ip: Ergebnis}`, `nachgefunden`), wobei `nachgefunden` die Adressen sind, die erst in
    einem späteren Lauf oder bei der Nachfrage geantwortet haben (zum Nachvollziehen, ob und was die Suche verpasst)."""
    hosts = list(hosts)
    gefunden = _lauf(hosts, pruefen)
    nachgefunden = []
    for _ in range(max(0, laeufe - 1)):
        offen = [h for h in hosts if h not in gefunden]
        neu = _lauf(offen, pruefen)
        nachgefunden.extend(ip for ip in neu if ip not in gefunden)
        gefunden.update(neu)
    gezielt = [h for h in hosts if h in set(bekannte) and h not in gefunden]
    neu = _lauf(gezielt, pruefen, LANGSAM)
    nachgefunden.extend(ip for ip in neu if ip not in gefunden)
    gefunden.update(neu)
    return gefunden, nachgefunden
