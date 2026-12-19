---
type: arch
topic: system
status: aktuell
---

# Systemüberblick: Module, Datenfluss, Threading

Ist-Stand: wie debugMonitor als Ganzes gebaut ist. Ein Python-Paket `dbgmon`
(unter `src/`) liefert den Daemon mit REST-API und Web-UI sowie die
Kommandozeile `dbgmon`, die dieselbe API als Client nutzt. Verbindliche
Verträge stehen in [[spec]], das Warum in [[decisions]].

## Verzeichnisbaum

```
src/dbgmon/
  parser.py    Bytes -> Zeilen, Level, Boot-Erkennung
  link.py      serielle Verbindung (Worker-Thread)
  store.py     SQLite: Projekte, Zeilen, Sitzungen, Geräte
  identify.py  MAC eines ESP32 über esptool lesen (Subprozess)
  portwatch.py Port-Wächter: bekannte Board-Chips (USB-VIDs), Port-Scanner, Ignorier-Liste
  flash.py     Daemon-Flash: Auftrag prüfen, Runner (Kindprozess esptool), Fortschritt, FlashJob
  flashrun.py  Kindprozess des Daemon-Flashs (esptool-Logger -> JSON-Zeilen)
  flashjobs.py Registry der Flash-Jobs, ein Thread je Job
  errors.py    ProjectError: Fehler der Projekt- und Verbindungsverwaltung mit API-Code
  connection.py  Connection: eine Verbindung je Port (Link, Parser, Identität, Zuordnung, Routing, RAM-Puffer)
  monitor.py   Verlauf eines Projekts: schreibt Zeilen und Sitzungen, verteilt Ereignisse
  projects.py  ProjectManager: alle Projekte (je ein Monitor) und alle Verbindungen, Clear, Umschlüsseln, Ereignisverteilung
  projectfile.py  Projekt-id (UUID-Prüfung) und Projekt-Datei .dbgmon.json (nur Standardbibliothek)
  server.py    FastAPI-App: REST, WebSocket, Web-UI
  client.py    HTTP-Client der CLI (nur Standardbibliothek)
  apiinfo.py   Versionsvergleich, Doku- und Lib-Pfade, Handshake-Body (nur Standardbibliothek)
  libcore.py   Lib-Kern gegen CORE.sha256 prüfen, Manifest pflegen (nur Standardbibliothek)
  cli.py       Kommandozeile dbgmon
  web/         index.html, app.js, style.css (kein Build-Schritt)
tests/         pytest, ohne Hardware
  lib_host/    Host-Programm und Ersatz-Header für den Loopback-Test der Lib
lib/NexLogMonitor/  Referenz-Kopie der Firmware-Lib (Kern-Prüfsummen in CORE.sha256)
run.sh         Daemon vom Terminal gelöst starten (Git Bash)
kill.sh        Daemon beenden (Git Bash)
run.bat        Wrapper für run.ps1 (cmd, PowerShell, Doppelklick)
run.ps1        Daemon vom Terminal gelöst starten (Windows PowerShell 5.1)
kill.bat       Wrapper für kill.ps1
kill.ps1       Daemon beenden (Windows PowerShell 5.1)
```

## Module

