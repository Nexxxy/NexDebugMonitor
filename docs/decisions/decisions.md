---
type: decision
status: aktuell
hub: true
---

# Entscheidungs-Log

Alle Design- und Scope-Entscheidungen des Projekts über die Zeit — das
**Warum** hinter dem Ist-Stand in [[arch]] und [[spec]].
Append-only: Entscheidungen werden nie gelöscht, sondern bei Revision mit
einem neuen Eintrag überschrieben (der alte bekommt einen Verweis).
Verworfene Optionen stehen hier gleichberechtigt — „bewusst nicht gebaut"
ist eine Entscheidung.

Konventionen:

- Neue Entscheidungen kommen als Zeile **oben** in die Log-Tabelle; braucht
  eine Entscheidung mehr Platz (Alternativen, Messwerte), bekommt sie
  zusätzlich einen Abschnitt unter „Im Detail" (oder ein eigenes
  `decisions_<topic>.md`).
- Jeder Eintrag nennt das Warum, nicht nur das Was. Empirische Belege
  liegen in [[research]], die Umsetzung in [[arch]].

## Log (neueste zuerst)

| Datum | Entscheidung | Warum | Details |
|---|---|---|---|
| 2026-12-05 | **Telnet/LAN ist bewusst nicht Teil des Vorhabens „Projekte + Clear“**; es bleibt Backlog, ohne vorbereitenden Transport-Code | Das Gegenstück in der Lib (ein `LogOutInterface` für TCP) fehlt noch. Ein Transport, der sich nicht gegen eine echte Gegenseite prüfen lässt, wäre spekulativ; die Verbindung eines Projekts bleibt vorerst seriell | [[plan]], [[plan_projekte]] |
| 2026-12-05 | **Clear löscht alles des Projekts**: alle Zeilen und alle Sitzungen, auch die laufende, endgültig; der Sitzungszähler beginnt wieder bei 1 (Nutzerentscheid) | Der Nutzer will nicht mehr benötigte Sitzungen loswerden und danach einen sauberen Neuanfang; ein einziger, eindeutiger Vorgang ist leichter zu verstehen als eine Auswahl einzelner Sitzungen oder Zeilen, die es nicht gibt. Bei offener Verbindung beginnt sofort Sitzung 1 mit Grund `clear` | [[spec_rest#Projektverwaltung]], [[spec_protokoll#Sitzungen und Boot-Erkennung]] |
| 2026-12-05 | **Die Projektangabe ist an allen projektbezogenen Endpunkten Pflicht, ohne Standardprojekt; einzige Ausnahme ist `POST /api/port/release`, das statt `project` ein `port` annehmen darf** (die Antwort nennt das Projekt) | Ein stiller Standard würde Zeilen, `send` oder `reset` unbemerkt an das falsche Board schicken, sobald es mehr als ein Projekt gibt. Flash-Werkzeuge kennen aber den Port, nicht das Projekt; die `id` in der `release`-Antwort lässt den Flash-Hook danach `acquire` aufrufen. Verworfen: Standardprojekt als Fallback | [[spec_rest#Projekte und Projektangabe]], [[spec_rest#Flash-Hook (Vertrag für Flash-Werkzeuge)]], [[spec_cli]] |
| 2026-12-05 | **Die Zeilen-`id` bleibt global** (eine steigende Folge über alle Projekte); ein Cursor gilt immer zusammen mit dem Projekt-Filter | Hub, `wait` und WebSocket lesen per Cursor aus dem Store ([[arch_api#Hub und Wartende]]) und brauchen dafür keine Änderung; die `id` bleibt eindeutig, und auch nach Clear werden keine `id`s wiederverwendet. Verworfen: `id`s je Projekt — der Cursor wäre ein Paar aus Projekt und `id` | [[spec_rest#Projekte und Projektangabe]], [[spec_protokoll#Felder einer Zeile]] |
| 2026-12-05 | **Projekte mit je einer eigenen Verbindung, alle in einer gemeinsamen SQLite-Datei** (eigener Link-Thread, Parser, Sitzungszähler, Freigabe-Lease und Zustand je Projekt; Port und Baudrate wandern aus der Tabelle `config` ins Projekt) | Der Nutzer will mehrere Boards gleichzeitig und per Dropdown wählbar. Eine Verbindung je Projekt hält Zustand und Lease eines Boards unabhängig vom anderen (ein Flash an einem Board trennt das andere nicht). Eine Datenbank bedeutet ein Schema, einen Ort für die Konfiguration und eine Datei zum Sichern. Verworfen: je Board ein eigener Daemon (mehrere Ports, mehrere UIs, mehrere Datenbanken); mehrere Verbindungen je Projekt (kein Bedarf) | [[plan_projekte]], [[spec_rest#Projekte und Projektangabe]], [[spec_cli]] |
| 2026-11-13 | **Daemon-Shutdown über die API mit geordnetem Herunterfahren; Notbremse nach 15 s mit Exit 4** (`POST /api/shutdown`, CLI `dbgmon shutdown`, Knopf in der Web-UI) | Der Nutzer wollte den Daemon aus der Web-UI beenden; Port und DB sollen dabei sauber geschlossen werden (nicht per `kill.sh`). Ein Prozess, der nach dem Shutdown hängt, ist ein Fehlerfall und endet hart mit Exit 4 | [[arch_api#Beenden]], [[spec_rest]], [[spec_cli]], [[arch_ui#Zustand „beendet“]] |
| 2026-11-13 | **Port und Baudrate liegen in der History-Datenbank (Tabelle `config`)**; `serve` ohne `--port` nimmt den zuletzt gespeicherten | Ein Neustart des Daemons (z. B. über `run.sh` ohne Argument) soll mit dem zuletzt genutzten Board weiterlaufen; keine zweite Konfigurationsdatei neben der DB | [[arch_history]], [[spec_rest]] — abgelöst: Port und Baudrate gehören je Projekt (Eintrag „Projekte mit je einer eigenen Verbindung“, 2026-12-05) |
| 2026-11-13 | **Die Filter der Web-UI laufen clientseitig** auf den geladenen Zeilen (höchstens 20000 im Live-Modus) | Filter, Suche und Level-Wechsel wirken sofort und ohne Neuverbinden des WebSockets; die API-Filter bleiben für Skripte und CLI | [[arch_ui#Filter]] |
| 2026-11-13 | **Die Web-UI färbt `warn` Amber statt in der Lib-Farbe Blau** (die Level-Erkennung bleibt an die Lib-Farben gebunden) | Lesbarkeit: Blau ist als Warnfarbe schlecht zu lesen, Amber liest sich eindeutig als Warnung; die Anzeigefarbe ist von der ANSI-Farbe der Serial-Ausgabe unabhängig | [[arch_ui#Darstellung]] |
| 2026-11-13 | **Die CLI spricht HTTP nur mit der Standardbibliothek** (`urllib`, eigene `HTTPConnection` für getrennte Connect-/Read-Timeouts, kein Proxy) | Clients (Flash-Skripte, Modelle) sollen keine Abhängigkeit mitbringen müssen; der Flash-Hook verlangt 0,5 s Verbindungs-Timeout bei langer Antwortzeit von `release`; ein System-Proxy darf lokale Aufrufe nicht umleiten | [[arch_api#Client]], [[spec_rest#Flash-Hook (Vertrag für Flash-Werkzeuge)]] |
| 2026-11-13 | **WebSocket und `wait` werden vom Hub nur geweckt und lesen die Zeilen per Cursor aus dem Store** (kein Weiterreichen der Zeilen über Queues) | Die Reihenfolge ist immer die der `id`, es gehen auch bei Lastspitzen oder Neuverbinden mit `after` keine Zeilen verloren, und es gibt eine einzige Lesepfad-Logik für History und Live | [[arch_api#Hub und Wartende]] |
| 2026-11-13 | **Ein Worker-Thread besitzt den seriellen Port; alle Operationen (Freigeben, Zurückholen, Konfigurieren, Senden, Reset) laufen als Kommandos über Queue und Future** | Nie greifen zwei Threads gleichzeitig auf den Port zu, und `release` antwortet erst, wenn der Port wirklich geschlossen ist — sonst startet das Flash-Werkzeug auf einem noch belegten Port | [[arch_verbindung#Worker-Thread und Kommandos]] |
| 2026-11-13 | **HTTP-Standardport 3333** | Vom Nutzer festgelegt; 7878/8787 sind zu verbreitet | [[spec_rest]] |
| 2026-11-13 | **Flash-Werkzeuge binden den Monitor fail-open per HTTP ein (Flash-Hook), nicht über die CLI.** `release` mit `port`-Filter, 0,5 s Timeout, `DBGMON_URL=off` schaltet ab. Das ESP32-Flash-Skript wird erst nach dem MVP angepasst | Kompilieren und Flashen dürfen auf Rechnern ohne debugMonitor nicht brechen; läuft kein Monitor, ist der Port frei und es gibt nichts zu tun. HTTP braucht nur die Standardbibliothek, keine installierte CLI. Der `port`-Filter verhindert, dass Flashen auf einem anderen Port die Verbindung trennt. Das KI-Modell prüft den Monitor ebenso per `curl` auf `/api/status` | [[spec_rest#Flash-Hook (Vertrag für Flash-Werkzeuge)]], [[plan_mvp]] |
| 2026-11-13 | **Boot-Marker der Lib: `setGlobalOutputDev()` schreibt `#NEXLOG BOOT reason=<esp_reset_reason>` im `info`-Kanal** (vom Nutzer freigegeben) | Eindeutiger Sitzungsbeginn auch dann, wenn die ROM-Meldung fehlt (Monitor verbindet erst nach dem Boot) oder der Zeitstempel nicht zurückspringt; der Reset-Grund hilft beim Debuggen von Abstürzen und Watchdog-Resets | [[spec_protokoll#Sitzungen und Boot-Erkennung]] |
| 2026-11-13 | **Firmware-Modell nutzt die Lib-Kanäle `debug`/`info`/`warn`/`error` statt `Serial.print`** — der Monitor nimmt trotzdem jede Ausgabe an | Nur Lib-Zeilen tragen Level und Board-Zeitstempel; Filter und `wait --fail-on-error` funktionieren nur damit | [[spec_protokoll]] |
| 2026-11-13 | **Lib-Änderungen nur auf ausdrückliche Anfrage; freigegeben ist der Boot-Marker.** Fehler der Lib (z. B. fortgesetzte Zeilen) werden später behoben, der Monitor setzt sie nicht zusammen | Die Lib wird in einem anderen Projekt produktiv genutzt; der Monitor soll mit ihrem Ist-Stand arbeiten | [[spec_protokoll]], [[plan_mvp]] |
| 2026-11-13 | **Level kommt aus der ANSI-Farbe der Lib-Zeile** (37 debug, 32 info, 34 warn, 31 error), kein zusätzlicher Level-Text in der Lib | Die Lib bleibt unverändert; die Farbzuordnung ist fest und dem Monitor bekannt | [[spec_protokoll]] |
| 2026-11-13 | **Port-Freigabe als Lease mit Timeout, plus `dbgmon flash -- BEFEHL`** | Flash-Werkzeuge brauchen den COM-Port exklusiv. Der Lease verhindert, dass ein abgebrochenes Skript den Monitor dauerhaft aussperrt; `flash` holt den Port auch im Fehlerfall zurück | [[spec_rest#Port-Zustände]], [[spec_cli]] |
| 2026-11-13 | **REST auf localhost plus CLI `dbgmon`; kein MCP-Server.** curl bleibt möglich, Skripte nutzen die CLI | Der Zugriff muss aus Shell-Skripten gehen, nicht nur aus einer MCP-fähigen KI-Sitzung. Die CLI liefert Exit-Codes (z. B. `wait`: Treffer/Timeout/Fehler), die Skripte direkt auswerten; Named Pipes wären unter Windows umständlich ohne Mehrwert. Ein MCP-Wrapper kann später auf dieselbe API aufsetzen | [[spec_rest]], [[spec_cli]] |
| 2026-11-13 | **Zuerst nur seriell (COM), ein Board.** LAN/Telnet und mehrere Boards stehen im Backlog | Seriell deckt den akuten Bedarf; bei LAN entfällt das Port-Freigabe-Problem, es kommt also nichts Grundlegendes hinzu | [[spec]], [[plan]] — „ein Board“ abgelöst durch Projekte (Eintrag „Projekte mit je einer eigenen Verbindung“, 2026-12-05); LAN/Telnet bleibt Backlog |
| 2026-11-13 | **Eigenständiger Daemon mit Web-UI im Browser, keine VS-Code-Extension** | Die API muss unabhängig vom Editor laufen (Skripte, andere KI-Sitzungen); eine Web-UI braucht keinen Build-Schritt und ist überall erreichbar | [[spec]] |
| 2026-11-13 | **Python mit uv; FastAPI/uvicorn, pyserial, SQLite** | Vom Nutzer festgelegt (Python/uv); pyserial ist der Standard für COM-Ports und bietet `loop://` für Tests ohne Hardware; SQLite braucht keinen Server und trägt Filter und Suche | [[plan_mvp]] |
| 2026-10-04 | **Doku als Obsidian-Vault unter `docs/`, nach Dokument-Typen in Ordner geteilt (`arch/`, `spec/`, `decisions/`, `research/`, `plan/`, `howto/`, `archive/`), Bestand über Bases aus dem Frontmatter, Pflege durch den `doc-sync`-Agenten, kein Changelog** | Die Struktur hat sich in einem Vorgängerprojekt bewährt: Typ-Ordner trennen Ist-Stand, Begründung und Vorhaben sauber, Bases ersetzen handgepflegte Index-Tabellen, der Link-Checker hält den Vault nach jedem doc-sync-Lauf konsistent. Die Historie liefert git | [[doc-guide]], [[index]] |

## Verbindlicher Scope

_(leer — grundlegende Scope-Festlegungen, die [[spec]] verankert.)_

## Im Detail

_(leer)_
