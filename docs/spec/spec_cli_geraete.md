---
type: spec
topic: api
status: aktuell
teil_von: spec_cli
---

# CLI: Port freigeben, Flash, Geräte und Zuordnung

Teil der CLI-Spec ([[spec_cli]]: Projektauswahl, Projekt-Datei, Textformat,
Befehlstabelle, Exit-Codes). Hier stehen die Befehle, die den COM-Port
freigeben oder zurückholen (`release`, `flash`), und die Befehle rund um
Geräte und Verbindungen (`devices`, `device`, `identify`, `assign`), samt
dem Verhalten bei einem Board, das einem anderen Projekt gehört (Exit 5,
`--force-flash`, `--force`). Die Endpunkte dazu stehen in [[spec_rest_port]]
und [[spec_rest_geraete]].

## Port freigeben (release)

`dbgmon release` gibt die Verbindung eines Ports frei (Endpunkt
`POST /api/port/release` in [[spec_rest_port]]). Ohne `--port` schickt es
Projekt und eingetragenen Port; mit `--port` und bekanntem Projekt (`-p`,
`DBGMON_PROJECT` oder Projekt-Datei) **ebenfalls Projekt und Port**, damit der
Flash-Schutz greift; ohne bekanntes Projekt nur den Port (kein Schutz). Es
meldet bei `released: false` (kein Projekt hat diesen Port) einen Hinweis und
endet mit Exit 0. Das Lese-Timeout beträgt 45 s. Antwortet der Daemon mit 409
`device_owned`, endet `release` mit Exit 5 ([[#Board eines anderen Projekts]]).
Antwortet er mit 404 `not_found` auf das Projekt und ist ein Port bekannt
(`--port`), gibt `release` den Port ein zweites Mal **ohne Projekt**, also
ohne Flash-Schutz, frei und meldet das zuerst auf stderr
`project <ref> is unknown to the daemon — releasing by port without flash protection (run dbgmon init)`.
Mit `--force-flash` schickt es `force_flash` mit (nur zusammen mit einem
Projekt wirksam); wanderte dadurch ein Board, steht danach auf stdout
`board <mac> moved to project <name> (--force-flash)`.

## Flashen (flash)

`dbgmon flash` folgt dem Flash-Hook-Vertrag. Der Flash-Port ist `--port`;
fehlt er, ist es der eingetragene Port des Projekts aus der Projektauswahl
(`-p`, `DBGMON_PROJECT`, Projekt-Datei; das Projekt wird per
`GET /api/projects/{p}` gelesen, hat es keinen Port, läuft COMMAND ohne
Monitor weiter). Wie bei `release` schickt `flash` Projekt und Port, sobald
das Projekt bekannt ist, sonst nur den Port. Fehlen beide, endet
`flash` mit Exit 4. Das Lese-Timeout von `release` beträgt 45 s. Den Port holt
`flash` per `acquire` mit dem `port` aus der `release`-Antwort zurück, die
Marker gehen an die Projekt-`id` der Antwort. Ist der Daemon
nicht erreichbar, läuft COMMAND trotzdem (mit Hinweiszeile). Antwortet er mit
409 `device_owned`, startet `flash` COMMAND **nicht** (Exit 5,
[[#Board eines anderen Projekts]]). Antwortet er mit 404 `not_found` auf das
Projekt und ist ein Port bekannt (`--port`), wiederholt `flash` das `release`
einmal nur mit dem Port, mit demselben Hinweis wie `release`; wanderte ein
Board per `--force-flash`, meldet `flash` das als Hinweis auf stderr. Hat der Daemon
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

## Geräte und Zuordnung

Alle Befehle sind dünne Clients der Endpunkte aus [[spec_rest_geraete]]; MACs
dürfen in jedem dort erlaubten Format stehen.

- `dbgmon devices [--all]` listet Geräte. Mit `--all` alle; ohne `--all` die
  des Projekts aus der Projektauswahl, **und liefert die Projektauswahl keins,
  ebenfalls alle** (kein Fehler). Text: Tabelle mit den Spalten `MAC`,
  `LABEL`, `PROJECT`, `PORT`, `CHIP`, `LAST SEEN` (fehlende Werte als `-`);
  ohne Geräte die Zeile `no devices`. `--json` gibt die API-Antwort aus.
- `dbgmon device set MAC [--label L] [--force]` trägt das Gerät beim Projekt
  aus der Projektauswahl ein bzw. ändert es (`PUT /api/devices/{mac}`).
  Ohne `--label` bleibt das Label unverändert, `--label ""` setzt ein leeres
  Label; Löschen ist über die CLI nicht möglich (nur API: `"label": null`).
  Text: `Device <mac> created` (201) bzw. `Device <mac> updated` (200), danach
  die Geräte-Tabelle mit der einen Zeile; `--json` gibt das `Device` aus.
- `dbgmon device rm MAC` gibt das Gerät frei (`DELETE /api/devices/{mac}`).
  Text: `Device <mac> released` (die MAC normalisiert), `--json` die
  API-Antwort.
- `dbgmon identify [--port COMn]` ermittelt die MAC des Boards am Port
  (`POST /api/connections/identify`). Ohne `--port` ist es der eingetragene
  Port des Projekts aus der Projektauswahl (`GET /api/projects/{p}`); hat das
  Projekt keinen, ist es ein Parameterfehler (Exit 4). Text:
  `Board <mac> (<chip>) on <port>: project <name>` bzw. `… : unknown board`
  (der Projektname steht nur, wenn die Zuordnung über das Gerät erfolgte,
  `assigned_by: device`; der Chip entfällt, wenn er unbekannt ist) oder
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

Antwortet der Daemon mit 409 `device_owned` (bei jedem Befehl, z. B.
`release`, `flash`, `assign`, `device set`, `send`, `reset`), endet der Befehl
mit Exit 5. Die Meldung nennt das besitzende Projekt und die MAC; bei
`release` und `flash` (dort startet COMMAND nicht) sagt sie zusätzlich:
„Ask the user before using --force-flash“, bei `assign` und `device set`
„Ask the user before using --force.“

**`--force-flash` (`release`, `flash`) und `--force` (`assign`,
`device set`) gelten nie als Standard.** Sie hängen ein fremdes Board um und
dürfen nur nach ausdrücklicher Rückfrage beim Nutzer gesetzt werden. Das
Lese-Timeout von `release` und `flash` beträgt 45 s, ebenso das der Befehle
aus [[#Geräte und Zuordnung]].
