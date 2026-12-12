---
type: spec
topic: api
status: aktuell
teil_von: spec_rest
---

# REST: Geräte, Verbindungen und Zuordnung

Teil der REST-Referenz ([[spec_rest]]: Allgemeines, Fehlerformat,
Datenobjekte, [[spec_rest#Port-Zustände]]). Wie der Daemon erkennt, welches
Board an einem Port steckt, es einem Projekt zuordnet und seine Zeilen
verteilt; dazu die Endpunkte `/api/connections*` und `/api/devices*` und das
System-Projekt `Unknown`. Daemonweit, ohne `project`-Parameter; das Projekt
steht, wo nötig, im Body.

## Eine Verbindung je Port

- Mehrere Projekte dürfen denselben Port eintragen. Der Daemon öffnet jeden
  Port, den mindestens ein Projekt eingetragen hat, genau einmal.
- Der Vergleich der Ports geschieht ohne Beachtung der Schreibweise; URL-Ports
  wie `loop://…` zählen genauso.
- Trägt kein Projekt den Port mehr ein, schließt der Daemon die Verbindung.
- Zustand, Freigabe (Lease) und Fehler gelten je Verbindung
  ([[spec_rest#Port-Zustände]]).

## Datenobjekte

**Verbindung** (`Connection`):

```json
{
  "port": "COM3",
  "baud": 115200,
  "state": "connected",
  "state_since": "<datum>T14:01:58.003+01:00",
  "lease_remaining_s": null,
  "last_error": null,
  "identity": "known",
  "mac": "24:0a:c4:12:34:56",
  "chip": "ESP32-D0WD-V3",
  "project": { "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "name": "wetterstation" },
  "assigned_by": "device",
  "needs_assignment": false,
  "projects": [ { "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "name": "wetterstation" }, { "id": "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d", "name": "pet-hwtest" } ]
}
```

| Feld | Inhalt |
|---|---|
| `state`, `state_since`, `lease_remaining_s`, `last_error` | wie beim Projekt ([[spec_rest#Datenobjekte]]), hier die Werte der Verbindung |
| `baud` | Baudrate, mit der die Verbindung läuft ([[#Baudrate]]) |
| `identity` | `unknown`, `identifying`, `known` oder `failed` ([[#Identität]]) |
| `mac`, `chip` | MAC und Chip-Typ laut `esptool`; ohne `known` `null` |
| `project` | `{ "id", "name" }` des zugeordneten Projekts, `null` ohne Zuordnung |
| `assigned_by` | `device`, `select`, `flash` oder `null` ([[#Zuordnung]]) |
| `needs_assignment` | `true`, wenn die Web-UI das Popup „Running ESP32 detected“ zeigt ([[#Wann das Popup kommt]]) |
| `projects` | alle Projekte, die diesen Port eintragen, nach `created` |

**Gerät** (`Device`):

```json
{ "mac": "24:0a:c4:12:34:56", "project": { "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "name": "wetterstation" }, "label": null, "chip": "ESP32-D0WD-V3", "port": "COM3", "first_seen": "<datum>T09:31:00.000+01:00", "last_seen": "<datum>T14:01:58.003+01:00" }
```

- `label` ist Freitext mit 0–40 Zeichen oder `null`.
- `port` ist der Port, an dem das Gerät gerade identifiziert steckt, sonst
  `null`.
- `last_seen` ist die letzte Identifizierung oder die letzte Zeile des
  Geräts.

Das `Project` trägt `devices`, `board` und `board_owner`
([[spec_rest#Datenobjekte]]).

## Identität

Die Identität einer Verbindung (`identity`) ist die MAC des Boards am Port:

| Wert | Bedeutung |
|---|---|
| `unknown` | nicht ermittelt |
| `identifying` | `esptool` liest gerade die MAC |
| `known` | `mac` ist gesetzt |
| `failed` | Ermitteln ohne Ergebnis, etwa kein ESP32 oder das Board reagiert nicht |

- Einmal ermittelt, gilt die Identität, bis der Port aus der Port-Liste des
  Systems verschwindet (Abstecken). Danach ist sie wieder `unknown`, und die
  Zuordnung endet.
- Reset, Absturz und ein Port, der nur belegt ist und sich nicht öffnen
  lässt, ändern die Identität nicht. Verschwindet der Port während einer
  Freigabe (Lease), setzt auch das die Identität zurück.
- `failed` bleibt bestehen, bis der Port verschwindet. Der Daemon wiederholt
  das Ermitteln nicht von selbst; ein ausdrückliches `identify` versucht es
  erneut.

**MAC-Format:** Die Ausgabe ist immer kleingeschrieben mit Doppelpunkten
(`24:0a:c4:12:34:56`). Die Eingabe darf auch `-` oder kein Trennzeichen
verwenden (12 Hex-Ziffern), Groß- und Kleinschreibung sind egal. Alles
andere ist 400 `invalid_param`.

## Zuordnung

Eine Verbindung gehört höchstens einem Projekt (`project`, `assigned_by`):

1. Identität `known`, und die MAC gehört Projekt P: Die Verbindung gehört
   automatisch P (`assigned_by: "device"`).
2. `known` mit einer MAC, die keinem Projekt gehört: nicht zugeordnet. Das
   Popup fragt; „Select“ trägt die MAC beim gewählten Projekt ein.
3. `unknown` oder `failed`: nicht zugeordnet, bis eine Auswahl
   (`assigned_by: "select"`, ohne gespeichertes Gerät) oder die Freigabe zum
   Flashen mit `project` (`assigned_by: "flash"`) sie zuordnet.
4. Die Zuordnung endet, wenn die Identität verloren geht (Port verschwindet)
   oder sich der Besitz der MAC ändert. Dann folgt sie dem neuen Besitzer
   oder ist nicht zugeordnet.

`board` und `board_owner` des Projekts ([[spec_rest#Datenobjekte]]) geben
diese Zuordnung aus Sicht des Projekts wieder.

## Zeilen-Routing

- `device`-Zeilen und die `system`-Zeilen einer Verbindung landen im
  zugeordneten Projekt, sonst im System-Projekt `Unknown`.
- `host`-Zeilen (`send`, `mark`) landen im angesprochenen Projekt.
- Ein Board, dessen MAC Projekt A gehört, schreibt auch dann nach A, wenn es
  an einem Port steckt, den nur Projekt B eingetragen hat.

### RAM-Puffer

- Ab Verbindungsbeginn mit Identität ≠ `known` hält der Daemon die Zeilen
  höchstens 5 s oder 500 Zeilen im Speicher, je nachdem, was zuerst eintritt.
- Wird in dieser Zeit zugeordnet, schreibt er sie in Originalreihenfolge mit
  Original-`ts` ins Projekt.
- Sonst schreibt er sie nach `Unknown` und alle weiteren direkt dorthin, bis
  zugeordnet wird.

### Nachträgliche Zuordnung

Wird eine Verbindung zugeordnet (Auswahl, Autodetect, Flash, Gerät
eingetragen), **wandern** die Zeilen der Verbindungsstrecke — seit
Verbindungsbeginn bzw. seit Verlust der Identität —, die schon in `Unknown`
stehen, ins Projekt:

- Sie verschwinden aus `Unknown` und werden im Projekt mit **neuen
  Zeilen-`id`s** angehängt. `ts`, `device_ms`, `raw`, `level` usw. bleiben
  unverändert. Cursor (`after`, `wait`, Stream) im Ziel-Projekt sehen sie so
  lückenlos als neue Zeilen.
- Im Ziel-Projekt beginnt eine Sitzung mit `reason: "assign"`, die mit den
  gewanderten Zeilen anfängt.
- Die Sitzung dieser Strecke in `Unknown` entfällt; Sitzungsnummern in
  `Unknown` können dadurch Lücken haben.
- Auf dem Strom von `Unknown` meldet `lines_moved` den Bereich und die Zahl
  der verschobenen Zeilen (`count`, [[spec_rest_stream]]).
- Wechselt eine Verbindung von einem Projekt zu einem anderen, endet die
  laufende Sitzung des alten Projekts mit `end_reason: "device_left"`.

## Baudrate

- Eine Verbindung läuft mit der `baud` des zugeordneten Projekts.
- Ohne Zuordnung läuft sie mit der `baud` des Projekts, das den Port zuletzt
  eingetragen oder geändert hat (Anlegen, `PATCH` mit `port`/`baud`, `init`).
- Weicht die Baudrate beim Zuordnen ab, öffnet der Daemon den Port mit der
  neuen Baudrate neu. Die Identität bleibt dabei erhalten, denn der Port ist
  nicht verschwunden.

## Das Projekt „Unknown“

Ein System-Projekt nimmt alles auf, was keinem Projekt zugeordnet ist.

- Feste `id` `00000000-0000-0000-0000-000000000000`, Name `Unknown`;
  `Project.system` ist `true` nur hier.
- Es existiert immer und hat nie einen Port: `state: "no_port"`,
  `port: null`, `board: null`, `devices: []`.
- `PATCH` und `DELETE` sind 409 `system_project`. `clear` und `mark` sind
  erlaubt; `send` und `reset` sind 409 `port_not_connected` (wie bei
  `no_port`).
- Der Name `Unknown` (ohne Beachtung der Schreibweise) ist reserviert: 409
  `name_taken`; die Null-UUID als `id` ist 409 `id_taken`.
- Trägt beim Start des Daemons ein vorhandenes Projekt schon den Namen
  `Unknown`, benennt der Daemon es einmalig in `Unknown-1` um (bzw. in die
  nächste freie Nummer).
- In `GET /api/projects` und `GET /api/status` steht es **zuerst**, danach
  die übrigen Projekte nach `created`.

## Wann das Popup kommt

`needs_assignment` ist `true`, wenn alle drei gelten:

- die Verbindung ist nicht zugeordnet und die Identität ist nicht
  `identifying`,
- seit Verbindungsbeginn sind `device`-Zeilen eingetroffen,
- seit dem letzten Verschwinden des Ports gab es kein `dismiss`.

Die Web-UI zeigt dann das Popup „Running ESP32 detected“ mit der Wahl
zwischen Select (`assign`), Autodetect (`identify`) und Abort (`dismiss`).

## `GET /api/connections`

Alle Verbindungen, nach Port sortiert.

**Response 200:** `{ "connections": [ /* Connection … */ ] }`

## `POST /api/connections/identify`

Die MAC des Boards am Port ermitteln (der Autodetect-Knopf).

**Request:** `{ "port": "COM3" }` — `port` ist Pflicht.

Ablauf: Zustand `identifying`, Port schließen, `esptool read_mac`, Port
wieder öffnen. Das Board startet dabei neu. Läuft das Ermitteln schon,
wartet der Aufruf auf dasselbe Ergebnis. Die Höchstdauer beträgt etwa 20 s;
Clients setzen ihr Lese-Timeout auf mindestens 30 s.

**Response 200:**
`{ "identified": true, "message": "…", "connection": { /* Connection */ } }`

- Bei `identified: true` ist die Identität `known`, und die Zuordnung folgt
  den Regeln 1 und 2 aus [[#Zuordnung]].
- Bei `identified: false` ist sie `failed`; `message` nennt den Grund
  (englisch, nicht Teil des Vertrags).

**Fehler:** 400 `invalid_param` (`port` fehlt), 404 `not_found` (keine
Verbindung für diesen Port), 409 `port_released` (Verbindung freigegeben)

## `POST /api/connections/assign`

Eine Verbindung einem Projekt zuordnen (der Select-Knopf, ebenso für
Skripte).

**Request:** `{ "port": "COM3", "project": "<id|name>", "force": false }` —
`port` und `project` sind Pflicht, `force` ist optional (Standard `false`).

- `project` darf nicht `Unknown` sein: 400 `invalid_param`.
- Identität `known` mit unbekannter MAC: Das Gerät wird beim Projekt
  eingetragen (`assigned_by: "device"`).
- Identität `known` mit der MAC eines anderen Projekts: 409 `device_owned`.
  Mit `force: true` hängt der Daemon das Gerät um. **`force` nur nach
  Rückfrage beim Nutzer, nie als Standardweg.**
- Identität `unknown` oder `failed`: Die Verbindung wird ohne Gerät
  zugeordnet (`assigned_by: "select"`).
- Danach wandern die Zeilen ([[#Nachträgliche Zuordnung]]); weicht die
  Baudrate ab, wird neu geöffnet ([[#Baudrate]]).

**Response 200:** `Connection`

**Fehler:** 400 `invalid_param`, 404 `not_found` (Port oder Projekt),
409 `device_owned`, 409 `port_released` (Neu-Öffnen bei freigegebener
Verbindung)

## `POST /api/connections/dismiss`

Das Popup verwerfen (der Abort-Knopf).

**Request:** `{ "port": "COM3" }` — `port` ist Pflicht.

Setzt `needs_assignment` auf `false`, bis der Port verschwindet. Die Zeilen
bleiben in `Unknown`.

**Response 200:** `Connection` · **Fehler:** 400 `invalid_param`,
404 `not_found`

## `GET /api/devices`

Alle Geräte, nach Projekt, dann nach `mac` sortiert. Optionaler
Query-Parameter `project` (`id` oder `name`) als Filter; ein leerer Wert gilt
als fehlend.

**Response 200:** `{ "devices": [ /* Device … */ ] }` ·
**Fehler:** 404 `not_found` (unbekanntes Projekt im Filter)

## `PUT /api/devices/{mac}`

Ein Gerät anlegen oder ändern. `{mac}` darf in jedem Format nach
[[#Identität]] stehen.

**Request:** `{ "project": "<id|name>", "label": "…", "force": false }` —
`project` ist Pflicht.

- Anlegen: 201, Ändern: 200.
- `label` weglassen heißt unverändert (beim Anlegen `null`); `"label": null`
  löscht es.
- Gehört das Gerät einem anderen Projekt: 409 `device_owned`, außer mit
  `force: true`. **`force` nur nach Rückfrage beim Nutzer, nie als
  Standardweg.**
- `project` = `Unknown`: 400 `invalid_param`.
- Steckt das Gerät gerade an einer Verbindung, folgt die Zuordnung sofort:
  Die Zeilen wandern, und das alte Projekt bekommt `device_left`.

**Response:** `Device` · **Fehler:** 400 `invalid_param` (auch ungültige
MAC), 404 `not_found` (Projekt), 409 `device_owned`

## `DELETE /api/devices/{mac}`

Ein Gerät freigeben. Eine Verbindung mit dieser MAC ist danach nicht mehr
zugeordnet; für `needs_assignment` gelten die Regeln aus
[[#Wann das Popup kommt]].

**Response 200:** `{ "deleted": true }` · **Fehler:** 400 `invalid_param`
(ungültige MAC), 404 `not_found` (unbekannte MAC)

## Geräte und Projekt-Operationen

- `DELETE /api/projects/{p}` gibt die Geräte des Projekts frei; sie werden
  gelöscht, eine Verbindung mit einer dieser MACs ist danach nicht
  zugeordnet.
- `clear` lässt die Geräte unberührt.
- Umschlüsseln (`id`) nimmt die Geräte mit.
