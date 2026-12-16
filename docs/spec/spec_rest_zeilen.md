---
type: spec
topic: api
status: aktuell
teil_von: spec_rest
---

# REST: Zeilen, Warten, Sitzungen, Senden und Marker

Teil der REST-Referenz ([[spec_rest]]: Allgemeines, Fehlerformat,
Datenobjekte). Alle Endpunkte hier sind projektbezogen: Der Parameter
`project` ist Pflicht. Welche Zeilen in welchem Projekt landen, regelt das
Routing ([[spec_rest_geraete#Zeilen-Routing]]).

## `GET /api/lines`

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

## `GET /api/wait`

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

Wird das Projekt während des Wartens gelöscht oder bekommt es eine neue
`id`, endet der Aufruf mit `timeout`.

**Fehler:** 400 `invalid_param` (fehlendes `project` oder `pattern`,
ungültige Regex, `timeout` außerhalb des Bereichs), 404 `not_found`
(unbekanntes Projekt)

```sh
curl "http://127.0.0.1:3333/api/wait?project=wetterstation&pattern=WiFi%20connected&timeout=20&fail_on_error=true"
```

---

## `GET /api/sessions`

Sitzungen eines Projekts, neueste zuerst.

| Parameter | Bedeutung | Standard |
|---|---|---|
| `project` | Projekt (`id` oder `name`) — **Pflicht** | — |
| `last` | höchstens so viele Sitzungen (1–1000) | `20` |

**Response 200:** `{ "sessions": [ /* Session … */ ] }` ·
**Fehler:** 400 `invalid_param`, 404 `not_found`

## `GET /api/sessions/{nr}`

Eine Sitzung des Projekts (Parameter `project`, **Pflicht**); `{nr}` darf
`current` sein.

**Response 200:** `Session` · **Fehler:** 400 `invalid_param`, 404 `not_found`
(unbekanntes Projekt oder unbekannte Sitzung)

---

## `POST /api/send`

Text ans Board des Projekts senden (Query-Parameter `project`, **Pflicht**).
Der gesendete Text wird als Zeile mit `source: "host"` in die History des
Projekts geschrieben.

**Request:**

```json
{ "text": "status", "eol": "\r\n", "obfuscate": false }
```

`eol` optional, Standard `"\r\n"`; `""` sendet ohne Zeilenende.

`obfuscate` optional (Bool, Standard `false`), für Geheimnisse wie Passwörter
oder Schlüssel. Bei `true` gehen `text + eol` unverändert ans Board und
`sent_bytes` ist die echte Byte-Anzahl, aber die host-Zeile in History, DB,
Stream und Response trägt den festen Platzhalter `text: "***"` (unabhängig
von der Länge des Geheimnisses) und `raw: "***" + eol`. Ein Nicht-Bool ist
400 `invalid_param`. Gibt die Firmware empfangene Befehle als Echo aus,
landet das Geheimnis trotzdem als `device`-Zeile im Verlauf — das kann der
Host nicht verhindern.

**Response 200:** `{ "sent_bytes": 8, "line": { /* Line der host-Zeile */ } }`

Steht das Projekt im Zustand `standby` (die Verbindung des eingetragenen
Ports ist einem anderen Projekt zugeordnet bzw. keinem, während mehrere
Projekte den Port eintragen, [[spec_rest#Port-Zustände]]), sendet der Daemon
nichts: 409
`port_not_connected`. Für das System-Projekt `Unknown` ist `send` ebenfalls
409 `port_not_connected` ([[spec_rest_geraete#Das Projekt „Unknown“]]).
Ebenso, solange der Daemon den Port flasht (Zustand `flashing`,
[[spec_rest_flash]]).

**Fehler:** 400 `invalid_param`, 404 `not_found` (unbekanntes Projekt),
409 `port_not_connected`

```sh
curl -X POST "http://127.0.0.1:3333/api/send?project=wetterstation" -H "Content-Type: application/json" -d "{\"text\":\"status\"}"
```

---

## `POST /api/mark`

Marker in die History des Projekts schreiben (`source: "host"`, Query-Parameter
`project`, **Pflicht**), z. B. „Test X starts“. Wird nicht ans Board
gesendet und funktioniert in jedem Port-Zustand.

**Request:** `{ "text": "flash start" }`

**Response 200:** `{ "line": { /* Line */ } }` — deren `id` taugt als
`after` für spätere Abfragen. **Fehler:** 400 `invalid_param`,
404 `not_found` (unbekanntes Projekt)
