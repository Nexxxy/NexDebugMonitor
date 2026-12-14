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
`LogOut_ArduinoRS232.*`), `BUILD.bazel`, die Bazel-Vorlage
`dbgmon_project.bzl` ([[#Projekt-id per Bazel]]), `ReadMe.md` und zusätzliche
eigene Dateien. Sie sind projektspezifisch und dürfen je Projekt abweichen.

### Boot-Marker

Nur auf dem ESP32 (`__ESP32__`) schreibt `Log::setGlobalOutputDev()` beim
ersten Aufruf mit einem Gerät den Boot-Marker als `info`-Zeile
([[spec_protokoll#Boot-Marker]]):

```
#NEXLOG BOOT reason=<esp_reset_reason()> project=<NEXLOG_PROJECT_ID>
```

- `reason` ist der Name des Werts von `esp_reset_reason()` (z. B.
  `ESP_RST_POWERON`).
- ` project=<NEXLOG_PROJECT_ID>` hängt der Kern nur an, wenn beim Bauen das
  Makro `NEXLOG_PROJECT_ID` definiert ist — ein String-Literal mit der
  Projekt-`id` der Firmware, sinnvollerweise der `id` aus `.dbgmon.json` des
  Firmware-Projekts ([[spec_cli#Projekt-Datei]]), z. B.
  `-DNEXLOG_PROJECT_ID="\"9724747f-bb3f-462e-9ddf-e3cb56604ef1\""` (Shell-Quoting
  wie im Build-System nötig; beim Compiler muss `-DNEXLOG_PROJECT_ID="<id>"`
  ankommen). Ohne Makro endet der Marker nach `reason`. Der Kern prüft den
  Wert nicht; ein ungültiger Wert gilt beim Daemon als fehlend.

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
  leere `raw`-Zeile vor dem Marker. Ist `NEXLOG_PROJECT_ID` gesetzt, erkennt
  ein Daemon, der das Feld `project` nicht kennt, den Marker weiter; sein
  `boot_reason` enthält dann den Rest der Zeile
  (`ESP_RST_POWERON project=<id>`) — sonst harmlos.
- **Neue Firmware ohne `NEXLOG_PROJECT_ID`** schreibt den Marker im Format
  ohne `project`; jeder Daemon wertet ihn wie gewohnt aus.

### Projekt-id per Bazel

Die Referenz-Lib enthält die Vorlage `dbgmon_project.bzl` (Nicht-Kern) für
Bazel-Firmware-Projekte. Sie liest die Projekt-`id` aus `.dbgmon.json` im
Hauptrepo, damit die `id` nur dort steht, und stellt sie für die
`cc_library` der Lib bereit:

- Die Repo-Regel `dbgmon_project` liest die Datei (Attribut `project_file`,
  Standard `//:.dbgmon.json`) bei jedem Fetch; Bazel beobachtet sie, eine
  andere `id` baut die Lib neu. Fehlt die Datei oder ist `id` keine UUID in
  kanonischer Form, bricht der Build mit einer Meldung ab. Die `id` wird
  kleingeschrieben.
- Das erzeugte Repo liefert `defs.bzl` mit `PROJECT_ID` (die `id` als Text)
  und `NEXLOG_DEFINES` (Liste für `defines`/`local_defines` von
  `cc_library`, mit maskierten Anführungszeichen, weil `cc_library` die Werte
  wie eine Bourne-Shell zerlegt).
- Die Regel ist `local`: `bazel vendor` übernimmt das Repo nicht, es entsteht
  immer aus der aktuellen Projekt-Datei.

Einbinden (Lib-Kopie unter `libs/NexLogMonitor`, Vorlage dorthin kopiert):

```starlark
# MODULE.bazel
dbgmon_project = use_repo_rule("//libs/NexLogMonitor:dbgmon_project.bzl", "dbgmon_project")

dbgmon_project(name = "dbgmon_project")
```

```starlark
# libs/NexLogMonitor/BUILD.bazel
load("@dbgmon_project//:defs.bzl", "NEXLOG_DEFINES")

cc_library(
    name = "NexLogMonitor",
    # ...
    local_defines = ["__LOG_LEVEL_DEBUG"] + NEXLOG_DEFINES,
)
```

- Das Wurzelpaket braucht eine `BUILD.bazel` (darf leer sein), damit
  `//:.dbgmon.json` ein gültiges Label ist.
- `local_defines` statt `defines`: Das Makro gilt nur beim Bauen der Lib; eine
  andere `id` baut nur die Lib neu, nicht alles, was von ihr abhängt.
- Läuft Bazel mit `--lockfile_mode=error`, muss `MODULE.bazel.lock` nach der
  Änderung an `MODULE.bazel` einmal aktualisiert werden
  (`--lockfile_mode=update`).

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
  Ersatz-Header statt Arduino-API; einmal ohne, einmal mit
  `NEXLOG_PROJECT_ID`) und liefert das Zeilenformat aus
  [[spec_protokoll]]; die Zeilen durchlaufen Parser und die ganze Kette bis zur
  REST-API. Ohne Compiler wird er übersprungen.

## Was ausdrücklich nicht gilt

- Die Nicht-Kern-Dateien einer fremden Kopie müssen der Referenz nicht
  gleichen.
- debugMonitor ändert fremde Kopien nie selbst; auch `dbgmon lib check` liest
  nur.
