---
type: arch
topic: protokoll
status: aktuell
---

# Parser und Sitzungsbildung

Ist-Stand: wie `parser.py` den Byte-Strom des Boards zerlegt und wie die
Verbindung daraus Sitzungen macht. Was dabei verbindlich gilt, steht in
[[spec_protokoll]]; Überblick über die Module in [[arch_system]].

## Module

| Teil | Aufgabe |
|---|---|
| `LineParser` | inkrementeller Parser: `feed(bytes)`, `tick()`, `flush()`, `reset()` |
| `ParsedLine` | unveränderlicher Datensatz einer fertigen Zeile: `text`, `raw`, `level`, `device_ms`, `partial`, `session_start`, `boot_reason`, `project_id` |
| `parse_line`, `strip_ansi`, `level_from_prefix` | reine Funktionen für Lib-Präfix, ANSI-Bereinigung und Level |
| `parse_boot_marker` | reine Funktion: Text einer `info`-Lib-Zeile → `(reason, project_id)` oder `None`, wenn kein Marker |
| `levels_at_least` | Mindest-Level-Regel der Filter (`raw` liefert nur `raw`) |

Der Parser legt **keine** Sitzungen an. Er meldet in `session_start` den
Grund (`connect`, `rom_reset`, `boot_marker`, `millis_jump`), und der
Aufrufer (`Connection`) legt die Sitzung an. Die Uhr des Parsers ist
injizierbar (`clock`), das Teilzeilen-Timeout einstellbar (Standard 0,2 s).
Jede Verbindung (je Port) hat einen eigenen `LineParser`; Parser-Zustand
und Sitzungen sind je Verbindung getrennt ([[arch_verbindung_geraete]]).

## Zeilenbildung

- Der Parser hält einen Byte-Puffer. `feed()` hängt Bytes an, schneidet bei
  jedem `\n` eine Zeile ab, entfernt ein folgendes `\r` und dekodiert als
  UTF-8 mit Ersatzzeichen für ungültige Bytes.
- `_make` wertet jede abgeschnittene Zeile (auch Teilzeilen) aus und liefert
  0, 1 oder 2 `ParsedLine`. Eine leere Zeile (nach Entfernen von `\r` nichts
  übrig) liefert keine: Sie ändert keinen Parser-Zustand und bekommt keine
  `id`.
- Ein Rest ohne `\n` bleibt im Puffer; der Zeitpunkt des letzten Empfangs
  wird bei jedem `feed()` mit Rest neu gesetzt.
- `tick()` schließt den Rest als Teilzeile (`partial: true`) ab, wenn der
  letzte Empfang länger als das Timeout zurückliegt. Der Link ruft nach
  jedem Lese-Durchlauf `link_idle` auf (Lese-Timeout 50 ms); die Verbindung
  ruft `tick()` dann nur, wenn der Puffer nicht leer ist. Eine Teilzeile
  entsteht deshalb nach 200–250 ms.
- `flush()` schließt den Rest sofort als Teilzeile ab; die Verbindung ruft es,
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

Ist eine Zeile keine Lib-Zeile, sucht `_make` auf Byte-Ebene mit
`_LIB_SEQ_RE` (`ESC[(0;)?3[1247]m<millis> ] `) die erste exakte Lib-Sequenz.
Liegt sie an Position > 0, teilt `_make` die Zeile dort einmal: Der Fremdtext
davor läuft rekursiv durch `_make` (`partial=False`; leer entfällt, eine
Lib-Sequenz kommt darin nicht mehr vor), der Rest durch `_make_one` mit dem
`partial` der Originalzeile. Beide Teile durchlaufen die Boot-Erkennung unten
getrennt und in Empfangsreihenfolge. Andere Farben lösen keine Teilung aus.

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
2. **Lib-Zeile mit Level `info` und Boot-Marker-Text:** `parse_boot_marker`
   prüft das Präfix `#NEXLOG BOOT ` und zerlegt den Rest in `key=value`-Felder
   (unbekannte Felder und Teile ohne `=` zählen nicht, bei doppelten Feldern
   gilt das erste). Ohne nicht-leeres `reason` ist die Zeile kein Marker. Der
   Grund wandert in `boot_reason`; die Projekt-`id` aus `project=` (nur wenn
   `projectfile.canonical_uuid` sie als kanonische UUID liest, kleingeschrieben)
   in `project_id`. Der Parser wertet sie nicht aus — die Zuordnung entscheidet
   die `Connection` ([[arch_verbindung_geraete#Zuordnung per Boot-Marker]]). Eine Sitzung `boot_marker` beginnt, es sei denn, die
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

Die `Connection` behandelt jede fertige Zeile unter ihrer Sperre
(`_handle_parsed`) und schickt sie ans Routing-Ziel
([[arch_verbindung_geraete#Routing]]). Trägt sie eine `project_id`, wechselt
zuerst die Zuordnung (`_firmware_assignment`), damit Sitzung und Zeile schon im
neuen Projekt stehen. Dann:

1. Hat die Zeile einen `session_start`, legt sie die Sitzung im Ziel-Projekt an
   (`Monitor.start_session` → `Store.start_session`), schreibt die
   `system`-Zeile `Session <nr> started (<grund>[, reason=<boot_reason>])` und
   meldet den neuen Status.
2. Hat sie nur ein `boot_reason`, ergänzt sie den Grund an der Sitzung der
   Verbindung (`Store.set_boot_reason`).
3. Sie speichert die Zeile als `device`-Zeile in dieser Sitzung.

Die Sitzung `connect` legt die Verbindung an, wenn der Link den Port geöffnet
hat (`link_opened`): zuerst `parser.reset()`, dann die Sitzung. Nur beim
Wiederöffnen nach einem Flash über den Daemon (`new_session=False`) entfällt
die Sitzung; die laufende bleibt, die nächste beginnt über die Boot-Erkennung
([[arch_verbindung#Flashen durch den Daemon]]). Die
Sitzungsnummer zählt je Projekt ab 1; der Store hält sie je Projekt. Weitere
Sitzungsgründe sind `assign` (die Verbindung wurde zugeordnet bzw. verlor ihre
Zuordnung) und `clear` ([[arch_history#Sitzungen je Verbindung]]).

### Clear

`ProjectManager.clear` läuft komplett unter den Sperren aller Verbindungen,
damit keine Zeile und kein Sitzungswechsel dazwischenkommt:

1. `Store.clear_project` löscht Zeilen und Sitzungen des Projekts.
2. Das Ereignis `cleared` geht an die Listener — **vor** allen Zeilen der
   neuen Sitzung.
3. Jede Verbindung vergisst ihre Sitzung im Projekt (`Connection.after_clear`);
   ist das Projekt ihr Routing-Ziel, verwirft `parser.reset(REASON_CLEAR)` eine
   angefangene Zeile.
4. Ist der Port einer solchen Verbindung offen, beginnt sofort eine Sitzung
   mit Grund `clear` und der `system`-Zeile „History cleared“. Sonst meldet der
   Manager nur den Status (`session` leer); die erste Sitzung beginnt mit dem
   nächsten Verbindungsaufbau (`connect`).

## Grenzen

- Fortgesetzte Lib-Zeilen werden nicht zusammengesetzt; jedes Stück ist eine
  eigene Zeile.
- Der Parser kennt keine anderen Levelquellen als die Lib-Farben.
