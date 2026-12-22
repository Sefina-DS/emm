# Log-Pflege und Tagesbericht (Mehrtagesbetrieb)

`emm_log_pflege.py` läuft täglich um etwa 00:20 (systemd-Timer `emm-log-pflege.timer`, Benutzer `solax` (der USB-Bericht braucht `sudo -n journalctl`), niedrige Priorität) und
1. komprimiert alte Dateien (`poll/`, `dongle-log/` älter als heute, `capture/` älter als 3 Stunden; das Original wird erst nach erfolgreichem Schreiben gelöscht),
2. schreibt einen **Tagesbericht** für gestern: eine JSON-Zeile in `/mnt/emmdata/data/bericht/tagesbericht.jsonl` und einen Kurztext ins Journal.
3. warnt im Journal bei weniger als 3 GB freiem Speicher. Es wird nichts gelöscht.

Lesen: `journalctl -t emm-tagesbericht --no-pager` oder `tail -n 1 /mnt/emmdata/data/bericht/tagesbericht.jsonl`.
Auffällig sind vor allem **Schreibtelegramme des DataHub** (er regelt dann), Fehlerregister 0x0040 bis 0x0045 des Hybrid ungleich 0 und RunMode ungleich 2.
Von Hand für einen Tag: `python3 /opt/emm-log-pflege/emm_log_pflege.py --tag 2026-11-29 --nur-bericht`.

Installation auf dem Pi: `/opt/emm-log-pflege/emm_log_pflege.py`, Units in `/etc/systemd/system/`. Rückbau: `sudo systemctl disable --now emm-log-pflege.timer`.
