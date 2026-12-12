---
type: spec
topic: api
status: aktuell
---

# CLI `dbgmon`

Was verbindlich gilt: die Kommandozeile für Skripte und KI-Modelle. Sie ist
ein dünner Client der REST-API — jeder Befehl entspricht einem Endpunkt aus
[[spec_rest]], Parameter und Verhalten sind dort festgelegt. Präsens,
**datumsfrei**. Die Begründung steht in [[decisions]]. Einstieg für fremde
Projekte: [[howto_api]].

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
  `reset`, `clear` und `flash`; bei `release` und `flash` genügt `--port`
  statt Projekt. Bei `status` ist die Projektangabe optional (s. u.). `-p`
  steht vor oder nach dem Befehl.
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
  verschieden und steht nur im Daemon.
- Gesucht wird ab dem aktuellen Verzeichnis aufwärts bis zur Wurzel des
  Laufwerks; die erste gefundene Datei gilt. Das aktuelle Verzeichnis ist das
  des Aufrufers — auch bei
  `uv run --project <pfad-zu-debugMonitor> dbgmon …` aus dem
  Firmware-Projekt heraus.
- Die Datei wird nur gelesen, wenn weder `-p` noch `DBGMON_PROJECT` ein
  Projekt liefern (bei `release`/`flash` außerdem nur ohne `--port`). Ist sie
  dann kein gültiges JSON-Objekt mit gültiger `id` und gültigem `name`, endet
  der Befehl mit Exit 4 und einer Meldung samt Pfad der Datei.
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
  Zustände erscheinen unter ihrem API-Namen (`connected`, `connecting`,
  `released`, `no_port`).

## Vertrag

### Befehle

