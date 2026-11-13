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
./run.sh COM3            # Port COM3, Baudrate 115200 (oder die zuletzt gespeicherte)
./run.sh COM3 921600     # mit anderer Baudrate
./run.sh                 # zuletzt gespeicherte Konfiguration
```

`run.sh` startet den Daemon vom Terminal gelöst (eigene versteckte Konsole;
er läuft nach dem Schließen des Git-Bash-Fensters weiter), wartet bis zu
15 s auf `GET /api/status`, gibt Zustand, Port und Baudrate aus und öffnet die
Web-UI im Browser: <http://127.0.0.1:3333/>.

Ohne Port-Argument nimmt der Daemon den zuletzt gespeicherten Port; ist noch
keiner bekannt, läuft er im Zustand `connecting` und wartet, bis du in der
Web-UI oder per `dbgmon config --port COMx` einen Port setzt.

### Umgebungsvariablen

| Variable | Wirkung |
|---|---|
| `DBGMON_HTTP_PORT` | HTTP-Port des Daemons (Standard `3333`); gilt auch für `kill.sh` |
| `DBGMON_DB` | Pfad der History-Datenbank (sonst `%LOCALAPPDATA%\dbgmon\history.db`) |
| `DBGMON_NO_BROWSER` | `1`: Browser nicht öffnen |

Läuft der Daemon auf einem anderen HTTP-Port, setze für die CLI
`DBGMON_URL=http://127.0.0.1:<port>`.

### Läuft der Daemon schon

`run.sh` startet dann **nichts neu**. Gibst du einen Port (und eine
Baudrate) an, setzt es sie per `PUT /api/config` auf dem laufenden Daemon —
der Daemon öffnet den Port neu und beginnt eine neue Sitzung. Eine Baudrate
ohne Port wird ignoriert.

### Logs

Der gestartete Daemon schreibt nach `data/server.log` (stdout) und
`data/server.err.log` (stderr). Bei einem anderen HTTP-Port heißen die
Dateien `data/server-<port>.log` und `data/server-<port>.err.log`. Startet
der Daemon nicht, zeigt `run.sh` die letzten Zeilen beider Dateien.

## Daemon stoppen

Geordnet beenden — der Daemon schließt COM-Port und Datenbank:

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
uv run dbgmon serve --port COM3 --baud 115200 --http-port 3333
uv run dbgmon serve --db D:/daten/test.db      # andere History-Datenbank
```

Der Daemon läuft im Terminal, Strg+C beendet ihn. Alle Parameter sind
optional ([[spec_cli]]).

## Ohne Board ausprobieren

pyserial bietet mit `loop://` einen virtuellen Port, der gesendete Bytes
zurückliefert.

1. Starte den Daemon: `./run.sh loop://`
2. Sende Text: `uv run dbgmon send "hallo"`
3. Lies mit: `uv run dbgmon tail -n 5` — es erscheinen die `host`-Zeile
   („hallo“, vom PC gesendet) und eine `device`-Zeile mit demselben Text
   (vom virtuellen Port zurückgegeben).
4. Öffne die Web-UI und beobachte die Zeilen live.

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
- **`kill.sh` beendet nichts („kein dbgmon-Daemon“):** Prüfe mit
  `netstat -ano`, welches Programm auf dem Port lauscht, und beende es
  selbst, wenn es ein Altprozess ist.
