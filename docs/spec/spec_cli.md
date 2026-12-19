---
type: spec
topic: api
status: aktuell
hub: true
---

# CLI `dbgmon`

Was verbindlich gilt: die Kommandozeile für Skripte und KI-Modelle. Sie ist
ein dünner Client der REST-API — jeder Befehl entspricht einem Endpunkt aus
[[spec_rest]], Parameter und Verhalten sind dort festgelegt. Präsens,
**datumsfrei**. Die Begründung steht in [[decisions]]. Einstieg für fremde
Projekte: [[howto_api]]. Diese Hub-Note trägt das Gemeinsame (Projektauswahl,
Projekt-Datei, Textformat, Befehlstabelle, Exit-Codes, Lib-Kern prüfen); das
Verhalten der einzelnen Befehle steht in Teil-Notes
([[#Befehle im Einzelnen]]).

## Geltungsbereich

- Die CLI findet den Daemon über die Umgebungsvariable `DBGMON_URL`, sonst
  über `http://127.0.0.1:3333`.
- Das Projekt wählt (erste Quelle, die etwas liefert, gilt):
  1. die globale Option `-p/--project NAME|UUID`,
  2. die Umgebungsvariable `DBGMON_PROJECT`,
  3. die `id` aus der Projekt-Datei `.dbgmon.json` (s. [[#Projekt-Datei]]).

  Ein Projekt ist für alle projektbezogenen Befehle **Pflicht**; liefert
  keine der drei Quellen eins, endet der Befehl mit Exit 4 und einer
  Fehlermeldung, die `-p`, `DBGMON_PROJECT` und `dbgmon init` nennt und die
  vorhandenen Projekte auflistet. Projektbezogen sind `lines`, `tail`,
  `wait`, `sessions`, `session`, `send`, `mark`, `release`, `acquire`,
  `reset`, `clear`, `flash`, `esp-flash`, `device set` und `assign`; bei
  `release`, `flash` und `esp-flash` genügt `--port` statt Projekt, bei
  `identify` ebenfalls (ohne
  `--port` gilt der Port des Projekts, dann ist es Pflicht). `device rm`
  braucht kein Projekt; dort zählt nur ein ausdrückliches `-p` (trägt das
  Gerät nur aus diesem Projekt aus, [[spec_cli_geraete#Geräte und Zuordnung]]),
  nie `DBGMON_PROJECT` oder die Projekt-Datei. Bei `status` und `devices` ist die Projektangabe
  optional (s. [[spec_cli_daemon#Zustand zeigen (status)]] und
  [[spec_cli_geraete#Geräte und Zuordnung]]). `-p` steht vor oder nach dem
  Befehl.
- Ausgabe standardmäßig als lesbarer Text, mit `--json` als JSON (eine
  Zeile je Datensatz, Felder wie in [[spec_rest#Datenobjekte]]). `--json`
  steht vor oder nach dem Befehl (`dbgmon --json status`,
  `dbgmon status --json`); bei Einzelergebnissen ist die Ausgabe die Antwort
  der API, bei `wait` die vollständige Antwort. Bei `serve` und `flash`
  gibt es kein `--json`.
- Ergebnisse stehen auf stdout, Hinweise und Fehler auf stderr.
- Alle Texte der CLI (Hilfe, Ausgaben, Hinweise, Fehlermeldungen) sind
  englisch; Fehler beginnen mit `dbgmon: error:` (bei `serve` mit `Error:`).
  Skripte stützen sich auf den Exit-Code (s. [[#Exit-Codes]]) und bei
  `--json` auf `code`, nie auf den Wortlaut einer Meldung.

### Projekt-Datei

Ein Firmware-Projekt hält seine Projekt-`id` in einer Datei `.dbgmon.json`
in seinem eigenen Repository. Sie ist zum Einchecken gedacht: Jeder Rechner
mit eigenem Daemon führt das Projekt so unter derselben `id`.

```json
{
  "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33",
  "name": "wetterstation"
}
```

- UTF-8, eingerückt, mit Zeilenende am Schluss; `dbgmon init` schreibt sie.
- `id` ist eine UUID in kanonischer Form (wie in [[spec_rest#Datenobjekte]]),
  `name` ein nicht leerer Text. Weitere Felder werden ignoriert. Einen
  COM-Port enthält die Datei bewusst **nicht** — er ist je Rechner
  verschieden; ein fester Port steht nur im Daemon, ohne ihn findet der
  Daemon das Board an jedem automatischen Port.
- Gesucht wird ab dem aktuellen Verzeichnis aufwärts bis zur Wurzel des
  Laufwerks; die erste gefundene Datei gilt. Das aktuelle Verzeichnis ist das
  des Aufrufers — auch bei
  `uv run --project <pfad-zu-debugMonitor> dbgmon …` aus dem
  Firmware-Projekt heraus.
- Die Datei wird nur gelesen, wenn weder `-p` noch `DBGMON_PROJECT` ein
  Projekt liefern. Ist sie dann kein gültiges JSON-Objekt mit gültiger `id`
  und gültigem `name`, endet der Befehl mit Exit 4 und einer Meldung samt
  Pfad der Datei. Bei `release` und `flash` mit `--port` ist ein fehlendes
  Projekt kein Fehler (s. [[spec_cli_geraete#Port freigeben (release)]]), eine
  kaputte Datei aber auch dort Exit 4.
- Kennt der Daemon die `id` aus der Datei nicht (404 `not_found`), nennt die
  Fehlermeldung `dbgmon init` als Abhilfe.

### Textformat

Eine Zeile (`lines`, `tail`, `wait`, `send`, `mark`):

```
#4711 14:02:11.482 WARN  [53120] MQTT reconnect failed, rc=-2
#4712 14:02:12.001 INFO  <host> status
#4713 14:02:12.050 INFO  <system> State connected: COM3 opened at 115200 baud
```

- `#<id>`, Uhrzeit mit Millisekunden, Level in Großbuchstaben (auf 5 Zeichen
  aufgefüllt), bei `host`- und `system`-Zeilen die Quelle als `<host>` bzw.
  `<system>`, bei Zeilen mit Board-Zeit `[<device_ms>]`, dann der Text.
- Das Level ist nur dann farbig, wenn stdout ein Terminal ist und die
  Umgebungsvariable `NO_COLOR` nicht gesetzt ist; in Pipes und Dateien steht
  nie ein Escape-Code.
- Zustand, Ports, Projekte und Sitzungen erscheinen als Textzeilen; `session` und
  `sessions` zeigen Zeitraum, Grund, Port, Zeilen-IDs und Zähler je Sitzung,
  bei einer Sitzung mit `end_reason` diesen in Klammern hinter dem Ende.
  Zustände erscheinen unter ihrem API-Namen (`connected`, `standby`,
  `connecting`, `identifying`, `flashing`, `released`, `no_port`).

## Vertrag

### Befehle

| Befehl | Endpunkt |
|---|---|
| `dbgmon serve [--project NAME] [--port COM3] [--baud 115200] [--http-port 3333] [--db PATH]` | startet Daemon und Web-UI |
| `dbgmon handshake [--known X.Y.Z]` | `GET /api/handshake` (daemonweit; mit Projekt aus der Projektauswahl zusätzlich `project`) |
| `dbgmon status` | ohne Projekt `GET /api/status` (alle Projekte tabellarisch), mit Projekt `GET /api/projects/{p}` |
| `dbgmon ports` | `GET /api/ports` |
| `dbgmon projects` | `GET /api/projects` |
| `dbgmon project add NAME [--id UUID] [--port COM3] [--baud B]` | `POST /api/projects` |
| `dbgmon project set PROJECT [--id UUID] [--name N] [--port COM5 \| --no-port] [--baud B]` | `PATCH /api/projects/{p}` |
| `dbgmon init [NAME] [--port COM3] [--baud B]` | Projekt-Datei suchen bzw. anlegen, dann `POST /api/projects` mit ihrer `id` (ggf. danach `PATCH /api/projects/{p}`) |
| `dbgmon devices [--all]` | `GET /api/devices` |
| `dbgmon device set MAC [--label L] [--force]` | `PUT /api/devices/{mac}` |
| `dbgmon device rm MAC [-p PROJECT]` | `DELETE /api/devices/{mac}` (mit `-p`: `?project=`) |
| `dbgmon identify [--port COMn]` | `POST /api/connections/identify` |
| `dbgmon assign [--port COMn] [--force]` | `POST /api/connections/assign` |
| `dbgmon project rm PROJECT [--yes]` | `DELETE /api/projects/{p}` |
| `dbgmon clear [--yes]` | `POST /api/projects/{p}/clear` |
| `dbgmon lines [--last N] [--after ID] [--before ID] [--since T] [--until T] [--session S] [--level L] [--source S] [--grep RE]` | `GET /api/lines` |
| `dbgmon tail [-f] [-n N] [--level L] [--grep RE]` | `GET /api/lines`, mit `-f` danach `WS /api/stream` |
| `dbgmon wait PATTERN [--timeout S] [--fail RE] [--fail-on-error] [--after ID]` | `GET /api/wait` |
| `dbgmon sessions [--last N]` | `GET /api/sessions` |
| `dbgmon session NR\|current` | `GET /api/sessions/{nr}` |
| `dbgmon send TEXT [--no-eol] [--obfuscate]` | `POST /api/send` (`--obfuscate` setzt `obfuscate: true`) |
| `dbgmon mark TEXT` | `POST /api/mark` |
| `dbgmon release [--timeout S] [--port COMn] [--force-flash]` | `POST /api/port/release` |
| `dbgmon acquire` | `POST /api/port/acquire` |
| `dbgmon reset` | `POST /api/reset` |
| `dbgmon shutdown` | `POST /api/shutdown` mit Anlass `CLI` |
| `dbgmon flash [--timeout S] [--port COMn] [--force-flash] -- COMMAND …` | Flash-Hook nach [[spec_rest_port#Flash-Hook (Vertrag für Flash-Werkzeuge)]] um COMMAND |
| `dbgmon esp-flash [--port COMn] [--chip C] [--baud N] [--flash-mode M] [--flash-freq F] [--flash-size S] [--erase-all] [--force-flash] OFFSET FILE [OFFSET FILE …]` | `POST /api/flash`, dann `GET /api/flash/{job}` bis zum Ende ([[spec_cli_geraete#Flashen über den Daemon (esp-flash)]]); Projekt wie üblich über `-p`, `--json` wie üblich |
| `dbgmon lib check PATH` | kein Endpunkt, rein lokal: vergleicht den Lib-Kern unter `PATH` mit der Referenz ([[#Lib-Kern prüfen]]) |

### Befehle im Einzelnen

Das Verhalten über die Tabelle hinaus (Ausgabe, Sonderfälle, Exit-Codes je
Befehl) steht in den Teil-Notes:

| Note | Befehle |
|---|---|
| [[spec_cli_daemon]] | `serve`, `status`, `handshake` (samt `--version`/`--help`), `tail`, `shutdown`, `wait` |
| [[spec_cli_projekte]] | `project add`, `project set`, `init`, `project rm`, `clear` |
| [[spec_cli_geraete]] | `release`, `flash`, `esp-flash`, `devices`, `device set`, `device rm`, `identify`, `assign`; Board eines anderen Projekts (Exit 5, `--force-flash`, `--force`) |

`lines`, `sessions`, `session`, `send`, `mark`, `acquire`, `reset`
und `projects` haben über die Tabelle und [[spec_rest_zeilen]],
[[spec_rest_port]] und [[spec_rest_projekte]] hinaus keine eigene Regel
(`projects` zeigt den Port wie `status`,
[[spec_cli_daemon#Zustand zeigen (status)]]). `ports` gibt je Port eine Zeile
`<port>  <description>  <hwid>` aus, mit dem Zusatz `  (auto)` bei einem
automatischen Port (`auto: true`) und `  (opened by project <name>)`, solange
der Daemon ihn offen hält.

Wo ein Befehl „den Port des Projekts“ nimmt (`release`, `flash`,
`esp-flash`, `identify`, `assign` ohne `--port`), ist das der wirksame Port
`Project.port` ([[spec_rest_geraete#Wirksamer Port eines Projekts]]): der
feste Port, sonst der Port, an dem das Board des Projekts gerade steckt.

`send --obfuscate` loggt statt des Textes nur `***` ([[spec_rest_zeilen#`POST /api/send`]]).
Das Argument `TEXT` selbst steht trotzdem in der Shell-History und in der
Prozessliste.

### Lib-Kern prüfen

`dbgmon lib check PATH` vergleicht die Kern-Dateien der Firmware-Lib-Kopie
unter `PATH` mit `CORE.sha256` der Referenz `lib/NexLogMonitor/`
([[spec_lib]]). `PATH` ist das Lib-Wurzelverzeichnis, also das Verzeichnis
mit `Log.cpp` und `Log/`. Der Befehl braucht **keinen Daemon**, kennt kein
Projekt und liest nur — Exit 3 kommt hier nicht vor.

- Text: je Kern-Datei eine Zeile `OK       <datei>`, `DIFFERS  <datei>`
  (Datei vorhanden, andere Prüfsumme) oder `MISSING  <datei>` (Datei fehlt);
  `<datei>` ist der Pfad relativ zum Lib-Wurzelverzeichnis. Danach die
  Zusammenfassung `Core identical with the reference (N files).` bzw.
  `Core differs from the reference: D differ, M missing (N files).`; bei
  Abweichung folgt eine weitere Zeile
  `Copy the core files byte-exact from the reference: <abs. Pfad der Referenz-Lib>`.
- `--json` (eine Zeile):
  `{"reference": "<abs. Pfad>", "path": "<abs. Pfad>", "files": [{"file": "Log.cpp", "status": "ok|differs|missing"}], "identical": true|false}`.
  `files` hat einen Eintrag je Kern-Datei, `file` ist der Pfad relativ zum
  Lib-Wurzelverzeichnis.
- Exit 0: Kern identisch. Exit 1: mindestens eine Datei `DIFFERS` oder
  `MISSING`. Exit 4: `PATH` existiert nicht oder ist kein Verzeichnis, oder
  die Referenz (`CORE.sha256`) fehlt oder ist kaputt; die Meldung
  (`error: ...`) steht auf stderr, stdout bleibt leer.

### Exit-Codes

| Code | Bedeutung |
|---|---|
| `0` | Erfolg; bei `wait`: Treffer |
| `1` | bei `wait`: Timeout; bei `lib check`: Kern weicht ab; bei `identify`: Board nicht identifiziert |
| `2` | bei `wait`: Fehlschlag (`--fail` oder `--fail-on-error`) |
| `3` | Daemon nicht erreichbar (nicht bei `flash` und `lib check`; bei `esp-flash` ja — es gibt keinen lokalen Rückfall) |
| `4` | sonstiger Fehler (ungültige Parameter, kaputte Projekt-Datei, Port nicht verbunden — auch `send`/`reset` im Zustand `standby`, [[spec_rest#Port-Zustände]] —, Abbruch mit Strg+C; bei `esp-flash` zusätzlich: der Flash ist fehlgeschlagen) |
| `5` | das Board ist nur für andere Projekte eingetragen (409 `device_owned`): `release`, `flash` (COMMAND läuft nicht), `esp-flash`, `assign`, `device set` (s. [[spec_cli_geraete#Board eines anderen Projekts]]) |
| `130` | nur `esp-flash`: Abbruch mit Strg+C (das Mitlesen endet, der Flash läuft im Daemon weiter) |
| andere | bei `flash`: Exit-Code von COMMAND (`126` nicht startbar, `127` nicht gefunden) |

- Ungültige Kommandozeilen-Parameter enden immer mit `4`, nie mit `2` — `2`
  bedeutet bei `wait` „Fehlschlag“.
- Strg+C beendet jeden Befehl mit `4`, außer `tail -f` (Exit 0), `flash`
  (Exit-Code von COMMAND) und `esp-flash` (Exit 130).
- Eine abgebrochene Pipe (`dbgmon lines | head`) ist kein Fehler: Exit 0.

## Was ausdrücklich nicht gilt

- Die CLI greift nie selbst auf den COM-Port zu (außer `serve`, das den
  Daemon startet).
