---
type: meta
status: aktuell
hub: true
---

# Dokumentationsleitfaden

Die verbindlichen Spielregeln für diesen Vault. Einstieg: [[index]].

## 1. Typen — was gehört wohin

| Typ | Frage | Zeitform | Ordner |
|---|---|---|---|
| `arch` | Wie ist es gebaut? (Module, Datenfluss) | Präsens, datumsfrei | `arch/` |
| `spec` | Was gilt verbindlich? (Verträge, Formate, Scope) | Präsens, datumsfrei | `spec/` |
| `decision` | Warum so und nicht anders? | Vergangenheit, chronologisch | `decisions/` |
| `research` | Was haben wir gemessen/gelernt? | Vergangenheit, mit Datum | `research/` |
| `plan` | Was kommt? | Futur, Ziel-Status je Task | `plan/` |
| `howto` | Wie führe ich X aus? | Imperativ | `howto/` |
| `review` | Abgeschlossene Reviews | eingefroren | `archive/reviews/` |
| `meta` | Doku über die Doku | — | Wurzel |

### Die Ist-Stand-Regel (arch und spec)

**`arch` und `spec` beschreiben ausschließlich, wie es JETZT ist.** Kein
Altstand, kein Zeitpunkt, an dem etwas beschlossen wurde. Konkret verboten:

