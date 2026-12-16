---
type: plan
topic: verbindung
status: aktiv
---

# Plan: Flashen über den Daemon (esptool gekapselt, Fortschritt live)

Was kommt. Futur, mit Ziel-Status je Task. Am erledigten Task steht ein
**Abschluss-Beleg** (Datum, Commit oder Verweis) — keine Testzahlen, ob die
Suite grün ist, sagt der Testlauf.

Ist alles erledigt: `status: abgeschlossen`, dann nach `archive/plans/`
verschieben und auf `eingefroren` setzen (s. [[doc-guide#7. Archivierung]]).

## Ziel

Der Daemon flasht ESP-Boards selbst: Ein Client schickt per
`POST /api/flash` nur die **Parameter** (Chip, Baudrate, Flash-Modus/-Frequenz/-Größe,
Liste aus Offset und Datei, optional `erase_all`). Der Daemon schließt den Port,
startet `esptool` als Kindprozess, meldet den Fortschritt live (WebSocket,
Web-UI zeigt ihn als Fortschrittsbalken inline im Log, CLI im Terminal),
öffnet den Port danach wieder und hält so auch die Startausgabe des Boards
vollständig fest.

Randbedingungen:

- **Der bisherige Weg bleibt unverändert**: `POST /api/port/release` /
  `acquire`, der Flash-Hook-Vertrag ([[spec_rest_port#Flash-Hook (Vertrag für Flash-Werkzeuge)]])
  und `dbgmon flash -- COMMAND` funktionieren weiter wie bisher — für alle, die
  selbst flashen, andere Werkzeuge nutzen (avrdude …) oder wenn der
  Daemon-Flash nicht geht.
- **Nur dieses Repo.** Das ESP32-Projekt (`tools/esp/flash_monitor.py.tpl`)
  bleibt unberührt; eine Umstellung dort ist ein späterer, eigener Auftrag.
- **Keine rohen esptool-Argumente per REST**: nur eine feste Liste von
  Parametern, kein Pfad zu einem eigenen esptool/Python.
- Reine Erweiterung → **Patch-Bump** (0.6.x).

## Ist-Zustand

- **esptool ist schon Abhängigkeit** (`esptool>=5.7.0`, [pyproject.toml](../../pyproject.toml)).
  [identify.py](../../src/dbgmon/identify.py) startet `python -m esptool … read-mac` als
  Kindprozess (ohne Shell, `CREATE_NO_WINDOW`, `NO_COLOR`/`COLUMNS`) und wertet
  die Textausgabe aus; der Leser ist austauschbar (`MacReader`) — Vorbild für
  einen austauschbaren Flash-Runner.
- **Link** ([link.py](../../src/dbgmon/link.py)): ein Worker-Thread besitzt den Port, alles
  läuft als Kommando über eine Queue. `_cmd_identify` (ca. Z. 503) schließt den
  Port, setzt `identifying`, ruft den Leser **im Worker-Thread** (blockiert bis
  20 s) und öffnet danach wieder. `send`/`reset` scheitern währenddessen sofort
  (`_reject_identifying`), andere Kommandos warten. `_cmd_reset` (Z. 530) pulst
  RTS bei inaktivem DTR (ESP32-Auto-Reset).
- **Flash-Schutz** ([projects.py](../../src/dbgmon/projects.py) `release` / `_release_protected`
  ca. Z. 470–548, [connection.py](../../src/dbgmon/connection.py) `prepare_flash` /
  `release_for_flash` ca. Z. 367–412): Identität ggf. ermitteln, dann atomar
  zuordnen (`BY_FLASH`, `device_owned` ohne `force_flash`) und freigeben.
  `COMMAND_TIMEOUT_S = 35` ([connection.py:79](../../src/dbgmon/connection.py#L79)).
- **CLI** `dbgmon flash -- COMMAND` ([cli.py](../../src/dbgmon/cli.py) `cmd_flash` ca. Z. 1604):
  release → Marker `flash start` → Befehl → Marker `flash end rc=…` → acquire.
- **WebSocket** `/api/stream` ([server.py](../../src/dbgmon/server.py) ca. Z. 770–840):
  Typen `line`, `status`, `cleared`, `lines_moved`, `project_deleted`, `error`,
  `shutdown` ([[spec_rest_stream]]). Ereignisse kommen über `Monitor.publish`
  und den Hub.
- **Zugriffsschutz**: Der Daemon bindet nur an `127.0.0.1`, prüft aber weder
  `Host` noch `Origin` ([[spec_rest#Geltungsbereich]]: „keine Authentifizierung“).
- **esptool 5.7** hat eine Logger-Schnittstelle (`esptool.logger.log.set_logger`,
  `TemplateLogger` mit `progress_bar(cur_iter, total_iters, prefix, suffix)`) —
  Fortschritt lässt sich strukturiert abgreifen statt Text zu parsen. Welche
  Aufrufe `write-flash` genau macht (je Datei? Verify-Phase?), ist noch zu
  prüfen (F1).
- Der Flash-Hook im ESP32-Projekt ruft esptool mit `--chip --baud --before
  --after write_flash -z --flash_mode --flash_freq --flash_size` und
  Offset/Datei-Paaren (Bootloader, Partitionen, boot_app0, Firmware) auf — die
  Parameterliste unten deckt das ab.

## Lösungsskizze

### Ablauf

1. `POST /api/flash?project=<id>` (oder Body-Feld `port`) mit dem Auftrag.
   Der Daemon prüft die Parameter (Whitelist, Dateien vorhanden), dann den
   **Flash-Schutz wie bei `release`** (Identität, `device_owned`,
   `force_flash`), und antwortet sofort **202** mit dem Job.
2. Link wechselt in den neuen Zustand **`flashing`** (Port zu). Der
   Worker-Thread blockiert dabei **nicht** — esptool läuft in einem eigenen
   Thread/Kindprozess; `send`/`reset` sind sofort `port_not_connected`,
   `release`/`identify`/Port-Änderungen sofort 409 `port_flashing`.
3. Kindprozess `python -m dbgmon.flashrun` (Auftrag als JSON über stdin) setzt
   einen eigenen esptool-Logger, der Fortschritt und Meldungen als JSON-Zeilen
   auf stdout schreibt, und ruft esptool mit dem aus der Whitelist gebauten
   argv auf (`--after no-reset`).
4. Der Daemon rechnet die Fortschritte je Datei nach Dateigröße zu einem
   **Gesamtprozent** zusammen und verteilt ihn gedrosselt (Änderung ≥ 1 %
   bzw. höchstens ~5/s) als WebSocket-Nachricht `flash`.
5. Ende: Port wieder öffnen, dann **Reset per RTS durch den Daemon** — so
   landet die komplette Startausgabe nach dem Flashen im Log (heute geht sie
   in der Lücke zwischen esptool-Ende und Wiederöffnen teils verloren).
6. In die History kommen nur zwei `system`-Zeilen: „Flash started …“ (Dateien,
   Größe, Baudrate) und „Flash finished in N s“ bzw. „Flash failed: … (exit
   code n)“. Prozentstände werden **nicht** gespeichert.

### REST (Entwurf, verbindlich wird erst [[spec_rest]])

- `POST /api/flash` — Body:

  ```json
  {
    "port": "COM3",
    "chip": "auto",
    "baud": 460800,
    "flash_mode": "keep", "flash_freq": "keep", "flash_size": "keep",
    "erase_all": false,
    "force_flash": false,
    "images": [ { "offset": "0x1000", "file": "D:/…/bootloader.bin" }, … ]
  }
  ```

  Werte nur aus festen Mengen (Chip-Liste von esptool, `flash_mode`
  `keep|qio|qout|dio|dout`, `flash_freq` `keep|80m|40m|…`, `flash_size`
  `keep|detect|1MB…16MB`, `baud` aus üblicher Liste), `offset` hex/dez und
  ausgerichtet, `file` absoluter Pfad auf eine vorhandene reguläre Datei.
  Antwort **202** `{ "job": FlashJob }`.
- `GET /api/flash/{job}` — Stand eines Jobs; `GET /api/flash?project=<id>` —
  laufender bzw. letzter Job des Projekts.
- `FlashJob`: `id`, `project`, `port`, `state` (`running`, `done`, `failed`),
  `percent`, `file_index`/`file_count`, `bytes_done`/`bytes_total`,
  `started`, `ended`, `start_line_id` (Zeile „Flash started …“, an die die UI
  den Balken hängt), `rc`, `error`.
- Project-Objekt: `state` kennt zusätzlich `flashing`; neues Feld `flash`
  (laufender Job oder `null`) — damit stellt die UI nach einem Neuladen den
  Balken wieder her.
- WebSocket: `{ "type": "flash", "flash": FlashJob }` bei Start, Fortschritt
  und Ende.
- Fehler: 400 `invalid_param`, 404 `not_found`, 409 `device_owned`,
  `flash_running` (schon ein Job an dem Port), `port_released`,
  `port_not_connected` (System-Projekt, `standby`), 503 `esptool_missing`.

### CLI (Entwurf)

`dbgmon esp-flash [-p PROJECT | --port COMn] [--chip] [--baud] [--flash-mode]
[--flash-freq] [--flash-size] [--erase-all] [--force-flash] OFFSET FILE
[OFFSET FILE …]` — macht Pfade absolut, startet den Job und fragt den Stand
per `GET /api/flash/{job}` ab (die CLI nutzt `urllib`, kein WebSocket);
Fortschritt als überschriebene Terminalzeile, Exit-Codes wie `flash`
(0 ok, 5 `device_owned`, sonst Fehler). Ohne erreichbaren Daemon: Fehler mit
Hinweis auf `dbgmon flash -- COMMAND` bzw. esptool direkt. `dbgmon flash --
COMMAND` bleibt unverändert.

### Web-UI

**Nutzervorgabe: einfach inline, kein zusätzliches UI-Element.** Der Balken
steht **direkt in der Log-Zeile „Flash started …“** (`start_line_id`) hinter
ihrem Text — ein fester, etwa 15 cm breiter Balken, der sich füllt, dahinter
die Prozentzahl. Keine eigene Leiste, kein Popup, kein Extra-Element in der
Kopfzeile. Die Nachricht `flash` aktualisiert nur diese eine Zeile; am Ende
bleibt der Balken voll (bzw. rot bei Fehler) stehen, das Ergebnis steht in der
folgenden `system`-Zeile. Nach einem Neuladen setzt die UI den Balken über
`Project.flash` wieder an dieselbe Zeile. Das vorhandene Zustandsabzeichen
zeigt `flashing` wie jeden anderen Zustand; Send, Reset, Release, Acquire und
Port-/Baud-Änderung sind gesperrt, solange `flashing`.

### Zugriffsschutz

Middleware: `Host` muss `127.0.0.1`, `localhost` oder `[::1]` sein (beliebiger
Port), sonst 403 `forbidden`; ein vorhandener `Origin` muss auf
denselben Host zeigen, sonst 403. Schützt vor DNS-Rebinding und Anfragen
fremder Webseiten im Browser.

### Verworfen

- **esptool im Daemon-Prozess (Thread)**: Logger ist ein globales Singleton,
  esptool beendet per `sys.exit`, ein Abbruch wäre nicht möglich.
- **Textausgabe parsen als Hauptweg**: Format ändert sich zwischen esptool
  v4/v5; bleibt nur Rückfallebene, falls der Logger-Weg nicht trägt (F1).
- **Rohe esptool-Argumente / eigener esptool-Pfad per REST**: Befehlsausführung
  über die API.
- **Upload der Binärdateien**: Der Daemon läuft lokal; Pfade reichen. Später
  möglich (Flashen von einem anderen Rechner).
- **Zustand `released` wiederverwenden**: Lease-Countdown und Acquire-Knopf
  passen nicht; ein Acquire mitten im Schreiben wäre fatal.

## Tasks

| ID | Task | Status | Beleg |
|---|---|---|---|
| F1 | **Spike esptool-Logger** (implementer): In esptool 5.7 nachweisen, wie `write-flash` den Logger aufruft (`progress_bar`/`progress`, je Datei, Verify-Phase) und dass `esptool.main(argv)` einen per `set_logger` gesetzten Logger nutzt. Ohne Hardware: Code lesen, ggf. mit Fake-`ESPLoader`. Ergebnis als Notiz in diesem Plan; entscheidet Logger-Weg vs. Text-Parsen. | erledigt | 2026-12-16, [[#Befunde F1]] — Logger-Weg trägt |
| F2 | **Spec zuerst** (doc-sync): `POST /api/flash`, `GET /api/flash…`, `FlashJob`, `state: flashing`, Feld `flash`, WS-Typ `flash`, Fehlercodes, Host-/Origin-Regel in [[spec_rest]] (neue Teil-Note `spec_rest_flash`), [[spec_rest_stream]], [[spec_cli]] (`esp-flash`). Ausdrücklich festhalten: alter Weg unverändert. | erledigt | 2026-12-16, [[spec_rest_flash]] und Ergänzungen in [[spec_rest]], [[spec_rest_stream]], [[spec_rest_port]], [[spec_cli]] |
| F3 | **Runner** (implementer): neues Modul `src/dbgmon/flashrun.py` (Kindprozess-Einstieg, JSON-Auftrag über stdin, eigener Logger → JSON-Zeilen, argv aus Whitelist, `--after no-reset`) und `src/dbgmon/flash.py` (`FlashRequest`-Validierung, `FlashJob`, Prozesssteuerung mit Gesamt-Timeout, Fortschritt gewichtet nach Dateigröße, Drosselung, austauschbarer Runner wie `MacReader`). Abnahme: Tests mit Fake-Runner, ohne Hardware. | erledigt | 2026-12-16, `flash.py`, `flashrun.py` (`FlashJob` folgt in F5) |
| F4 | **Link-Zustand `flashing`** (implementer): `link.py` — Kommandos zum Beginnen/Beenden, Worker blockiert nicht, Ablehnungen (`send`/`reset` → `port_not_connected`, `release`/`identify`/`configure`/`drop_port` → `port_flashing`), am Ende Port öffnen + RTS-Reset. Abnahme: Tests mit `loop://`. | erledigt | 2026-12-16, `Link.flash_begin`/`flash_end` in `link.py` |
| F5 | **Manager + Verbindung** (implementer): `projects.py`/`connection.py` — `flash(project, port, request, force_flash)` mit Flash-Schutz wie `_release_protected`, ein Job je Port (`flash_running`), `system`-Zeilen Start/Ende, `publish("flash", …)`, `Project.flash` und `state: flashing` in `status()`. | erledigt | 2026-12-16, `flashjobs.py`, `projects.py` `flash`, `connection.py` `begin_flash` |
| F6 | **REST + WebSocket** (implementer): Endpunkte und WS-Typ `flash` in `server.py` laut Spec aus F2. | erledigt | 2026-12-16, `server.py` `/api/flash`, WS-Typ `flash` |
| F7 | **Host-/Origin-Middleware** (implementer): in `server.py`; Tests (TestClient-Host anpassen), CLI und Web-UI laufen unverändert. | erledigt | 2026-12-16, `server.py` `_LocalOnly`, Tests über `LocalClient` |
| F8 | **CLI `dbgmon esp-flash`** (implementer): `cli.py`, Abfrage per `GET /api/flash/{job}`, Fortschrittszeile, Exit-Codes. | erledigt | 2026-12-16, `cli.py` `cmd_esp_flash` |
| F9 | **Web-UI** (implementer): `app.js`/`style.css` — Balken (~15 cm, füllt sich, Prozent dahinter) direkt in der Log-Zeile `start_line_id`, kein weiteres UI-Element; Wiederherstellung über `Project.flash`, Sperren während `flashing`. | erledigt (Sichtprüfung im Browser in F10 bestätigt) | 2026-12-16, `app.js` `makeRow`/`onFlash`, `style.css` |
| F10 | **Abnahme alter Weg**: bestehende Tests zu release/acquire/`dbgmon flash` (`test_flash_protection.py`, `test_cli.py`, `test_projects.py`) laufen unverändert; manueller Test am echten Board **durch den Nutzer** (eigener Port/DB). | erledigt | 2026-12-16, bestehende Tests des alten Wegs unverändert; Hardwaretest am echten ESP32 bestanden: 3 Dateien, 512544 Bytes in 10,6 s, Reset nach dem Flash und vollständige Startausgabe erfasst, Inline-Balken in der Web-UI vom Nutzer bestätigt. Befund „leere `connect`-Sitzung nach dem Wiederöffnen“ behoben: `flash_end` beginnt keine Sitzung ([[decisions]]) |
| F11 | **Doku nachziehen** (doc-sync): [[arch_verbindung]], [[arch_api]], [[arch_ui]], [[howto_esp32]] (neuer Weg neben dem alten), [[howto_api]], Entscheidungen in [[decisions]]. | erledigt | 2026-12-16, [[arch_api_flash]] (neu), [[arch_verbindung#Flashen durch den Daemon]], [[arch_ui#Flash-Fortschritt]], [[arch_api]], [[arch_system]], [[howto_esp32]], [[howto_api]], [[howto_betrieb]], Spec an den Code angeglichen ([[spec_rest_flash]] u. a.), Einträge in [[decisions]] |
| F12 | **Release** (release-agent): Patch-Bump. | offen | |

Reihenfolge: F1 → (Fragen geklärt) → F2 → F3/F4 parallel → F5 → F6/F7/F8/F9
→ F10 → F11 → F12.

## Befunde F1

Belegt am esptool-5.7-/esp-pylib-1.2-Code und mit Fakes (ohne Hardware):

- **Fortschritt**: `write-flash` öffnet **je Datei** einen Balken und ruft
  `progress_bar(cur, total, prefix, suffix)` nach jedem Block; `cur`/`total`
  sind **Bytes**, mit `-z` die **komprimierten**. Kein Aufruf bei 0 %; bei
  Erfolg garantiert ein letzter mit `cur == total`. Die nächste Datei beginnt
  beim ersten Aufruf nach `cur == total` — ein Neuversuch nach
  Verbindungsabbruch öffnet einen neuen Balken für **dieselbe** Datei (endet
  vorher ohne `cur == total`). Ohne Stub kommen bis ~45 Aufrufe/s → drosseln.
- **Ohne Fortschritt**: `--erase-all` (vor allen Dateien, bis 120 s) und die
  MD5-Prüfung je Datei — die UI zeigt dafür nur die Phase.
- **Logger**: `TemplateLogger`-Subklasse (stabiler Vertrag aus sieben
  Methoden) per `log.set_logger` nach `import esptool`; `esptool.main`
  lässt ihn in Ruhe, alle Ausgaben laufen darüber — außer Usage-Fehlern von
  Click (stderr, `SystemExit(2)`). `main` reicht Laufzeitfehler als Exception
  weiter (`FatalError` u. a. → rc 2, `SerialException` → rc 1); der Runner
  bildet das selbst ab.
- **argv (v5)**: nur Bindestrich-Formen — `--chip <auto|esptool.targets.CHIP_LIST>
  --port <Port> --baud <115200|230400|460800|576000|921600> --before
  default-reset --after no-reset write-flash -z [--erase-all] --flash-mode
  <keep|qio|qout|dio|dout> --flash-freq <keep|80m|64m|60m|48m|40m|32m|30m|26m|24m|20m|16m|15m|12m>
  --flash-size <keep|detect|256KB|512KB|1MB|2MB|2MB-c1|4MB|4MB-c1|8MB|16MB|32MB|64MB|128MB>
  <Offset> <Datei> …`. Standard-Baudrate 460800.
- **Kindprozess-Umgebung**: alle `ESPTOOL_*`-Variablen entfernen, neutrales
  Arbeitsverzeichnis (esptool liest sonst `esptool.cfg`/`setup.cfg`/`tox.ini`),
  `--port` immer explizit.
- **Reset**: `--after no-reset` lässt den Chip im Download-Modus; der
  RTS-Puls des Daemons (`Link._cmd_reset`) ist elektrisch derselbe wie
  esptools `hard-reset` und startet die Firmware. Der Daemon pulst **immer**
  nach dem Wiederöffnen, auch nach Fehlern; Wiederöffnen 1–2 s lang
  wiederholen (Windows meldet direkt nach dem Schließen teils „Access is
  denied“). **Annahme**: Bei nativem USB-OTG (Espressif-VID `0x303A`, nicht
  USB-Serial-JTAG `0x1001`) genügt der Puls nicht — dort `--after
  hard-reset`, erste Startzeilen können fehlen.
- **Validierung zusätzlich**: Datei nicht leer, kein Intel-HEX (erstes Byte
  `:` — esptool zerlegt sie sonst in mehrere Balken), keine überlappenden
  Bereiche (auf Sektoren gerundet) — lehnt der Daemon selbst ab.
- **Prozent**: Gewicht je Datei = unkomprimierte Größe; Gesamt = (Summe der
  fertigen + Gewicht × cur/total) / Summe; `bytes_done` entsprechend.
- **Testbarkeit**: `esptool.main(argv, esp=FakeEsp())` durchläuft den echten
  CLI-Pfad ohne Port (zwei Monkeypatches: `run_stub`, `detect_flash_size`) —
  ein Vertragstest dagegen macht Drift nach esptool-Updates sichtbar. Für
  Daemon-Tests ein austauschbarer Fake-Runner, der JSON-Zeilen ausgibt.
- **Nicht mit Hardware geprüft**: Reset nach `no-reset` bei USB-OTG und
  USB-Serial-JTAG. Reset und sofortiges Wiederöffnen unter Windows sind an
  einem echten ESP32 in F10 bestätigt.

## Tests und Risiken

- **Neu zu testen**: Whitelist-Validierung (jeder Parameter, Offsets, Pfade,
  Nicht-`.bin`?), Runner mit Fake (Fortschritt, Exit-Codes, Timeout, Abbruch),
  Link `flashing` (Ablehnungen, Wiederöffnen, Reset), Flash-Schutz
  (`device_owned`, `force_flash`, unbekannte MAC), `flash_running`,
  WS-Nachrichten, `Project.flash` nach Neuverbindung, Host-/Origin-Middleware,
  CLI-Fortschritt und Exit-Codes, UI-Struktur (`test_web.py`).
- **Brechen könnten**: Tests mit TestClient-Host `testserver` (Middleware),
  Tests, die die Zustandsliste oder die Felder des Project-Objekts genau
  prüfen, `test_web.py`-Listen von Endpunkten/IDs.
- **Risiken**:
  - Neuer `state`-Wert `flashing`: Clients, die nur bekannte Zustände
    erwarten, sehen einen unbekannten Wert (der Flash-Hook im ESP32-Projekt
    wertet `released` aus — nicht betroffen, solange er den alten Weg nutzt).
  - esptool-Version des Daemons ≠ der des Projekts; neue Chips brauchen ggf.
    ein aktuelleres esptool.
  - Ein Abbruch mitten im Schreiben hinterlässt eine unvollständige Firmware
    (Board bleibt per Download-Modus flashbar).
  - Host-Prüfung trifft Clients, die den Daemon nicht über
    `127.0.0.1`/`localhost` ansprechen.
  - Echte Hardware fehlt in der Testsuite: Fortschritts-Mapping und
    Reset-Verhalten erst beim manuellen Test sicher.

## Entschieden (Nutzer)

- **Zustand**: neuer `state` `flashing`.
- **CLI**: neues Unterkommando `dbgmon esp-flash`, **nur über den Daemon** —
  ohne erreichbaren Daemon Fehler mit Hinweis auf den alten Weg
  (`dbgmon flash -- COMMAND` bzw. esptool direkt); kein lokaler Rückfall.
- **Host-/Origin-Prüfung**: global für alle Endpunkte.
- **Web-UI**: nur Fortschritt anzeigen, kein Flash-Dialog; Balken inline in
  der Flash-Zeile (s. [[#Web-UI]]).
- **Abbruch**: kein `DELETE /api/flash/{job}` in diesem Vorhaben; Strg+C in
  `esp-flash` beendet nur das Mitlesen, der Flash läuft im Daemon zu Ende.
- **Dateien**: nur reguläre Dateien mit Endung `.bin`.
- **Fortschritt**: ein Gesamtbalken über alle Dateien, gewichtet nach
  Dateigröße.
- **Daemon-Stopp während eines Flashs**: Der Flash wird abgebrochen (Kindprozess
  beenden, Zeile „Flash failed: daemon shutting down …“); das Board bleibt im
  Download-Modus und ist erneut flashbar.
- **Projekt löschen während eines Flashs**: 409 `port_flashing`.
- **Gesamt-Timeout**: 600 s, danach `failed` mit „esptool did not finish within 600 s“.
- **Flash-Schutz**: vorab wie bei `release` über die bekannte bzw. ermittelte
  Identität (gleiche Semantik, ggf. ein zusätzlicher Board-Neustart).
