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
  store.py     SQLite: Zeilen, Sitzungen, Konfiguration
  monitor.py   verbindet Link, Parser und Store, verteilt Ereignisse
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
| `store.py` | SQLite-History: Zeilen, Sitzungen, Konfiguration, Abfragen mit Filtern | [[arch_history]] |
| `monitor.py` | `Monitor`: verbindet Link, Parser und Store; schreibt `system`-, `host`- und `device`-Zeilen, legt Sitzungen an und verteilt Ereignisse an Listener | [[arch_protokoll#Sitzungen anlegen]], [[arch_verbindung#Ereignisse an den Monitor]] |
| `server.py` | FastAPI-App: REST, `wait`, WebSocket-Strom, statische Web-UI | [[arch_api#Server]] |
| `client.py` | HTTP-Client der CLI | [[arch_api#Client]] |
| `cli.py` | Kommandozeile `dbgmon`, ein Handler je Befehl | [[arch_api#CLI]] |
| `web/` | Web-UI im Browser | [[arch_ui]] |

### Abhängigkeitsrichtung

- `parser` und `link` importieren nichts aus dem Paket (`link` nutzt nur
  pyserial).
- `store` kennt nur die Level-Liste des Parsers.
- `monitor` baut auf `link`, `parser` und `store` auf.
- `server` baut auf `monitor` auf (und nutzt `LinkError`, die Level-Regeln
  des Parsers sowie `store`).
- `client` ist unabhängig vom Rest (nur Standardbibliothek). `cli` nutzt
  `client`; die Daemon-Module (`monitor`, `server`, uvicorn) lädt es erst
  beim Befehl `serve`, ein reiner Client-Aufruf bleibt also schlank.

## Datenfluss

```
Board <-> pyserial <-> Link (Worker-Thread)
                         | link_data(bytes), link_idle()
                         v
                      Monitor --> LineParser --> ParsedLine
                         | add_line / start_session
                         v
                       Store (SQLite)
                         | ("line", Line), ("status", Status)
                         v  Listener
                       Hub (server.py) --> wait, WebSocket
                                             |
                                    Web-UI, dbgmon tail -f
```

- **Board nach History:** Der Link liest Bytes und reicht sie an den
  Monitor; der Parser macht Zeilen daraus, der Monitor speichert sie im
  Store und meldet jede neue Zeile und jede Status-Änderung an seine Listener.
- **API-Anfragen:** HTTP-Endpunkte lesen aus dem Store (`lines`,
  `sessions`) oder rufen Operationen des Monitors auf (`send`, `mark`,
  `config`, `release`, `acquire`, `reset`), die als Kommandos an den
  Link-Thread gehen.
- **Live-Abnehmer:** Der Server ist Listener des Monitors. Das Ereignis weckt
  Wartende (`wait`, WebSocket); die lesen die neuen Zeilen dann selbst aus
  dem Store ([[arch_api#Hub und Wartende]]).
- **CLI:** `cli.py` spricht über `client.py` HTTP mit dem Daemon, `tail -f`
  zusätzlich WebSocket. Die CLI greift nie selbst auf den Port zu.

## Threading

| Thread | Aufgabe |
|---|---|
| Link-Worker `dbgmon-link` | einziger Besitzer des Serial-Objekts; liest, führt Kommandos aus; ruft den Monitor als Listener auf, schreibt also Zeilen in den Store |
| asyncio-Event-Loop (uvicorn) | `async`-Endpunkte (`wait`, WebSocket), der `Hub` |
| Threadpool | synchrone Endpunkte (`def`) und Store-Lesezugriffe der `async`-Endpunkte |

- Operationen anderer Threads am Port laufen als Kommando über eine Queue
  an den Link-Worker ([[arch_verbindung#Worker-Thread und Kommandos]]).
- Der `Monitor` serialisiert Sitzungswechsel und Zeilenschreiben mit einer
  Sperre, damit eine Sitzung nie zwischen auslösender Zeile und ihrem
  Beginn aufgeteilt wird. Der `Store` schreibt unter eigener Sperre
  ([[arch_history#Verbindungen]]).
- Ereignisse gelangen aus dem Link-Thread über
  `loop.call_soon_threadsafe` in die Event-Loop.

## Lebenszyklus des Daemons

1. `dbgmon serve` öffnet den Store, bestimmt Port und Baudrate (Argument,
   sonst gespeicherte Konfiguration) und baut `Monitor` und App.
2. uvicorn startet auf `127.0.0.1`. Im Lifespan der App wird der Hub an
   die Event-Loop gebunden, der Server als Listener registriert und der
   Monitor gestartet: eine `system`-Zeile „Daemon gestartet …“, dann der
   Link-Thread.
3. Beim Beenden entfernt der Lifespan den Listener und stoppt den Monitor;
   der Link-Worker schließt den Port, eine angefangene Zeile wird als
   Teilzeile abgeschlossen. Das Beenden löst Strg+C oder
   `POST /api/shutdown` aus; letzteres fährt geordnet herunter, mit
   Notbremse nach 15 s ([[arch_api#Beenden]]). Danach schließt `serve` den
   Store.

Betrieb (Start, Stopp, Logs, Umgebungsvariablen): [[howto_betrieb]].

## Konfiguration

| Größe | Wirkung |
|---|---|
| `--port`, `--baud` | Port und Baudrate des Daemons; gespeichert in der DB |
| `--http-port` | HTTP-Port auf `127.0.0.1` (Standard 3333) |
| `--db`, `DBGMON_DB` | Pfad der History-Datenbank ([[arch_history#Datenbankpfad]]) |
| `DBGMON_URL` | Adresse des Daemons für Client und Flash-Hook; `off` schaltet den Client ab |
| `DBGMON_HTTP_PORT`, `DBGMON_NO_BROWSER` | nur für `run.sh`/`kill.sh` |

## Tests

Die Tests unter `tests/` laufen ohne Hardware: Die Serial-Fabrik des Links
ist injizierbar (`FakeSerial` in `tests/conftest.py`), daneben dient
pyserials `loop://` als virtueller Port; Uhren (Parser, Link) sind
injizierbar, damit Zeitverhalten ohne `sleep` prüfbar ist. Aufruf: siehe
`CLAUDE.md`.

## Grenzen

- Ein Board an einem seriellen Port; kein LAN/Telnet.
- API und UI nur auf `127.0.0.1`, ohne Authentifizierung.
- Die History wächst unbegrenzt ([[plan_mvp#Offene Entscheidungen]]).
