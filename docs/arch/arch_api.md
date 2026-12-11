---
type: arch
topic: api
status: aktuell
---

# REST-Server, HTTP-Client und CLI

Ist-Stand: wie `server.py` die API bereitstellt und wie `client.py` und
`cli.py` sie nutzen. Die verbindlichen Verträge stehen in [[spec_rest]] und
[[spec_cli]]; Überblick über die Module in [[arch_system]].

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

### Projektverwaltung

`projects.py` kapselt alles, was die Projektmenge betrifft; `server.py` ruft
nur dessen Methoden auf (`/api/projects*`).

- **Anlegen:** Name, Port und Baudrate werden geprüft (Namen und Ports von
  Leerraum befreit; Namen 1–40 Zeichen, ohne Steuerzeichen, nicht
  UUID-förmig; Baudrate positive Ganzzahl). Namenskonflikte
  (ohne Beachtung der Schreibweise) liefern `name_taken`, ein bereits in einem
  anderen Projekt konfigurierter Port `port_in_use` (URL-Ports mit `://`
  sind ausgenommen). Läuft der Daemon, startet der neue `Monitor` sofort.
- **Ändern:** Umbenennen berührt die Verbindung nicht. Port oder Baudrate
  gehen an `Monitor.configure`: speichern, dann den Link neu konfigurieren
  (er öffnet neu, neue `connect`-Sitzung).
- **Löschen:** `Monitor.close()` stoppt den Link und markiert den Monitor als
  geschlossen — danach schreibt er keine Zeilen mehr, und jede Operation
  darauf endet mit `not_found`. Dann entfernt der Manager das Projekt und löscht
  es samt Zeilen und Sitzungen aus dem Store; zuletzt geht das Ereignis
  `project_deleted` hinaus.
