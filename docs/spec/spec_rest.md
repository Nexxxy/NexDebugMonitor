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
| Web-UI | `GET /` liefert die Web-UI, statische Dateien unter `/ui/…` |

### Fehlerformat

Jeder Fehler (HTTP-Status ≥ 400) hat denselben Body:

```json
{ "error": { "code": "port_not_connected", "message": "Port COM3 ist nicht verbunden (Zustand: released)" } }
```

| HTTP | `code` | Wann |
|---|---|---|
| 400 | `invalid_param` | Parameter fehlt, falscher Typ (z. B. `session=abc`), ungültige Regex, Wert außerhalb des Bereichs |
| 404 | `not_found` | unbekannte Sitzung oder unbekannter Pfad |
| 4xx | `invalid_param` | weitere Client-Fehler der Web-Schicht (z. B. 405 bei falscher Methode) behalten ihren HTTP-Status |
| 409 | `port_not_connected` | `send`/`reset` ohne verbundenen Port |
| 409 | `no_port_configured` | `acquire`, solange kein Port gesetzt ist |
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

**Status** (`Status`):

```json
{
  "version": "0.1.0",
  "state": "connected",
  "state_since": "<datum>T14:01:58.003+01:00",
  "port": "COM3",
  "baud": 115200,
  "session": 12,
  "last_id": 4711,
  "lease_remaining_s": null,
  "last_error": null
}
```

