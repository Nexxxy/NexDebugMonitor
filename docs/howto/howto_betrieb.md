---
type: howto
topic: betrieb
status: aktuell
---

# Daemon starten, stoppen und ausprobieren

Anleitung für den Betrieb des debugMonitor-Daemons unter Windows. Imperativ,
ausführbar — das WARUM steht in [[decisions]], den Aufbau beschreibt
[[arch_system]]. Die Befehle der CLI stehen in [[spec_cli]].

## Voraussetzungen

- Git Bash im Projekt-Root (`d:\projekte\arduino\debugMonitor`) — dort
  liegen `run.sh` und `kill.sh`.
- `uv` im `PATH`.
- Für ein echtes Board: der COM-Port, z. B. `COM3`, und das Board per USB
  verbunden.

## Daemon starten

```sh
./run.sh COM3            # Port COM3 für das Projekt „default“, Baudrate 115200 (oder die gespeicherte)
./run.sh COM3 921600     # mit anderer Baudrate
./run.sh                 # gespeicherte Konfiguration aller Projekte
DBGMON_PROJECT=wetter ./run.sh COM5   # Port COM5 für das Projekt „wetter“
```

`run.sh` startet den Daemon vom Terminal gelöst (eigene versteckte Konsole;
er läuft nach dem Schließen des Git-Bash-Fensters weiter), wartet bis zu
15 s auf `GET /api/status`, gibt den Zustand **je Projekt** aus (Zustand,
Port, Baudrate, letzter Fehler) und öffnet die Web-UI im Browser:
<http://127.0.0.1:3333/>.

COM-Port und Baudrate gelten für das Projekt aus `DBGMON_PROJECT`, sonst für
das Projekt `default`; es wird angelegt, falls es fehlt. Ohne Argumente
nimmt jedes Projekt seinen gespeicherten Port; hat ein Projekt keinen, läuft
es im Zustand `connecting` und wartet, bis du in der Web-UI oder per
`dbgmon project set` einen Port setzt. Gibt es noch gar kein Projekt, legt
der Daemon `default` an.

### Umgebungsvariablen

| Variable | Wirkung |
|---|---|
| `DBGMON_HTTP_PORT` | HTTP-Port des Daemons (Standard `3333`); gilt auch für `kill.sh` |
| `DBGMON_DB` | Pfad der History-Datenbank (sonst `%LOCALAPPDATA%\dbgmon\history.db`) |
| `DBGMON_PROJECT` | für `run.sh`: Projekt, für das COM-Port und Baudrate gelten (Standard `default`); für die CLI: Vorgabe von `-p` |
| `DBGMON_NO_BROWSER` | `1`: Browser nicht öffnen |

Läuft der Daemon auf einem anderen HTTP-Port, setze für die CLI
`DBGMON_URL=http://127.0.0.1:<port>`.

### Läuft der Daemon schon

`run.sh` startet dann **nichts neu**. Gibst du einen Port und/oder eine
Baudrate an, setzt es sie per `PATCH /api/projects/<projekt>` auf dem
laufenden Daemon — das Projekt öffnet den Port neu und beginnt eine neue
Sitzung. Gibt es das Projekt noch nicht (`404`), legt `run.sh` es per
`POST /api/projects` an. Eine Baudrate ohne Port ändert nur die Baudrate.
Am Ende zeigt es den Zustand aller Projekte.

### Logs

Der gestartete Daemon schreibt nach `data/server.log` (stdout) und
`data/server.err.log` (stderr). Bei einem anderen HTTP-Port heißen die
Dateien `data/server-<port>.log` und `data/server-<port>.err.log`. Startet
der Daemon nicht, zeigt `run.sh` die letzten Zeilen beider Dateien.

## Projekte verwalten

Ein Projekt ist ein Board an einem COM-Port mit eigenen Zeilen und
Sitzungen; der Daemon betreut beliebig viele gleichzeitig. Die CLI braucht für
projektbezogene Befehle ein Projekt: `-p NAME` (vor oder nach dem Befehl)
oder die Umgebungsvariable `DBGMON_PROJECT`. Fehlt beides, nennt der Befehl
beides und listet die vorhandenen Projekte.

```sh
uv run dbgmon projects                                   # alle Projekte
uv run dbgmon project add wetter --port COM5 --baud 115200
uv run dbgmon project set wetter --port COM7             # Port ändern (öffnet neu)
uv run dbgmon project set wetter --name wetterstation    # umbenennen
uv run dbgmon project rm wetterstation                   # löschen, fragt nach
export DBGMON_PROJECT=wetterstation                      # Vorgabe für -p
uv run dbgmon tail -n 20                                 # wirkt auf wetterstation
uv run dbgmon -p default tail -n 20                      # anderes Projekt
uv run dbgmon status                                     # Tabelle aller Projekte
uv run dbgmon status -p wetterstation                    # Felder eines Projekts
```

`dbgmon config` gibt es nicht mehr: Port und Baudrate setzt `project set`
(oder die Web-UI).

In der Web-UI wählst du das Projekt im Dropdown links in der Steuerleiste; die
Knöpfe daneben legen Projekte an, ändern sie oder löschen sie (mit Rückfrage).
Die Wahl bleibt über ein Neuladen erhalten (`localStorage`) und steht im
Adressfeld als `#project=<name>`; ein Link mit diesem Hash öffnet das Projekt
direkt und hat Vorrang vor der gemerkten Wahl.

