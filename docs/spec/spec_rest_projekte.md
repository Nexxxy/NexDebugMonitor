---
type: spec
topic: api
status: aktuell
teil_von: spec_rest
---

# REST: Projektverwaltung

Teil der REST-Referenz ([[spec_rest]]: Allgemeines, Fehlerformat,
Datenobjekte). Endpunkte `/api/projects*`: Projekte anlegen, ändern (auch
Umschlüsseln auf eine andere `id`, Port entfernen, Port von einem anderen
Projekt übernehmen), löschen und ihren Verlauf leeren.

Daemonweit, ohne `project`-Parameter. `{p}` ist die `id` oder der `name`
des Projekts. Ein Name mit `/` lässt sich im Pfad nicht ansprechen (404
`not_found`); dort gilt nur die `id`. Als Query-Parameter `project` geht auch
ein solcher Name.

Namen und Ports werden vor dem Prüfen von Leerraum am Anfang und Ende
befreit und so gespeichert; ein Name nur aus Leerraum ist ein 400
`invalid_param`.

| Endpunkt | Wirkung |
|---|---|
| `GET /api/projects` | `{ "projects": [ /* Project … */ ] }`, nach `created` sortiert |
| `POST /api/projects` | Projekt anlegen (die Verbindung startet sofort); mit `id` idempotent: ein vorhandenes Projekt mit dieser `id` bleibt unverändert |
| `GET /api/projects/{p}` | ein `Project` |
| `PATCH /api/projects/{p}` | Name, Port, Baudrate oder `id` ändern, Port entfernen |
| `DELETE /api/projects/{p}` | Projekt samt Zeilen und Sitzungen löschen |
| `POST /api/projects/{p}/clear` | Zeilen und Sitzungen des Projekts löschen |

## `POST /api/projects`

