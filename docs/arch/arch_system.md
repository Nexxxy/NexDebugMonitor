---
type: arch
topic: system
status: aktuell
---

# Systemüberblick: Module, Datenfluss, Threading

Ist-Stand: wie debugMonitor als Ganzes gebaut ist. Ein Python-Paket `dbgmon`
(unter `src/`) liefert den Daemon mit REST-API und Web-UI sowie die
Kommandozeile `dbgmon`, die dieselbe API als Client nutzt. Verbindliche
Verträge stehen in [[spec]], das Warum in [[decisions]].

## Verzeichnisbaum

```
src/dbgmon/
  parser.py    Bytes -> Zeilen, Level, Boot-Erkennung
  link.py      serielle Verbindung (Worker-Thread)
  store.py     SQLite: Projekte, Zeilen, Sitzungen
  monitor.py   verbindet Link, Parser und Store eines Projekts, verteilt Ereignisse
  projects.py  ProjectManager: alle Projekte (je ein Monitor), Clear, Ereignisverteilung
  server.py    FastAPI-App: REST, WebSocket, Web-UI
  client.py    HTTP-Client der CLI (nur Standardbibliothek)
  cli.py       Kommandozeile dbgmon
  web/         index.html, app.js, style.css (kein Build-Schritt)
tests/         pytest, ohne Hardware
run.sh         Daemon vom Terminal gelöst starten (Git Bash)
kill.sh        Daemon beenden (Git Bash)
```

## Module

