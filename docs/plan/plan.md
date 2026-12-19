---
type: plan
status: aktiv
hub: true
---

# Plan: Aktive Vorhaben

Was läuft gerade, was ist als Nächstes dran. NUR aktive Vorhaben — Erledigtes
wandert ins [[archiv]], Entscheidungen ins
[[decisions|Entscheidungs-Log]]. Der verbindliche
Produkt-Scope steht in [[spec]]; Typ-Definitionen und
Pflege-Regeln in [[doc-guide]].

Was auffällt, aber noch nicht durchdacht ist — Bugs, Ideen, Schönheitsfehler
—, landet im Sammelbecken [[todo]] und wandert von dort hierher, sobald es
konkret wird.

Format-Regeln für Plan-Files:

- **Aktive Vorhaben** stehen als Zeile in der Tabelle unten.
- **Große Vorhaben** (eigener Design-/Entscheidungsteil, mehrere Konzepte)
  bekommen ein eigenes `plan_<topic>.md` nach der Vorlage in `_templates/` —
  mit Task-IDs, je Task Ziel, betroffene Dateien und Abnahme-Kriterium.

## Bestand

![[plan.base]]

## Stand der aktiven Vorhaben

| Vorhaben | Stand |
|---|---|
| [[plan_mvp]] — serieller Monitor mit REST-API, CLI `dbgmon` und Web-UI | M1–M7 erledigt (Entwurf umgesetzt), M8 (HowTos) in Arbeit, M9 offen, M10 erledigt |
| [[plan_flash]] — Flashen über den Daemon (esptool gekapselt, Fortschritt live) | umgesetzt (Release 0.6.1); offen: Test am echten Board (F10) |
| [[plan_autoport]] — Boards an jedem COM-Port finden (Port-Wächter, Port am Projekt optional) | A1–A6 umgesetzt, Release 0.6.3 geplant; offen: Hardwaretest (A7) |

## Backlog / zurückgestellt

Ideen und bewusst offene Folge-Tasks, noch nicht eingeplant:

- **LAN/Telnet-Verbindung** — Gegenstück in der Lib (ein `LogOutInterface`
  für TCP) fehlt noch; Port-Freigabe entfällt dort.
- **MAC im Boot-Marker der Lib** (`#NEXLOG BOOT reason=… project=… mac=…`):
  Der Marker trägt inzwischen die Projekt-`id` (`project=`, [[spec_protokoll#Boot-Marker]]);
  die MAC fehlt weiter. Sie würde die Identität bei jedem Boot ohne `esptool`
  liefern, etwa nach einem Daemon-Neustart bei laufendem Board. Zurückgestellt —
  das Popup und die Projekt-`id` im Marker decken den Fall weitgehend ab, und
  eine Kern-Änderung zwingt alle Projekt-Kopien zum Abgleich ([[spec_lib]]);
  abgeschlossenes Vorhaben: [[plan_geraete]].
- **MCP-Wrapper** als dünne Schicht auf die REST-API, falls ein Modell
  ihn direkt nutzen soll.
- **Lib-Fehler beheben** — u. a. fortgesetzte Zeilen nach Unterbrechung
  durch einen anderen Kanal.
