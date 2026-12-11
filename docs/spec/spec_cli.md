---
type: spec
topic: api
status: aktuell
---

# CLI `dbgmon`

Was verbindlich gilt: die Kommandozeile für Skripte und KI-Modelle. Sie ist
ein dünner Client der REST-API — jeder Befehl entspricht einem Endpunkt aus
[[spec_rest]], Parameter und Verhalten sind dort festgelegt. Präsens,
**datumsfrei**. Die Begründung steht in [[decisions]].

## Geltungsbereich

- Die CLI findet den Daemon über die Umgebungsvariable `DBGMON_URL`, sonst
  über `http://127.0.0.1:3333`.
- Das Projekt wählt die globale Option `-p/--project NAME|UUID`, Vorgabe aus
  der Umgebungsvariable `DBGMON_PROJECT`. Sie ist für alle projektbezogenen
  Befehle **Pflicht**; fehlt sie, endet der Befehl mit Exit 4 und einer
  Fehlermeldung, die `-p` und `DBGMON_PROJECT` nennt und die vorhandenen
  Projekte auflistet. Projektbezogen sind `lines`, `tail`, `wait`, `sessions`,
  `session`, `send`, `mark`, `release`, `acquire`, `reset`, `clear` und
  `flash`; bei `release` und `flash` genügt `--port` statt Projekt. Bei
  `status` ist die Projektangabe optional (s. u.). `-p` steht vor oder nach
  dem Befehl.
