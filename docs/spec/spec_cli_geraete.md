---
type: spec
topic: api
status: aktuell
teil_von: spec_cli
---

# CLI: Port freigeben, Flash, Geräte und Zuordnung

Teil der CLI-Spec ([[spec_cli]]: Projektauswahl, Projekt-Datei, Textformat,
Befehlstabelle, Exit-Codes). Hier stehen die Befehle, die den COM-Port
freigeben oder zurückholen (`release`, `flash`), den Flash über den Daemon
(`esp-flash`) und die Befehle rund um
Geräte und Verbindungen (`devices`, `device`, `identify`, `assign`), samt
dem Verhalten bei einem Board, das nur für andere Projekte eingetragen ist (Exit 5,
`--force-flash`, `--force`). Die Endpunkte dazu stehen in [[spec_rest_port]]
und [[spec_rest_geraete]].

## Port freigeben (release)

`dbgmon release` gibt die Verbindung eines Ports frei (Endpunkt
`POST /api/port/release` in [[spec_rest_port]]). Ohne `--port` schickt es
nur das Projekt (der Daemon nimmt dessen wirksamen Port); mit `--port` und bekanntem Projekt (`-p`,
`DBGMON_PROJECT` oder Projekt-Datei) **Projekt und Port**, damit der
Flash-Schutz greift; ohne bekanntes Projekt nur den Port (kein Schutz). Es
meldet bei `released: false` (der Port hat keine Verbindung) einen Hinweis und
endet mit Exit 0. Das Lese-Timeout beträgt 45 s. Antwortet der Daemon mit 409
`device_owned`, endet `release` mit Exit 5 ([[#Board eines anderen Projekts]]).
Antwortet er mit 404 `not_found` auf das Projekt und ist ein Port bekannt
(`--port`), gibt `release` den Port ein zweites Mal **ohne Projekt**, also
ohne Flash-Schutz, frei und meldet das zuerst auf stderr
`project <ref> is unknown to the daemon — releasing by port without flash protection (run dbgmon init)`.
Mit `--force-flash` schickt es `force_flash` mit (nur zusammen mit einem
Projekt wirksam); wurde dadurch ein Board zusätzlich eingetragen
(`forced: true`), steht danach auf stdout
`board <mac> also registered for project <name> (--force-flash)`.

## Flashen (flash)

`dbgmon flash` folgt dem Flash-Hook-Vertrag. Der Flash-Port ist `--port`;
fehlt er, ist es der wirksame Port des Projekts aus der Projektauswahl
(`-p`, `DBGMON_PROJECT`, Projekt-Datei; das Projekt wird per
`GET /api/projects/{p}` gelesen, hat es keinen wirksamen Port, läuft COMMAND ohne
Monitor weiter). Wie bei `release` schickt `flash` Projekt und Port, sobald
das Projekt bekannt ist, sonst nur den Port. Fehlen beide, endet
`flash` mit Exit 4. Das Lese-Timeout von `release` beträgt 45 s. Den Port holt
`flash` per `acquire` mit dem `port` aus der `release`-Antwort zurück, die
Marker gehen an die Projekt-`id` der Antwort. Ist der Daemon
nicht erreichbar, läuft COMMAND trotzdem (mit Hinweiszeile). Antwortet er mit
409 `device_owned`, startet `flash` COMMAND **nicht** (Exit 5,
[[#Board eines anderen Projekts]]). Antwortet er mit 404 `not_found` auf das
Projekt und ist ein Port bekannt (`--port`), wiederholt `flash` das `release`
einmal nur mit dem Port, mit demselben Hinweis wie `release`; wurde ein
Board per `--force-flash` zusätzlich eingetragen, meldet `flash` das als
Hinweis auf stderr. Hat der Daemon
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

## Flashen über den Daemon (esp-flash)

`dbgmon esp-flash OFFSET FILE [OFFSET FILE …]` lässt den Daemon ein ESP-Board
flashen (`POST /api/flash` in [[spec_rest_flash]]) und zeigt den Fortschritt.
`flash -- COMMAND` bleibt der Weg für eigene Flash-Werkzeuge.

Optionen: `--chip`, `--baud`, `--flash-mode`, `--flash-freq`, `--flash-size`
(Werte und Standards wie im Request), `--erase-all`, `--force-flash`,
`--port COMn` und `--json`. Die Projektwahl ist die von `flash` (`-p`,
`DBGMON_PROJECT`, Projekt-Datei; Projekt und Port gehen mit, sobald das Projekt
bekannt ist, sonst nur der Port); fehlen beide, endet der Befehl mit Exit 4.
`OFFSET FILE` kommen paarweise (mindestens ein Paar, höchstens 16; sonst
Exit 4); `FILE` macht die CLI absolut, `OFFSET` (dezimal oder `0x…`) prüft der
Daemon. Die Werte von `--baud`, `--flash-mode`, `--flash-freq` und
`--flash-size` prüft die CLI selbst gegen die Listen des Requests (sonst Exit
4); `--chip` prüft nur der Daemon.

- **Nur über den Daemon.** Ist er nicht erreichbar, endet der Befehl mit Exit 3
  und einem Hinweis auf `dbgmon flash -- COMMAND` bzw. `esptool` direkt; die
  CLI flasht nie selbst.
- Nach der Antwort 202 fragt die CLI etwa **zweimal je Sekunde** den Job per
  `GET /api/flash/{job}` ab, bis `state` nicht mehr `running` ist. Fällt der
  Daemon dabei kurz weg, versucht sie es noch etwa 3 s lang erneut.
- **Ausgabe:** Der Fortschritt steht auf stderr. An einem Terminal ist es eine
  **überschriebene Zeile** mit Balken, z. B.
  `Flashing COM3 [#####.....]  42 %  file 2/4  writing` (Prozent, Datei `i/n`,
  Phase). Ohne Terminal kommt je 10-%-Schritt und je Phasenwechsel eine neue
  Zeile, z. B. `Flashing COM3: 40 %, file 2/4, writing`. Am Ende steht das
  Ergebnis: `Flash finished in <s> s` auf stdout bzw.
  `Flash failed: <error> (exit code <rc>)` ohne weiteres Präfix auf stderr.
  Mit `--json` steht auf stdout **nur** der `FlashJob` (eine Zeile, auch bei
  Fehlschlag), keine Ergebniszeile; der Fortschritt bleibt auf stderr.
- **Exit-Codes:** 0 Erfolg; 5 `device_owned` (wie `release` und `flash`,
  [[#Board eines anderen Projekts]]); 4 Flash fehlgeschlagen und jeder andere
  Fehler (ungültige Parameter, 400, 404 — auch wenn das Mitlesen 404 liefert,
  weil der Job nicht mehr bekannt ist —, 409 wie `flash_running`,
  `port_flashing`, `port_released`, `esptool_missing`); 3 Daemon nicht
  erreichbar (auch wenn er beim Mitlesen länger als die Gnadenfrist wegfällt,
  mit dem Hinweis, dass der Stand des Flashs unbekannt ist); 130 Strg+C.
- **Strg+C** beendet nur das Mitlesen; die CLI weist darauf hin, dass der
  Flash im Daemon weiterläuft, und endet mit Exit 130. Auch während des
  Starts (vor der Antwort 202) endet Strg+C mit Exit 130; der Hinweis sagt dann,
  dass der Flash im Daemon trotzdem begonnen haben kann.
- `--force-flash` schickt `force_flash` mit — wie bei `flash` **nur nach
  ausdrücklicher Rückfrage beim Nutzer**. Hat der Flash dadurch ein Board
  zusätzlich eingetragen (`forced` im `FlashJob`), gibt die CLI gleich nach dem
  Start auf stderr aus (auch mit `--json`):
  `dbgmon: board also registered for project <name> (--force-flash)`. Anders
  als bei `release` und `flash` nennt der Hinweis keine MAC (der `FlashJob`
  kennt sie nicht).

## Geräte und Zuordnung

Alle Befehle sind dünne Clients der Endpunkte aus [[spec_rest_geraete]]; MACs
dürfen in jedem dort erlaubten Format stehen.

- `dbgmon devices [--all]` listet Geräte. Mit `--all` alle; ohne `--all` die
  des Projekts aus der Projektauswahl, **und liefert die Projektauswahl keins,
  ebenfalls alle** (kein Fehler). Text: Tabelle mit den Spalten `MAC`,
  `LABEL`, `PROJECTS`, `PORT`, `CHIP`, `LAST SEEN` (fehlende Werte als `-`;
  `PROJECTS` sind die Namen aller Projekte des Geräts, durch `,` ohne
  Leerzeichen getrennt, das letzte zuerst); ohne Geräte die Zeile
  `no devices`. `--json` gibt die
  API-Antwort aus.
- `dbgmon device set MAC [--label L] [--force]` trägt das Gerät für das
  Projekt aus der Projektauswahl ein bzw. ändert sein Label
  (`PUT /api/devices/{mac}`). Ohne `--label` bleibt das Label unverändert,
  `--label ""` setzt ein leeres Label; Löschen ist über die CLI nicht möglich
  (nur API: `"label": null`). Text: `Device <mac> added to project <name>`,
  wenn die Kombination neu ist (auch beim Anlegen, 201), sonst
  `Device <mac> updated`; danach die Geräte-Tabelle mit der einen Zeile;
  `--json` gibt das `Device` aus. Ist das Gerät nur für andere Projekte
  eingetragen, endet der Befehl ohne `--force` mit Exit 5
  ([[#Board eines anderen Projekts]]).
- `dbgmon device rm MAC [-p PROJECT]` trägt das Gerät aus
  (`DELETE /api/devices/{mac}`): mit `-p`/`--project` nur aus diesem Projekt
  (`?project=`), ohne ganz. Das Projekt kommt hier **nur** aus `-p`, nie aus
  `DBGMON_PROJECT` oder der Projekt-Datei — `device rm` braucht kein
  Projekt. Text: `Device <mac> removed from project <name>` bzw.
  `Device <mac> released` (die MAC normalisiert), `--json` die API-Antwort.
- `dbgmon identify [--port COMn]` ermittelt die MAC des Boards am Port
  (`POST /api/connections/identify`). Ohne `--port` ist es der wirksame
  Port des Projekts aus der Projektauswahl (`GET /api/projects/{p}`); hat das
  Projekt keinen, ist es ein Parameterfehler (Exit 4). Text:
  `Board <mac> (<chip>) on <port>: project <name>` bzw. `… : unknown board`
  (der Projektname steht nur, wenn die Zuordnung über das Gerät, den
  Boot-Marker oder eine Flash-Freigabe erfolgte, `assigned_by` `device`,
  `firmware` oder `flash`; der Chip entfällt, wenn er unbekannt ist) oder
  `no ESP32 ID: <message>`; `--json` gibt die API-Antwort aus. Exit 0, wenn
  das Board identifiziert wurde, sonst 1 — mit und ohne `--json`.
- `dbgmon assign [--port COMn] [--force]` ordnet die Verbindung des Ports dem
  Projekt aus der Projektauswahl zu (`POST /api/connections/assign`); der Port
  ist wie bei `identify` standardmäßig der des Projekts. Text:
  `Port <port> assigned to project <name> (<assigned_by>[, board <mac>])`;
  `--json` gibt die `Connection` aus.

`identify`, `assign`, `device set` und `device rm` lesen die Antwort mit einem
Timeout von 45 s (das Identifizieren dauert bis etwa 20 s, ein Neu-Öffnen mit
anderer Baudrate kommt hinzu).

## Board eines anderen Projekts

Antwortet der Daemon mit 409 `device_owned` (das Board ist nur für andere
Projekte eingetragen; bei `release`, `flash`, `esp-flash`, `assign` und
`device set`), endet der Befehl mit Exit 5. Die Meldung nennt alle Projekte des
Boards und die MAC; bei `release`, `flash` (dort startet COMMAND nicht) und
`esp-flash` (dort startet kein Flash) sagt sie
zusätzlich: „Ask the user before using --force-flash“, bei `assign` und
`device set` „Ask the user before using --force.“

**`--force-flash` (`release`, `flash`, `esp-flash`) und `--force` (`assign`,
`device set`) gelten nie als Standard.** Sie tragen das Board zusätzlich für
dieses Projekt ein (es bleibt in seinen anderen Projekten) und dürfen nur
nach ausdrücklicher Rückfrage beim Nutzer gesetzt werden — der Nutzer
entscheidet, ob die Firmware zum Board passt. Das Lese-Timeout von `release`,
`flash` und dem Start von `esp-flash` beträgt 45 s, ebenso das der Befehle aus
[[#Geräte und Zuordnung]].

`send` und `reset` an ein Projekt im Zustand `standby` (die Verbindung ist
einem anderen Projekt zugeordnet bzw. keinem, während mehrere Projekte den
Port festlegen, [[spec_rest#Port-Zustände]]) sind 409 `port_not_connected`
und enden mit Exit 4. Legt nur ein Projekt den Port fest, gehen sie auch ohne
Zuordnung.
