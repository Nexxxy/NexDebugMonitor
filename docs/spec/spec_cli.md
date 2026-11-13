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
- Zustand, Ports und Sitzungen erscheinen als Textzeilen; `session` und
  `sessions` zeigen Zeitraum, Grund, Port, Zeilen-IDs und Zähler je Sitzung.

## Vertrag

### Befehle

| Befehl | Endpunkt |
|---|---|
| `dbgmon serve [--port COM3] [--baud 115200] [--http-port 3333] [--db PATH]` | startet Daemon und Web-UI |
| `dbgmon status` | `GET /api/status` |
| `dbgmon ports` | `GET /api/ports` |
| `dbgmon config [--port COM5] [--baud B]` | `PUT /api/config` |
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
`127.0.0.1:<http-port>`. Ohne `--port` und `--baud` übernimmt es die zuletzt
gespeicherte Konfiguration (Standard-Baudrate 115200); `--port`/`--baud`
werden gespeichert. Die History-Datenbank liegt unter `--db`, sonst unter
`DBGMON_DB`, sonst unter `%LOCALAPPDATA%\dbgmon\history.db` (ohne
`LOCALAPPDATA`: `~/.local/share/dbgmon/history.db`).

`dbgmon tail` zeigt die letzten `-n`/`--last` Zeilen (Standard 20); mit `-f`
liest es danach live weiter, bis Strg+C (Exit 0) oder der Daemon wegfällt
(Exit 3). Beendet der Daemon sich über `POST /api/shutdown` (Nachricht
`shutdown`), endet `tail -f` mit Exit 3 und der Meldung „Daemon wurde
beendet“.

`dbgmon shutdown` beendet den Daemon und endet mit Exit 0, sobald er die
Anforderung angenommen hat; ist er nicht erreichbar, mit Exit 3.
`dbgmon serve` endet nach einem solchen Shutdown mit Exit 0. Hängt der
Prozess danach länger als 15 s, beendet ihn eine Notbremse hart mit Exit 4.

`dbgmon wait` gibt in der Textform die Zeile aus, die das Warten beendet hat;
Fehlschlag und Timeout melden sich als Hinweis auf stderr. `--timeout` ist
eine positive Zahl; der Wertebereich 0,1–600 gilt serverseitig.

`dbgmon release` meldet bei `released: false` (der `--port` passt nicht zum
konfigurierten Port) einen Hinweis und endet mit Exit 0.

`dbgmon flash` folgt dem Flash-Hook-Vertrag: Ist der Daemon nicht
erreichbar, läuft BEFEHL trotzdem (mit Hinweiszeile). Hat der Daemon
freigegeben, holt `flash` den Port **immer** zurück — auch wenn BEFEHL
fehlschlägt oder abgebrochen wird. Bei erreichbarem Daemon schreibt es vor
und nach BEFEHL einen Marker (`flash start` / `flash end rc=<code>`) in die
History; hat BEFEHL keinen Exit-Code geliefert (Abbruch), lautet der Marker
`flash end rc=?`.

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
