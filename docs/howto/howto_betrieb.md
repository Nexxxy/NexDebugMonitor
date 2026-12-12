---
type: howto
topic: betrieb
status: aktuell
---

# Daemon starten, stoppen und ausprobieren

Anleitung für den Betrieb des debugMonitor-Daemons unter Windows. Imperativ,
ausführbar — das WARUM steht in [[decisions]], den Aufbau beschreibt
[[arch_system]]. Die Befehle der CLI stehen in [[spec_cli]]. Fremde Projekte, die andocken
wollen, beginnen bei [[howto_api]].

## Voraussetzungen

- Eine Shell im Projekt-Root (`d:\projekte\arduino\debugMonitor`). Dort
  liegen die Skript-Paare `run.sh`/`kill.sh` (Git Bash) und
  `run.bat`/`kill.bat` (cmd, PowerShell oder Doppelklick im Explorer, ohne
  Git Bash; braucht nur Windows PowerShell 5.1). Beide Paare tun dasselbe;
  die Beispiele unten zeigen beide.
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

`run.bat` und `kill.bat` lassen sich auch per Doppelklick im Explorer
starten (ohne Argumente, also mit der gespeicherten Konfiguration). Das
Fenster wartet am Ende auf einen Tastendruck, damit du die Ausgabe lesen
kannst; aus einer Konsole aufgerufen, kehren die Skripte sofort zurück.

COM-Port und Baudrate gelten für das Projekt aus `DBGMON_PROJECT`, sonst für
das Projekt `default`; es wird angelegt, falls es fehlt. Ohne Argumente
nimmt jedes Projekt seinen gespeicherten Port; hat ein Projekt keinen, steht
es im Zustand `no_port` (der Daemon öffnet nichts und versucht nichts erneut)
und wartet, bis du in der Web-UI oder per `dbgmon project set` einen Port
setzt. Gibt es noch gar kein Projekt, legt der Daemon `default` an.

### Umgebungsvariablen

| Variable | Wirkung |
|---|---|
| `DBGMON_HTTP_PORT` | HTTP-Port des Daemons (Standard `3333`); gilt auch für `kill.sh`/`kill.bat` |
| `DBGMON_DB` | Pfad der History-Datenbank (sonst `%LOCALAPPDATA%\dbgmon\history.db`) |
| `DBGMON_PROJECT` | für `run.sh`/`run.bat`: Projekt, für das COM-Port und Baudrate gelten (Standard `default`); für die CLI: Vorgabe von `-p` |
| `DBGMON_NO_BROWSER` | `1`: Browser nicht öffnen |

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

## Projekte verwalten

Ein Projekt ist ein Board an einem COM-Port mit eigenen Zeilen und
Sitzungen; der Daemon betreut beliebig viele gleichzeitig. Die CLI braucht für
projektbezogene Befehle ein Projekt: `-p NAME` (vor oder nach dem Befehl),
sonst die Umgebungsvariable `DBGMON_PROJECT`, sonst die `id` aus der
Projekt-Datei `.dbgmon.json` (ab dem aktuellen Verzeichnis aufwärts gesucht;
sie entsteht mit `dbgmon init`, s. [[howto_esp32]]). Liefert keine Quelle ein
Projekt, nennt der Befehl alle drei und listet die vorhandenen Projekte.

