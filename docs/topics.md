---
type: meta
status: aktuell
hub: true
---

# Subsysteme

Die Typ-Ordner schneiden die Doku nach **Dokumentart**. Diese Seite schneidet
sie quer dazu nach **Subsystem** — über die Eigenschaft `topic` im
Frontmatter jeder Note.

Nützlich, wenn die Frage nicht „wo steht die Architektur" lautet, sondern
„was wissen wir über Subsystem X" — Architektur, Vertrag, Befunde und Pläne
dazu liegen in vier verschiedenen Ordnern, tragen aber dasselbe `topic`.

| Topic | Was dahinter steckt |
|---|---|
| `system` | Schichtenübergreifend (Verzeichnisbaum, Import-Regeln, Gesamtarchitektur) |
| `betrieb` | Betriebsabläufe (Start, Release, Wartung) |
| `protokoll` | Zeilenformat, Parser, Level-Erkennung, Sitzungen/Boot-Erkennung |
| `verbindung` | Serielle Verbindung, Wiederverbinden, Port-Freigabe |
| `history` | Speicherung (SQLite) und Abfragen |
| `api` | REST-API und CLI `dbgmon` |
| `ui` | Web-UI im Browser |
| `lib` | Firmware-Lib NexLogMonitor: Referenz-Kopie, Kern, Abgleich mit den Projekt-Kopien |

Ein neues Topic wird hier und in [[index]] eingetragen, bevor es vergeben
wird — sonst entstehen Synonyme (`frontend` neben `ui`), und die
Querverbindung zerfällt.

## Alles nach Subsystem

![[topics.base]]
