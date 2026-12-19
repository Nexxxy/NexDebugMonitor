---
type: arch
topic: api
status: aktuell
---

# REST-Server, HTTP-Client und CLI

Ist-Stand: wie `server.py` die API bereitstellt und wie `client.py` und
`cli.py` sie nutzen. Die verbindlichen Verträge stehen in [[spec_rest]] und
[[spec_cli]]; Überblick über die Module in [[arch_system]]. Die Nutzersicht für fremde
Projekte steht in [[howto_api]].

## Server

`create_app(manager, web_dir, on_shutdown=None)` baut die FastAPI-App um den
`ProjectManager`; der Server selbst läuft unter uvicorn auf `127.0.0.1`.
`on_shutdown` ist der Hook, mit dem `serve` nach `POST /api/shutdown` uvicorn
beendet ([[#Beenden]]).

- **Lifespan:** bindet den Hub an die Event-Loop, registriert ihn als
  Listener des `ProjectManager`, startet diesen (im Threadpool; damit alle
  Projekte) und stoppt ihn beim Beenden.
- **Projektauflösung:** Projektbezogene Endpunkte (`lines`, `wait`,
  `sessions`, `send`, `mark`, `reset`, `WS /api/stream`) lösen
  den Pflicht-Query-Parameter `project` (`id` oder Name, ohne Beachtung der
  Schreibweise) über eine gemeinsame Abhängigkeit in den `Monitor` des
  Projekts auf. Fehlt er, ist das ein 400 `invalid_param`, ein unbekanntes
  Projekt ein 404 `not_found`. `POST /api/port/release`,
  `POST /api/port/acquire` und `POST /api/flash` nehmen stattdessen ein
  `project` oder einen `port` im Body; beides fehlt: 400 `invalid_param`. Bei `acquire` mit beiden gilt
  der `port`. `ReleaseBody` trägt `timeout_s`, `port` und `force_flash`; der
  Server reicht alle drei an `ProjectManager.release` durch. Die Auflösung auf
  die `Connection` übernimmt der `ProjectManager` ([[arch_api_projekte#Port-Operationen]]).
- **Endpunkte:** synchrone Funktionen (`def`) laufen im Threadpool;
  `GET /api/wait` und `WS /api/stream` sind `async` und lesen den Store über
  `run_in_threadpool`. Operationen, die den Port betreffen, gehen über die
  `Connection` des Ports an deren Link-Thread ([[arch_verbindung]]);
  `GET /api/status` nennt neben den Projekten alle Verbindungen
  (`connections`).
- **Statisches:** `GET /` liefert `web/index.html`, `/ui` das Verzeichnis
  `web/` ([[arch_ui]]). Beide Antworten tragen `Cache-Control: no-cache`
  (Konstante `_NO_CACHE`, `/ui` über `_NoCacheStaticFiles`): Der Browser
  revalidiert per ETag und nutzt nach einem Daemon-Update kein veraltetes
  `app.js` oder `index.html`.

### Versionierung

Die Vertragsversion ist die App-Version `__version__` aus
`src/dbgmon/__init__.py`; Regeln und Vertrag in
[[spec_rest#Versionierung]].

- **Gemeinsame Logik:** `src/dbgmon/apiinfo.py` dient Server und CLI: Parsen
  und Vergleichen der Version (`spec_changed`, `breaking` nach der Regel der
  Spec), Doku-Pfade und der Handshake-Body (`handshake(client_version, docs,
  version, project)`; `project` ist das `Project`-Objekt oder `None`). `REPO_ROOT` ist
  `Path(__file__).resolve().parents[2]`, im Editable-Install der
  Checkout-Root. `docs_paths()` liefert auch `lib` (nur am Verzeichnis
  `lib/NexLogMonitor`, auch ohne `docs/`) und `lib_spec`; der Lib-Kern-Abgleich
  selbst liegt in `libcore.py` ([[arch_system]]).
- **Handshake:** `GET /api/handshake` vergleicht den optionalen Parameter
  `version` mit `__version__`. Die Doku-Pfade (`docs.*`) werden aus
  `REPO_ROOT` gebildet; `create_app` ermittelt sie einmal beim App-Bau. Fehlt
  `docs/` bzw. eine Datei, steht dort `null`. Mit dem Parameter `project`
  löst der Server das Projekt über den `ProjectManager` auf (unbekannt: 404)
  und legt dessen `Monitor.status()` unter `project` in die Antwort
  ([[arch_api_projekte#Geräte und Verbindungen]]); ohne ihn ist es `null`.
- **Header:** Die Middleware `_VersionHeaders` in `server.py` ist reines ASGI:
  Sie ergänzt nur die Header von `http.response.start`, WebSocket und Lifespan
  laufen durch. Sie setzt `X-Dbgmon-Version` an jede HTTP-Antwort (auch
  Fehler, `/openapi.json`, statische Dateien). Eingehängt ist sie über die
  FastAPI-Unterklasse `_App` mit überschriebenem `build_middleware_stack` —
  außerhalb der `ServerErrorMiddleware`, nur so tragen auch 500-Antworten den
  Header (per `add_middleware` läge sie innen). Innerhalb von ihr steht
  `_LocalOnly`, der Zugriffsschutz für `Host` und `Origin`
  ([[arch_api_flash#Zugriffsschutz]]); Reihenfolge: `_VersionHeaders` →
  `_LocalOnly` → App.
- **OpenAPI:** Die `info.description` der App verweist auf [[howto_api]], den
  Handshake (`?version=<known>`) und darauf, dass [[spec_rest]] verbindlich
  ist.
- **CLI:** `dbgmon handshake` ruft den Endpunkt und schickt ein Projekt aus der
  Projektauswahl als `project` mit (dann folgt die `board:`-Zeile); `status`
  ohne Projekt und `--version` zeigen die Version, `--help` trägt einen Epilog
  mit dem Verweis auf [[howto_api]].

### Projektverwaltung

`ProjectManager` (`projects.py`) kapselt alles, was die Projektmenge und die
Verbindungen betrifft; `server.py` ruft nur dessen Methoden auf
(`/api/projects*`, `/api/port/*`, `/api/connections*`, `/api/devices*`):
Anlegen (auch idempotent mit `id`), Ändern und Umschlüsseln, Löschen, Clear,
Port-Freigabe, Geräte, Zuordnung von Verbindungen und Ereignisverteilung. Die
Beschreibung steht in [[arch_api_projekte]]; wie eine `Connection` Zeilen
einem Projekt zuordnet, in [[arch_verbindung_geraete]].

### Fehlerbehandlung

Alle Fehler gehen durch Handler, die das Fehlerformat aus
[[spec_rest#Fehlerformat]] erzeugen:

| Quelle | Antwort |
|---|---|
| `ApiError` (eigene Prüfungen: Regex, Level, Quelle, Zeitpunkt, Ganzzahl, Sitzung, fehlendes `project`) | Status und Code aus dem Fehler |
| `ProjectError` (Projekt- und Verbindungsverwaltung, `errors.py`) | 400 `invalid_param`, 404 `not_found`, 409 `name_taken`, `id_taken`, `port_released`, `device_owned` und `system_project` (außerdem `no_port_configured`, `port_not_connected`, `port_flashing` und `flash_running`, alle 409; 503 `esptool_missing`); `details` des Fehlers (`mac`, `projects` und `held_by` bei `device_owned`) landen als zusätzliche Felder im `error`-Objekt |
| `LinkError` | 409 für `port_not_connected`, `no_port_configured`, `port_released` und `port_flashing`, 404 für `not_found` (Projekt wurde gelöscht), sonst 500 `internal` |
| Zugriffsschutz (`_LocalOnly`) | 403 `forbidden`, bevor ein Endpunkt läuft |
| `RequestValidationError` (FastAPI/Pydantic) | 400 `invalid_param` mit zusammengesetzter Meldung |
| Starlette-`HTTPException` | 404 `not_found`; ab 500 `internal`; jeder andere Status (z. B. 405) bleibt erhalten, Code `invalid_param` |
| unerwartete Ausnahme | 500 `internal` |

Regex-Parameter (`grep`, `pattern`, `fail`) werden vor der Abfrage kompiliert;
ein Fehler ist ein 400.

### `/api/lines`

Der Server liest `store.last_id` **vor** der Abfrage und begrenzt die
Treffer auf `id <= last_id` (`before` wird auf `last_id + 1` gedeckelt);
der Filter enthält immer das Projekt. `last_id` ist die höchste `id` des
ganzen Daemons, nicht des Projekts, und in der Antwort genau dieser Wert: Das
Weiterlesen mit `after` bleibt lückenlos, weil die `id` global steigt.

### Hub und Wartende

Der `Hub` verbindet die Lese-/API-Threads mit der Event-Loop und verteilt je
Projekt:

- Der Hub ist Listener des `ProjectManager`: `publish(project_id, kind,
  payload)` kommt aus dem Thread, der das Ereignis auslöst. Er sucht die
  Subscriber **dieses** Projekts und schiebt per `loop.call_soon_threadsafe`
  einen Weckschritt in die Loop; Ereignisse anderer Projekte erreichen sie
  nicht.
- Jeder Wartende (`wait`, WebSocket) hat einen `Subscriber` mit Projekt-`id`,
  einem `asyncio.Event` und — für den WebSocket — einer kleinen Warteschlange
  für Nicht-Zeilen-Ereignisse (`status`, `flash`, `cleared`, `lines_moved`,
  `project_deleted`; höchstens 100, darüber fallen nur die ältesten
  `status`- bzw. `flash`-Einträge weg — `cleared`, `lines_moved` und
  `project_deleted` nie). Das
  Ereignis **weckt** nur; die Zeilen selbst kommen nicht über den Hub.
- **Ereignis-Grenze:** Jedes Nicht-Zeilen-Ereignis legt der Hub im
  veröffentlichenden Thread zusammen mit der damaligen `last_id` ab. Der
  WebSocket sendet erst alle Zeilen bis zu dieser Grenze, dann das Ereignis.
  Damit kommt `cleared` vor den Zeilen der neuen Sitzung, `status` nach den
  Zeilen, die ihn ausgelöst haben.
- Wartende lesen nach dem Wecken per Cursor aus dem Store:
  `scan_lines(filter, cursor, upto)` in Stapeln zu 1000 bis zur aktuellen
  `last_id`, der Filter mit Projekt. Die Reihenfolge ist deshalb immer die
  der `id`, und es geht nichts verloren, auch wenn viele Ereignisse zugleich
  eintreffen.

### `wait`

Der Startpunkt ist `after`, sonst die aktuelle `last_id`. Gefiltert wird auf
das Projekt und mit `level`/`source` (Standardquellen `device` und `host`);
je Zeile gilt: erst
`fail`/`fail_on_error` prüfen, dann `pattern`. Nach Match, Fail oder
Timeout liefert der Server `lines` ungefiltert vom Startpunkt bis zur
auslösenden Zeile (höchstens die neuesten 10000). Wird das Projekt
während des Wartens gelöscht oder umgeschlüsselt, endet der Aufruf wie beim
Beenden des Daemons mit `timeout`. Bricht ein Client das Warten ab, läuft es serverseitig bis zum
eigenen Timeout weiter (s. [[todo]]).

### WebSocket `/api/stream`

1. Nach `accept` werden die Parameter geprüft, auch `project`; bei einem
   Fehler gehen eine `error`-Nachricht und Close 1008 hinaus.
2. Der Server sendet zuerst den aktuellen Status des Projekts, setzt den
   Cursor auf `after` (ohne Angabe: aktuelle `last_id`) und liefert alle
   Zeilen des Projekts bis zur aktuellen `last_id`. Danach arbeitet er die
   Ereignisse ab und wartet auf das nächste.
3. Je Ereignis aus der Warteschlange sendet er zuerst die Zeilen bis zu dessen
   Grenze ([[#Hub und Wartende]]), dann die Nachricht: `status`, `cleared`
   (der Cursor bleibt — die `id`s steigen global weiter), `flash` (Stand eines
   Daemon-Flashs, [[arch_api_flash]]), `lines_moved`
   (nur im Strom von `Unknown`: `port`, `to`, `first_id`, `last_id`, `count`;
   die Verbindung bleibt offen) oder
   `project_deleted` mit anschließendem Close 1000; der Payload des Ereignisses
   (beim Umschlüsseln `moved_to`) wird in die Nachricht übernommen. Die Zeilen,
   die aus `Unknown` ins Zielprojekt wandern, haben dort neue, höhere `id`s und
   erreichen die Leser des Ziels über den gewöhnlichen Cursor. Wurde das Projekt
   zwischen Auflösen und Abonnieren gelöscht, legt der Server
   `project_deleted` selbst ab.
4. Eine zweite Aufgabe liest `ws.receive()`, um Trennungen zu erkennen;
   eingehende Nachrichten werden ignoriert.
5. Sieht die Schleife `hub.closing`, sendet sie nach den noch offenen
   Zeilen und Ereignissen `{"type": "shutdown"}` und schließt mit
   Close 1001.

### Beenden

`POST /api/shutdown` (Vertrag: [[spec_rest]]) läuft so ab:

1. Der Merker `app.state.shutting_down` wird gesetzt; ein zweiter Aufruf
   liefert nur die Antwort und tut nichts.
2. `ProjectManager.announce_shutdown` lässt jeden `Monitor` seine
   `system`-Zeile „Daemon shutting down (<Anlass>)“ schreiben.
3. Die Antwort geht hinaus; den Rest erledigt eine Starlette-`BackgroundTask`
   der Antwort, die erst nach dem Senden läuft:
   1. `Hub.close()` setzt `closing` und weckt alle Wartenden. `wait` endet
      mit `timeout`, jeder WebSocket liefert seine Restzeilen, sendet
      `shutdown` und schließt mit 1001. Wer sich während des Beendens neu
      anmeldet, sieht `closing` sofort.
   2. `Hub.drained(3 s)` wartet, bis keine Subscription mehr offen ist;
      sonst bleibt es bei einer Warnung im Log.
   3. `manager.stop()` bricht laufende Daemon-Flashs ab (kurz wartend,
      [[arch_api_flash#Jobs]]) und stoppt dann alle Links; alle
      Ports sind zu, auch während einer Freigabe.
   4. Der `on_shutdown`-Hook wird aufgerufen.

`serve` setzt als Hook `stop_server`: Er setzt `server.should_exit` des
`uvicorn.Server` und startet die Notbremse, einen Daemon-Thread, der nach
15 s den Prozess mit `os._exit(4)` beendet, falls er bis dahin nicht von
selbst endet. uvicorn läuft mit `timeout_graceful_shutdown=5` und bricht
noch offene Anfragen danach ab; den Store schließt `serve` im `finally`,
nachdem uvicorn zurückgekehrt ist. Der Prozess endet dann mit Exit 0.

## Client

`client.py` ist der HTTP-Client der CLI — nur Standardbibliothek
(`urllib`, `http.client`).

- `Client(base_url, connect_timeout)` mit `get`/`post`/`patch`/`put`/`delete`, die
  den JSON-Body dekodiert zurückgeben (`put` als `(status, body)`); `get` und
  `post` nehmen Query-Parameter (z. B. `project`). `project_path(ref, suffix)`
  baut `/api/projects/{p}` mit URL-kodierter Projektangabe, `device_path(mac)`
  `/api/devices/{mac}` (die MAC bleibt in jedem Eingabeformat, der Daemon
  prüft sie). `request_status` liefert wie `request`
  die Antwort, aber zusammen mit dem HTTP-Status `(status, body)` — so
  unterscheidet `init` ein neu angelegtes Projekt (201) von einem vorhandenen
  (200), `device set` ein neues Gerät von einem geänderten. Die Adresse kommt aus `DBGMON_URL`
  (Standard `http://127.0.0.1:3333`); `off` schaltet den Client ab.
- **Getrennte Timeouts:** Das Verbinden hat ein eigenes Timeout (Standard
  5 s, beim Flash-Hook 0,5 s), das Lesen ein anderes (Standard 30 s, bei
  `release` und den Geräte-/Verbindungsbefehlen 45 s). Dafür
  gibt es eine eigene `HTTPConnection`-Unterklasse, die für den
  Socket-Aufbau das Verbindungs-Timeout nutzt und danach auf das
  Lese-Timeout umstellt.
- **Kein Proxy:** Der Opener läuft mit leerem `ProxyHandler`; der Daemon
  lauscht lokal, System-Proxys dürfen nicht dazwischen.
- **Fehler:** HTTP-Fehler werden zu `ApiError(status, code, message, details)`
  aus dem Fehlerformat; `details` sind die übrigen Felder des Fehlerobjekts
  (z. B. `held_by`); ohne lesbaren Body ist der Code `http_error`. Verbindungsfehler,
  Timeouts und `DBGMON_URL=off` zu `Unreachable`.
- `stream_url` baut die `ws://`-Adresse für den Live-Strom.

## CLI

`cli.py` hat je Befehl eine Funktion `_add_<name>` (Argumente) und einen
Handler `cmd_<name>`, der den Exit-Code liefert. Außer `serve` ist jeder
Befehl ein dünner Client.

- **Exit-Codes:** `main` bildet `Unreachable` auf 3, `ApiError` auf 4 (ein
  `ApiError` mit Code `device_owned` auf 5, `EXIT_DEVICE_OWNED`, mit einer
  Meldung, die die Projekte des Boards und die MAC nennt),
  Strg+C auf 4 (bei `esp-flash` auf 130) und `BrokenPipeError` auf 0 ab (stdout wird dann auf
  `devnull` gelegt, damit beim Beenden keine Folgefehler entstehen). Der
  eigene Parser (`CliParser`) beendet Parameterfehler mit 4 statt mit
  argparse' 2, das bei `wait` „Fehlschlag“ bedeutet.
- **`--json`:** steht am Hauptparser und an jedem Unterbefehl (außer
  `serve`/`flash`); die Unterbefehle überschreiben den Wert des Hauptparsers
  nicht, deshalb funktioniert die Option vor wie nach dem Befehl.
- **Projektangabe:** `-p/--project` steht am Hauptparser und an jedem
  projektbezogenen Unterbefehl (gleiche Technik wie `--json`). `_given_project`
  wertet der Reihe nach `-p`, `DBGMON_PROJECT` und die `id` der Projekt-Datei
  aus; die Datei sucht `find_project_file` ab dem aktuellen Verzeichnis
  aufwärts und liest sie erst, wenn die ersten beiden Quellen nichts liefern.
  Eine kaputte Datei ist ein `UsageError` (Exit 4, mit Pfad). Stammt das
  Projekt aus der Datei, merkt `args.project_file` sie; antwortet der Daemon
  dann mit 404 `not_found` auf diese `id`, hängt `_file_hint` (in `main` und
  beim Flash-Hook) den Hinweis auf `dbgmon init` an die Meldung. Der Handler
  verlangt das Projekt über `_require_project`: Fehlt es, endet der Befehl mit
  Exit 4 (`UsageError`) und einer Meldung, die `-p`, `DBGMON_PROJECT` und
  `dbgmon init` nennt und die Projekte des Daemons tabellarisch auflistet (ist
  der Daemon nicht erreichbar, nur die Meldung). Das Projekt geht als
  Query-Parameter `project` an die API. `status`, `handshake`, `devices`,
  `device rm`, `identify` (mit `--port`) und `release`/`flash` (mit `--port`)
  brauchen es nicht zwingend: Mit `--port` wertet `_release_project`
  die Projektauswahl über `_given_project` aus (eine kaputte Projekt-Datei
  bleibt Exit 4) und schickt ein gefundenes Projekt mit, sonst nur den Port.
  `device rm` wertet nur ein ausdrückliches `-p` aus (nie `DBGMON_PROJECT`
  oder die Projekt-Datei): Mit `-p` trägt es das Gerät nur aus diesem
  Projekt aus (`DELETE /api/devices/{mac}?project=`), ohne `-p` gibt es das
  Gerät ganz frei.
- **Projektbefehle:** `projects` listet, `project add`/`set`/`rm` rufen
  `POST`/`PATCH`/`DELETE /api/projects`; `project set` ohne Feld ist ein
  `UsageError`. `--id` ist ein Argumenttyp (`_uuid_arg`), der die kanonische
  UUID lokal prüft. `project add` und `init` rufen `POST` über `_post_project`
  (`request_status`); bei `name_taken` mit vorgegebener `id` ersetzt es die
  Meldung durch den Befehl `dbgmon project set NAME --id UUID`. `add` meldet
  ein vorhandenes Projekt (200) auf stderr und endet mit Exit 0.
  `project set --no-port` setzt `"port": null`. `project rm` und `clear` lesen das Projekt zuerst (`GET`),
  fragen auf stderr nach (`_confirm`; ohne Terminal und ohne `--yes` keine
  Bestätigung, Exit 4) und rufen dann mit der Projekt-`id` auf.
- **`init`:** `init_project_file` sucht die Projekt-Datei wie die
  Projektangabe (`-p` und `DBGMON_PROJECT` gelten hier nicht). Gefunden: Name
  und `id` stammen aus der Datei, ein abweichendes `NAME` ist ein
  `UsageError` — die Datei wird nie überschrieben. Nicht gefunden:
  `write_project_file` legt sie im aktuellen Verzeichnis mit einer neuen
  UUID (Version 4) an; `NAME` oder der Verzeichnisname gehen zuerst durch
  `validate_name` des `ProjectManager`. Dann folgt `POST /api/projects` mit
  der `id`; gab es das Projekt schon und sind `--port`/`--baud` gegeben,
  `PATCH` mit genau diesen Werten, denn `POST` ändert ein vorhandenes Projekt
  nie. Die Datei entsteht vor der Anfrage; ist
  der Daemon nicht erreichbar, bleibt sie bestehen (Exit 3).
- **Geräte und Verbindungen:** `devices`, `device set|rm`, `identify` und
  `assign` (`_add_devices` … `cmd_assign`) sind dünne Clients von
  `/api/devices*` und `/api/connections*`; sie lesen mit
  `CONNECTION_READ_TIMEOUT_S` (45 s). `devices` schickt `project` nur ohne
  `--all` und nur, wenn die Projektauswahl eins liefert, sonst fehlt der Filter.
  `identify` und `assign` bestimmen den Port über `_connection_port`
  (`--port`, sonst der per `GET /api/projects/{p}` gelesene Port des Projekts;
  keiner: `UsageError`). `device set` nutzt `Client.put`; `--label` geht nur
  mit, wenn es angegeben ist (auch leer); den Ausgabetext „added to project …“
  bzw. „updated“ wählt es nach einer Vorabfrage (`_registered_for`, `GET
  /api/devices?project=`), ob das Gerät schon für das Projekt eingetragen war.
  409 `device_owned` bei `assign` und
  `device set` fängt `_owned_exit` ab: Meldung mit Hinweis `FORCE_HINT`, Exit 5.
  `identify` endet bei `identified: false` mit `EXIT_NOT_IDENTIFIED` (1), auch
  mit `--json`.
- **Textformate:** `format_board` (Zeile `board:` aus `board`/`board_owner`,
  die MAC aus dem Gerät am wirksamen Port; auch für `status`, `init` und
  `handshake`), `format_connections` (PORT/STATE/MAC/PROJECT, `status` ohne
  Projekt) und `format_devices` (MAC/LABEL/PROJECTS/PORT/CHIP/LAST SEEN, die Projekte
  kommagetrennt mit dem letzten zuerst) bauen
  Tabellen über den gemeinsamen Helfer `_table`; `format_projects` nutzt ihn
  ebenfalls. Den Port eines `Project`-Objekts formatiert `_port_text`: der
  wirksame Port, ohne `port_pinned` mit dem Zusatz „ (auto)“ (ohne Port nur
  „(auto)“); `ports` markiert Ports mit `auto` ebenso.
- **Ausgabe:** Die Klasse `Output` schreibt Text oder JSON-Zeilen
  ([[spec_cli#Textformat]]). Farbe nur an einem Terminal ohne `NO_COLOR`;
  unter Windows wird dafür der VT-Modus der Konsole eingeschaltet. Die
  Streams ersetzen nicht darstellbare Zeichen, statt abzubrechen.
- **`tail -f`:** erst `GET /api/lines`, dann WebSocket (`websockets`, ohne
  Proxy) ab der `last_id` dieser Antwort. `recv` läuft mit 0,5 s Timeout,
  damit Strg+C unter Windows sofort greift. Verbindungsverlust ist
  `Unreachable` (Exit 3), eine `error`-Nachricht ein `ApiError`, die
  Nachricht `shutdown` ebenfalls ein `Unreachable` („daemon was shut down“).
  `cleared` gibt einen Hinweis auf stderr aus und der Strom läuft weiter;
  ebenso `lines_moved` (`_moved_text`: „N lines moved to project X“, aus `count`
  und `to.name`; bereits ausgegebene Zeilen bleiben stehen);
  `project_deleted` ist ein `ApiError` („project was deleted“, Exit 4).
- **`wait`:** Der HTTP-Lese-Timeout ist `--timeout` plus 15 s Reserve.
- **`flash`:** Ablauf nach dem Flash-Hook ([[spec_rest_port#Flash-Hook (Vertrag für Flash-Werkzeuge)]]):
  Der Flash-Port ist `--port`, sonst der per `GET` gelesene Port des Projekts
  aus der Projektangabe (`-p`, `DBGMON_PROJECT`, Projekt-Datei). `_flash_release` schickt `release` mit 0,5 s
  Verbindungs- und 45 s Lese-Timeout (`RELEASE_READ_TIMEOUT_S`) mit Projekt und
  Port, sobald ein Projekt bekannt ist, sonst nur mit dem Port; `--force-flash`
  setzt `force_flash` (nur mit Projekt). 409 `device_owned` reicht es als
  `ApiError` weiter: `cmd_flash` startet COMMAND dann nicht und endet mit
  Exit 5. Antwortet der Daemon mit 404 `not_found` auf das Projekt und ist ein
  Port bekannt (`--port`), wiederholt es die Freigabe einmal nur mit dem Port
  und meldet das als Hinweis; jeder andere Fehler heißt „kein Monitor“ und
  wird nur gemeldet. `cmd_release` verhält sich ebenso (Fallback, Exit 5,
  Meldung zu einem per `--force-flash` zusätzlich eingetragenen Board auf stdout, bei `flash` als Hinweis auf
  stderr). Hat der Daemon freigegeben (Antwort mit Projekt-`id` und Port),
  folgt Marker `flash start`; COMMAND (`subprocess.Popen` ohne Shell, aufgelöst
  mit `shutil.which`) läuft in jedem Fall. Im `finally`-Block stehen — nur nach
  erfolgreicher Freigabe — Marker `flash end rc=<code>` (an die Projekt-`id`)
  und `acquire` mit dem Port der Antwort im Body. Bei Strg+C
  bekommt COMMAND 5 s Zeit, sich zu beenden, dann wird er beendet.
- **`esp-flash`:** dünner Client von `POST /api/flash` und
  `GET /api/flash/{job}` mit Fortschrittszeile auf stderr und eigenem Exit 130
  bei Strg+C; Einzelheiten in [[arch_api_flash#CLI esp-flash]]. Er nutzt die
  Projektwahl von `flash` (`_release_project`) und kennt keinen lokalen
  Rückfall.
- **`serve`:** öffnet den Store, richtet die Projekte nach `--project`,
  `--port` und `--baud` ein (`_prepare_projects`: Projekt bei Bedarf anlegen,
  Port/Baud setzen, bei mehreren Projekten ohne `--project` ein Fehler,
  wenn `--port`/`--baud` kommen; das System-Projekt `Unknown` zählt dabei
  nicht mit und steht weder in der Startausgabe noch in der Liste „Existing
  projects“ von `_require_project`), übergibt dem `ProjectManager` den
  System-Scanner `system_port_infos` und die Ignorier-Liste aus
  `DBGMON_IGNORE_PORTS` — der Scanner entfällt bei `DBGMON_AUTO_PORTS=off`, dann
  läuft kein Port-Wächter ([[arch_verbindung_geraete#Port-Wächter]]) — gibt
  nach den Projektzeilen eine Zeile zum Port-Wächter aus (`_auto_ports_text`) und
  startet uvicorn (über
  `uvicorn.Server`) mit der App ([[arch_system#Lebenszyklus des Daemons]],
  Beenden: [[#Beenden]]).
- **`shutdown`:** `POST /api/shutdown` mit Anlass `CLI`, Ausgabe „Daemon is
  shutting down“.
