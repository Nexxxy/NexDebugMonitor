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

Eine SQLite-Datei für alle Projekte, mit fünf Tabellen.

| Tabelle | Inhalt |
|---|---|
| `projects` | `id` (UUID, Primärschlüssel), `name` (eindeutig, ohne Beachtung der Schreibweise: `COLLATE NOCASE`), `port` (leer, solange keiner gesetzt ist), `baud` (Standard 115200), `created` (ISO 8601); das System-Projekt `Unknown` ist ein Datensatz wie jeder andere ([[#Das System-Projekt Unknown]]) |
| `lines` | eine Zeile je Datensatz: `id` (fortlaufend, `AUTOINCREMENT`, **global** über alle Projekte), `project` (Projekt-`id`), `ts` (ISO 8601, lokale Zeit mit Offset und Millisekunden), `ts_epoch` (Sekunden als Zahl, für `since`/`until`), `session`, `source`, `level`, `device_ms`, `text`, `raw`, `partial` |
| `sessions` | Primärschlüssel `(project, session)`; `session` (Nummer, je Projekt ab 1), `start`, `end`, `reason`, `end_reason` (leer, außer die Sitzung endete ohne Nachfolgerin: `port_removed`, `device_left`), `boot_reason`, `port`, `first_id`, `last_id` und je Level ein Zähler (`n_debug` … `n_raw`) |
| `devices` | bekannte Boards: `mac` (Primärschlüssel, kleingeschrieben mit Doppelpunkten), `label`, `chip`, `first_seen`, `last_seen` (ISO 8601); gehört keinem Projekt direkt |
| `device_projects` | die Zuordnung Board ↔ Projekt, eine Zeile je Kombination: `mac` (Fremdschlüssel auf `devices(mac)` mit `ON DELETE CASCADE`), `project_id` (Fremdschlüssel auf `projects(id)` mit `ON UPDATE CASCADE ON DELETE CASCADE`), `added`, `last_used` (ISO 8601); Primärschlüssel `(mac, project_id)` |

Indizes auf `lines(project, id)`, `lines(project, session, id)`,
`lines(ts_epoch)` und `device_projects(project_id, mac)`. Quelle und Level prüft der Store beim Schreiben gegen die
festen Listen und lehnt andere ab. Port und Baudrate liegen im Projekt; eine
globale Konfigurationstabelle gibt es nicht.

### Schema-Version und Migration

Die Version steht in `PRAGMA user_version` (aktuell 5). Beim Öffnen läuft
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
- **Version 3:** Die Migration legt `devices`, `device_projects` und deren
  Index an (gleich im Schema der Version 5).
- **Version 4** (`devices` mit `project_id`, genau ein Projekt je Gerät):
  `_migrate_v4` benennt die alte Tabelle um, legt `devices` und
  `device_projects` neu an und überträgt die Geräte; jedes Gerät bekommt einen
  Eintrag für das Projekt aus `project_id` (`added` = `first_seen`, `last_used` =
  `last_seen`). Erst danach fällt die alte Tabelle, damit ihr Löschen kein
  `ON DELETE CASCADE` auf die neuen Einträge auslöst.
- **Version 5:** nichts zu tun.
- **Jede andere Version** (auch eine höhere): `SchemaError`; die Datei bleibt
  unangetastet. Ein älterer Daemon kann eine v5-Datenbank deshalb nicht mehr
  öffnen ([[decisions]]).

Scheitert ein Schritt, wird zurückgerollt; die Migration ist deshalb
wiederholbar.

## Verbindungen

- **Schreiben:** eine Verbindung unter einer Sperre. Sie dient den
  Link-Threads aller Ports (Zeilen, Sitzungen) und den API-Threads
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

- `list_projects` (`Unknown` zuerst, danach nach `created`, dann
  Einfügereihenfolge), `get_project`,
  `create_project` (neue UUID oder die vorgegebene `id`; ein vergebener Name
  oder eine vergebene `id` löst `sqlite3.IntegrityError` aus, den der
  `ProjectManager` als `name_taken` bzw. `id_taken` meldet) und
  `update_project` (nur die übergebenen Felder; `clear_port` setzt den Port
  auf `NULL`). Mehrere Projekte dürfen denselben Port tragen; der Store
  kennt keine Port-Eindeutigkeit.
- `rekey_project(alt, neu, name, port, baud, clear_port)`
  stellt ein Projekt auf eine
  andere `id` um: `UPDATE` auf `projects`, `lines` und `sessions` in **einer**
  Transaktion (Name, Port und Baudrate, sofern übergeben, im selben
  Statement). `lines` und `sessions` haben keine Fremdschlüssel; ihre
  Zuordnung läuft nur über die Spalte `project`, deshalb genügt das
  Umschreiben (`_move_project_rows`). Die Geräte-Einträge wandern über `ON UPDATE CASCADE` mit. Zeilen-`id`s
  und Sitzungsnummern bleiben, die globale `id`-Folge ebenso. Bei vergebener
  `id` oder vergebenem Namen (`IntegrityError`) und bei jedem anderen Fehler
  wird zurückgerollt, nichts ändert sich; gibt es das Projekt nicht, liefert
  die Methode `None`. Der im Speicher gehaltene Sitzungszähler wandert auf die
  neue `id`.
- `clear_project` löscht alle Zeilen und Sitzungen des Projekts und vergisst
  dessen Sitzungszähler; die nächste Sitzung ist wieder Nummer 1. Die
  `id`-Folge bleibt global unberührt; die Geräte-Einträge des Projekts bleiben.
- `delete_project` löscht zusätzlich den Projekt-Datensatz und trägt seine
  Geräte aus (`device_projects`); ein Gerät ohne weiteren Eintrag wird
  gelöscht, ein Gerät mit anderen Projekten bleibt.

### Das System-Projekt Unknown

`Unknown` (`UNKNOWN_ID` = Null-UUID, `UNKNOWN_NAME`) nimmt alle Zeilen auf, die
keinem Projekt zugeordnet sind ([[spec_rest_geraete#Das Projekt „Unknown“]]).

- **Anlegen:** Das Öffnen des Stores legt den Datensatz an, falls er fehlt
  (`_ensure_unknown`, eine Transaktion, idempotent, kein Schema-Wechsel). Dabei
  räumt es einmalig auf: Ein Projekt mit der Null-UUID, das nicht `Unknown`
  heißt, bekommt eine neue UUID4 samt Zeilen, Sitzungen und Geräte-Einträgen; ein
  Projekt namens `Unknown` (ohne Beachtung der Schreibweise) heißt danach
  `Unknown-<n>` mit der kleinsten freien Nummer ab 1.
- **Schutz:** `update_project`, `rekey_project` und `delete_project` auf
  `Unknown` werfen `SystemProjectError` (der Manager meldet `system_project`).
  Name und `id` sind reserviert: `create_project`, `update_project` und
  `rekey_project` lösen dafür `sqlite3.IntegrityError` aus, wie bei vergebenem
  Namen bzw. vergebener `id`. `clear_project` und das Schreiben von Zeilen und
  Sitzungen sind erlaubt.

## Geräte

Ein Gerät ist ein Board, das über seine MAC bekannt und für ein oder mehrere
Projekte eingetragen ist ([[spec_rest_geraete#Geräte und Projekte]]). Die MAC
ist Primärschlüssel von `devices`; welche Projekte dazugehören, steht in
`device_projects`, ein Gerät hat immer mindestens einen Eintrag. Das **letzte
Projekt** ist der Eintrag mit dem jüngsten `last_used` (bei Gleichstand der
zuletzt angelegte). Ein Gerät kommt aus dem Store mit `projects` (Einträge
`project_id`, `added`, `last_used`, das letzte Projekt zuerst) und
`project_id` (= das letzte Projekt).

| Methode | Aufgabe |
|---|---|
| `upsert_device(mac, project_id, label, chip)` | trägt das Gerät für das Projekt ein: legt das Gerät an, falls es fehlt, und den Eintrag, falls er fehlt (`added` = `last_used` = jetzt, das Projekt wird damit das letzte); ohne Angabe bleiben `label` und `chip` unverändert (`KEEP`). Ein vorhandener Eintrag bleibt unberührt. Liefert `(Gerät, created)`, `created` heißt: das Gerät war neu. `first_seen` und `last_seen` setzt nur das Anlegen des Geräts |
| `get_device(mac)`, `list_devices(project_id)` | Abfragen; die Liste ohne Projekt ist nach dem letzten Projekt (Reihenfolge wie `list_projects`), dann `mac` sortiert; mit Projekt: die Geräte, die dafür eingetragen sind, nach `mac` |
| `touch_device(mac, chip, project_id)` | setzt `last_seen` auf jetzt (und `chip`, wenn übergeben) sowie mit `project_id` `last_used` dieses Eintrags |
| `delete_device(mac, project_id)` | trägt das Gerät aus dem Projekt aus; war es der letzte Eintrag, entfällt das Gerät. Ohne `project_id` entfällt das Gerät mit allen Einträgen |

Die MAC prüft und normalisiert der Aufrufer ([[arch_verbindung#Board identifizieren]]);
der Store speichert, was er bekommt.

## Schreiben

- Alle Schreib- und Lesemethoden nehmen die Projekt-`id`.
- `add_line(…, session=LATEST, when=None)` fügt eine Zeile in eine Sitzung des
  Projekts ein und aktualisiert sie: `first_id` beim ersten Eintrag, `last_id`
  bei jedem, den Zähler des Levels nur für `device`-Zeilen. `session` ist
  die ausdrückliche Sitzungsnummer; `LATEST` (Standard) heißt die zuletzt
  begonnene Sitzung des Projekts (`current_session`), `None` ausdrücklich ohne
  Sitzung (auch solange es noch keine gibt). `when` ist die Empfangszeit
  (Standard: jetzt), etwa für Zeilen aus dem RAM-Puffer einer Verbindung. Der
  Rückgabewert ist der fertige Datensatz, den der Monitor an Listener
  weitergibt.
- `set_boot_reason(projekt, grund, session=None)` schreibt den Boot-Grund in
  die Sitzung `session`, sonst in die zuletzt begonnene.
- Port und Baudrate speichert `update_project`; der `ProjectManager` ruft es
  bei jeder Änderung von Name, Port und Baudrate.

### Sitzungen je Verbindung

In ein Projekt können mehrere Verbindungen (Ports) gleichzeitig schreiben,
jede in ihre eigene Sitzung. Die Nummern zählen je Projekt weiter (höchste
+ 1, beginnend bei 1); `current_session` ist die höchste.

- `start_session(projekt, grund, port, boot_reason, when)` beendet (ohne
  `end_reason`) die offenen Sitzungen des Projekts mit demselben `port` (ohne
  Beachtung der Schreibweise) sowie solche ohne Port; eine neue Sitzung ohne
  Port beendet alle offenen des Projekts. Sitzungen anderer Ports laufen
  weiter. `when` ist der Beginn der neuen und das Ende der beendeten
  Sitzungen (Standard: jetzt).
- `end_session(projekt, grund, session=None, port=None)` beendet offene
  Sitzungen ohne Nachfolgerin: `end` auf jetzt, `end_reason` auf den Grund
  (`port_removed`, `device_left`; `None` lässt es leer). Welche, bestimmt in
  dieser Reihenfolge `session` (genau diese Nummer), `port` (alle offenen
  mit diesem Port) oder die zuletzt begonnene. Die Methode liefert die
  höchste beendete Nummer, `None`, wenn keine offen war. Die Sitzungsnummern
  bleiben (`current_session` ändert sich nicht). Der Aufrufer ruft sie nach der
  Konfigurationsänderung auf, nicht innerhalb deren Transaktion.

### Zeilen verschieben

`move_lines(quelle, sitzungen, ziel, grund, port)` verschiebt die Zeilen
ganzer Sitzungen eines Projekts in ein anderes — die nachträgliche Zuordnung
einer Verbindung aus `Unknown` ([[arch_verbindung_geraete#Strecke und Puffer]]):

- **Eine Transaktion:** Im Zielprojekt beginnt eine Sitzung `grund` (`assign`)
  mit `port`, nach den Regeln von `start_session`; ihr `start` ist der `ts`
  der ersten verschobenen Zeile (ohne Zeilen: jetzt), den `boot_reason` erbt
  sie von der höchsten Quell-Sitzung.
- Alle Zeilen der Quell-Sitzungen kommen nach `id` geordnet mit **neuen**
  `id`s in diese Sitzung; `ts`, `source`, `level`, `device_ms`, `text`,
  `raw` und `partial` bleiben. Die Zähler der Zielsitzung (`first_id`,
  `last_id`, je Level) werden entsprechend gesetzt. Quell-Zeilen und
  Quell-Sitzungen sind danach gelöscht; `current_session` der Quelle ist
  wieder die höchste verbliebene.
- Rückgabe: die verschobenen Zeilen mit ihren neuen `id`s, die kleinste und
  die größte alte `id` (ohne Zeilen `None`) und die neue Sitzungsnummer.
  `last_id` des Stores steigt auf die größte neue `id`; Fehler rollen alles
  zurück. Quell- und Zielprojekt müssen verschieden sein.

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
