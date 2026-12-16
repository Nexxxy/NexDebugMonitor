---
type: arch
topic: api
status: aktuell
teil_von: arch_api
---

# Flashen über den Daemon

Teil von [[arch_api]]. Ist-Stand: wie der Daemon ESP-Boards selbst flasht
(`esptool` als Kindprozess) und den Fortschritt meldet. Der Vertrag steht in
[[spec_rest_flash]], die Link-Seite (Zustand `flashing`, Wiederöffnen, Reset) in
[[arch_verbindung#Flashen durch den Daemon]], die Anzeige in
[[arch_ui#Flash-Fortschritt]]. Der Weg über `release`/`acquire` und den
Flash-Hook bleibt unberührt ([[spec_rest_port]]).

## Module

| Modul | Aufgabe |
|---|---|
| `flash.py` | `parse_request` (Auftrag prüfen), `after_mode`, `ProgressAggregator`, `FlashJob`, Runner `run_flash_process` |
| `flashrun.py` | Einstieg des Kindprozesses `python -m dbgmon.flashrun`: baut aus dem Auftrag das `esptool`-argv und meldet Ereignisse als JSON-Zeilen |
| `flashjobs.py` | `FlashJobs`: Registry der Jobs, Reservierung je Port, ein Thread je Job, Ablauf am Ende, Daemon-Stopp |
| `projects.py` | `ProjectManager.flash` und die Wächter ([[#Ablauf im Manager]]) |

`flash.py` kennt weder Link noch Server; `flashjobs.py` baut auf `flash` und
`connection` auf und ruft den Manager nur über wenige Methoden (`publish`,
`connection_baud`, `sync_baud`, `connection_changed`) zurück.

### Prüfung des Auftrags (`parse_request`)

Der Server reicht den rohen Body durch; `parse_request` prüft ihn gegen feste
Wertemengen (Baudraten, `flash_mode`, `flash_freq`, `flash_size`; Chips zur
Laufzeit aus `esptool.targets.CHIP_LIST`, ohne Beachtung der Schreibweise) und
liefert einen `FlashRequest` mit `FlashImage`s (Offset, Pfad, Größe). Die
Meldungen nennen Feld bzw. Eintrag (`images[1].file: …`). Ohne `esptool` kommt
`esptool_missing` **vor** allen Parameterfehlern. Geprüft werden Typen, Offset
(Ganzzahl, `0x…` oder Dezimalstring, `0 … 0xFFFFFFFF`), Datei (absolut, Endung
`.bin`, regulär, nicht leer, kein Intel-HEX) und Überlappung der Bereiche, auf
4-KiB-Sektoren gerundet. Rohe `esptool`-Argumente kennt die Prüfung nicht; das
argv baut allein `flashrun.build_argv`
(`--chip --port --baud --before default-reset --after <modus> write-flash -z
[--erase-all] --flash-mode --flash-freq --flash-size <Offset> <Datei> …`).

### Kindprozess und Runner

`run_flash_process` (der Standard-`FlashRunner`, wie `identify.MacReader`
austauschbar, damit Tests ohne `esptool` laufen) startet `flashrun` ohne Shell,
unter Windows ohne Konsolenfenster, schickt den Auftrag als JSON über stdin
und liest JSON-Zeilen von stdout.

- **Umgebung:** alle `ESPTOOL_*`-Variablen entfernt, `NO_COLOR`,
  `PYTHONIOENCODING`, `PYTHONUNBUFFERED` gesetzt; Arbeitsverzeichnis ein leeres
  Temp-Verzeichnis (`esptool` liest sonst `esptool.cfg`, `setup.cfg`,
  `tox.ini`).
- **Logger statt Textparsing:** `flashrun` setzt einen eigenen
  `TemplateLogger` (`JsonLineLogger`) in `esptool` und ruft `esptool.main`
  im eigenen Prozess; `sys.stdout` zeigt dort auf stderr, damit nichts das
  Protokoll stört. Ereignisse: `msg` (`info`, `note`, `warning`, `error`),
  `progress` (`file`, `cur`, `total`; je Datei ein Balken, die nächste Datei
  beginnt beim ersten Aufruf nach `cur == total`) und genau ein `done`
  (`rc`, `error`).
- **Abbruch und Timeout:** Der Runner prüft ein `cancel`-Ereignis alle 100 ms
  und die Gesamtfrist (600 s); bei beidem beendet er den Prozess. Meldet das
  Kind einen Fehler, formt `_failure_message` daraus einen lesbaren Text (wie
  bei `identify`).
- **`ProgressAggregator`:** rechnet die Fortschritte je Datei gewichtet nach
  unkomprimierter Dateigröße zu `percent` zusammen; der Wert läuft nie
  rückwärts, bleibt bis zum erfolgreichen `done` unter 100, die Phasen sind
  `preparing`, `writing`, `verifying` (nach dem letzten Block der letzten
  Datei) und `finished`. Veröffentlicht wird höchstens alle 200 ms bei
  Änderung von `percent`, Phasen- und Dateiwechsel sofort.
- **`--after`-Modus:** `after_mode(port)` entscheidet nach USB-VID/PID
  ([[arch_verbindung#Flashen durch den Daemon]]).

## Jobs

- **Registry:** die letzten 20 Jobs nur im Speicher (die ältesten beendeten
  fallen zuerst weg); je Port (ohne Beachtung der Schreibweise) höchstens ein
  Lauf. `reserve` belegt den Port vor dem Start (sonst `flash_running`), die
  Reservierung endet erst, wenn der Link nach dem Flash wieder geöffnet ist.
- **Thread je Job:** `start` trägt den Job ein, schickt die erste
  `flash`-Nachricht und startet den Thread `dbgmon-flash-<id>`. Der Thread ruft
  den Runner; jeder gebündelte Stand geht gedrosselt als `("flash", FlashJob)`
  an das Projekt, in dessen Verlauf die Flash-Zeilen stehen (ohne Verbindung:
  `Unknown`). Er hält keine Manager-Sperre.
- **Ende (Reihenfolge):** Job auf `done`/`failed` setzen, `system`-Zeile
  („Flash finished in <s> s“ bzw. „Flash failed: … (exit code <rc>)“),
  letzte `flash`-Nachricht, dann `Link.flash_end` (Port öffnen, Reset) — auch
  nach einem Fehler und nach einer Ausnahme im Thread —, danach Reservierung
  freigeben, `sync_baud` und ein Statusereignis. Der Link bleibt nie in
  `flashing`. `flash_end` öffnet ohne neue Sitzung: „State connected …“ und die
  Reset-Zeile stehen in der Sitzung der Flash-Zeilen, die nächste beginnt mit
  dem Boot der neuen Firmware ([[arch_verbindung#Flashen durch den Daemon]]).
- **Daemon-Stopp** (`stop`, von `ProjectManager.stop`): setzt den Merker
  „shutting down“ (neue Flashs scheitern mit `port_not_connected`), löst bei
  allen laufenden Jobs `cancel` aus und wartet höchstens 5 s auf die Threads.
  Der Job endet `failed` mit „daemon shutting down“; der Link wird **nicht**
  wieder geöffnet (der Manager stoppt ihn danach, das Board bleibt im
  Download-Modus). Einen Abbruch über die API gibt es nicht.

## Ablauf im Manager

`ProjectManager.flash(project, body)`:

1. `parse_request` (Fehler → `ProjectError`), dann unter `_lock` Projekt und
   Port auflösen (Reihenfolge: Body vor Projekt).
2. `_check_flash_start` (unter `_lock`): `flash_running`, `port_released` und
   — nur beim Eintritt — `port_not_connected` in `identifying`.
3. **Ohne Verbindung am Port:** `_start_flash` ohne Link und ohne Zeilen.
   **Mit Projekt (nicht `Unknown`):** die gemeinsamen Runden des Flash-Schutzes
   `_flash_protected_rounds` ([[arch_verbindung_geraete#Zuordnung]]) — ohne
   Sperre identifizieren (`prepare_flash`), dann unter den Sperren
   `Connection.begin_flash` statt der Freigabe. **Nur mit `port` bzw. mit
   `Unknown`:** ohne Schutz `Link.flash_begin`; Besitzer des Jobs ist das
   zugeordnete, sonst das älteste Projekt am Port.
4. `_start_flash`: `FlashJob` anlegen, Port reservieren, Link nach `flashing`
   (scheitert das, wird die Reservierung zurückgenommen), Start-Zeile
   (`Connection.flash_line`, ihre `id` wird `start_line_id`), `FlashJobs.start`,
   Statusereignis (für `Project.flash`). Die Antwort ist der Job im Stand
   `preparing`.

Wächter und Folgen:

- **`port_flashing`:** `_refuse_flashing` prüft in `release`, `acquire`,
  `identify`, `assign`, `update` (Port/Baud, auch den Zielport), `delete` und in
  den Link-Kommandos; `is_flashing` gilt, solange ein Job den Port reserviert hat
  oder die Verbindung `flashing` ist. Anlegen eines Projekts auf einem
  geflashten Port ist erlaubt.
- **`sync_baud`:** ändert die Baudrate während `flashing` nichts; es gilt die
  Baudrate, mit der `flash_end` öffnet.
- **`Project.flash`:** `Monitor.status()` fragt den Manager (`flash_status`)
  nur im Zustand `flashing`. `GET /api/flash?project=` liest über
  `FlashJobs.for_project`: ein laufender Job zählt, wenn er dem Projekt gehört
  oder an dessen Port läuft; ein abgeschlossener nur, wenn `job.project` das
  Projekt ist.

## Server

- **Endpunkte:** `POST /api/flash` nimmt den Body roh (JSON-Fehler → 400) und
  ruft den Manager im Threadpool, weil der Flash-Schutz identifizieren kann;
  `GET /api/flash` und `GET /api/flash/{job}` lesen die Registry. Die
  Fehlercodes `port_flashing` und `flash_running` (409) und `esptool_missing`
  (503) stehen in der Statustabelle des Servers.
- **WebSocket-Typ `flash`:** Der Hub verteilt `("flash", FlashJob)` wie
  `status` als Nicht-Zeilen-Ereignis mit Grenze und sendet
  `{"type": "flash", "flash": …}` ([[arch_api#Hub und Wartende]]). Die
  Drosselung geschieht vor dem Hub (200 ms im Aggregator); in der
  Warteschlange eines langsamen Subscribers fällt über 100 Einträge das
  älteste `flash`-Ereignis weg (wie bei `status`) — es gehen nur ältere Stände
  verloren, jeder `flash`-Stand trägt den ganzen Job.

## Zugriffsschutz

Die Middleware `_LocalOnly` (reines ASGI, in `server.py`) prüft bei jeder
HTTP- und WebSocket-Anfrage `Host` (genau einmal) und ein vorhandenes `Origin`
gegen `127.0.0.1`, `localhost` und `[::1]`; sonst 403 `forbidden` bzw. beim
WebSocket Schließen vor dem `accept` (uvicorn antwortet mit 403 ohne Body).
Die Reihenfolge außen nach innen ist `_VersionHeaders` → `_LocalOnly` → App
(beides in `_App.build_middleware_stack`), damit auch die 403-Antwort den
Header `X-Dbgmon-Version` trägt. Die Regeln im Einzelnen stehen in
[[spec_rest#Allgemeines]].

## CLI esp-flash

`cmd_esp_flash` ([[spec_cli_geraete#Flashen über den Daemon (esp-flash)]]) ist
ein dünner Client: `POST /api/flash` mit dem Lese-Timeout von `release` (45 s),
dann alle 500 ms `GET /api/flash/{job}` über `urllib` (kein WebSocket). Die
Klasse `FlashProgress` schreibt den Fortschritt auf stderr — am Terminal eine
mit `\r` überschriebene Zeile mit Balken, sonst eine Zeile je 10 % und je
Phasenwechsel. Fällt der Daemon beim Mitlesen weg, versucht `_poll_flash_job`
es 3 s lang erneut, dann Exit 3. Strg+C wird beim Start und beim Mitlesen
abgefangen (Exit 130). Die Parameter der Optionen prüft `argparse` mit den
Listen aus `flash.py`; `--chip` prüft nur der Daemon.
