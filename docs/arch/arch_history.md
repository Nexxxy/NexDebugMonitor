---
type: arch
topic: history
status: aktuell
---

# History: Store (SQLite)

Ist-Stand: wie `store.py` Projekte, Zeilen und Sitzungen speichert und
abfragt. Die Abfrage-Semantik der API steht in [[spec_rest]], die Felder in
[[spec_protokoll]]; Überblick über die Module in [[arch_system]].

## Schema

Eine SQLite-Datei für alle Projekte, mit vier Tabellen.

| Tabelle | Inhalt |
|---|---|
| `projects` | `id` (UUID, Primärschlüssel), `name` (eindeutig, ohne Beachtung der Schreibweise: `COLLATE NOCASE`), `port` (leer, solange keiner gesetzt ist), `baud` (Standard 115200), `created` (ISO 8601) |
| `lines` | eine Zeile je Datensatz: `id` (fortlaufend, `AUTOINCREMENT`, **global** über alle Projekte), `project` (Projekt-`id`), `ts` (ISO 8601, lokale Zeit mit Offset und Millisekunden), `ts_epoch` (Sekunden als Zahl, für `since`/`until`), `session`, `source`, `level`, `device_ms`, `text`, `raw`, `partial` |
| `sessions` | Primärschlüssel `(project, session)`; `session` (Nummer, je Projekt ab 1), `start`, `end`, `reason`, `end_reason` (leer, außer die Sitzung endete ohne Nachfolgerin: `port_removed`, `port_taken`), `boot_reason`, `port`, `first_id`, `last_id` und je Level ein Zähler (`n_debug` … `n_raw`) |
| `devices` | Boards eines Projekts: `mac` (Primärschlüssel, kleingeschrieben mit Doppelpunkten), `project_id` (`NOT NULL`, Fremdschlüssel auf `projects(id)` mit `ON UPDATE CASCADE ON DELETE CASCADE`), `label`, `chip`, `first_seen`, `last_seen` (ISO 8601) |

Indizes auf `lines(project, id)`, `lines(project, session, id)`,
`lines(ts_epoch)` und `devices(project_id)`. Quelle und Level prüft der Store beim Schreiben gegen die
festen Listen und lehnt andere ab. Port und Baudrate liegen im Projekt; eine
globale Konfigurationstabelle gibt es nicht.

### Schema-Version und Migration

Die Version steht in `PRAGMA user_version` (aktuell 4). Beim Öffnen läuft
alles in **einer** Transaktion (`BEGIN IMMEDIATE`); die Schritte laufen
nacheinander bis zur aktuellen Version:

- **Version 0 ohne Tabelle `lines`** (frische Datei): Tabellen und Indizes
  werden angelegt, es gibt kein Projekt. `dbgmon serve` legt `default` an
  ([[arch_system#Lebenszyklus des Daemons]]).
- **Version 0 mit Tabelle `lines`** (Datenbank ohne Projekte): Die Migration
  legt das Projekt `default` an, übernimmt Port und Baudrate aus der alten
  Tabelle `config` (die danach entfällt), ordnet alle vorhandenen Zeilen und
  Sitzungen diesem Projekt zu und baut `lines` und `sessions` neu auf. Die
  Zeilen behalten ihre `id`; die `AUTOINCREMENT`-Folge läuft mindestens beim
  höchsten bereits vergebenen Wert weiter, auch wenn die zugehörigen Zeilen
  fehlen.
- **Version 2** (Projekte, aber noch ohne `sessions.end_reason`): Die
  Migration fügt die Spalte `end_reason` hinzu; vorhandene Sitzungen behalten
  den Wert „leer“.
- **Version 3:** Die Migration legt `devices` und den Index
  `devices_project` an.
- **Version 4:** nichts zu tun.
- **Jede andere Version** (auch eine höhere): `SchemaError`; die Datei bleibt
  unangetastet. Ein älterer Daemon kann eine v4-Datenbank deshalb nicht mehr
  öffnen ([[decisions]]).

Scheitert ein Schritt, wird zurückgerollt; die Migration ist deshalb
wiederholbar.

## Verbindungen

- **Schreiben:** eine Verbindung unter einer Sperre. Sie dient den
  Link-Threads aller Projekte (Zeilen, Sitzungen) und den API-Threads
  (`mark`, `send`, Projektverwaltung, Clear) zugleich.
- **Lesen:** jede Abfrage öffnet eine eigene Verbindung und schließt sie
  danach. Im WAL-Modus blockiert das den Schreiber nicht.
- Beim Öffnen werden `journal_mode=WAL`, `synchronous=NORMAL` und auf der
  Schreibverbindung `foreign_keys=ON` gesetzt ([[decisions]]) und das Schema angelegt bzw. migriert. Die höchste vergebene Zeilen-`id`
  und je Projekt die höchste Sitzungsnummer liest der Store einmal in den
  Speicher; `last_id` und `current_session(projekt)` kommen von dort.
  `last_id` ist das Maximum aus `sqlite_sequence` und `MAX(id)`; es gilt
  daemonweit und fällt auch nach Clear oder Löschen eines Projekts nicht.

## Projekte

- `list_projects` (nach `created`, dann Einfügereihenfolge), `get_project`,
  `create_project` (neue UUID oder die vorgegebene `id`; ein vergebener Name
  oder eine vergebene `id` löst `sqlite3.IntegrityError` aus, den der
  `ProjectManager` als `name_taken` bzw. `id_taken` meldet) und
  `update_project` (nur die übergebenen Felder; `clear_port` setzt den Port
  auf `NULL`).
- **Port-Übernahme:** `create_project`, `update_project` und `rekey_project`
  nehmen `take_port_from` (`id` des abgebenden Projekts) an. Dessen Port
  wird innerhalb derselben Transaktion auf `NULL` gesetzt, in der das
  Zielprojekt angelegt bzw. geändert wird — beide Änderungen werden
  gemeinsam festgeschrieben oder gemeinsam zurückgerollt, ein Port hat nie
  zwei Besitzer.
- `rekey_project(alt, neu, name, port, baud, clear_port, take_port_from)`
  stellt ein Projekt auf eine
  andere `id` um: `UPDATE` auf `projects`, `lines` und `sessions` in **einer**
  Transaktion (Name, Port und Baudrate, sofern übergeben, im selben
  Statement). `lines` und `sessions` haben keine Fremdschlüssel; ihre
  Zuordnung läuft nur über die Spalte `project`, deshalb genügt das
  Umschreiben. Die Geräte wandern über `ON UPDATE CASCADE` mit. Zeilen-`id`s
  und Sitzungsnummern bleiben, die globale `id`-Folge ebenso. Bei vergebener
  `id` oder vergebenem Namen (`IntegrityError`) und bei jedem anderen Fehler
  wird zurückgerollt, nichts ändert sich; gibt es das Projekt nicht, liefert
  die Methode `None`. Der im Speicher gehaltene Sitzungszähler wandert auf die
  neue `id`.
- `clear_project` löscht alle Zeilen und Sitzungen des Projekts und vergisst
  dessen Sitzungszähler; die nächste Sitzung ist wieder Nummer 1. Die
  `id`-Folge bleibt global unberührt; die Geräte des Projekts bleiben.
- `delete_project` löscht zusätzlich den Projekt-Datensatz und (über
  `ON DELETE CASCADE`) dessen Geräte.

## Geräte

Ein Gerät ist ein Board, das über seine MAC einem Projekt gehört
([[spec_rest_geraete]]). Die MAC ist Primärschlüssel, ein Board gehört also
höchstens einem Projekt.

| Methode | Aufgabe |
|---|---|
| `upsert_device(mac, project_id, label, chip)` | legt das Gerät an oder hängt es um bzw. aktualisiert es; ohne Angabe bleiben `label` und `chip` unverändert (`KEEP`). Liefert `(Gerät, created)`. `first_seen` und `last_seen` setzt nur das Anlegen; ein Upsert lässt `last_seen` unberührt |
| `get_device(mac)`, `list_devices(project_id)` | Abfragen; die Liste ohne Projekt ist nach Projektreihenfolge, dann `mac` sortiert |
| `touch_device(mac, chip)` | setzt `last_seen` auf jetzt (und `chip`, wenn übergeben) |
| `delete_device(mac)` | gibt das Board frei |

Die MAC prüft und normalisiert der Aufrufer ([[arch_verbindung#Board identifizieren]]);
der Store speichert, was er bekommt.

## Schreiben

- Alle Schreib- und Lesemethoden nehmen die Projekt-`id`.
- `add_line` fügt eine Zeile in die laufende Sitzung des Projekts ein (ohne
  Sitzung, solange es noch keine gibt: `session` leer) und aktualisiert die
  Sitzung: `first_id` beim ersten Eintrag, `last_id` bei jedem, den
  Zähler des Levels nur für `device`-Zeilen. Es liefert den fertigen
  Datensatz zurück, den der Monitor an Listener weitergibt.
- `start_session` setzt `end` der vorigen Sitzung des Projekts auf jetzt
  (sofern noch offen) und legt die nächste Nummer an (höchste + 1,
  beginnend bei 1).
- `end_session(projekt, grund)` beendet die laufende Sitzung ohne
  Nachfolgerin: `end` auf jetzt, `end_reason` auf den Grund (`port_removed`,
  `port_taken`). Sie bleibt die höchste Sitzung des Projekts
  (`current_session`); gibt es keine laufende, tut die Methode nichts. Der
  Monitor ruft sie nach der Konfigurationsänderung auf, nicht innerhalb der
  Transaktion.
- `set_boot_reason` schreibt den Boot-Grund in die laufende Sitzung des
  Projekts.
- Port und Baudrate speichert `update_project`; der Monitor ruft es bei
  jeder Änderung über `configure`, der `ProjectManager` beim Umbenennen.

## Lesen

| Methode | Aufgabe |
|---|---|
| `query_lines(filter, last)` | die **neuesten** `last` Treffer, aufsteigend sortiert, plus `truncated` (es wird eine Zeile mehr gelesen, um das zu erkennen) |
| `scan_lines(filter, after, upto, limit)` | Treffer mit `after < id <= upto`, aufsteigend, höchstens `limit`; Grundlage für `wait` und WebSocket |
| `get_session(projekt, nr)`, `list_sessions(projekt)` | Sitzungen (neueste zuerst), `counts` aus den Zählerspalten |

`LineFilter` übersetzt die Filter in eine `WHERE`-Klausel: `project`
(Projekt-`id`; ohne Angabe alle Projekte, nur intern und in Tests),
`after`/`before` als `id`-Grenzen, `since` (inklusiv) und `until`
(exklusiv) auf `ts_epoch`, `session`, Level- und Quellenlisten (`IN`) und
`grep`. Weil die `id` global ist, gelten Cursor (`after`, `before`,
`last_id`) immer zusammen mit dem Projekt-Filter.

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
