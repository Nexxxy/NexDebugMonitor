---
type: plan
topic: system
status: aktiv
---

# Plan: MVP — serieller Monitor mit API, CLI und Web-UI

Was kommt. Futur, mit Ziel-Status je Task. Am erledigten Task steht ein
**Abschluss-Beleg** (Datum, Commit oder Verweis) — keine Testzahlen, ob die
Suite grün ist, sagt der Testlauf.

Ist alles erledigt: `status: abgeschlossen`, dann nach `archive/plans/`
verschieben und auf `eingefroren` setzen (s. [[doc-guide#7. Archivierung]]).

## Ziel

Ein Board an einem COM-Port: Der Daemon loggt alles in die History, die
Web-UI zeigt es live, und das Firmware-Modell kann per `dbgmon` lesen,
warten und zum Flashen den Port freigeben. Verträge: [[spec_protokoll]],
[[spec_rest]] (vollständige REST-Referenz), [[spec_cli]].

Geplanter Aufbau (Paket `dbgmon` unter `src/`):

| Modul | Aufgabe |
|---|---|
| `parser.py` | Bytes → Zeilen-Datensätze, Level, `device_ms`, Boot-Erkennung |
| `store.py` | SQLite: Zeilen, Sitzungen, Abfragen mit Filtern |
| `link.py` | serielle Verbindung: Öffnen, Wiederverbinden, Freigabe-Lease, Senden, Reset |
| `server.py` | FastAPI-App: REST, WebSocket, `wait`, statische Web-UI |
| `cli.py` | Kommandozeile `dbgmon`, spricht REST (Standardbibliothek `urllib`) |
| `web/` | HTML/JS/CSS ohne Build-Schritt |

Tests laufen ohne Hardware: pyserial bietet `loop://` als virtuellen Port.

## Tasks

| ID | Task | Status | Beleg |
|---|---|---|---|
| M1 | Projektgerüst: `pyproject.toml` (uv), `src/dbgmon/`, pytest, ruff, Einstiegspunkt `dbgmon`; Test- und Lint-Kommando in `CLAUDE.md` | offen | |
| M2 | Parser nach [[spec_protokoll]]: Zeilenbildung inkl. 200-ms-Teilzeilen, ANSI-Level, `device_ms`, ANSI-Bereinigung, Boot-Erkennung (`rst:0x`, Zeitsprung). Unit-Tests mit echten Lib-Zeilen | offen | |
| M3 | Store: SQLite-Schema (Zeilen, Sitzungen), Einfügen, Abfragen mit `last`/`after`/`session`/`level`/`grep`/`source` | offen | |
| M4 | Link: Port öffnen ohne DTR/RTS, Lese-Schleife, Wiederverbinden jede Sekunde, Freigabe mit Lease, Senden, Reset per RTS; `system`-Zeilen bei Zustandswechseln. Tests über `loop://` | offen | |
| M5 | Server: alle Endpunkte, Datenobjekte und Fehlercodes aus [[spec_rest]], `wait` mit `fail`/`fail_on_error`, WebSocket-Strom | offen | |
| M6 | CLI: alle Befehle und Exit-Codes aus [[spec_cli]], `--json`, `flash -- …` mit Zurückholen auch im Fehlerfall | offen | |
| M7 | Web-UI: Live-Liste mit Level-Farben, Level-Filter, Suche, Sitzungswahl, Port-Zustand mit Freigeben/Zurückholen/Reset, Sendezeile, Auto-Scroll mit Pause | offen | |
| M8 | HowTos: Daemon starten; Baustein für die `CLAUDE.md` des ESP32-Projekts — erst `curl.exe -s http://127.0.0.1:3333/api/status` prüfen, ohne Antwort ohne Monitor weiterarbeiten, sonst Logs per curl oder `dbgmon` lesen/warten | offen | |
| M10 | Flash-Skript im ESP32-Projekt (`tools/esp/flash_monitor.py.tpl`) um den Flash-Hook aus [[spec_rest#Flash-Hook (Vertrag für Flash-Werkzeuge)]] erweitern — **erst nach Abschluss von M1–M8**, auf Freigabe des Nutzers | offen | |
| M9 | Lib NexLogMonitor: `setGlobalOutputDev()` schreibt als erste Zeile im `info`-Kanal `#NEXLOG BOOT reason=<esp_reset_reason>` (im Lib-Repo, vom Nutzer freigegeben); Parser erkennt die Zeile als Sitzungsbeginn `boot_marker` | offen | |

Reihenfolge: M1 → M2/M3 parallel → M4 → M5 → M6/M7 parallel → M8. M9 ist
unabhängig, sobald das Marker-Format feststeht.

## Offene Entscheidungen

- **Aufbewahrung der History**: zunächst unbegrenzt; Grenze (Tage oder
  Zeilen) wird festgelegt, wenn die Datenbank spürbar wächst.
