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
  `sessions`, `send`, `mark`, `port/acquire`, `reset`, `WS /api/stream`) lösen
  den Pflicht-Query-Parameter `project` (`id` oder Name, ohne Beachtung der
  Schreibweise) über eine gemeinsame Abhängigkeit in den `Monitor` des
  Projekts auf. Fehlt er, ist das ein 400 `invalid_param`, ein unbekanntes
  Projekt ein 404 `not_found`. `POST /api/port/release` löst stattdessen ein
  `project` auf oder sucht über `find_by_port` das Projekt mit dem Port aus
  dem Body.
- **Endpunkte:** synchrone Funktionen (`def`) laufen im Threadpool;
  `GET /api/wait` und `WS /api/stream` sind `async` und lesen den Store über
  `run_in_threadpool`. Operationen, die den Port betreffen, gehen über den
  `Monitor` des Projekts an dessen Link-Thread ([[arch_verbindung]]).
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
  Spec), Doku-Pfade und der Handshake-Body. `REPO_ROOT` ist
  `Path(__file__).resolve().parents[2]`, im Editable-Install der
  Checkout-Root. `docs_paths()` liefert auch `lib` (nur am Verzeichnis
  `lib/NexLogMonitor`, auch ohne `docs/`) und `lib_spec`; der Lib-Kern-Abgleich
  selbst liegt in `libcore.py` ([[arch_system]]).
- **Handshake:** `GET /api/handshake` vergleicht den optionalen Parameter
  `version` mit `__version__`. Die Doku-Pfade (`docs.*`) werden aus
  `REPO_ROOT` gebildet; `create_app` ermittelt sie einmal beim App-Bau. Fehlt
  `docs/` bzw. eine Datei, steht dort `null`.
- **Header:** Die Middleware `_VersionHeaders` in `server.py` ist reines ASGI:
  Sie ergänzt nur die Header von `http.response.start`, WebSocket und Lifespan
  laufen durch. Sie setzt `X-Dbgmon-Version` an jede HTTP-Antwort (auch
  Fehler, `/openapi.json`, statische Dateien). Eingehängt ist sie über die
  FastAPI-Unterklasse `_App` mit überschriebenem `build_middleware_stack` —
  außerhalb der `ServerErrorMiddleware`, nur so tragen auch 500-Antworten den
  Header (per `add_middleware` läge sie innen).
- **OpenAPI:** Die `info.description` der App verweist auf [[howto_api]], den
  Handshake (`?version=<known>`) und darauf, dass [[spec_rest]] verbindlich
  ist.
- **CLI:** `dbgmon handshake` ruft den Endpunkt; `status` ohne Projekt und
  `--version` zeigen die Version, `--help` trägt einen Epilog mit dem
  Verweis auf [[howto_api]].

### Projektverwaltung

`projects.py` kapselt alles, was die Projektmenge betrifft; `server.py` ruft
nur dessen Methoden auf (`/api/projects*`).

