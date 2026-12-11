---
type: spec
topic: api
status: aktuell
---

# REST-API — vollständige Referenz

Die gesamte HTTP-Schnittstelle des Daemons an einem Ort: jeder Endpunkt mit
Parametern, Request, Response und Fehlern. Präsens, **datumsfrei**. Die
Umsetzung steht in [[arch]], die Begründung in [[decisions]]. Die CLI, die
auf dieser API aufsetzt, steht in [[spec_cli]]; Herkunft und Bedeutung der
Zeilen-Felder in [[spec_protokoll]].

## Geltungsbereich

### Allgemeines

| Punkt | Festlegung |
|---|---|
| Basis-URL | `http://127.0.0.1:3333` — Port per `dbgmon serve --http-port` änderbar; Clients lesen `DBGMON_URL` |
| Erreichbarkeit | nur `127.0.0.1`, keine Authentifizierung |
| Format | Request- und Response-Bodies sind JSON (UTF-8), `Content-Type: application/json` |
| Zeitangaben | ISO 8601 mit Offset, z. B. `<datum>T14:02:11.482+01:00` |
| Regex | Python-`re`-Syntax, Groß-/Kleinschreibung beachtet; `(?i)` am Anfang schaltet das ab |
| Booleans in Query | `true` / `false` |
| Web-UI | `GET /` liefert die Web-UI, statische Dateien unter `/ui/…`; beide mit `Cache-Control: no-cache` |

### Projekte und Projektangabe

Der Daemon verwaltet beliebig viele **Projekte**. Jedes Projekt hat genau
**eine** serielle Verbindung (eigener Zustand, eigene Freigabe, eigener
Sitzungszähler) sowie eigene Zeilen und Sitzungen; alle Projekte teilen sich
eine Datenbank. Mehrere COM-Ports können so gleichzeitig an verschiedenen
Projekten hängen.

- Ein Projekt ist über seine `id` (UUID) **oder** seinen `name` ansprechbar;
  der Parameter `project` akzeptiert beides.
- Die Projektangabe ist an allen projektbezogenen Endpunkten **Pflicht**
  (Query-Parameter `project`, auch bei `POST`); es gibt kein
  Standardprojekt. Fehlt sie: 400 `invalid_param`; ist das Projekt unbekannt:
  404 `not_found`. Die einzige Ausnahme ist `POST /api/port/release`, das statt
  `project` ein `port` entgegennimmt (Abschnitt dort).
- Projektbezogen sind `lines`, `wait`, `sessions`, `sessions/{nr}`, `send`,
  `mark`, `port/acquire`, `port/release`, `reset` und `WS /api/stream`.
  Daemonweit, ohne Projektangabe, sind `status`, `ports`, `projects*` und
  `shutdown`.
- Die Zeilen-`id` ist **global**: eine einzige steigende Folge über alle
  Projekte. Ein Cursor (`after`, `before`, `last_id`) gilt immer zusammen mit
  dem Projekt-Filter; `last_id` ist die höchste vergebene Zeilen-`id` des
  Daemons (projektübergreifend) und nur als Cursor zu verwenden.
- Sitzungsnummern und `session=current` beziehen sich auf das Projekt; jedes
  Projekt zählt ab 1.
- Zwei Projekte können nicht denselben Port (Vergleich ohne Beachtung der
  Schreibweise) konfigurieren: 409 `port_in_use`. URL-Ports (`loop://…`,
  enthalten `://`) sind davon ausgenommen.

### Fehlerformat

Jeder Fehler (HTTP-Status ≥ 400) hat denselben Body:

```json
{ "error": { "code": "port_not_connected", "message": "Port COM3 ist nicht verbunden (Zustand: released)" } }
```

| HTTP | `code` | Wann |
|---|---|---|
| 400 | `invalid_param` | Parameter fehlt (auch `project`), falscher Typ (z. B. `session=abc`), ungültige Regex, Wert außerhalb des Bereichs, ungültiger Projektname |
| 404 | `not_found` | unbekanntes Projekt, unbekannte Sitzung oder unbekannter Pfad |
| 4xx | `invalid_param` | weitere Client-Fehler der Web-Schicht (z. B. 405 bei falscher Methode) behalten ihren HTTP-Status |
| 409 | `port_not_connected` | `send`/`reset` ohne verbundenen Port |
| 409 | `no_port_configured` | `acquire`, solange das Projekt keinen Port hat |
| 409 | `port_in_use` | ein anderes Projekt hat denselben Port konfiguriert |
| 409 | `name_taken` | ein Projekt mit diesem Namen existiert schon |
| 500 | `internal` | unerwarteter Fehler im Daemon |

