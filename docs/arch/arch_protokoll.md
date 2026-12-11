---
type: arch
topic: protokoll
status: aktuell
---

# Parser und Sitzungsbildung

Ist-Stand: wie `parser.py` den Byte-Strom des Boards zerlegt und wie der
Monitor daraus Sitzungen macht. Was dabei verbindlich gilt, steht in
[[spec_protokoll]]; Überblick über die Module in [[arch_system]].

## Module

| Teil | Aufgabe |
|---|---|
| `LineParser` | inkrementeller Parser: `feed(bytes)`, `tick()`, `flush()`, `reset()` |
| `ParsedLine` | unveränderlicher Datensatz einer fertigen Zeile: `text`, `raw`, `level`, `device_ms`, `partial`, `session_start`, `boot_reason` |
| `parse_line`, `strip_ansi`, `level_from_prefix` | reine Funktionen für Lib-Präfix, ANSI-Bereinigung und Level |
| `levels_at_least` | Mindest-Level-Regel der Filter (`raw` liefert nur `raw`) |

Der Parser legt **keine** Sitzungen an. Er meldet in `session_start` den
Grund (`connect`, `rom_reset`, `boot_marker`, `millis_jump`), und der
Aufrufer (`Monitor`) legt die Sitzung an. Die Uhr des Parsers ist
injizierbar (`clock`), das Teilzeilen-Timeout einstellbar (Standard 0,2 s).
Jedes Projekt hat einen eigenen `LineParser` in seinem `Monitor`; Parser-Zustand
und Sitzungen sind je Projekt getrennt.

## Zeilenbildung

- Der Parser hält einen Byte-Puffer. `feed()` hängt Bytes an, schneidet bei
  jedem `\n` eine Zeile ab, entfernt ein folgendes `\r` und dekodiert als
  UTF-8 mit Ersatzzeichen für ungültige Bytes.
- Ein Rest ohne `\n` bleibt im Puffer; der Zeitpunkt des letzten Empfangs
  wird bei jedem `feed()` mit Rest neu gesetzt.
- `tick()` schließt den Rest als Teilzeile (`partial: true`) ab, wenn der
  letzte Empfang länger als das Timeout zurückliegt. Der Link ruft nach
  jedem Lese-Durchlauf `link_idle` auf (Lese-Timeout 50 ms); der Monitor
  ruft `tick()` dann nur, wenn der Puffer nicht leer ist. Eine Teilzeile
  entsteht deshalb nach 200–250 ms.
- `flush()` schließt den Rest sofort als Teilzeile ab; der Monitor ruft es,
  wenn der Port geschlossen wird.

## Lib-Zeilen erkennen

`parse_line` prüft die dekodierte Zeile gegen ein Präfix-Muster: beliebig
viele ANSI-CSI-Sequenzen am Zeilenanfang, dann `<millis> ] `. Das Level
kommt aus der letzten SGR-Sequenz (`ESC[…m`) des Präfixes: Nur
`ESC[0;3<c>m` und `ESC[3<c>m` mit `<c>` ∈ {7, 2, 4, 1} (debug, info, warn,
error) zählen. Bei jeder anderen letzten Farbe oder ohne Farbe ist die
Zeile `raw`, `device_ms` ist leer und der Text das gesamte ANSI-bereinigte
Rohstück. `strip_ansi` entfernt CSI-Sequenzen und Zwei-Byte-Escapes; `raw`
bleibt unverändert.

## Boot-Erkennung

Der Parser führt drei Zustandsgrößen:

| Größe | Bedeutung |
|---|---|
| letzte `device_ms` | Referenz für den Zeitsprung; leer nach Sitzungsbeginn und nach `reset()` |
| Art des laufenden Sitzungsbeginns | `connect`, `rom_reset`, `boot_marker` oder `millis_jump` |
| Lib-Zeile gesehen | ob seit dem Sitzungsbeginn eine Lib-Zeile kam |

Je Zeile gilt, in dieser Reihenfolge:

1. **Zeile ohne Lib-Format:** Beginnt der ANSI-bereinigte Text nach
   Entfernen führender NUL, Leerzeichen und Tabs mit `rst:0x`, beginnt eine
   Sitzung `rom_reset`.
2. **Lib-Zeile mit Level `info` und Boot-Marker-Text:** Der Grund wandert in
   `boot_reason`. Eine Sitzung `boot_marker` beginnt, es sei denn, die
   laufende Sitzung begann mit `rom_reset` und danach kam noch keine
   Lib-Zeile — dann gehört der Marker zu demselben Boot, `session_start` bleibt leer und
   nur `boot_reason` wird ergänzt.
3. **Andere Lib-Zeile:** Liegt die letzte `device_ms` mehr als 1000 ms über
   der neuen, beginnt eine Sitzung `millis_jump`. Eine Marker-Zeile erreicht
   diesen Zweig nie, der Marker hat Vorrang.

Mit jedem Sitzungsbeginn werden Referenz und „Lib-Zeile gesehen“
zurückgesetzt; jede Lib-Zeile setzt sie neu. `reset()` (Port wurde geöffnet)
leert den Puffer und setzt die Art auf `connect`; `reset(REASON_CLEAR)`
(Verlauf gelöscht) setzt sie auf `clear` — eine Boot-Marker-Zeile direkt
nach dem Clear beginnt dann wie nach dem Öffnen eine eigene Sitzung.

## Sitzungen anlegen

Der `Monitor` behandelt jede fertige Zeile unter seiner Sperre
(`_handle_parsed`):

1. Hat die Zeile einen `session_start`, legt er die Sitzung des Projekts an
   (`Store.start_session`), schreibt die `system`-Zeile
   `Sitzung <nr> beginnt (<grund>[, reason=<boot_reason>])` und meldet den
   neuen Status.
2. Hat sie nur ein `boot_reason`, ergänzt er den Grund an der laufenden
   Sitzung (`Store.set_boot_reason`).
3. Er speichert die Zeile als `device`-Zeile.

Die Sitzung `connect` legt der Monitor an, wenn der Link den Port geöffnet
hat (`link_opened`): zuerst `parser.reset()`, dann die Sitzung. Die
Sitzungsnummer zählt je Projekt ab 1; der Store hält sie je Projekt.

### Clear

`Monitor.clear()` läuft komplett unter der Monitor-Sperre, damit keine Zeile
und kein Sitzungswechsel dazwischenkommt:

1. `Store.clear_project` löscht Zeilen und Sitzungen des Projekts.
2. `parser.reset(REASON_CLEAR)` verwirft eine angefangene Zeile.
3. Das Ereignis `cleared` geht an die Listener — **vor** allen Zeilen der
   neuen Sitzung.
4. Ist der Port offen, beginnt sofort Sitzung 1 mit Grund `clear` und der
   `system`-Zeile „Verlauf gelöscht“. Sonst meldet der Monitor nur den Status
   (`session` leer); Sitzung 1 beginnt mit dem nächsten Verbindungsaufbau
   (`connect`).

## Grenzen

- Fortgesetzte Lib-Zeilen werden nicht zusammengesetzt; jedes Stück ist eine
  eigene Zeile.
- Der Parser kennt keine anderen Levelquellen als die Lib-Farben.
