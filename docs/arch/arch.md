---
type: arch
status: aktuell
hub: true
---

# Architektur: debugMonitor

Die tatsächlich umgesetzte Software: Schichten, Module, Datenflüsse —
Ist-Stand, datumsfrei. Das Warum steht im
[[decisions|Entscheidungs-Log]], verbindliche Verträge/Formate in [[spec]],
empirische Befunde in [[research]], Historie im Git-Log. Pflege-Regeln:
[[doc-guide]].

## Subsysteme

Einstieg über die Note des jeweiligen Subsystems. Wächst eine Note über rund
400 Zeilen, wird sie zum Subsystem-Hub und verlinkt ihre Teile.

| Note | Zuständig für |
|---|---|
| [[arch_system]] | Module, Abhängigkeiten, Datenfluss, Threading, Lebenszyklus |
| [[arch_protokoll]] | Parser, Teilzeilen, Lib-Erkennung, Boot-Erkennung, Sitzungsbildung |
| [[arch_verbindung]] | Link: Worker-Thread, Zustände, Lease, Wiederverbinden, Reset |
| [[arch_history]] | Store: SQLite-Schema, Abfragen, Konfiguration, DB-Pfad |
| [[arch_api]] | REST-Server, Hub und Wartende, HTTP-Client, CLI |
| [[arch_ui]] | Web-UI: Datenfluss, Ansichten, Filter, Steuerung |

## Bestand

![[arch.base]]

## 1. Systemüberblick

Ein Daemon (Python-Paket `dbgmon`) hält als einziger Prozess die serielle
Verbindung zum Board, zerlegt jede Zeile, speichert sie in SQLite und stellt
sie über REST, WebSocket und Web-UI bereit. Die Kommandozeile `dbgmon` ist
ein Client derselben API.

```
Board -- Link -- Monitor -- Parser
                    |
                  Store (SQLite)
                    |
                 server.py -- REST / WebSocket -- Web-UI, CLI
```

- **Schichten:** `parser` und `link` stehen unten ohne Paket-Abhängigkeit,
  `store` daneben, `monitor` verbindet sie, `server` setzt darauf auf;
  `client` und `cli` hängen nur an HTTP.
- **Einstiegspunkte:** `dbgmon serve` (Daemon), die übrigen `dbgmon`-Befehle
  (Client), `run.sh`/`kill.sh` (Start und Stopp unter Git Bash,
  [[howto_betrieb]]).
- Details und Threading: [[arch_system]].
