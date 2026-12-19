---
type: spec
topic: api
status: aktuell
teil_von: spec_rest
---

# REST: Flashen über den Daemon

Teil der REST-Referenz ([[spec_rest]]: Allgemeines, Fehlerformat,
Datenobjekte, [[spec_rest#Port-Zustände]]). Der Daemon flasht ESP-Boards
selbst: Ein Client schickt nur die **Parameter**; der Daemon schließt den
Port, führt `esptool` als Kindprozess aus, meldet den Fortschritt, öffnet den
Port danach wieder und startet das Board neu. Port-Freigabe und Flash-Hook für
eigene Flash-Werkzeuge stehen in [[spec_rest_port]] und bleiben gültig
([[#Eigene Flash-Werkzeuge]]). Der Fortschritt kommt auch über den Strom
([[spec_rest_stream]]); die CLI dazu ist `dbgmon esp-flash` ([[spec_cli_geraete#Flashen über den Daemon (esp-flash)]]).

## FlashJob (Datenobjekt)

Ein Flash-Auftrag. Der Daemon hält Jobs nur im Speicher, die **letzten 20**;
nach einem Neustart des Daemons sind sie weg.

```json
{
  "id": "a3f1c9d2e47b",
  "project": { "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "name": "wetterstation" },
  "port": "COM3",
  "chip": "auto",
  "forced": false,
  "state": "running",
  "phase": "writing",
  "percent": 42,
  "file_index": 2,
  "file_count": 4,
  "bytes_done": 524288,
  "bytes_total": 1245184,
  "started": "<datum>T14:02:11.482+01:00",
  "ended": null,
  "start_line_id": 4711,
  "rc": null,
  "error": null
}
```

| Feld | Inhalt |
|---|---|
| `id` | Kennung des Jobs (String) |
| `project` | `{ "id", "name" }` des Projekts, dem der Flash zugeordnet ist (Regel wie beim `project` der `release`-Antwort, [[spec_rest_port]], aber ohne Rückfall auf `Unknown`): bei Flash mit `project` dieses Projekt; nur mit `port` das der Verbindung zugeordnete, sonst das **älteste** Projekt, das den Port festlegt; `null`, wenn kein Projekt den Port festlegt (etwa an einem automatischen Port ohne Zuordnung) |
| `port` | der geflashte Port |
| `chip` | der angefragte Chip (`auto` oder ein fester) |
| `forced` | `true`, wenn der Flash per `force_flash` eine neue Kombination Gerät ↔ Projekt eingetragen hat (Bedeutung wie `forced` der `release`-Antwort, [[spec_rest_port]]); schon in der Antwort 202 gesetzt. `false` bei Flash nur per `port`, mit `Unknown`, ohne Verbindung am Port und wenn die Kombination schon eingetragen war |
| `state` | `running`, `done` oder `failed` |
| `phase` | `preparing` (Verbinden und ggf. Löschen, ohne Fortschritt), `writing`, `verifying` (Prüfung nach der letzten Datei, ohne Fortschritt) oder `finished` (bei `done` und `failed`) |
| `percent` | 0–100, ganzzahlig; **Gesamtwert über alle Dateien**, gewichtet nach Dateigröße |
| `file_index` | 1-basiert, die Datei, die gerade geschrieben wird; `0` vor der ersten |
| `file_count` | Zahl der Dateien des Auftrags |
| `bytes_done`, `bytes_total` | unkomprimierte Größen über alle Dateien |
| `started`, `ended` | Beginn und Ende; `ended` ist `null`, solange `state` `running` ist |
| `start_line_id` | `id` der `system`-Zeile „Flash started …“ ([[#Ablauf]]); `null`, wenn keine Zeile entstand |
| `rc` | Exit-Code von `esptool`, `null`, solange `state` `running` ist |
| `error` | englische Meldung für Menschen (nicht Teil des Vertrags) bei `failed`, sonst `null` |

## `POST /api/flash`

Startet einen Flash und antwortet **sofort**; der Flash läuft im Hintergrund.

Angegeben wird **mindestens eins** von Query-Parameter `project` und
Body-Feld `port`; die Semantik ist die von `POST /api/port/release`
([[spec_rest_port]]):

- **Mit `project`** (nicht `Unknown`) greift der **Flash-Schutz** wie bei
  `release` (Abschnitt „Mit project (Flash-Schutz)“ in [[spec_rest_port]]): Ist die
  Identität der Verbindung `unknown`, ermittelt der Daemon sie zuerst (das
  Board startet dabei neu); ist die MAC nur für andere Projekte eingetragen,
  409 `device_owned` mit `held_by`, `projects` und `mac`
  ([[spec_rest#Fehlerformat]]) und es geschieht nichts. `force_flash: true`
  trägt das Gerät zusätzlich für das Projekt ein und flasht dann — **nur nach
  Rückfrage beim Nutzer, nie als Standardweg**. Der Port ist `port` aus dem
  Body, sonst der wirksame Port des Projekts
  ([[spec_rest_geraete#Wirksamer Port eines Projekts]]).
- **Nur mit `port`** oder mit `Unknown`: ohne Schutz, `force_flash` hat keine
  Wirkung.
- Fehlen beide: 400 `invalid_param`. Mit `project`, aber ohne Port im Body
  und ohne wirksamen Port des Projekts: 409 `no_port_configured`.

**Request:**

```json
{
  "port": "COM3",
  "chip": "auto",
  "baud": 460800,
  "flash_mode": "keep",
  "flash_freq": "keep",
  "flash_size": "keep",
  "erase_all": false,
  "force_flash": false,
  "images": [
    { "offset": "0x1000", "file": "D:/fw/bootloader.bin" },
    { "offset": "0x8000", "file": "D:/fw/partitions.bin" },
    { "offset": 65536, "file": "D:/fw/firmware.bin" }
  ]
}
```

| Feld | Bedeutung | Standard |
|---|---|---|
| `images` | **Pflicht.** 1–16 Einträge `{ "offset", "file" }` | — |
| `port` | der zu flashende Port (Vergleich ohne Beachtung der Schreibweise) | mit `project`: der wirksame Port des Projekts |
| `chip` | `auto` oder ein Chip der installierten `esptool`-Version (z. B. `esp32`, `esp32s3`, `esp32c3`, …) | `auto` |
| `baud` | `115200`, `230400`, `460800`, `576000` oder `921600` | `460800` |
| `flash_mode` | `keep`, `qio`, `qout`, `dio` oder `dout` | `keep` |
| `flash_freq` | `keep`, `80m`, `64m`, `60m`, `48m`, `40m`, `32m`, `30m`, `26m`, `24m`, `20m`, `16m`, `15m` oder `12m` | `keep` |
| `flash_size` | `keep`, `detect`, `256KB`, `512KB`, `1MB`, `2MB`, `2MB-c1`, `4MB`, `4MB-c1`, `8MB`, `16MB`, `32MB`, `64MB` oder `128MB` | `keep` |
| `erase_all` | den ganzen Flash vor dem Schreiben löschen | `false` |
| `force_flash` | s. oben; nur mit `project` wirksam | `false` |

Der Daemon prüft **alles vor dem Start**, und zwar den Body (400, 503)
**vor** der Auflösung des Projekts (404); jede Verletzung ist 400
`invalid_param`, die Meldung nennt das Feld bzw. den Eintrag in `images`
(z. B. `images[1].file: file not found: …`):

- Unbekannte Felder und Werte außerhalb der Listen sind 400; ebenso ein
  falscher Typ (z. B. ein Nicht-Bool bei `erase_all`). Die Werte von `chip`,
  `flash_mode`, `flash_freq` und `flash_size` gelten **ohne Beachtung der
  Groß-/Kleinschreibung**.
- `offset`: eine Ganzzahl oder ein String (hexadezimal mit `0x`, sonst
  dezimal), **≥ 0** und **höchstens `0xFFFFFFFF`**. Eine Ausrichtung wird
  nicht verlangt.
- `file`: ein **absoluter** Pfad auf eine vorhandene, reguläre, **nicht
  leere** Datei mit der Endung `.bin`; Intel-HEX (erstes Byte `:`) ist
  abgelehnt.
- Die Bereiche der Dateien (Offset bis Offset + Größe, auf 4-KiB-Sektoren
  gerundet) dürfen sich **nicht überlappen**.

Es gibt **keine weiteren `esptool`-Argumente**: bewusst kein Weg, rohe
Argumente, einen eigenen Pfad zu `esptool` oder Python zu übergeben. Der Daemon
baut die Kommandozeile selbst aus den obigen Feldern.

**Response 202:** `{ "job": { /* FlashJob */ } }` — `state` ist `running`,
`phase` `preparing`.

**Fehler:**

| HTTP | `code` | Wann |
|---|---|---|
| 400 | `invalid_param` | Projekt und Port fehlen, Body ungültig (Prüfungen oben) |
| 404 | `not_found` | unbekanntes Projekt |
| 409 | `device_owned` | der Flash-Schutz greift (nur mit `project`, ohne `force_flash`) |
| 409 | `flash_running` | an diesem Port läuft schon ein Flash |
| 409 | `port_released` | der Port ist per `release` freigegeben |
| 409 | `port_not_connected` | die Verbindung ist beim Eintritt in `identifying` ([[spec_rest#Port-Zustände]]) oder der Daemon beendet sich gerade („The daemon is shutting down“) |
| 409 | `no_port_configured` | `project` ohne Port im Body, Projekt ohne wirksamen Port |
| 503 | `esptool_missing` | `esptool` ist nicht installiert oder nicht startbar |

Der Zustand `standby` des Projekts ist **kein** Grund für eine Ablehnung: Der
Flash-Schutz ordnet die Verbindung zuerst dem anfragenden Projekt zu (wie
`release`, [[spec_rest_port]]), erst dann beginnt der Flash.

```sh
curl -X POST "http://127.0.0.1:3333/api/flash?project=wetterstation" -H "Content-Type: application/json" -d "{\"images\":[{\"offset\":\"0x10000\",\"file\":\"D:/fw/firmware.bin\"}]}"
```

## `GET /api/flash/{job}`

Der Stand eines Jobs.

**Response 200:** `FlashJob` · **Fehler:** 404 `not_found` (unbekannter Job,
auch einer, der aus den letzten 20 gefallen ist, oder nach einem Neustart des
Daemons)

## `GET /api/flash`

Der Job eines Projekts: Query-Parameter `project` (**Pflicht**).

**Response 200:** `{ "job": FlashJob | null }` — der laufende Job des Projekts,
sonst sein letzter; `null`, wenn es keinen gibt. Ein **laufender** Job zählt,
wenn er dem Projekt gehört (`job.project`) oder an dessen wirksamem Port
läuft; ein **abgeschlossener** nur, wenn `job.project` das Projekt ist. ·
**Fehler:** 400 `invalid_param`, 404 `not_found` (unbekanntes Projekt)

## Ablauf

1. Der Daemon prüft die Anfrage, wendet den Flash-Schutz an und legt den Job
   an (Antwort 202). Die Verbindung des Ports wechselt in den Zustand
   `flashing` (der Port ist geschlossen, [[spec_rest#Port-Zustände]]).
2. `esptool` läuft als Kindprozess des Daemons. Der Daemon rechnet dessen
   Fortschritt zum Gesamtwert `percent` um und meldet ihn über den Strom
   ([[spec_rest_stream]], Nachricht `flash`).
3. Nach dem Ende — auch nach einem Fehler — öffnet der Daemon den Port wieder
   und startet das Board mit einem Reset neu (RTS wie bei `POST /api/reset`,
   [[spec_rest_port]]), damit die Startausgabe vollständig im
   Log steht. Ob der Reset greift, hängt vom Board ab (Auto-Reset-Schaltung);
   bei Boards mit nativem USB (Espressif-USB-OTG) setzt `esptool` selbst
   zurück. Gelingt das Öffnen nicht (der Port bleibt einige Sekunden belegt
   oder ist weg), entfällt der Reset, und die Verbindung geht in `connecting`
   wie nach jedem gescheiterten Öffnen.
4. In die History des Projekts kommen zwei `system`-Zeilen zum Flash selbst, in
   dessen laufender Sitzung (ohne Projekt in `Unknown`):
   - `Flash started: <n> file(s), <bytes> bytes, chip <chip>, <baud> baud (job <id>)`
     (`info`) beim Start („1 file“ bei einer Datei, sonst „files“); ihre `id`
     ist `start_line_id`.
   - `Flash finished in <s> s` (`info`, `<s>` mit einer Nachkommastelle) bzw.
     `Flash failed: <error> (exit code <rc>)` (`error`) am Ende.

   Dazu kommen die üblichen Zeilen der Verbindung: nach dem Wiederöffnen
   „State connected …“ und, wo der Daemon den Reset auslöst, „Reset after
   flashing (RTS 100 ms)“ bzw. „Reset after flashing failed: …“. Das
   Wiederöffnen beginnt **keine** neue Sitzung: Diese Zeilen stehen in
   derselben Sitzung wie „Flash started …“ und „Flash finished …“; die nächste
   Sitzung beginnt erst, wenn die neue Firmware bootet (Boot-Marker,
   ROM-Reset oder Zeitsprung, [[spec_protokoll#Sitzungen und Boot-Erkennung]]).
   Gelingt das Wiederöffnen nicht und verbindet die Verbindung danach regulär
   neu, beginnt diese eine Sitzung (`connect`). Der Ein- und Austritt in bzw.
   aus `flashing` erzeugt **keine** Zustandszeile. Der Fortschritt wird
   **nicht** gespeichert. Hat der Daemon für den Port keine Verbindung (kein
   Projekt trägt ihn ein), flasht er trotzdem; es entstehen keine Zeilen,
   `start_line_id` ist `null`, und es gibt nichts wieder zu öffnen.
5. Einen **Abbruch** über die API gibt es nicht; ein Flash läuft zu Ende. Zwei
   Enden sind Fehlschläge: Läuft `esptool` länger als **600 s**, endet der Job
   `failed` mit „esptool did not finish within 600 s on <port>“. Beendet sich
   der Daemon während des Flashs, bricht er `esptool` ab: der Job endet
   `failed` mit `error` „daemon shutting down“ und der Zeile
   `Flash failed: daemon shutting down (exit code <rc>)`; der Port wird nicht
   wieder geöffnet, das Board bleibt im Download-Modus und ist erneut flashbar.
   Während der Daemon sich beendet, sind neue Flashs 409 `port_not_connected`.

Läuft der Flash nur per `port` an einer Verbindung, die keinem Projekt
zugeordnet ist, während mehrere Projekte den Port festlegen, gehört der Job dem
**ältesten** dieser Projekte (`job.project`); die Zeilen und die
`flash`-Nachrichten im Strom gehen nach `Unknown`, und `start_line_id` zeigt in
`Unknown`. `Project.flash` ([[spec_rest#Datenobjekte]]) des Projekts zeigt den Job trotzdem
(nur im Zustand `flashing`).

Während `flashing`:

- `POST /api/send` und `POST /api/reset` sind 409 `port_not_connected`.
- `POST /api/port/release`, `POST /api/port/acquire`,
  `POST /api/connections/identify`, `POST /api/connections/assign` und eine
  Änderung von `port` oder `baud` per `PATCH /api/projects/{p}` bei einem
  Projekt mit diesem Port sind 409 `port_flashing`; ebenso ein `PATCH`, mit dem
  ein Projekt auf den gerade geflashten Port wechseln würde, und das Löschen
  (`DELETE /api/projects/{p}`) eines Projekts, dessen Port gerade geflasht
  wird. Ein Projekt auf dem geflashten Port **anzulegen** ist erlaubt.
- `POST /api/mark`, `lines`, `wait` und der Strom funktionieren unverändert.

## Eigene Flash-Werkzeuge

Der Daemon-Flash ersetzt den Weg über Freigabe und Rückholung nicht:
`POST /api/port/release` und `POST /api/port/acquire`, der Flash-Hook-Vertrag
([[spec_rest_port#Flash-Hook (Vertrag für Flash-Werkzeuge)]]) und
`dbgmon flash -- COMMAND` gelten unverändert. Sie sind der Weg für
eigene Flash-Werkzeuge, für andere Boards als ESP-Chips und für den Fall, dass
der Daemon-Flash nicht geht.