**Request:** `{ "name": "wetterstation", "port": "COM3", "baud": 115200, "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "take_over": false }` —
`name` ist Pflicht, `port`, `baud`, `id` und `take_over` sind optional. Ohne
`port` (fehlt oder `null`) steht das Projekt im Zustand `no_port`; `baud`
ist ohne Angabe `115200` und muss eine positive Ganzzahl sein. `id` muss
eine UUID in kanonischer Form mit Bindestrichen sein (36 Zeichen,
8-4-4-4-12 Hex-Ziffern); Groß- und Kleinschreibung sind egal, gespeichert
wird sie kleingeschrieben. `take_over: true` übernimmt den Port von einem
anderen Projekt ([[#Port-Übernahme (take_over)]]); Standard `false`. Läuft
der Daemon, schreibt das neue Projekt die `system`-Zeile „Project created,
port … at … baud“ (ohne Port: „Project created, no port configured“)
und beginnt den Verbindungsaufbau.

| Fall | Ergebnis |
|---|---|
| ohne `id` | der Daemon erzeugt eine UUID (Version 4) — 201 |
| `id` gegeben, ein Projekt mit dieser `id` gibt es schon | **200** mit dem vorhandenen `Project`, **unverändert**: `name`, `port` und `baud` des Requests werden nicht übernommen, `take_over` wirkt nicht (`taken_from` ist `null`), es entstehen keine Zeile und kein Verbindungsaufbau |
| `id` gegeben und neu, `name` gehört einem anderen Projekt | 409 `name_taken`; die Meldung nennt die `id` des vorhandenen Projekts und den Weg, es per `PATCH /api/projects/{p}` mit `{"id": "…"}` auf die gewünschte `id` umzustellen |
| `id` gegeben und neu, Name frei | Projekt mit dieser `id` anlegen — 201 |

Mit `id` ist der Aufruf damit ein idempotentes „sicherstellen“: Ein Client
(z. B. `dbgmon init`) darf ihn beliebig oft wiederholen. Geprüft werden die
Felder trotzdem immer: Ein ungültiger Request ist auch dann 400
`invalid_param`, wenn es das Projekt schon gibt. Wer den Port eines
vorhandenen Projekts setzen oder übernehmen will, schickt danach
`PATCH /api/projects/{p}`.

**Response 201** (angelegt) bzw. **200** (mit `id`, gab es schon): `Project`
plus `taken_from` ([[#Port-Übernahme (take_over)]]) · **Fehler:** 400
`invalid_param` (Name leer, länger als 40 Zeichen, mit Steuerzeichen oder
UUID-förmig; ungültige `baud`; ungültige `id`), 409 `name_taken`, 409
`port_in_use`, 409 `port_released`

## `PATCH /api/projects/{p}`

**Request:** `{ "name": "…", "port": "COM5", "baud": 115200, "id": "…", "take_over": false }` —
alle Felder optional, fehlende bleiben unverändert (JSON-Merge-Patch):
`null` gilt bei `name`, `baud`, `id` und `take_over` wie „fehlt“; bei
`port` **entfernt** ein ausdrücklich gesetztes `null` den Port
([[#Port entfernen]]). Als `name` ist auch der eigene Name des Projekts
erlaubt, ebenso in anderer Schreibweise. `take_over: true` übernimmt den
Port von einem anderen Projekt ([[#Port-Übernahme (take_over)]]). Alle
Felder eines Requests werden zusammen geprüft; schlägt eine Prüfung fehl,
ändert sich nichts.

Eine Änderung von `port` oder `baud` schließt einen offenen Port und öffnet
ihn **immer** neu — auch wenn nur die Baudrate gesetzt wird; das beginnt eine
neue `connect`-Sitzung des Projekts. Eine laufende Freigabe endet. Die
Einstellung wird gespeichert; ein Daemon-Neustart übernimmt sie. Eine reine
Umbenennung berührt die Verbindung nicht und erzeugt weder eine Zeile noch
eine `status`-Nachricht im Strom; der neue Name erscheint mit der nächsten
`status`-Nachricht und in `GET /api/projects`.

**Umschlüsseln (`id`):** `id` folgt denselben Regeln wie beim Anlegen
(kanonische UUID, gespeichert kleingeschrieben). Ist sie gleich der eigenen
`id`, ändert sich an der `id` nichts. Gehört sie einem anderen Projekt: 409
`id_taken`. Sonst gilt:

- Projekt, alle Zeilen und alle Sitzungen wechseln in **einer**
  Datenbank-Transaktion auf die neue `id`; Zeilen-`id`s und Sitzungsnummern
  bleiben erhalten. Unter der neuen `id` sind Zeilen und Sitzungen danach
  vollständig abrufbar, die alte `id` ist unbekannt (404 `not_found`).
- Die Verbindung des Projekts wird geschlossen und unter der neuen `id` neu
  aufgebaut; eine laufende Freigabe endet. Läuft der Daemon, schreibt das
  Projekt die `system`-Zeile „Project ID changed (was <alte id>), port … at
  … baud“ (ohne Port: „…, no port configured“) und öffnet den Port neu —
  das beginnt eine neue `connect`-Sitzung.
- Offene `WS /api/stream`-Verbindungen der alten `id` erhalten
  `{"type": "project_deleted", "moved_to": "<neue id>"}` und schließen;
  laufende `wait`-Aufrufe der alten `id` enden mit `timeout`. Clients
  verbinden sich unter der neuen `id` neu.
- `name`, `port` und `baud` im selben Request gelten mit: Sie werden in
  derselben Transaktion gespeichert und gelten für die neu aufgebaute
  Verbindung. Das gilt auch für `"port": null` und `take_over`.

**Response 200:** `Project` (mit der neuen `id`) plus `taken_from`
([[#Port-Übernahme (take_over)]]) · **Fehler:** 400 `invalid_param`, 404
`not_found`, 409 `name_taken`, 409 `port_in_use`, 409 `port_released`,
409 `id_taken`

### Port entfernen

`{"port": null}` entfernt den Port des Projekts:

- Ein offener Port wird geschlossen, eine laufende Freigabe endet. Das
  Projekt schreibt die `system`-Zeile „Port COM3 removed“ und wechselt nach
  `no_port` (`last_error: null`, keine Wiederholungen,
  [[spec_rest#Port-Zustände]]).
- Die laufende Sitzung endet mit `end_reason: "port_removed"`.
- `baud` bleibt erhalten; ein `baud` im selben Request wird gespeichert.
- Hat das Projekt keinen Port, ändert `"port": null` nichts (keine Zeile).

## Port-Übernahme (take_over)

Ein Board wechselt das Firmware-Projekt, der COM-Port bleibt: Das neue
Projekt kennt nur seine eigene `id` und den Port, nicht das Projekt, das den
Port hält. Mit `"take_over": true` und `port` übernimmt
`POST /api/projects` bzw. `PATCH /api/projects/{p}` den Port von diesem
(abgebenden) Projekt. Ohne `port` (oder mit `"port": null`) wirkt
`take_over` nicht.

| Fall | Ergebnis |
|---|---|
| Port frei, URL-Port (`loop://…`) oder schon der eigene | wie ohne `take_over`; `taken_from: null` |
| ein anderes Projekt hat den Port, ohne `take_over` | 409 `port_in_use` mit `held_by`; die Meldung nennt das Projekt und `"take_over": true`; nichts ändert sich |
| ein anderes Projekt hat den Port und ihn gerade freigegeben (`released`, z. B. Flash läuft) | 409 `port_released` mit `held_by`; nichts ändert sich |
| ein anderes Projekt hat den Port, mit `take_over` | Übernahme (s. u.); `taken_from` nennt das abgebende Projekt |

Ablauf der Übernahme:

1. Das abgebende Projekt schließt den Port (der physische Port ist danach
   frei) und schreibt die `system`-Zeile „Port COM3 handed over to project
   <neuer Name>“.
2. Die Konfiguration beider Projekte ändert sich in **einer**
   Datenbank-Transaktion: Das abgebende Projekt verliert den Port, das neue
   bekommt ihn — zusammen mit der Anlage des neuen Projekts (`POST`) bzw.
   den übrigen Feldern des `PATCH`. Scheitert die Transaktion, ändert sich
   an der Konfiguration nichts, und das abgebende Projekt öffnet seinen Port
   wieder.
3. Das abgebende Projekt steht danach auf `no_port` ohne `last_error`; seine
   laufende Sitzung endet mit `end_reason: "port_taken"`. Seine Zeilen und
   Sitzungen bleiben vollständig erhalten, `baud` ebenso.
4. Das neue Projekt schreibt die `system`-Zeile „Port COM3 taken over from project
   <Name des abgebenden Projekts>“ und öffnet den Port (neue
   `connect`-Sitzung). Lässt er sich nicht öffnen, bleibt die Konfiguration
   trotzdem umgezogen und das neue Projekt steht auf `connecting` — ein Port
   hat nie zwei Besitzer und nie keinen.

Beide Projekte senden ihre `status`-Nachrichten im Strom wie bei jedem
Zustandswechsel. Die Abonnenten des abgebenden Projekts erhalten nach
Schritt 3 zusätzlich die Nachricht `port_taken` mit dem Port und dem
übernehmenden Projekt ([[spec_rest_stream]]). Ein Flash-Hook, der danach
`POST /api/port/release` mit diesem `port` aufruft, findet das neue Projekt
([[spec_rest_port]]).

Jede Antwort von `POST` und `PATCH` (201 und 200) trägt neben den Feldern des
`Project` das Feld `taken_from`: `{ "id": "…", "name": "…" }` des Projekts,
von dem der Port übernommen wurde, sonst `null`.

```json
{ "id": "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d", "name": "pet-hwtest", "state": "connected", "port": "COM3", "…": "…", "taken_from": { "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "name": "PV-EINK" } }
```

## `DELETE /api/projects/{p}`

Stoppt die Verbindung und löscht Projekt, Zeilen und Sitzungen endgültig.
Offene `WS /api/stream`-Verbindungen des Projekts erhalten `project_deleted`
und schließen; laufende `wait`-Aufrufe des Projekts enden. Anfragen an das
Projekt, die während des Löschens eintreffen, enden mit 404 `not_found`.

**Response 200:** `{ "deleted": true }` · **Fehler:** 404 `not_found`

## `POST /api/projects/{p}/clear`

Löscht **alle** Zeilen und **alle** Sitzungen des Projekts endgültig, auch
die laufende. Der Sitzungszähler des Projekts beginnt wieder bei 1; die
Zeilen-`id`s anderer Projekte und die globale `id`-Folge bleiben unberührt.
Der Parser-Zustand (angefangene Zeile) wird verworfen.

- Ist die Verbindung offen (`connected`), beginnt danach sofort Sitzung 1 mit
  `reason: "clear"` und der `system`-Zeile „History cleared“.
- Sonst beginnt Sitzung 1 mit dem nächsten Verbindungsaufbau (`connect`);
  es entsteht keine „History cleared“-Zeile, die Streams erhalten aber eine
  `status`-Nachricht mit `session: null`.

**Request:** kein Body

**Response 200:**

```json
{ "cleared": { "lines": 4711, "sessions": 12 }, "project": { /* Project */ } }
```

`lines` und `sessions` sind die Anzahlen der gelöschten Datensätze. Alle
`WS /api/stream`-Verbindungen des Projekts erhalten die Nachricht `cleared`.

**Fehler:** 404 `not_found`

```sh
curl -X POST http://127.0.0.1:3333/api/projects -H "Content-Type: application/json" -d "{\"name\":\"wetterstation\",\"port\":\"COM5\"}"
curl -X PATCH http://127.0.0.1:3333/api/projects/wetterstation -H "Content-Type: application/json" -d "{\"port\":\"COM7\"}"
# Port entfernen bzw. von einem anderen Projekt übernehmen
curl -X PATCH http://127.0.0.1:3333/api/projects/wetterstation -H "Content-Type: application/json" -d "{\"port\":null}"
curl -X PATCH http://127.0.0.1:3333/api/projects/wetterstation -H "Content-Type: application/json" -d "{\"port\":\"COM3\",\"take_over\":true}"
# Projekt mit vorgegebener id sicherstellen bzw. vorhandenes Projekt auf diese id umstellen
curl -X POST http://127.0.0.1:3333/api/projects -H "Content-Type: application/json" -d "{\"id\":\"6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33\",\"name\":\"wetterstation\"}"
curl -X PATCH http://127.0.0.1:3333/api/projects/wetterstation -H "Content-Type: application/json" -d "{\"id\":\"6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33\"}"
curl -X POST http://127.0.0.1:3333/api/projects/wetterstation/clear
```