- **Clear:** `ProjectManager.clear` ruft `Monitor.clear` ([[arch_protokoll#Clear]])
  und liefert Anzahlen und Projekt-Objekt.
- **Ereignisse:** Der Manager hängt sich als Listener an jeden Monitor und
  veröffentlicht `(project_id, kind, payload)` mit `kind` `line`, `status`,
  `cleared` oder `project_deleted`; Listener werden im auslösenden Thread
  aufgerufen und dürfen nicht blockieren.
- **Port-Nutzer:** `port_users()` liefert die geöffneten Ports (ohne
  Beachtung der Schreibweise) mit dem Namen des Projekts; `GET /api/ports`
  setzt daraus `in_use`/`used_by`.

### Fehlerbehandlung

Alle Fehler gehen durch Handler, die das Fehlerformat aus
[[spec_rest#Fehlerformat]] erzeugen:

| Quelle | Antwort |
|---|---|
| `ApiError` (eigene Prüfungen: Regex, Level, Quelle, Zeitpunkt, Ganzzahl, Sitzung, fehlendes `project`) | Status und Code aus dem Fehler |
| `ProjectError` (Projektverwaltung) | 400 `invalid_param`, 404 `not_found`, 409 `name_taken` und `port_in_use` |
| `LinkError` | 409 für `port_not_connected` und `no_port_configured`, 404 für `not_found` (Projekt wurde gelöscht), sonst 500 `internal` |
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
  für Nicht-Zeilen-Ereignisse (`status`, `cleared`, `project_deleted`;
  höchstens 100, darüber fallen die ältesten `status`-Einträge weg). Das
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
während des Wartens gelöscht, endet der Aufruf wie beim Beenden des Daemons
mit `timeout`. Bricht ein Client das Warten ab, läuft es serverseitig bis zum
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
   (der Cursor bleibt — die `id`s steigen global weiter) oder
   `project_deleted` mit anschließendem Close 1000. Wurde das Projekt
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
   `system`-Zeile „Daemon wird beendet (<Anlass>)“ schreiben.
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
  URL-kodierter Projektangabe. Die Adresse kommt aus `DBGMON_URL`
  (Standard `http://127.0.0.1:3333`); `off` schaltet den Client ab.
- **Getrennte Timeouts:** Das Verbinden hat ein eigenes Timeout (Standard
  5 s, beim Flash-Hook 0,5 s), das Lesen ein anderes (Standard 30 s). Dafür
  gibt es eine eigene `HTTPConnection`-Unterklasse, die für den
  Socket-Aufbau das Verbindungs-Timeout nutzt und danach auf das
  Lese-Timeout umstellt.
- **Kein Proxy:** Der Opener läuft mit leerem `ProxyHandler`; der Daemon
  lauscht lokal, System-Proxys dürfen nicht dazwischen.
- **Fehler:** HTTP-Fehler werden zu `ApiError(status, code, message)` aus dem
  Fehlerformat (ohne lesbaren Body `http_error`); Verbindungsfehler,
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
  projektbezogenen Unterbefehl (gleiche Technik wie `--json`); die Vorgabe
  kommt aus `DBGMON_PROJECT`. Der Handler verlangt das Projekt über
  `_require_project`: Fehlt es, endet der Befehl mit Exit 4 (`UsageError`) und
  einer Meldung, die `-p` und `DBGMON_PROJECT` nennt und die Projekte des
  Daemons tabellarisch auflistet (ist der Daemon nicht erreichbar, nur die
  Meldung). Das Projekt geht als Query-Parameter `project` an die API.
  `status` und `release`/`flash` (mit `--port`) brauchen es nicht zwingend.
- **Projektbefehle:** `projects` listet, `project add`/`set`/`rm` rufen
  `POST`/`PATCH`/`DELETE /api/projects`; `project set` ohne Feld ist ein
  `UsageError`. `project rm` und `clear` lesen das Projekt zuerst (`GET`),
  fragen auf stderr nach (`_confirm`; ohne Terminal und ohne `--yes` keine
  Bestätigung, Exit 4) und rufen dann mit der Projekt-`id` auf.
- **Ausgabe:** Die Klasse `Output` schreibt Text oder JSON-Zeilen
  ([[spec_cli#Textformat]]). Farbe nur an einem Terminal ohne `NO_COLOR`;
  unter Windows wird dafür der VT-Modus der Konsole eingeschaltet. Die
  Streams ersetzen nicht darstellbare Zeichen, statt abzubrechen.
- **`tail -f`:** erst `GET /api/lines`, dann WebSocket (`websockets`, ohne
  Proxy) ab der `last_id` dieser Antwort. `recv` läuft mit 0,5 s Timeout,
  damit Strg+C unter Windows sofort greift. Verbindungsverlust ist
  `Unreachable` (Exit 3), eine `error`-Nachricht ein `ApiError`, die
  Nachricht `shutdown` ebenfalls ein `Unreachable` („Daemon wurde beendet“).
  `cleared` gibt einen Hinweis auf stderr aus und der Strom läuft weiter;
  `project_deleted` ist ein `ApiError` („Projekt wurde gelöscht“, Exit 4).
- **`wait`:** Der HTTP-Lese-Timeout ist `--timeout` plus 15 s Reserve.
- **`flash`:** Ablauf nach dem Flash-Hook ([[spec_rest#Flash-Hook (Vertrag für Flash-Werkzeuge)]]):
  Der Flash-Port ist `--port`, sonst der per `GET` gelesene Port des Projekts
  aus `-p`/`DBGMON_PROJECT`. `release` mit 0,5 s Verbindungs- und 15 s
  Lese-Timeout — mit `--port` nur mit Port, mit `-p` mit Projekt und Port;
  Fehler heißen „kein Monitor“ und werden nur gemeldet. Hat der Daemon
  freigegeben (Antwort mit Projekt-`id`), folgt Marker `flash start`; BEFEHL
  (`subprocess.Popen` ohne Shell, aufgelöst mit `shutil.which`) läuft in
  jedem Fall. Im `finally`-Block stehen — nur nach erfolgreicher Freigabe —
  Marker `flash end rc=<code>` und `acquire` per Projekt-`id`. Bei Strg+C
  bekommt BEFEHL 5 s Zeit, sich zu beenden, dann wird er beendet.
- **`serve`:** öffnet den Store, richtet die Projekte nach `--project`,
  `--port` und `--baud` ein (`_prepare_projects`: Projekt bei Bedarf anlegen,
  Port/Baud setzen, bei mehreren Projekten ohne `--project` ein Fehler,
  wenn `--port`/`--baud` kommen) und startet uvicorn (über
  `uvicorn.Server`) mit der App ([[arch_system#Lebenszyklus des Daemons]],
  Beenden: [[#Beenden]]).
- **`shutdown`:** `POST /api/shutdown` mit Anlass `CLI`, Ausgabe „Daemon wird
  beendet“.
