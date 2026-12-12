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
| [[plan_mvp]] — serieller Monitor mit REST-API, CLI `dbgmon` und Web-UI | M1–M7 erledigt (Entwurf umgesetzt), M8 (HowTos) in Arbeit, M9/M10 offen |
| [[plan_geraete]] — Boards per MAC erkennen (`esptool`), Geräte je Projekt, Flash-Schutz, Port-Übernahme entfällt | G1a erledigt (`0.3.0`), Rest geplant; offene Entscheidungen O1–O5 |

## Backlog / zurückgestellt

Ideen und bewusst offene Folge-Tasks, noch nicht eingeplant:

- **LAN/Telnet-Verbindung** — Gegenstück in der Lib (ein `LogOutInterface`
  für TCP) fehlt noch; Port-Freigabe entfällt dort.
- **MCP-Wrapper** als dünne Schicht auf die REST-API, falls ein Modell
  ihn direkt nutzen soll.
- **Lib-Fehler beheben** — u. a. fortgesetzte Zeilen nach Unterbrechung
  durch einen anderen Kanal.
