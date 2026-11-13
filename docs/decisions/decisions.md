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
| 2026-11-13 | **HTTP-Standardport 3333** | Vom Nutzer festgelegt; 7878/8787 sind zu verbreitet | [[spec_rest]] |
| 2026-11-13 | **Flash-Werkzeuge binden den Monitor fail-open per HTTP ein (Flash-Hook), nicht über die CLI.** `release` mit `port`-Filter, 0,5 s Timeout, `DBGMON_URL=off` schaltet ab. Das ESP32-Flash-Skript wird erst nach dem MVP angepasst | Kompilieren und Flashen dürfen auf Rechnern ohne debugMonitor nicht brechen; läuft kein Monitor, ist der Port frei und es gibt nichts zu tun. HTTP braucht nur die Standardbibliothek, keine installierte CLI. Der `port`-Filter verhindert, dass Flashen auf einem anderen Port die Verbindung trennt. Das KI-Modell prüft den Monitor ebenso per `curl` auf `/api/status` | [[spec_rest#Flash-Hook (Vertrag für Flash-Werkzeuge)]], [[plan_mvp]] |
| 2026-11-13 | **Boot-Marker der Lib: `setGlobalOutputDev()` schreibt `#NEXLOG BOOT reason=<esp_reset_reason>` im `info`-Kanal** (vom Nutzer freigegeben) | Eindeutiger Sitzungsbeginn auch dann, wenn die ROM-Meldung fehlt (Monitor verbindet erst nach dem Boot) oder der Zeitstempel nicht zurückspringt; der Reset-Grund hilft beim Debuggen von Abstürzen und Watchdog-Resets | [[spec_protokoll#Sitzungen und Boot-Erkennung]] |
| 2026-11-13 | **Firmware-Modell nutzt die Lib-Kanäle `debug`/`info`/`warn`/`error` statt `Serial.print`** — der Monitor nimmt trotzdem jede Ausgabe an | Nur Lib-Zeilen tragen Level und Board-Zeitstempel; Filter und `wait --fail-on-error` funktionieren nur damit | [[spec_protokoll]] |
| 2026-11-13 | **Lib-Änderungen nur auf ausdrückliche Anfrage; freigegeben ist der Boot-Marker.** Fehler der Lib (z. B. fortgesetzte Zeilen) werden später behoben, der Monitor setzt sie nicht zusammen | Die Lib wird in einem anderen Projekt produktiv genutzt; der Monitor soll mit ihrem Ist-Stand arbeiten | [[spec_protokoll]], [[plan_mvp]] |
| 2026-11-13 | **Level kommt aus der ANSI-Farbe der Lib-Zeile** (37 debug, 32 info, 34 warn, 31 error), kein zusätzlicher Level-Text in der Lib | Die Lib bleibt unverändert; die Farbzuordnung ist fest und dem Monitor bekannt | [[spec_protokoll]] |
| 2026-11-13 | **Port-Freigabe als Lease mit Timeout, plus `dbgmon flash -- BEFEHL`** | Flash-Werkzeuge brauchen den COM-Port exklusiv. Der Lease verhindert, dass ein abgebrochenes Skript den Monitor dauerhaft aussperrt; `flash` holt den Port auch im Fehlerfall zurück | [[spec_rest#Port-Zustände]], [[spec_cli]] |
| 2026-11-13 | **REST auf localhost plus CLI `dbgmon`; kein MCP-Server.** curl bleibt möglich, Skripte nutzen die CLI | Der Zugriff muss aus Shell-Skripten gehen, nicht nur aus einer MCP-fähigen KI-Sitzung. Die CLI liefert Exit-Codes (z. B. `wait`: Treffer/Timeout/Fehler), die Skripte direkt auswerten; Named Pipes wären unter Windows umständlich ohne Mehrwert. Ein MCP-Wrapper kann später auf dieselbe API aufsetzen | [[spec_rest]], [[spec_cli]] |
| 2026-11-13 | **Zuerst nur seriell (COM), ein Board.** LAN/Telnet und mehrere Boards stehen im Backlog | Seriell deckt den akuten Bedarf; bei LAN entfällt das Port-Freigabe-Problem, es kommt also nichts Grundlegendes hinzu | [[spec]], [[plan]] |
| 2026-11-13 | **Eigenständiger Daemon mit Web-UI im Browser, keine VS-Code-Extension** | Die API muss unabhängig vom Editor laufen (Skripte, andere KI-Sitzungen); eine Web-UI braucht keinen Build-Schritt und ist überall erreichbar | [[spec]] |
| 2026-11-13 | **Python mit uv; FastAPI/uvicorn, pyserial, SQLite** | Vom Nutzer festgelegt (Python/uv); pyserial ist der Standard für COM-Ports und bietet `loop://` für Tests ohne Hardware; SQLite braucht keinen Server und trägt Filter und Suche | [[plan_mvp]] |
| 2026-10-04 | **Doku als Obsidian-Vault unter `docs/`, nach Dokument-Typen in Ordner geteilt (`arch/`, `spec/`, `decisions/`, `research/`, `plan/`, `howto/`, `archive/`), Bestand über Bases aus dem Frontmatter, Pflege durch den `doc-sync`-Agenten, kein Changelog** | Die Struktur hat sich in einem Vorgängerprojekt bewährt: Typ-Ordner trennen Ist-Stand, Begründung und Vorhaben sauber, Bases ersetzen handgepflegte Index-Tabellen, der Link-Checker hält den Vault nach jedem doc-sync-Lauf konsistent. Die Historie liefert git | [[doc-guide]], [[index]] |

## Verbindlicher Scope

_(leer — grundlegende Scope-Festlegungen, die [[spec]] verankert.)_

## Im Detail

_(leer)_