- Datumsangaben jeder Art („seit 2026-07-16", „Stand 2026-07-29")
- Entstehungsgeschichte („ursprünglich fünf Werte, inzwischen vier",
  „vorher hartkodiert", „bisher synchron", „seither entkoppelt")
- Phasen- und Runden-Nummern als Zeitmarker („Phase 4b", „NEU")

**Erlaubt ist genau eine Ausnahme: die Referenz.** Wo man nachlesen kann,
warum etwas so ist, darf verlinkt werden — `[[decisions]]`, ein Befund
`[[research_<topic>#^9-12]]`, ein eingefrorener Plan oder ein
`review-JJJJ-MM-TT`-Dateiname. Die Referenz trägt das Datum, der Fließtext
nicht.

Falsch: „Der Cache läuft seit 2026-07-17 über einen Index, vorher über
einen Voll-Scan."
Richtig: „Der Cache läuft über einen Index (s. [[decisions]])."

Wird etwas geändert, werden die betroffenen Notes **im selben
Arbeitsschritt** nachgezogen — nicht später. Veraltete Doku ist schlimmer
als keine.

`_hooks/check_links.py` prüft das: Datumsangaben in arch/spec sind ein
Fehler, Altstand-Formulierungen eine Warnung mit Fundstelle.

Der Altstand-Check ist wortbasiert und trifft auch korrekte Prosa — ein
„**bisher** angeforderte Anzahl" ist ein Laufzeitzähler, „alte Datei
**vorher** gelöscht" eine Reihenfolge, „**ursprünglicher** Wert" eine
Feldsemantik. Ob ein Wort die Doku-Historie meint oder den Ist-Zustand des
laufenden Systems, entscheidet der Mensch. Eine so geprüfte Zeile bekommt
den Marker `<!-- altstand-ok -->` und wird übersprungen; in Obsidian ist der
Kommentar unsichtbar. Den Marker sparsam setzen — er ist die Ausnahme, nicht
der bequeme Weg an der Regel vorbei.

**Historie steht in git.** Es gibt keinen Changelog. Was sich wann geändert
hat, beantwortet `git log` — die Doku beschreibt den Ist-Stand, nicht den
Weg dorthin. Das *Warum* einer Änderung ist davon unberührt und gehört nach
[[decisions]].

**Keine Testzahlen** („Suite: N passed", „+N Tests") — nirgends, auch nicht
in `plan/`. Ob die Suite grün ist, sagt der Testlauf, nicht die Doku; eine
notierte Zahl ist beim nächsten Task ohnehin falsch. Dasselbe gilt für
veränderliche Bestandszahlen (Datensätze, Dateimengen, Suite-Größen) in
`arch`/`spec` — die liefert das System selbst bzw. der Testlauf, nicht die
Doku.

## 2. Frontmatter — verbindlich für jede Note

```yaml
---
type: arch          # arch|spec|decision|research|plan|howto|review|meta
topic: system       # Subsystem, s. u. — entfällt bei Hubs
status: aktuell     # aktuell|aktiv|abgeschlossen|eingefroren
---
```

- **`type`** bestimmt den Ordner. Beide müssen zusammenpassen.
- **`topic`** ist die Querverbindung zwischen den Typ-Ordnern. Das
  Vokabular steht in [[topics]]. Ein neues Topic wird in [[index]] und
  [[topics]] eingetragen, bevor es vergeben wird, sonst entsteht ein
  Synonym-Wildwuchs.
- **`status`**: `aktuell` für Ist-Stand-Notes, `aktiv` für laufende Pläne,
  `abgeschlossen` für erledigte, `eingefroren` für alles im Archiv.
- **`hub: true`** markiert Hub-Notes. Nur die tragen kein `topic`.
- Kein `updated:`-Feld — Obsidian kennt `file.mtime`, das pflegt niemand
  von Hand.

## 3. Bases statt Handarbeit

Jede Hub-Note bindet eine `.base` ein, die ihren Ordner aus dem Frontmatter
auflistet. Daraus folgt:

- **Index-Tabellen werden nicht gepflegt.** Eine neue Note taucht auf,
  sobald ihr Frontmatter stimmt.
- **Es gibt keine Orphans.** Eine Note kann nicht aus dem Index fallen,
  weil es keinen handgepflegten Index gibt.
- **Hub-Notes bleiben kurz**: Einordnung in Prosa, ein paar
  Einstiegs-Links, dann die Base. Keine Detail-Tabellen.

Die Base ersetzt nicht das Verlinken im Fließtext. Wo eine Note inhaltlich
auf eine andere Bezug nimmt, wird verlinkt — dafür sind Backlinks da.

## 4. Namen und Links

- **Dateinamen**: `<typ>_<topic>.md`, flach im Typ-Ordner, keine weitere
  Ordnertiefe. Geschnittene Teile heißen `<typ>_<topic>_<teil>.md`.
- **Links sind Wikilinks**: `[[arch_<topic>]]`. Kein Pfad, keine `.md`.
- **Alias nur, wenn er etwas hinzufügt**: `[[arch_<topic>|das Subsystem]]`
  ja — ein Alias, der bloß den Dateinamen wiederholt, nein.
- **Abschnitte**: `[[arch_<topic>#Überschrift]]`.
- **Befunde**: über Block-ID, z. B. `[[research_<topic>#^9-12]]`. Die
  9.x-Nummerierung ist über alle research-Notes hinweg stabil und wird
  fortlaufend vergeben; Zitierform im Text bleibt „research_<topic> 9.12".
- Links auf **Code oder Dateien außerhalb des Vaults** bleiben normale
  Markdown-Links — sie sind Verweise, keine Vault-Navigation.
- Wikilinks in Inline-Code oder Codeblöcken (wie die Beispiele hier) sind
  Beispiele, keine Links — der Link-Checker überspringt sie.

## 5. Größe — wann geschnitten wird

Eine Note bleibt unter **rund 400 Zeilen**. Wächst sie darüber, wird sie
entlang ihrer Abschnitte geschnitten; die ursprüngliche Note bleibt unter
ihrem Namen als **Subsystem-Hub** bestehen und verlinkt die Teile.

Das hat einen praktischen Grund: Eine Detailänderung soll eine Note von
200 Zeilen anfassen, nicht eine von 2.000. Das gilt für Menschen wie für
Agenten.

## 6. Entscheidungen (ADR-Stil)

Jede Entscheidung bekommt eine Zeile **oben** in der Log-Tabelle von
[[decisions]] — mit Datum, Warum und Link. Status: **vorgeschlagen**,
**akzeptiert** oder **abgelöst**.

Entscheidungen werden **nie gelöscht**. Bei einer Nachfolge-Entscheidung
wird der Status auf „abgelöst" gesetzt, mit Link auf die ablösende. Auch
verworfene Optionen und „bewusst nicht gebaut" sind Entscheidungen und
stehen hier gleichberechtigt.

## 7. Archivierung

Ist ein Plan fertig:

1. `status: abgeschlossen` setzen (mitsamt Abschluss-Beleg am Task),
2. Datei nach `archive/plans/` verschieben, `status: eingefroren`.

Mehr nicht — die Base nimmt ihn automatisch aus dem aktiven Hub. Reviews
gehen nach `archive/reviews/`.

**Archiv-Notes werden inhaltlich nicht fortgeschrieben, sind aber
editierbar.** Der Inhalt bleibt der Stand zum Zeitpunkt des Einfrierens —
er wird nicht aktualisiert, umformuliert oder ergänzt. Kaputte Links dürfen
und sollen dort trotzdem repariert werden: Eine Note, die man nicht anfassen
darf, kann man auch nicht in Ordnung halten, und der Link-Checker prüft das
Archiv mit.

## 8. Werkzeuge

Alle laufen aus dem Vault-Wurzelverzeichnis (`docs/`), nur mit der
Python-Standardbibliothek:

- **`_hooks/check_links.py`** — prüft jeden Wikilink gegen existierende
  Notes, Überschriften und Block-IDs; prüft Frontmatter gegen das Vokabular
  aus Abschnitt 2 und meldet zu große Notes (`archive/` ausgenommen, dort
  wird nichts mehr fortgeschrieben). **Testzahlen** („N Tests", „Tests: N",
  „+N Tests", „N passed") sind in jeder Note außer `archive/` ein Fehler —
  diese Prüfung kennt keinen Ausnahme-Marker. **Satzreste** in arch/spec —
  eine Zeile, die mit einem Komma oder mit `und**` beginnt — meldet er als
  Hinweis, dort ist beim Entfernen einer Datumsangabe etwas stehengeblieben.
  Exit 2 bei Fehlern. Läuft als SubagentStop-Hook nach jedem doc-sync-Lauf.
  **Er soll schweigen, wenn alles in Ordnung ist** — ein Werkzeug, das immer
  etwas meldet, wird zu Hintergrundrauschen und verdeckt den Tag, an dem es
  zu Recht anschlägt.
- **`_hooks/befunde.py`** — vergibt Block-IDs an die 9.x-Befunde und
  erzeugt den Index in [[research]]. Nach jedem neuen Befund laufen lassen;
  `--check` prüft nur.
- **`_hooks/split.py`** — schneidet zu große Notes entlang ihrer
  Überschriften (s. Abschnitt 5). Die Gruppierung wird im Skript
  deklariert, damit ein Schnitt nachvollziehbar und wiederholbar ist.
- **`_templates/`** — Vorlagen je Typ für den Templates-Core-Plugin.

## 9. Pflege durch den doc-sync-Agenten

Der `doc-sync`-Agent zieht die Doku nach Code-Änderungen nach. Er hält sich
an diesen Leitfaden, ändert nur die von der Änderung betroffenen Stellen und
formuliert korrekte Abschnitte nicht um. Er legt keine Ordner an und
schreibt unter `archive/` nichts inhaltlich fort (kaputte Links reparieren
ist erlaubt, s. Abschnitt 7).
