---
type: spec
topic: lib
status: aktuell
---

# Firmware-Lib NexLogMonitor: Referenz und Kern

Was verbindlich gilt: Die Firmware-Lib NexLogMonitor erzeugt das Zeilenformat,
das debugMonitor versteht ([[spec_protokoll]]). Die maßgebliche Quelle der Lib
liegt in diesem Repository; jedes Firmware-Projekt hat eine eigene Kopie, deren
**Kern** mit der Referenz übereinstimmen muss. Präsens, **datumsfrei**. Die
Begründung steht in [[decisions]]. Einstieg für fremde Projekte: [[howto_api]].

## Geltungsbereich

- Die **Referenz-Kopie** liegt unter `lib/NexLogMonitor/` im
  debugMonitor-Repository. Sie ist die maßgebliche Quelle der Lib und mit der
  App-Version versioniert: Jedes debugMonitor-Release enthält den dazu
  passenden Lib-Stand.
- Jedes Firmware-Projekt führt eine **eigene Kopie** der Lib und darf sie
  verändern — mit Ausnahme des Kerns.
- Der laufende Daemon nennt den Pfad der Referenz im Handshake
  (`docs.lib`) und den Pfad dieser Note (`docs.lib_spec`),
  [[spec_rest#`GET /api/handshake`]]. `docs.lib` hängt nur am Verzeichnis
  `lib/NexLogMonitor` und gilt auch ohne `docs/`; `docs.lib_spec` ist `null`,
  wenn `docs/` oder diese Note fehlt.

## Vertrag

### Kern und Nicht-Kern

Der **Kern** besteht genau aus den Dateien, die `lib/NexLogMonitor/CORE.sha256`
auflistet (Format von `sha256sum`, Pfade relativ zum Lib-Wurzelverzeichnis):

| Kern-Datei | Rolle |
|---|---|
| `Log/Log.h`, `Log.cpp` | Log-Kanäle, Zeilenformat, Zeitstempel, Farben, Boot-Marker |
| `Log/LogTypes.h` | Typen der Kanäle und Ausgaben |
| `Log/LogOutInterface.h`, `LogOutInterface.cpp` | Ausgabe-Schnittstelle zwischen Kern und Plattform-Adapter |

Der Kern erzeugt das in [[spec_protokoll]] beschriebene Zeilenformat. Weicht
er ab, erkennt der Daemon Level, Board-Zeit und Boot-Marker nicht mehr
zuverlässig. Deshalb muss der Kern in jeder Kopie **byte-identisch** mit der
Referenz derselben debugMonitor-Version sein.

**Nicht Kern** sind die Plattform-Adapter (`LogOut_ESP32.*`,
`LogOut_ArduinoRS232.*`), `BUILD.bazel`, `ReadMe.md` und zusätzliche eigene
Dateien. Sie sind projektspezifisch und dürfen je Projekt abweichen.

### Boot-Marker

Nur auf dem ESP32 (`__ESP32__`) schreibt `Log::setGlobalOutputDev()` beim
ersten Aufruf mit einem Gerät den Boot-Marker als `info`-Zeile
`#NEXLOG BOOT reason=<esp_reset_reason()>` ([[spec_protokoll#Sitzungen und Boot-Erkennung]]).
Davor schreibt die Lib **genau einmal** `\r\n` direkt auf das Gerät — ohne
Farbe und ohne Zeitstempel, nicht über das Lib-Zeilenformat. Eine offene
Lib-Zeile gilt damit als beendet, und der Marker steht am Zeilenanfang, auch
wenn davor Text ohne Zeilenende kam (der ROM-Bootloader sendet mit 74880 Baud;
bei 115200 Baud kommt Müll ohne Zeilenende an).

- Der Umbruch wird nur geschrieben, wenn auch der Marker geschrieben wird:
  Ist der `info`-Kanal per Log-Level abgeschaltet, erscheinen beide nicht.
- Spätere Aufrufe von `setGlobalOutputDev()` schreiben weder Umbruch noch
  Marker.

### Kompatibilität

- **Firmware-Projekte** übernehmen den geänderten Kern byte-genau aus der
  Referenz; `dbgmon lib check` meldet die Abweichung ([[spec_cli#Lib-Kern prüfen]]).
- **Ältere Firmware** (ohne den Umbruch) funktioniert weiter: Der Daemon teilt
  die Zeile vor dem Marker ([[spec_protokoll#Fremdtext vor einer Lib-Zeile]]),
  die Boot-Erkennung bleibt auch dort robust.
- **Neue Firmware mit älterem Daemon** erzeugt höchstens eine zusätzliche
  leere `raw`-Zeile vor dem Marker.

### Pflicht fremder Projekte

Ein Firmware-Projekt, das debugMonitor nutzt, gleicht seine Lib-Kopie mit der
Referenz ab — **bei der Einrichtung und bei jedem Versionswechsel**
(Handshake `spec_changed: true`), auch wenn es die Lib modifiziert hat:

1. **Kern prüfen:** `dbgmon lib check <eigene Lib>` ([[spec_cli#Lib-Kern prüfen]])
   oder, ohne Werkzeug,
   `cd <eigene Lib> && sha256sum -c <docs.lib>/CORE.sha256`.
2. **Weicht der Kern ab:** Abweichung dem Nutzer melden und die Kern-Dateien
   byte-genau aus der Referenz (`docs.lib`) übernehmen.
3. **Eigene Modifikationen** gehören nicht in Kern-Dateien, sondern in eigene
   Dateien außerhalb des Kerns — oder werden als Änderungswunsch an die
   Referenz in debugMonitor herangetragen.
4. **Nicht-Kern-Dateien** mit der Referenz vergleichen und relevante
   Änderungen (z. B. am Adapter) übernehmen; eigene Anpassungen dort dürfen
   bleiben.

### Änderungen am Kern

Kern-Änderungen entstehen nur in der Referenz in debugMonitor. `CORE.sha256`
wird im selben Zug aktualisiert, mit
`uv run python -m dbgmon.libcore --update` (Prüfsummen der gelisteten
Dateien neu; mit angehängten Dateinamen relativ zum Lib-Wurzelverzeichnis wird
die Kern-Liste neu gesetzt) oder
`cd lib/NexLogMonitor && sha256sum -b <Kern-Dateien> > CORE.sha256`. Das Format
ist das binäre `sha256sum` (`<hash> *<pfad>`, LF, relative Pfade ohne `..`).
Betrifft die Änderung das Zeilenformat, wird zuerst [[spec_protokoll]]
angepasst.

Zwei Tests im debugMonitor-Repository sichern den Kern ab:

- **Manifest-Test:** Die Prüfsummen in `CORE.sha256` passen zu den
  Referenz-Dateien, und diese haben kein CRLF; eine Änderung am Kern ohne neue
  Prüfsummen schlägt fehl.
- **Loopback-Test:** Der Kern lässt sich unverändert für den Host bauen (g++,
  Ersatz-Header statt Arduino-API) und liefert das Zeilenformat aus
  [[spec_protokoll]]; die Zeilen durchlaufen Parser und die ganze Kette bis zur
  REST-API. Ohne Compiler wird er übersprungen.

## Was ausdrücklich nicht gilt

- Die Nicht-Kern-Dateien einer fremden Kopie müssen der Referenz nicht
  gleichen.
- debugMonitor ändert fremde Kopien nie selbst; auch `dbgmon lib check` liest
  nur.
