---
type: arch
topic: verbindung
status: aktuell
teil_von: arch_verbindung
---

# Verbindung je Port: Connection, Identität, Zuordnung

Teil von [[arch_verbindung]] (der `Link` besitzt den COM-Port). Ist-Stand: wie
`connection.py` die Zeilen eines Ports einem Projekt zuordnet. Der Vertrag
steht in [[spec_rest_geraete]]; die Projektverwaltung, die Verbindungen
anlegt und schließt, in [[arch_api_projekte]].

## Aufbau

Der `ProjectManager` hält für jeden Port, den mindestens ein Projekt festlegt
oder den der Port-Wächter automatisch öffnet ([[#Port-Wächter]]), genau eine
`Connection` (Schlüssel: der Port ohne Beachtung der Schreibweise,
URL-Ports wie `loop://` eingeschlossen; `Connection.port` trägt die
Schreibweise des Projekts, das ihn zuerst festgelegt hat, bei einem rein
automatischen Port die der Port-Liste des Systems). Sie besitzt den
`Link` des Ports, den `LineParser`, die Identität, die Zuordnung und den
RAM-Puffer und ist der `LinkListener` ihres Links
([[arch_verbindung#Ereignisse an die Verbindung]]).

| Teil | Aufgabe |
|---|---|
| `Connection` | Routing der Zeilen, Identität, Zuordnung, RAM-Puffer, `status()` als `Connection`-Objekt (`pinned`: legt mindestens ein Projekt den Port fest, über `projects_on_port`) |
| `Monitor` (je Projekt, auch `Unknown`) | Verlauf des Projekts: schreibt `host`-Zeilen und Projektmeldungen selbst, die `device`- und `system`-Zeilen einer Verbindung auf deren Anweisung; verteilt Ereignisse an Listener; baut das `Project`-Objekt |
| `ProjectError` (`errors.py`) | Fehler der Projekt- und Verbindungsverwaltung mit API-Code und optionalen `details` (bei `device_owned`: `mac`, `projects`, `held_by`) |

Der `Monitor` kennt keinen Link. `Monitor.port` ist der **feste** Port des
Projekts (`None` ohne). `send` und `reset` gehen über die Verbindung seines
wirksamen Ports ([[#Wirksamer Port]]): ohne Verbindung (auch im Projekt
`Unknown`) und im Zustand `standby` `port_not_connected`. `Monitor.status()`
liest Zustand, Freigabe und Fehler aus dieser Verbindung und setzt `port` (wirksam)
und `port_pinned` (fester Port gesetzt); `board` ist `own`, `other` oder
`unknown` nach der Zuordnung der Verbindung, `null` ohne Verbindung. Ein Projekt
mit festem Port, für den noch keine Verbindung läuft (Daemon nicht gestartet),
meldet `connecting` und `board: "unknown"`; ein Projekt ohne festen Port und ohne
Verbindung meldet `no_port`, und der Zustand beginnt neu, sobald die Verbindung
wegfällt.

### Zustand standby

`standby` gibt es nur in der Sicht des Projekts; die `Connection` selbst bleibt
`connected`. `Monitor.status()` ersetzt `connected` durch `standby`, wenn
`Monitor._may_use(conn)` verneint: Das Projekt darf eine Verbindung bedienen,
wenn sie ihm zugeordnet ist — oder wenn sie niemandem zugeordnet ist und es als
einziges Projekt (ohne `Unknown`) ihren Port festlegt
(`ProjectManager.projects_on_port`). Derselbe Test sperrt `send` und `reset`.
Ein Projekt ohne festen Port hat nur die ihm zugeordnete Verbindung als
wirksamen Port und ist darum nie `standby`.
Der Zustand hängt damit an der Zahl der Projekte, die den Port festlegen: Wo sie
sich ändert (Projekt anlegen, Port ändern oder entfernen, Projekt löschen),
veröffentlicht der Manager `status` an die übrigen Projekte des Ports
(`_publish_port_status`). Der Vertrag steht in
[[spec_rest#Port-Zustände]].

## Identität

Die Felder `identity` (`unknown`, `identifying`, `known`, `failed`), `mac` und
`chip` liegen hinter der Blatt-Sperre `_info`; `status()` liefert `mac` und
`chip` nur bei `known`.

- **`identify(timeout_s)`:** setzt `identifying` unter `_lock`, lässt dann den
  Link die MAC lesen ([[arch_verbindung#Board identifizieren]]) — **außerhalb**
  von `_lock`, denn der Link-Thread braucht die Sperre für seine Rückrufe. Läuft
  schon ein Identifizieren, wartet der Aufruf auf dessen Ergebnis (gemeinsames
  `Future`). Ergebnis `(identified, message)`.
- **`prepare_flash(timeout_s)`:** die Vorbereitung der Freigabe zum Flashen,
  ebenfalls ohne Sperre. Bei Identität `unknown` und nicht freigegebenem Link
  ruft sie `identify`; läuft schon ein Identifizieren, wartet sie auf dessen
  Ergebnis. `known`, `failed` und eine freigegebene Verbindung bleiben, wie
  sie sind. Jede Ausnahme (Link-Fehler, Zeitlimit) wird nur protokolliert: Die
  Freigabe folgt dann ohne Schutz, damit sie nie an einem Fehler beim
  Identifizieren scheitert.
- **Lesen scheitert** (`IdentifyError`): Identität `failed`, MAC leer; eine
  bestehende Zuordnung bleibt unverändert. Scheitert der Link-Befehl selbst
  (`port_released`, `no_port_configured`), setzt die Verbindung die Identität auf
  den Wert vor dem Aufruf zurück und reicht den Fehler weiter.
- **`set_identity(mac, chip)`:** setzt `known`; die Zuordnung folgt
  [[spec_rest_geraete#Zuordnung]]. Ist die Verbindung per `firmware` oder
  `flash` einem Projekt P zugeordnet, bleibt sie bei P, und das Gerät wird für P
  eingetragen, falls es fehlt. Eine Auswahl auf ein Projekt, für das die MAC
  eingetragen ist, bleibt (als `device`). Sonst folgt die Zuordnung dem letzten
  Projekt der MAC (`device`). Hat die MAC keine Einträge, bleibt eine Auswahl
  (`select`) bestehen, eine Zuordnung `device` zu einem anderen Board endet. Die
  Zuordnung setzt `last_used` der Kombination und `last_seen`. Das Gerät liest
  sie unter `_lock` aus dem Store (wie `device_changed`): Ein gleichzeitiges `PUT`
  oder `DELETE` auf das Gerät kann so nicht von einem veralteten Stand
  überholt werden.
- **Port verschwindet** (`link_port_vanished`): Identität `unknown`, MAC, Chip und
  Zuordnung weg, `dismissed` und „Gerätezeilen gesehen“ zurückgesetzt. Das
  zugeordnete Projekt bekommt eine `system`-Zeile („… unplugged — no longer
  assigned“); keine Sitzung endet vorzeitig, die nächste beendet sie. Der
  Rückruf läuft im Link-Thread, die Baudrate wird deshalb nur angestoßen
  (`sync_baud(wait=False)`). Bei einem automatischen Port löst ihn der
  Port-Wächter aus ([[#Port-Wächter]]), bevor er die Verbindung schließt.
- **`needs_assignment`:** nicht zugeordnet, Identität nicht `identifying`,
  seit Verbindungsbeginn `device`-Zeilen eingetroffen, kein `dismiss` seit dem
  letzten Verschwinden des Ports.

Zeitlimits: `esptool` liest höchstens `IDENTIFY_TIMEOUT_S` (20 s); auf ein
Link-Future wartet die Verbindung höchstens `COMMAND_TIMEOUT_S` (35 s — das Lesen
plus Wiederöffnen), ein zweiter Aufrufer, der sich an ein laufendes
Identifizieren hängt, 5 s länger. Einen Identifizier-Versuch wiederholt die
Verbindung nie von selbst.

## Zuordnung

`assign(project_id, by, force, check_released)` ordnet die Verbindung einem
Projekt zu (`by`: `select`, `flash`; `device` entsteht aus der MAC, `firmware`
aus dem Boot-Marker, s. u.):

- Das System-Projekt ist `invalid_param`, ein unbekanntes Projekt `not_found`.
- Mit `check_released` und abweichender Baudrate des Zielprojekts ist eine
  freigegebene Verbindung `port_released` (nichts ändert sich). Die Freigabe
  zum Flashen ruft ohne `check_released`: Die Zuordnung gilt trotzdem, die
  Baudrate folgt beim `acquire`.
- Bei Identität `known` prüft sie den Store (`_project_ids`: die Projekte der
  MAC, das letzte zuerst): Ist das Gerät für das Projekt eingetragen oder für
  gar keins, wird zugeordnet (bzw. zuerst eingetragen). Ist es nur für andere
  Projekte eingetragen, ist das `device_owned`
  (`ProjectManager.device_owned_error`, mit `mac`, `projects`, `held_by`),
  außer mit `force` — dann trägt sie das Gerät **zusätzlich** ein, und die
  anderen Projekte behalten es. `assigned_by` ist dann `device`; die
  Zuordnung setzt `last_used` der Kombination, das Projekt wird zum letzten der
  MAC.
- Ergebnis ist `True`, wenn per `force` eine neue Kombination eingetragen
  wurde. Der Kern läuft als `_assign_locked` unter `_lock`; `assign` ruft
  danach `_after_assignment`.
- `_set_assignment` wechselt unter `_lock`: Das alte Projekt bekommt eine
  `system`-Zeile, und die Sitzung dieser Verbindung dort endet mit
  `device_left`. Wird zugeordnet, wandert die Strecke ([[#Strecke und Puffer]]),
  oder, ohne Strecke und bei offenem Port, beginnt im neuen Projekt eine
  Sitzung `assign`; ein aktiver Puffer geht ins neue Ziel. Das neue Projekt
  schreibt „Board … assigned (<Art>)“. Jede Zuordnung bekommt aus einem
  prozessweiten Zähler eine laufende Nummer (`assigned_seq`, 0 ohne Zuordnung):
  Bei mehreren Verbindungen eines Projekts gilt die mit der höchsten als
  zuletzt zugeordnet ([[#Wirksamer Port]]).
- Danach, außerhalb von `_lock` (`_after_assignment`): `status` an alle
  Betroffenen und `sync_baud`.

### Zuordnung per Boot-Marker

Meldet der Boot-Marker ein Projekt ([[spec_protokoll#Boot-Marker]],
`ParsedLine.project_id`), ordnet `_firmware_assignment` die Verbindung diesem
Projekt zu (`assigned_by` `firmware`) — vor dem Schreiben der Marker-Sitzung und
der Marker-Zeile, damit beide schon im neuen Projekt stehen. Das ist die höchste
Priorität der Zuordnung ([[spec_rest_geraete#Zuordnung]]).

- `_handle_parsed` läuft im Link-Thread unter `_lock`. Ist die Identität
  `known`, trägt die Verbindung das Gerät für das Projekt ein, falls es fehlt —
  **ohne Rückfrage** — und setzt `last_used`.
- Ein unbekanntes Projekt ändert nichts; stattdessen schreibt die Verbindung
  eine `system`-Zeile (`warn`) ins aktuelle Ziel. Die Null-UUID des
  System-Projekts wird ignoriert.
- `_set_assignment(…, session_follows=True)` lässt die Sitzung `assign` weg
  (die des Markers folgt sofort) und liefert den Text „… assigned (firmware)“;
  `_handle_parsed` schreibt ihn nach dem Sitzungsbeginn.
- Status und Baudrate wirken nicht unter `_lock`: `_firmware_assignment` merkt
  die bis dahin zugeordneten Projekte in `_deferred`, und `_run_deferred` (nach
  dem Verlassen von `_lock` in jedem Link-Callback) meldet den Status und stößt
  die Baudrate mit `sync_baud(wait=False)` nur an — im Link-Thread darf nicht
  auf ein Link-Future gewartet werden. Die Projekt-Tabellen des Managers liest
  die Verbindung dabei ohne Manager-Sperre (copy-on-write, [[#Der ProjectManager und die Verbindungen]]);
  Löschen und Umschlüsseln halten die Sperren aller Verbindungen, ein Projekt
  verschwindet also nicht, solange `_lock` gehalten wird.

### Folgen von Geräteänderungen

`dismiss` setzt `needs_assignment` auf `false`. `device_changed(mac)` lässt die
Zuordnung dem Store folgen, wenn sich die Einträge eines Geräts ändern
(`PUT`, `DELETE`, ein Projekt wird gelöscht): Ist die Verbindung per `device`
oder gar nicht zugeordnet, folgt sie dem letzten Projekt der MAC (ohne Einträge:
nicht zugeordnet); `firmware`, `flash` und `select` bleiben. Es liest das Gerät
und die Zuordnung vor der Änderung unter `_lock`. `project_removed` und
`project_rekeyed` (der Manager hält dafür die
Sperre) beenden bzw. übertragen Zuordnung und Sitzung; `after_clear` vergisst
die Sitzung im geleerten Projekt und beginnt, wenn das Projekt Routing-Ziel
und der Port offen ist, sofort eine Sitzung `clear`. Der `ProjectManager` bietet
`identify`, `assign` und `dismiss` je Port an; der Server ruft sie über
`/api/connections/*` auf ([[arch_api_projekte#Geräte und Verbindungen]]).

### Freigabe zum Flashen

`release_for_flash(project_id, force, timeout_s, final)` ist der Teil der
Freigabe mit Flash-Schutz, der unter der Sperre der Verbindung laufen muss. Der
Aufrufer hält die Sperre des Managers.

- Läuft gerade ein Identifizieren und ist `final` nicht gesetzt, ist das
  Ergebnis `None`: Der Aufrufer wartet es ab und beginnt eine neue Runde.
- Sonst ordnet es unter `_lock` mit `_assign_locked` (Art `flash`, ohne
  `check_released`) zu — eine neue Kombination ist `device_owned` ohne `force`,
  mit `force` wird sie zusätzlich eingetragen, eine für kein Projekt
  eingetragene MAC wird beim Projekt eingetragen — und reiht das
  Freigabe-Kommando beim Link ein, **bevor** die Sperre fällt, damit kein
  neues Identifizieren dazwischenkommt. Gewartet wird danach außerhalb von
  `_lock`; `_after_assignment` verteilt die Statusereignisse. Die Baudrate
  folgt beim `acquire`.
- Ergebnis `(mac, forced)`: `mac` ist die Identität zum Zeitpunkt der Freigabe
  (nur bei `known`), `forced` ist `True`, wenn `force` eine neue Kombination
  eingetragen hat.

`begin_flash(project_id, force, final, check)` ist derselbe Ablauf für den
Daemon-Flash ([[arch_api_flash]]): Beide Methoden teilen den Kern `_protected`
(zuordnen, Link-Kommando einreihen, danach warten); statt der Freigabe reiht
`begin_flash` `Link.flash_begin` ein. `check` ist ein Rückruf des Managers, der
unter `_lock` vor der Zuordnung läuft und mit einem Fehler abbrechen darf
(dann ändert sich nichts). `flash_line(project_id, text, level)` schreibt die
`system`-Zeilen des Flashs (Start und Ende) in die laufende Sitzung der
Verbindung im Projekt; fehlt das Projekt, gilt das Routing-Ziel.

## Routing

Alle Ereignisse einer Verbindung — Sitzungsbeginn, Boot-Grund, Zeilen — laufen
als Tupel mit ihrer Originalzeit durch `_emit` und erreichen über `_apply` das
**Routing-Ziel**: das zugeordnete Projekt, sonst `Unknown`.

- Je Ziel-Projekt merkt sich die Verbindung die Sitzung, in die sie schreibt
  (`_sessions`), und übergibt sie dem `Monitor` bei jeder Zeile. Mehrere
  Verbindungen können so zugleich in dasselbe Projekt schreiben (zwei Boards
  eines Projekts, zwei unbekannte Boards in `Unknown`), ohne ihre Sitzungen zu
  vermischen. `Store.start_session` beendet dabei nur Sitzungen desselben Ports
  ([[arch_history#Sitzungen je Verbindung]]).
- Gibt es das Ziel-Projekt nicht mehr (gerade gelöscht), landet das Ereignis in
  `Unknown`.
- **Zuordnung endet bei offenem Port** (Projekt gelöscht, Gerät ausgetragen oder
  einem anderen Projekt zugeordnet): Das Routing fällt auf `Unknown` zurück, und dort beginnt sofort
  eine neue Sitzung `assign` (`_begin_unknown_stretch`), damit die Zeilen
  nicht in die Sitzung einer anderen Strecke fallen.
- Der Parser ([[arch_protokoll]]) gehört der Verbindung, nicht dem Projekt;
  `link_opened` setzt ihn zurück.
- `last_seen` des zugeordneten Geräts und `last_used` der Kombination mit dem
  zugeordneten Projekt aktualisiert die Verbindung aus `device`-Zeilen
  höchstens alle 60 s (`DEVICE_TOUCH_S`).

### Strecke und Puffer

- **Strecke** (`_stretch`): die Sitzungen in `Unknown`, die diese Verbindung seit
  Verbindungsbeginn bzw. seit dem Verlust der Zuordnung geschrieben hat. Wird
  zugeordnet, verschiebt `Store.move_lines` ihre Zeilen in einer Transaktion
  ins Projekt (neue Zeilen-`id`s, Sitzung `assign`, [[arch_history#Zeilen verschieben]]);
  das Projekt veröffentlicht die verschobenen Zeilen als `line`-Ereignisse und
  schreibt „Session N started (assign, K lines moved from Unknown)“, `Unknown`
  meldet `lines_moved` mit `port`, `to`, `first_id`, `last_id` und `count` und
  seinen neuen Status. Ohne verschobene Zeilen entfällt `lines_moved`.
- **RAM-Puffer:** Öffnet der Link ohne Zuordnung, hält die Verbindung alle
  Ereignisse (Sitzung `connect` — außer nach einem Flash über den Daemon —,
  `system`- und Gerätezeilen) mit ihrer
  Originalzeit im Speicher, bis `buffer_seconds` (5 s) vergangen oder
  `buffer_lines` (500) Zeilen da sind; geprüft bei jedem Ereignis und in
  `link_idle`. Kommt in der Zeit eine Zuordnung, geht alles ins Projekt; sonst
  nach `Unknown` (das Ende der Frist leert den Puffer ins aktuelle Ziel), und
  alles Weitere direkt dorthin. Schließt der Port, bevor die Frist abläuft, schreibt `link_closed`
  den Puffer sofort. Ist die Verbindung beim Öffnen schon zugeordnet, gibt es
  keinen Puffer.

## Der ProjectManager und die Verbindungen

- **Anlegen und Schließen:** `_sync_connections` (unter dem Sperrbereich des
  Managers) arbeitet über die Vereinigung aus den festen Ports der Projekte und
  den automatischen Ports (`_auto`, [[#Port-Wächter]]): Es öffnet für jeden Port,
  der noch keine Verbindung hat, eine neue und schließt die, deren Port in
  keiner von beiden mehr steht. Gestartet wird erst nach dem Austausch der
  Tabelle. Projekte, denen eine geschlossene Verbindung zugeordnet war und die
  keinen festen Port haben, melden danach ihren Status (ihr wirksamer Port ist
  weg).
- **Baudrate-Regel** (`connection_baud`): Eine zugeordnete Verbindung läuft mit
  der `baud` ihres Projekts; sonst mit der des Projekts, das den Port zuletzt
  festgelegt oder geändert hat. Das merkt sich der Manager nur im Speicher
  (`_baud_source`); nach einem Start des Daemons gilt das älteste Projekt (nach
  `created`), das den Port festlegt; legt ihn kein Projekt fest (automatischer
  Port), gilt `DEFAULT_BAUD` (115200). `sync_baud` setzt sie per
  `Link.configure(baud=…)` um — nicht während einer Freigabe, außer eine
  Konfigurationsänderung beendet sie (`end_release`); `wait=False` aus dem
  Link-Thread.
- **`release` ohne Schutz:** Ohne Projekt (nur `port`) oder mit dem
  System-Projekt gibt `_release_unprotected` unter `_lock` die Verbindung des
  Ports frei, ohne zuzuordnen; `force_flash` hat keine Wirkung. Das gilt für
  jede Verbindung des Ports, auch eine automatische. Ohne Verbindung
  ist die Antwort `released: false`. Die Antwort nennt das zugeordnete bzw.
  älteste festlegende Projekt auf dem Port, sonst `Unknown`.
- **Gerät ausgetragen, Projekt gelöscht:** `delete` merkt sich die Verbindungen,
  die dem Projekt zugeordnet waren, und lässt sie nach dem Löschen über
  `Connection.device_changed` dem letzten verbleibenden Projekt ihrer MAC folgen
  (sonst nicht zugeordnet). `delete_device` (mit oder ohne `project`) und
  `put_device` rufen `device_changed` für die Verbindungen aller betroffenen
  MAC-Einträge.
- **`release` mit Flash-Schutz:** Mit Projekt (nicht `Unknown`) läuft `_release_protected` in
  höchstens `_RELEASE_ROUNDS` (3) Runden:
  1. Ohne Sperre `Connection.prepare_flash` — das Identifizieren dauert
     Sekunden, der Link-Thread braucht dafür die Sperre der Verbindung, und
     andere Verwaltungsoperationen sollen solange nicht an `_lock` hängen.
  2. Unter `_lock` (so kann kein `assign` des Managers dazwischenkommen) das
     Projekt neu lesen (gelöscht: `not_found`) und prüfen, dass der
     Port noch dieselbe Verbindung hat, dann `release_for_flash`
     ([[#Freigabe zum Flashen]]). Hat der Port eine neue Verbindung oder
     begann zwischen den Schritten ein anderes Identifizieren, beginnt die Runde neu; in
     der letzten Runde geht die Freigabe mit `final` durch. Wird die
     Verbindung in allen Runden ersetzt, ist die Antwort `released: false`.
  Die Antwort nennt das Projekt, den Port, die MAC, `forced` (per
  `force_flash` eine neue Kombination eingetragen) und den `Project`-Status.
  Dieselben Runden gelten für `POST /api/flash` mit Projekt
  (`_flash_protected_rounds`, [[arch_api_flash#Ablauf im Manager]]); `release` und
  Daemon-Flash unterscheiden sich nur in der Aktion unter den Sperren.
- **`acquire`:** Mit Port gilt dieser Port auch dann, wenn zusätzlich ein
  Projekt angegeben ist (das Ergebnis ist dann das angegebene Projekt, sonst
  das der Verbindung, sonst `Unknown`); nur mit Projekt gilt dessen wirksamer
  Port ([[#Wirksamer Port]]). Auf `Link.acquire` folgt `sync_baud`, damit eine
  während der Freigabe aufgeschobene Baudrate gilt; die Freigabe-Zuordnung
  (`_lease_owner`) endet.
- **Sperren:** Reihenfolge Manager (`_lock`) → Verbindungen (nach Port sortiert,
  `_all_connections_locked`) → `Monitor` → `Store`. Clear, Umschlüsseln und
  Löschen halten die Sperren aller Verbindungen, damit keine Zeile in einen
  gelöschten oder umgehängten Verlauf fällt. `Connection._info` ist eine
  Blatt-Sperre nur für die Statusfelder und wird nie zusammen mit einer anderen
  angefordert. Unter `Connection._lock` wartet niemand auf ein Link-Future;
  die Freigabe zum Flashen reiht ihr Kommando unter der Sperre ein und wartet
  erst danach darauf.
- **Copy-on-write:** Die Tabellen `_monitors`, `_connections`, `_auto` und
  `_lease_owner` ersetzt der Manager nur unter `_lock` als Ganzes; gelesen werden
  sie ohne Sperre. So finden
  Link-Threads in ihren Rückrufen Monitore und Verbindungen, ohne je `_lock` zu
  brauchen — API-Threads halten ihn, während sie auf Link-Futures warten.

## Port-Wächter

`portwatch.py` kennt weder Link noch Manager: `BOARD_VIDS` (USB-VIDs bekannter
Board-Chips, Vertrag [[spec_rest_geraete#Automatische Ports (Port-Wächter)]]),
`PortInfo` (`device`, `vid`, `pid`), `PortScanner` (liefert die Ports mit
USB-Kennung; Standard `system_port_infos` über `serial.tools.list_ports`,
austauschbar), `IgnoreList` (Portnamen und `VID:PID` aus `DBGMON_IGNORE_PORTS`),
`is_board_port` und `auto_ports_enabled` (`DBGMON_AUTO_PORTS`).

Den Wächter führt der `ProjectManager`; `start()` startet nur dann den Thread
`dbgmon-portwatch`, wenn ein `port_scanner` übergeben wurde. Ohne Scanner (der
Standard im Konstruktor) läuft **kein** Wächter, Tests und eingebettete Nutzung
greifen so nie auf echte Ports zu; nur `dbgmon serve` übergibt
`system_port_infos` (außer bei `DBGMON_AUTO_PORTS=off`). `stop()` beendet den
Thread vor dem Schließen der Verbindungen — ohne `_lock`, denn die Runde braucht
ihn.

`poll_ports()` ist eine Runde (Thread: sofort, dann alle `WATCH_INTERVAL_S` = 1 s;
Ausnahmen werden protokolliert und beenden den Thread nicht):

1. Die Port-Liste wird **ohne** Sperre gelesen (das dauert); ist sie nicht lesbar,
   folgert die Runde nichts. Daraus entstehen die vorhandenen automatischen
   Ports (`is_board_port`: bekannter Chip, kein URL-Port, nicht ignoriert).
2. Unter `_lock` wird `_auto` (Port ohne Beachtung der Schreibweise → Name laut
   Liste) angepasst. Ein Port, der fehlt, verlässt `_auto` — **außer** seine
   Verbindung ist `released`, `flashing` oder `identifying` (`_BUSY_STATES`); dann
   bleibt er und wird in einer späteren Runde erneut geprüft. Legt kein Projekt
   den Port fest, ruft die Runde vor dem Schließen `Link.vanished()`: Das Kommando
   steht in der Queue des Links **vor** dem `stop` aus `_sync_connections` und
   wird noch ausgeführt, die Identität endet also genau einmal
   ([[#Identität]]).
3. **Pause:** Neue Ports kommen nur dazu, solange keine Verbindung in
   `_BUSY_STATES` ist und kein Daemon-Flash läuft (`FlashJobs.any_active`, auch
   ohne Verbindung am Port); ein Port, der schon eine Verbindung hat, zählt immer.
4. Hat sich `_auto` geändert, folgt `_sync_connections`.

Feste Ports bleiben von alledem unberührt: Sie stehen in `_sync_connections` aus
den Projekten, und ihre Verbindung bleibt offen und versucht es in `connecting`.
`is_auto_port(info)` liefert `GET /api/ports` das Feld `auto`.

## Wirksamer Port

`ProjectManager.project_connection(mon)` liefert die Verbindung des wirksamen
Ports eines Projekts, `effective_port(mon)` dessen Namen (`Project.port`):

1. Mit festem Port (`Monitor.port`) die Verbindung dieses Ports (vor dem Start
   keine).
2. Sonst die Verbindung, die dem Projekt zugeordnet ist; bei mehreren die mit der
   höchsten `assigned_seq` ([[#Zuordnung]]). Das System-Projekt hat nie eine.
3. Sonst die Verbindung, deren Freigabe das Projekt angefordert hat
   (`_lease_owner`: Port → Projekt, gesetzt von der Freigabe mit Flash-Schutz,
   gelöscht von `acquire`, von der Freigabe ohne Schutz und mit der Verbindung)
   und die noch `released` ist. Beim Flashen über natives USB endet die
   Zuordnung mit dem Neuanmelden des Boards; so bleibt der Port bis zum `acquire`
   der des Projekts.

`Monitor.status()`, `send`, `reset`, `release`, `acquire`, `flash` und
`flash_job_of` mit Projekt benutzen diesen Port; ein Projekt ohne wirksamen Port
meldet `no_port_configured`, `send`/`reset` `port_not_connected`.
`connection_changed` meldet `status` auch an das Projekt, das die Freigabe
angefordert hat.
