---
type: howto
topic: betrieb
status: aktuell
hub: true
---

# Daemon starten, stoppen und ausprobieren

Anleitung für den Betrieb des debugMonitor-Daemons unter Windows. Imperativ,
ausführbar — das WARUM steht in [[decisions]], den Aufbau beschreibt
[[arch_system]]. Die Befehle der CLI stehen in [[spec_cli]]. Fremde Projekte, die andocken
wollen, beginnen bei [[howto_api]]. Diese Hub-Note trägt Start, Stopp,
Ausprobieren und die Fehlersuche; Projekte und Geräte stehen in Teil-Notes
([[#Projekte, Geräte und Daten]]).

## Voraussetzungen

- Eine Shell im Projekt-Root (`d:\projekte\arduino\debugMonitor`). Dort
  liegen die Skript-Paare `run.sh`/`kill.sh` (Git Bash) und
  `run.bat`/`kill.bat` (cmd, PowerShell oder Doppelklick im Explorer, ohne
  Git Bash; braucht nur Windows PowerShell 5.1). Beide Paare tun dasselbe;
  die Beispiele unten zeigen beide.
- `uv` im `PATH`.
- Für ein echtes Board: das Board per USB verbunden. Den COM-Port musst du
  nicht kennen: Der Daemon findet Boards bekannter USB-Seriell-Chips an jedem
  Port (`COM3`, `COM4`, `COM5` …) von selbst. Nur wenn du einen Port festlegen
  willst (oder dein Chip nicht zu den bekannten gehört), gibst du ihn an, z. B.
  `COM3`.

## Daemon starten

```sh
./run.sh                 # gespeicherte Konfiguration aller Projekte; Boards werden an jedem Port gefunden
./run.sh COM3            # legt Port COM3 für das Projekt „default“ fest, Baudrate 115200 (oder die gespeicherte)
./run.sh COM3 921600     # mit anderer Baudrate
DBGMON_PROJECT=wetter ./run.sh COM5   # Port COM5 für das Projekt „wetter“
```

Ohne Git Bash (cmd oder PowerShell, aus jedem Arbeitsverzeichnis; in
PowerShell mit `.\` davor):

```bat
run.bat COM3             # wie ./run.sh COM3
run.bat COM3 921600
run.bat

rem cmd: Umgebungsvariable für die laufende Sitzung setzen
set DBGMON_PROJECT=wetter
run.bat COM5
```

```powershell
$env:DBGMON_PROJECT = 'wetter'
.\run.bat COM5
```

`run.sh` und `run.bat` starten den Daemon vom Terminal gelöst (eigene
versteckte Konsole; er läuft nach dem Schließen des Git-Bash- bzw.
Konsolenfensters weiter), warten bis zu 15 s auf `GET /api/status`, geben den
Zustand **je Projekt** aus (Zustand, Port, Baudrate, letzter Fehler) und
öffnen die Web-UI im Browser: <http://127.0.0.1:3333/>. Meldungen,
Logdateien und Exit-Codes sind bei beiden gleich.

Die Web-UI und die API sind **nur über `127.0.0.1` bzw. `localhost`** (auch
`[::1]`) erreichbar. Ruft du sie über die LAN-IP oder den Rechnernamen auf,
antwortet der Daemon mit 403 `forbidden` — das ist Absicht, kein Fehler
([[spec_rest#Allgemeines]]).

`run.bat` und `kill.bat` lassen sich auch per Doppelklick im Explorer
starten (ohne Argumente, also mit der gespeicherten Konfiguration). Das
Fenster wartet am Ende auf einen Tastendruck, damit du die Ausgabe lesen
kannst; aus einer Konsole aufgerufen, kehren die Skripte sofort zurück.

COM-Port und Baudrate gelten für das Projekt aus `DBGMON_PROJECT`, sonst für
das Projekt `default`; es wird angelegt, falls es fehlt. Der COM-Port **legt**
ihn für das Projekt **fest** (der Daemon hält ihn immer offen, auch wenn dort
gerade kein Board hängt) — er ist optional. Ohne Argumente
nimmt jedes Projekt seinen gespeicherten Port. Hat ein Projekt keinen
festen Port, steht es im Zustand `no_port`, bis ein Board an irgendeinem Port
auftaucht und dem Projekt zugeordnet wird (Boot-Marker, eingetragene MAC oder
von Hand, [[howto_betrieb_geraete]]); dann zeigt das Projekt diesen Port als
seinen (in der CLI mit dem Zusatz „(auto)“) und ist `connected`. Wo das Board
steckt, merkt sich der Daemon nur, solange es steckt. Gibt es noch gar kein
Projekt, legt der Daemon `default` an.

Den Daemon schaltest du für Tests und Sonderfälle so um: `DBGMON_AUTO_PORTS=off`
öffnet nur festgelegte Ports; `DBGMON_IGNORE_PORTS=COM7,1A86:7523` nimmt Ports
(Name oder USB-`VID:PID`) vom automatischen Öffnen aus, etwa ein Board, das
gerade die Arduino-IDE benutzt. Setze bei manuellen Test-Daemons neben eigenem
`DBGMON_HTTP_PORT` und `DBGMON_DB` am besten `DBGMON_AUTO_PORTS=off`, damit er
dem Daemon des Nutzers keine echten Ports wegschnappt.

### Umgebungsvariablen

| Variable | Wirkung |
|---|---|
| `DBGMON_HTTP_PORT` | HTTP-Port des Daemons (Standard `3333`); gilt auch für `kill.sh`/`kill.bat` |
| `DBGMON_DB` | Pfad der History-Datenbank (sonst `%LOCALAPPDATA%\dbgmon\history.db`) |
| `DBGMON_PROJECT` | für `run.sh`/`run.bat`: Projekt, für das COM-Port und Baudrate gelten (Standard `default`); für die CLI: Vorgabe von `-p` |
| `DBGMON_NO_BROWSER` | `1`: Browser nicht öffnen |
| `DBGMON_AUTO_PORTS` | `off` (auch `0`, `false`, `no`): Port-Wächter ausschalten — der Daemon öffnet nur noch festgelegte Ports; sonst öffnet er jeden Port eines bekannten Board-Chips selbst ([[spec_rest_geraete#Automatische Ports (Port-Wächter)]]) |
| `DBGMON_IGNORE_PORTS` | Komma-Liste aus Portnamen (`COM7`) und USB-Kennungen `VID:PID` in Hex (`1A86:7523`), die der Daemon nie automatisch öffnet; festgelegte Ports betrifft sie nicht |

Setzen: in Git Bash `DBGMON_DB=… ./run.sh` bzw. `export …`, in cmd
`set DBGMON_DB=…`, in PowerShell `$env:DBGMON_DB = '…'`. Ein relativer
`DBGMON_DB` gilt bei `run.bat` relativ zur Projektwurzel.

Läuft der Daemon auf einem anderen HTTP-Port, setze für die CLI
`DBGMON_URL=http://127.0.0.1:<port>`.

### Läuft der Daemon schon

`run.sh`/`run.bat` starten dann **nichts neu**. Gibst du einen Port und/oder
eine Baudrate an, setzen sie diese per `PATCH /api/projects/<projekt>` auf dem
laufenden Daemon — das Projekt öffnet den Port neu und beginnt eine neue
Sitzung. Gibt es das Projekt noch nicht (`404`), legen sie es per
`POST /api/projects` an. Eine Baudrate ohne Port ändert nur die Baudrate.
Am Ende zeigt es den Zustand aller Projekte.

### Logs

Der gestartete Daemon schreibt nach `data/server.log` (stdout) und
`data/server.err.log` (stderr). Bei einem anderen HTTP-Port heißen die
Dateien `data/server-<port>.log` und `data/server-<port>.err.log`. Startet
der Daemon nicht, zeigen `run.sh`/`run.bat` die letzten Zeilen beider Dateien.

## Projekte, Geräte und Daten

Nach dem Start richtest du Projekte ein und ordnest Boards zu. Die Abläufe
stehen in zwei Teil-Notes:

- [[howto_betrieb_projekte]] — Projekte anlegen, ändern und löschen (CLI und
  Web-UI), Port entfernen und teilen, Projekt-`id` auf mehreren Rechnern,
  Verlauf löschen (Clear), Daten einer älteren Datenbank.
- [[howto_betrieb_geraete]] — Geräte und Verbindungen (`devices`, `identify`,
  `assign`, `device set`), das System-Projekt `Unknown`, Web-UI mit Popup
  „Running ESP32 detected“, Geräteleiste, Rückfrage beim Eintragen und Zustand `standby`.

## Daemon stoppen

Geordnet beenden — der Daemon schließt alle COM-Ports und die Datenbank:

```sh
uv run dbgmon shutdown
```

Oder in der Web-UI den Knopf „Stop daemon“ (mit Rückfrage). Neustart:
`./run.sh` bzw. `run.bat`.

Reagiert der Daemon nicht, bleibt `kill.sh` bzw. `kill.bat`:

```sh
./kill.sh
```

```bat
kill.bat
```

`kill.sh`/`kill.bat` finden den Prozess, der auf `127.0.0.1:<port>` lauscht, geht die
Prozesskette (`python` → `dbgmon.exe` → `uv.exe`) hoch und beendet sie samt
Kindern. Läuft kein Daemon, meldet es das und endet mit Exit 0. Lauscht auf
dem Port ein fremdes Programm, beendet es nichts und endet mit Exit 1.

## Direkt im Vordergrund starten

```sh
uv run dbgmon serve --project wetter --port COM3 --baud 115200 --http-port 3333
uv run dbgmon serve --db D:/daten/test.db      # andere History-Datenbank
```

Der Daemon läuft im Terminal, Strg+C beendet ihn. Alle Parameter sind
optional ([[spec_cli_daemon#Daemon starten (serve)]]). `--port` und `--baud` gelten für das Projekt aus
`--project` (wird angelegt, falls es fehlt); gibt es mehrere Projekte, ist
`--port`/`--baud` ohne `--project` ein Fehler. Ohne `--port`/`--baud` starten
alle Projekte mit ihrer gespeicherten Konfiguration.

## Ohne Board ausprobieren

pyserial bietet mit `loop://` einen virtuellen Port, der gesendete Bytes
zurückliefert.

Zum Ausprobieren nie Port 3333 und nie die echte History verwenden, wenn dort
ein Daemon läuft: setze `DBGMON_HTTP_PORT` und `DBGMON_DB` auf eigene Werte
und `DBGMON_AUTO_PORTS=off` (sonst öffnet der Test-Daemon die echten Board-Ports
und blockiert sie für den Daemon des Nutzers); die CLI erreicht diesen Daemon
dann über `DBGMON_URL`.

1. Starte den Daemon: `./run.sh loop://` bzw. `run.bat loop://` — das Projekt
   `default` bekommt den virtuellen Port.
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

- **`run.sh`/`run.bat` meldet „daemon not responding on … after 15 s“:** Schau in
  `data/server.err.log`; häufig belegt ein anderes Programm den HTTP-Port
  (`DBGMON_HTTP_PORT` ändern).
- **Start bricht mit „Das Element wurde bereits hinzugefügt … LANG … lang“
  ab:** Git Bash kann Umgebungsvariablen liefern, die sich nur in der
  Schreibweise unterscheiden (z. B. `LANG` und `lang`); Windows PowerShell 5.1
  verträgt das beim Start des Daemons nicht. `run.sh` und `run.bat` entfernen
  solche Doppel selbst (es bleibt die großgeschriebene Variable), der Fehler
  tritt also nur auf, wenn du den Daemon auf anderem Weg aus einer solchen
  Umgebung startest — dann die Doppel zuvor entfernen oder `run.sh`/`run.bat`
  nutzen ([[decisions]]).
- **Zustand bleibt `connecting` mit „Access is denied“ (Text des Betriebssystems):** Ein anderes
  Programm (Arduino-IDE, Flash-Werkzeug, Terminal) hält den COM-Port. Beende
  es oder gib den Port frei — der Daemon versucht es jede Sekunde neu.
- **Port wird von einem Flash-Werkzeug gebraucht:** `dbgmon release`
  bzw. der Flash-Hook ([[howto_esp32]]). ESP-Boards kann der Daemon auch selbst
  flashen (`dbgmon esp-flash`, [[howto_esp32#6. Flashen]]).
- **Die Web-UI oder die API antwortet mit 403 `forbidden`:** Du hast den Daemon
  nicht über `127.0.0.1`/`localhost` aufgerufen (z. B. LAN-IP oder
  Rechnername). Nimm `http://127.0.0.1:<port>/` bzw. setze `DBGMON_URL`
  entsprechend.
- **Zeilen erscheinen nicht im erwarteten Projekt:** Das Board ist noch keinem
  Projekt zugeordnet — die Zeilen stehen im System-Projekt `Unknown`
  (`dbgmon tail -p Unknown`) und wandern ins Projekt, sobald das Board
  zugeordnet wird ([[spec_rest_geraete#Nachträgliche Zuordnung]]). Zuordnen
  von Hand: `dbgmon identify` bzw. `dbgmon assign` ([[howto_betrieb_geraete#Geräte und Verbindungen]]).
- **Zustand `no_port`:** Das Projekt hat keinen festen Port und gerade kein
  zugeordnetes Board (neu ohne Port angelegt oder `--no-port`); `send`,
  `reset`, `acquire` und `release` lehnen es ab. Stecke das Board an (der
  Daemon findet es an jedem Port bekannter Chips und ordnet es per Boot-Marker
  oder eingetragener MAC zu, sonst von Hand `dbgmon assign`), oder lege einen
  Port fest: `dbgmon project set <name> --port COMx`.
- **Das Board wird nicht gefunden:** Prüfe mit `dbgmon ports`, ob der Port als
  `(auto)` erscheint. Steht er nicht darin, ist der USB-Chip nicht in der Liste
  der bekannten (dann den Port am Projekt festlegen) oder steht in
  `DBGMON_IGNORE_PORTS`; ist `DBGMON_AUTO_PORTS=off` gesetzt, öffnet der Daemon
  nur festgelegte Ports.
- **Daemon bricht mit „unknown schema version“ ab:** Die Datenbank hat eine
  neuere Schema-Version, als dieser Daemon kennt (ein neuerer Daemon hat sie
  angehoben). Starte die neuere Version oder stelle eine Sicherungskopie von
  `history.db` wieder her.
- **Der CLI-Befehl meldet „no project given“:** Gib `-p NAME` an,
  setze `DBGMON_PROJECT` oder arbeite in einem Verzeichnis mit
  `.dbgmon.json` (anlegen: `dbgmon init`, [[howto_esp32]]); die Meldung
  listet die vorhandenen Projekte.
- **`name_taken` oder `id_taken` bei `project add --id`/`project set --id`:**
  Der Name gehört einem Projekt mit anderer `id` (dann `project set NAME --id
  UUID`), bzw. die `id` hat schon ein anderes Projekt.
- **`kill.sh`/`kill.bat` beendet nichts („not a dbgmon daemon, not stopped“):** Prüfe mit
  `netstat -ano`, welches Programm auf dem Port lauscht, und beende es
  selbst, wenn es ein Altprozess ist.
