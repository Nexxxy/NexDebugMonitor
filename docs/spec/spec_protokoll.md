---
type: spec
topic: protokoll
status: aktuell
---

# Zeilenformat und Level-Erkennung

Was verbindlich gilt: wie debugMonitor den Byte-Strom des Boards in
Zeilen zerlegt und welche Felder daraus entstehen. Präsens, **datumsfrei**.
Die Umsetzung steht in [[arch]], die Begründung in [[decisions]].

## Geltungsbereich

Jeder Byte-Strom, der über die serielle Verbindung ankommt. Der Parser
setzt kein bestimmtes Format voraus: Was er nicht erkennt, wird als
Rohtext ohne Level gespeichert, nie verworfen.

## Vertrag

### Zeilen bilden

- Bytes werden als UTF-8 dekodiert, ungültige Bytes ersetzt (kein Abbruch).
- Eine Zeile endet an `\n`; ein vorangehendes `\r` wird entfernt.
- Kommt eine angefangene Zeile **länger als 200 ms** nicht weiter, wird sie
  als Teilzeile abgeschlossen (Prompts ohne Zeilenende, abgebrochene
  Ausgaben). Das Feld `partial` ist dann `true`.

### Format der NexLogMonitor-Lib

Eine Lib-Zeile hat die Form:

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

- Das Level kommt aus der **letzten** Farbsequenz vor dem Zeitstempel.
- `<millis>` ist die Board-Laufzeit in Millisekunden (Feld `device_ms`).
- Alle ANSI-Sequenzen werden aus `text` entfernt; die Rohzeile bleibt im
  Feld `raw` erhalten.
- Eine Zeile ohne erkannte Lib-Farbe hat das Level `raw`
  (`Serial.print`, ROM-Bootloader, fremde Bibliotheken).

### Felder einer Zeile

| Feld | Inhalt |
|---|---|
| `id` | fortlaufende Nummer, über alle Sitzungen eindeutig und steigend |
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
Sitzung beginnt, wenn

1. der Monitor den Port (wieder) öffnet,
2. der ROM-Bootloader einen Reset meldet (Zeile beginnt mit `rst:0x`),
3. `device_ms` gegenüber der vorigen Lib-Zeile um mehr als 1000 ms
   zurückspringt, oder
4. der Boot-Marker der Lib ankommt: eine `info`-Zeile mit dem Text
   `#NEXLOG BOOT reason=<grund>`, wobei `<grund>` der Wert von
   `esp_reset_reason()` ist. Der Grund wird an der Sitzung gespeichert.

Jeder Sitzungsbeginn erzeugt eine `system`-Zeile mit dem Grund.

## Was ausdrücklich nicht gilt

- Fortgesetzte Lib-Zeilen (eine Zeile, die ein anderer Kanal unterbrochen
  hat, setzt mit neuem Zeitstempel fort) werden **nicht** wieder
  zusammengesetzt; sie erscheinen als eigene Zeilen.
- Andere ANSI-Farben als die vier oben gelten nicht als Level.