- **Anlegen:** Name, Port, Baudrate und eine vorgegebene `id` werden geprüft
  (Namen und Ports von Leerraum befreit; Namen 1–40 Zeichen, ohne
  Steuerzeichen, nicht UUID-förmig; Baudrate positive Ganzzahl; `id` eine
  kanonische UUID, `validate_project_id` über `canonical_uuid`, gespeichert
  kleingeschrieben). Namenskonflikte (ohne Beachtung der Schreibweise)
  liefern `name_taken`, ein bereits in einem anderen Projekt konfigurierter
  Port `port_in_use` bzw. mit `take_over` die Port-Übernahme
  ([[#Port entfernen und übernehmen]]; URL-Ports mit `://` sind ausgenommen).
  Läuft der Daemon, startet der neue `Monitor` sofort. Ohne Port steht er im
  Zustand `no_port`.
- **Idempotentes Anlegen:** `POST /api/projects` ohne `id` ruft `create`
  (neue UUID, Status 201). Mit `id` ruft der Server `ensure`: Gibt es die
  `id` schon, liefert es das vorhandene Projekt unverändert (Status 200,
  keine Zeile, kein Verbindungsaufbau), sonst legt es das Projekt mit dieser
  `id` an (201). Die übrigen Felder prüft `ensure` immer; ein vorhandenes
  Projekt bleibt auch mit `take_over` unangetastet. Eine neue `id` mit
  vergebenem Namen ist `name_taken`; die Meldung nennt die `id` des
  vorhandenen Projekts und das `PATCH` zum Umschlüsseln.
- **Ändern:** Umbenennen berührt die Verbindung nicht. Port oder Baudrate
  gehen über `Store.update_project` in die Datenbank und dann an
  `Monitor.apply_config` (der Link öffnet neu, neue `connect`-Sitzung).
  `PATCH` ist ein JSON-Merge-Patch: Das Request-Modell merkt sich über
  `model_fields_set`, ob `port` ausdrücklich gesetzt war; `"port": null`
  wird so zu `clear_port=True`, ein fehlendes Feld lässt den Port
  unverändert. Bei `POST` ist `null` wie ein fehlendes Feld.
- **Port entfernen und übernehmen:** `update(clear_port=True)` schließt den
  Port über `Monitor.drop_port` (Link-Zustand `no_port`,
  [[arch_verbindung#Zustände und Übergänge]]) und beendet die laufende
  Sitzung mit `end_reason` `port_removed` (`Monitor.end_session`). Hat das
  Projekt keinen Port, geschieht nichts. Mit `take_over` bestimmt
  `_port_holder` (unter der Sperre des Managers) das Projekt, das den Port
  konfiguriert hat; ohne `take_over` ist es ein `port_in_use` mit `held_by`,
  mit `take_over` und Zustand `released` ein `port_released`. Die Übernahme
  läuft in dieser Reihenfolge:
  1. `_detach_holder`: Das abgebende Projekt schließt den Port
     (`drop_port` mit `refuse_released`, im Link-Thread geprüft) und schreibt
     „Port COM3 handed over to project <neu>“.
  2. Eine Transaktion im Store: `take_port_from` setzt den Port des
     Abgebenden auf `NULL`, im selben `COMMIT` wird das neue Projekt
     angelegt bzw. geändert (auch beim Umschlüsseln,
     [[arch_history#Projekte]]).
  3. `_finish_holder`: Die Sitzung des Abgebenden endet mit `port_taken`;
     danach veröffentlicht der Manager — noch unter seiner Sperre — das
     Ereignis `port_taken` ([[#Hub und Wartende]]).
  4. Das neue Projekt schreibt „Port COM3 taken over from project <alt>“
     und öffnet den Port. Scheitert das Öffnen, bleibt die Konfiguration
     umgezogen, der Zustand ist `connecting`.

  Scheitert die Transaktion (Schritt 2), rollt der Store zurück und
  `_restore_holder` lässt das abgebende Projekt seinen Port wieder öffnen
  (Zeile „Port takeover failed, port COM3 reopened“). Die Antwort von `POST`
  und `PATCH` trägt `taken_from` (`{id, name}` des Abgebenden oder `null`).
  Ist der Manager noch nicht gestartet (nur Tests, Vorbereitung vor `serve`),
  entfällt das Schließen; der Manager baut die betroffenen Monitore mit der
  neuen Konfiguration neu auf.
- **Umschlüsseln:** `update` mit einer neuen `id` (`_rekey`, unter der Sperre
  des Managers; eine `id` eines anderen Projekts ist `id_taken`): Der alte
  `Monitor` wird geschlossen, `Store.rekey_project` stellt Projekt, Zeilen und
  Sitzungen in einer Transaktion um ([[arch_history#Projekte]]; `name`,
  `port`, `baud`, Port entfernen und Port-Übernahme des Aufrufs gelten in
  derselben Transaktion), ein neuer
  `Monitor` übernimmt an derselben Stelle der Reihenfolge und beginnt — läuft
  der Daemon — mit der `system`-Zeile „Project ID changed (was …)“ eine neue
  `connect`-Sitzung. Scheitert die Transaktion, baut der Manager den Monitor
  unter der alten `id` neu auf. Danach geht an die Abonnenten der alten `id`
  das Ereignis `project_deleted` mit `{"moved_to": <neue id>}`.
- **Löschen:** `Monitor.close()` stoppt den Link und markiert den Monitor als
  geschlossen — danach schreibt er keine Zeilen mehr, und jede Operation
  darauf endet mit `not_found`. Dann entfernt der Manager das Projekt und löscht
  es samt Zeilen und Sitzungen aus dem Store; zuletzt geht das Ereignis
  `project_deleted` hinaus.
- **Clear:** `ProjectManager.clear` ruft `Monitor.clear` ([[arch_protokoll#Clear]])
  und liefert Anzahlen und Projekt-Objekt.
- **Ereignisse:** Der Manager hängt sich als Listener an jeden Monitor und
  veröffentlicht `(project_id, kind, payload)` mit `kind` `line`, `status`,
  `cleared`, `project_deleted` (beim Umschlüsseln mit `moved_to` im
  Payload) oder `port_taken`; Listener werden im auslösenden Thread aufgerufen und dürfen nicht
  blockieren.
- **`port_taken`:** Das Ereignis (Payload `{port, by: {id, name}}`) geht nur
  an das abgebende Projekt, und zwar erst nach der Transaktion und dem
  Sitzungsende (`_finish_holder`). Auf dem Strom folgt es damit der
  `system`-Zeile „Port COM3 handed over to project …“, der `system`-Zeile
  „State no_port“ und dem `status`. `port` steht in der Schreibweise, in der
  das abgebende Projekt den Port konfiguriert hatte. Es entsteht nur bei einer
  wirksamen Übernahme: nicht bei `"port": null`, nicht bei einer gescheiterten
  Transaktion (dort öffnet `_restore_holder` den Port wieder) und nicht, wenn
  nichts zu übernehmen ist (freier, eigener oder URL-Port).
- **Port-Nutzer:** `port_users()` liefert die geöffneten Ports (ohne
  Beachtung der Schreibweise) mit dem Namen des Projekts; `GET /api/ports`
  setzt daraus `in_use`/`used_by`.

### Fehlerbehandlung

Alle Fehler gehen durch Handler, die das Fehlerformat aus
[[spec_rest#Fehlerformat]] erzeugen:

| Quelle | Antwort |
|---|---|
| `ApiError` (eigene Prüfungen: Regex, Level, Quelle, Zeitpunkt, Ganzzahl, Sitzung, fehlendes `project`) | Status und Code aus dem Fehler |
| `ProjectError` (Projektverwaltung) | 400 `invalid_param`, 404 `not_found`, 409 `name_taken`, `id_taken`, `port_in_use` und `port_released`; `details` des Fehlers (`held_by` bei `port_in_use`/`port_released`) landen als zusätzliche Felder im `error`-Objekt |
| `LinkError` | 409 für `port_not_connected`, `no_port_configured` und `port_released`, 404 für `not_found` (Projekt wurde gelöscht), sonst 500 `internal` |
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
  für Nicht-Zeilen-Ereignisse (`status`, `cleared`, `project_deleted`,
  `port_taken`; höchstens 100, darüber fallen nur die ältesten
  `status`-Einträge weg — `cleared`, `project_deleted` und `port_taken` nie). Das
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
   (der Cursor bleibt — die `id`s steigen global weiter), `port_taken`
   (`port`, `by`; die Verbindung bleibt offen) oder
   `project_deleted` mit anschließendem Close 1000; der Payload des Ereignisses
   (beim Umschlüsseln `moved_to`) wird in die Nachricht übernommen. Wurde das Projekt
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
   3. `manager.stop()` stoppt alle Links; alle Ports sind zu, auch während
      einer Freigabe.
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

- `Client(base_url, connect_timeout)` mit `get`/`post`/`patch`/`delete`, die
  den JSON-Body dekodiert zurückgeben; `get` und `post` nehmen Query-Parameter
  (z. B. `project`). `project_path(ref, suffix)` baut `/api/projects/{p}` mit
  URL-kodierter Projektangabe. `request_status` liefert wie `request`
  die Antwort, aber zusammen mit dem HTTP-Status `(status, body)` — so
  unterscheidet `init` ein neu angelegtes Projekt (201) von einem vorhandenen
  (200). Die Adresse kommt aus `DBGMON_URL`
  (Standard `http://127.0.0.1:3333`); `off` schaltet den Client ab.
- **Getrennte Timeouts:** Das Verbinden hat ein eigenes Timeout (Standard
  5 s, beim Flash-Hook 0,5 s), das Lesen ein anderes (Standard 30 s). Dafür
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

- **Exit-Codes:** `main` bildet `Unreachable` auf 3, `ApiError` auf 4,
  Strg+C auf 4 und `BrokenPipeError` auf 0 ab (stdout wird dann auf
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
  Query-Parameter `project` an die API. `status` und `release`/`flash` (mit
  `--port`) brauchen es nicht zwingend.
- **Projektbefehle:** `projects` listet, `project add`/`set`/`rm` rufen
  `POST`/`PATCH`/`DELETE /api/projects`; `project set` ohne Feld ist ein
  `UsageError`. `--id` ist ein Argumenttyp (`_uuid_arg`), der die kanonische
  UUID lokal prüft. `project add` und `init` rufen `POST` über `_post_project`
  (`request_status`); bei `name_taken` mit vorgegebener `id` ersetzt es die
  Meldung durch den Befehl `dbgmon project set NAME --id UUID`. `add` meldet
  ein vorhandenes Projekt (200) auf stderr und endet mit Exit 0.
  `--take-over` fügt dem Body `"take_over": true` hinzu (`_with_take_over`),
  `project set --no-port` setzt `"port": null`. Antwortet der Daemon mit
  `port_in_use`, ersetzt `_port_conflict` die Meldung durch den fertigen
  Befehl samt `--take-over` und das haltende Projekt aus `details["held_by"]`
  (Exit 4); `_report_taken` meldet ein übernommenes `taken_from` auf stderr.
  `project rm` und `clear` lesen das Projekt zuerst (`GET`),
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
  `PATCH` mit genau diesen Werten. `take_over` geht in beide Anfragen, denn
  `POST` ändert ein vorhandenes Projekt nie — die Übernahme für ein Projekt,
  das der Daemon schon kennt, übernimmt erst das `PATCH`. Die Datei entsteht vor der Anfrage; ist
  der Daemon nicht erreichbar, bleibt sie bestehen (Exit 3).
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
  `project_deleted` ist ein `ApiError` („project was deleted“, Exit 4).
- **`wait`:** Der HTTP-Lese-Timeout ist `--timeout` plus 15 s Reserve.
- **`flash`:** Ablauf nach dem Flash-Hook ([[spec_rest_port#Flash-Hook (Vertrag für Flash-Werkzeuge)]]):
  Der Flash-Port ist `--port`, sonst der per `GET` gelesene Port des Projekts
  aus der Projektangabe (`-p`, `DBGMON_PROJECT`, Projekt-Datei). `release` mit 0,5 s Verbindungs- und 15 s
  Lese-Timeout — mit `--port` nur mit Port, mit `-p` mit Projekt und Port;
  Fehler heißen „kein Monitor“ und werden nur gemeldet. Hat der Daemon
  freigegeben (Antwort mit Projekt-`id`), folgt Marker `flash start`; COMMAND
  (`subprocess.Popen` ohne Shell, aufgelöst mit `shutil.which`) läuft in
  jedem Fall. Im `finally`-Block stehen — nur nach erfolgreicher Freigabe —
  Marker `flash end rc=<code>` und `acquire` per Projekt-`id`. Bei Strg+C
  bekommt COMMAND 5 s Zeit, sich zu beenden, dann wird er beendet.
- **`serve`:** öffnet den Store, richtet die Projekte nach `--project`,
  `--port` und `--baud` ein (`_prepare_projects`: Projekt bei Bedarf anlegen,
  Port/Baud setzen, bei mehreren Projekten ohne `--project` ein Fehler,
  wenn `--port`/`--baud` kommen) und startet uvicorn (über
  `uvicorn.Server`) mit der App ([[arch_system#Lebenszyklus des Daemons]],
  Beenden: [[#Beenden]]).
- **`shutdown`:** `POST /api/shutdown` mit Anlass `CLI`, Ausgabe „Daemon is
  shutting down“.
