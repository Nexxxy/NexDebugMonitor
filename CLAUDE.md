# debugMonitor — Arbeitsweise

## Modell- und Agenten-Aufteilung (verbindliche Baseline)

Die Arbeit in diesem Projekt ist nach Rollen auf Modelle verteilt:

| Rolle | Modell | Wer/Wo |
|---|---|---|
| Planung, Analyse, Task-Generierung | Fable | Hauptsession (kein Subagent) |
| Implementierung, Testing, Shell-Skripte | Opus | Subagent `implementer` |
| Dokumentation (README, docs/) nachziehen | Sonnet | Subagent `doc-sync` |
| Git-Operationen (Commit, Branch, Merge, Push) | Sonnet | Subagent `git-cmdr` |
| Release-Management (Version-Bump, Tagging, Release-Skripte) | Sonnet | Subagent `release-agent` |
| Datenanalysen (ungefiltert, ohne eigene Schlüsse) | Sonnet | Subagent `dr-analyst` |

Regeln für die Hauptsession:

- **Planung/Analyse selbst machen, nicht delegieren.** Die Hauptsession erkundet den Code, analysiert Probleme und zerlegt Aufgaben in konkrete, in sich abgeschlossene Tasks.
- **Implementierung an `implementer` delegieren**, sobald ein Task konkret genug ist (betroffene Dateien + gewünschtes Verhalten benannt). Dem Agenten den vollständigen Task-Kontext mitgeben — er startet ohne Vorwissen aus der Konversation.
- **Git-Operationen an `git-cmdr` delegieren** (Status, Commits, Branches, Merges, Pushes).
- **Release-Vorgänge an `release-agent` delegieren** — Version bumpen, taggen, veröffentlichen. Niemals manuell `git tag` setzen oder die Version in der Versionsdatei von Hand ändern; sobald es ein Release-Skript gibt, kennt `release-agent` es und nutzt ausschließlich dieses.
- **Nach jedem Fix/Feature `doc-sync` aufrufen**, damit die Doku im selben Zug aktuell bleibt. Die Doku ist ein **Obsidian-Vault** unter `docs/`, nach Dokument-Typen in Ordner geteilt (`arch/`, `spec/`, `decisions/`, `research/`, `plan/`, `howto/`, `archive/`); Links sind Wikilinks (`[[arch]]`), jede Note trägt Frontmatter (`type`/`topic`/`status`). Die verbindlichen Regeln stehen in **`docs/doc-guide.md`** (u. a.: arch/spec datumsfrei und ohne Altstand, keine Testzahlen, Entscheidungen ins Log `decisions/decisions.md`, Notes unter ~400 Zeilen). Einstieg: `docs/index.md`.
- **Kein Changelog.** Die Änderungshistorie liefert das Git-Log — keine „Was hat sich geändert"-Notizen in der Doku.
- Ausnahme: Trivialänderungen (Tippfehler, Einzeiler) darf die Hauptsession direkt machen; die Doku-Pflicht gilt trotzdem.

## Projekt-Konventionen

- Projekt: PC-Gegenseite zum Debuggen von Arduino/ESP32 — Daemon hält die serielle Verbindung, speichert alle Zeilen, bietet REST-API, CLI `dbgmon` und Web-UI. Scope: `docs/spec/spec.md`, Verträge: `docs/spec/spec_protokoll.md` (Zeilenformat), `docs/spec/spec_rest.md` (**vollständige REST-API-Referenz** — jede API-Änderung zuerst dort), `docs/spec/spec_cli.md` (CLI).
- **Fremde Projekte, die an debugMonitor andocken wollen** (REST-API, CLI, Stream, Parameter): Einstieg ist `docs/howto/howto_api.md` — diese Datei (CLAUDE.md) regelt nur die Arbeit *an* debugMonitor selbst. Root-Wegweiser: `README.md`, `AGENTS.md`.
- **Die App-Version ist die Vertragsversion** (REST, CLI, Zeilenformat) — es gibt keine eigene API-Version. Fremde Projekte melden beim Handshake (`GET /api/handshake?version=<bekannt>`) die Version, die sie kennen; jedes Release (über `release-agent`) erhöht sie, und die Gegenseite muss dann die Spec auf Änderungen durchsehen. Vertragsänderungen daher immer zuerst in `docs/spec/` beschreiben, damit `git log -- docs/spec` sie zeigt.
- Firmware-Gegenstück: Lib NexLogMonitor. **Referenz-Kopie liegt in diesem Repo unter `lib/NexLogMonitor/`** und ist maßgeblich (Vertrag: `docs/spec/spec_lib.md`). Der **Kern** sind die in `lib/NexLogMonitor/CORE.sha256` gelisteten Dateien; jede Kern-Änderung aktualisiert `CORE.sha256` im selben Zug (Test sichert es ab), Bytes bleiben exakt (`.gitattributes`: `-text`). Kern-Änderungen entstehen nur hier, nie zuerst in einer Projekt-Kopie. Projekt-Kopien in anderen Repos (z. B. `D:\projekte\arduino\ESP32_NodeMCU\libs\NexLogMonitor`) **nur auf ausdrückliche Anfrage des Nutzers ändern.**
- Tech-Stack: Python mit `uv`, Paket `dbgmon` unter `src/`; FastAPI/uvicorn, pyserial, SQLite (Standardbibliothek). Web-UI als statisches HTML/JS ohne Build-Schritt.
- Daemon starten/stoppen: `./run.sh [COMx|loop://] [baud]` / `./kill.sh` (Git Bash) bzw. `run.bat [COMx|loop://] [baud]` / `kill.bat` (cmd, PowerShell, Doppelklick; Logik in `run.ps1`/`kill.ps1`) — gleiche Umgebungsvariablen (`DBGMON_HTTP_PORT`, `DBGMON_DB`, `DBGMON_PROJECT`, `DBGMON_NO_BROWSER`) für beide, Details `docs/howto/howto_betrieb.md`. Bei manuellen Tests nie Port 3333 und nie die echte History-DB verwenden, wenn dort ein Daemon des Nutzers läuft — eigenen `DBGMON_HTTP_PORT` und `DBGMON_DB` setzen — und `DBGMON_AUTO_PORTS=off`, sonst öffnet der Test-Daemon automatisch die echten COM-Ports der Boards.
- Test-Kommando: `uv run pytest` — Tests laufen ohne Hardware (pyserial `loop://`).
- Lint-Kommando: `uv run ruff check .`
- Projekt-Umgebung nutzen, nichts global installieren.
- Lange externe Läufe (Datenimporte, Massen-API-Abfragen o. ä.) startet der Nutzer selbst — nur vorbereiten.
- Doku-Sprache: Deutsch.
- Doku-Werkzeuge (`docs/_hooks/*.py`) brauchen nur Python mit Standardbibliothek; der Link-Checker läuft als SubagentStop-Hook nach jedem `doc-sync`-Lauf.
