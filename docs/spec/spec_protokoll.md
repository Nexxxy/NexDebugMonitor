---
type: spec
topic: protokoll
status: aktuell
---

# Zeilenformat und Level-Erkennung

Was verbindlich gilt: wie debugMonitor den Byte-Strom des Boards in
Zeilen zerlegt und welche Felder daraus entstehen. Präsens, **datumsfrei**.
Die Umsetzung steht in [[arch]], die Begründung in [[decisions]]. Einstieg für
fremde Projekte: [[howto_api]].

## Geltungsbereich

Jeder Byte-Strom, der über eine serielle Verbindung ankommt; jede Verbindung
(je Port) hat einen eigenen Parser (s. [[spec_rest]]). Die Zeilen landen im
Projekt, dem die Verbindung zugeordnet ist, sonst im System-Projekt
`Unknown`; Zuordnung und Routing stehen in [[spec_rest_geraete]]. Der Parser
setzt kein bestimmtes Format voraus: Was er nicht erkennt, wird als
Rohtext ohne Level gespeichert; verworfen werden nur leere Zeilen
([[#Zeilen bilden]]). Das Zeilenformat gehört zum
über die App-Version versionierten Vertrag ([[spec_rest#Versionierung]]).

## Vertrag

### Zeilen bilden

- Bytes werden als UTF-8 dekodiert, ungültige Bytes ersetzt (kein Abbruch).
- Eine Zeile endet an `\n`; ein vorangehendes `\r` wird entfernt.
- Kommt eine angefangene Zeile **länger als 200 ms** nicht weiter, wird sie
  als Teilzeile abgeschlossen (Prompts ohne Zeilenende, abgebrochene
  Ausgaben). Das Feld `partial` ist dann `true`.
- **Leere Zeilen** (nach Entfernen von `\r` bleibt nichts übrig) werden
  verworfen: Sie werden nicht gespeichert, bekommen keine `id` und haben keinen
  Einfluss auf die Sitzungserkennung. Das gilt auch für Teilzeilen und für
  leere Zeilen aus `Serial.println()`. Eine leere **Lib-Zeile** (Farbe,
  `<millis> ] `, kein Text) ist nicht leer und wird gespeichert.

### Format der NexLogMonitor-Lib

Das Format wird vom Kern der Firmware-Lib erzeugt, dessen Referenz in
debugMonitor liegt und in jedem Firmware-Projekt byte-identisch sein muss
([[spec_lib]]).

Eine Zeile ist eine Lib-Zeile, wenn am Zeilenanfang **nur ANSI-Sequenzen**
und danach `<millis> ] ` stehen. Sie hat die Form:

```
ESC[0;3<c>m<millis> ] <text>
```

Die Farbe `<c>` bestimmt das Level:

| ANSI-Code | Farbe | Level |
|---|---|---|
| `ESC[0;37m` | weiß | `debug` |
| `ESC[0;32m` | grün | `info` |
| `ESC[0;34m` | blau | `warn` |
| `ESC[0;31m` | rot | `error` |

- Das Level kommt aus der **letzten** Farbsequenz (`ESC[…m`) vor dem
  Zeitstempel. Sie muss `ESC[0;3<c>m` oder die Kurzform `ESC[3<c>m` mit
  `<c>` ∈ {1, 2, 4, 7} sein; jede andere letzte Farbsequenz (und jede Zeile
  ohne Farbsequenz) macht die Zeile zu `raw`.
- `<millis>` ist die Board-Laufzeit in Millisekunden (Feld `device_ms`).
- Alle ANSI-Sequenzen werden aus `text` entfernt; die Rohzeile bleibt im
  Feld `raw` erhalten.
- Eine Zeile ohne erkannte Lib-Farbe hat das Level `raw`
  (`Serial.print`, ROM-Bootloader, fremde Bibliotheken).

#### Fremdtext vor einer Lib-Zeile

Hängt sich eine Lib-Zeile an Text ohne Zeilenende an (ROM-Ausgabe mit 74880
Baud, die bei 115200 Baud als Müll ankommt; `Serial.print` ohne Zeilenende;
Firmware ohne den Umbruch vor dem Boot-Marker, s. [[spec_lib]]), steht sie
nicht am Zeilenanfang und wäre `raw`. Deshalb gilt:

- Ist eine Zeile **keine** Lib-Zeile, enthält aber an einer Position größer 0
  die exakte Lib-Sequenz `ESC[0;3<c>m<millis> ] ` oder `ESC[3<c>m<millis> ] `
  mit `<c>` ∈ {1, 2, 4, 7}, wird sie dort **einmal** geteilt (erster Treffer,
  auf Byte-Ebene).
- Der Fremdtext davor wird eine eigene `raw`-Zeile (mit `rst:0x`-Prüfung für
  `rom_reset`, abschließendes `\r` entfernt, `partial: false`).
- Der Rest wird wie jede Zeile ausgewertet — Level, `device_ms`, Boot-Marker
  und `millis_jump` — und hat das `partial` der Originalzeile.
- Beide Teile bekommen eigene `id`s in Empfangsreihenfolge; `raw` enthält
  jeweils nur den eigenen Teil.
- Andere Farben (z. B. `ESC[0;35m`) lösen keine Teilung aus; die Zeile bleibt
  `raw`.

### Felder einer Zeile

| Feld | Inhalt |
|---|---|
| `id` | fortlaufende Nummer, über alle Sitzungen und alle Projekte eindeutig und steigend |
| `ts` | Empfangszeit auf dem PC (ISO 8601, lokale Zeit mit Offset) |
| `session` | Nummer der Sitzung (s. u.) |
| `source` | `device` (vom Board), `host` (Marker/Gesendetes vom PC), `system` (Ereignisse des Monitors: verbunden, freigegeben, Boot erkannt) |
| `level` | `debug`, `info`, `warn`, `error` oder `raw` |
| `device_ms` | Board-Zeitstempel, leer bei Zeilen ohne Lib-Format |
| `text` | Inhalt ohne ANSI-Sequenzen und ohne Zeitstempel-Präfix |
| `raw` | unveränderte Zeile |
| `partial` | `true`, wenn per Timeout abgeschlossen |

### Sitzungen und Boot-Erkennung

Eine **Sitzung** ist ein zusammenhängender Lauf des Boards. Eine neue
Sitzung beginnt (Grund in Klammern, Feld `reason` der Sitzung), wenn

1. der Monitor den Port (wieder) öffnet (`connect`) — mit einer Ausnahme: Das
   Wiederöffnen nach einem Flash über den Daemon beginnt keine Sitzung, die
   laufende läuft weiter ([[spec_rest_flash#Ablauf]]); die nächste beginnt
   über die Boot-Erkennung (Punkte 2–4),
2. der ROM-Bootloader einen Reset meldet (`rom_reset`): Eine Zeile ohne
   Lib-Format beginnt — nach Entfernen führender NUL-Zeichen, Leerzeichen
   und Tabs — mit `rst:0x`,
3. der Boot-Marker der Lib ankommt (`boot_marker`): eine Lib-Zeile mit Level
   `info` und dem Text `#NEXLOG BOOT reason=<grund>[ project=<uuid>]`
   (Format s. [[#Boot-Marker]]). Der Grund wird als `boot_reason` an der
   Sitzung gespeichert. Die Lib schreibt vor dem Marker einmal `\r\n`
   direkt aufs Gerät ([[spec_lib#Boot-Marker]]), damit er am Zeilenanfang
   steht; steht er trotzdem hinter Fremdtext ohne Zeilenende, wird er per
   Teilung erkannt (s. o.),
4. `device_ms` gegenüber der vorigen Lib-Zeile um **mehr als 1000 ms**
   zurückspringt (`millis_jump`), oder
5. der Verlauf des Projekts bei offener Verbindung gelöscht wird (`clear`,
   s. `POST /api/projects/{p}/clear` in [[spec_rest]]), oder
6. die Verbindung dem Projekt zugeordnet wird (`assign`): Die Sitzung beginnt
   mit den Zeilen, die dabei aus `Unknown` ins Projekt wandern
   ([[spec_rest_geraete#Nachträgliche Zuordnung]]).

Besonderheiten:

- Folgt der Boot-Marker **direkt** auf die ROM-Meldung desselben Boots (die
  Sitzung begann mit `rom_reset`, danach kam noch keine Lib-Zeile), beginnt
  keine zweite Sitzung: Die Sitzung behält `rom_reset`, nur `boot_reason`
  wird ergänzt.
- Der Boot-Marker hat Vorrang vor `millis_jump`: Eine Marker-Zeile wird nie
  als Zeitsprung gewertet.
- Mit jedem Sitzungsbeginn wird die Referenz für den Zeitsprung
  zurückgesetzt; die erste Lib-Zeile einer Sitzung löst nie einen
  Rücksprung aus.
- `clear` verwirft alle Sitzungen des Projekts; die neue Sitzung ist dann
  Nummer 1. Ist die Verbindung beim Löschen nicht offen, beginnt Sitzung 1
  mit dem nächsten Verbindungsaufbau (`connect`).

Jeder Sitzungsbeginn erzeugt eine `system`-Zeile
`Session <nr> started (<grund>[, reason=<boot_reason>])`; sie ist die erste
Zeile der neuen Sitzung.

#### Boot-Marker

```
#NEXLOG BOOT reason=<grund> project=<uuid>
```

- Der Marker ist der `text` einer Lib-Zeile mit Level `info`. Nach
  `#NEXLOG BOOT ` folgen durch Leerzeichen getrennte Felder `key=value`;
  Leerraum am Zeilenende zählt nicht.
- `reason` ist **Pflicht**: der Name des Werts von `esp_reset_reason()`
  (z. B. `ESP_RST_POWERON`). Fehlt `reason` oder ist der Wert leer, ist die
  Zeile kein Marker. `boot_reason` der Sitzung ist genau dieser Wert, ohne
  weitere Felder.
- `project` ist **optional**: die Projekt-`id` der Firmware
  ([[spec_cli#Projekt-Datei]]), eine UUID in kanonischer Form
  `8-4-4-4-12` Hex-Ziffern. Groß-/Kleinschreibung ist egal; der Wert wird
  kleingeschrieben. Ein `project`-Wert, der keine solche UUID ist, gilt als
  fehlend — die Zeile bleibt ein gültiger Marker. Mit `project` ordnet der
  Daemon die Verbindung diesem Projekt zu, sofern er es kennt
  ([[spec_rest_geraete#Zuordnung]]).
- Unbekannte weitere Felder und Teile ohne `=` werden ignoriert
  (vorwärtskompatibel). Kommt ein Feld mehrfach vor, gilt das erste.
- Die Reihenfolge der Felder ist frei; die Lib schreibt `reason` zuerst
  ([[spec_lib#Boot-Marker]]).

### Zuordnung und Zähler

- Jede Zeile gehört zur Sitzung, die bei ihrem Eintreffen läuft. Die Zeile,
  die eine Sitzung auslöst (`rst:0x…`, Boot-Marker, Zeile mit Zeitsprung),
  ist deren erste Gerätezeile. Zeilen vor der ersten Sitzung (leere
  History) haben `session: null`.
- Sitzungsnummern gelten je Projekt: Sie beginnen bei 1 und steigen
  fortlaufend. `current` ist die höchste Sitzungsnummer des Projekts.
- `end` einer Sitzung wird gesetzt, wenn die nächste Sitzung beginnt; die
  laufende (höchste) hat `end: null`.
- Ohne Nachfolgerin endet eine Sitzung, wenn der Port des Projekts entfernt
  oder die Verbindung einem anderen Projekt zugeordnet wird (`end_reason`
  `port_removed` bzw. `device_left`, s. [[spec_rest#Datenobjekte]]). Sie
  bleibt die höchste Sitzung (`current`); Zeilen, die danach noch im Projekt
  entstehen (z. B. Marker), gehören weiter zu ihr. Mit dem nächsten
  Verbindungsaufbau beginnt eine neue Sitzung (`connect`).
- Abstecken des Boards beendet keine Sitzung vorzeitig; die nächste Sitzung
  des Projekts beendet sie.
- Die `counts` der Sitzung zählen nur `device`-Zeilen, je Level (einschließlich
  `raw`) — keine `host`- und `system`-Zeilen.

## Was ausdrücklich nicht gilt

- Fortgesetzte Lib-Zeilen (eine Zeile, die ein anderer Kanal unterbrochen
  hat, setzt mit neuem Zeitstempel fort) werden **nicht** wieder
  zusammengesetzt; sie erscheinen als eigene Zeilen.
- Andere ANSI-Farben als die vier oben gelten nicht als Level.