| Befehl | Endpunkt |
|---|---|
| `dbgmon serve [--project NAME] [--port COM3] [--baud 115200] [--http-port 3333] [--db PATH]` | startet Daemon und Web-UI |
| `dbgmon handshake [--known X.Y.Z]` | `GET /api/handshake` (daemonweit, ohne Projekt) |
| `dbgmon status` | ohne Projekt `GET /api/status` (alle Projekte tabellarisch), mit Projekt `GET /api/projects/{p}` |
| `dbgmon ports` | `GET /api/ports` |
| `dbgmon projects` | `GET /api/projects` |
| `dbgmon project add NAME [--id UUID] [--port COM3] [--baud B] [--take-over]` | `POST /api/projects` |
| `dbgmon project set PROJECT [--id UUID] [--name N] [--port COM5 \| --no-port] [--baud B] [--take-over]` | `PATCH /api/projects/{p}` |
| `dbgmon init [NAME] [--port COM3] [--baud B] [--take-over]` | Projekt-Datei suchen bzw. anlegen, dann `POST /api/projects` mit ihrer `id` (ggf. danach `PATCH /api/projects/{p}`) |
| `dbgmon project rm PROJECT [--yes]` | `DELETE /api/projects/{p}` |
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
| `dbgmon flash [--timeout S] [--port COMn] -- COMMAND …` | Flash-Hook nach [[spec_rest_port#Flash-Hook (Vertrag für Flash-Werkzeuge)]] um COMMAND |
| `dbgmon lib check PATH` | kein Endpunkt, rein lokal: vergleicht den Lib-Kern unter `PATH` mit der Referenz ([[#Lib-Kern prüfen]]) |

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

`dbgmon status` ohne Projekt (weder `-p` noch `DBGMON_PROJECT` noch
Projekt-Datei) zeigt alle Projekte als Tabelle (Spalten `PROJECT`, `STATE`,
`PORT`, `BAUD`, `SESSION`, `NOTE`) und als letzte Zeile
`dbgmon <version>`; mit Projekt
zeigt es die Felder dieses Projekts (`Project`, `State`, `Port`, `Session`,
`Last ID`, `Lease`, `Last error`).

`dbgmon handshake` ist der erste Aufruf eines fremden Projekts
([[spec_rest#Versionierung]]); es braucht kein Projekt. Text: Zeile 1
`debugMonitor <version>`. Mit `--known X.Y.Z` (die Version, die der Aufrufer
kennt) folgt eine Zeile `Version unchanged (<version>)`, sonst
`Version changed: <known> -> <server> (compatible)` bzw. `(BREAKING)` (nach der
`breaking`-Regel) und die Zeile `Review the spec before continuing.`; danach,
falls vorhanden, `Docs: <entry>` mit dem Pfad der Einstiegsseite. Bei
geänderter Version gilt für den Aufrufer die Pflicht aus
[[spec_rest#Versionierung]]: Spec durchsehen, bevor er weiterarbeitet.
`--json` gibt die Antwort der API unverändert aus. Exit 0 (auch bei geänderter
Version), 3 Daemon nicht erreichbar, 4 ungültiges `--known` oder sonstiger
Fehler.

`dbgmon --version` gibt `dbgmon <version>` aus;
`dbgmon --help` endet mit einem Epilog, der auf
`docs/howto/howto_api.md` verweist.

`dbgmon project add` legt das Projekt an und startet seine Verbindung. Mit
`--id` gibt es die Projekt-`id` vor; gibt es ein Projekt mit dieser `id`
schon (Antwort 200), endet `add` mit Exit 0, gibt den Hinweis
„project already exists (id …) — unchanged“ auf stderr aus und zeigt das
vorhandene, unveränderte Projekt.
`project set` ändert Name, Port, Baudrate oder `id` (die Projektangabe ist
hier das Positionsargument, nicht `-p`); `--id` stellt das Projekt samt
Zeilen und Sitzungen auf die neue `id` um (Umschlüsseln nach
[[spec_rest_projekte]]). `--no-port` entfernt den Port (`"port": null`,
[[spec_rest_projekte#Port entfernen]]); zusammen mit `--port` ist es ein
Parameterfehler (Exit 4). Ohne `--id`, `--name`, `--port`, `--no-port`
und `--baud` endet `project set` mit Exit 4 („nothing to change“). `--id`
wird lokal geprüft (kanonische UUID); ein ungültiger Wert ist ein
Parameterfehler (Exit 4). Lehnt der Daemon eine neue `id` bei `add` mit
409 `name_taken` ab, nennt die Meldung
`dbgmon project set NAME --id UUID` als Abhilfe.

**Port eines anderen Projekts** (`project add`, `project set`, `init`):
Hat ein anderes Projekt den Port konfiguriert (409 `port_in_use`), endet der
Befehl mit Exit 4; die Meldung nennt das haltende Projekt und den fertigen
Befehl mit `--take-over`. Mit `--take-over` schickt die CLI
`"take_over": true` mit und übernimmt den Port
([[spec_rest_projekte#Port-Übernahme (take_over)]]); hat sie ihn
übernommen, steht auf stderr ein Hinweis (etwa „Port COM3 taken over from
project PV-EINK“), und die `--json`-Ausgabe enthält `taken_from` (im
Projekt-Objekt, wie in der API-Antwort). Hat das haltende Projekt den Port
gerade freigegeben (409 `port_released`, z. B. während eines Flash-Vorgangs),
endet der Befehl mit Exit 4 und einer Meldung, die das Projekt nennt.
`--take-over` ohne `--port` wirkt nicht. Die CLI schickt `port` nur mit, wenn
`--port` angegeben ist, und `"port": null` nur bei `--no-port`.

`dbgmon init` richtet ein Firmware-Projekt ein; es läuft im Verzeichnis des
Firmware-Projekts (`-p` und `DBGMON_PROJECT` gelten hier nicht):

1. Projekt-Datei suchen wie in [[#Projekt-Datei]].
   - Gefunden: `id` und `name` stammen aus ihr. Eine kaputte Datei ist
     Exit 4. Ein angegebenes `NAME`, das (ohne Beachtung der Schreibweise)
     vom `name` der Datei abweicht, ist Exit 4 mit einer Meldung, die beide
     Namen und den Pfad nennt — die Datei wird nie überschrieben.
   - Nicht gefunden: `init` schreibt `.dbgmon.json` ins aktuelle Verzeichnis,
     mit einer neuen zufälligen UUID (Version 4) und `NAME` (Standard: Name
     des aktuellen Verzeichnisses). Ist der Name kein gültiger Projektname
     (Regeln in [[spec_rest#Datenobjekte]]), endet `init` mit Exit 4, ohne
     die Datei zu schreiben.
2. `POST /api/projects` mit `id`, `name` und, falls angegeben, `port`/`baud`
   (mit `--take-over` zusätzlich `"take_over": true`). Gab es das Projekt
   schon (200) und sind `--port` oder `--baud` angegeben, folgt
   `PATCH /api/projects/{p}` mit genau diesen Werten (und `take_over`) —
   die Port-Übernahme klappt so auch für ein Projekt, das der Daemon schon
   kennt.
3. Ausgabe auf stdout: der Pfad der Datei mit dem Zusatz `created` bzw.
   `found` (Zeile `Project file:`), ob das Projekt im Daemon neu angelegt
   wurde oder es schon gab (Zeile `Daemon:` mit `project created` bzw.
   `project already existed`), und die Felder des Projekts wie bei `status`. Mit `--json` eine
   Zeile `{"file": "<pfad>", "file_created": true|false, "project_created": true|false, "project": { /* Project */ }}`.
   Heißt das Projekt im Daemon anders als in der Datei, folgt ein Hinweis
   auf stderr.

Die Datei entsteht vor der Anfrage an den Daemon: Ist er nicht erreichbar,
bleibt sie bestehen, `init` meldet ihren Pfad auf stderr und endet mit
Exit 3; ein späteres `dbgmon init` legt das Projekt dann an. Antwortet der
Daemon mit 409 `name_taken` (ein Projekt dieses Namens hat eine andere `id`),
endet `init` mit Exit 4; die Meldung nennt
`dbgmon project set <name> --id <uuid>`, das das vorhandene Projekt samt
History auf die `id` der Datei umstellt.

`project rm` und `clear` fragen vor dem Löschen nach: Die Frage steht auf
stderr (`[y/N]`), die Vorgabe ist „nein“, als Ja gelten nur `y` und `yes`
(ohne Beachtung der Schreibweise). `--yes` überspringt die Rückfrage. Ohne
Bestätigung passiert nichts (Exit 4); läuft der Befehl ohne Terminal und
ohne `--yes`, gibt er einen Hinweis auf `--yes` aus und endet mit Exit 4.
`clear` löscht **alle** Zeilen und Sitzungen des Projekts.

`dbgmon tail` zeigt die letzten `-n`/`--last` Zeilen (Standard 20); mit `-f`
liest es danach live weiter, bis Strg+C (Exit 0) oder der Daemon wegfällt
(Exit 3). Beendet der Daemon sich über `POST /api/shutdown` (Nachricht
`shutdown`), endet `tail -f` mit Exit 3 und der Meldung „daemon was shut
down“. Wird der Verlauf des Projekts gelöscht (Nachricht `cleared`),
gibt `tail -f` einen Hinweis auf stderr aus und liest weiter; wird das
Projekt gelöscht (Nachricht `project_deleted`), endet es mit Exit 4 und der
Meldung „project was deleted“. Übernimmt ein anderes Projekt den Port
(Nachricht `port_taken`), liest `tail -f` ohne eigene Meldung weiter — die
`system`-Zeile „Port … handed over to project …“ zeigt es.

`dbgmon shutdown` beendet den Daemon und endet mit Exit 0, sobald er die
Anforderung angenommen hat; ist er nicht erreichbar, mit Exit 3.
`dbgmon serve` endet nach einem solchen Shutdown mit Exit 0. Hängt der
Prozess danach länger als 15 s, beendet ihn eine Notbremse hart mit Exit 4.

`dbgmon wait` gibt in der Textform die Zeile aus, die das Warten beendet hat;
Fehlschlag und Timeout melden sich als Hinweis auf stderr. `--timeout` ist
eine positive Zahl; der Wertebereich 0,1–600 gilt serverseitig.

`dbgmon release` gibt das Projekt per `-p` oder, über `--port`, per Port an
(Endpunkt `POST /api/port/release` in [[spec_rest_port]]). **`--port` gewinnt:** Ist
es gegeben, wird ein Projekt aus `-p` bzw. `DBGMON_PROJECT` nicht mitgeschickt.
Es meldet bei `released: false` (kein Projekt hat diesen Port) einen Hinweis
und endet mit Exit 0.

`dbgmon flash` folgt dem Flash-Hook-Vertrag. Der Flash-Port ist `--port`;
fehlt er, ist es der konfigurierte Port des Projekts aus der Projektauswahl
(`-p`, `DBGMON_PROJECT`, Projekt-Datei; das Projekt wird per
`GET /api/projects/{p}` gelesen, hat es keinen Port, läuft COMMAND ohne
Monitor weiter). Mit `--port` schickt `flash` nur den Port (ein Projekt gilt
dann nicht); ohne `--port` schickt es Projekt und Port. Fehlen beide, endet
`flash` mit Exit 4. Den Port holt
`flash` über die Projekt-`id` aus der `release`-Antwort zurück. Ist der Daemon
nicht erreichbar, läuft COMMAND trotzdem (mit Hinweiszeile). Hat der Daemon
freigegeben, holt `flash` den Port **immer** zurück — auch wenn COMMAND
fehlschlägt oder abgebrochen wird. Marker schreibt es nur, wenn der Daemon
freigegeben hat: `flash start` nach der erfolgreichen Freigabe und
`flash end rc=<code>` nach COMMAND, jeweils vor dem `acquire`, in die History
des freigegebenen Projekts; hat COMMAND keinen Exit-Code geliefert (Abbruch),
lautet der Marker `flash end rc=?`. Ohne Freigabe (kein Monitor, Port
unbekannt) entstehen keine Marker.

- `--timeout` (Lease, 1–3600 s) wird lokal geprüft, ein Wert außerhalb ist
  ein Parameterfehler (Exit 4). Fehlt COMMAND, endet `flash` mit Exit 4.
- COMMAND läuft ohne Shell; sein Name wird über `PATH` gesucht (unter Windows
  auch `.cmd`/`.bat`). Findet sich COMMAND nicht, ist der Exit-Code 127, lässt
  er sich nicht starten, 126.
- Strg+C erreicht auch COMMAND; `flash` wartet kurz auf dessen Ende, beendet
  ihn sonst, schreibt den Marker und holt den Port zurück.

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
| `1` | bei `wait`: Timeout; bei `lib check`: Kern weicht ab |
| `2` | bei `wait`: Fehlschlag (`--fail` oder `--fail-on-error`) |
| `3` | Daemon nicht erreichbar (nicht bei `flash` und `lib check`) |
| `4` | sonstiger Fehler (ungültige Parameter, kaputte Projekt-Datei, Port nicht verbunden, Abbruch mit Strg+C) |
| andere | bei `flash`: Exit-Code von COMMAND (`126` nicht startbar, `127` nicht gefunden) |

- Ungültige Kommandozeilen-Parameter enden immer mit `4`, nie mit `2` — `2`
  bedeutet bei `wait` „Fehlschlag“.
- Strg+C beendet jeden Befehl mit `4`, außer `tail -f` (Exit 0) und `flash`
  (Exit-Code von COMMAND).
- Eine abgebrochene Pipe (`dbgmon lines | head`) ist kein Fehler: Exit 0.

## Was ausdrücklich nicht gilt

- Die CLI greift nie selbst auf den COM-Port zu (außer `serve`, das den
  Daemon startet).
