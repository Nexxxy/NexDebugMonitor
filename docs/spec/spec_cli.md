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
  Zeile je Datensatz, Felder wie in [[spec_rest#Datenobjekte]]).

## Vertrag

### Befehle

| Befehl | Endpunkt |
|---|---|
| `dbgmon serve [--port COM3] [--baud 115200] [--http-port 3333]` | startet Daemon und Web-UI |
| `dbgmon status` | `GET /api/status` |
| `dbgmon ports` | `GET /api/ports` |
| `dbgmon config [--port COM5] [--baud B]` | `PUT /api/config` |
| `dbgmon lines [--last N] [--after ID] [--before ID] [--since T] [--until T] [--session S] [--level L] [--source S] [--grep RE]` | `GET /api/lines` |
| `dbgmon tail [-f] [--level L] [--grep RE]` | `GET /api/lines`, mit `-f` danach `WS /api/stream` |
| `dbgmon wait PATTERN [--timeout S] [--fail RE] [--fail-on-error] [--after ID]` | `GET /api/wait` |
| `dbgmon sessions [--last N]` | `GET /api/sessions` |
| `dbgmon session NR\|current` | `GET /api/sessions/{nr}` |
| `dbgmon send TEXT [--no-eol]` | `POST /api/send` |
| `dbgmon mark TEXT` | `POST /api/mark` |
| `dbgmon release [--timeout S] [--port COMn]` | `POST /api/port/release` |
| `dbgmon acquire` | `POST /api/port/acquire` |
| `dbgmon reset` | `POST /api/reset` |
| `dbgmon flash [--timeout S] [--port COMn] -- BEFEHL …` | Flash-Hook nach [[spec_rest#Flash-Hook (Vertrag für Flash-Werkzeuge)]] um BEFEHL |

`dbgmon flash` folgt dem Flash-Hook-Vertrag: Ist der Daemon nicht
erreichbar, läuft BEFEHL trotzdem (mit Hinweiszeile). Hat der Daemon
freigegeben, holt `flash` den Port **immer** zurück — auch wenn BEFEHL
fehlschlägt oder abgebrochen wird. Bei erreichbarem Daemon schreibt es vor
und nach BEFEHL einen Marker (`flash start` / `flash end rc=<code>`) in die
History.

### Exit-Codes

| Code | Bedeutung |
|---|---|
| `0` | Erfolg; bei `wait`: Treffer |
| `1` | bei `wait`: Timeout |
| `2` | bei `wait`: Fehlschlag (`--fail` oder `--fail-on-error`) |
| `3` | Daemon nicht erreichbar (nicht bei `flash`) |
| `4` | sonstiger Fehler (ungültige Parameter, Port nicht verbunden) |
| andere | bei `flash`: Exit-Code von BEFEHL |

## Was ausdrücklich nicht gilt

- Die CLI greift nie selbst auf den COM-Port zu (außer `serve`, das den
  Daemon startet).
