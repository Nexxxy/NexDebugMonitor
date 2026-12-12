---
type: spec
topic: api
status: aktuell
hub: true
---

# REST-API — vollständige Referenz

Die gesamte HTTP-Schnittstelle des Daemons: jeder Endpunkt mit Parametern,
Request, Response und Fehlern. Präsens, **datumsfrei**. Diese Hub-Note
enthält das Gemeinsame (Allgemeines, Projektangabe, Fehlerformat,
Datenobjekte, Port-Zustände); die Endpunkte stehen in Teil-Notes
([[#Endpunkte nach Teil-Note]]). Die Umsetzung steht in [[arch]], die
Begründung in [[decisions]]. Die CLI, die auf dieser API aufsetzt, steht in
[[spec_cli]]; Herkunft und Bedeutung der Zeilen-Felder in [[spec_protokoll]].
Einstieg für fremde Projekte: [[howto_api]].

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
| Maschinenlesbar | `GET /openapi.json`, `/docs` (Swagger-UI), `/redoc` — automatisch erzeugt, ergänzend; verbindlich ist diese Referenz. Die Beschreibung in `/openapi.json` verweist auf [[howto_api]] und den Handshake |
| Version | Die App-Version (`version`, Format `MAJOR.MINOR.PATCH`, z. B. `0.3.0`) ist zugleich die Version des externen Vertrags (diese REST-API samt Teil-Notes, die CLI [[spec_cli]] und das Zeilenformat [[spec_protokoll]]); abfragbar per `GET /api/handshake`, s. [[#Versionierung]] |
| Versions-Header | Jede HTTP-Antwort des Daemons (alle Pfade, auch Fehler, `/openapi.json` und Web-UI) trägt `X-Dbgmon-Version` (die Version); der WebSocket `WS /api/stream` ist ausgenommen |

### Versionierung

Es gibt **eine** Version: die App-Version. Sie versioniert den gesamten
externen Vertrag (diese REST-API samt Teil-Notes, [[spec_cli]],
[[spec_protokoll]]) und steigt mit jedem Release — auch bei reinen
UI-Änderungen. Ein fremdes Projekt bemerkt so jedes Release und sieht die
Spec durch.

- Die Version folgt SemVer (`MAJOR.MINOR.PATCH`). Ein Client vergleicht sie
  mit der Version, die er kennt, am einfachsten per `GET /api/handshake`
  ([[#`GET /api/handshake`]]). `X-Dbgmon-Version` zeigt eine Änderung auch
  mitten in einer Sitzung.
- **`breaking`-Regel:** Als inkompatibel gilt der Wechsel, wenn sich `MAJOR`
  unterscheidet — oder, solange beide `MAJOR` `0` sind, wenn sich `MINOR`
  unterscheidet. Unterscheidet sich nur `PATCH`, ist er kompatibel.
- **Pflicht des Clients:** Weicht die Version von der ab, die das fremde
  Projekt kennt, **muss** es diese Spec (mit Teil-Notes), [[spec_cli]] und
  [[spec_protokoll]] auf Änderungen durchsehen, bevor es weiterarbeitet; bei
  `breaking: true` passt es zuerst den eigenen Code an. Die Änderungen sind
  per `git log -- docs/spec` im debugMonitor-Repository nachvollziehbar.
  Ablauf: [[howto_api]].
- **Arbeitsstand:** Wer den Arbeitsstand zwischen Releases aus dem
  Repository nutzt, bekommt keine Warnung — dort kann sich der Vertrag ändern,
  ohne dass die Version steigt. Sichtbar wird es erst mit dem Release.

### Projekte und Projektangabe

Der Daemon verwaltet beliebig viele **Projekte**. Jedes Projekt hat genau
**eine** serielle Verbindung (eigener Zustand, eigene Freigabe, eigener
Sitzungszähler) sowie eigene Zeilen und Sitzungen; alle Projekte teilen sich
eine Datenbank. Mehrere COM-Ports können so gleichzeitig an verschiedenen
Projekten hängen.

- Ein Projekt ist über seine `id` (UUID) **oder** seinen `name` ansprechbar;
  der Parameter `project` akzeptiert beides. Die `id` lässt sich beim Anlegen
  vorgeben und per `PATCH` ändern — so führen zwei Daemons auf verschiedenen
  Rechnern dasselbe Firmware-Projekt unter derselben `id` (die CLI liest sie
  aus der Projekt-Datei `.dbgmon.json`, s. [[spec_cli]]).
- Die Projektangabe ist an allen projektbezogenen Endpunkten **Pflicht**
  (Query-Parameter `project`, auch bei `POST`); es gibt kein
  Standardprojekt. Fehlt sie: 400 `invalid_param`; ist das Projekt unbekannt:
  404 `not_found`. Die einzige Ausnahme ist `POST /api/port/release`, das statt
  `project` ein `port` entgegennimmt ([[spec_rest_port]]).
- Projektbezogen sind `lines`, `wait`, `sessions`, `sessions/{nr}`, `send`,
  `mark`, `port/acquire`, `port/release`, `reset` und `WS /api/stream`.
  Daemonweit, ohne Projektangabe, sind `handshake`, `status`, `ports`,
  `projects*` und `shutdown`.
- Die Zeilen-`id` ist **global**: eine einzige steigende Folge über alle
  Projekte. Ein Cursor (`after`, `before`, `last_id`) gilt immer zusammen mit
  dem Projekt-Filter; `last_id` ist die höchste vergebene Zeilen-`id` des
  Daemons (projektübergreifend) und nur als Cursor zu verwenden.
- Sitzungsnummern und `session=current` beziehen sich auf das Projekt; jedes
  Projekt zählt ab 1.
- Zwei Projekte können nicht denselben Port (Vergleich ohne Beachtung der
  Schreibweise) konfigurieren: 409 `port_in_use`. Mit `take_over: true`
  übernimmt ein Projekt den Port stattdessen vom haltenden Projekt
  ([[spec_rest_projekte#Port-Übernahme (take_over)]]). URL-Ports (`loop://…`,
  enthalten `://`) sind von der Prüfung ausgenommen.

### Fehlerformat

Jeder Fehler (HTTP-Status ≥ 400) hat denselben Body:

```json
{ "error": { "code": "port_not_connected", "message": "Port COM3 is not connected (state: released)" } }
```

`message` ist ein englischer, für Menschen gedachter Text; sein Wortlaut ist
**nicht** Teil des Vertrags und kann sich ändern. Clients entscheiden anhand
von HTTP-Status und `code` (und `held_by`), nie anhand der Meldung.

Bei `port_in_use` und `port_released` trägt `error` zusätzlich `held_by`
mit `id` und `name` des Projekts, das den Port konfiguriert hat:

```json
{ "error": { "code": "port_in_use", "message": "Port COM3 is already configured in project PV-EINK — take it over with \"take_over\": true", "held_by": { "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "name": "PV-EINK" } } }
```

Alle anderen Fehler haben nur `code` und `message`.

| HTTP | `code` | Wann |
|---|---|---|
| 400 | `invalid_param` | Parameter fehlt (auch `project`), falscher Typ (z. B. `session=abc`), ungültige Regex, Wert außerhalb des Bereichs, ungültiger Projektname, ungültige Projekt-`id` |
| 404 | `not_found` | unbekanntes Projekt, unbekannte Sitzung oder unbekannter Pfad |
| 4xx | `invalid_param` | weitere Client-Fehler der Web-Schicht (z. B. 405 bei falscher Methode) behalten ihren HTTP-Status |
| 409 | `port_not_connected` | `send`/`reset` ohne verbundenen Port |
| 409 | `no_port_configured` | `acquire` bzw. `release` (mit `project`, ohne `port`), solange das Projekt keinen Port hat |
| 409 | `port_in_use` | ein anderes Projekt hat denselben Port konfiguriert (ohne `take_over`) |
| 409 | `port_released` | `take_over`, während das haltende Projekt den Port freigegeben hat (Zustand `released`) |
| 409 | `name_taken` | ein Projekt mit diesem Namen existiert schon |
| 409 | `id_taken` | `PATCH` mit einer `id`, die ein anderes Projekt hat |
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
`mark`) haben `info`; `system`-Zeilen haben `info`, bei Öffnungsfehler und
Verbindungsverlust `warn`.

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
| `id` | UUID (String) in kanonischer Form mit Bindestrichen (36 Zeichen), kleingeschrieben; beim Anlegen optional vorgebbar, sonst erzeugt der Daemon eine zufällige UUID (Version 4); per `PATCH` änderbar |
| `name` | 1–40 Zeichen (nach dem Entfernen von Leerraum am Anfang und Ende), ohne Beachtung von Groß-/Kleinschreibung eindeutig, ohne Steuerzeichen, sieht nicht wie eine UUID aus |
| `state` | `connected`, `connecting`, `released` oder `no_port` (s. [[#Port-Zustände]]) |
| `state_since` | Zeitpunkt des letzten Zustandswechsels |
| `port`, `baud` | aktuelle Konfiguration des Projekts; `port` ist `null`, solange keiner gesetzt ist; `baud` Standard `115200` |
| `session` | Nummer der laufenden Sitzung des Projekts, `null` vor der ersten |
| `last_id` | höchste vergebene Zeilen-`id` des Daemons (projektübergreifend), `0` bei leerer History; nur als Cursor zu verwenden |
| `lease_remaining_s` | Restsekunden der Freigabe als Kommazahl (auf 0,1 gerundet), nur im Zustand `released`, sonst `null` |
| `last_error` | letzter Fehler beim Öffnen des Ports (Text des Betriebssystems, z. B. „Access is denied“), `null` wenn keiner; im Zustand `no_port` immer `null` |
| `created` | Anlegezeitpunkt des Projekts |

**Sitzung** (`Session`):

```json
{
  "session": 12,
  "start": "<datum>T14:01:58.010+01:00",
  "end": null,
  "end_reason": null,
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
offener Verbindung gelöscht, s. `POST /api/projects/{p}/clear` in [[spec_rest_projekte]]). `boot_reason` ist der Reset-Grund aus
dem Boot-Marker der Lib, `null` solange kein Marker kam. `end` ist `null`
für die laufende Sitzung. `end_reason` sagt, warum eine Sitzung **ohne**
Nachfolgerin endete: `port_removed` (Port per `PATCH` entfernt) oder
`port_taken` (Port von einem anderen Projekt übernommen); sonst ist es
`null` — bei der laufenden Sitzung und bei einer Sitzung, die mit dem Beginn
der nächsten endete (deren `reason` nennt den Grund). Die `counts` zählen nur
`device`-Zeilen; Regeln der Sitzungsbildung in
[[spec_protokoll#Sitzungen und Boot-Erkennung]].

### Port-Zustände

Jedes Projekt hat seinen eigenen Zustand.

| Zustand | Bedeutung |
|---|---|
| `connected` | Port offen, Daten fließen |
| `connecting` | Port soll offen sein, ist es nicht (Board fehlt, Port belegt); der Daemon versucht es jede Sekunde erneut |
| `released` | Port auf Anfrage freigegeben, der Daemon fasst ihn nicht an |
| `no_port` | kein Port konfiguriert; der Daemon öffnet nichts und versucht nichts erneut |

- Eine Freigabe ist ein **Lease**: Sie gilt höchstens `timeout_s` Sekunden.
  Danach wechselt der Daemon selbst nach `connecting`.
- Beim Öffnen setzt der Daemon DTR und RTS **nicht** — das Verbinden setzt
  das Board nicht zurück.
- `no_port` gilt für Projekte, die ohne Port angelegt werden oder ohne Port
  aus der Datenbank starten, und nach dem Entfernen bzw. der Übernahme des
  Ports ([[spec_rest_projekte]]). `last_error` ist dann `null`, es entstehen
  keine Wiederholungs-Zeilen. Das Projekt wartet auf
  `PATCH /api/projects/{p}` mit `port`; `send` und `reset` sind 409
  `port_not_connected`, `acquire` und `release` (ohne `port`) 409
  `no_port_configured`.
- Jeder Zustandswechsel erzeugt eine Zeile mit `source: "system"` im
  Verlauf des Projekts.

---

### `GET /api/handshake`

Erster Aufruf eines fremden Projekts (daemonweit, ohne `project`): liefert
die Version des Daemons, vergleicht optional mit der Version, die der Client
kennt, und nennt die Doku-Pfade.

| Parameter | Typ | Bedeutung |
|---|---|---|
| `version` | `MAJOR.MINOR.PATCH` | optional; die Version, die der Client kennt |

**Response 200:**

```json
{
  "service": "debugMonitor",
  "version": "0.3.0",
  "client_version": "0.3.0",
  "spec_changed": false,
  "breaking": false,
  "docs": {
    "root": "D:\\projekte\\arduino\\debugMonitor",
    "entry": "D:\\projekte\\arduino\\debugMonitor\\docs\\howto\\howto_api.md",
    "rest": "D:\\projekte\\arduino\\debugMonitor\\docs\\spec\\spec_rest.md",
    "cli": "D:\\projekte\\arduino\\debugMonitor\\docs\\spec\\spec_cli.md",
    "protocol": "D:\\projekte\\arduino\\debugMonitor\\docs\\spec\\spec_protokoll.md",
    "lib": "D:\\projekte\\arduino\\debugMonitor\\lib\\NexLogMonitor",
    "lib_spec": "D:\\projekte\\arduino\\debugMonitor\\docs\\spec\\spec_lib.md",
    "openapi": "/openapi.json"
  }
}
```

| Feld | Inhalt |
|---|---|
| `version` | Version des Daemons ([[#Versionierung]]) |
| `client_version` | der übergebene Wert, sonst `null` |
| `spec_changed` | `null` ohne `version`, sonst `true`, wenn sich die Versionen unterscheiden |
| `breaking` | `null` ohne `version`, sonst `true`, wenn sich `MAJOR` unterscheidet oder beide `MAJOR` `0` sind und sich `MINOR` unterscheidet; unterscheidet sich nur `PATCH`, `false` |
| `docs` | absolute Pfade im debugMonitor-Checkout, aus dem der Daemon läuft; `root` ist `null`, wenn es dort kein `docs/` gibt, jeder Datei-Eintrag `null`, wenn die Datei fehlt; `openapi` ist immer `/openapi.json` |
| `docs.lib` | Pfad der Referenz-Kopie der Firmware-Lib (`lib/NexLogMonitor`, Verzeichnis); `null`, wenn sie fehlt. Daraus sind Kern-Dateien zu übernehmen, [[spec_lib]] |
| `docs.lib_spec` | Pfad von `docs/spec/spec_lib.md` (Kern und Abgleichspflicht); `null`, wenn die Datei fehlt |

`spec_changed: true` heißt für den Client: die Spec ab `docs.entry` neu
lesen, bevor er weiterarbeitet (bei `breaking: true` zwingend), und die eigene
Lib-Kopie gegen die Referenz in `docs.lib` prüfen (`dbgmon lib check`,
[[spec_lib]]). Die Antwort
enthält keinen Changelog — was sich geändert hat, steht in der Spec (Ist-Stand)
und im git-Log von debugMonitor.

**Fehler:** 400 `invalid_param`, wenn `version` nicht `MAJOR.MINOR.PATCH` ist.

```sh
curl.exe -s --max-time 2 "http://127.0.0.1:3333/api/handshake?version=0.3.0"
```

---

### `GET /api/status`

Zustand des Daemons und aller Projekte (daemonweit, Liveness-Check für
Start-/Stopp-Skripte und Web-UI). Keine Parameter.

**Response 200:**

```json
{ "version": "0.3.0", "projects": [ /* Project … */ ] }
```

`version` ist die App-Version, zugleich die Vertragsversion
([[#Versionierung]]). `projects` ist nach `created` sortiert.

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

Alle weiteren Endpunkte stehen in den Teil-Notes ([[#Endpunkte nach Teil-Note]]).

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

## Endpunkte nach Teil-Note

Diese Note trägt, was für alle Endpunkte gilt: Allgemeines, Projektangabe,
Fehlerformat, die Datenobjekte, die Port-Zustände, die Versionierung sowie
`GET /api/handshake`, `GET /api/status` und `GET /api/ports`. Die übrigen Endpunkte stehen in vier Teil-Notes:

| Note | Endpunkte |
|---|---|
| [[spec_rest_projekte]] | `GET`/`POST /api/projects`, `GET`/`PATCH`/`DELETE /api/projects/{p}` (Projekt-`id` vorgeben, umschlüsseln, Port entfernen, Port übernehmen), `POST /api/projects/{p}/clear` |
| [[spec_rest_zeilen]] | `GET /api/lines`, `GET /api/wait`, `GET /api/sessions`, `GET /api/sessions/{nr}`, `POST /api/send`, `POST /api/mark` |
| [[spec_rest_port]] | `POST /api/port/release`, `POST /api/port/acquire`, Flash-Hook (Vertrag für Flash-Werkzeuge), `POST /api/reset` |
| [[spec_rest_stream]] | `POST /api/shutdown`, `WS /api/stream` |
