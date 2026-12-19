---
type: spec
status: aktuell
hub: true
---

# Spec: Produkt-Scope und verbindliche Verträge

Was verbindlich gilt: Produkt-Scope, Grundannahmen und die
Schnittstellen-/Format-Verträge des Systems. Specs beschreiben das WAS im
Präsens und datumsfrei — das WIE steht in [[arch]], das WARUM in
[[decisions]]. Pflege-Regeln: [[doc-guide]].

## Bestand

![[spec.base]]

## Produkt-Scope (verbindlich)

debugMonitor ist die **PC-Gegenseite zum Debuggen von Arduino- und
ESP32-Programmen**. Ein Hintergrunddienst (Daemon) hält als einziger
Prozess die Verbindungen zu den Boards, zerlegt jede eingehende Zeile,
speichert sie dauerhaft und stellt sie zwei Abnehmern bereit. Die Verbindungen
sind in **Projekten** organisiert (je Projekt optional ein fester COM-Port und
eine Liste von Geräten, eigene History); mehrere Projekte laufen
gleichzeitig:

- **Menschen** über eine Web-UI im Browser (Live-Ansicht, Filter, Suche,
  Senden, Port-Steuerung, Projektwechsel, Verlauf löschen).
- **Skripten und KI-Modellen** über eine REST-API auf localhost und die
  Kommandozeile `dbgmon`, die diese API nutzt. Ein Modell, das die
  Firmware entwickelt, liest darüber die letzten Meldungen mit, durchsucht
  die History, wartet auf bestimmte Ausgaben und gibt den Port zum Flashen
  frei.

Zum Scope gehören:

- Serielle Verbindungen (COM-Ports) zu **mehreren Boards gleichzeitig**: je
  **Port** genau eine Verbindung, ihre Zeilen landen im zugeordneten
  Projekt (eigene Zeilen und Sitzungen je Projekt), alle Projekte in einer
  Datenbank.
- Boards an **jedem Port** finden: Der Daemon überwacht die COM-Ports
  bekannter USB-Seriell-Chips und öffnet jeden, der auftaucht — gleich, unter
  welcher Nummer das Board gerade erscheint. Welchem Projekt die Zeilen
  gehören, entscheidet das Board (Boot-Marker, eingetragene MAC, Auswahl); ein
  fester Port am Projekt ist optional
  ([[spec_rest_geraete#Eine Verbindung je Port]]).
- Boards per MAC (`esptool`) bzw. per Projekt-`id` im Boot-Marker der
  Firmware erkennen, Geräte je Projekt führen (ein Board darf für mehrere
  Projekte eingetragen sein) und das falsche Board nicht flashen
  (Flash-Schutz); Zeilen unbekannter Boards sammelt das System-Projekt
  `Unknown` ([[spec_rest_geraete]]).
- Löschen des Verlaufs je Projekt (Clear) sowie Anlegen, Umbenennen und
  Löschen von Projekten.
- Dasselbe Firmware-Projekt auf **mehreren Rechnern** (je eigener Daemon,
  eigene History): Die Projekt-`id` lässt sich beim Anlegen vorgeben und
  nachträglich ändern; die Projekt-Datei `.dbgmon.json` im Firmware-Repo trägt
  sie auf alle Rechner ([[spec_cli#Projekt-Datei]]).
- Jede Ausgabe des Boards — Zeilen der Lib NexLogMonitor ebenso wie
  einfaches `Serial.print` und Ausgaben des ROM-Bootloaders.
- Level-Erkennung für Zeilen der NexLogMonitor-Lib, Filter nach Level.
- Freigeben des COM-Ports auf Anfrage (Flashen) und selbsttätiges
  Wiederverbinden.
- Dauerhafte History über Sitzungen und Neustarts des Boards hinweg.

Ausdrücklich **nicht** im Scope:

- LAN/Telnet-Verbindungen (Backlog in [[plan]]); mehrere Projekte und
  COM-Ports gleichzeitig sind dagegen Scope.
- Mehrere feste Ports je Projekt; Merken, an welchem Port ein Board zuletzt
  steckte.
- Ein neu eingestecktes Board von selbst identifizieren (`esptool`) — das
  setzt das Board zurück; der Daemon identifiziert nur auf Anfrage
  (Autodetect, Freigabe und Flash mit Projekt).
- Flashen anderer Boards als ESP-Chips und mit eigenen Werkzeugen —
  debugMonitor gibt dafür nur den Port frei, der Flash-Befehl kommt vom
  Aufrufer ([[spec_rest_port]]). ESP-Boards flasht der Daemon auf Wunsch
  selbst ([[spec_rest_flash]]).
- Zugriff von anderen Rechnern: API und UI lauschen nur auf `127.0.0.1` und
  beantworten nur Anfragen, deren `Host` (und `Origin`) lokal ist
  ([[spec_rest#Allgemeines]]).
- Abgleich der Histories zwischen Rechnern: Jeder Daemon führt seine eigene
  History; gemeinsam ist nur die Projekt-`id`.

Die Verträge im Einzelnen (Einstieg für fremde Projekte, die andocken wollen,
ist [[howto_api]]):

- [[spec_protokoll]] — Zeilenformat, Level-Erkennung, Sitzungen
- [[spec_rest]] — **vollständige REST-API-Referenz** (Hub mit Allgemeinem,
  Datenobjekten, Fehlercodes; die Endpunkte stehen in [[spec_rest_projekte]],
  [[spec_rest_geraete]], [[spec_rest_zeilen]], [[spec_rest_port]],
  [[spec_rest_flash]] und [[spec_rest_stream]])
- [[spec_cli]] — Kommandozeile `dbgmon` und ihre Exit-Codes (Hub mit
  Projektauswahl, Textformat, Befehlstabelle; das Verhalten der Befehle steht
  in [[spec_cli_daemon]], [[spec_cli_projekte]] und [[spec_cli_geraete]])
- [[spec_lib]] — Firmware-Lib NexLogMonitor: Referenz-Kopie, Kern und
  Abgleichspflicht der Firmware-Projekte

## Grundannahmen

- Laufumgebung ist Windows; Python mit `uv` als Umgebungsverwaltung.
- Das Board sendet Text (UTF-8 oder ASCII), Zeilenende `\r\n` oder `\n`.
- Die Firmware loggt über die Lib NexLogMonitor mit den Kanälen `debug`,
  `info`, `warn`, `error`. Die Referenz-Kopie liegt in `lib/NexLogMonitor/`
  dieses Repositorys ([[spec_lib]]); die Kopie in
  `D:\projekte\arduino\ESP32_NodeMCU\libs\NexLogMonitor` ist eine
  Projekt-Kopie, Änderungen dort erfolgen nur auf ausdrückliche Anfrage.
- Ein COM-Port lässt sich nur von einem Prozess gleichzeitig öffnen;
  Flash-Werkzeuge brauchen ihn exklusiv.