| Modul | Aufgabe | Details |
|---|---|---|
| `parser.py` | zerlegt den Byte-Strom in Zeilen, erkennt Level, `device_ms` und Sitzungsbeginn | [[arch_protokoll]] |
| `link.py` | besitzt den COM-Port: Öffnen, Lesen, Wiederverbinden, Freigabe-Lease, Senden, Reset, Identifizieren (Port für `esptool` räumen), Zustand `flashing` (Daemon-Flash), Port-Präsenz | [[arch_verbindung]] |
| `store.py` | SQLite-History: Projekte (auch das System-Projekt `Unknown`), Zeilen, Sitzungen, Geräte (MAC je Projekt), Abfragen mit Filtern, Clear, Zeilen zwischen Projekten verschieben | [[arch_history]] |
| `identify.py` | liest MAC und Chip-Typ eines ESP32 über `python -m esptool read-mac` (Subprozess mit Zeitlimit); austauschbarer Leser für Tests; der `Link` ruft ihn, Server und CLI noch nicht | [[arch_verbindung#Board identifizieren]] |
| `portwatch.py` | Grundlagen des Port-Wächters ohne Bezug zu Link und Manager: `BOARD_VIDS` (USB-VIDs bekannter Board-Chips), `PortInfo`/`PortScanner` (Port-Liste mit USB-Kennung, `system_port_infos` über pyserial, austauschbar), `IgnoreList` (`DBGMON_IGNORE_PORTS`), `is_board_port`, `auto_ports_enabled` (`DBGMON_AUTO_PORTS`); den Thread führt der `ProjectManager` | [[arch_verbindung_geraete#Port-Wächter]] |
| `flash.py` | Daemon-Flash ohne Bezug zu Link und Server: Auftrag gegen feste Wertemengen prüfen (`parse_request`), `--after`-Modus nach USB-VID/PID, Runner `run_flash_process` (Kindprozess `esptool`, Gesamt-Timeout 600 s, Abbruch), `ProgressAggregator` (Gesamtprozent nach Dateigröße, gedrosselt), `FlashJob`; Runner austauschbar | [[arch_api_flash]] |
| `flashrun.py` | Einstieg des Kindprozesses `python -m dbgmon.flashrun`: baut das `esptool`-argv aus dem JSON-Auftrag und schreibt den Fortschritt über einen eigenen `esptool`-Logger als JSON-Zeilen | [[arch_api_flash#Kindprozess und Runner]] |
| `flashjobs.py` | `FlashJobs` (gehört dem `ProjectManager`): Registry der letzten 20 Jobs, Reservierung je Port, ein Thread je Job, Ablauf am Ende, Abbruch beim Daemon-Stopp | [[arch_api_flash#Jobs]] |
| `errors.py` | `ProjectError` mit API-Fehlercode und optionalen `details` | [[arch_api#Fehlerbehandlung]] |
| `connection.py` | `Connection` (eine je offenem Port: fest durch ein Projekt oder automatisch durch den Port-Wächter): besitzt den `Link` als `LinkListener` und den `LineParser`, hält Identität (`unknown`/`identifying`/`known`/`failed`) und Zuordnung zu einem Projekt, verteilt `device`- und `system`-Zeilen ans Routing-Ziel (zugeordnetes Projekt, sonst `Unknown`), puffert sie bis zur Zuordnung im RAM und verschiebt sie danach aus `Unknown` | [[arch_verbindung_geraete]] |
| `monitor.py` | `Monitor` (einer je Projekt, auch `Unknown`): der Verlauf des Projekts; schreibt `host`-Zeilen und Projektmeldungen, nimmt Sitzungen und die Zeilen seiner Verbindungen entgegen, baut das `Project`-Objekt und verteilt Ereignisse an Listener; kennt keinen Link | [[arch_protokoll#Sitzungen anlegen]], [[arch_verbindung_geraete#Aufbau]] |
| `projects.py` | `ProjectManager`: besitzt den gemeinsamen `Store`, je Projekt einen `Monitor` und je offenem Port eine `Connection`; führt den Port-Wächter-Thread (`dbgmon-portwatch`, nur mit übergebenem Scanner) und bestimmt den wirksamen Port je Projekt; legt Projekte an (auch mit vorgegebener `id`, idempotent über `ensure`), ändert und löscht sie, schlüsselt ein Projekt auf eine andere `id` um, prüft Namen und `id`s, führt Clear, Port-Freigabe, Daemon-Flash (`flash`, mit dem Flash-Schutz der Freigabe) und Zuordnung aus und verteilt die Ereignisse aller Monitore als `(project_id, kind, payload)` | [[arch_api_projekte]], [[arch_api_flash#Ablauf im Manager]] |
| `projectfile.py` | `canonical_uuid` (kanonische UUID prüfen, kleinschreiben), Suchen, Lesen und Schreiben der Projekt-Datei `.dbgmon.json`; kennt weder Daemon noch Netz | [[arch_api#CLI]] |
| `server.py` | FastAPI-App: REST, `wait`, WebSocket-Strom, statische Web-UI; Middleware `_VersionHeaders` und `_LocalOnly` (Zugriffsschutz) | [[arch_api#Server]], [[arch_api_flash#Zugriffsschutz]] |
| `client.py` | HTTP-Client der CLI | [[arch_api#Client]] |
| `apiinfo.py` | Versionsvergleich (`spec_changed`, `breaking`), Doku-Pfade `docs.*` einschließlich `lib` (Verzeichnis `lib/NexLogMonitor`, unabhängig von `docs/`) und `lib_spec`, Handshake-Body | [[arch_api#Versionierung]] |
| `libcore.py` | Kern der Firmware-Lib: parst `CORE.sha256` (sha256sum-Format), `check` vergleicht eine Lib-Kopie mit der Referenz (nur lesend, `CheckResult`), `--update` schreibt das Manifest neu; kennt weder Daemon noch Netz | [[spec_lib]] |
| `cli.py` | Kommandozeile `dbgmon`, ein Handler je Befehl; `serve` und `lib check` rufen keine REST-API | [[arch_api#CLI]] |
| `web/` | Web-UI im Browser | [[arch_ui]] |

### Abhängigkeitsrichtung

- `parser` importiert nichts aus dem Paket; `link` nur `identify` (Typen des
  Lesers) und nutzt sonst pyserial.
- `store` kennt nur die Level-Liste des Parsers.
- `identify` ist unabhängig vom Rest; es nutzt nur die Standardbibliothek
  und startet `esptool` (Abhängigkeit des Pakets, `uv sync` installiert es)
  als Subprozess.
- `errors` ist unabhängig vom Rest.
- `flash` baut nur auf `identify` (Fehlertexte) und der Standardbibliothek auf
  und startet `flashrun` als Kindprozess; `flashrun` importiert `esptool` erst
  zur Laufzeit. `flashjobs` baut auf `flash` und `connection` auf.
- `monitor` baut auf `store`, `errors`, `link` (Zustandskonstanten) und
  `connection` (eine Zeitkonstante) auf; den `ProjectManager` kennt es nur als
  Typ und fragt ihn zur Laufzeit nach Verbindungen.
- `connection` baut auf `link`, `parser`, `identify`, `store` und `errors` auf
  und fragt den `ProjectManager` (nur als Typ importiert) nach Monitoren,
  Projektverweisen und Baudrate.
- `portwatch` ist unabhängig vom Rest (Standardbibliothek, pyserial erst beim
  Lesen der Port-Liste).
- `projects` baut auf `connection`, `monitor`, `link`, `identify`, `flash`,
  `flashjobs`, `portwatch` und `store` auf; `server` nutzt `portwatch` für die
  USB-Kennung in `GET /api/ports`, `cli` für den Scanner und die Ignorier-Liste
  von `serve`.
- `server` baut auf `projects` auf (und nutzt `monitor`, `errors`,
  `LinkError`, `flash` für die Wertemengen und die Auftragsprüfung, die
  Level-Regeln des Parsers sowie `store`).
- `projectfile` ist unabhängig vom Rest (nur Standardbibliothek); `projects`
  nutzt es für die `id`-Prüfung, `cli` für die Projekt-Datei.
- `apiinfo` ist unabhängig vom Rest; `libcore` nutzt davon nur die Pfade der
  Referenz-Lib, `cli` beides (für `lib check` und den Handshake).
- `client` ist unabhängig vom Rest (nur Standardbibliothek). `cli` nutzt
  `client`, `projectfile` und für `esp-flash` die Wertemengen aus `flash`
  (bleibt schlank: `flash` braucht nur die Standardbibliothek); die Daemon-Module (`projects`, `server`,
  uvicorn) lädt es erst beim Befehl `serve` — und für die Namensprüfung beim
  Anlegen der Projekt-Datei in `init` —, ein reiner Client-Aufruf bleibt also
  schlank.

## Datenfluss

```
Board <-> pyserial <-> Link (Worker-Thread je Port)
                         | link_data(bytes), link_idle()
                         v
                    Connection (je Port) --> LineParser --> ParsedLine
                         |  Routing-Ziel: zugeordnetes Projekt, sonst Unknown
                         v
                      Monitor (je Projekt)
                         | add_line / start_session
                         v
                       Store (SQLite, gemeinsam)
                         | ("line", Line), ("status", Project), ("flash", FlashJob), ("cleared", {}), ("lines_moved", {...})
                         v  Listener des Monitors
                       ProjectManager --> (project_id, kind, payload)
                         v  Listener
                       Hub (server.py) --> wait, WebSocket (je Projekt)
                                             |
                                    Web-UI, dbgmon tail -f
```

- **Board nach History:** Der Link eines Ports liest Bytes und reicht sie an
  seine Verbindung; der Parser macht Zeilen daraus, die Verbindung gibt sie an
  den Monitor des Routing-Ziels — das Projekt, dem das Board gehört, sonst
  `Unknown` —, der sie im Store speichert (mit der Projekt-`id`) und jede neue
  Zeile und jede Status-Änderung an seine Listener meldet. Bis die Zuordnung
  feststeht, hält die Verbindung die Zeilen kurz im RAM.
- **Mehrere Projekte, mehrere Ports:** Jeder Port hat eigenen Link, Parser,
  Identität und Freigabe-Lease, jedes Projekt einen Monitor und seinen
  Sitzungszähler; mehrere Projekte dürfen denselben Port festlegen und teilen
  sich dann dessen Verbindung. Ein Port muss nicht festgelegt sein: Der
  Port-Wächter öffnet jeden Port eines bekannten Board-Chips selbst, und das
  Projekt, dem das Board zugeordnet ist, hat ihn als wirksamen Port. Nur der
  `Store` und der `ProjectManager` sind
  gemeinsam. Der `ProjectManager` hängt sich als Listener an jeden Monitor und
  reicht dessen Ereignisse mit der Projekt-`id` weiter.
- **API-Anfragen:** HTTP-Endpunkte lösen die Projektangabe (`project`) in den
  Monitor des Projekts auf, lesen aus dem Store (`lines`, `sessions`, immer
  mit Projekt-Filter) oder rufen Operationen des Monitors auf (`send`,
  `mark`, `reset`); `send` und `reset` gehen über die Verbindung des Ports als
  Kommandos an den Link-Thread. `release`, `acquire` und `clear` führt der
  `ProjectManager` aus, ebenso Projekte anlegen, ändern und löschen.
- **Live-Abnehmer:** Der Server ist Listener des `ProjectManager`. Das
  Ereignis weckt die Wartenden (`wait`, WebSocket) **dieses** Projekts; die
  lesen die neuen Zeilen dann selbst aus dem Store
  ([[arch_api#Hub und Wartende]]).
- **CLI:** `cli.py` spricht über `client.py` HTTP mit dem Daemon, `tail -f`
  zusätzlich WebSocket. Die CLI greift nie selbst auf den Port zu.

## Threading

| Thread | Aufgabe |
|---|---|
| Link-Worker `dbgmon-link` (einer je Port) | einziger Besitzer des Serial-Objekts seines Ports; liest, führt Kommandos aus; ruft die `Connection` als Listener auf, schreibt also Zeilen in den Store |
| asyncio-Event-Loop (uvicorn) | `async`-Endpunkte (`wait`, WebSocket), der `Hub` |
| Threadpool | synchrone Endpunkte (`def`) und Store-Lesezugriffe der `async`-Endpunkte |
| Flash-Job `dbgmon-flash-<id>` (einer je laufendem Daemon-Flash) | steuert den Kindprozess `esptool`, bündelt den Fortschritt, schreibt die Ende-Zeile und öffnet den Port wieder (`Link.flash_end`); hält keine Manager-Sperre |

- Operationen anderer Threads am Port laufen als Kommando über eine Queue
  an den Link-Worker des Ports ([[arch_verbindung#Worker-Thread und Kommandos]]).
- Die `Connection` serialisiert Routing, Parser, RAM-Puffer und Zuordnung mit
  einer Sperre; der `Monitor` seine Sitzungswechsel und Zeilen, damit eine
  Sitzung nie zwischen auslösender Zeile und ihrem Beginn aufgeteilt wird. Der
  `ProjectManager` serialisiert Änderungen an der Projektmenge mit einer
  eigenen Sperre; der `Store` schreibt unter eigener Sperre
  ([[arch_history#Verbindungen]]). Reihenfolge der Sperren: Manager →
  Verbindungen → Monitor → Store; die Tabellen der Monitore und Verbindungen
  sind copy-on-write, damit Link-Threads sie ohne Manager-Sperre lesen können
  ([[arch_verbindung_geraete#Der ProjectManager und die Verbindungen]]).
- Ereignisse gelangen aus den Link-Threads (bzw. den API-Threads) über
  `loop.call_soon_threadsafe` in die Event-Loop.

## Lebenszyklus des Daemons

1. `dbgmon serve` öffnet den Store (Migration einer älteren Datenbank
   inklusive, [[arch_history#Schema-Version und Migration]]), baut den
   `ProjectManager` — er legt je gespeichertem Projekt (auch `Unknown`) einen
   `Monitor` an —
   und richtet die Projekte nach den Argumenten ein: `--project` legt das
   Projekt bei Bedarf an und setzt `--port`/`--baud`; ohne Projekt in der DB
   entsteht `default`. Danach baut `serve` die App.
2. uvicorn startet auf `127.0.0.1`. Im Lifespan der App wird der Hub an
   die Event-Loop gebunden, der Server als Listener des `ProjectManager`
   registriert und der `ProjectManager` gestartet: je Projekt (ohne
   `Unknown`) eine `system`-Zeile „Daemon started, …“, dann je eingetragenem
   Port eine Verbindung mit ihrem Link-Thread. Projekte, die später entstehen,
   starten sofort („Project created, …“); ein neuer Port bekommt seine
   Verbindung, ein Port ohne Projekt verliert sie.
3. Beim Beenden entfernt der Lifespan den Listener und stoppt den
   `ProjectManager`: Zuerst bricht er laufende Daemon-Flashs ab (der
   Kindprozess `esptool` endet, der Port wird nicht wieder geöffnet), dann
   schließt jeder Link-Worker seinen Port, eine
   angefangene Zeile wird als Teilzeile abgeschlossen und ein offener
   RAM-Puffer geschrieben. Das Beenden löst
   Strg+C oder `POST /api/shutdown` aus; letzteres schreibt je Projekt eine
   `system`-Zeile und fährt geordnet herunter, mit Notbremse nach 15 s
   ([[arch_api#Beenden]]). Danach schließt `serve` den Store.

Betrieb (Start, Stopp, Logs, Umgebungsvariablen): [[howto_betrieb]].

## Betriebsskripte

Start und Stopp gibt es als zwei gleichwertige Skript-Paare: `run.sh`/`kill.sh`
für Git Bash und `run.bat`/`kill.bat` für cmd, PowerShell und Doppelklick.
Beide lesen dieselben Umgebungsvariablen, schreiben dieselben Logdateien
(`data/server.log`, `data/server.err.log`; bei anderem HTTP-Port
`data/server-<port>.*`) und melden dieselben (englischen) Texte und
Exit-Codes.

- **Wrapper und Logik:** Die `.bat`-Dateien sind dünne Wrapper
  (`powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*`);
  die Logik steht in `run.ps1`/`kill.ps1` (Windows PowerShell 5.1, UTF-8 mit
  BOM, CRLF-Zeilenenden über `.gitattributes`). Sie laufen aus jedem
  Arbeitsverzeichnis und setzen es selbst auf die Projektwurzel. HTTP geht
  über `HttpWebRequest` mit UTF-8, damit Projektnamen mit Umlauten ankommen.
- **Daemon gelöst starten:** Der Daemon bekommt eine eigene, versteckte
  Konsole (`Start-Process` mit Umleitung nach `data/…`). Weil `Start-Process`
  mit Umleitung alle vererbbaren Handles weiterreicht — auch die
  Standard-Handles des Skripts —, startet bei beiden Paaren eine
  Zwischen-PowerShell ohne Handle-Vererbung den Daemon und gibt die PID über
  eine Datei (`data/.start-<port>.pid`) zurück. Sonst hielte der Daemon eine
  umgeleitete Ausgabe offen, und `$(./run.bat)` kehrte nie zurück.
- **Umgebung bereinigen:** Umgebungsvariablen, die sich nur in der
  Schreibweise unterscheiden (Git Bash liefert z. B. `LANG` und `lang`),
  bringen `Start-Process` mit Umleitung in Windows PowerShell 5.1 zum Absturz.
  Vor dem Start bleibt je Gruppe eine Variable — die großgeschriebene, sonst
  die alphabetisch erste (`run.sh` übergibt dazu `env -u NAME` an
  PowerShell, `run.ps1` bereinigt die eigene Umgebung). `kill.*` ist nicht
  betroffen.
- **Quoting:** `Start-Process` fügt die Argumente in 5.1 nur mit Leerzeichen
  zusammen. Die Skripte quoten jedes Argument nach den Regeln der
  C-Laufzeit (`win_arg` bzw. `ConvertTo-WinArg`), damit ein Projektname mit
  Leerzeichen (`DBGMON_PROJECT`) ein Argument bleibt.
- **Doppelklick:** `run.ps1`/`kill.ps1` erkennen den Start aus dem Explorer
  an der Prozesskette (ohne Argumente, Elternprozess `cmd.exe`, dessen
  Elternprozess `explorer.exe`) und warten dann am Ende auf einen Tastendruck.
- **Pfade und Ausgabe:** Ein relativer `DBGMON_DB` gilt bei `run.ps1`
  relativ zur Projektwurzel (Windows-Pfade, kein `cygpath`); den Browser
  öffnet `Start-Process`; die Ausgabe ist UTF-8.
- **`kill.*`:** Beide ermitteln den lauschenden Prozess über `netstat`, gehen
  die Kette `python` → `dbgmon.exe` → `uv.exe` hoch und beenden sie mit
  `taskkill /T /F`; ein fremdes Programm auf dem Port bleibt unberührt.

## Konfiguration

| Größe | Wirkung |
|---|---|
| `--project`, `--port`, `--baud` | Projekt (wird angelegt, falls es fehlt) und dessen Port und Baudrate; gespeichert im Projekt der DB. Ohne `--project` gelten `--port`/`--baud` für das einzige bzw. neu angelegte Projekt `default` |
| `--http-port` | HTTP-Port auf `127.0.0.1` (Standard 3333) |
| `--db`, `DBGMON_DB` | Pfad der History-Datenbank ([[arch_history#Datenbankpfad]]) |
| `DBGMON_URL` | Adresse des Daemons für Client und Flash-Hook; `off` schaltet den Client ab |
| `DBGMON_PROJECT` | Projekt für die projektbezogenen CLI-Befehle (Vorgabe von `-p`; fehlen beide, gilt die `id` der Projekt-Datei `.dbgmon.json`); `run.sh`/`run.bat` nutzen es als Projekt für COM-Port und Baudrate (Standard `default`) |
| `DBGMON_HTTP_PORT`, `DBGMON_NO_BROWSER` | nur für `run.sh`/`kill.sh` bzw. `run.bat`/`kill.bat` |

## Tests

Die Tests unter `tests/` laufen ohne Hardware: Die Serial-Fabrik des Links
ist injizierbar (`FakeSerial` in `tests/conftest.py`), daneben dient
pyserials `loop://` als virtueller Port; Uhren (Parser, Link) sind
injizierbar, damit Zeitverhalten ohne `sleep` prüfbar ist. Aufruf: siehe
`CLAUDE.md`.

**Lib-Tests:** `tests/test_libcore.py` prüft `libcore` (das Manifest der
Referenz stimmt, Format, kein CRLF in den Referenz-Dateien, `--update`,
`check`, CLI); `tests/test_handshake.py` den Handshake einschließlich `docs.lib`.
Der **Loopback-Test** (`tests/test_lib_loopback.py`, Host-Programm und
Ersatz-Header in `tests/lib_host/`) baut die unveränderten Dateien
`Log.cpp`, `LogOutInterface.cpp` und `LogOut_ESP32.cpp` aus
`lib/NexLogMonitor/` mit g++ (`-D__ESP32__ -D__LOG_LEVEL_DEBUG`) gegen die
Stubs für Arduino-, ESP-IDF- und SoftwareSerial-Header — einmal pro Testlauf
in ein temporäres Verzeichnis. Das Host-Programm (`main.cpp`) schreibt eine
feste Zeilenfolge; geprüft wird in drei Stufen: Roh-Bytes, `LineParser`
(am Stück und Byte für Byte) und die ganze Kette über `loop://` in einen
echten `ProjectManager` mit Abfrage über die REST-API. Die erwarteten Zeilen
stehen in `EXPECTED` und werden zusammen mit `main.cpp` geändert.
Compiler-Suche: `DBGMON_CXX` (Pfad oder Programmname; gesetzt, aber ungültig
lässt den Test fehlschlagen), dann `g++` im `PATH`, dann msys2 ucrt64
(`C:\msys64\ucrt64\bin`, `G:\programmierung\msys2\ucrt64\bin`); das
Compiler-Verzeichnis steht im Subprozess vorn im `PATH`. Ohne Compiler wird
der Test übersprungen.

## Grenzen

- Mehrere COM-Ports laufen parallel, je Port eine Verbindung mit einem Board;
  mehrere Projekte dürfen denselben Port festlegen. Automatisch öffnet der Daemon
  nur Ports bekannter Board-Chips, keine Bluetooth- oder virtuellen Ports. Kein
  LAN/Telnet.
- API und UI nur auf `127.0.0.1`, ohne Authentifizierung; beantwortet werden
  nur Anfragen mit lokalem `Host` (und `Origin`), sonst 403
  ([[arch_api_flash#Zugriffsschutz]]).
- Die History wächst unbegrenzt ([[plan_mvp#Offene Entscheidungen]]).
