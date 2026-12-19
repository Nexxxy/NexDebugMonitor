---
type: spec
topic: api
status: aktuell
teil_von: spec_cli
---

# CLI: Projekte anlegen, ändern, einrichten und löschen

Teil der CLI-Spec ([[spec_cli]]: Projektauswahl, Projekt-Datei, Textformat,
Befehlstabelle, Exit-Codes). Hier stehen die Befehle, die Projekte verwalten:
`project add`, `project set`, `init`, `project rm` und `clear`. Die Endpunkte
dazu stehen in [[spec_rest_projekte]].

## Projekt anlegen und ändern (project add, project set)

`dbgmon project add` legt das Projekt an und startet seine Verbindung. Mit
`--id` gibt es die Projekt-`id` vor; gibt es ein Projekt mit dieser `id`
schon (Antwort 200), endet `add` mit Exit 0, gibt den Hinweis
„project already exists (id …) — unchanged“ auf stderr aus und zeigt das
vorhandene, unveränderte Projekt.
`project set` ändert Name, Port, Baudrate oder `id` (die Projektangabe ist
hier das Positionsargument, nicht `-p`); `--id` stellt das Projekt samt
Zeilen und Sitzungen auf die neue `id` um (Umschlüsseln nach
[[spec_rest_projekte]]). `--port` legt einen festen Port fest; er ist
optional — ohne ihn findet das Projekt sein Board an jedem automatischen Port
([[spec_rest_projekte#Fester Port]]). `--no-port` entfernt die Festlegung
(`"port": null`, [[spec_rest_projekte#Port entfernen]]); zusammen mit `--port` ist es ein
Parameterfehler (Exit 4). Ohne `--id`, `--name`, `--port`, `--no-port`
und `--baud` endet `project set` mit Exit 4 („nothing to change“). `--id`
wird lokal geprüft (kanonische UUID); ein ungültiger Wert ist ein
Parameterfehler (Exit 4). Lehnt der Daemon eine neue `id` bei `add` mit
409 `name_taken` ab, nennt die Meldung
`dbgmon project set NAME --id UUID` als Abhilfe.

Die CLI schickt `port` nur mit, wenn `--port` angegeben ist, und
`"port": null` nur bei `--no-port`. Mehrere Projekte dürfen denselben Port
festlegen ([[spec_rest_geraete#Eine Verbindung je Port]]). `project add`
ohne `--port` legt ein Projekt ohne festen Port an.

## Firmware-Projekt einrichten (init)

`dbgmon init` richtet ein Firmware-Projekt ein; es läuft im Verzeichnis des
Firmware-Projekts (`-p` und `DBGMON_PROJECT` gelten hier nicht):

1. Projekt-Datei suchen wie in [[spec_cli#Projekt-Datei]].
   - Gefunden: `id` und `name` stammen aus ihr. Eine kaputte Datei ist
     Exit 4. Ein angegebenes `NAME`, das (ohne Beachtung der Schreibweise)
     vom `name` der Datei abweicht, ist Exit 4 mit einer Meldung, die beide
     Namen und den Pfad nennt — die Datei wird nie überschrieben.
   - Nicht gefunden: `init` schreibt `.dbgmon.json` ins aktuelle Verzeichnis,
     mit einer neuen zufälligen UUID (Version 4) und `NAME` (Standard: Name
     des aktuellen Verzeichnisses). Ist der Name kein gültiger Projektname
     (Regeln in [[spec_rest#Datenobjekte]]), endet `init` mit Exit 4, ohne
     die Datei zu schreiben.
2. `POST /api/projects` mit `id`, `name` und, falls angegeben, `port`/`baud`.
   Gab es das Projekt schon (200) und sind `--port` oder `--baud` angegeben,
   folgt `PATCH /api/projects/{p}` mit genau diesen Werten — der feste Port
   eines Projekts, das der Daemon schon kennt, lässt sich so setzen. Ohne
   `--port` bleibt ein neues Projekt ohne festen Port (das Board wird an jedem
   automatischen Port gefunden).
3. Ausgabe auf stdout: der Pfad der Datei mit dem Zusatz `created` bzw.
   `found` (Zeile `Project file:`), ob das Projekt im Daemon neu angelegt
   wurde oder es schon gab (Zeile `Daemon:` mit `project created` bzw.
   `project already existed`), und die Felder des Projekts wie bei `status`,
   einschließlich der `board`-Zeile. Mit `--json` eine
   Zeile `{"file": "<pfad>", "file_created": true|false, "project_created": true|false, "project": { /* Project */ }}`.
   Heißt das Projekt im Daemon anders als in der Datei, folgt ein Hinweis
   auf stderr.

Die Datei entsteht vor der Anfrage an den Daemon: Ist er nicht erreichbar,
bleibt sie bestehen, `init` meldet ihren Pfad auf stderr und endet mit
Exit 3; ein späteres `dbgmon init` legt das Projekt dann an. Antwortet der
Daemon mit 409 `name_taken` (ein Projekt dieses Namens hat eine andere `id`),
endet `init` mit Exit 4; die Meldung nennt
`dbgmon project set <name> --id <uuid>`, das das vorhandene Projekt samt
History auf die `id` der Datei umstellt.

## Projekt löschen und Verlauf leeren (project rm, clear)

`project rm` und `clear` fragen vor dem Löschen nach: Die Frage steht auf
stderr (`[y/N]`), die Vorgabe ist „nein“, als Ja gelten nur `y` und `yes`
(ohne Beachtung der Schreibweise). `--yes` überspringt die Rückfrage. Ohne
Bestätigung passiert nichts (Exit 4); läuft der Befehl ohne Terminal und
ohne `--yes`, gibt er einen Hinweis auf `--yes` aus und endet mit Exit 4.
`clear` löscht **alle** Zeilen und Sitzungen des Projekts.
