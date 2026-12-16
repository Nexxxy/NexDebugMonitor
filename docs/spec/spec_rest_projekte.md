---
type: spec
topic: api
status: aktuell
teil_von: spec_rest
---

# REST: Projektverwaltung

Teil der REST-Referenz ([[spec_rest]]: Allgemeines, Fehlerformat,
Datenobjekte). Endpunkte `/api/projects*`: Projekte anlegen, ändern (auch
Umschlüsseln auf eine andere `id`, Port entfernen), löschen und ihren
Verlauf leeren. Geräte eines Projekts und das System-Projekt `Unknown`:
[[spec_rest_geraete]]; für `Unknown` sind `PATCH` und `DELETE` 409
`system_project`.

Daemonweit, ohne `project`-Parameter. `{p}` ist die `id` oder der `name`
des Projekts. Ein Name mit `/` lässt sich im Pfad nicht ansprechen (404
`not_found`); dort gilt nur die `id`. Als Query-Parameter `project` geht auch
ein solcher Name.

Namen und Ports werden vor dem Prüfen von Leerraum am Anfang und Ende
befreit und so gespeichert; ein Name nur aus Leerraum ist ein 400
`invalid_param`.

| Endpunkt | Wirkung |
|---|---|
| `GET /api/projects` | `{ "projects": [ /* Project … */ ] }`, `Unknown` zuerst, danach nach `created` sortiert |
| `POST /api/projects` | Projekt anlegen (die Verbindung des Ports startet sofort, falls noch keine offen ist); mit `id` idempotent: ein vorhandenes Projekt mit dieser `id` bleibt unverändert |
| `GET /api/projects/{p}` | ein `Project` |
| `PATCH /api/projects/{p}` | Name, Port, Baudrate oder `id` ändern, Port entfernen |
| `DELETE /api/projects/{p}` | Projekt samt Zeilen und Sitzungen löschen, seine Geräte austragen |
| `POST /api/projects/{p}/clear` | Zeilen und Sitzungen des Projekts löschen |

## `POST /api/projects`

