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
| [[arch_verbindung]] | Link: Worker-Thread, Zustände, Lease, Wiederverbinden, Reset, Port-Präsenz; Teil [[arch_verbindung_geraete]]: Verbindung je Port, Identität, Zuordnung, Routing |
| [[arch_history]] | Store: SQLite-Schema, Migration, Projekte, Abfragen, Clear, DB-Pfad |
| [[arch_api]] | REST-Server, Hub und Wartende, HTTP-Client, CLI mit Projekt-Datei; Teil [[arch_api_projekte]]: Projektverwaltung (Projekt-`id`, Umschlüsseln, Port-Freigabe); Teil [[arch_api_flash]]: Flashen über den Daemon (`esptool` als Kindprozess, Jobs, Fortschritt, Zugriffsschutz) |
| [[arch_ui]] | Web-UI: Datenfluss, Ansichten, Filter, Steuerung |

## Bestand

![[arch.base]]

## 1. Systemüberblick

Ein Daemon (Python-Paket `dbgmon`) hält als einziger Prozess die seriellen
Verbindungen zu den Boards — je **Port** eine —, zerlegt jede Zeile, ordnet sie
dem Projekt zu, dem das Board gehört (sonst dem System-Projekt `Unknown`),
speichert sie in SQLite und stellt sie über REST, WebSocket und Web-UI
bereit. Die Kommandozeile `dbgmon` ist ein Client derselben API.

```
Board -- Link -- Connection -- Parser   (je Port)
                    |
                 Monitor                (je Projekt)
                    |
                 ProjectManager
                    |
                  Store (SQLite, gemeinsam)
                    |
                 server.py -- REST / WebSocket -- Web-UI, CLI
```

- **Schichten:** `parser` und `link` stehen unten, `store` daneben,
  `connection` verbindet sie je Port, `monitor` hält den Verlauf je Projekt,
  `projects` verwaltet beides, `server` setzt darauf auf; `client` und `cli`
  hängen nur an HTTP.
- **Einstiegspunkte:** `dbgmon serve` (Daemon), die übrigen `dbgmon`-Befehle
  (Client), `run.sh`/`kill.sh` (Start und Stopp unter Git Bash) bzw.
  `run.bat`/`kill.bat` (cmd, PowerShell, Doppelklick;
  [[arch_system#Betriebsskripte]], [[howto_betrieb]]).
- Details und Threading: [[arch_system]].