### Verlauf löschen (Clear)

Clear löscht **alle** Zeilen und Sitzungen eines Projekts endgültig; die
Sitzungsnummern beginnen danach wieder bei 1. Andere Projekte bleiben
unberührt.

```sh
uv run dbgmon clear -p wetterstation          # fragt nach (j/N)
uv run dbgmon clear -p wetterstation --yes    # ohne Rückfrage, für Skripte
```

`project rm` und `clear` fragen nur an einem Terminal nach; ohne Terminal
brauchen sie `--yes`, sonst tun sie nichts (Exit 4). In der Web-UI ist es der
Knopf „Clear“ in der Steuerleiste (mit Rückfrage); auch andere offene Browser
und ein laufendes `dbgmon tail -f` bekommen es mit.

### Daten einer älteren Datenbank

Eine History-Datenbank aus der Zeit ohne Projekte migriert der Daemon beim
ersten Start selbst: Alles landet im Projekt `default`, mit dem bisherigen Port
und der Baudrate. Eine Sicherungskopie von `history.db` vor dem ersten
Start mit einer neuen Version ist trotzdem ratsam.

## Daemon stoppen

Geordnet beenden — der Daemon schließt alle COM-Ports und die Datenbank:

```sh
uv run dbgmon shutdown
```

Oder in der Web-UI den Knopf „Daemon beenden“ (mit Rückfrage). Neustart:
`./run.sh`.

Reagiert der Daemon nicht, bleibt `kill.sh`:

```sh
./kill.sh
```

`kill.sh` findet den Prozess, der auf `127.0.0.1:<port>` lauscht, geht die
Prozesskette (`python` → `dbgmon.exe` → `uv.exe`) hoch und beendet sie samt
Kindern. Läuft kein Daemon, meldet es das und endet mit Exit 0. Lauscht auf
dem Port ein fremdes Programm, beendet es nichts und endet mit Exit 1.

## Direkt im Vordergrund starten

```sh
uv run dbgmon serve --project wetter --port COM3 --baud 115200 --http-port 3333
uv run dbgmon serve --db D:/daten/test.db      # andere History-Datenbank
```

Der Daemon läuft im Terminal, Strg+C beendet ihn. Alle Parameter sind
optional ([[spec_cli]]). `--port` und `--baud` gelten für das Projekt aus
`--project` (wird angelegt, falls es fehlt); gibt es mehrere Projekte, ist
`--port`/`--baud` ohne `--project` ein Fehler. Ohne `--port`/`--baud` starten
alle Projekte mit ihrer gespeicherten Konfiguration.

## Ohne Board ausprobieren

pyserial bietet mit `loop://` einen virtuellen Port, der gesendete Bytes
zurückliefert.

Zum Ausprobieren nie Port 3333 und nie die echte History verwenden, wenn dort
ein Daemon läuft: setze `DBGMON_HTTP_PORT` und `DBGMON_DB` auf eigene Werte;
die CLI erreicht diesen Daemon dann über `DBGMON_URL`.

1. Starte den Daemon: `./run.sh loop://` — das Projekt `default` bekommt den
   virtuellen Port.
2. Sende Text: `uv run dbgmon -p default send "hallo"`
3. Lies mit: `uv run dbgmon -p default tail -n 5` — es erscheinen die
   `host`-Zeile („hallo“, vom PC gesendet) und eine `device`-Zeile mit demselben
   Text (vom virtuellen Port zurückgegeben).
4. Öffne die Web-UI und beobachte die Zeilen live.
5. Optional ein zweites Projekt: `uv run dbgmon project add zwei --port loop://`
   — jedes Projekt hat eigene Zeilen und Sitzungen. `dbgmon -p default clear
   --yes` leert nur `default`.

Ein Board mit der Lib NexLogMonitor liefert zusätzlich Level und
Board-Zeit; das Zeilenformat steht in [[spec_protokoll]].

## Wenn etwas schiefgeht

- **`run.sh` meldet „Daemon antwortet nach 15 s nicht“:** Schau in
  `data/server.err.log`; häufig belegt ein anderes Programm den HTTP-Port
  (`DBGMON_HTTP_PORT` ändern).
- **Zustand bleibt `connecting` mit „Zugriff verweigert“:** Ein anderes
  Programm (Arduino-IDE, Flash-Werkzeug, Terminal) hält den COM-Port. Beende
  es oder gib den Port frei — der Daemon versucht es jede Sekunde neu.
- **Port wird von einem Flash-Werkzeug gebraucht:** `dbgmon release`
  bzw. der Flash-Hook ([[howto_esp32]]).
- **`port_in_use` beim Anlegen oder Ändern eines Projekts:** Ein anderes
  Projekt hat denselben COM-Port konfiguriert (`dbgmon projects` zeigt es);
  ein Port gehört höchstens einem Projekt. `loop://`-Ports sind ausgenommen.
- **Der CLI-Befehl meldet „kein Projekt angegeben“:** Gib `-p NAME` an oder
  setze `DBGMON_PROJECT`; die Meldung listet die vorhandenen Projekte.
- **`kill.sh` beendet nichts („kein dbgmon-Daemon“):** Prüfe mit
  `netstat -ano`, welches Programm auf dem Port lauscht, und beende es
  selbst, wenn es ein Altprozess ist.