```sh
uv run dbgmon projects                                   # alle Projekte
uv run dbgmon project add wetter --port COM5 --baud 115200
uv run dbgmon project set wetter --port COM7             # Port ändern (öffnet neu)
uv run dbgmon project set wetter --no-port               # Port entfernen (Zustand no_port)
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

### Port entfernen und teilen

Mehrere Projekte dürfen denselben COM-Port eintragen; der Daemon öffnet ihn
trotzdem nur einmal. Die Zeilen bekommt das Projekt, dem das Board am Port
gehört, sonst das System-Projekt `Unknown`
(`dbgmon tail -p Unknown`). Wie ein Board einem Projekt zugeordnet wird,
steht in [[spec_rest_geraete]]; ein Flash über `dbgmon flash` bzw.
`dbgmon release` mit Projekt ordnet das Board dem flashenden Projekt zu —
gehört es einem anderen Projekt, lehnt der Daemon die Freigabe ab (Exit 5,
Flash-Schutz; Umhängen mit `--force-flash` nur nach Rückfrage beim Nutzer,
[[howto_esp32]]).

- **Port entfernen:** `dbgmon project set <projekt> --no-port` schließt den
  Port und lässt das Projekt im Zustand `no_port` stehen. Zeilen, Sitzungen
  und Baudrate bleiben. Die laufende Sitzung endet mit dem Grund
  `port_removed`. Hatte das Projekt keinen Port, passiert nichts. `--no-port`
  zusammen mit `--port` ist ein Parameterfehler (Exit 4). In der Web-UI
  setzt du im Dialog „Edit project“ die Checkbox „no port (remove port)“.

Ein Projekt ohne Port (`no_port`) kann weder `send`, `reset`, `acquire` noch
`release`; setze zuerst einen Port.

### Geräte und Verbindungen

Der Daemon hält je COM-Port eine **Verbindung** und erkennt das Board daran
über seine MAC; ein Projekt hat eine Liste solcher Geräte. `dbgmon status`
ohne Projektauswahl zeigt deshalb nach der Projekt-Tabelle eine zweite
Tabelle der Verbindungen (`PORT`, `STATE`, `MAC`, `PROJECT`). Ist die MAC noch
unbekannt, steht in `MAC` die Identität (`unknown`, `identifying`, `failed`),
und `PROJECT` ist `-`, solange nichts zugeordnet ist.

```sh
uv run dbgmon devices --all                      # alle Geräte (MAC, Label, Projekt, Port, Chip, zuletzt gesehen)
uv run dbgmon devices -p wetter                  # nur die Geräte eines Projekts
uv run dbgmon identify --port COM3               # MAC lesen (esptool); das Board startet neu, dauert bis etwa 20 s
uv run dbgmon assign -p wetter --port COM3       # Verbindung dem Projekt zuordnen
uv run dbgmon device set -p wetter 24:0a:c4:12:34:56 --label Wetter
uv run dbgmon device rm 24:0a:c4:12:34:56        # Gerät freigeben
```

- **Projekt `Unknown`:** Ein festes System-Projekt nimmt alle Zeilen auf, die
  sich keinem Projekt zuordnen lassen (keine Identität, unbekannte MAC). Es
  lässt sich weder löschen noch umbenennen. Mitlesen:
  `dbgmon tail -p Unknown`.
- **Zeilen aus `Unknown` herausholen:** Sobald die Verbindung einem Projekt
  zugeordnet wird, wandern ihre Zeilen (seit dem Verbindungsbeginn) dorthin —
  `dbgmon assign -p <projekt>` ordnet von Hand zu, `dbgmon identify` liest die
  MAC und ordnet zu, wenn sie einem Projekt gehört, `dbgmon device set` trägt
  eine unbekannte MAC beim Projekt ein, und ein Flash über `dbgmon flash`
  ordnet das Board dem flashenden Projekt zu. Ein Board, das einem anderen
  Projekt gehört, wechselt nur mit `--force` bzw. `--force-flash` — **nur
  nach Rückfrage beim Nutzer** (Exit 5 ohne das Flag).
- `identify`, `assign` und `device set` brauchen ein Projekt (`-p`, Projekt-Datei);
  `identify --port` und `device rm` kommen ohne aus, `devices` ohne Projekt
  listet alle Geräte.

### Web-UI: Popup, Geräteleiste und Unknown

Die Web-UI bietet dieselben Aktionen wie die Befehle oben ([[arch_ui]]):

- **Popup „Running ESP32 detected“:** Es öffnet sich, sobald ein Board an
  einem Port Ausgaben schickt, aber keinem Projekt zugeordnet ist (immer nur
  eines zur Zeit, mit dem Port im Text). Die Zeilen gehen bis dahin nach
  `Unknown`. Das Dropdown listet alle Projekte außer `Unknown`; trägt ein
  Projekt den Port ein, ist es vorgewählt. Escape schließt das Popup nicht —
  entscheide mit einem der Knöpfe:
  - **Select** ordnet die Verbindung dem gewählten Projekt zu (eine bekannte
    MAC trägt es dort ein) und lädt das Projekt; ohne Auswahl bleibt der Knopf
    gesperrt.
  - **Autodetect (ESP32 reset)** liest die MAC per `esptool` (bis etwa 20 s,
    mit Wartehinweis; das Board startet neu). Gehört sie einem Projekt, lädt
    die UI es. Ist die MAC unbekannt, zeigt das Popup sie samt Chip — dann
    wählst du das Projekt und drückst Select. Klappt es nicht („No ESP32 ID:
    …“), bleibt nur Select oder Abort. In beiden Fällen entfällt der
    Autodetect-Knopf.
  - **Abort** verwirft die Frage bis zum Umstecken; die Zeilen bleiben in
    `Unknown`.
- **Geräteleiste** unter der Steuerleiste: „Board“ zeigt, ob das Board am
  Port dem Projekt gehört (`own board`), einem anderen (`belongs to project
  X`), unbekannt ist oder das Projekt keinen Port hat (`none`). „Devices“
  listet die Geräte des Projekts; ✎ ändert das Label, ✕ gibt das Gerät nach
  Rückfrage frei. Die Portlisten nennen zu jedem Port Board (MAC) und Projekt.
- **Rückfrage beim Umhängen:** Gehört ein Board einem anderen Projekt (Select,
  Label ändern, Release), fragt die UI „Board <mac> belongs to project X —
  move it to project Y?“ und wiederholt die Aktion nur bei Ja mit `force`
  bzw. `force_flash`. Bei Nein bleibt alles, wie es ist.
- **Release und Acquire:** Release mit Projekt kann bis zu 45 s dauern (das
  Board wird erst identifiziert); Acquire nach der eigenen Freigabe holt genau
  den freigegebenen Port zurück.
- **Projekt `Unknown`:** Es steht als „⚙ Unknown (system)“ in der Liste, mit
  dem Zusatz „system“. Ändern, Löschen, Port, Baudrate, Apply, Release,
  Acquire, Reset und Senden sind gesperrt; Clear und Marker gehen. Beim Start
  zeigt die UI das erste Projekt außer `Unknown`. Ordnest du eine Verbindung zu,
  meldet die UI „N lines moved to project X“ und nimmt die Zeilen aus der
  Ansicht von `Unknown`.

### Projekt-ID und mehrere Rechner

Jedes Projekt hat eine `id` (UUID); der Daemon erzeugt sie beim Anlegen. Soll
dasselbe Firmware-Projekt auf mehreren PCs (je eigener Daemon) unter
derselben `id` laufen, gibst du sie vor oder stellst ein vorhandenes Projekt
darauf um:

```sh
uv run dbgmon project add wetter --id 6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33 --port COM5
uv run dbgmon project set wetter --id 6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33
```

- `project add --id …` ist idempotent: Gibt es die `id` schon, bleibt das
  Projekt unverändert (Hinweis „project already exists (id …) — unchanged“, Exit 0). Ist der Name
  schon an ein Projekt mit anderer `id` vergeben, endet `add` mit
  `name_taken` und nennt den passenden `project set`-Befehl.
- `project set … --id …` **schlüsselt um**: Projekt, Zeilen und Sitzungen
  wechseln auf die neue `id` und bleiben vollständig erhalten. Der Daemon
  öffnet den Port neu (neue Sitzung, eine Freigabe endet). Eine `id`, die ein
  anderes Projekt hat, ist ein Fehler (`id_taken`). Offene `tail -f` und
  Web-UI folgen der neuen `id`.
- Die `id` muss eine UUID in kanonischer Form sein (8-4-4-4-12 Hex-Ziffern).

Der bequeme Weg ist `dbgmon init` im Firmware-Repo: Es legt `.dbgmon.json`
mit der `id` an, die man einchecken kann. Das Vorgehen auf einem zweiten PC
(Projekt einrichten, gleichnamiges Projekt umschlüsseln) beschreibt
[[howto_esp32]].

In der Web-UI wählst du das Projekt im Dropdown links in der Steuerleiste; die
Knöpfe daneben legen Projekte an, ändern sie oder löschen sie (mit Rückfrage).
Der Dialog hat ein Feld „ID (optional, UUID)“: Beim Anlegen kannst du eine UUID vorgeben (leer:
der Daemon erzeugt eine; gibt es die `id` schon, bleibt das Projekt
unverändert); beim Ändern zeigt es die `id` nur an, der Knopf „Copy“ kopiert sie.
Die Wahl bleibt über ein Neuladen erhalten (`localStorage`) und steht im
Adressfeld als `#project=<name>`; ein Link mit diesem Hash öffnet das Projekt
direkt und hat Vorrang vor der gemerkten Wahl.

