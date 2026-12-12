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

  Im eingerichteten Firmware-Repo ([[#1. Projekt einrichten]]) brauchst du
  daher weder `-p` noch `DBGMON_PROJECT`. Bei `curl.exe` gibt es nur den
  Query-Parameter `project=NAME` (oder `project=<id>`). Die Beispiele unten
  setzen ein eingerichtetes Repo voraus; `dbgmon projects` listet die
  vorhandenen Projekte.

## 1. Projekt einrichten

Einmalig, im Firmware-Repo, bei laufendem Daemon:

```sh
cd D:\projekte\arduino\ESP32_NodeMCU            # Wurzel des Firmware-Repos
dbgmon init wetter --port COM3                  # NAME wetter, Port COM3 (nur im Daemon)
git add .dbgmon.json
```

`init` legt `.dbgmon.json` im aktuellen Verzeichnis an (ohne `NAME`: mit dem
Namen des Verzeichnisses) und stellt das Projekt im Daemon sicher. Die Datei
enthält nur `id` und `name`:

```json
{
  "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33",
  "name": "wetter"
}
```

- **Checke die Datei ein.** Sie trägt die Projekt-`id`, die jeder Rechner
  mit eigenem Daemon für dieses Firmware-Projekt verwendet ([[#2. Zweiter PC]]).
  Den COM-Port enthält sie bewusst nicht — er ist je Rechner verschieden und
  steht nur im Daemon.
- **Die `id` entsteht beim ersten `init`** (zufällige UUID) und wird in der
  Datei gespeichert; der Daemon übernimmt sie als `id` des Projekts. Die `id`
  eines vorhandenen Projekts schreibst du stattdessen von Hand in die Datei
  (`dbgmon projects` zeigt sie; `name` ist dessen Name) — `init` stellt dann
  nur noch sicher, dass der Daemon es kennt. Soll ein neues Projekt eine
  vorgegebene `id` bekommen: `dbgmon project add wetter --id <uuid> --port COM3`.
- **`init` ist wiederholbar.** Gibt es das Projekt mit dieser `id` schon,
  bleibt es unverändert (Zeile „Daemon: project already existed“). Gibst du `--port`
  oder `--baud` an, trägt `init` sie beim vorhandenen Projekt nach, z. B.
  nach einem Portwechsel: `dbgmon init --port COM5`. Hält ein anderes Projekt
  den Port, siehe [[#3. Board war vorher ein anderes Projekt]]. Ein `NAME`, der vom
  `name` der Datei abweicht, ist ein Fehler (Exit 4); die Datei überschreibt
  `init` nie.
- Läuft der Daemon nicht, legt `init` die Datei trotzdem an, meldet ihren
  Pfad und endet mit Exit 3. Starte den Daemon und führe `dbgmon init` erneut
  aus.

Mit `curl.exe` entspricht dem ein `POST` mit `id` — idempotent: Status `201`,
wenn das Projekt neu entstand, `200` (unverändert), wenn es die `id` schon
gab:

```sh
curl.exe -s -w "\nHTTP %{http_code}\n" -X POST http://127.0.0.1:3333/api/projects -H "Content-Type: application/json" -d "{\"id\":\"6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33\",\"name\":\"wetter\",\"port\":\"COM3\"}"
```

## 2. Zweiter PC

Dasselbe Firmware-Projekt läuft auf einem weiteren Rechner mit eigenem Daemon
und eigener History — nur die Projekt-`id` ist gemeinsam:

1. Klone das Repo; `.dbgmon.json` ist dabei.
2. Starte den Daemon ([[howto_betrieb]]).
3. Führe im Repo `dbgmon init --port COMy` aus (der Port dieses Rechners).

Gibt es auf dem Daemon dieses Rechners noch kein Projekt mit dieser `id` oder
diesem Namen, entsteht es mit der `id` aus der Datei — fertig.

Hat der Daemon schon ein **gleichnamiges Projekt mit anderer `id`** (frühere
Nutzung, oder das Projekt `default` aus der Migration einer älteren
Datenbank), endet `init` mit Exit 4 und der Meldung `name_taken`. Stelle das
vorhandene Projekt auf die `id` aus der Datei um; Zeilen und Sitzungen
bleiben dabei erhalten:

```sh
dbgmon project set wetter --id 6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33
dbgmon project set default --id 6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33 --name wetter   # Projekt „default“ übernehmen
dbgmon init --port COMy                         # danach wie gewohnt
```

Das Umschlüsseln öffnet den Port des Projekts neu (neue Sitzung, eine
laufende Freigabe endet); ein offenes `dbgmon tail -f` oder die Web-UI
wechseln selbst auf die neue `id`. Per `curl.exe`:

```sh
curl.exe -s -X PATCH http://127.0.0.1:3333/api/projects/wetter -H "Content-Type: application/json" -d "{\"id\":\"6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33\"}"
```

Die Web-UI zeigt die `id` im Dialog „Edit project <name>“ (Knopf „Copy“); beim
Anlegen kannst du dort eine `id` vorgeben. Die Histories der Rechner
gleichen sich nicht ab.

## 3. Board war vorher ein anderes Projekt

Ein Board wechselt das Firmware-Projekt (neues Repo, eigene `.dbgmon.json`),
der COM-Port bleibt. Der Daemon kennt den Port aber noch beim alten Projekt,
und ein Port gehört höchstens einem Projekt. Das neue Projekt muss ihn
**übernehmen**:

```sh
cd D:\projekte\arduino\<neues-firmware-repo>
dbgmon init --port COM3 --take-over                  # Projekt entsteht neu oder gab es schon
dbgmon project set pet-hwtest --port COM3 --take-over   # gleichwertig, für ein Projekt, das der Daemon schon kennt
```

Du musst das alte Projekt dafür nicht kennen. Ohne `--take-over` ändert sich
nichts: Der Befehl endet mit Exit 4 und nennt das haltende Projekt samt
fertigem Befehl, etwa:

```text
dbgmon: error: Port COM3 is already configured in project PV-EINK — take it over with: dbgmon init --port COM3 --take-over
```

Was bei der Übernahme passiert:

- Das alte Projekt schließt den Port und schreibt in seine History die Zeile
  „Port COM3 handed over to project <neu>“. Es steht danach im Zustand
  `no_port` (ohne Port, ohne Wiederholungen), seine laufende Sitzung endet
  mit dem Grund `port_taken` (`dbgmon sessions -p <alt>` zeigt ihn in
  Klammern hinter dem Ende). Zeilen, Sitzungen und Baudrate bleiben erhalten.
- Das neue Projekt schreibt „Port COM3 taken over from project <alt>“, öffnet
  den Port und beginnt eine neue Sitzung. Die CLI meldet die Übernahme auf
  stderr. Lässt sich der Port nicht öffnen (z. B. hält ihn ein anderes
  Programm), steht das neue Projekt auf `connecting`; die Zuordnung bleibt
  trotzdem umgezogen.
- Zeigt eine offene Web-UI gerade das alte Projekt, bietet sie per Popup den
  Wechsel zum neuen an ([[howto_betrieb#Port entfernen und übernehmen]]).
- Das alte Projekt bekommt den Port später mit
  `dbgmon project set <alt> --port COM3 --take-over` zurück.

**Übernimm nur, wenn das alte Projekt den Port nicht mehr braucht:** Die
Übernahme trennt dessen Verbindung. Frage vorher den Nutzer, wenn du nicht
sicher bist, ob dort noch jemand mitliest. Soll das alte Projekt den Port von
sich aus abgeben, entferne ihn dort und lege ihn ohne Flag am neuen an:

```sh
dbgmon project set PV-EINK --no-port                 # altes Projekt: no_port
dbgmon init --port COM3
```

Per `curl.exe` entspricht dem ein `PATCH` mit `take_over` bzw.
`"port": null`:

```sh
curl.exe -s -X PATCH http://127.0.0.1:3333/api/projects/pet-hwtest -H "Content-Type: application/json" -d "{\"port\":\"COM3\",\"take_over\":true}"
```

**Läuft auf dem alten Projekt gerade ein Flash**, ist sein Port
`released`. Die Übernahme endet dann mit 409 `port_released` (CLI: Exit 4,
Meldung mit dem Projektnamen) und ändert nichts, damit der Flash nicht
abbricht. Warte, bis er fertig ist (das Flash-Werkzeug holt den Port zurück),
und wiederhole den Befehl. In der Web-UI fragt der Dialog bei belegtem Port
„COM3 belongs to X. Take over?“; „Edit project“ und „Apply“ in der
Steuerleiste verhalten sich gleich.

## 4. Prüfen, ob der Monitor läuft

```sh
curl.exe -s --max-time 2 "http://127.0.0.1:3333/api/handshake?version=0.3.0"   # oder: dbgmon handshake --known 0.3.0
dbgmon status                                    # Projekt aus .dbgmon.json; ohne Datei: Tabelle aller Projekte
```

Kommt keine Antwort, arbeite ohne Monitor weiter (nicht selbst starten, der
Nutzer startet ihn). `spec_changed: true`: Spec durchsehen und Lib-Kopie
prüfen ([[howto_api]], [[spec_lib]]), bevor du weiterarbeitest. `dbgmon status` listet in `projects` alle
Projekte; `state` und `port` zeigen je Projekt, ob das Board verbunden ist;
`state` ist `connected`, `connecting`, `released` oder `no_port`.

## 5. Mitlesen

```sh
dbgmon tail -n 50                                # die letzten 50 Zeilen
dbgmon lines --session current --level warn      # Warnungen und Fehler der laufenden Sitzung
dbgmon lines --grep "MQTT" --last 100
dbgmon -p wetter tail -n 50                      # anderes Projekt als das der Datei
curl.exe -s "http://127.0.0.1:3333/api/lines?project=wetter&session=current&level=warn&last=50"
```

Mit `--json` (vor oder nach dem Befehl) liefert die CLI JSON, eine Zeile je
Datensatz. `dbgmon tail -f` liest live weiter und endet mit Strg+C.

## 6. Eine Stelle markieren und ab dort lesen

Schreibe einen Marker, bevor du etwas auslöst; seine `id` ist der Startpunkt
für spätere Abfragen:

```sh
dbgmon --json mark "Test WLAN startet"           # Antwort enthält "line": {"id": 4711, ...}
dbgmon lines --after 4711
```

## 7. Auf eine Ausgabe warten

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

## 8. Flashen

Flash-Werkzeuge brauchen den COM-Port exklusiv. `dbgmon flash` gibt ihn
dafür frei und holt ihn danach immer zurück:

```sh
dbgmon flash --port COM3 -- <Flash-Befehl mit Argumenten>
dbgmon flash -- <Flash-Befehl mit Argumenten>             # Port des Projekts (Projekt-Datei, -p, DBGMON_PROJECT)
```

- `--port` gibt das Projekt frei, das genau diesen Port konfiguriert hat — so
  trennt ein Flash auf einem anderen Port nie die Verbindung eines
  Projekts. Mit `--port` brauchst du kein Projekt; ein `-p`, `DBGMON_PROJECT`
  bzw. die Projekt-Datei wird dann ignoriert.
- Ohne `--port` nimmt `flash` den konfigurierten Port des Projekts aus der
  Projektauswahl (`-p`, `DBGMON_PROJECT`, `.dbgmon.json`). Fehlt jede Quelle,
  endet es mit Exit 4.
- Läuft kein Monitor oder hat kein Projekt den Port, wird der Befehl trotzdem
  ausgeführt (mit Hinweis).
- Der Exit-Code ist der des Flash-Befehls; hat der Daemon freigegeben, stehen
  vor und nach dem Befehl die Marker `flash start` und `flash end rc=<code>`
  in der History des freigegebenen Projekts.
- Ein Flash-Skript, das den Monitor selbst einbindet, folgt dem
  [[spec_rest_port#Flash-Hook (Vertrag für Flash-Werkzeuge)]]. Die Anpassung des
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

## 9. Board zurücksetzen und Start abwarten

```sh
dbgmon reset
dbgmon wait "setup done" --timeout 30 --fail-on-error
```

`reset` löst über RTS einen Neustart aus (nur im Zustand `connected`) und
beginnt damit eine neue Sitzung des Projekts; `dbgmon sessions --last 3` zeigt
deren Grund.

## 10. Verlauf löschen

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

- Zuerst Handshake: `curl.exe -s --max-time 2 "http://127.0.0.1:3333/api/handshake?version=0.3.0"`.
  Keine Antwort → ohne Monitor weiterarbeiten.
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
- Einrichtung (einmal je Rechner, Daemon muss laufen): `dbgmon init --port COMx`.
  Fehlt `.dbgmon.json` noch, legt `init NAME --port COMx` sie an (danach
  einchecken).
- Meldet ein Befehl „no project given“ oder 404 `not_found` mit dem
  Hinweis auf `dbgmon init`: Der Daemon kennt das Projekt nicht →
  `dbgmon init --port COMx`. Meldet `init` `name_taken`, gibt es ein gleichnamiges
  Projekt mit anderer `id`: `dbgmon project set <name> --id <id aus .dbgmon.json>`
  (History bleibt erhalten) — nur nach Rückfrage beim Nutzer.
- Meldet `init` (oder `project set`) Exit 4 mit „Port COMx is already
  configured in project …“, hat ein anderes Projekt den Port. Die Übernahme
  (`--take-over`) trennt dessen Verbindung — **nur nach Rückfrage beim
  Nutzer**. `port_released`: dort läuft ein Flash, später wiederholen.
- Logs lesen: `dbgmon tail -n 50`, gezielt `dbgmon lines --session current --level warn`.
- Auf Ausgaben warten: `dbgmon wait "<Regex>" --timeout 20 --fail-on-error`
  (Exit 0 Treffer, 1 Timeout, 2 Fehlschlag).
- Flashen: `dbgmon flash --port COMx -- <Flash-Befehl>` gibt den Port frei und
  holt ihn zurück.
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
  `dbgmon init` ein ([[#1. Projekt einrichten]]) oder gib `-p NAME` an; die
  Meldung listet die Projekte. Ein unbekanntes Projekt ist ein 404
  `not_found`.
- **404 `not_found` mit Hinweis auf `dbgmon init`:** Die `id` aus
  `.dbgmon.json` ist dem Daemon unbekannt (neuer Rechner, andere Datenbank,
  Projekt gelöscht). Führe `dbgmon init --port COMx` aus; es legt das
  Projekt mit dieser `id` an.
- **`dbgmon init` meldet `name_taken` (Exit 4):** Der Daemon hat ein
  gleichnamiges Projekt mit anderer `id`. Die Meldung nennt den Befehl
  `dbgmon project set <name> --id <uuid>`; er stellt das Projekt samt
  History auf die `id` der Datei um ([[#2. Zweiter PC]]). Willst du das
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
- **`dbgmon init`, `project add` oder `project set` melden `port_in_use`
  (Exit 4):** Ein anderes Projekt hat den Port konfiguriert (die Meldung
  nennt es). Gehört der Port jetzt zu diesem Projekt, wiederhole den Befehl
  mit `--take-over` ([[#3. Board war vorher ein anderes Projekt]]); sonst
  nimm einen anderen Port.
- **Meldung `port_released` (Exit 4) bei `--take-over`:** Das Projekt, das den
  Port hält, hat ihn gerade freigegeben (Flash läuft). Warte, bis er wieder
  geöffnet ist (`dbgmon status -p <alt>`), und wiederhole den Befehl.
- **`send`/`reset` melden 409 `port_not_connected`:** Der Port ist
  freigegeben oder belegt, oder das Projekt hat keinen Port (`no_port`);
  `dbgmon status` zeigt den Zustand, `dbgmon acquire` holt einen
  freigegebenen Port zurück, einen fehlenden setzt `dbgmon project set <name>
  --port COMx`.
- **`acquire`/`release` melden 409 `no_port_configured`:** Das Projekt hat
  keinen Port (Zustand `no_port`), z. B. weil ein anderes Projekt ihn
  übernommen hat. Setze ihn mit `dbgmon init --port COMx` bzw.
  `dbgmon project set <name> --port COMx`.
- **Zeilen ohne Level:** Das Board gibt mit `Serial.print` aus, nicht über
  die Lib-Kanäle; sie erscheinen als `raw` ([[spec_protokoll]]).