- Ausgabe standardmäßig als lesbarer Text, mit `--json` als JSON (eine
  Zeile je Datensatz, Felder wie in [[spec_rest#Datenobjekte]]). `--json`
  steht vor oder nach dem Befehl (`dbgmon --json status`,
  `dbgmon status --json`); bei Einzelergebnissen ist die Ausgabe die Antwort
  der API, bei `wait` die vollständige Antwort. Bei `serve` und `flash`
  gibt es kein `--json`.
- Ergebnisse stehen auf stdout, Hinweise und Fehler auf stderr.

### Textformat

Eine Zeile (`lines`, `tail`, `wait`, `send`, `mark`):

```
#4711 14:02:11.482 WARN  [53120] MQTT reconnect failed, rc=-2
#4712 14:02:12.001 INFO  <host> status
#4713 14:02:12.050 INFO  <system> Zustand connected: COM3 mit 115200 Baud geöffnet
```

- `#<id>`, Uhrzeit mit Millisekunden, Level in Großbuchstaben (auf 5 Zeichen
  aufgefüllt), bei `host`- und `system`-Zeilen die Quelle als `<host>` bzw.
  `<system>`, bei Zeilen mit Board-Zeit `[<device_ms>]`, dann der Text.
- Das Level ist nur dann farbig, wenn stdout ein Terminal ist und die
  Umgebungsvariable `NO_COLOR` nicht gesetzt ist; in Pipes und Dateien steht
  nie ein Escape-Code.
- Zustand, Ports, Projekte und Sitzungen erscheinen als Textzeilen; `session` und
  `sessions` zeigen Zeitraum, Grund, Port, Zeilen-IDs und Zähler je Sitzung.

## Vertrag

### Befehle

| Befehl | Endpunkt |
|---|---|
| `dbgmon serve [--project NAME] [--port COM3] [--baud 115200] [--http-port 3333] [--db PATH]` | startet Daemon und Web-UI |
| `dbgmon status` | ohne Projekt `GET /api/status` (alle Projekte tabellarisch), mit Projekt `GET /api/projects/{p}` |
| `dbgmon ports` | `GET /api/ports` |
| `dbgmon projects` | `GET /api/projects` |
| `dbgmon project add NAME [--port COM3] [--baud B]` | `POST /api/projects` |
| `dbgmon project set PROJEKT [--name N] [--port COM5] [--baud B]` | `PATCH /api/projects/{p}` |
| `dbgmon project rm PROJEKT [--yes]` | `DELETE /api/projects/{p}` |
| `dbgmon clear [--yes]` | `POST /api/projects/{p}/clear` |
| `dbgmon lines [--last N] [--after ID] [--before ID] [--since T] [--until T] [--session S] [--level L] [--source S] [--grep RE]` | `GET /api/lines` |
| `dbgmon tail [-f] [-n N] [--level L] [--grep RE]` | `GET /api/lines`, mit `-f` danach `WS /api/stream` |
| `dbgmon wait PATTERN [--timeout S] [--fail RE] [--fail-on-error] [--after ID]` | `GET /api/wait` |
| `dbgmon sessions [--last N]` | `GET /api/sessions` |
| `dbgmon session NR\|current` | `GET /api/sessions/{nr}` |
| `dbgmon send TEXT [--no-eol]` | `POST /api/send` |
| `dbgmon mark TEXT` | `POST /api/mark` |
| `dbgmon release [--timeout S] [--port COMn]` | `POST /api/port/release` |
| `dbgmon acquire` | `POST /api/port/acquire` |
| `dbgmon reset` | `POST /api/reset` |
| `dbgmon shutdown` | `POST /api/shutdown` mit Anlass `CLI` |
| `dbgmon flash [--timeout S] [--port COMn] -- BEFEHL …` | Flash-Hook nach [[spec_rest#Flash-Hook (Vertrag für Flash-Werkzeuge)]] um BEFEHL |

`dbgmon serve` startet den Daemon im Vordergrund und lauscht auf
`127.0.0.1:<http-port>`. Ohne `--port` und `--baud` übernimmt jedes Projekt
seine gespeicherte Konfiguration (Standard-Baudrate 115200), und **alle**
Projekte starten ihre Verbindung. `--port` und `--baud` gelten für das
Projekt `--project NAME` (es wird angelegt, falls es fehlt) und werden
gespeichert. Ohne `--project` gilt: Ist keins vorhanden, wird `default`
angelegt (mit `--port`/`--baud`, falls angegeben); ist genau ein Projekt
vorhanden, gelten `--port`/`--baud` für dieses; sind mehrere vorhanden, endet
`serve` nur dann mit einem Fehler (Exit 4, der die Projekte auflistet), wenn
`--port` oder `--baud` ohne `--project` kommen — ohne beide starten alle
Projekte unverändert. Die History-Datenbank liegt unter `--db`, sonst unter
`DBGMON_DB`, sonst unter `%LOCALAPPDATA%\dbgmon\history.db` (ohne
`LOCALAPPDATA`: `~/.local/share/dbgmon/history.db`).

`dbgmon status` ohne Projekt (weder `-p` noch `DBGMON_PROJECT`) zeigt alle
Projekte als Tabelle und die Version des Daemons; mit Projekt zeigt es die
Felder dieses Projekts (Name, UUID, Zustand, Port, Baudrate, Sitzung, letzte
ID, Lease, letzter Fehler).

`dbgmon project add` legt das Projekt an und startet seine Verbindung;
`project set` ändert Name, Port oder Baudrate (die Projektangabe ist hier das
Positionsargument, nicht `-p`). Ohne `--name`, `--port` und `--baud` endet
`project set` mit Exit 4 („nichts zu ändern“).

`project rm` und `clear` fragen vor dem Löschen nach: Die Frage steht auf
stderr, die Vorgabe ist „nein“, als Ja gelten `j`, `ja`, `y` und `yes`
(ohne Beachtung der Schreibweise). `--yes` überspringt die Rückfrage. Ohne
Bestätigung passiert nichts (Exit 4); läuft der Befehl ohne Terminal und
ohne `--yes`, gibt er einen Hinweis auf `--yes` aus und endet mit Exit 4.
`clear` löscht **alle** Zeilen und Sitzungen des Projekts.

`dbgmon tail` zeigt die letzten `-n`/`--last` Zeilen (Standard 20); mit `-f`
liest es danach live weiter, bis Strg+C (Exit 0) oder der Daemon wegfällt
(Exit 3). Beendet der Daemon sich über `POST /api/shutdown` (Nachricht
`shutdown`), endet `tail -f` mit Exit 3 und der Meldung „Daemon wurde
beendet“. Wird der Verlauf des Projekts gelöscht (Nachricht `cleared`),
gibt `tail -f` einen Hinweis auf stderr aus und liest weiter; wird das
Projekt gelöscht (Nachricht `project_deleted`), endet es mit Exit 4 und der
Meldung „Projekt wurde gelöscht“.

`dbgmon shutdown` beendet den Daemon und endet mit Exit 0, sobald er die
Anforderung angenommen hat; ist er nicht erreichbar, mit Exit 3.
`dbgmon serve` endet nach einem solchen Shutdown mit Exit 0. Hängt der
Prozess danach länger als 15 s, beendet ihn eine Notbremse hart mit Exit 4.

`dbgmon wait` gibt in der Textform die Zeile aus, die das Warten beendet hat;
Fehlschlag und Timeout melden sich als Hinweis auf stderr. `--timeout` ist
eine positive Zahl; der Wertebereich 0,1–600 gilt serverseitig.

`dbgmon release` gibt das Projekt per `-p` oder, über `--port`, per Port an
(Endpunkt `POST /api/port/release` in [[spec_rest]]). **`--port` gewinnt:** Ist
es gegeben, wird ein Projekt aus `-p` bzw. `DBGMON_PROJECT` nicht mitgeschickt.
Es meldet bei `released: false` (kein Projekt hat diesen Port) einen Hinweis
und endet mit Exit 0.

`dbgmon flash` folgt dem Flash-Hook-Vertrag. Der Flash-Port ist `--port`;
fehlt er, ist es der konfigurierte Port des Projekts aus `-p` bzw.
`DBGMON_PROJECT` (das Projekt wird per `GET /api/projects/{p}` gelesen, hat es
keinen Port, läuft BEFEHL ohne Monitor weiter). Mit `--port` schickt `flash`
nur den Port (ein `-p` gilt dann nicht); mit `-p` ohne `--port` schickt es
Projekt und Port. Fehlen beide, endet `flash` mit Exit 4. Den Port holt
`flash` über die Projekt-`id` aus der `release`-Antwort zurück. Ist der Daemon
nicht erreichbar, läuft BEFEHL trotzdem (mit Hinweiszeile). Hat der Daemon
freigegeben, holt `flash` den Port **immer** zurück — auch wenn BEFEHL
fehlschlägt oder abgebrochen wird. Marker schreibt es nur, wenn der Daemon
freigegeben hat: `flash start` nach der erfolgreichen Freigabe und
`flash end rc=<code>` nach BEFEHL, jeweils vor dem `acquire`, in die History
des freigegebenen Projekts; hat BEFEHL keinen Exit-Code geliefert (Abbruch),
lautet der Marker `flash end rc=?`. Ohne Freigabe (kein Monitor, Port
unbekannt) entstehen keine Marker.

- `--timeout` (Lease, 1–3600 s) wird lokal geprüft, ein Wert außerhalb ist
  ein Parameterfehler (Exit 4). Fehlt BEFEHL, endet `flash` mit Exit 4.
- BEFEHL läuft ohne Shell; sein Name wird über `PATH` gesucht (unter Windows
  auch `.cmd`/`.bat`). Findet sich BEFEHL nicht, ist der Exit-Code 127, lässt
  er sich nicht starten, 126.
- Strg+C erreicht auch BEFEHL; `flash` wartet kurz auf dessen Ende, beendet
  ihn sonst, schreibt den Marker und holt den Port zurück.

### Exit-Codes

| Code | Bedeutung |
|---|---|
| `0` | Erfolg; bei `wait`: Treffer |
| `1` | bei `wait`: Timeout |
| `2` | bei `wait`: Fehlschlag (`--fail` oder `--fail-on-error`) |
| `3` | Daemon nicht erreichbar (nicht bei `flash`) |
| `4` | sonstiger Fehler (ungültige Parameter, Port nicht verbunden, Abbruch mit Strg+C) |
| andere | bei `flash`: Exit-Code von BEFEHL (`126` nicht startbar, `127` nicht gefunden) |

- Ungültige Kommandozeilen-Parameter enden immer mit `4`, nie mit `2` — `2`
  bedeutet bei `wait` „Fehlschlag“.
- Strg+C beendet jeden Befehl mit `4`, außer `tail -f` (Exit 0) und `flash`
  (Exit-Code von BEFEHL).
- Eine abgebrochene Pipe (`dbgmon lines | head`) ist kein Fehler: Exit 0.

## Was ausdrücklich nicht gilt

- Die CLI greift nie selbst auf den COM-Port zu (außer `serve`, das den
  Daemon startet).
