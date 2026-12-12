---
type: meta
status: aktuell
hub: true
---

# Doku-Index

Einstieg in die Projekt-Doku von **debugMonitor**. Die Doku ist ein
Obsidian-Vault, nach **Dokument-Typen** in Ordner geteilt. Jeder Ordner hat
eine Hub-Note, die ihren Bestand per Base auflistet — Index-Tabellen werden
nicht von Hand gepflegt.

Die Spielregeln stehen in [[doc-guide]]. Wer daran arbeitet, liest sie zuerst.

## Die Ordner

| Hub | Frage | Zeitform | Datum im Text? |
|---|---|---|---|
| [[arch]] | WIE ist es gebaut? (Module, Datenflüsse, Mechanik) | Präsens | nein |
| [[spec]] | WAS gilt verbindlich? (Scope, Verträge, Formate) | Präsens | nein |
| [[decisions]] | WARUM so und nicht anders? (append-only Log) | Vergangenheit | ja, Kern des Formats |
| [[research]] | Was wurde gemessen/gelernt? (9.x-Befunde) | Vergangenheit | ja |
| [[plan]] | Was kommt? (nur aktive Vorhaben) | Futur | Abschluss-Beleg am erledigten Task |
| [[howto]] | Wie führe ich X aus? | Imperativ | nein |
| [[archiv]] | Eingefroren: erledigte Pläne, Reviews | — | bleibt wie eingefroren |

**Historie steht in git**, nicht in der Doku. Es gibt bewusst keinen
Changelog — `git log` beantwortet „was hat sich wann geändert" vollständiger,
als eine handgepflegte Liste es je könnte.

## Schnellorientierung

- Neu im Projekt? → [[arch]] (System), dann [[spec]] (Scope)
- „Warum ist das so?" → [[decisions]], bei empirischen Fragen [[research]]
- „Woran wird gearbeitet?" → [[plan]]
- Etwas fällt dir auf (Bug, Idee, Schönheitsfehler)? → [[todo]]
- Fremdes Projekt will andocken (REST-API, CLI, Stream)? → [[howto_api]]
- Wiederkehrender Ablauf? → [[howto]]
- „Wie pflege ich die Doku?" → [[doc-guide]]

## Subsysteme quer durch die Typen

Jede Note trägt ein `topic` im Frontmatter. Das verbindet die Typ-Ordner:
Wer alles zu einem Subsystem sucht, findet Architektur, Spec, Befunde und
Pläne über dieselbe Eigenschaft statt über sieben Ordner. Die Übersicht
liegt in [[topics]].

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

Ein neues Topic wird erst hier und in [[topics]] eingetragen, dann vergeben.
