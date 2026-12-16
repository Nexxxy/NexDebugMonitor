---
type: spec
topic: api
status: aktuell
teil_von: spec_rest
---

# REST: Shutdown und WebSocket-Strom

Teil der REST-Referenz ([[spec_rest]]: Allgemeines, Fehlerformat,
Datenobjekte). Das geordnete Beenden des Daemons und der Live-Strom eines
Projekts.

## `POST /api/shutdown`

Beendet den Daemon geordnet (daemonweit, alle Projekte): schreibt je Projekt
die `system`-Zeile `Daemon shutting down (<anlass>)`, schließt alle COM-Ports,
beendet offene `wait`-Aufrufe (Antwort `timeout`) und WebSocket-Verbindungen,
schließt die Datenbank und beendet den Prozess. Laufende Freigaben enden
dabei; die Ports bleiben geschlossen. Ein laufender Flash wird abgebrochen
([[spec_rest_flash#Ablauf]]).

**Request:** `{ "reason": "web UI" }` — optional, Freitext für den
Anlass in der `system`-Zeile, Standard `API`.

Ein leerer oder nur aus Leerraum bestehender `reason` wird zu `API`.

**Response 200:** `{ "shutting_down": true }` — die Antwort kommt,
**bevor** der Prozess endet; der Daemon ist danach binnen weniger
Sekunden nicht mehr erreichbar. Ein zweiter Aufruf, während der Daemon
schon herunterfährt, ist wirkungslos und liefert nur dieselbe Antwort
(keine weitere `system`-Zeile).

Vor dem Schließen erhalten alle WebSocket-Clients die Nachricht
`{ "type": "shutdown" }`, danach schließt der Server die Verbindung mit
Close-Code 1001. Anfragen, die während des Herunterfahrens eintreffen,
enden sofort: `wait` mit `timeout`, `WS /api/stream` mit `shutdown`.

---

## `WS /api/stream`

WebSocket für den Live-Strom **eines Projekts** (Web-UI, `dbgmon tail -f`).
Nennen `Host` oder `Origin` des Aufbaus keinen lokalen Hostnamen
([[spec_rest#Allgemeines]], Zugriffsschutz), lehnt der Server den Aufbau mit
einer HTTP-Antwort 403 ohne Body ab.

| Parameter | Bedeutung |
|---|---|
| `project` | Projekt (`id` oder `name`) — **Pflicht** |
| `after` | zuerst alle Zeilen nach dieser `id` nachliefern, dann live; ohne Angabe beginnt der Strom bei den aktuellen Zeilen (keine History) |
| `level`, `source`, `grep` | Filter wie bei `/api/lines`; `source` mehrfach angebbar |

Der Server sendet JSON-Nachrichten, eine je Frame:

```json
{ "type": "line",   "line":   { /* Line */ } }
{ "type": "status", "status": { /* Project */ } }
{ "type": "cleared" }
{ "type": "project_deleted" }
{ "type": "project_deleted", "moved_to": "<neue id>" }
{ "type": "lines_moved", "port": "COM3", "to": { "id": "<id>", "name": "<name>" }, "first_id": 4502, "last_id": 4711, "count": 38 }
{ "type": "flash",  "flash":  { /* FlashJob */ } }
{ "type": "error",  "error":  { "code": "invalid_param", "message": "…" } }
{ "type": "shutdown" }
```

- `flash` kommt für den `FlashJob` ([[spec_rest_flash#FlashJob (Datenobjekt)]]) des
  Projekts, in dessen Verlauf die Flash-Zeilen stehen (ohne Projekt: auf dem
  Strom von `Unknown`): beim Start, bei jeder Fortschrittsänderung und am
  Ende (`state` `done` oder `failed`). Der Fortschritt ist gedrosselt — höchstens
  etwa 5 Nachrichten je Sekunde, nur bei Änderung. Die `status`-Nachrichten
  kommen davon unabhängig bei den Zustandswechseln; `Project.flash` trägt den
  laufenden Job.

- `shutdown` kommt, wenn der Daemon über `POST /api/shutdown` beendet
  wird, nach den noch ausstehenden `line`- und `status`-Nachrichten;
  danach schließt der Server die Verbindung mit Close-Code 1001.
- Direkt nach dem Verbindungsaufbau kommt eine `status`-Nachricht (das
  `Project`-Objekt im Feld `status`), danach bei jedem Zustandswechsel,
  jedem Sitzungsbeginn und jeder Änderung von `board`, `board_owner` oder
  `devices`.
- `cleared` kommt nach `POST /api/projects/{p}/clear`; danach folgen die
  Zeilen der neuen Sitzung. Der Client verwirft seine angezeigten Zeilen.
- `project_deleted` kommt, wenn das Projekt gelöscht wird; danach schließt
  der Server die Verbindung mit Close-Code 1000. Bekommt das Projekt per
  `PATCH /api/projects/{p}` eine neue `id`, trägt die Nachricht zusätzlich
  `moved_to` mit der neuen `id`; das Projekt besteht unter ihr weiter, der
  Client verbindet sich mit `project=<moved_to>` neu. Beim Löschen fehlt
  `moved_to`.
- `lines_moved` kommt nur auf dem Strom des System-Projekts `Unknown`: Die
  Zeilen mit den `id`s `first_id` bis `last_id` sind in das Projekt `to`
  gewandert ([[spec_rest_geraete#Nachträgliche Zuordnung]]), `port` ist der
  Port der Verbindung und `count` die Zahl der verschobenen Zeilen (es müssen
  nicht alle `id`s zwischen `first_id` und `last_id` dazugehören: der Bereich
  kann Zeilen anderer Verbindungen einschließen). Wanderten keine Zeilen, kommt
  die Nachricht nicht. Der Client entfernt diese Zeilen aus seiner Anzeige.
  Im Ziel-Projekt kommen sie als normale `line`-Nachrichten mit neuen `id`s.
  `dbgmon tail -f` gibt auf stderr „N lines moved to project X“ aus
  ([[spec_cli]]); die schon ausgegebenen Zeilen bleiben stehen.
- Clients ignorieren Nachrichten mit unbekanntem `type`.
- Bei ungültigen Parametern (fehlendes oder unbekanntes `project`, `after`
  keine Ganzzahl, ungültige Regex, unbekanntes Level oder unbekannte
  Quelle) sendet der Server genau eine `error`-Nachricht und schließt die
  Verbindung mit Close-Code 1008.
- Zeilen kommen in der Reihenfolge ihrer `id`, ohne Lücken und ohne
  Doppelte.
- Der Client sendet nichts; Filter ändern heißt neu verbinden.
