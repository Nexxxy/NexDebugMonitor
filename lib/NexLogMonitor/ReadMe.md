# NexLogMonitor

Logger mit den Kanälen `Log::debug`, `Log::info`, `Log::warn` und `Log::error`; die
Ausgabe geht über `HardwareSerial`. Jede Zeile beginnt mit `millis()` und einer
Farbe je Kanal.

## Einbinden (Bazel)

In der `BUILD.bazel` des Ziels die Abhängigkeit `//libs/NexLogMonitor` eintragen,
im Code den Header einbinden:

```cpp
#include <Log/Log.h>
```

Das Define `__ESP32__` bringt die Lib selbst mit (`defines` in
`libs/NexLogMonitor/BUILD.bazel`), eine Eintragung im Aufrufer ist nicht nötig.

## Log-Level

Der Level ist eine Compile-Zeit-Einstellung der Lib und steht in `local_defines`
von `libs/NexLogMonitor/BUILD.bazel`:

```
__LOG_LEVEL_DEBUG    alle vier Kanäle (Standard)
__LOG_LEVEL_INFO     info, warn, error
__LOG_LEVEL_WARN     warn, error
__LOG_LEVEL_ERROR    nur error
```

Ein höherer Level schaltet die niedrigeren mit frei. Ein gesperrter Kanal gibt
weder Text noch Zeilenende aus.

## Benutzung

Ausgabe per Streaming, eine Zeile endet mit `Log::endd`. Ohne Ausgabegerät ist die
Ausgabe aus. Die Kanäle und `endd` liegen im Namespace `Log`; mit
`using namespace Log;` gilt die Kurzform `info << ... << endd;`.

```cpp
Serial.begin(115200);
Log::setGlobalOutputDev(&Serial);   // alle vier Kanäle auf Serial

Log::info << "Zähler " << 42 << Log::endd;

{
    using namespace Log;
    info << "Initializing ... ";
    info << "done" << endd;         // eine Zeile: "Initializing ... done"
    warn << endd;                   // leere Log-Zeile (Farbe, Zeitstempel, Zeilenende)
}
```

Auf dem ESP32 schreibt `Log::setGlobalOutputDev()` beim ersten Aufruf mit einem Gerät
einmal pro Boot als erste Zeile im info-Kanal den Boot-Marker
`#NEXLOG BOOT reason=<ESP_RST_*> project=<uuid>` (`reason`: Name des Werts von
`esp_reset_reason()`, z. B. `ESP_RST_POWERON`; `project`: die Projekt-`id` der Firmware,
nur wenn beim Bauen das Makro `NEXLOG_PROJECT_ID` gesetzt ist, s. unten). Der
debugMonitor erkennt daran den Boot, den Reset-Grund und das Projekt. Vor
dem Marker schreibt die Lib einmal `\r\n` direkt aufs Gerät, damit der Marker am
Zeilenanfang steht, auch wenn davor Text ohne Zeilenende kam (z. B. die ROM-Meldung
des ESP32 mit 74880 Baud, die bei 115200 Baud als Müll ankommt). Ist der info-Kanal
per Log-Level abgeschaltet, erscheinen weder Umbruch noch Marker. Firmware loggt nur
über diese Lib, kein `Serial.print`: Nur ihre Zeilen tragen Level und Zeitstempel.

`endd` beendet die Zeile an jeder Position. Ein `"\r\n"` im Text ist nur Text und
beendet keine Log-Zeile.

Die Makros `LOG_ERROR(text)`, `LOG_DEBUG(text)`, `LOG_WARN(text)` und
`LOG_INFO(text)` hängen Funktion, Datei und Zeile an und beenden die Zeile; sie sind
voll qualifiziert und brauchen kein `using`.

### Projekt-id im Boot-Marker

`NEXLOG_PROJECT_ID` ist ein String-Literal mit der Projekt-`id` aus `.dbgmon.json` des
Firmware-Projekts (UUID in kanonischer Form), z. B.
`-DNEXLOG_PROJECT_ID="\"9724747f-bb3f-462e-9ddf-e3cb56604ef1\""` (beim Compiler muss
`-DNEXLOG_PROJECT_ID="<id>"` ankommen). Ohne das Makro endet der Marker nach `reason`.
Mit der `id` ordnet der debugMonitor das Board nach dem Start dem Projekt zu, auch
nach einem Flash auf einem anderen Rechner.

Bei Bazel liefert die Vorlage `dbgmon_project.bzl` (nicht Teil des Kerns) das Define aus
`.dbgmon.json`: In `MODULE.bazel`

```starlark
dbgmon_project = use_repo_rule("//libs/NexLogMonitor:dbgmon_project.bzl", "dbgmon_project")
dbgmon_project(name = "dbgmon_project")
```

und in `libs/NexLogMonitor/BUILD.bazel`

```starlark
load("@dbgmon_project//:defs.bzl", "NEXLOG_DEFINES")
# ...
local_defines = ["__LOG_LEVEL_DEBUG"] + NEXLOG_DEFINES,
```

Das Wurzelpaket braucht eine `BUILD.bazel` (darf leer sein). Mit
`--lockfile_mode=error` einmal `MODULE.bazel.lock` aktualisieren
(`--lockfile_mode=update`). Einzelheiten: `docs/spec/spec_lib.md` im debugMonitor-Repo.

### Zeilenfluss

Es gibt keinen Zeilenpuffer: Jedes Fragment geht direkt aufs Ausgabegerät. Schreibt
ein anderer Kanal dazwischen, wird die offene Zeile auf dem Gerät ihres Kanals
beendet, und der unterbrochene Kanal setzt mit neuem Zeitstempel fort. Ein `nullptr`
als `const char*` gibt nichts aus.

`Log.h` bringt kein `using namespace std;` und keine eigenen Typedefs oder Makros
(`uint64`, `uint32`, `uint16`, `byte`, `null`) mit.

### Typen

`operator<<` nimmt `char`, `int`, `unsigned int`, `long`, `unsigned long` (z. B.
`millis()`), `long long`, `unsigned long long`, `float`, `double`, `const char*`,
`const String&` und `tm&`. `uint8_t`, `uint16_t` und `bool` werden zu `int`
befördert und erscheinen als Zahl.

### Besitz des Ausgabegeräts

- `setOutputDev(HardwareSerial*)` und `Log::setGlobalOutputDev(HardwareSerial*)`
  legen ein Gerät an, das dem Logger gehört; er gibt es beim Ersetzen und beim
  Zerstören frei. `setOutputDev` gibt es je Kanal, z. B. `Log::info.setOutputDev(...)`.
- `setOutputDev(LogOutInterface*)` übernimmt ein fremdes Gerät: Es bleibt Eigentum
  des Aufrufers und muss so lange leben, wie der Logger es nutzt. `nullptr`
  schaltet die Ausgabe ab.
- `Logger` ist nicht kopierbar.

### Eigene Ausgabegeräte

Ein eigenes Gerät implementiert `Log::LogOutInterface`: `print(const char*)` für
Text, `setColor(color_t)` und `newLine()`.
