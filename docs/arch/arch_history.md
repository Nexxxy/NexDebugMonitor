---
type: arch
topic: history
status: aktuell
---

# History: Store (SQLite)

Ist-Stand: wie `store.py` Zeilen, Sitzungen und Konfiguration speichert und
abfragt. Die Abfrage-Semantik der API steht in [[spec_rest]], die Felder in
[[spec_protokoll]]; Überblick über die Module in [[arch_system]].

## Schema

Eine SQLite-Datei mit drei Tabellen.

| Tabelle | Inhalt |
|---|---|
| `lines` | eine Zeile je Datensatz: `id` (fortlaufend), `ts` (ISO 8601, lokale Zeit mit Offset und Millisekunden), `ts_epoch` (Sekunden als Zahl, für `since`/`until`), `session`, `source`, `level`, `device_ms`, `text`, `raw`, `partial` |
| `sessions` | `session` (Nummer), `start`, `end`, `reason`, `boot_reason`, `port`, `first_id`, `last_id` und je Level ein Zähler (`n_debug` … `n_raw`) |
| `config` | Schlüssel/Wert: `port`, `baud` |

Indizes auf `lines(session, id)` und `lines(ts_epoch)`. Quelle und Level
prüft der Store beim Schreiben gegen die festen Listen und lehnt andere ab.

## Verbindungen

- **Schreiben:** eine Verbindung unter einer Sperre. Sie dient dem
  Link-Thread (Zeilen, Sitzungen) und den API-Threads (`mark`, `send`,
  Konfiguration) zugleich.
- **Lesen:** jede Abfrage öffnet eine eigene Verbindung und schließt sie
  danach. Im WAL-Modus blockiert das den Schreiber nicht.
- Beim Öffnen werden `journal_mode=WAL` und `synchronous=NORMAL` gesetzt
  und das Schema angelegt. Die höchste Zeilen-`id` und die höchste
  Sitzungsnummer liest der Store einmal in den Speicher; `last_id` und
  `current_session` kommen von dort.

## Schreiben

- `add_line` fügt eine Zeile in die laufende Sitzung ein (ohne Sitzung,
  solange es noch keine gibt: `session` leer) und aktualisiert die Sitzung: `first_id` beim ersten Eintrag, `last_id` bei jedem, den
  Zähler des Levels nur für `device`-Zeilen. Es liefert den fertigen
  Datensatz zurück, den der Monitor an Listener weitergibt.
- `start_session` setzt `end` der vorigen Sitzung auf jetzt (sofern noch
  offen) und legt die nächste Nummer an (höchste + 1, beginnend bei 1).
- `set_boot_reason` schreibt den Boot-Grund in die laufende Sitzung.
- `get_config` / `set_config` lesen und schreiben die `config`-Tabelle;
  der Monitor speichert dort Port und Baudrate bei jeder Änderung, `serve`
  liest sie beim Start, wenn kein Argument sie überschreibt.

## Lesen

| Methode | Aufgabe |
|---|---|
| `query_lines(filter, last)` | die **neuesten** `last` Treffer, aufsteigend sortiert, plus `truncated` (es wird eine Zeile mehr gelesen, um das zu erkennen) |
| `scan_lines(filter, after, upto, limit)` | Treffer mit `after < id <= upto`, aufsteigend, höchstens `limit`; Grundlage für `wait` und WebSocket |
| `get_session`, `list_sessions` | Sitzungen (neueste zuerst), `counts` aus den Zählerspalten |

`LineFilter` übersetzt die Filter in eine `WHERE`-Klausel: `after`/`before`
als `id`-Grenzen, `since` (inklusiv) und `until` (exklusiv) auf
`ts_epoch`, `session`, Level- und Quellenlisten (`IN`) und `grep`.

### Regex-Suche

`grep` läuft über den SQL-Operator `REGEXP`. Jede Verbindung registriert die
SQL-Funktion `REGEXP` (Python-`re`, `search`, Treffer irgendwo im Text);
übersetzte Muster liegen in einem kleinen LRU-Cache. Eine ungültige Regex
fängt der Server schon bei der Parameterprüfung ab ([[arch_api#Server]]).

## Datenbankpfad

In dieser Reihenfolge: Argument `--db`, Umgebungsvariable `DBGMON_DB`,
`%LOCALAPPDATA%\dbgmon\history.db`; ohne `LOCALAPPDATA`
`~/.local/share/dbgmon/history.db`. Das Verzeichnis wird angelegt.

## Zeit

`ts` entsteht beim Speichern aus der lokalen Zeit des PCs (Millisekunden,
UTC-Offset). `since`/`until` der API werden in Epoch-Sekunden umgerechnet;
ohne Offset gilt die lokale Zeitzone.
