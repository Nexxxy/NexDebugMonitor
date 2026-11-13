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

`create_app(monitor, web_dir, on_shutdown=None)` baut die FastAPI-App; der
Server selbst läuft unter uvicorn auf `127.0.0.1`. `on_shutdown` ist der
Hook, mit dem `serve` nach `POST /api/shutdown` uvicorn beendet
([[#Beenden]]).

- **Lifespan:** bindet den Hub an die Event-Loop, registriert ihn als
  Listener des Monitors, startet den Monitor (im Threadpool) und stoppt ihn
  beim Beenden.
- **Endpunkte:** synchrone Funktionen (`def`) laufen im Threadpool;
  `GET /api/wait` und `WS /api/stream` sind `async` und lesen den Store über
  `run_in_threadpool`. Operationen, die den Port betreffen, gehen über den
  `Monitor` an den Link-Thread ([[arch_verbindung]]).
- **Statisches:** `GET /` liefert `web/index.html`, `/ui` das Verzeichnis
  `web/` ([[arch_ui]]).

### Fehlerbehandlung

Alle Fehler gehen durch Handler, die das Fehlerformat aus
[[spec_rest#Fehlerformat]] erzeugen:

| Quelle | Antwort |
|---|---|
| `ApiError` (eigene Prüfungen: Regex, Level, Quelle, Zeitpunkt, Ganzzahl, Sitzung) | Status und Code aus dem Fehler |
| `LinkError` | 409 für `port_not_connected` und `no_port_configured`, sonst 500 `internal` |
| `RequestValidationError` (FastAPI/Pydantic) | 400 `invalid_param` mit zusammengesetzter Meldung |
| Starlette-`HTTPException` | 404 `not_found`; ab 500 `internal`; jeder andere Status (z. B. 405) bleibt erhalten, Code `invalid_param` |
| unerwartete Ausnahme | 500 `internal` |

Regex-Parameter (`grep`, `pattern`, `fail`) werden vor der Abfrage kompiliert;
ein Fehler ist ein 400.

### `/api/lines`

Der Server liest `store.last_id` **vor** der Abfrage und begrenzt die
Treffer auf `id <= last_id` (`before` wird auf `last_id + 1` gedeckelt).
`last_id` in der Antwort ist genau dieser Wert, das Weiterlesen mit `after`
bleibt lückenlos.

### Hub und Wartende

Der `Hub` verbindet den Lese-Thread mit der Event-Loop:

- Der Monitor ruft `publish_threadsafe(kind, payload)` aus seinem Thread;
  der Hub schiebt per `loop.call_soon_threadsafe` einen Verteilungsschritt
  in die Loop.
- Jeder Wartende (`wait`, WebSocket) hat einen `Subscriber` mit einem
  `asyncio.Event` und — für Status-Nachrichten — einer kleinen Warteschlange
  (höchstens 100). Das Ereignis **weckt** nur; die Zeilen selbst kommen nicht
  über den Hub.
- Wartende lesen nach dem Wecken per Cursor aus dem Store:
  `scan_lines(filter, cursor, upto)` in Stapeln zu 1000 bis zur aktuellen
  `last_id`. Die Reihenfolge ist deshalb immer die der `id`, und es geht
  nichts verloren, auch wenn viele Ereignisse zugleich eintreffen.

### `wait`

Der Startpunkt ist `after`, sonst die aktuelle `last_id`. Gefiltert wird mit
`level`/`source` (Standardquellen `device` und `host`); je Zeile gilt: erst
`fail`/`fail_on_error` prüfen, dann `pattern`. Nach Match, Fail oder
Timeout liefert der Server `lines` ungefiltert vom Startpunkt bis zur
auslösenden Zeile (höchstens die neuesten 10000). Bricht ein Client das
Warten ab, läuft es serverseitig bis zum eigenen Timeout weiter (s.
[[todo]]).

### WebSocket `/api/stream`

1. Nach `accept` werden die Parameter geprüft; bei einem Fehler gehen eine
   `error`-Nachricht und Close 1008 hinaus.
2. Der Server sendet zuerst den aktuellen Status, setzt den Cursor auf
   `after` (ohne Angabe: aktuelle `last_id`) und liefert alle Zeilen bis zur
   aktuellen `last_id`, dann Status-Nachrichten, dann wartet er auf das
   nächste Ereignis.
3. Eine zweite Aufgabe liest `ws.receive()`, um Trennungen zu erkennen;
   eingehende Nachrichten werden ignoriert.
4. Sieht die Schleife `hub.closing`, sendet sie nach den noch offenen
   Zeilen und Status-Nachrichten `{"type": "shutdown"}` und schließt mit
   Close 1001.

### Beenden

`POST /api/shutdown` (Vertrag: [[spec_rest]]) läuft so ab:

1. Der Merker `app.state.shutting_down` wird gesetzt; ein zweiter Aufruf
   liefert nur die Antwort und tut nichts.
2. `Monitor.announce_shutdown` schreibt die `system`-Zeile.
3. Die Antwort geht hinaus; den Rest erledigt eine Starlette-`BackgroundTask`
   der Antwort, die erst nach dem Senden läuft:
   1. `Hub.close()` setzt `closing` und weckt alle Wartenden. `wait` endet
      mit `timeout`, jeder WebSocket liefert seine Restzeilen, sendet
      `shutdown` und schließt mit 1001. Wer sich während des Beendens neu
      anmeldet, sieht `closing` sofort.
   2. `Hub.drained(3 s)` wartet, bis keine Subscription mehr offen ist;
      sonst bleibt es bei einer Warnung im Log.
   3. `monitor.stop()` stoppt den Link; der Port ist zu, auch während einer
      Freigabe.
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

- `Client(base_url, connect_timeout)` mit `get`/`post`/`put`, die den
  JSON-Body dekodiert zurückgeben. Die Adresse kommt aus `DBGMON_URL`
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
- **Ausgabe:** Die Klasse `Output` schreibt Text oder JSON-Zeilen
  ([[spec_cli#Textformat]]). Farbe nur an einem Terminal ohne `NO_COLOR`;
  unter Windows wird dafür der VT-Modus der Konsole eingeschaltet. Die
  Streams ersetzen nicht darstellbare Zeichen, statt abzubrechen.
- **`tail -f`:** erst `GET /api/lines`, dann WebSocket (`websockets`, ohne
  Proxy) ab der `last_id` dieser Antwort. `recv` läuft mit 0,5 s Timeout,
  damit Strg+C unter Windows sofort greift. Verbindungsverlust ist
  `Unreachable` (Exit 3), eine `error`-Nachricht ein `ApiError`, die
  Nachricht `shutdown` ebenfalls ein `Unreachable` („Daemon wurde beendet“).
- **`wait`:** Der HTTP-Lese-Timeout ist `--timeout` plus 15 s Reserve.
- **`flash`:** Ablauf nach dem Flash-Hook ([[spec_rest#Flash-Hook (Vertrag für Flash-Werkzeuge)]]):
  `release` mit 0,5 s Verbindungs- und 15 s Lese-Timeout; Fehler heißen
  „kein Monitor“ und werden nur gemeldet. Dann Marker `flash start`, BEFEHL
  (`subprocess.Popen` ohne Shell, aufgelöst mit `shutil.which`), im
  `finally`-Block Marker `flash end rc=<code>` und — nur wenn `release`
  `true` lieferte — `acquire`. Bei Strg+C bekommt BEFEHL 5 s Zeit, sich zu
  beenden, dann wird er beendet.
- **`serve`:** öffnet den Store, schreibt `--port`/`--baud` in die
  Konfiguration, liest sie zurück und startet uvicorn (über
  `uvicorn.Server`) mit der App ([[arch_system#Lebenszyklus des Daemons]],
  Beenden: [[#Beenden]]).
- **`shutdown`:** `POST /api/shutdown` mit Anlass `CLI`, Ausgabe „Daemon wird
  beendet“.