### Verlauf löschen (Clear)

Clear löscht **alle** Zeilen und Sitzungen eines Projekts endgültig; die
Sitzungsnummern beginnen danach wieder bei 1. Andere Projekte bleiben
unberührt.

```sh
uv run dbgmon clear -p wetterstation          # fragt nach ([y/N])
uv run dbgmon clear -p wetterstation --yes    # ohne Rückfrage, für Skripte
```

`project rm` und `clear` fragen nur an einem Terminal nach; ohne Terminal
brauchen sie `--yes`, sonst tun sie nichts (Exit 4). Die Rückfrage akzeptiert
nur `y` oder `yes`. In der Web-UI ist es der Knopf „Clear“ in der Steuerleiste (mit Rückfrage); auch andere offene Browser
und ein laufendes `dbgmon tail -f` bekommen es mit.

### Daten einer älteren Datenbank

Eine History-Datenbank aus der Zeit ohne Projekte migriert der Daemon beim
ersten Start selbst: Alles landet im Projekt `default`, mit dem bisherigen Port
und der Baudrate. Eine Sicherungskopie von `history.db` vor dem ersten
Start mit einer neuen Version ist trotzdem ratsam. Soll dieses Projekt die
`id` eines Firmware-Projekts bekommen, schlüssele es um (`dbgmon project set
default --id <uuid> --name <name>`, [[howto_esp32]]).

