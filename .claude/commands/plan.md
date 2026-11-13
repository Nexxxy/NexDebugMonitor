---
description: "Nur planen, nichts umsetzen: Analyse + konkreter Plan in der Hauptsession; Implementierung erst nach explizitem Go"
argument-hint: "<Feature- oder Problembeschreibung>"
---

Aufgabe des Nutzers: $ARGUMENTS

Erstelle für diese Aufgabe einen echten Plan — SETZE IN DIESEM TURN NICHTS UM.

## Verbindliche Regeln für diesen Turn

- **Code nur lesen und analysieren**: Read/Grep/Glob (read-only-Subagenten wie `Explore` sind für breite Suchen erlaubt). KEINE Edits oder Writes außerhalb von `docs/`, KEIN Aufruf von `implementer`, `doc-sync`, `git-cmdr` oder `release-agent`, kein Commit, keine Test-Läufe, die etwas verändern.
- **Schreiben ist NUR in `docs/` erlaubt** — genau dafür gibt es `docs/plan/`: Den fertigen Plan dort als Note ablegen (Regeln in `docs/doc-guide.md`: Frontmatter `type: plan`/`topic`/`status`, Wikilinks, unter ~400 Zeilen; Vorlage `docs/_templates/plan.md`; Status `aktiv`, bis das Go kommt und die Umsetzung abgeschlossen ist — das Vault-Vokabular kennt nur `aktuell|aktiv|abgeschlossen|eingefroren`).
- Die Analyse machst du selbst in der Hauptsession (Rollenteilung aus CLAUDE.md).
- **Auslegungsspielräume nicht still selbst entscheiden.** Wo die Beschreibung mehrere Lesarten zulässt oder eine Design-Entscheidung das Verhalten spürbar ändert: als offene Frage aufführen (bei wenigen klaren Optionen gern per AskUserQuestion, mit Empfehlung). Nur triviale, folgenlose Details darfst du selbst festlegen — dann im Plan als „Annahme" kennzeichnen.

## Struktur des Plans

1. **Ziel** — die Aufgabe in eigenen Worten (damit Missverständnisse sofort auffallen).
2. **Ist-Zustand** — betroffene Dateien/Funktionen mit `datei:zeile`, relevante bestehende Mechanismen.
3. **Offene Fragen / Auslegungen** — jede mit Optionen und deiner Empfehlung. Dieser Abschnitt ist der wichtigste; lieber eine Frage zu viel als eine stille Festlegung.
4. **Lösungsskizze** — gewählter Ansatz, ggf. verworfene Alternativen mit einem Satz Begründung.
5. **Task-Zerlegung** — konkrete, in sich abgeschlossene Tasks für den `implementer` (betroffene Dateien + gewünschtes Verhalten), aber NICHT starten.
6. **Tests & Risiken** — was neu getestet werden muss, welche bestehenden Tests brechen dürften, Risiken/Seiteneffekte.
7. **Doku-Impact** — welche Notes in `docs/` betroffen wären (für den späteren doc-sync).

## Abschluss

Plan als Note nach `docs/plan/` schreiben, `python docs/_hooks/check_links.py` laufen lassen, dann den Turn mit einer kompakten Zusammenfassung (inkl. der offenen Fragen) beenden. Explizit KEINE Implementierung, auch nicht „schon mal vorbereitend" — der normale Workflow (implementer → Tests → doc-sync) startet erst, wenn der Nutzer ausdrücklich Go gibt (z. B. „setz um", „go", ggf. mit Antworten auf die offenen Fragen). Nach der Umsetzung zieht doc-sync die Plan-Note auf ihren Endstand (Status abgeschlossen bzw. Archiv gemäß doc-guide).
