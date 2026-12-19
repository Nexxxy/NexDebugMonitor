---
type: spec
topic: api
status: aktuell
teil_von: spec_cli
---

# CLI: Daemon, Status, Handshake, Mitlesen und Warten

Teil der CLI-Spec ([[spec_cli]]: Projektauswahl, Projekt-Datei, Textformat,
Befehlstabelle, Exit-Codes). Hier stehen die Befehle, die den Daemon starten
und beenden, seinen Zustand zeigen und Zeilen mitlesen oder abwarten:
`serve`, `status`, `handshake`, `tail`, `shutdown` und `wait`.

## Daemon starten (serve)

`dbgmon serve` startet den Daemon im Vordergrund und lauscht auf
`127.0.0.1:<http-port>`. Ohne `--port` und `--baud` übernimmt jedes Projekt
seine gespeicherte Konfiguration (Standard-Baudrate 115200), und **alle**
festen Ports öffnen ihre Verbindung. `--port` legt einen festen Port fest
(optional, [[spec_rest_projekte#Fester Port]]); `--port` und `--baud` gelten für das
Projekt `--project NAME` (es wird angelegt, falls es fehlt) und werden
gespeichert. Ohne `--project` gilt: Ist keins vorhanden, wird `default`
angelegt (mit `--port`/`--baud`, falls angegeben); ist genau ein Projekt
vorhanden, gelten `--port`/`--baud` für dieses; sind mehrere vorhanden, endet
`serve` nur dann mit einem Fehler (Exit 4, der die Projekte auflistet), wenn
`--port` oder `--baud` ohne `--project` kommen — ohne beide starten alle
Projekte unverändert. Die History-Datenbank liegt unter `--db`, sonst unter
`DBGMON_DB`, sonst unter `%LOCALAPPDATA%\dbgmon\history.db` (ohne
`LOCALAPPDATA`: `~/.local/share/dbgmon/history.db`).

`serve` startet den Port-Wächter, der jeden Port eines bekannten Board-Chips
automatisch öffnet ([[spec_rest_geraete#Automatische Ports (Port-Wächter)]]).
`DBGMON_AUTO_PORTS=off` schaltet ihn ab, `DBGMON_IGNORE_PORTS` nimmt Ports
(`COM7`) bzw. USB-Kennungen (`1A86:7523`) aus; beide gelten beim Start.
Nach den Projektzeilen gibt `serve` eine Zeile `  Auto ports: on` (bzw.
`  Auto ports: on, ignoring <Liste>`, falls `DBGMON_IGNORE_PORTS` gesetzt ist) oder
`  Auto ports: off (DBGMON_AUTO_PORTS)` aus; ein Projekt ohne festen Port steht
dort als `(no fixed port)`.

## Zustand zeigen (status)

`dbgmon status` ohne Projekt (weder `-p` noch `DBGMON_PROJECT` noch
Projekt-Datei) zeigt alle Projekte als Tabelle (Spalten `PROJECT`, `STATE`,
`PORT`, `BAUD`, `SESSION`, `NOTE`; `PORT` ist der wirksame Port, ohne festen
Port mit dem Zusatz ` (auto)` bzw. nur `(auto)`, solange kein Board
verbunden ist — beim System-Projekt `-`; ebenso bei `projects`), danach — durch eine Leerzeile getrennt,
und nur wenn es Verbindungen gibt — eine Tabelle der Verbindungen (Spalten
`PORT`, `STATE`, `MAC`, `PROJECT`; ist keine MAC bekannt, steht in `MAC` die
Identität `unknown`, `identifying` oder `failed`, ohne Projekt `-`) und als
letzte Zeile `dbgmon <version>`; mit
Projekt zeigt es die Felder dieses Projekts (`Project`, `State`, `Port`,
`Session`, `Last ID`, `Lease`, `Last error`; `Port` wie in der Tabelle mit
` (auto)` ohne festen Port, ohne wirksamen Port `(auto)`, beim
System-Projekt `(none)`) und eine Zeile `board:` —
`board: own (24:0a:…)` (die MAC des eigenen Geräts am Port; ohne sie
`board: own`), `board: assigned to project X` (Zustand `standby`),
`board: unknown` (Zustand `connected`, wenn nur dieses Projekt den Port
festlegt, sonst `standby`) oder
`board: -` (nach `board`/`board_owner`, [[spec_rest#Datenobjekte]]). Dieselbe
Zeile schließt jede Textausgabe, die die Felder eines Projekts zeigt
(`init`, `project add`, `project set`, `acquire`, `reset`).

## Handshake

`dbgmon handshake` ist der erste Aufruf eines fremden Projekts
([[spec_rest#Versionierung]]); es braucht kein Projekt. Liefert die
Projektauswahl (`-p`, `DBGMON_PROJECT`, Projekt-Datei) ein Projekt, schickt
es dieses als `project` mit und gibt am Ende zusätzlich die `board:`-Zeile
aus (wie bei `status`); fehlt ein Projekt, entfallen beide. Text: Zeile 1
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

## Mitlesen (tail)

`dbgmon tail` zeigt die letzten `-n`/`--last` Zeilen (Standard 20); mit `-f`
liest es danach live weiter, bis Strg+C (Exit 0) oder der Daemon wegfällt
(Exit 3). Beendet der Daemon sich über `POST /api/shutdown` (Nachricht
`shutdown`), endet `tail -f` mit Exit 3 und der Meldung „daemon was shut
down“. Wird der Verlauf des Projekts gelöscht (Nachricht `cleared`),
gibt `tail -f` einen Hinweis auf stderr aus und liest weiter; ebenso bei
`lines_moved` (nur im Projekt `Unknown`: „N lines moved to project X“), die
schon ausgegebenen Zeilen bleiben stehen; wird das
Projekt gelöscht (Nachricht `project_deleted`), endet es mit Exit 4 und der
Meldung „project was deleted“.

## Beenden (shutdown)

`dbgmon shutdown` beendet den Daemon und endet mit Exit 0, sobald er die
Anforderung angenommen hat; ist er nicht erreichbar, mit Exit 3.
`dbgmon serve` endet nach einem solchen Shutdown mit Exit 0. Hängt der
Prozess danach länger als 15 s, beendet ihn eine Notbremse hart mit Exit 4.

## Warten (wait)

`dbgmon wait` gibt in der Textform die Zeile aus, die das Warten beendet hat;
Fehlschlag und Timeout melden sich als Hinweis auf stderr. `--timeout` ist
eine positive Zahl; der Wertebereich 0,1–600 gilt serverseitig.