Dasselbe gilt für eine Datenbank aus der Zeit vor dem Sitzungsfeld
`end_reason` (Schema 2): Der Daemon hebt sie beim ersten Start automatisch auf
Schema 4 (das mit der Tabelle `devices` für Boards je Projekt). **Ein Daemon
einer älteren Version kann eine Schema-4-Datenbank
danach nicht mehr öffnen** und bricht mit „unknown schema version“ ab. Willst
du zur älteren Version zurück, brauchst du eine Sicherungskopie von
`history.db` aus der Zeit vor dem Wechsel.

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
  bzw. der Flash-Hook ([[howto_esp32]]).
- **Zeilen erscheinen nicht im erwarteten Projekt:** Das Board ist noch keinem
  Projekt zugeordnet — die Zeilen stehen im System-Projekt `Unknown`
  (`dbgmon tail -p Unknown`) und wandern ins Projekt, sobald das Board
  zugeordnet wird ([[spec_rest_geraete#Nachträgliche Zuordnung]]). Zuordnen
  von Hand: `dbgmon identify` bzw. `dbgmon assign` ([[#Geräte und Verbindungen]]).
- **Zustand `no_port`:** Das Projekt hat keinen Port (neu ohne Port angelegt
  oder `--no-port`); `send`, `reset`,
  `acquire` und `release` lehnen es ab. `dbgmon project set <name> --port
  COMx` setzt einen.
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
