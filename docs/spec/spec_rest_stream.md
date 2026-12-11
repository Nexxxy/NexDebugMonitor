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
dabei; die Ports bleiben geschlossen.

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
{ "type": "port_taken", "port": "COM3", "by": { "id": "<id>", "name": "<name>" } }
{ "type": "error",  "error":  { "code": "invalid_param", "message": "…" } }
{ "type": "shutdown" }
```

- `shutdown` kommt, wenn der Daemon über `POST /api/shutdown` beendet
  wird, nach den noch ausstehenden `line`- und `status`-Nachrichten;
  danach schließt der Server die Verbindung mit Close-Code 1001.
- Direkt nach dem Verbindungsaufbau kommt eine `status`-Nachricht (das
  `Project`-Objekt im Feld `status`), danach bei jedem Zustandswechsel und
  jedem Sitzungsbeginn.
- `cleared` kommt nach `POST /api/projects/{p}/clear`; danach folgen die
  Zeilen der neuen Sitzung. Der Client verwirft seine angezeigten Zeilen.
- `project_deleted` kommt, wenn das Projekt gelöscht wird; danach schließt
  der Server die Verbindung mit Close-Code 1000. Bekommt das Projekt per
  `PATCH /api/projects/{p}` eine neue `id`, trägt die Nachricht zusätzlich
  `moved_to` mit der neuen `id`; das Projekt besteht unter ihr weiter, der
  Client verbindet sich mit `project=<moved_to>` neu. Beim Löschen fehlt
  `moved_to`.
- `port_taken` kommt, wenn ein anderes Projekt den Port dieses Projekts per
  `take_over` übernimmt ([[spec_rest_projekte#Port-Übernahme (take_over)]]):
  `port` ist der abgegebene Port (in der Schreibweise, in der dieses Projekt
  ihn konfiguriert hatte), `by` das übernehmende Projekt mit seiner `id` und seinem
  `name` (beim Umschlüsseln die neue `id`). Die Nachricht folgt auf die
  `system`-Zeile „Port COM3 handed over to project …“ und die
  `status`-Nachricht mit Zustand `no_port`, sobald die Übernahme gespeichert
  ist; die Verbindung bleibt offen. Bloßes Entfernen des Ports
  (`"port": null`) und eine gescheiterte Übernahme senden kein `port_taken`.
- Clients ignorieren Nachrichten mit unbekanntem `type`.
- Bei ungültigen Parametern (fehlendes oder unbekanntes `project`, `after`
  keine Ganzzahl, ungültige Regex, unbekanntes Level oder unbekannte
  Quelle) sendet der Server genau eine `error`-Nachricht und schließt die
  Verbindung mit Close-Code 1008.
- Zeilen kommen in der Reihenfolge ihrer `id`, ohne Lücken und ohne
  Doppelte.
- Der Client sendet nichts; Filter ändern heißt neu verbinden.
