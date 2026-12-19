# debugMonitor

> **External projects / AI agents:** how to connect to debugMonitor (REST API, CLI, parameters) → [docs/howto/howto_api.md](docs/howto/howto_api.md)

debugMonitor ist die PC-Gegenseite zum Debuggen von Arduino- und
ESP32-Programmen. Ein Hintergrunddienst (Daemon) hält die serielle Verbindung
zu einem oder mehreren Boards, speichert jede Zeile dauerhaft und stellt sie
über eine Web-UI, eine REST-API auf localhost und die Kommandozeile `dbgmon`
bereit. Den genauen Scope beschreibt [docs/spec/spec.md](docs/spec/spec.md).

## Für fremde Projekte: andocken

Wer von außen mitlesen, suchen, warten, senden oder den Port zum Flashen
freigeben will, startet hier:

- Landeseite: [docs/howto/howto_api.md](docs/howto/howto_api.md)
- REST-API-Vertrag: [docs/spec/spec_rest.md](docs/spec/spec_rest.md) mit den
  Teil-Notes [Projekte](docs/spec/spec_rest_projekte.md),
  [Zeilen](docs/spec/spec_rest_zeilen.md),
  [Port](docs/spec/spec_rest_port.md),
  [Flashen über den Daemon](docs/spec/spec_rest_flash.md) und
  [Stream](docs/spec/spec_rest_stream.md)
- Boards und Geräte: Der Daemon erkennt ein Board an seiner MAC (oder an der
  Projekt-`id`, die die Firmware im Boot-Marker meldet) und ordnet die Zeilen
  dem Projekt zu, für das es eingetragen ist; ein Board darf für mehrere
  Projekte eingetragen sein (Port teilen geht, Flash-Schutz gegen das falsche
  Board): [docs/spec/spec_rest_geraete.md](docs/spec/spec_rest_geraete.md),
  Einstieg in [docs/howto/howto_api.md](docs/howto/howto_api.md)
- CLI und Exit-Codes: [docs/spec/spec_cli.md](docs/spec/spec_cli.md)
- Zeilenformat und Level: [docs/spec/spec_protokoll.md](docs/spec/spec_protokoll.md)
- Firmware-Workflow samt `CLAUDE.md`-Baustein für das ESP32-Projekt:
  [docs/howto/howto_esp32.md](docs/howto/howto_esp32.md)
- Firmware-Lib NexLogMonitor: Die Referenz-Kopie liegt in
  [`lib/NexLogMonitor/`](lib/NexLogMonitor); Kern, Abgleichspflicht und
  Prüfung (`dbgmon lib check`): [docs/spec/spec_lib.md](docs/spec/spec_lib.md)
- Zur Laufzeit (automatisch erzeugt, ergänzend zur Spec): `GET /openapi.json`
  und `GET /docs` (Swagger-UI) am laufenden Daemon

Erster Schritt ist der Handshake: Er zeigt, ob der Daemon läuft (Basis-URL
`http://127.0.0.1:3333`, nur localhost — `Host`/`Origin` anderer Namen werden
mit 403 abgelehnt —, keine Authentifizierung), und meldet
mit `version=<bekannte Version>`, ob sich der Vertrag geändert hat (die
App-Version ist die Vertragsversion):

```sh
curl.exe -s --max-time 2 "http://127.0.0.1:3333/api/handshake?version=0.4.0"
```

**Ändert sich die Version gegenüber der Version, die dein Projekt kennt
(`spec_changed: true` bzw. Header `X-Dbgmon-Version`), musst du die Spec
auf Änderungen durchsehen, bevor du weiterarbeitest** — Details in
[docs/howto/howto_api.md](docs/howto/howto_api.md).

**Bei der Einrichtung und bei jedem Versionswechsel gleichst du außerdem die
Kern-Dateien deiner Kopie der Firmware-Lib NexLogMonitor mit der Referenz
`lib/NexLogMonitor/` ab** (`dbgmon lib check <eigene Lib>`; der Handshake
nennt den Pfad in `docs.lib`). Der Kern muss byte-identisch sein, auch wenn
dein Projekt die Lib sonst verändert hat — [docs/spec/spec_lib.md](docs/spec/spec_lib.md).

CLI aus einem fremden Projekt:

```sh
uv run --project D:\projekte\arduino\debugMonitor dbgmon <befehl>
```

## Daemon starten und stoppen

| | Git Bash | cmd / PowerShell |
|---|---|---|
| Starten | `./run.sh [COMx\|loop://] [baud]` | `run.bat [COMx\|loop://] [baud]` |
| Stoppen | `./kill.sh` | `kill.bat` |

Der COM-Port ist optional: Ohne ihn findet der Daemon Boards bekannter
USB-Seriell-Chips an jedem Port (`COM3`, `COM4`, `COM5` …) von selbst; ein
angegebener Port legt ihn für das Projekt fest.

Umgebungsvariablen (u. a. `DBGMON_AUTO_PORTS`, `DBGMON_IGNORE_PORTS`) und Details: [docs/howto/howto_betrieb.md](docs/howto/howto_betrieb.md).

## Entwicklung

- Tests: `uv run pytest` (laufen ohne Hardware). Der Loopback-Test der
  Firmware-Lib braucht g++ (z. B. msys2 ucrt64) und wird ohne Compiler
  übersprungen; einen anderen Compiler setzt `DBGMON_CXX`.
- Lint: `uv run ruff check .`
- Doku-Einstieg: [docs/index.md](docs/index.md), Regeln:
  [docs/doc-guide.md](docs/doc-guide.md)
- Arbeitsweise für Mitarbeit am Projekt selbst: [CLAUDE.md](CLAUDE.md)
