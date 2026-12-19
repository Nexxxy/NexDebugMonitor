---
type: howto
topic: api
status: aktuell
---

# Mitlesen, Warten und Flashen aus einem Firmware-Projekt

Entwurf (Task M8 in [[plan_mvp]]): so nutzt ein Modell oder Skript im
ESP32-Projekt den laufenden debugMonitor. Imperativ, ausführbar — die
Verträge stehen in [[spec_rest]] und [[spec_cli]], den Daemon startest du
nach [[howto_betrieb]]; Gesamtübersicht: [[howto_api]].

## Voraussetzungen

- Der Daemon läuft auf `http://127.0.0.1:3333` (andere Adresse:
  Umgebungsvariable `DBGMON_URL`).
- Für die CLI aus dem Firmware-Projekt: `uv` im `PATH`. Aufruf von dort:

  ```sh
  uv run --project D:\projekte\arduino\debugMonitor dbgmon <befehl>
  ```

  Im Folgenden steht `dbgmon` für diesen Aufruf. Er behält das Verzeichnis
  des Firmware-Projekts — dort wird die Projekt-Datei `.dbgmon.json` gefunden
  (s. u.). Alternativ reicht `curl.exe`; die Beispiele zeigen beides.
- Der Daemon verwaltet **Projekte** (je ein Board an einem COM-Port). Jeder
  projektbezogene Befehl braucht eines. Die CLI nimmt das erste, das etwas
  liefert:
  1. `-p NAME` (vor oder nach dem Befehl),
  2. die Umgebungsvariable `DBGMON_PROJECT`,
  3. die `id` aus der Projekt-Datei `.dbgmon.json` (gesucht ab dem aktuellen
     Verzeichnis aufwärts).

  Im eingerichteten Firmware-Repo ([[howto_esp32_einrichtung#1. Projekt einrichten]]) brauchst du
  daher weder `-p` noch `DBGMON_PROJECT`. Bei `curl.exe` gibt es nur den
  Query-Parameter `project=NAME` (oder `project=<id>`). Die Beispiele unten
  setzen ein eingerichtetes Repo voraus; `dbgmon projects` listet die
  vorhandenen Projekte.

## 1. Einrichten: Projekt, zweiter PC, Board-Wechsel

Die einmalige Einrichtung steht in [[howto_esp32_einrichtung]]:

- **Projekt einrichten:** im Firmware-Repo bei laufendem Daemon
  `dbgmon init` (der Port ist optional: der Daemon findet das Board an jedem
  Port, `--port COMx` legt einen fest); `.dbgmon.json` (Projekt-`id` und Name)
  wird eingecheckt ([[howto_esp32_einrichtung#1. Projekt einrichten]]).
- **Zweiter PC:** Repo klonen, Daemon starten, `dbgmon init`;
  bei `name_taken` das vorhandene Projekt per `project set --id` umschlüsseln
  ([[howto_esp32_einrichtung#2. Zweiter PC]]).
- **Board war vorher ein anderes Projekt:** neues Projekt anlegen, der Port
  darf geteilt sein; das Board am Port entscheidet, wohin die Zeilen gehen
  ([[howto_esp32_einrichtung#3. Board war vorher ein anderes Projekt]]).

## 2. Prüfen, ob der Monitor läuft

```sh
curl.exe -s --max-time 2 "http://127.0.0.1:3333/api/handshake?version=0.4.0&project=<id aus .dbgmon.json>"   # oder: dbgmon handshake --known 0.4.0
dbgmon status                                    # Projekt aus .dbgmon.json; ohne Datei: Tabelle aller Projekte und Verbindungen
```

Kommt keine Antwort, arbeite ohne Monitor weiter (nicht selbst starten, der
Nutzer startet ihn). `spec_changed: true`: Spec durchsehen und Lib-Kopie
prüfen ([[howto_api]], [[spec_lib]]), bevor du weiterarbeitest. `dbgmon status` listet in `projects` alle
Projekte; `state` und `port` zeigen je Projekt, ob das Board verbunden ist;
`state` ist `connected`, `standby`, `connecting`, `released` oder `no_port`
(`standby`: Port offen, aber das Board ist einem anderen Projekt zugeordnet
bzw. keinem, während mehrere Projekte den Port festlegen — `send`/`reset` sind
dann gesperrt). `port` ist der **wirksame** Port: der feste, sonst der, an dem
das zugeordnete Board gerade steckt (er wechselt mit der USB-Buchse);
`port_pinned` sagt, ob er fest ist, ohne Board und ohne festen Port ist der
Zustand `no_port`.

Mit `project=<id>` (CLI: Projektauswahl wie sonst) liefert der Handshake in
`project` zusätzlich, ob **dein** Board steckt — auswerten vor dem Flashen:

- `project.board: "own"` — dein Board steckt am Port; einfach weiterarbeiten.
- `"other"` — am Port steckt das Board eines anderen Projekts
  (`project.board_owner`): **nicht flashen**, dem Nutzer melden.
- `"unknown"` — das Board ist noch niemandem zugeordnet: dem Nutzer melden,
  `dbgmon identify` und `dbgmon assign` bzw. `dbgmon device set`
  ([[#7. Boards und Geräte]]). Ein Flash über `dbgmon flash` ordnet es dem
  flashenden Projekt zu.
- `null` — das Projekt hat keinen Port (kein fester Port und kein Board
  verbunden).

`dbgmon handshake` und `dbgmon status` zeigen dasselbe als Zeile `board:`
([[spec_cli]]).

## 3. Mitlesen

```sh
dbgmon tail -n 50                                # die letzten 50 Zeilen
dbgmon lines --session current --level warn      # Warnungen und Fehler der laufenden Sitzung
dbgmon lines --grep "MQTT" --last 100
dbgmon -p wetter tail -n 50                      # anderes Projekt als das der Datei
curl.exe -s "http://127.0.0.1:3333/api/lines?project=wetter&session=current&level=warn&last=50"
```

Mit `--json` (vor oder nach dem Befehl) liefert die CLI JSON, eine Zeile je
Datensatz. `dbgmon tail -f` liest live weiter und endet mit Strg+C.

## 4. Eine Stelle markieren und ab dort lesen

Schreibe einen Marker, bevor du etwas auslöst; seine `id` ist der Startpunkt
für spätere Abfragen:

```sh
dbgmon --json mark "Test WLAN startet"           # Antwort enthält "line": {"id": 4711, ...}
dbgmon lines --after 4711
```

## 5. Auf eine Ausgabe warten

```sh
dbgmon wait "WiFi connected" --timeout 20 --fail-on-error
dbgmon wait "boot done" --fail "Guru Meditation|abort\(\)" --timeout 30
```

Der Exit-Code sagt das Ergebnis: `0` Treffer, `1` Timeout, `2` Fehlschlag
(`--fail` oder `--fail-on-error`), `3` Daemon nicht erreichbar. Ohne
`--after` zählen nur Zeilen ab dem Aufruf; setze `--after <id>` (z. B. den
Marker), um Zeilen davor mitzuprüfen.

Mit `curl.exe` steht das Ergebnis im Body (`result`: `match`, `fail`,
`timeout`):

```sh
curl.exe -s -G http://127.0.0.1:3333/api/wait -d project=wetter --data-urlencode "pattern=WiFi connected" -d timeout=20 -d fail_on_error=true
```

Wird das Projekt während des Wartens gelöscht oder umgeschlüsselt, endet
`wait` mit `timeout`.

## 6. Flashen

Zwei Wege: Der Daemon flasht ESP-Boards **selbst** (`dbgmon esp-flash`), oder du
flasht mit einem **eigenen Werkzeug** und lässt dir den Port nur freigeben
(`dbgmon flash`, [[#Eigenes Flash-Werkzeug]]). Der zweite Weg bleibt für andere
Boards, eigene Skripte und den Fall, dass der Daemon-Flash nicht geht.

### Der Daemon flasht (esp-flash)

```sh
dbgmon esp-flash --chip esp32 --baud 460800 \
  0x1000 build/bootloader.bin 0x8000 build/partitions.bin \
  0xe000 boot_app0.bin 0x10000 build/firmware.bin
```

- Du gibst nur **Parameter** (Chip, Baudrate, `--flash-mode`, `--flash-freq`,
  `--flash-size`, `--erase-all`) und Paare `OFFSET FILE` (`.bin`, Pfade dürfen
  relativ sein) an; `esptool` startet der Daemon. Port und Projekt wie bei
  `dbgmon flash` (`--port`, `-p`, `DBGMON_PROJECT`, `.dbgmon.json`); der
  **Flash-Schutz** und `device_owned` (Exit 5) gelten genauso, `--force-flash`
  nur nach Rückfrage beim Nutzer.
- Der Fortschritt steht in der Konsole (überschriebene Zeile mit Balken) und in
  der Web-UI als Balken in der Zeile „Flash started …“. Das Ergebnis meldet
  der Exit-Code (0 Erfolg, 4 Flash fehlgeschlagen, 3 Daemon nicht erreichbar,
  130 Strg+C — die CLI hört dann nur auf zu lesen, der Flash läuft weiter).
- Danach öffnet der Daemon den Port, startet das Board per RTS neu und hält die
  komplette Startausgabe fest. Im Zustand `flashing` sind Senden, Reset und
  Port-Änderungen gesperrt.
- Dasselbe per REST: `POST /api/flash?project=<id>` mit `images` und den
  Parametern ([[spec_rest_flash]]); Zustand über `GET /api/flash/{job}`.
- Der Daemon muss laufen; ohne ihn flasht `esp-flash` nicht (kein lokaler
  Rückfall) — dann der Weg unten oder `esptool` direkt.

### Eigenes Flash-Werkzeug

Flash-Werkzeuge brauchen den COM-Port exklusiv. `dbgmon flash` gibt ihn
dafür frei und holt ihn danach immer zurück:

```sh
dbgmon flash --port COM3 -- <Flash-Befehl mit Argumenten>
dbgmon flash -- <Flash-Befehl mit Argumenten>             # Port des Projekts (Projekt-Datei, -p, DBGMON_PROJECT)
```

- `--port` nennt den Flash-Port — so trennt ein Flash auf einem anderen Port
  nie die Verbindung eines Projekts. Liefert die Projektauswahl (`-p`,
  `DBGMON_PROJECT`, `.dbgmon.json`) ein Projekt, schickt `flash` es mit, und der
  **Flash-Schutz** greift: Der Daemon erkennt das Board am Port (das Board
  startet dafür kurz neu) und lässt nur ein Board frei, das für dieses
  Projekt eingetragen ist oder für noch keins; ein neues Board trägt er beim
  flashenden Projekt ein. Ohne Projekt geht nur der Port mit, dann gibt es
  keinen Schutz.
- Ohne `--port` nimmt `flash` den wirksamen Port des Projekts aus der
  Projektauswahl (der feste Port, sonst der, an dem das Board gerade steckt).
  Fehlt jede Quelle, endet es mit Exit 4.
- **Ist das Board nur für andere Projekte eingetragen**, startet der
  Flash-Befehl nicht (Exit 5, Meldung mit den Projekten des Boards und der
  MAC). Das ist kein Fehler, sondern der Schutz vor dem falschen Board: Frag
  den Nutzer. **`--force-flash` setzt du nur nach ausdrücklicher Rückfrage beim
  Nutzer, nie als Standardweg und nie, um eine Meldung loszuwerden** — es
  trägt das Board zusätzlich für das flashende Projekt ein (die anderen
  behalten es), und die Zeilen des Boards landen künftig dort, solange es das
  zuletzt genutzte Projekt ist. Danach fragt der Daemon für diese Kombination
  nicht mehr.
- Kennt der Daemon das Projekt nicht (404, etwa auf einem neuen Rechner),
  gibt `flash` mit `--port` den Port ohne Schutz frei und weist auf
  `dbgmon init` hin.
- Läuft kein Monitor oder hat kein Projekt den Port, wird der Befehl trotzdem
  ausgeführt (mit Hinweis).
- Der Exit-Code ist der des Flash-Befehls; hat der Daemon freigegeben, stehen
  vor und nach dem Befehl die Marker `flash start` und `flash end rc=<code>`
  in der History des freigegebenen Projekts.
- Ein Flash-Skript, das den Monitor selbst einbindet, folgt dem
  [[spec_rest_port#Flash-Hook (Vertrag für Flash-Werkzeuge)]]: `release` mit
  `?project=<id aus .dbgmon.json>`, bei 409 `device_owned` nicht flashen, danach
  `acquire` mit dem Port aus der `release`-Antwort. Der Flash-Hook im
  ESP32-Projekt (`tools/esp/flash_monitor.py.tpl`) folgt diesem Vertrag: Er
  liest das Projekt aus `.dbgmon.json`, wartet bis zu 45 s auf die
  `release`-Antwort, flasht bei 409 `device_owned` nicht (Exit 5), wiederholt
  bei 404 einmal nur mit dem Port und holt den Port per `acquire` mit
  `{"port": …}` zurück. Das Board eines anderen Projekts übernimmt er nur mit
  `--force-flash` als Option des einzelnen Aufrufs (bewusst keine
  Umgebungsvariable) — nur nach Rückfrage beim Nutzer.

Von Hand gehen dieselben Schritte so:

```sh
curl.exe -s -X POST "http://127.0.0.1:3333/api/port/release?project=<id aus .dbgmon.json>" -H "Content-Type: application/json" -d "{\"port\":\"COM3\",\"timeout_s\":120}"
# … flashen …
curl.exe -s -X POST http://127.0.0.1:3333/api/port/acquire -H "Content-Type: application/json" -d "{\"port\":\"COM3\"}"
```

Mit `project` greift der Flash-Schutz; bei 409 `device_owned` flashe nicht
(`projects` nennt die Projekte, für die das Board eingetragen ist).
`"force_flash": true` im Body gibt das Board trotzdem frei und trägt es
zusätzlich für dein Projekt ein — nur nach Rückfrage beim Nutzer.
Die Antwort nennt in `port` den freigegebenen Port (den gibst du an `acquire`
zurück) und in `project` die `id` des betroffenen Projekts (für Marker)
(`released: false`: kein Projekt hat diesen Port, dann entfällt `acquire`).
Bricht das Flashen ab, holt der Daemon den Port nach Ablauf der Freigabe
selbst zurück.

## 7. Boards und Geräte

Der Daemon ordnet Zeilen über die MAC des Boards einem Projekt zu — oder über
die Projekt-`id`, die die Firmware im Boot-Marker meldet
([[spec_rest_geraete#Zuordnung]]); ein Board darf für mehrere Projekte
eingetragen sein. Folgende Befehle brauchst du, wenn das Board noch
niemandem zugeordnet ist (`board: unknown`) oder das Handshake eine Zuordnung
verlangt:

```sh
dbgmon devices                                   # Geräte (Boards) des Projekts; ohne Projektauswahl alle
dbgmon devices --all                             # Geräte aller Projekte
dbgmon identify                                  # MAC des Boards am Port lesen (esptool; das Board startet neu)
dbgmon identify --port COM3                      # ohne Projekt, für einen bestimmten Port
dbgmon assign                                    # Verbindung am Port dem Projekt zuordnen (Zeilen wandern aus „Unknown“)
dbgmon device set 24:0a:c4:12:34:56 --label Wetter   # Gerät für das Projekt eintragen bzw. Label ändern
dbgmon device rm -p wetter 24:0a:c4:12:34:56     # Gerät nur aus diesem Projekt austragen
dbgmon device rm 24:0a:c4:12:34:56               # Gerät ganz freigeben (aus allen Projekten)
```

- `identify` meldet Chip und Projekt („project wetter“ bzw. „unknown
  board“); Exit 1 heißt: nichts identifiziert (kein ESP32, Board antwortet
  nicht). Es dauert bis etwa 20 s und startet das Board neu.
- `assign` und `device set` melden bei einem Board, das nur für andere
  Projekte eingetragen ist, Exit 5 („Ask the user before using --force.“).
  **`--force` nur nach ausdrücklicher Rückfrage beim Nutzer, nie als
  Standardweg** — es trägt das Board zusätzlich für das eigene Projekt ein.
- `device rm` wertet nur ein ausdrückliches `-p` aus (nicht `DBGMON_PROJECT`,
  nicht `.dbgmon.json`); ohne `-p` verschwindet das Gerät aus allen Projekten.
- `device set` ohne `--label` lässt das Label unverändert; `--label ""` setzt
  ein leeres Label.
- Alle Befehle haben `--json`; die Texte und Exit-Codes stehen in
  [[spec_cli_geraete#Geräte und Zuordnung]].

## 8. Board zurücksetzen und Start abwarten

```sh
dbgmon reset
dbgmon wait "setup done" --timeout 30 --fail-on-error
```

`reset` löst über RTS einen Neustart aus (nur im Zustand `connected`) und
beginnt damit eine neue Sitzung des Projekts; `dbgmon sessions --last 3` zeigt
deren Grund.

## 9. Verlauf löschen

`dbgmon clear` löscht **alle** Zeilen und Sitzungen des Projekts endgültig
und fragt vorher nach; in Skripten und ohne Terminal braucht es `--yes`:

```sh
dbgmon clear --yes
```

Die Sitzungsnummern beginnen danach wieder bei 1 (bei offener Verbindung
sofort mit Sitzung 1, Grund `clear`). Lösche den Verlauf nur, wenn der Nutzer
es will; die Zeilen-`id`s steigen global weiter, ein früherer Marker-`id` bleibt
als `--after` brauchbar.

## Baustein für die `CLAUDE.md` des ESP32-Projekts

```markdown
## debugMonitor (serielle Logs)

- Zuerst Handshake mit dem Projekt aus `.dbgmon.json`:
  `curl.exe -s --max-time 2 "http://127.0.0.1:3333/api/handshake?version=0.4.0&project=<id aus .dbgmon.json>"`
  (oder `dbgmon handshake --known 0.4.0`). Keine Antwort → ohne Monitor
  weiterarbeiten.
- Board auswerten (`project.board` der Handshake-Antwort bzw. Zeile `board:`):
  `own` → weiterarbeiten; `other` → am Port steckt ein Board, das einem anderen
  Projekt zugeordnet ist (`project.board_owner`, dein Projekt steht auf
  `standby`): **nicht flashen**, dem Nutzer melden;
  `unknown` → dem Nutzer melden, dann `dbgmon identify` und `dbgmon assign`
  bzw. `dbgmon device set <MAC>`; `null` → das Projekt hat keinen Port (kein
  fester Port, kein Board verbunden).
- `spec_changed: true` (Version geändert): **vor jeder weiteren Nutzung** dem
  Nutzer melden, `docs.entry` und diesen Baustein in `howto_esp32` neu lesen,
  die Specs durchsehen, den Baustein hier aktualisieren (inkl. `version=`).
  Bei `breaking: true` erst danach `dbgmon` nutzen.
- Lib-Kopie: bei der Einrichtung und bei `spec_changed: true`
  `dbgmon lib check libs/NexLogMonitor`. Weicht der Kern ab: Nutzer melden,
  Kern-Dateien byte-genau aus `docs.lib` übernehmen. Eigene Änderungen nie in
  Kern-Dateien (eigene Dateien nutzen); Adapter mit `docs.lib` vergleichen,
  Relevantes übernehmen.
- Das Projekt steht in `.dbgmon.json` im Repo (eingecheckt, enthält die
  Projekt-`id`); `dbgmon` nutzt es selbst im Repo — kein `-p` nötig.
  `-p <name>` oder `DBGMON_PROJECT` überschreiben die Datei.
- Einrichtung (einmal je Rechner, Daemon muss laufen): `dbgmon init` — der
  Port ist optional (`--port COMx` legt einen festen fest), der Daemon findet
  das Board an jedem Port. Fehlt `.dbgmon.json` noch, legt `init NAME` sie an
  (danach einchecken).
- Meldet ein Befehl „no project given“ oder 404 `not_found` mit dem
  Hinweis auf `dbgmon init`: Der Daemon kennt das Projekt nicht →
  `dbgmon init`. Meldet `init` `name_taken`, gibt es ein gleichnamiges
  Projekt mit anderer `id`: `dbgmon project set <name> --id <id aus .dbgmon.json>`
  (History bleibt erhalten) — nur nach Rückfrage beim Nutzer.
- Logs lesen: `dbgmon tail -n 50`, gezielt `dbgmon lines --session current --level warn`.
- Auf Ausgaben warten: `dbgmon wait "<Regex>" --timeout 20 --fail-on-error`
  (Exit 0 Treffer, 1 Timeout, 2 Fehlschlag).
- Flashen: `dbgmon esp-flash 0x1000 bootloader.bin … 0x10000 firmware.bin`
  lässt den Daemon flashen (Fortschritt in Konsole und Web-UI); alternativ
  `dbgmon flash --port COMx -- <Flash-Befehl>`: gibt den Port frei und
  holt ihn zurück; das Projekt aus `.dbgmon.json` geht mit (Flash-Schutz).
  Ein eigenes Flash-Skript ruft `POST /api/port/release?project=<id aus
  .dbgmon.json>` und holt den Port per `POST /api/port/acquire` mit
  `{"port": "<port aus der release-Antwort>"}` zurück. Bei 409
  `device_owned` (Exit 5 bei `dbgmon flash`) **nicht flashen**: Das Board
  ist nur für andere Projekte eingetragen — dem Nutzer melden und fragen.
  `--force-flash` bzw. `force_flash: true` (trägt das Board zusätzlich für
  dein Projekt ein) nur nach ausdrücklicher Rückfrage beim Nutzer, nie als
  Standardweg.
- Boards und Geräte: `dbgmon devices` (Geräte des Projekts; `--all` alle),
  `dbgmon identify` (MAC lesen, das Board startet neu; Exit 1 = nicht
  identifiziert), `dbgmon assign` (Verbindung dem Projekt zuordnen),
  `dbgmon device set <MAC> [--label L]` und `dbgmon device rm <MAC> [-p PROJEKT]`.
  Bei Exit 5 (Board nur für andere Projekte eingetragen) nicht mit `--force`
  wiederholen: `--force` nur nach ausdrücklicher Rückfrage beim Nutzer, nie
  als Standardweg.
- Projekt-`id` in der Firmware: Die Lib kann sie im Boot-Marker melden
  (Makro `NEXLOG_PROJECT_ID` = `id` aus `.dbgmon.json`, bei Bazel per
  `dbgmon_project.bzl`, s. `howto_api` im debugMonitor-Repo); dann ordnet der
  Daemon das Board dem Projekt von selbst zu.
- Verlauf löschen (`dbgmon clear --yes`) nur auf Wunsch des Nutzers.
- `dbgmon` = `uv run --project D:\projekte\arduino\debugMonitor dbgmon`
  (behält das Verzeichnis des Repos, sonst wird `.dbgmon.json` nicht gefunden).
```

## Wenn etwas schiefgeht

- **`dbgmon` meldet Exit 3:** Der Daemon läuft nicht oder unter anderer
  Adresse (`DBGMON_URL`) — [[howto_betrieb]].
- **`dbgmon` meldet „no project given“ (Exit 4):** Weder `-p` noch
  `DBGMON_PROJECT` noch eine `.dbgmon.json` ab dem aktuellen Verzeichnis
  aufwärts liefern ein Projekt. Wechsle ins Firmware-Repo, richte es mit
  `dbgmon init` ein ([[howto_esp32_einrichtung#1. Projekt einrichten]]) oder gib `-p NAME` an; die
  Meldung listet die Projekte. Ein unbekanntes Projekt ist ein 404
  `not_found`.
- **404 `not_found` mit Hinweis auf `dbgmon init`:** Die `id` aus
  `.dbgmon.json` ist dem Daemon unbekannt (neuer Rechner, andere Datenbank,
  Projekt gelöscht). Führe `dbgmon init` aus; es legt das
  Projekt mit dieser `id` an.
- **`dbgmon init` meldet `name_taken` (Exit 4):** Der Daemon hat ein
  gleichnamiges Projekt mit anderer `id`. Die Meldung nennt den Befehl
  `dbgmon project set <name> --id <uuid>`; er stellt das Projekt samt
  History auf die `id` der Datei um ([[howto_esp32_einrichtung#2. Zweiter PC]]). Willst du das
  Projekt stattdessen getrennt halten, gib der Datei (im Repo, einchecken)
  einen anderen `name`.
- **`dbgmon init` meldet, `NAME` weiche vom `name` der Datei ab (Exit 4):**
  Lass `NAME` weg, oder ändere `name` in der Datei bewusst (auf allen
  Rechnern).
- **Meldung „project file … is invalid“ (Exit 4):** `.dbgmon.json` ist
  kein JSON-Objekt, hat keine gültige `id` (UUID, 8-4-4-4-12) oder keinen
  `name`. Stelle sie aus git wieder her, statt sie zu löschen — ein neues
  `init` erzeugt eine **neue** `id`, die nicht mehr zu den anderen Rechnern
  passt.
- **`send`/`reset` melden 409 `port_not_connected`:** Der Port ist
  freigegeben oder belegt, oder das Projekt hat keinen wirksamen Port
  (`no_port`: kein fester Port, kein Board verbunden);
  `dbgmon status` zeigt den Zustand, `dbgmon acquire` holt einen
  freigegebenen Port zurück; stecke das Board an (der Daemon findet es an jedem
  Port) oder lege einen Port fest mit `dbgmon project set <name>
  --port COMx`. Steht das Projekt auf `standby`, ist das Board am Port einem
  anderen Projekt zugeordnet (oder keinem, während mehrere Projekte den Port
  festlegen): Ein anderes Projekt darf darauf nicht senden; ordne das Board
  zu (`dbgmon identify`, `dbgmon assign`) oder melde es dem Nutzer
  ([[spec_rest_geraete]]).
- **`release`/`flash` melden 409 `device_owned` (Exit 5):** Das Board am Port
  ist nur für andere Projekte eingetragen; geflasht wird nicht. Melde es dem
  Nutzer — vielleicht steckt das falsche Board, oder `.dbgmon.json` gehört zum
  falschen Projekt. `--force-flash` nur nach seiner ausdrücklichen Rückfrage
  ([[spec_cli_geraete#Board eines anderen Projekts]]).
- **`assign`/`device set` melden Exit 5:** Das Board ist nur für andere
  Projekte eingetragen. Melde es dem Nutzer; `--force` nur nach seiner
  ausdrücklichen Rückfrage ([[#7. Boards und Geräte]]).
- **`identify` endet mit Exit 1 („no ESP32 ID“):** Kein ESP32 oder das Board
  antwortet nicht; die Zeilen bleiben im Projekt `Unknown`, bis du sie mit
  `dbgmon assign` zuordnest.
- **`acquire`/`release` melden 409 `no_port_configured`:** Das Projekt hat
  keinen wirksamen Port (Zustand `no_port`: kein fester Port, kein Board
  verbunden). Stecke das Board an, damit der Daemon es findet und zuordnet,
  oder lege den Port mit `dbgmon init --port COMx` bzw.
  `dbgmon project set <name> --port COMx` fest.
- **Zeilen ohne Level:** Das Board gibt mit `Serial.print` aus, nicht über
  die Lib-Kanäle; sie erscheinen als `raw` ([[spec_protokoll]]).