| Modul | Aufgabe | Details |
|---|---|---|
| `parser.py` | zerlegt den Byte-Strom in Zeilen, erkennt Level, `device_ms` und Sitzungsbeginn | [[arch_protokoll]] |
| `link.py` | besitzt den COM-Port: Öffnen, Lesen, Wiederverbinden, Freigabe-Lease, Senden, Reset | [[arch_verbindung]] |
| `store.py` | SQLite-History: Projekte, Zeilen, Sitzungen, Abfragen mit Filtern, Clear | [[arch_history]] |
| `monitor.py` | `Monitor` (einer je Projekt): verbindet Link, Parser und Store; schreibt `system`-, `host`- und `device`-Zeilen, legt Sitzungen an, führt Clear aus und verteilt Ereignisse an Listener | [[arch_protokoll#Sitzungen anlegen]], [[arch_verbindung#Ereignisse an den Monitor]] |
| `projects.py` | `ProjectManager`: besitzt den gemeinsamen `Store` und je Projekt einen `Monitor`; legt Projekte an, ändert und löscht sie, prüft Namen und Port-Konflikte, führt Clear aus und verteilt die Ereignisse aller Monitore als `(project_id, kind, payload)` | [[arch_api#Projektverwaltung]] |
| `server.py` | FastAPI-App: REST, `wait`, WebSocket-Strom, statische Web-UI | [[arch_api#Server]] |
| `client.py` | HTTP-Client der CLI | [[arch_api#Client]] |
| `cli.py` | Kommandozeile `dbgmon`, ein Handler je Befehl | [[arch_api#CLI]] |
| `web/` | Web-UI im Browser | [[arch_ui]] |

### Abhängigkeitsrichtung

- `parser` und `link` importieren nichts aus dem Paket (`link` nutzt nur
  pyserial).
- `store` kennt nur die Level-Liste des Parsers.
- `monitor` baut auf `link`, `parser` und `store` auf.
- `projects` baut auf `monitor`, `link` und `store` auf.
- `server` baut auf `projects` auf (und nutzt `monitor`, `LinkError`, die
  Level-Regeln des Parsers sowie `store`).
- `client` ist unabhängig vom Rest (nur Standardbibliothek). `cli` nutzt
  `client`; die Daemon-Module (`projects`, `server`, uvicorn) lädt es erst
  beim Befehl `serve`, ein reiner Client-Aufruf bleibt also schlank.

## Datenfluss

```
Board <-> pyserial <-> Link (Worker-Thread je Projekt)
                         | link_data(bytes), link_idle()
                         v
                      Monitor (je Projekt) --> LineParser --> ParsedLine
                         | add_line / start_session
                         v
                       Store (SQLite, gemeinsam)
                         | ("line", Line), ("status", Project), ("cleared", {})
                         v  Listener des Monitors
                       ProjectManager --> (project_id, kind, payload)
                         v  Listener
                       Hub (server.py) --> wait, WebSocket (je Projekt)
                                             |
                                    Web-UI, dbgmon tail -f
```

- **Board nach History:** Der Link eines Projekts liest Bytes und reicht sie
  an dessen Monitor; der Parser macht Zeilen daraus, der Monitor speichert
  sie im Store (mit der Projekt-`id`) und meldet jede neue Zeile und jede
  Status-Änderung an seine Listener.
- **Mehrere Projekte:** Jedes Projekt hat eigenen Link, Monitor, Parser,
  Sitzungszähler und Freigabe-Lease; nur der `Store` und der
  `ProjectManager` sind gemeinsam. Der `ProjectManager` hängt sich als
  Listener an jeden Monitor und reicht dessen Ereignisse mit der Projekt-`id`
  weiter.
- **API-Anfragen:** HTTP-Endpunkte lösen die Projektangabe (`project`) in den
  Monitor des Projekts auf, lesen aus dem Store (`lines`, `sessions`, immer
  mit Projekt-Filter) oder rufen Operationen des Monitors auf (`send`,
  `mark`, `release`, `acquire`, `reset`, `clear`), die als Kommandos an den
  Link-Thread gehen. Projekte anlegen, ändern und löschen geht über den
  `ProjectManager`.
- **Live-Abnehmer:** Der Server ist Listener des `ProjectManager`. Das
  Ereignis weckt die Wartenden (`wait`, WebSocket) **dieses** Projekts; die
  lesen die neuen Zeilen dann selbst aus dem Store
  ([[arch_api#Hub und Wartende]]).
- **CLI:** `cli.py` spricht über `client.py` HTTP mit dem Daemon, `tail -f`
  zusätzlich WebSocket. Die CLI greift nie selbst auf den Port zu.

## Threading

| Thread | Aufgabe |
|---|---|
| Link-Worker `dbgmon-link` (einer je Projekt) | einziger Besitzer des Serial-Objekts seines Projekts; liest, führt Kommandos aus; ruft den Monitor als Listener auf, schreibt also Zeilen in den Store |
| asyncio-Event-Loop (uvicorn) | `async`-Endpunkte (`wait`, WebSocket), der `Hub` |
| Threadpool | synchrone Endpunkte (`def`) und Store-Lesezugriffe der `async`-Endpunkte |

- Operationen anderer Threads am Port laufen als Kommando über eine Queue
  an den Link-Worker des Projekts ([[arch_verbindung#Worker-Thread und Kommandos]]).
- Der `Monitor` serialisiert Sitzungswechsel, Zeilenschreiben und Clear seines
  Projekts mit einer Sperre, damit eine Sitzung nie zwischen auslösender Zeile
  und ihrem Beginn aufgeteilt wird. Der `ProjectManager` serialisiert
  Änderungen an der Projektmenge mit einer eigenen Sperre; der `Store`
  schreibt unter eigener Sperre ([[arch_history#Verbindungen]]).
- Ereignisse gelangen aus den Link-Threads (bzw. den API-Threads) über
  `loop.call_soon_threadsafe` in die Event-Loop.

## Lebenszyklus des Daemons

1. `dbgmon serve` öffnet den Store (Migration einer älteren Datenbank
   inklusive, [[arch_history#Schema-Version und Migration]]), baut den
   `ProjectManager` — er legt je gespeichertem Projekt einen `Monitor` an —
   und richtet die Projekte nach den Argumenten ein: `--project` legt das
   Projekt bei Bedarf an und setzt `--port`/`--baud`; ohne Projekt in der DB
   entsteht `default`. Danach baut `serve` die App.
2. uvicorn startet auf `127.0.0.1`. Im Lifespan der App wird der Hub an
   die Event-Loop gebunden, der Server als Listener des `ProjectManager`
   registriert und der `ProjectManager` gestartet: je Projekt eine
   `system`-Zeile „Daemon gestartet …“, dann dessen Link-Thread. Projekte,
   die später entstehen, starten sofort („Projekt angelegt …“).
3. Beim Beenden entfernt der Lifespan den Listener und stoppt den
   `ProjectManager`; jeder Link-Worker schließt seinen Port, eine
   angefangene Zeile wird als Teilzeile abgeschlossen. Das Beenden löst
   Strg+C oder `POST /api/shutdown` aus; letzteres schreibt je Projekt eine
   `system`-Zeile und fährt geordnet herunter, mit Notbremse nach 15 s
   ([[arch_api#Beenden]]). Danach schließt `serve` den Store.

Betrieb (Start, Stopp, Logs, Umgebungsvariablen): [[howto_betrieb]].

## Konfiguration

| Größe | Wirkung |
|---|---|
| `--project`, `--port`, `--baud` | Projekt (wird angelegt, falls es fehlt) und dessen Port und Baudrate; gespeichert im Projekt der DB. Ohne `--project` gelten `--port`/`--baud` für das einzige bzw. neu angelegte Projekt `default` |
| `--http-port` | HTTP-Port auf `127.0.0.1` (Standard 3333) |
| `--db`, `DBGMON_DB` | Pfad der History-Datenbank ([[arch_history#Datenbankpfad]]) |
| `DBGMON_URL` | Adresse des Daemons für Client und Flash-Hook; `off` schaltet den Client ab |
| `DBGMON_PROJECT` | Projekt für die projektbezogenen CLI-Befehle (Vorgabe von `-p`); `run.sh` nutzt es als Projekt für COM-Port und Baudrate (Standard `default`) |
| `DBGMON_HTTP_PORT`, `DBGMON_NO_BROWSER` | nur für `run.sh`/`kill.sh` |

## Tests

Die Tests unter `tests/` laufen ohne Hardware: Die Serial-Fabrik des Links
ist injizierbar (`FakeSerial` in `tests/conftest.py`), daneben dient
pyserials `loop://` als virtueller Port; Uhren (Parser, Link) sind
injizierbar, damit Zeitverhalten ohne `sleep` prüfbar ist. Aufruf: siehe
`CLAUDE.md`.

## Grenzen

- Mehrere Projekte und damit mehrere COM-Ports laufen parallel, aber je
  Projekt genau ein Board an einem seriellen Port; kein LAN/Telnet.
- API und UI nur auf `127.0.0.1`, ohne Authentifizierung.
- Die History wächst unbegrenzt ([[plan_mvp#Offene Entscheidungen]]).
