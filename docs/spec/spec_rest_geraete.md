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

Der Daemon öffnet zwei Arten von Ports, jeden genau einmal:

- **Feste Ports:** jeder Port, den mindestens ein Projekt festlegt
  (`Project.port_pinned`, [[spec_rest_projekte]]). Mehrere Projekte dürfen
  denselben Port festlegen. Ein fester Port bleibt offen bzw. wird jede
  Sekunde erneut versucht, auch wenn er fehlt oder kein bekannter Chip ist.
- **Automatische Ports:** jeder Port eines bekannten Board-Chips, der gerade
  in der Port-Liste des Systems steht ([[#Automatische Ports (Port-Wächter)]]).

Ist ein Port zugleich fest und automatisch, ist es dieselbe Verbindung.

- Der Vergleich der Ports geschieht ohne Beachtung der Schreibweise; URL-Ports
  wie `loop://…` zählen genauso (sie sind nie automatisch).
- Legt kein Projekt den Port mehr fest und ist er kein vorhandener
  automatischer Port, schließt der Daemon die Verbindung.
- Zustand, Freigabe (Lease) und Fehler gelten je Verbindung
  ([[spec_rest#Port-Zustände]]).
- Beim Öffnen setzt der Daemon DTR und RTS nicht — auch ein automatisch
  geöffneter Port setzt das Board nicht zurück. Der Daemon identifiziert ein
  neu eingestecktes Board **nicht** von selbst (`esptool`); welchem Projekt die
  Zeilen gehören, entscheidet die [[#Zuordnung]].

### Automatische Ports (Port-Wächter)

Der Daemon liest jede Sekunde die Port-Liste des Systems samt USB-Kennung
(VID/PID). Automatisch ist ein Port, dessen USB-VID zu einem bekannten
Board-Chip gehört:

| VID | Chip |
|---|---|
| `10C4` | Silicon Labs CP210x |
| `1A86` | WCH CH340/CH9102 |
| `0403` | FTDI |
| `303A` | Espressif (natives USB) |
| `2341`, `2A03` | Arduino |
| `067B` | Prolific PL2303 |

Bluetooth-, virtuelle und sonstige Ports öffnet der Daemon nur, wenn ein
Projekt sie festlegt.

- **Auftauchen:** Ein neuer automatischer Port bekommt sofort eine Verbindung
  (RAM-Puffer, Boot-Marker und Routing wie bei jeder Verbindung).
- **Verschwinden:** Fehlt ein automatischer Port, den kein Projekt festlegt,
  in der Port-Liste, schließt der Daemon seine Verbindung — aber nur in den
  Zuständen `connected` und `connecting`. In `released`, `flashing` und
  `identifying` gehört der Port gerade einem Werkzeug (natives USB meldet sich
  dabei neu an); die Verbindung bleibt, bis sie wieder `connected` oder
  `connecting` ist. Vor dem Schließen gilt die Verschwinden-Regel aus
  [[#Identität]] genau einmal: Identität und Zuordnung enden, das zugeordnete
  Projekt bekommt die `system`-Zeile
  `Board <mac> on <port> unplugged — no longer assigned`, der RAM-Puffer wird
  geschrieben. Feste Ports bleiben offen (Zustand `connecting`).
- **Pause:** Solange irgendeine Verbindung `released`, `flashing` oder
  `identifying` ist oder ein Daemon-Flash läuft, öffnet der Daemon **keine
  neuen** automatischen Ports — ein Board im Download-Modus kann als neuer Port
  erscheinen, und das Flash-Werkzeug braucht ihn frei. Danach öffnet er, was
  dann noch da ist.
- **Abschalten und Ausnahmen** (Umgebungsvariablen des Daemons, gelesen beim
  Start von `dbgmon serve`):
  - `DBGMON_AUTO_PORTS=off` (ebenso `0`, `false`, `no`; Groß-/Kleinschreibung
    egal) schaltet den Port-Wächter ab: Der Daemon öffnet nur feste Ports.
  - `DBGMON_IGNORE_PORTS` ist eine Komma-Liste aus Portnamen (`COM7`) und
    USB-Kennungen `VID:PID` in Hex (`1A86:7523`); diese Ports öffnet der Daemon
    nie automatisch (z. B. ein Board, das gerade ein anderes Programm benutzt).
    Feste Ports betrifft die Liste nicht.
- `GET /api/ports` zeigt mit `auto`, welche Ports der Daemon automatisch
  öffnet ([[spec_rest#`GET /api/ports`]]).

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
  "projects": [ { "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "name": "wetterstation" }, { "id": "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d", "name": "pet-hwtest" } ],
  "pinned": true
}
```

| Feld | Inhalt |
|---|---|
| `state`, `state_since`, `lease_remaining_s`, `last_error` | wie beim Projekt ([[spec_rest#Datenobjekte]]), hier die Werte der Verbindung |
| `baud` | Baudrate, mit der die Verbindung läuft ([[#Baudrate]]) |
| `identity` | `unknown`, `identifying`, `known` oder `failed` ([[#Identität]]) |
| `mac`, `chip` | MAC und Chip-Typ laut `esptool`; ohne `known` `null` |
| `project` | `{ "id", "name" }` des zugeordneten Projekts, `null` ohne Zuordnung |
| `assigned_by` | `firmware`, `device`, `select`, `flash` oder `null` ([[#Zuordnung]]) |
| `needs_assignment` | `true`, wenn die Web-UI das Popup „Running ESP32 detected“ zeigt ([[#Wann das Popup kommt]]) |
| `projects` | alle Projekte, die diesen Port festlegen, nach `created` (leer bei einem rein automatischen Port) |
| `pinned` | `true`, wenn mindestens ein Projekt den Port festlegt; `false` bei einem rein automatischen Port ([[#Eine Verbindung je Port]]) |

**Gerät** (`Device`):

```json
{
  "mac": "24:0a:c4:12:34:56",
  "label": null,
  "chip": "ESP32-D0WD-V3",
  "port": "COM3",
  "first_seen": "<datum>T09:31:00.000+01:00",
  "last_seen": "<datum>T14:01:58.003+01:00",
  "projects": [
    { "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "name": "wetterstation", "added": "<datum>T09:31:00.000+01:00", "last_used": "<datum>T14:01:58.003+01:00" },
    { "id": "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d", "name": "pet-hwtest", "added": "<datum>T11:12:40.120+01:00", "last_used": "<datum>T11:40:02.310+01:00" }
  ],
  "project": { "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "name": "wetterstation" }
}
```

| Feld | Inhalt |
|---|---|
| `label` | Freitext mit 0–40 Zeichen oder `null`; gilt für das Gerät, nicht je Projekt |
| `port` | der Port, an dem das Gerät gerade identifiziert steckt, sonst `null` |
| `last_seen` | die letzte Identifizierung oder die letzte Zeile des Geräts |
| `projects` | alle Projekte, für die das Gerät eingetragen ist ([[#Geräte und Projekte]]), nach `last_used` absteigend; nie leer |
| `projects[].added` | wann die Kombination Gerät ↔ Projekt eingetragen wurde |
| `projects[].last_used` | wann eine Verbindung mit dieser MAC zuletzt diesem Projekt zugeordnet wurde bzw. Zeilen dorthin schrieb (beim Schreiben höchstens einmal je Minute aktualisiert) |
| `project` | `{ "id", "name" }` des **letzten Projekts** (= `projects[0]`); bleibt für Clients, die nur ein Projekt je Gerät kennen |

Das `Project` trägt `devices`, `board` und `board_owner`
([[spec_rest#Datenobjekte]]).

## Geräte und Projekte

- Ein Gerät (MAC) kann für **mehrere Projekte** eingetragen sein: Dasselbe
  Board darf nacheinander mit verschiedenen, kompatiblen Firmwares geflasht
  werden.
- Ob eine Kombination passt, entscheidet der Nutzer. Eine **neue**
  Kombination Gerät ↔ Projekt braucht einmal eine Rückfrage: Ist das Gerät
  schon für andere Projekte eingetragen, aber nicht für dieses, ist die
  Antwort 409 `device_owned`; erst `force` (`assign`, `PUT /api/devices/{mac}`)
  bzw. `force_flash` (`release`, [[spec_rest_port]]) trägt die Kombination
  ein. Danach gilt sie ohne Rückfrage. Ein Gerät, das noch für kein Projekt
  eingetragen ist, wird ohne Rückfrage eingetragen. Der Boot-Marker der
  Firmware trägt ebenfalls ohne Rückfrage ein ([[#Zuordnung]]).
- `force` und `force_flash` tragen **zusätzlich** ein: Kein Projekt verliert
  dadurch ein Gerät.
- Das **letzte Projekt** einer MAC ist das mit dem jüngsten `last_used`.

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

Eine Verbindung ist höchstens einem Projekt zugeordnet (`project`,
`assigned_by`). Woher die Zuordnung kommt, in absteigender Priorität:

1. **Boot-Marker** (`assigned_by: "firmware"`): Meldet die Firmware im
   Boot-Marker ihr Projekt (`project=<uuid>`,
   [[spec_protokoll#Boot-Marker]]) und kennt der Daemon dieses Projekt, ist
   die Verbindung ab dem Marker diesem Projekt zugeordnet — gleich, wie sie
   vorher zugeordnet war. Die Sitzung des Markers und die Marker-Zeile <!-- altstand-ok -->
   stehen schon im neuen Projekt; Zeilen aus `Unknown` wandern wie bei jeder
   Zuordnung ([[#Nachträgliche Zuordnung]]). Ist die Identität `known`, trägt
   der Daemon das Gerät für dieses Projekt ein, falls es fehlt — **ohne
   Rückfrage**, denn die Firmware zeigt, was auf dem Board läuft (so wird auch
   ein Flash auf einem anderen Rechner erkannt).
   - Kennt der Daemon das Projekt nicht, bleibt die Zuordnung unverändert;
     im aktuellen Ziel erscheint eine `system`-Zeile (Level `warn`)
     `Board reports project <uuid>, which is not known here`.
   - Ein Marker ohne `project` (ältere Firmware) oder mit der `id` des
     System-Projekts ändert nichts.
2. **Flash-Freigabe** (`assigned_by: "flash"`, mit bekannter MAC `device`):
   `POST /api/port/release` mit `project` ordnet die Verbindung dem
   anfragenden Projekt zu ([[spec_rest_port]]).
3. **Letztes Projekt der MAC** (`assigned_by: "device"`): Wird die Identität
   `known` und ist die Verbindung nicht per Boot-Marker oder Flash-Freigabe
   zugeordnet, gehört sie dem letzten Projekt der MAC
   ([[#Geräte und Projekte]]) — bzw. bleibt bei einer Auswahl, für deren
   Projekt das Gerät eingetragen ist.
4. **Auswahl** (`assigned_by: "select"`, mit bekannter MAC `device`): Das
   Popup bzw. `POST /api/connections/assign`.
5. Sonst ist die Verbindung nicht zugeordnet.

Im Einzelnen:

- Wird die Identität `known`, während die Verbindung per `firmware` oder
  `flash` einem Projekt P zugeordnet ist, bleibt sie bei P, und das Gerät
  wird für P eingetragen, falls es fehlt.
- `known` mit einer MAC, die für kein Projekt eingetragen ist: Eine Auswahl
  (`select`) bleibt bestehen, sonst ist die Verbindung nicht zugeordnet. Das
  Popup fragt; „Select“ trägt die MAC beim gewählten Projekt ein.
- `unknown` oder `failed`: nicht zugeordnet, bis Boot-Marker, Auswahl
  (`select`, ohne gespeichertes Gerät) oder Freigabe zum Flashen (`flash`)
  sie zuordnen.
- Jede Zuordnung einer Verbindung mit bekannter MAC an ein Projekt setzt
  `last_used` dieser Kombination; das Projekt wird so zum letzten Projekt
  der MAC.
- Die Zuordnung endet, wenn die Identität verloren geht (Port verschwindet).
- Ändern sich die Einträge des Geräts (`PUT`/`DELETE /api/devices/{mac}`,
  Projekt gelöscht), folgt eine Verbindung, die per `device` zugeordnet oder
  nicht zugeordnet ist, dem letzten Projekt der MAC; hat die MAC keine
  Einträge mehr, ist sie nicht zugeordnet. Zuordnungen per `firmware`,
  `flash` und `select` bleiben.

`board` und `board_owner` des Projekts ([[spec_rest#Datenobjekte]]) geben
diese Zuordnung aus Sicht des Projekts wieder. Ist der Port offen und die
Verbindung einem anderen Projekt zugeordnet — oder keinem, während mehrere
Projekte den Port festlegen —, steht das Projekt im Zustand `standby`; legt
es den Port als einziges fest, ist es auch ohne Zuordnung `connected`
([[spec_rest#Port-Zustände]]). Die Zeilen gehen dabei weiter nach
[[#Zeilen-Routing]] (ohne Zuordnung also nach `Unknown`).

### Wirksamer Port eines Projekts

Der **wirksame Port** eines Projekts (`Project.port`) ist sein fester Port;
ohne festen Port der Port der Verbindung, die ihm gerade zugeordnet ist (bei
mehreren die zuletzt zugeordnete); während einer Freigabe, die das Projekt
angefordert hat, bleibt es der freigegebene Port, auch wenn die Zuordnung
dabei endet (natives USB meldet sich neu an). Sonst hat das Projekt keinen
wirksamen Port. Zustand, `board`, `send`, `reset`, `release`/`acquire` und
`POST /api/flash` mit `project` wirken auf die Verbindung des wirksamen Ports.
Wechselt er (Board zugeordnet, abgesteckt, an einem anderen Port), bekommt das
Projekt eine `status`-Nachricht. Ein Projekt ohne festen Port ist nie
`standby`: Die Verbindung seines wirksamen Ports ist ihm zugeordnet.

## Zeilen-Routing

- `device`-Zeilen und die `system`-Zeilen einer Verbindung landen im
  zugeordneten Projekt, sonst im System-Projekt `Unknown`.
- `host`-Zeilen (`send`, `mark`) landen im angesprochenen Projekt.
- Ein Board, dessen letztes Projekt A ist (bzw. dessen Firmware A meldet),
  schreibt auch dann nach A, wenn es an einem Port steckt, den nur Projekt B
  festgelegt hat, oder an einem automatischen Port.

### RAM-Puffer

- Ab Verbindungsbeginn mit Identität ≠ `known` hält der Daemon die Zeilen
  höchstens 5 s oder 500 Zeilen im Speicher, je nachdem, was zuerst eintritt.
- Wird in dieser Zeit zugeordnet, schreibt er sie in Originalreihenfolge mit
  Original-`ts` ins Projekt.
- Sonst schreibt er sie nach `Unknown` und alle weiteren direkt dorthin, bis
  zugeordnet wird.

### Nachträgliche Zuordnung

Wird eine Verbindung zugeordnet (Boot-Marker, Auswahl, Autodetect, Flash,
Gerät eingetragen), **wandern** die Zeilen der Verbindungsstrecke — seit
Verbindungsbeginn bzw. seit Verlust der Identität —, die schon in `Unknown`
stehen, ins Projekt:

- Sie verschwinden aus `Unknown` und werden im Projekt mit **neuen
  Zeilen-`id`s** angehängt. `ts`, `device_ms`, `raw`, `level` usw. bleiben
  unverändert. Cursor (`after`, `wait`, Stream) im Ziel-Projekt sehen sie so
  lückenlos als neue Zeilen.
- Im Ziel-Projekt beginnt eine Sitzung mit `reason: "assign"`, die mit den
  gewanderten Zeilen anfängt. Ordnet ein Boot-Marker zu und wandern keine
  Zeilen, entfällt diese Sitzung: Die Sitzung des Markers ist die erste im
  neuen Projekt.
- Die Sitzung dieser Strecke in `Unknown` entfällt; Sitzungsnummern in
  `Unknown` können dadurch Lücken haben.
- Auf dem Strom von `Unknown` meldet `lines_moved` den Bereich und die Zahl
  der verschobenen Zeilen (`count`, [[spec_rest_stream]]).
- Wechselt eine Verbindung von einem Projekt zu einem anderen, endet die
  laufende Sitzung des alten Projekts mit `end_reason: "device_left"`.

## Baudrate

- Eine Verbindung läuft mit der `baud` des zugeordneten Projekts.
- Ohne Zuordnung läuft sie mit der `baud` des Projekts, das den Port zuletzt
  festgelegt oder geändert hat (Anlegen, `PATCH` mit `port`/`baud`, `init`);
  legt kein Projekt den Port fest (automatischer Port), mit `115200`.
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
  [[#Zuordnung]] (Regel 3 bzw. „Im Einzelnen“).
- Bei `identified: false` ist sie `failed`; `message` nennt den Grund
  (englisch, nicht Teil des Vertrags).

**Fehler:** 400 `invalid_param` (`port` fehlt), 404 `not_found` (keine
Verbindung für diesen Port), 409 `port_released` (Verbindung freigegeben),
409 `port_flashing` (der Daemon flasht den Port, [[spec_rest_flash]])

## `POST /api/connections/assign`

Eine Verbindung einem Projekt zuordnen (der Select-Knopf, ebenso für
Skripte).

**Request:** `{ "port": "COM3", "project": "<id|name>", "force": false }` —
`port` und `project` sind Pflicht, `force` ist optional (Standard `false`).

- `project` darf nicht `Unknown` sein: 400 `invalid_param`.
- Identität `known`, Gerät für dieses Projekt eingetragen: Die Verbindung
  wird zugeordnet (`assigned_by: "device"`).
- Identität `known`, Gerät für kein Projekt eingetragen: Das Gerät wird für
  das Projekt eingetragen (`assigned_by: "device"`).
- Identität `known`, Gerät nur für andere Projekte eingetragen: 409
  `device_owned` ([[#Geräte und Projekte]]). Mit `force: true` trägt der
  Daemon das Gerät **zusätzlich** für dieses Projekt ein und ordnet zu; die
  anderen Projekte behalten es. **`force` nur nach Rückfrage beim Nutzer,
  nie als Standardweg.**
- Identität `unknown` oder `failed`: Die Verbindung wird ohne Gerät
  zugeordnet (`assigned_by: "select"`).
- Danach wandern die Zeilen ([[#Nachträgliche Zuordnung]]); weicht die
  Baudrate ab, wird neu geöffnet ([[#Baudrate]]).

**Response 200:** `Connection`

**Fehler:** 400 `invalid_param`, 404 `not_found` (Port oder Projekt),
409 `device_owned`, 409 `port_released` (Neu-Öffnen bei freigegebener
Verbindung), 409 `port_flashing` (der Daemon flasht den Port,
[[spec_rest_flash]])

## `POST /api/connections/dismiss`

Das Popup verwerfen (der Abort-Knopf).

**Request:** `{ "port": "COM3" }` — `port` ist Pflicht.

Setzt `needs_assignment` auf `false`, bis der Port verschwindet. Die Zeilen
bleiben in `Unknown`.

**Response 200:** `Connection` · **Fehler:** 400 `invalid_param`,
404 `not_found`

## `GET /api/devices`

Alle Geräte, nach ihrem letzten Projekt (Reihenfolge wie
`GET /api/projects`), dann nach `mac` sortiert. Optionaler Query-Parameter
`project` (`id` oder `name`) als Filter: die Geräte, die für dieses Projekt
eingetragen sind (auch wenn es nicht ihr letztes ist), nach `mac`; ein
leerer Wert gilt als fehlend.

**Response 200:** `{ "devices": [ /* Device … */ ] }` ·
**Fehler:** 404 `not_found` (unbekanntes Projekt im Filter)

## `PUT /api/devices/{mac}`

Ein Gerät für ein Projekt eintragen oder sein Label ändern. `{mac}` darf in
jedem Format nach [[#Identität]] stehen.

**Request:** `{ "project": "<id|name>", "label": "…", "force": false }` —
`project` ist Pflicht.

- 201, wenn das Gerät neu angelegt wurde; sonst 200 (auch wenn nur die
  Kombination mit diesem Projekt neu ist).
- `label` weglassen heißt unverändert (beim Anlegen `null`); `"label": null`
  löscht es.
- Ist das Gerät schon für andere Projekte eingetragen, aber nicht für dieses:
  409 `device_owned`, außer mit `force: true` — dann trägt der Daemon es
  **zusätzlich** ein, die anderen Projekte behalten es. **`force` nur nach
  Rückfrage beim Nutzer, nie als Standardweg.**
- Eine neue Kombination wird zum letzten Projekt der MAC; ein Aufruf für eine
  schon eingetragene Kombination (etwa nur das Label) ändert das letzte
  Projekt nicht.
- `project` = `Unknown`: 400 `invalid_param`.
- Steckt das Gerät gerade an einer Verbindung, die per `device` zugeordnet
  oder nicht zugeordnet ist, folgt sie sofort dem letzten Projekt der MAC
  ([[#Zuordnung]]): Die Zeilen wandern, und das alte Projekt bekommt
  `device_left`.

**Response:** `Device` · **Fehler:** 400 `invalid_param` (auch ungültige
MAC), 404 `not_found` (Projekt), 409 `device_owned`

## `DELETE /api/devices/{mac}`

Ein Gerät aus einem Projekt austragen oder ganz freigeben.

| Parameter | Bedeutung |
|---|---|
| `project` | optional (Query, `id` oder `name`; leer gilt als fehlend): nur die Kombination mit diesem Projekt austragen. War es die letzte, ist das Gerät danach ganz gelöscht. Ohne `project`: das Gerät mit allen Kombinationen löschen |

Eine Verbindung mit dieser MAC folgt danach [[#Zuordnung]] („Ändern sich die
Einträge des Geräts …“): per `device` zugeordnet folgt sie dem letzten
verbleibenden Projekt, ohne Einträge ist sie nicht zugeordnet; für
`needs_assignment` gelten die Regeln aus [[#Wann das Popup kommt]].

**Response 200:** `{ "deleted": true }` · **Fehler:** 400 `invalid_param`
(ungültige MAC), 404 `not_found` (unbekannte MAC, unbekanntes Projekt oder
Gerät nicht für dieses Projekt eingetragen)

## Geräte und Projekt-Operationen

- `DELETE /api/projects/{p}` trägt die Geräte aus dem Projekt aus; ein Gerät
  ohne weitere Projekte wird gelöscht. Eine Verbindung, die dem Projekt
  zugeordnet war, folgt dem letzten verbleibenden Projekt ihrer MAC, sonst
  ist sie nicht zugeordnet.
- `clear` lässt die Geräte unberührt.
- Umschlüsseln (`id`) nimmt die Einträge mit.
