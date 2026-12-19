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
| Zugriffsschutz | Der `Host`-Header jeder Anfrage (HTTP und WebSocket) muss genau einmal vorkommen und als Hostname `127.0.0.1`, `localhost` oder `[::1]` nennen (Port beliebig, `::1` nur in Klammern; `localhost.` und ein leerer Port nach dem Doppelpunkt sind abgelehnt); ein vorhandener `Origin`-Header (Schema `http` oder `https`) ebenso. Sonst 403 `forbidden`; beim WebSocket ist die Ablehnung eine HTTP-Antwort 403 ohne Body. Das schützt vor DNS-Rebinding und Anfragen fremder Webseiten |
| Format | Request- und Response-Bodies sind JSON (UTF-8), `Content-Type: application/json` |
| Zeitangaben | ISO 8601 mit Offset, z. B. `<datum>T14:02:11.482+01:00` |
| Regex | Python-`re`-Syntax, Groß-/Kleinschreibung beachtet; `(?i)` am Anfang schaltet das ab |
| Booleans in Query | `true` / `false` |
| Web-UI | `GET /` liefert die Web-UI, statische Dateien unter `/ui/…`; beide mit `Cache-Control: no-cache` |
| Maschinenlesbar | `GET /openapi.json`, `/docs` (Swagger-UI), `/redoc` — automatisch erzeugt, ergänzend; verbindlich ist diese Referenz. Die Beschreibung in `/openapi.json` verweist auf [[howto_api]] und den Handshake |
| Version | Die App-Version (`version`, Format `MAJOR.MINOR.PATCH`, z. B. `0.4.0`) ist zugleich die Version des externen Vertrags (diese REST-API samt Teil-Notes, die CLI [[spec_cli]] und das Zeilenformat [[spec_protokoll]]); abfragbar per `GET /api/handshake`, s. [[#Versionierung]] |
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

Der Daemon verwaltet beliebig viele **Projekte**. Ein Projekt legt optional
einen festen Port fest, hat eine Liste von **Geräten** (MACs) und eigene
Zeilen, Sitzungen und einen eigenen Sitzungszähler; alle Projekte teilen sich
eine Datenbank. Der Daemon hält **eine Verbindung je Port** (eigener Zustand,
eigene Freigabe) — für jeden festen Port und für jeden Port eines bekannten
Board-Chips, der gerade steckt ([[spec_rest_geraete#Eine Verbindung je Port]]);
mehrere Projekte dürfen denselben Port festlegen. Welchem Projekt die Zeilen
einer Verbindung gehören, entscheidet die Zuordnung der Verbindung
([[spec_rest_geraete]]). Zeilen, die sich keinem Projekt zuordnen lassen,
landen im System-Projekt `Unknown`.

- Ein Projekt ist über seine `id` (UUID) **oder** seinen `name` ansprechbar;
  der Parameter `project` akzeptiert beides. Die `id` lässt sich beim Anlegen
  vorgeben und per `PATCH` ändern — so führen zwei Daemons auf verschiedenen
  Rechnern dasselbe Firmware-Projekt unter derselben `id` (die CLI liest sie
  aus der Projekt-Datei `.dbgmon.json`, s. [[spec_cli]]).
- Die Projektangabe ist an allen projektbezogenen Endpunkten **Pflicht**
  (Query-Parameter `project`, auch bei `POST`); es gibt kein
  Standardprojekt. Fehlt sie: 400 `invalid_param`; ist das Projekt unbekannt:
  404 `not_found`. Die Ausnahmen sind `POST /api/port/release`,
  `POST /api/port/acquire` und `POST /api/flash`, die statt `project` auch ein
  `port` entgegennehmen ([[spec_rest_port]], [[spec_rest_flash]]).
- Projektbezogen sind `lines`, `wait`, `sessions`, `sessions/{nr}`, `send`,
  `mark`, `port/acquire`, `port/release`, `reset`, `flash` und `WS /api/stream`.
  Daemonweit, ohne Projektangabe, sind `handshake`, `status`, `ports`,
  `connections*`, `devices*`, `projects*` und `shutdown`.
- Die Zeilen-`id` ist **global**: eine einzige steigende Folge über alle
  Projekte. Ein Cursor (`after`, `before`, `last_id`) gilt immer zusammen mit
  dem Projekt-Filter; `last_id` ist die höchste vergebene Zeilen-`id` des
  Daemons (projektübergreifend) und nur als Cursor zu verwenden.
- Sitzungsnummern und `session=current` beziehen sich auf das Projekt; jedes
  Projekt zählt ab 1.
- Mehrere Projekte dürfen denselben Port festlegen (Vergleich ohne
  Beachtung der Schreibweise; URL-Ports wie `loop://…` ebenso). Der Daemon
  öffnet ihn genau einmal ([[spec_rest_geraete#Eine Verbindung je Port]]).
- Ein Projekt ohne festen Port findet sein Board an jedem automatischen Port:
  Sein **wirksamer Port** ist der Port der Verbindung, die ihm zugeordnet ist
  ([[spec_rest_geraete#Wirksamer Port eines Projekts]]).

### Fehlerformat

Jeder Fehler (HTTP-Status ≥ 400) hat denselben Body:

```json
{ "error": { "code": "port_not_connected", "message": "Port COM3 is not connected (state: released)" } }
```

`message` ist ein englischer, für Menschen gedachter Text; sein Wortlaut ist
**nicht** Teil des Vertrags und kann sich ändern. Clients entscheiden anhand
von HTTP-Status und `code` (und `held_by`/`projects`), nie anhand der Meldung.

Bei `device_owned` (das Board ist für andere Projekte eingetragen, aber nicht
für das angefragte, [[spec_rest_geraete#Geräte und Projekte]]) trägt `error`
zusätzlich `mac`, `projects` (alle Projekte des Geräts als `{ "id", "name" }`,
das letzte zuerst) und `held_by` (das letzte Projekt, `= projects[0]`; für
Clients, die nur ein Projekt je Gerät kennen):

```json
{ "error": { "code": "device_owned", "message": "Board 24:0a:c4:12:34:56 is registered for projects PV-EINK, pet-hwtest — not for wetterstation", "held_by": { "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "name": "PV-EINK" }, "projects": [ { "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "name": "PV-EINK" }, { "id": "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d", "name": "pet-hwtest" } ], "mac": "24:0a:c4:12:34:56" } }
```

Alle anderen Fehler haben nur `code` und `message`.

| HTTP | `code` | Wann |
|---|---|---|
| 400 | `invalid_param` | Parameter fehlt (auch `project`), falscher Typ (z. B. `session=abc`), ungültige Regex, Wert außerhalb des Bereichs, ungültiger Projektname, ungültige Projekt-`id` |
| 404 | `not_found` | unbekanntes Projekt, unbekannte Sitzung oder unbekannter Pfad |
| 4xx | `invalid_param` | weitere Client-Fehler der Web-Schicht (z. B. 405 bei falscher Methode) behalten ihren HTTP-Status |
| 403 | `forbidden` | `Host`- oder `Origin`-Header nennt keinen lokalen Hostnamen ([[#Allgemeines]], Zugriffsschutz) |
| 409 | `port_not_connected` | `send`/`reset` ohne verbundenen Port (auch in den Zuständen `identifying` und `flashing`) oder im Zustand `standby` (die Verbindung ist einem anderen Projekt zugeordnet bzw. keinem, während mehrere Projekte den Port festlegen); `flash` beim Eintritt in `identifying` und während sich der Daemon beendet |
| 409 | `port_flashing` | `release`, `acquire`, `identify`, `assign`, eine Port- oder Baud-Änderung per `PATCH` (auch der Wechsel eines Projekts auf diesen Port) und das Löschen eines Projekts mit diesem Port, während an dem Port ein Flash läuft (Zustand `flashing`, [[spec_rest_flash]]) |
| 409 | `flash_running` | `POST /api/flash`, während an dem Port schon ein Flash läuft |
| 409 | `no_port_configured` | `acquire` bzw. `release` (mit `project`, ohne `port`), solange das Projekt keinen wirksamen Port hat (kein fester Port und gerade kein Board des Projekts verbunden) |
| 409 | `port_released` | `identify` bzw. `assign` mit Neu-Öffnen, während die Verbindung freigegeben ist (Zustand `released`); `flash` bei freigegebenem Port |
| 409 | `device_owned` | die MAC ist nur für andere Projekte eingetragen (neue Kombination Gerät ↔ Projekt): `release` mit `project` ohne `force_flash`, `assign` bzw. `PUT /api/devices/{mac}` ohne `force` ([[spec_rest_geraete#Geräte und Projekte]]) |
| 409 | `system_project` | `PATCH` oder `DELETE` des System-Projekts `Unknown` |
| 409 | `name_taken` | ein Projekt mit diesem Namen existiert schon (auch der reservierte Name `Unknown`) |
| 409 | `id_taken` | `PATCH` mit einer `id`, die ein anderes Projekt hat; `POST` oder `PATCH` mit der Null-UUID des System-Projekts |
| 500 | `internal` | unerwarteter Fehler im Daemon |
| 503 | `esptool_missing` | `POST /api/flash`, ohne dass `esptool` installiert oder startbar ist |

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
  "port_pinned": true,
  "baud": 115200,
  "session": 12,
  "last_id": 4711,
  "lease_remaining_s": null,
  "last_error": null,
  "created": "<datum>T09:30:00.000+01:00",
  "system": false,
  "devices": [ { "mac": "24:0a:c4:12:34:56", "label": "Küche", "port": "COM3" } ],
  "board": "own",
  "board_owner": null,
  "flash": null
}
```

| Feld | Inhalt |
|---|---|
| `id` | UUID (String) in kanonischer Form mit Bindestrichen (36 Zeichen), kleingeschrieben; beim Anlegen optional vorgebbar, sonst erzeugt der Daemon eine zufällige UUID (Version 4); per `PATCH` änderbar |
| `name` | 1–40 Zeichen (nach dem Entfernen von Leerraum am Anfang und Ende), ohne Beachtung von Groß-/Kleinschreibung eindeutig, ohne Steuerzeichen, sieht nicht wie eine UUID aus |
| `state` | `connected`, `standby`, `connecting`, `identifying`, `flashing`, `released` oder `no_port` (s. [[#Port-Zustände]]) |
| `state_since` | Zeitpunkt des letzten Zustandswechsels |
| `port` | der **wirksame Port** des Projekts ([[spec_rest_geraete#Wirksamer Port eines Projekts]]): der feste Port, sonst der Port der Verbindung, die dem Projekt gerade zugeordnet ist; `null`, wenn es keinen gibt |
| `port_pinned` | `true`, wenn das Projekt einen festen Port festlegt (dann ist `port` dieser Port, gesetzt per `POST`/`PATCH` mit `port`); `false`, wenn `port` automatisch gefunden ist bzw. `null` |
| `baud` | Baudrate des Projekts, Standard `115200` |
| `session` | Nummer der laufenden Sitzung des Projekts, `null` vor der ersten |
| `last_id` | höchste vergebene Zeilen-`id` des Daemons (projektübergreifend), `0` bei leerer History; nur als Cursor zu verwenden |
| `lease_remaining_s` | Restsekunden der Freigabe als Kommazahl (auf 0,1 gerundet), nur im Zustand `released`, sonst `null` (auch in `flashing`) |
| `last_error` | letzter Fehler beim Öffnen des Ports (Text des Betriebssystems, z. B. „Access is denied“), `null` wenn keiner; im Zustand `no_port` immer `null` |
| `created` | Anlegezeitpunkt des Projekts |
| `system` | `true` nur beim System-Projekt `Unknown` ([[spec_rest_geraete#Das Projekt „Unknown“]]) |
| `devices` | Liste `{ "mac", "label", "port" }` der Geräte, die für das Projekt eingetragen sind (auch solche, die zusätzlich für andere Projekte eingetragen sind, [[spec_rest_geraete#Geräte und Projekte]]); `port` ist der Port, an dem das Gerät gerade identifiziert steckt, sonst `null` |
| `board` | was an der Verbindung des wirksamen Ports hängt, aus Sicht dieses Projekts: `own` (Verbindung diesem Projekt zugeordnet), `other` (einem anderen Projekt zugeordnet), `unknown` (niemandem zugeordnet — auch solange für den festen Port noch keine Verbindung läuft), `null` (kein wirksamer Port, Zustand `no_port`) |
| `board_owner` | bei `other`: `{ "id", "name" }` des Projekts, dem die Verbindung zugeordnet ist; sonst `null` |
| `flash` | der laufende `FlashJob` am wirksamen Port des Projekts ([[spec_rest_flash#FlashJob (Datenobjekt)]]), sonst `null`; nur im Zustand `flashing` gesetzt |

`state`, `state_since`, `lease_remaining_s` und `last_error` beschreiben die
Verbindung des wirksamen Ports; Projekte mit demselben Port zeigen
dieselben Werte — mit einer Ausnahme: Ist die Verbindung `connected`, aber
einem anderen Projekt zugeordnet (`board: "other"`) oder keinem, während
mehrere Projekte den Port festlegen (`board: "unknown"`), zeigt das Projekt
`standby` (s. [[#Port-Zustände]]). `session` ist projekteigen.

**Verbindung** (`Connection`, eine je Port) und **Gerät** (`Device`) — die
Objekte und ihre Regeln stehen in [[spec_rest_geraete#Datenobjekte]].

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

`reason` ist einer von `connect` (Port geöffnet; nicht beim Wiederöffnen nach
einem Flash über den Daemon, s. [[spec_rest_flash#Ablauf]]), `rom_reset`
(Bootloader-Meldung `rst:0x…`), `millis_jump` (Board-Zeit zurückgesprungen),
`boot_marker` (Boot-Marker der Lib), `clear` (Verlauf des Projekts bei
offener Verbindung gelöscht, s. `POST /api/projects/{p}/clear` in [[spec_rest_projekte]]),
`assign` (die Verbindung wurde dem Projekt zugeordnet, s.
[[spec_rest_geraete#Nachträgliche Zuordnung]]). `boot_reason` ist der Reset-Grund aus
dem Boot-Marker der Lib, `null` solange kein Marker kam. `end` ist `null`
für die laufende Sitzung. `end_reason` sagt, warum eine Sitzung **ohne**
Nachfolgerin endete: `port_removed` (Port per `PATCH` entfernt) oder
`device_left` (die Verbindung wurde einem anderen Projekt zugeordnet);
sonst ist es `null` — bei der laufenden Sitzung und bei einer Sitzung, die
mit dem Beginn der nächsten endete (deren `reason` nennt den Grund). Abstecken
des Boards beendet keine Sitzung vorzeitig; die nächste Sitzung des Projekts
beendet sie. Die `counts` zählen nur
`device`-Zeilen; Regeln der Sitzungsbildung in
[[spec_protokoll#Sitzungen und Boot-Erkennung]].

### Port-Zustände

Jede Verbindung (je Port) hat ihren eigenen Zustand; ein Projekt zeigt den
Zustand der Verbindung seines wirksamen Ports — außer `standby`, den es
nur aus Projekt-Sicht gibt (die `Connection` selbst steht dann auf
`connected`).

| Zustand | Bedeutung |
|---|---|
| `connected` | Port offen, Daten fließen; aus Projekt-Sicht: und die Verbindung ist diesem Projekt zugeordnet (`board: "own"`) — oder keinem (`board: "unknown"`), und das Projekt ist das einzige, das den Port festlegt (`Unknown` zählt nicht) |
| `standby` | nur Projekt-Sicht, nur bei festem Port: Port offen, aber die Verbindung ist einem anderen Projekt zugeordnet (`board: "other"`) oder keinem, während mehrere Projekte den Port festlegen (`board: "unknown"`, [[spec_rest_geraete#Zuordnung]]). Kommt ein Projekt an den Port dazu oder geht eines weg (anlegen, Port ändern bzw. entfernen, löschen), wechselt der Zustand der anderen entsprechend. `send`/`reset` sind 409 `port_not_connected`; `release` und `acquire` sind erlaubt (Flashen ist der Weg, das Board zu übernehmen), `lines`, `wait` und der Strom unverändert |
| `connecting` | Port soll offen sein, ist es nicht (Board fehlt, Port belegt); der Daemon versucht es jede Sekunde erneut |
| `identifying` | Port kurz geschlossen, `esptool` liest die MAC; das Board startet danach neu. Danach `connected` (bzw. `connecting`). `send`/`reset` sind 409 `port_not_connected` |
| `flashing` | der Daemon flasht den Port selbst (`esptool` als Kindprozess, [[spec_rest_flash]]); Port geschlossen, alle Projekte mit diesem Port zeigen `flashing`, `lease_remaining_s` ist `null`. `send`/`reset` sind 409 `port_not_connected`, `release`, `acquire`, `identify`, `assign` und Port-/Baud-Änderungen 409 `port_flashing`; `mark`, `lines`, `wait` und der Strom unverändert. Der Wechsel nach und aus `flashing` erzeugt keine eigene Zeile — die beiden Flash-Zeilen stehen an ihrer Stelle. Danach `connected` (bzw. `connecting`) |
| `released` | Port auf Anfrage freigegeben, der Daemon fasst ihn nicht an |
| `no_port` | kein wirksamer Port: kein fester Port und gerade kein Board dieses Projekts verbunden; für das Projekt öffnet der Daemon nichts und versucht nichts erneut |

- Eine Freigabe ist ein **Lease**: Sie gilt höchstens `timeout_s` Sekunden.
  Danach wechselt der Daemon selbst nach `connecting`.
- Beim Öffnen setzt der Daemon DTR und RTS **nicht** — das Verbinden setzt
  das Board nicht zurück.
- `no_port` gilt für Projekte ohne festen Port (angelegt ohne Port, ohne Port
  aus der Datenbank gestartet, Port entfernt, [[spec_rest_projekte]]), solange
  ihnen keine Verbindung zugeordnet ist. `last_error` ist dann `null`, es
  entstehen keine Wiederholungs-Zeilen. Das Projekt wartet auf sein Board
  (Zuordnung per Boot-Marker, bekanntem Gerät oder Auswahl an einem
  automatischen Port, [[spec_rest_geraete#Zuordnung]]) oder auf
  `PATCH /api/projects/{p}` mit `port`; `send` und `reset` sind 409
  `port_not_connected`, `acquire` und `release` (ohne `port`) 409
  `no_port_configured`. Wird ihm eine Verbindung zugeordnet, zeigt es deren
  Zustand; endet die Zuordnung (Board abgesteckt), ist es wieder `no_port`.
- Jeder Zustandswechsel erzeugt eine Zeile mit `source: "system"` im
  Verlauf des zugeordneten Projekts, ohne Zuordnung in `Unknown`.

---

### `GET /api/handshake`

Erster Aufruf eines fremden Projekts (daemonweit): liefert die Version des
Daemons, vergleicht optional mit der Version, die der Client kennt, nennt die
Doku-Pfade und sagt auf Wunsch, wie es um das Board des Projekts steht.

| Parameter | Typ | Bedeutung |
|---|---|---|
| `version` | `MAJOR.MINOR.PATCH` | optional; die Version, die der Client kennt |
| `project` | `id` oder `name` | optional (leer gilt als fehlend); das Projekt, dessen Board-Stand die Antwort mitliefert |

**Response 200:**

```json
{
  "service": "debugMonitor",
  "version": "0.4.0",
  "client_version": "0.4.0",
  "spec_changed": false,
  "breaking": false,
  "project": null,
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
| `project` | ohne `project` im Request `null`, sonst das `Project` mit `board`, `board_owner` und `devices` — so erfährt ein fremdes Projekt beim Start „dein Board steckt“ (`own`), „Board von X“ (`other`) oder „unbekannt“ |
| `docs` | absolute Pfade im debugMonitor-Checkout, aus dem der Daemon läuft; `root` ist `null`, wenn es dort kein `docs/` gibt, jeder Datei-Eintrag `null`, wenn die Datei fehlt; `openapi` ist immer `/openapi.json` |
| `docs.lib` | Pfad der Referenz-Kopie der Firmware-Lib (`lib/NexLogMonitor`, Verzeichnis); `null`, wenn sie fehlt. Daraus sind Kern-Dateien zu übernehmen, [[spec_lib]] |
| `docs.lib_spec` | Pfad von `docs/spec/spec_lib.md` (Kern und Abgleichspflicht); `null`, wenn die Datei fehlt |

`spec_changed: true` heißt für den Client: die Spec ab `docs.entry` neu
lesen, bevor er weiterarbeitet (bei `breaking: true` zwingend), und die eigene
Lib-Kopie gegen die Referenz in `docs.lib` prüfen (`dbgmon lib check`,
[[spec_lib]]). Die Antwort
enthält keinen Changelog — was sich geändert hat, steht in der Spec (Ist-Stand)
und im git-Log von debugMonitor.

**Fehler:** 400 `invalid_param`, wenn `version` nicht `MAJOR.MINOR.PATCH`
ist; 404 `not_found`, wenn `project` unbekannt ist.

```sh
curl.exe -s --max-time 2 "http://127.0.0.1:3333/api/handshake?version=0.4.0"
```

---

### `GET /api/status`

Zustand des Daemons, aller Projekte und aller Verbindungen (daemonweit,
Liveness-Check für Start-/Stopp-Skripte und Web-UI). Keine Parameter.

**Response 200:**

```json
{ "version": "0.4.0", "projects": [ /* Project … */ ], "connections": [ /* Connection … */ ] }
```

`version` ist die App-Version, zugleich die Vertragsversion
([[#Versionierung]]). `projects` steht mit dem System-Projekt `Unknown`
zuerst, danach nach `created` sortiert; `connections` ist nach Port sortiert.

```sh
curl http://127.0.0.1:3333/api/status
```

---

### `GET /api/ports`

Verfügbare serielle Ports des Rechners.

**Response 200:**

```json
{ "ports": [
  { "port": "COM3", "description": "Silicon Labs CP210x USB to UART Bridge", "hwid": "USB VID:PID=10C4:EA60 SER=0001", "in_use": true, "used_by": "wetterstation", "mac": "24:0a:c4:12:34:56", "auto": true }
] }
```

`in_use` ist `true`, wenn der Daemon den Port offen hält. `used_by` ist der
Name des Projekts, dem die Verbindung zugeordnet ist, sonst `null`; `mac` ist
die MAC der Verbindung, `null` ohne Identität `known`. `auto` ist `true`, wenn
der Daemon den Port automatisch öffnet — bekannter Board-Chip, nicht in
`DBGMON_IGNORE_PORTS`, Port-Wächter eingeschaltet
([[spec_rest_geraete#Automatische Ports (Port-Wächter)]]); sonst `false`.

Alle weiteren Endpunkte stehen in den Teil-Notes ([[#Endpunkte nach Teil-Note]]).

## Was ausdrücklich nicht gilt

- Keine Authentifizierung, kein Zugriff von anderen Rechnern.
- Kein MCP-Server; diese REST-API ist die einzige Programmschnittstelle.
- Keine Schreib- oder Löschzugriffe auf die History über die API — außer
  `send` und `mark`, die Zeilen anfügen, und dem Löschen über
  `POST /api/projects/{p}/clear` und `DELETE /api/projects/{p}`. Einzelne
  Zeilen oder Sitzungen lassen sich nicht löschen. Das Zuordnen einer
  Verbindung verschiebt Zeilen aus `Unknown` ins Projekt
  ([[spec_rest_geraete#Nachträgliche Zuordnung]]).
- Kein Standardprojekt: Projektbezogene Endpunkte ohne `project` (außer
  `release` und `acquire` mit `port`) sind ein Fehler, kein Fallback.
- Kein zweiter fester Port je Projekt; keine anderen Transporte als
  seriell (kein Telnet/LAN).
- Kein Merken, wo ein Board zuletzt steckte: Der wirksame Port eines Projekts
  ohne festen Port ist reiner Laufzeit-Zustand.

## Endpunkte nach Teil-Note

Diese Note trägt, was für alle Endpunkte gilt: Allgemeines, Projektangabe,
Fehlerformat, die Datenobjekte, die Port-Zustände, die Versionierung sowie
`GET /api/handshake`, `GET /api/status` und `GET /api/ports`. Die übrigen
Endpunkte stehen in sechs Teil-Notes:

| Note | Endpunkte |
|---|---|
| [[spec_rest_projekte]] | `GET`/`POST /api/projects`, `GET`/`PATCH`/`DELETE /api/projects/{p}` (Projekt-`id` vorgeben, umschlüsseln, Port entfernen), `POST /api/projects/{p}/clear` |
| [[spec_rest_geraete]] | Identität, Zuordnung, Zeilen-Routing, RAM-Puffer, System-Projekt `Unknown`; `GET /api/connections`, `POST /api/connections/identify\|assign\|dismiss`, `GET /api/devices`, `PUT`/`DELETE /api/devices/{mac}` |
| [[spec_rest_zeilen]] | `GET /api/lines`, `GET /api/wait`, `GET /api/sessions`, `GET /api/sessions/{nr}`, `POST /api/send`, `POST /api/mark` |
| [[spec_rest_port]] | `POST /api/port/release`, `POST /api/port/acquire`, Flash-Hook (Vertrag für Flash-Werkzeuge), `POST /api/reset` |
| [[spec_rest_flash]] | `POST /api/flash`, `GET /api/flash/{job}`, `GET /api/flash` (Flashen über den Daemon), `FlashJob` |
| [[spec_rest_stream]] | `POST /api/shutdown`, `WS /api/stream` |
