---
type: plan
topic: system
status: eingefroren
---

# Plan: Projekte + Clear

Was kommt. Futur, mit Ziel-Status je Task. Am erledigten Task steht ein
**Abschluss-Beleg** (Datum, Commit oder Verweis) — keine Testzahlen, ob die
Suite grün ist, sagt der Testlauf.

Ist alles erledigt: `status: abgeschlossen`, dann nach `archive/plans/`
verschieben und auf `eingefroren` setzen (s. [[doc-guide#7. Archivierung]]).

## Ziel

Der Daemon verwaltet mehrere **Projekte**, jedes mit eigener UUID, eigenem
Namen und genau einer eigenen seriellen Verbindung; mehrere COM-Ports hängen
gleichzeitig an verschiedenen Projekten. Dazu kommt **Clear**: Es löscht alle
Zeilen und Sitzungen eines Projekts. Telnet/LAN ist **nicht** Teil dieses
Vorhabens (bleibt Backlog in [[plan]]).

Die Verträge sind vorab festgelegt und gelten für die Implementierung:
[[spec_rest]] (Projekt-Objekt, `/api/projects*`, Pflichtparameter `project`,
`GET /api/status`, `port/release` per Port, WS-Nachrichten `cleared` und
`project_deleted`, Flash-Hook), [[spec_cli]] (`-p/--project`,
`DBGMON_PROJECT`, `projects`, `project add/set/rm`, `clear`, `serve --project`),
[[spec_protokoll]] (Sitzungsgrund `clear`, Sitzungen je Projekt). Die
Begründungen stehen in [[decisions]] (Einträge vom 2026-12-05).

### Persistenz und Migration

- Schema-Version über `PRAGMA user_version` (neu: 2). Tabelle
  `projects(id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  port TEXT, baud INTEGER NOT NULL DEFAULT 115200, created TEXT NOT NULL)`.
  `lines.project TEXT NOT NULL` mit Index `(project, id)`, `sessions` mit
  Primärschlüssel `(project, session)`. Port und Baudrate wandern aus der
  globalen Tabelle `config` ins Projekt.
- Migration einer vorhandenen v1-DB (hat `lines`, `user_version` 0): Projekt
  `default` mit Port/Baud aus `config` anlegen, alle vorhandenen Zeilen und
  Sitzungen diesem zuordnen, `sessions` neu aufbauen, `user_version = 2`.
  Idempotent und in einer Transaktion; Test mit einer v1-DB (Schema aus dem
  Git-Stand `066f5ae`).
- Frische DB: keine Projekte; `dbgmon serve` legt beim Start `default` an
  (s. [[spec_cli]]).

### Interne Struktur

- Neues Modul `src/dbgmon/projects.py`: `ProjectManager` besitzt den
  gemeinsamen `Store` und je Projekt einen `Monitor`; er legt Projekte an,
  ändert und löscht sie, führt Clear aus, prüft Port-Konflikte, verteilt
  Ereignisse an Listener (`(project_id, kind, payload)`), startet beim
  Daemonstart alle Monitore und stoppt sie beim Beenden (je Projekt eine
  `system`-Zeile „Daemon wird beendet (…)“).
- `Monitor` bekommt `project_id`/`name`; `Store`-Methoden nehmen die
  Projekt-`id`; der Sitzungszähler gilt je Projekt. `server.py`: der `Hub`
  verteilt je Projekt (Subscriber filtern auf das Projekt), `LineFilter`
  bekommt das Feld `project`.
- Abhängigkeitsrichtung bleibt: `projects` baut auf `monitor`/`store` auf,
  `server` auf `projects`.

### Web-UI

- Die Kopfzeile bekommt links vom Port-Feld ein **Projekt-Dropdown** (Name und
  Zustandspunkt grün/gelb/grau für `connected`/`connecting`/`released`) sowie
  Knöpfe zum Anlegen (Name, Port, Baud), Ändern (Name, Port, Baud) und Löschen
  (mit Rückfrage).
- Port, Baud, Freigeben, Zurückholen, Reset, Senden, Marker und Sitzungswahl
  wirken auf das gewählte Projekt; Live-Strom und History sind die des
  gewählten Projekts. Die Auswahl liegt in `localStorage` und im URL-Hash
  (`#project=<name>`); ein Wechsel baut Ansicht und WebSocket neu auf.
- Ein **Clear-Knopf** (Stil `danger`, in der Steuerleiste) mit Rückfrage
  leert die Ansicht, bei anderen Browsern über die WS-Nachricht `cleared`.
- Die Projektliste wird alle 3 s über `GET /api/projects` aktualisiert; der
  Status des gewählten Projekts kommt zusätzlich über den Stream. Gibt es kein
  Projekt, zeigt die UI einen Leerzustand mit „Projekt anlegen“.

## Tasks

| ID | Task | Status | Beleg |
|---|---|---|---|
| P1 | **Backend.** Ziel: Projekte, Clear und alle Endpunkte nach [[spec_rest]]. Dateien: `src/dbgmon/store.py` (Schema v2, Migration, projektbezogene Methoden, Clear), neu `src/dbgmon/projects.py` (`ProjectManager`), `src/dbgmon/monitor.py` (`project_id`), `src/dbgmon/server.py` (Hub je Projekt, alle Endpunkte), Tests `tests/test_store.py`, `tests/test_monitor.py`, `tests/test_server.py`, neu `tests/test_projects.py` und ein Migrationstest. Abnahme: zwei Projekte mit je `loop://` laufen parallel, Zeilen/Sitzungen/`wait`/Stream sind getrennt; Clear löscht nur das gewählte Projekt; eine v1-DB wird migriert und erscheint als Projekt `default`; `uv run pytest` und `uv run ruff check .` grün | erledigt | 2026-12-05: `src/dbgmon/store.py` (Schema v2, Migration, Clear), `projects.py`, `monitor.py`, `server.py`; Tests `tests/test_store.py`, `test_monitor.py`, `test_server.py`, `test_projects.py` |
| P2 | **CLI und Skripte.** Ziel: Bedienung der Projekte über `dbgmon` nach [[spec_cli]]. Dateien: `src/dbgmon/cli.py`, `src/dbgmon/client.py`, `run.sh`, `kill.sh` (Status-Check auf das neue Format von `GET /api/status`), `tests/test_cli.py`; Flash-Hook (`dbgmon flash`: `release` per Port, `acquire` per Projekt-`id` aus der Antwort). Abnahme: `-p`/`DBGMON_PROJECT` greift bei allen projektbezogenen Befehlen und die Fehlermeldung nennt beides samt Projektliste; `projects`, `project add/set/rm`, `clear` (mit Rückfrage, `--yes`) und `serve --project` verhalten sich nach Vertrag; `dbgmon config` ist entfernt; `run.sh`/`kill.sh` erkennen einen laufenden Daemon; `uv run pytest` und `uv run ruff check .` grün | erledigt | 2026-12-05: `src/dbgmon/cli.py`, `client.py`, `run.sh`, `kill.sh`; Tests `tests/test_cli.py` |
| P3 | **Web-UI.** Ziel: Projekt-Dropdown, Projekt anlegen/ändern/löschen und Clear-Knopf wie oben beschrieben. Dateien: `src/dbgmon/web/index.html`, `app.js`, `style.css`, `tests/test_web.py`. Abnahme: Projektwechsel baut Ansicht und WebSocket neu auf und bleibt über Reload erhalten; Clear leert die Ansicht auch in einem zweiten Browser; Leerzustand ohne Projekt; `uv run pytest` und `uv run ruff check .` grün | erledigt | 2026-12-05: `src/dbgmon/web/index.html`, `app.js`, `style.css`; Tests `tests/test_web.py` |
| P4 | **Doku-Nachzug arch/howto.** Ziel: Ist-Stand nach der Umsetzung beschreiben. Dateien: `arch_*` (u. a. `arch_system` Grenzen, `arch_history`, `arch_verbindung`, `arch_api`, `arch_ui`), `howto_betrieb` und weitere betroffene HowTos. Abnahme: arch/howto beschreiben Projekte, Clear und Migration im Präsens ohne Altstand; der Link-Check (`python docs/_hooks/check_links.py`) ist grün | erledigt | 2026-12-05: `arch_system`, `arch_history`, `arch_verbindung`, `arch_protokoll`, `arch_api`, `arch_ui`, `howto_betrieb`, `howto_esp32`; die Specs dort korrigiert, wo die Umsetzung Details festlegt |

Reihenfolge: P1 → P2/P3 parallel → P4. P2 und P3 hängen von P1 ab; P4 folgt
der Implementierung.

## Offene Entscheidungen

Keine. Die Verträge sind in [[spec_rest]], [[spec_cli]] und [[spec_protokoll]]
festgelegt; das Flash-Skript des ESP32-Projekts (M10 in [[plan_mvp]]) nutzt
den neuen Ablauf `release` per Port, `acquire` per Projekt-`id`.