## Vertrag

### Datenobjekte

**Zeile** (`Line`) — Felder und Bedeutung s. [[spec_protokoll#Felder einer Zeile]]:

```json
{
  "id": 4711,
  "ts": "<datum>T14:02:11.482+01:00",
  "session": 12,
  "source": "device",
  "level": "warn",
  "device_ms": 53120,
  "text": "MQTT reconnect failed, rc=-2",
  "raw": "\u001b[0;34m53120 ] MQTT reconnect failed, rc=-2",
  "partial": false
}
```

Level der Zeilen, die der Monitor selbst erzeugt: `host`-Zeilen (`send`,
`mark`) haben `info`; `system`-Zeilen haben `info`, bei Öffnungsfehler,
Verbindungsverlust und fehlendem Port `warn`.

**Projekt** (`Project`):

```json
{
  "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33",
  "name": "wetterstation",
  "state": "connected",
  "state_since": "<datum>T14:01:58.003+01:00",
  "port": "COM3",
  "baud": 115200,
  "session": 12,
  "last_id": 4711,
  "lease_remaining_s": null,
  "last_error": null,
  "created": "<datum>T09:30:00.000+01:00"
}
```

| Feld | Inhalt |
|---|---|
| `id` | UUID (String), unveränderlich |
| `name` | 1–40 Zeichen (nach dem Entfernen von Leerraum am Anfang und Ende), ohne Beachtung von Groß-/Kleinschreibung eindeutig, ohne Steuerzeichen, sieht nicht wie eine UUID aus |
| `state` | `connected`, `connecting` oder `released` (s. [[#Port-Zustände]]) |
| `state_since` | Zeitpunkt des letzten Zustandswechsels |
| `port`, `baud` | aktuelle Konfiguration des Projekts; `port` ist `null`, solange keiner gesetzt ist; `baud` Standard `115200` |
| `session` | Nummer der laufenden Sitzung des Projekts, `null` vor der ersten |
| `last_id` | höchste vergebene Zeilen-`id` des Daemons (projektübergreifend), `0` bei leerer History; nur als Cursor zu verwenden |
| `lease_remaining_s` | Restsekunden der Freigabe als Kommazahl (auf 0,1 gerundet), nur im Zustand `released`, sonst `null` |
| `last_error` | letzter Fehler beim Öffnen des Ports (z. B. „Zugriff verweigert“), `null` wenn keiner; ohne konfigurierten Port `"kein Port konfiguriert"` |
| `created` | Anlegezeitpunkt des Projekts |

**Sitzung** (`Session`):

```json
{
  "session": 12,
  "start": "<datum>T14:01:58.010+01:00",
  "end": null,
  "reason": "rom_reset",
  "boot_reason": "ESP_RST_PANIC",
  "port": "COM3",
  "first_id": 4502,
  "last_id": 4711,
  "counts": { "debug": 150, "info": 41, "warn": 3, "error": 0, "raw": 15 }
}
```

`reason` ist einer von `connect` (Port geöffnet), `rom_reset`
(Bootloader-Meldung `rst:0x…`), `millis_jump` (Board-Zeit zurückgesprungen),
`boot_marker` (Boot-Marker der Lib), `clear` (Verlauf des Projekts bei
offener Verbindung gelöscht, s. `POST /api/projects/{p}/clear`). `boot_reason` ist der Reset-Grund aus
dem Boot-Marker der Lib, `null` solange kein Marker kam. `end` ist `null`
für die laufende Sitzung. Die `counts` zählen nur `device`-Zeilen; Regeln
der Sitzungsbildung in [[spec_protokoll#Sitzungen und Boot-Erkennung]].

### Port-Zustände

Jedes Projekt hat seinen eigenen Zustand.

| Zustand | Bedeutung |
|---|---|
| `connected` | Port offen, Daten fließen |
| `connecting` | Port soll offen sein, ist es nicht (Board fehlt, Port belegt); der Daemon versucht es jede Sekunde erneut |
| `released` | Port auf Anfrage freigegeben, der Daemon fasst ihn nicht an |

- Eine Freigabe ist ein **Lease**: Sie gilt höchstens `timeout_s` Sekunden.
  Danach wechselt der Daemon selbst nach `connecting`.
- Beim Öffnen setzt der Daemon DTR und RTS **nicht** — das Verbinden setzt
  das Board nicht zurück.
- Ist kein Port konfiguriert, ist der Zustand `connecting` mit
  `last_error: "kein Port konfiguriert"`; das Projekt wartet dann auf
  `PATCH /api/projects/{p}`.
- Jeder Zustandswechsel erzeugt eine Zeile mit `source: "system"` im
  Verlauf des Projekts.

---

### `GET /api/status`

Zustand des Daemons und aller Projekte (daemonweit, Liveness-Check für
Start-/Stopp-Skripte und Web-UI). Keine Parameter.

**Response 200:**

```json
{ "version": "0.1.0", "projects": [ /* Project … */ ] }
```

`projects` ist nach `created` sortiert.

```sh
curl http://127.0.0.1:3333/api/status
```

---

### `GET /api/ports`

Verfügbare serielle Ports des Rechners.

**Response 200:**

```json
{ "ports": [
  { "port": "COM3", "description": "Silicon Labs CP210x USB to UART Bridge", "hwid": "USB VID:PID=10C4:EA60 SER=0001", "in_use": true, "used_by": "wetterstation" }
] }
```

`used_by` ist der Name des Projekts, das den Port gerade geöffnet hat, sonst
`null`; `in_use` ist `true` genau dann, wenn `used_by` nicht `null` ist.

---

### Projektverwaltung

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
| `POST /api/projects` | Projekt anlegen; die Verbindung startet sofort |
| `GET /api/projects/{p}` | ein `Project` |
| `PATCH /api/projects/{p}` | Name, Port oder Baudrate ändern |
| `DELETE /api/projects/{p}` | Projekt samt Zeilen und Sitzungen löschen |
| `POST /api/projects/{p}/clear` | Zeilen und Sitzungen des Projekts löschen |

#### `POST /api/projects`

**Request:** `{ "name": "wetterstation", "port": "COM3", "baud": 115200 }` —
`name` ist Pflicht, `port` und `baud` sind optional (ohne `port` wartet das
Projekt im Zustand `connecting`, `baud` ist dann `115200`). `baud` muss eine
positive Ganzzahl sein. Läuft der Daemon, schreibt das neue Projekt die
`system`-Zeile „Projekt angelegt, Port … mit … Baud“ (ohne Port: „Projekt
angelegt, kein Port konfiguriert“, Level `warn`) und beginnt den
Verbindungsaufbau.

**Response 201:** `Project` · **Fehler:** 400 `invalid_param` (Name leer,
länger als 40 Zeichen, mit Steuerzeichen oder UUID-förmig; ungültige
`baud`), 409 `name_taken`, 409 `port_in_use`

#### `PATCH /api/projects/{p}`

**Request:** `{ "name": "…", "port": "COM5", "baud": 115200 }` — alle Felder
optional, fehlende bleiben unverändert; `null` gilt wie „fehlt“ — ein Port
lässt sich also nicht entfernen, nur ändern. Als `name` ist auch der eigene
Name des Projekts erlaubt, ebenso in anderer Schreibweise.

Eine Änderung von `port` oder `baud` schließt einen offenen Port und öffnet
ihn **immer** neu — auch wenn nur die Baudrate gesetzt wird; das beginnt eine
neue `connect`-Sitzung des Projekts. Eine laufende Freigabe endet. Die
Einstellung wird gespeichert; ein Daemon-Neustart übernimmt sie. Eine reine
Umbenennung berührt die Verbindung nicht und erzeugt weder eine Zeile noch
eine `status`-Nachricht im Strom; der neue Name erscheint mit der nächsten
`status`-Nachricht und in `GET /api/projects`.

**Response 200:** `Project` · **Fehler:** 400 `invalid_param`,
404 `not_found`, 409 `name_taken`, 409 `port_in_use`

#### `DELETE /api/projects/{p}`

Stoppt die Verbindung und löscht Projekt, Zeilen und Sitzungen endgültig.
Offene `WS /api/stream`-Verbindungen des Projekts erhalten `project_deleted`
und schließen; laufende `wait`-Aufrufe des Projekts enden. Anfragen an das
Projekt, die während des Löschens eintreffen, enden mit 404 `not_found`.

**Response 200:** `{ "deleted": true }` · **Fehler:** 404 `not_found`

#### `POST /api/projects/{p}/clear`

Löscht **alle** Zeilen und **alle** Sitzungen des Projekts endgültig, auch
die laufende. Der Sitzungszähler des Projekts beginnt wieder bei 1; die
Zeilen-`id`s anderer Projekte und die globale `id`-Folge bleiben unberührt.
Der Parser-Zustand (angefangene Zeile) wird verworfen.

- Ist die Verbindung offen (`connected`), beginnt danach sofort Sitzung 1 mit
  `reason: "clear"` und der `system`-Zeile „Verlauf gelöscht“.
- Sonst beginnt Sitzung 1 mit dem nächsten Verbindungsaufbau (`connect`);
  es entsteht keine „Verlauf gelöscht“-Zeile, die Streams erhalten aber eine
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
curl -X POST http://127.0.0.1:3333/api/projects/wetterstation/clear
```

---

### `GET /api/lines`

Zeilen aus der History **eines Projekts**. Außer `project` sind alle
Parameter optional und kombinierbar.

| Parameter | Bedeutung | Standard |
|---|---|---|
| `project` | Projekt (`id` oder `name`) — **Pflicht** | — |
| `last` | höchstens so viele Zeilen, die **neuesten** der Treffermenge (1–10000) | `100` |
| `after` | nur Zeilen mit `id` > Wert (Cursor zum Weiterlesen) | — |
| `before` | nur Zeilen mit `id` < Wert (Zurückblättern) | — |
| `since` / `until` | nur Zeilen mit `ts` ≥ / < Zeitpunkt (ISO 8601) | — |
| `session` | Sitzungsnummer oder `current` | alle |
| `level` | Mindest-Level: `debug` < `info` < `warn` < `error`; `level=warn` liefert warn und error. `raw` ist außerhalb der Rangfolge und liefert nur `raw`-Zeilen | alle |
| `source` | `device`, `host` oder `system`; mehrfach angebbar | alle |
| `grep` | Regex, gesucht im Feld `text` | — |

Die Zeilen sind aufsteigend nach `id` sortiert.

**Response 200:**

```json
{ "lines": [ /* Line … */ ], "last_id": 4711, "truncated": false }
```

- `last_id` ist die höchste vergebene `id` des Daemons (projektübergreifend,
  nicht nur der Treffer), als Schnappschuss **vor** der Abfrage genommen. Die
  Treffer sind
  auf `id <= last_id` begrenzt; `last_id` als `after` des nächsten Aufrufs
  liest deshalb lückenlos weiter.
- `truncated` ist `true`, wenn es mehr Treffer gab als `last` zuließ; die
  älteren fehlen dann in der Antwort.

**Fehler:** 400 `invalid_param` (z. B. fehlendes `project`, ungültige Regex),
404 `not_found` (unbekanntes Projekt, unbekannte Sitzung)

```sh
# letzte 50 Warnungen und Fehler der laufenden Sitzung
curl "http://127.0.0.1:3333/api/lines?project=wetterstation&session=current&level=warn&last=50"
# alles nach Zeile 4502
curl "http://127.0.0.1:3333/api/lines?project=wetterstation&after=4502"
```

---

### `GET /api/wait`

Blockiert, bis eine Zeile des Projekts auf `pattern` passt, ein Fehlschlag
eintritt oder der Timeout abläuft (Long-Polling).

| Parameter | Bedeutung | Standard |
|---|---|---|
| `project` | Projekt (`id` oder `name`) — **Pflicht** | — |
| `pattern` | Regex auf `text` — **Pflicht** | — |
| `timeout` | Sekunden, 0,1–600 | `10` |
| `fail` | Regex auf `text`; trifft eine Zeile dieses Muster vor `pattern`, endet das Warten als Fehlschlag | — |
| `fail_on_error` | `true`: jede Zeile mit Level `error` ist ein Fehlschlag | `false` |
| `after` | Suche beginnt nach dieser `id`; ohne Angabe ab dem Eingang des Aufrufs | — |
| `level`, `source` | grenzen die Zeilen ein, auf die `pattern` und `fail` geprüft werden (wie bei `/api/lines`) | `level`: alle; `source`: `device` und `host` |

Geprüft werden nur Zeilen, die `level` und `source` passieren — ohne `source`
also `device`- und `host`-Zeilen, keine `system`-Zeilen. Trifft eine Zeile
`pattern` und `fail` zugleich, gilt sie als Fehlschlag.

**Response 200** (in allen drei Fällen — das Ergebnis steht im Body):

```json
{
  "result": "match",
  "line": { /* Line, die das Warten beendet hat; null bei timeout */ },
  "lines": [ /* alle Zeilen ab dem Startpunkt bis einschließlich line */ ],
  "last_id": 4711,
  "waited_s": 3.42
}
```

`result` ist `match`, `fail` oder `timeout`. `lines` ist **ungefiltert**
(auch `system`-Zeilen, als Kontext) und auf 10000 Einträge begrenzt (die
neuesten); bei `timeout` reicht es bis zum Stand am Ende des Wartens.

Wird das Projekt während des Wartens gelöscht, endet der Aufruf mit
`timeout`.

**Fehler:** 400 `invalid_param` (fehlendes `project` oder `pattern`,
ungültige Regex, `timeout` außerhalb des Bereichs), 404 `not_found`
(unbekanntes Projekt)

```sh
curl "http://127.0.0.1:3333/api/wait?project=wetterstation&pattern=WiFi%20connected&timeout=20&fail_on_error=true"
```

---

### `GET /api/sessions`

Sitzungen eines Projekts, neueste zuerst.

| Parameter | Bedeutung | Standard |
|---|---|---|
| `project` | Projekt (`id` oder `name`) — **Pflicht** | — |
| `last` | höchstens so viele Sitzungen (1–1000) | `20` |

**Response 200:** `{ "sessions": [ /* Session … */ ] }` ·
**Fehler:** 400 `invalid_param`, 404 `not_found`

### `GET /api/sessions/{nr}`

Eine Sitzung des Projekts (Parameter `project`, **Pflicht**); `{nr}` darf
`current` sein.

**Response 200:** `Session` · **Fehler:** 400 `invalid_param`, 404 `not_found`
(unbekanntes Projekt oder unbekannte Sitzung)

---

### `POST /api/send`

Text ans Board des Projekts senden (Query-Parameter `project`, **Pflicht**).
Der gesendete Text wird als Zeile mit `source: "host"` in die History des
Projekts geschrieben.

**Request:**

```json
{ "text": "status", "eol": "\r\n" }
```

`eol` optional, Standard `"\r\n"`; `""` sendet ohne Zeilenende.

**Response 200:** `{ "sent_bytes": 8, "line": { /* Line der host-Zeile */ } }`

**Fehler:** 400 `invalid_param`, 404 `not_found` (unbekanntes Projekt),
409 `port_not_connected`

```sh
curl -X POST "http://127.0.0.1:3333/api/send?project=wetterstation" -H "Content-Type: application/json" -d "{\"text\":\"status\"}"
```

---

### `POST /api/mark`

Marker in die History des Projekts schreiben (`source: "host"`, Query-Parameter
`project`, **Pflicht**), z. B. „Test X startet“. Wird nicht ans Board
gesendet und funktioniert in jedem Port-Zustand.

**Request:** `{ "text": "flash start" }`

**Response 200:** `{ "line": { /* Line */ } }` — deren `id` taugt als
`after` für spätere Abfragen. **Fehler:** 400 `invalid_param`,
404 `not_found` (unbekanntes Projekt)

---

### `POST /api/port/release`

Port eines Projekts freigeben (z. B. zum Flashen). Ist er bereits
freigegeben, wird der Lease auf den neuen Timeout gesetzt. Die Freigabe ist
in jedem Zustand möglich, auch in `connecting` (z. B. wenn der Port belegt
ist).

Das Projekt wird angegeben **entweder** über den Query-Parameter `project`
**oder** über das Body-Feld `port`. Flash-Werkzeuge kennen den Port, nicht
das Projekt: Mit `port` ohne `project` sucht der Daemon das Projekt, dessen
konfigurierter Port passt (Vergleich ohne Beachtung der Schreibweise).
Weder `project` noch `port`: 400 `invalid_param`.

**Request** (Body optional, wenn `project` gegeben ist; sonst mit `port`):

```json
{ "timeout_s": 120, "port": "COM3" }
```

| Feld | Bedeutung | Standard |
|---|---|---|
| `timeout_s` | Dauer des Lease, 1–3600 | `120` |
| `port` | ohne `project`: sucht das Projekt mit **genau diesem** Port. Zusammen mit `project`: nur freigeben, wenn dessen konfigurierter Port genau dieser ist | ohne Angabe: immer freigeben |

**Response 200:**

```json
{ "released": true, "project": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "status": { /* Project */ } }
```

- `released: true` — der Port ist geschlossen (die Antwort kommt erst
  danach), `status.state` ist `released`; `project` ist die `id` des
  betroffenen Projekts, damit der Flash-Hook danach `acquire` aufrufen kann.
- `released: false` — kein Projekt hat diesen Port konfiguriert (bzw.
  `port` passt nicht zum Port des angegebenen Projekts); der Daemon ändert
  nichts, `project` und `status` sind `null`.

**Fehler:** 400 `invalid_param`, 404 `not_found` (unbekanntes `project`)

### `POST /api/port/acquire`

Freigabe beenden, Port des Projekts (Query-Parameter `project`, **Pflicht**)
wieder öffnen. Im Zustand `connected` oder `connecting` ohne Wirkung.

**Response 200:** `Project` — der Zustand ist danach `connected` oder, wenn
der Port noch belegt ist, `connecting`.
**Fehler:** 400 `invalid_param`, 404 `not_found`, 409 `no_port_configured`

```sh
curl -X POST http://127.0.0.1:3333/api/port/release -H "Content-Type: application/json" -d "{\"timeout_s\":60,\"port\":\"COM3\"}"
# … flashen …
curl -X POST "http://127.0.0.1:3333/api/port/acquire?project=6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33"
```

### Flash-Hook (Vertrag für Flash-Werkzeuge)

So bindet ein fremdes Flash-Skript den Monitor ein, **ohne von ihm
abzuhängen**. Ist kein Monitor installiert oder läuft er nicht, verhält
sich das Skript wie ohne Hook.

1. Adresse aus `DBGMON_URL`, sonst `http://127.0.0.1:3333`. Ist
   `DBGMON_URL` gleich `off`, entfallen die Schritte 2 und 4.
2. Vor dem Flashen `POST /api/port/release` mit
   `{"port": "<Flash-Port>", "timeout_s": 120}` und **0,5 s
   Verbindungs-Timeout**. Jeder Fehler (keine Verbindung, Timeout,
   HTTP-Fehler) heißt „kein Monitor“: eine Hinweiszeile ausgeben,
   weitermachen.
3. Flashen.
4. Nur wenn Schritt 2 `released: true` lieferte:
   `POST /api/port/acquire?project=<project aus der release-Antwort>` —
   **immer**, auch wenn das Flashen fehlschlug oder abgebrochen wurde.
   Fehler werden ignoriert.

Bricht das Skript zwischen 2 und 4 ab, holt der Daemon den Port nach
Ablauf des Lease selbst zurück. Der Hook braucht nur HTTP — keine
installierte CLI.

Ergänzungen für Flash-Werkzeuge:

- **Projekt-`id` aus Schritt 2 merken.** `release` ist der einzige
  projektbezogene Endpunkt, der ohne `project` auskommt. Jeder weitere Aufruf
  des Hooks — `acquire`, aber auch Marker — braucht `?project=<id>`; ohne ihn
  antwortet der Daemon mit 400 `invalid_param`. Ein `acquire` ohne `project`
  scheitert also immer, und der Port bleibt bis zum Ablauf des Lease
  freigegeben (Startzeilen des Boards nach dem Flashen fehlen dann in der
  History).
- **Marker (optional):** `POST /api/mark?project=<id>` mit
  `{"text": "flash start"}` vor und `{"text": "flash end rc=<n>"}` nach dem
  Flashen, Fehler ignorieren. Die `id` der Marker-Zeile taugt als `after`,
  um die ersten Zeilen der neuen Firmware zu lesen.
- **Welches Projekt hält einen Port?** (etwa für einen Hinweis, wenn ein
  eigener serieller Monitor den Port nicht öffnen kann): `GET /api/status`
  liefert `projects[]`; der Port steht in `projects[].port`, der Zustand in
  `projects[].state` (Vergleich ohne Beachtung der Schreibweise). Ein
  Feld `port` auf oberster Ebene gibt es nicht.

---

### `POST /api/reset`

Board des Projekts (Query-Parameter `project`, **Pflicht**) zurücksetzen:
RTS für 100 ms aktiv (zieht bei ESP32-Boards mit Auto-Reset-Schaltung EN auf
low). Startet über die Boot-Erkennung eine neue Sitzung des Projekts.

**Request:** kein Body

**Response 200:** `Project` · **Fehler:** 400 `invalid_param`,
404 `not_found`, 409 `port_not_connected`

---

### `POST /api/shutdown`

Beendet den Daemon geordnet (daemonweit, alle Projekte): schreibt je Projekt
die `system`-Zeile `Daemon wird beendet (<anlass>)`, schließt alle COM-Ports,
beendet offene `wait`-Aufrufe (Antwort `timeout`) und WebSocket-Verbindungen,
schließt die Datenbank und beendet den Prozess. Laufende Freigaben enden
dabei; die Ports bleiben geschlossen.

**Request:** `{ "reason": "Web-UI" }` — optional, Freitext für den
Anlass in der `system`-Zeile, Standard `API`.

Ein leerer oder nur aus Leerraum bestehender `reason` wird zu `API`.

**Response 200:** `{ "shutting_down": true }` — die Antwort kommt,
**bevor** der Prozess endet; der Daemon ist danach binnen weniger
Sekunden nicht mehr erreichbar. Ein zweiter Aufruf, während der Daemon
schon herunterfährt, ist wirkungslos und liefert nur dieselbe Antwort
(keine weitere `system`-Zeile).

Vor dem Schließen erhalten alle WebSocket-Clients die Nachricht
`{ "type": "shutdown" }`, danach schließt der Server die Verbindung mit
Close-Code 1001. Anfragen, die während des Herunterfahrens eintreffen,
enden sofort: `wait` mit `timeout`, `WS /api/stream` mit `shutdown`.

---

### `WS /api/stream`

WebSocket für den Live-Strom **eines Projekts** (Web-UI, `dbgmon tail -f`).

| Parameter | Bedeutung |
|---|---|
| `project` | Projekt (`id` oder `name`) — **Pflicht** |
| `after` | zuerst alle Zeilen nach dieser `id` nachliefern, dann live; ohne Angabe beginnt der Strom bei den aktuellen Zeilen (keine History) |
| `level`, `source`, `grep` | Filter wie bei `/api/lines`; `source` mehrfach angebbar |

Der Server sendet JSON-Nachrichten, eine je Frame:

```json
{ "type": "line",   "line":   { /* Line */ } }
{ "type": "status", "status": { /* Project */ } }
{ "type": "cleared" }
{ "type": "project_deleted" }
{ "type": "error",  "error":  { "code": "invalid_param", "message": "…" } }
{ "type": "shutdown" }
```

- `shutdown` kommt, wenn der Daemon über `POST /api/shutdown` beendet
  wird, nach den noch ausstehenden `line`- und `status`-Nachrichten;
  danach schließt der Server die Verbindung mit Close-Code 1001.
- Direkt nach dem Verbindungsaufbau kommt eine `status`-Nachricht (das
  `Project`-Objekt im Feld `status`), danach bei jedem Zustandswechsel und
  jedem Sitzungsbeginn.
- `cleared` kommt nach `POST /api/projects/{p}/clear`; danach folgen die
  Zeilen der neuen Sitzung. Der Client verwirft seine angezeigten Zeilen.
- `project_deleted` kommt, wenn das Projekt gelöscht wird; danach schließt
  der Server die Verbindung mit Close-Code 1000.
- Bei ungültigen Parametern (fehlendes oder unbekanntes `project`, `after`
  keine Ganzzahl, ungültige Regex, unbekanntes Level oder unbekannte
  Quelle) sendet der Server genau eine `error`-Nachricht und schließt die
  Verbindung mit Close-Code 1008.
- Zeilen kommen in der Reihenfolge ihrer `id`, ohne Lücken und ohne
  Doppelte.
- Der Client sendet nichts; Filter ändern heißt neu verbinden.

## Was ausdrücklich nicht gilt

- Keine Authentifizierung, kein Zugriff von anderen Rechnern.
- Kein MCP-Server; diese REST-API ist die einzige Programmschnittstelle.
- Keine Schreib- oder Löschzugriffe auf die History über die API — außer
  `send` und `mark`, die Zeilen anfügen, und dem Löschen über
  `POST /api/projects/{p}/clear` und `DELETE /api/projects/{p}`. Einzelne
  Zeilen oder Sitzungen lassen sich nicht löschen.
- Kein Standardprojekt: Projektbezogene Endpunkte ohne `project` (außer
  `release` mit `port`) sind ein Fehler, kein Fallback.
- Keine mehreren Verbindungen je Projekt; keine anderen Transporte als
  seriell (kein Telnet/LAN).
