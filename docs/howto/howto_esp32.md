---
type: howto
topic: api
status: aktuell
---

# Mitlesen, Warten und Flashen aus einem Firmware-Projekt

Entwurf (Task M8 in [[plan_mvp]]): so nutzt ein Modell oder Skript im
ESP32-Projekt den laufenden debugMonitor. Imperativ, ausführbar — die
Verträge stehen in [[spec_rest]] und [[spec_cli]], den Daemon startest du
nach [[howto_betrieb]].

## Voraussetzungen

- Der Daemon läuft auf `http://127.0.0.1:3333` (andere Adresse:
  Umgebungsvariable `DBGMON_URL`).
- Für die CLI aus dem Firmware-Projekt: `uv` im `PATH`. Aufruf von dort:

  ```sh
  uv run --project D:\projekte\arduino\debugMonitor dbgmon <befehl>
  ```

  Im Folgenden steht `dbgmon` für diesen Aufruf. Alternativ reicht
  `curl.exe`; die Beispiele zeigen beides.
- Der Daemon verwaltet **Projekte** (je ein Board an einem COM-Port). Jeder
  projektbezogene Befehl braucht eines: `-p NAME` (vor oder nach dem Befehl)
  oder die Umgebungsvariable `DBGMON_PROJECT`; bei `curl.exe` der
  Query-Parameter `project=NAME`. Die Beispiele unten setzen
  `DBGMON_PROJECT=wetter` voraus (`dbgmon projects` listet die vorhandenen
  Projekte).

## 1. Prüfen, ob der Monitor läuft

```sh
curl.exe -s --max-time 2 http://127.0.0.1:3333/api/status
dbgmon status                                    # Tabelle aller Projekte
```

Kommt keine Antwort, arbeite ohne Monitor weiter (nicht selbst starten, der
Nutzer startet ihn). Mit Antwort listet `projects` alle Projekte; `state` und
`port` zeigen je Projekt, ob das Board verbunden ist; `state` ist
`connected`, `connecting` oder `released`.

## 2. Mitlesen

```sh
dbgmon tail -n 50                                # die letzten 50 Zeilen
dbgmon lines --session current --level warn      # Warnungen und Fehler der laufenden Sitzung
dbgmon lines --grep "MQTT" --last 100
dbgmon -p wetter tail -n 50                      # Projekt ohne Umgebungsvariable
curl.exe -s "http://127.0.0.1:3333/api/lines?project=wetter&session=current&level=warn&last=50"
```

Mit `--json` (vor oder nach dem Befehl) liefert die CLI JSON, eine Zeile je
Datensatz. `dbgmon tail -f` liest live weiter und endet mit Strg+C.

## 3. Eine Stelle markieren und ab dort lesen

Schreibe einen Marker, bevor du etwas auslöst; seine `id` ist der Startpunkt
für spätere Abfragen:

```sh
dbgmon --json mark "Test WLAN startet"           # Antwort enthält "line": {"id": 4711, ...}
dbgmon lines --after 4711
```

## 4. Auf eine Ausgabe warten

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

Wird das Projekt während des Wartens gelöscht, endet `wait` mit `timeout`.

## 5. Flashen

Flash-Werkzeuge brauchen den COM-Port exklusiv. `dbgmon flash` gibt ihn
dafür frei und holt ihn danach immer zurück:

```sh
dbgmon flash --port COM3 -- <Flash-Befehl mit Argumenten>
dbgmon flash -p wetter -- <Flash-Befehl mit Argumenten>   # Port des Projekts
```

- `--port` gibt das Projekt frei, das genau diesen Port konfiguriert hat — so
  trennt ein Flash auf einem anderen Port nie die Verbindung eines
  Projekts. Mit `--port` brauchst du kein Projekt; ein `-p` bzw.
  `DBGMON_PROJECT` wird dann ignoriert.
- Ohne `--port` nimmt `flash` den konfigurierten Port des Projekts aus `-p`
  bzw. `DBGMON_PROJECT`. Fehlt beides, endet es mit Exit 4.
- Läuft kein Monitor oder hat kein Projekt den Port, wird der Befehl trotzdem
  ausgeführt (mit Hinweis).
- Der Exit-Code ist der des Flash-Befehls; hat der Daemon freigegeben, stehen
  vor und nach dem Befehl die Marker `flash start` und `flash end rc=<code>`
  in der History des freigegebenen Projekts.
- Ein Flash-Skript, das den Monitor selbst einbindet, folgt dem
  [[spec_rest#Flash-Hook (Vertrag für Flash-Werkzeuge)]]. Die Anpassung des
  Flash-Skripts im ESP32-Projekt ist ein eigener Task (M10 in
  [[plan_mvp]]).

Von Hand gehen dieselben Schritte so:

```sh
curl.exe -s -X POST http://127.0.0.1:3333/api/port/release -H "Content-Type: application/json" -d "{\"port\":\"COM3\",\"timeout_s\":120}"
# … flashen …
curl.exe -s -X POST "http://127.0.0.1:3333/api/port/acquire?project=<id aus der release-Antwort>"
```

Die `release`-Antwort nennt in `project` die `id` des freigegebenen Projekts
(`released: false`: kein Projekt hat diesen Port, dann entfällt `acquire`).
Bricht das Flashen ab, holt der Daemon den Port nach Ablauf der Freigabe
selbst zurück.

## 6. Board zurücksetzen und Start abwarten

```sh
dbgmon reset
dbgmon wait "setup done" --timeout 30 --fail-on-error
```

`reset` löst über RTS einen Neustart aus (nur im Zustand `connected`) und
beginnt damit eine neue Sitzung des Projekts; `dbgmon sessions --last 3` zeigt
deren Grund.

## 7. Verlauf löschen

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

- Zuerst prüfen: `curl.exe -s --max-time 2 http://127.0.0.1:3333/api/status`.
  Keine Antwort → ohne Monitor weiterarbeiten.
- Projekt: `-p <name>` oder Umgebungsvariable `DBGMON_PROJECT` (alle
  projektbezogenen Befehle; `dbgmon projects` listet sie).
- Logs lesen: `dbgmon tail -n 50`, gezielt `dbgmon lines --session current --level warn`.
- Auf Ausgaben warten: `dbgmon wait "<Regex>" --timeout 20 --fail-on-error`
  (Exit 0 Treffer, 1 Timeout, 2 Fehlschlag).
- Flashen: `dbgmon flash --port COMx -- <Flash-Befehl>` gibt den Port frei und
  holt ihn zurück.
- Verlauf löschen (`dbgmon clear --yes`) nur auf Wunsch des Nutzers.
- `dbgmon` = `uv run --project D:\projekte\arduino\debugMonitor dbgmon`.
```

## Wenn etwas schiefgeht

- **`dbgmon` meldet Exit 3:** Der Daemon läuft nicht oder unter anderer
  Adresse (`DBGMON_URL`) — [[howto_betrieb]].
- **`dbgmon` meldet „kein Projekt angegeben“ (Exit 4):** `-p NAME` angeben
  oder `DBGMON_PROJECT` setzen; die Meldung listet die Projekte. Ein
  unbekanntes Projekt ist ein 404 `not_found`.
- **`send`/`reset` melden 409 `port_not_connected`:** Der Port ist
  freigegeben oder belegt; `dbgmon status -p <projekt>` zeigt den Zustand,
  `dbgmon acquire -p <projekt>` holt den Port zurück.
- **Zeilen ohne Level:** Das Board gibt mit `Serial.print` aus, nicht über
  die Lib-Kanäle; sie erscheinen als `raw` ([[spec_protokoll]]).
