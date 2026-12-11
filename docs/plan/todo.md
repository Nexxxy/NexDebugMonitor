---
type: plan
status: aktiv
hub: true
---

# TODO — Sammelbecken

Der Zettel für alles, was auffällt, aber gerade nicht dran ist: Bugs,
Feature-Ideen, Schönheitsfehler, „das müsste man mal nachsehen".

**Hier wird nur gesammelt, nicht geplant.** Sobald etwas konkret genug für
eine Umsetzung ist, wandert es nach [[plan]] (eigene Zeile in der Tabelle
oder eigene `plan_<topic>.md`) und wird hier gestrichen. Erledigtes wird
gelöscht, nicht abgehakt — die Historie steht in git.

Abgrenzung zum Backlog in [[plan]]: dort stehen bewusst zurückgestellte
Folge-Tasks aus abgeschlossener Arbeit, also Dinge, die schon einmal
durchdacht wurden. Hier steht das Rohmaterial davor.

## So trägst du ein

Eine Zeile pro Sache, mit Präfix. Mehr Formalia gibt es nicht — unklare
Notizen sind besser als keine.

- `[Bug]` — funktioniert nicht wie erwartet
- `[Idee]` — Feature oder Erweiterung
- `[UI]` — Anzeige, Layout, Wording
- `[Frage]` — „stimmt das eigentlich?", noch kein Befund
- `[Aufräumen]` — Technische Schuld, Refactoring

Wenn du weißt, wo es steckt, häng die Datei dran — das spart die Suche.

## Bugs

- `[Bug]` ROM-Banner `ets Jul 29 2019 12:21:46` (plus Leerzeile) kommt beim ESP32 **vor** `rst:0x…` und landet noch in der alten Sitzung. Boot-Erkennung sollte schon an `^ets ` den Sitzungswechsel machen (und das folgende `rst:0x` nicht doppelt zählen). Am echten Board per `/api/reset` beobachtet. `src/dbgmon/parser.py`, `src/dbgmon/monitor.py`
- `[Bug]` `/api/wait` läuft serverseitig bis zum eigenen Timeout weiter, wenn der Client vorher abbricht. `src/dbgmon/server.py`
- `[Bug]` Windows: Die CLI-Ausgabe in Pipes erscheint in cp1252, Umlaute sind kaputt (am Terminal und mit `--json` stimmt sie). Ausgabe einheitlich als UTF-8 schreiben. `src/dbgmon/cli.py` (`_setup_streams`)
- `[Bug]` Mit `loop://` erscheint das Echo eines `send` mit kleinerer `id` als die zugehörige `host`-Zeile (vermutlich liest der Lese-Thread das Echo, bevor `send` die `host`-Zeile schreibt). Schon vor dem Vorhaben „Projekte + Clear“ so. `src/dbgmon/monitor.py`

## Ideen

_(leer)_

## UI / Anzeige

_(leer)_

## Fragen

- `[Frage]` Das Board machte am echten Gerät einmal einen `POWERON_RESET` ohne API-Reset (13:40:18, 81 s nach einem Test-Reset). Beobachten, ob es wieder passiert.

## Aufräumen

- `[Aufräumen]` Im Testlauf erscheint eine `StarletteDeprecationWarning` („httpx → httpx2“). Behebung braucht eine neue Abhängigkeit — vorher den Nutzer fragen. `pyproject.toml`
- `[Aufräumen]` `spec_rest.md` liegt über der Größengrenze (rund 630 Zeilen, Richtwert 400, Warnung des Link-Checkers ab 600). Schnitt entlang der Abschnitte, z. B. Projektverwaltung und Stream auslagern (`docs/_hooks/split.py`). `docs/spec/spec_rest.md`
- `[Aufräumen]` ruff schließt `docs/` aus (`extend-exclude`), weil `docs/_hooks/*.py` drei Befunde hat: SIM105 in `befunde.py` und `split.py`, B007 in `check_links.py`. Beheben und den Ausschluss entfernen. `pyproject.toml`, `docs/_hooks/`