**Request:** `{ "name": "wetterstation", "port": "COM3", "baud": 115200, "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33" }` —
`name` ist Pflicht, `port`, `baud` und `id` sind optional. Ohne
`port` (fehlt oder `null`) steht das Projekt im Zustand `no_port`; `baud`
ist ohne Angabe `115200` und muss eine positive Ganzzahl sein. `id` muss
eine UUID in kanonischer Form mit Bindestrichen sein (36 Zeichen,
8-4-4-4-12 Hex-Ziffern); Groß- und Kleinschreibung sind egal, gespeichert
wird sie kleingeschrieben. Der Port darf auch ein anderes Projekt
eintragen; der Daemon öffnet ihn trotzdem nur einmal
([[spec_rest_geraete#Eine Verbindung je Port]]). Das Feld `take_over` gibt
es nicht: Ein Request, der es enthält, ist 400 `invalid_param`; die Meldung
sagt, dass Ports nicht mehr übernommen werden. Läuft
der Daemon, schreibt das neue Projekt die `system`-Zeile „Project created,
port … at … baud“ (ohne Port: „Project created, no port configured“)
und öffnet die Verbindung, falls für den Port noch keine offen ist.

| Fall | Ergebnis |
|---|---|
| ohne `id` | der Daemon erzeugt eine UUID (Version 4) — 201 |
| `id` gegeben, ein Projekt mit dieser `id` gibt es schon | **200** mit dem vorhandenen `Project`, **unverändert**: `name`, `port` und `baud` des Requests werden nicht übernommen, es entstehen keine Zeile und kein Verbindungsaufbau |
| `id` gegeben und neu, `name` gehört einem anderen Projekt | 409 `name_taken`; die Meldung nennt die `id` des vorhandenen Projekts und den Weg, es per `PATCH /api/projects/{p}` mit `{"id": "…"}` auf die gewünschte `id` umzustellen |
| `id` gegeben und neu, Name frei | Projekt mit dieser `id` anlegen — 201 |

Mit `id` ist der Aufruf damit ein idempotentes „sicherstellen“: Ein Client
(z. B. `dbgmon init`) darf ihn beliebig oft wiederholen. Geprüft werden die
Felder trotzdem immer: Ein ungültiger Request ist auch dann 400
`invalid_param`, wenn es das Projekt schon gibt. Wer den Port eines
vorhandenen Projekts setzen will, schickt danach `PATCH /api/projects/{p}`.

**Response 201** (angelegt) bzw. **200** (mit `id`, gab es schon): `Project` ·
**Fehler:** 400 `invalid_param` (Name leer, länger als 40 Zeichen, mit
Steuerzeichen oder UUID-förmig; ungültige `baud`; ungültige `id`; `take_over`
im Request), 409 `name_taken` (auch der reservierte Name `Unknown`),
409 `id_taken` (Null-UUID)

## `PATCH /api/projects/{p}`

**Request:** `{ "name": "…", "port": "COM5", "baud": 115200, "id": "…" }` —
alle Felder optional, fehlende bleiben unverändert (JSON-Merge-Patch):
`null` gilt bei `name`, `baud` und `id` wie „fehlt“; bei
`port` **entfernt** ein ausdrücklich gesetztes `null` den Port
([[#Port entfernen]]). Als `name` ist auch der eigene Name des Projekts
erlaubt, ebenso in anderer Schreibweise. `take_over` im Request ist 400
`invalid_param`. Alle
Felder eines Requests werden zusammen geprüft; schlägt eine Prüfung fehl,
ändert sich nichts.

Eine Änderung von `port` oder `baud` öffnet nur dann neu, wenn sich dadurch
die Verbindung ändert:

- Ein neuer Port, der noch nicht offen ist, wird geöffnet.
- Ein alter Port, den sonst kein Projekt einträgt, wird geschlossen.
- Ändert sich die Baudrate der laufenden Verbindung nach der Baudrate-Regel
  ([[spec_rest_geraete#Baudrate]]), wird der Port neu geöffnet.

Das Neu-Öffnen beginnt eine neue `connect`-Sitzung des Projekts; eine
laufende Freigabe endet. Die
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
- Die Geräte-Einträge des Projekts wechseln mit auf die neue `id`. Die Verbindung
  des Ports bleibt offen (andere Projekte können sie teilen), eine laufende
  Freigabe bleibt bestehen; ist die Verbindung dem Projekt zugeordnet, gilt
  die Zuordnung unter der neuen `id` weiter, die laufende Sitzung ebenso.
  Läuft der Daemon, schreibt das Projekt die `system`-Zeile „Project ID
  changed (was <alte id>)“.
- Offene `WS /api/stream`-Verbindungen der alten `id` erhalten
  `{"type": "project_deleted", "moved_to": "<neue id>"}` und schließen;
  laufende `wait`-Aufrufe der alten `id` enden mit `timeout`. Clients
  verbinden sich unter der neuen `id` neu.
- `name`, `port` und `baud` im selben Request gelten mit: Sie werden in
  derselben Transaktion gespeichert; für `port` und `baud` gelten danach
  die Regeln zum Neu-Öffnen wie ohne `id`. Das gilt auch für `"port": null`.

**Response 200:** `Project` (mit der neuen `id`) · **Fehler:** 400
`invalid_param`, 404 `not_found`, 409 `name_taken`, 409 `id_taken`,
409 `system_project`, 409 `port_flashing` (Änderung oder Entfernen von `port`
bzw. Änderung von `baud`, während der Daemon den Port des Projekts flasht, oder
Wechsel auf einen Port, den der Daemon gerade flasht, [[spec_rest_flash]])

### Port entfernen

`{"port": null}` entfernt den Port des Projekts:

- Die Verbindung wird nur geschlossen, wenn kein anderes Projekt den Port
  einträgt; eine laufende Freigabe endet dann. Das Projekt schreibt die
  `system`-Zeile „Port COM3 removed“ und wechselt nach `no_port`
  (`last_error: null`, keine Wiederholungen, [[spec_rest#Port-Zustände]]).
- Ist die Verbindung diesem Projekt zugeordnet, endet seine Sitzung mit
  `end_reason: "port_removed"`; die Zuordnung der Verbindung bleibt bestehen,
  sie hängt am Gerät.
- `baud` bleibt erhalten; ein `baud` im selben Request wird gespeichert.
- Hat das Projekt keinen Port, ändert `"port": null` nichts (keine Zeile).

## `DELETE /api/projects/{p}`

Löscht Projekt, Zeilen und Sitzungen endgültig und trägt seine Geräte aus
(ein Gerät ohne weitere Projekte wird gelöscht,
[[spec_rest_geraete#Geräte und Projekt-Operationen]]); die Verbindung des
Ports schließt nur, wenn kein anderes Projekt den Port einträgt. Offene
`WS /api/stream`-Verbindungen des Projekts erhalten `project_deleted` und
schließen; laufende `wait`-Aufrufe des Projekts enden. Anfragen an das
Projekt, die während des Löschens eintreffen, enden mit 404 `not_found`.

**Response 200:** `{ "deleted": true }` · **Fehler:** 404 `not_found`,
409 `system_project`, 409 `port_flashing` (der Daemon flasht gerade den Port
des Projekts, [[spec_rest_flash]])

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

Für `Unknown` ist `clear` erlaubt ([[spec_rest_geraete#Das Projekt „Unknown“]]).

```sh
curl -X POST http://127.0.0.1:3333/api/projects -H "Content-Type: application/json" -d "{\"name\":\"wetterstation\",\"port\":\"COM5\"}"
curl -X PATCH http://127.0.0.1:3333/api/projects/wetterstation -H "Content-Type: application/json" -d "{\"port\":\"COM7\"}"
# Port entfernen
curl -X PATCH http://127.0.0.1:3333/api/projects/wetterstation -H "Content-Type: application/json" -d "{\"port\":null}"
# Projekt mit vorgegebener id sicherstellen bzw. vorhandenes Projekt auf diese id umstellen
curl -X POST http://127.0.0.1:3333/api/projects -H "Content-Type: application/json" -d "{\"id\":\"6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33\",\"name\":\"wetterstation\"}"
curl -X PATCH http://127.0.0.1:3333/api/projects/wetterstation -H "Content-Type: application/json" -d "{\"id\":\"6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33\"}"
curl -X POST http://127.0.0.1:3333/api/projects/wetterstation/clear
```