| Feld | Inhalt |
|---|---|
| `state` | `connected`, `connecting` oder `released` (s. [[#Port-Zustände]]) |
| `state_since` | Zeitpunkt des letzten Zustandswechsels |
| `port`, `baud` | aktuelle Konfiguration; `port` ist `null`, solange keiner gesetzt ist |
| `session` | Nummer der laufenden Sitzung, `null` vor der ersten |
| `last_id` | höchste vergebene Zeilen-`id`, `0` bei leerer History |
| `lease_remaining_s` | Restsekunden der Freigabe als Kommazahl (auf 0,1 gerundet), nur im Zustand `released`, sonst `null` |
| `last_error` | letzter Fehler beim Öffnen des Ports (z. B. „Zugriff verweigert“), `null` wenn keiner; ohne konfigurierten Port `"kein Port konfiguriert"` |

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
`boot_marker` (Boot-Marker der Lib). `boot_reason` ist der Reset-Grund aus
dem Boot-Marker der Lib, `null` solange kein Marker kam. `end` ist `null`
für die laufende Sitzung. Die `counts` zählen nur `device`-Zeilen; Regeln
der Sitzungsbildung in [[spec_protokoll#Sitzungen und Boot-Erkennung]].

### Port-Zustände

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
  `last_error: "kein Port konfiguriert"`; der Daemon wartet dann auf
  `PUT /api/config`.
- Jeder Zustandswechsel erzeugt eine Zeile mit `source: "system"`.

---

### `GET /api/status`

Zustand des Daemons. Keine Parameter.

**Response 200:** `Status`

```sh
curl http://127.0.0.1:3333/api/status
```

---

### `GET /api/ports`

Verfügbare serielle Ports des Rechners.

**Response 200:**

```json
{ "ports": [
  { "port": "COM3", "description": "Silicon Labs CP210x USB to UART Bridge", "hwid": "USB VID:PID=10C4:EA60 SER=0001", "in_use": true }
] }
```

`in_use` ist `true` für den Port, den der Daemon gerade geöffnet hat.

---

### `PUT /api/config`

Port und Baudrate setzen. Der Daemon schließt einen offenen Port und öffnet
ihn **immer** neu — auch wenn nur die Baudrate gesetzt wird; das beginnt
eine neue `connect`-Sitzung. Eine laufende Freigabe endet. Die Einstellung
wird gespeichert; `dbgmon serve` ohne `--port`/`--baud` übernimmt beim
nächsten Start die zuletzt gespeicherte.

**Request:**

```json
{ "port": "COM5", "baud": 115200 }
```

Beide Felder optional; fehlende bleiben unverändert. `baud` muss eine
positive Ganzzahl sein.

**Response 200:** `Status` · **Fehler:** 400 `invalid_param`

```sh
curl -X PUT http://127.0.0.1:3333/api/config -H "Content-Type: application/json" -d "{\"port\":\"COM5\"}"
```

---

### `GET /api/lines`

Zeilen aus der History. Alle Parameter optional und kombinierbar.

| Parameter | Bedeutung | Standard |
|---|---|---|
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

- `last_id` ist die höchste `id` der gesamten History (nicht nur der
  Treffer), als Schnappschuss **vor** der Abfrage genommen. Die Treffer sind
  auf `id <= last_id` begrenzt; `last_id` als `after` des nächsten Aufrufs
  liest deshalb lückenlos weiter.
- `truncated` ist `true`, wenn es mehr Treffer gab als `last` zuließ; die
  älteren fehlen dann in der Antwort.

**Fehler:** 400 `invalid_param` (z. B. ungültige Regex), 404 `not_found`
(unbekannte Sitzung)

```sh
# letzte 50 Warnungen und Fehler der laufenden Sitzung
curl "http://127.0.0.1:3333/api/lines?session=current&level=warn&last=50"
# alles nach Zeile 4502
curl "http://127.0.0.1:3333/api/lines?after=4502"
```

---

### `GET /api/wait`

Blockiert, bis eine Zeile auf `pattern` passt, ein Fehlschlag eintritt
oder der Timeout abläuft (Long-Polling).

| Parameter | Bedeutung | Standard |
|---|---|---|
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

**Fehler:** 400 `invalid_param` (fehlendes `pattern`, ungültige Regex,
`timeout` außerhalb des Bereichs)

```sh
curl "http://127.0.0.1:3333/api/wait?pattern=WiFi%20connected&timeout=20&fail_on_error=true"
```

---

### `GET /api/sessions`

Sitzungen, neueste zuerst.

| Parameter | Bedeutung | Standard |
|---|---|---|
| `last` | höchstens so viele Sitzungen (1–1000) | `20` |

**Response 200:** `{ "sessions": [ /* Session … */ ] }`

### `GET /api/sessions/{nr}`

Eine Sitzung; `{nr}` darf `current` sein.

**Response 200:** `Session` · **Fehler:** 404 `not_found`

---

### `POST /api/send`

Text ans Board senden. Der gesendete Text wird als Zeile mit
`source: "host"` in die History geschrieben.

**Request:**

```json
{ "text": "status", "eol": "\r\n" }
```

`eol` optional, Standard `"\r\n"`; `""` sendet ohne Zeilenende.

**Response 200:** `{ "sent_bytes": 8, "line": { /* Line der host-Zeile */ } }`

**Fehler:** 400 `invalid_param`, 409 `port_not_connected`

```sh
curl -X POST http://127.0.0.1:3333/api/send -H "Content-Type: application/json" -d "{\"text\":\"status\"}"
```

---

### `POST /api/mark`

Marker in die History schreiben (`source: "host"`), z. B. „Test X startet“.
Wird nicht ans Board gesendet und funktioniert in jedem Port-Zustand.

**Request:** `{ "text": "flash start" }`

**Response 200:** `{ "line": { /* Line */ } }` — deren `id` taugt als
`after` für spätere Abfragen.

---

### `POST /api/port/release`

Port freigeben (z. B. zum Flashen). Ist er bereits freigegeben, wird der
Lease auf den neuen Timeout gesetzt. Die Freigabe ist in jedem Zustand
möglich, auch in `connecting` (z. B. wenn der Port belegt ist).

**Request** (der Body ist optional; ohne Body gelten die Standardwerte):

```json
{ "timeout_s": 120, "port": "COM3" }
```

| Feld | Bedeutung | Standard |
|---|---|---|
| `timeout_s` | Dauer des Lease, 1–3600 | `120` |
| `port` | nur freigeben, wenn der Daemon **genau diesen** Port konfiguriert hat (Vergleich ohne Groß-/Kleinschreibung) | ohne Angabe: immer freigeben |

**Response 200:**

```json
{ "released": true, "status": { /* Status */ } }
```

- `released: true` — der Port ist geschlossen (die Antwort kommt erst
  danach), `status.state` ist `released`.
- `released: false` — `port` passt nicht zum konfigurierten Port; der
  Daemon ändert nichts.

### `POST /api/port/acquire`

Freigabe beenden, Port wieder öffnen. Im Zustand `connected` oder
`connecting` ohne Wirkung.

**Response 200:** `Status` — der Zustand ist danach `connected` oder, wenn
der Port noch belegt ist, `connecting`.
**Fehler:** 409 `no_port_configured`

```sh
curl -X POST http://127.0.0.1:3333/api/port/release -H "Content-Type: application/json" -d "{\"timeout_s\":60,\"port\":\"COM3\"}"
# … flashen …
curl -X POST http://127.0.0.1:3333/api/port/acquire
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
4. Nur wenn Schritt 2 `released: true` lieferte: `POST /api/port/acquire`
   — **immer**, auch wenn das Flashen fehlschlug oder abgebrochen wurde.
   Fehler werden ignoriert.

Bricht das Skript zwischen 2 und 4 ab, holt der Daemon den Port nach
Ablauf des Lease selbst zurück. Der Hook braucht nur HTTP — keine
installierte CLI.

---

### `POST /api/reset`

Board zurücksetzen: RTS für 100 ms aktiv (zieht bei ESP32-Boards mit
Auto-Reset-Schaltung EN auf low). Startet über die Boot-Erkennung eine
neue Sitzung.

**Request:** kein Body

**Response 200:** `Status` · **Fehler:** 409 `port_not_connected`

---

### `POST /api/shutdown`

Beendet den Daemon geordnet: schreibt die `system`-Zeile
`Daemon wird beendet (<anlass>)`, schließt den COM-Port, beendet offene
`wait`-Aufrufe (Antwort `timeout`) und WebSocket-Verbindungen, schließt
die Datenbank und beendet den Prozess. Eine laufende Freigabe endet
dabei; der Port bleibt geschlossen.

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

WebSocket für den Live-Strom (Web-UI, `dbgmon tail -f`).

| Parameter | Bedeutung |
|---|---|
| `after` | zuerst alle Zeilen nach dieser `id` nachliefern, dann live; ohne Angabe beginnt der Strom bei den aktuellen Zeilen (keine History) |
| `level`, `source`, `grep` | Filter wie bei `/api/lines`; `source` mehrfach angebbar |

Der Server sendet JSON-Nachrichten, eine je Frame:

```json
{ "type": "line",   "line":   { /* Line */ } }
{ "type": "status", "status": { /* Status */ } }
{ "type": "error",  "error":  { "code": "invalid_param", "message": "…" } }
{ "type": "shutdown" }
```

- `shutdown` kommt, wenn der Daemon über `POST /api/shutdown` beendet
  wird, nach den noch ausstehenden `line`- und `status`-Nachrichten;
  danach schließt der Server die Verbindung mit Close-Code 1001.
- Direkt nach dem Verbindungsaufbau kommt eine `status`-Nachricht, danach
  bei jedem Zustandswechsel und jedem Sitzungsbeginn.
- Bei ungültigen Parametern (`after` keine Ganzzahl, ungültige Regex,
  unbekanntes Level oder unbekannte Quelle) sendet der Server genau eine
  `error`-Nachricht und schließt die Verbindung mit Close-Code 1008.
- Zeilen kommen in der Reihenfolge ihrer `id`, ohne Lücken und ohne
  Doppelte.
- Der Client sendet nichts; Filter ändern heißt neu verbinden.

## Was ausdrücklich nicht gilt

- Keine Authentifizierung, kein Zugriff von anderen Rechnern.
- Kein MCP-Server; diese REST-API ist die einzige Programmschnittstelle.
- Keine Schreib- oder Löschzugriffe auf die History über die API — außer
  `send` und `mark`, die Zeilen anfügen.
