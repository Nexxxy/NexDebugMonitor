---
type: plan
topic: verbindung
status: aktiv
---

# Plan: Boards an jedem Port finden (Port-Wächter)

Was kommt. Futur, mit Ziel-Status je Task. Am erledigten Task steht ein
**Abschluss-Beleg** (Datum, Commit oder Verweis) — keine Testzahlen, ob die
Suite grün ist, sagt der Testlauf.

Ist alles erledigt: `status: abgeschlossen`, dann nach `archive/plans/`
verschieben und auf `eingefroren` setzen (s. [[doc-guide#7. Archivierung]]).

## Ziel

Dasselbe Board erscheint je nach USB-Buchse als `COM3`, `COM4`, `COM5` …
Heute öffnet der Daemon nur Ports, die ein Projekt einträgt; steckt das Board
woanders, sieht er es nicht. Künftig **überwacht der Daemon alle COM-Ports
bekannter Board-Chips** und öffnet jeden, der auftaucht — egal an welcher
Nummer. Welches Projekt die Zeilen bekommt, entscheidet wie bisher das Board
(Boot-Marker, eingetragene MAC, Auswahl; [[spec_rest_geraete#Zuordnung]]).
Wo ein Board gerade hängt, ist reiner Laufzeit-Zustand.

Entscheidungen des Nutzers (2026-12-19):

1. **Nur bekannte Board-Chips** werden automatisch geöffnet (feste Liste von
   USB-VIDs, s. [[#Konzept]]); Bluetooth-, virtuelle und sonstige Ports bleiben zu.
2. **Der Port am Projekt bleibt als optionale Festlegung**: Ohne Port findet das
   Projekt sein Board automatisch, mit Port verhält es sich wie heute (der Port
   wird immer gehalten, auch wenn er fehlt oder kein bekannter Chip ist).
3. **Kein automatisches Identifizieren** (`esptool read-mac`) beim Einstecken —
   Zuordnung wie heute über Boot-Marker, bekannte Zuordnung oder Autodetect-Knopf.

Randbedingungen:

- Bestehende Aufrufer (`init --port`, Flash-Hook, `release`/`acquire` per
  Port, `project set --port/--no-port`) funktionieren weiter.
- Die Datenbank ändert sich nicht (der Projekt-Port ist schon nullable);
  vorhandene Festlegungen bleiben, bis der Nutzer sie entfernt.
- Vertragsänderungen zuerst in `docs/spec/`.
- Abwärtskompatible Erweiterung → **Patch-Bump, Release 0.6.3** (über
  `release-agent`, nach A1–A6).

## Konzept

### Port-Wächter

- Ein Thread im `ProjectManager` (`dbgmon-portwatch`) liest alle
  `WATCH_INTERVAL_S` (1 s) die Port-Liste des Systems **mit USB-Daten**
  (`serial.tools.list_ports.comports()`: `device`, `vid`, `pid`) über einen
  austauschbaren `PortScanner` (Tests: Fake).
- **Automatische Ports** sind die Ports, deren USB-VID in `BOARD_VIDS` steht:
  `0x10C4` (Silicon Labs CP210x), `0x1A86` (WCH CH340/CH9102), `0x0403`
  (FTDI), `0x303A` (Espressif, natives USB), `0x2341` und `0x2A03` (Arduino),
  `0x067B` (Prolific PL2303). Weitere Chips kommen per Code dazu; wer einen
  anderen Chip nutzt, legt den Port am Projekt fest.
- **Abschalten und Ausnahmen** (Umgebungsvariablen, auch für `run.sh`/`run.bat`):
  `DBGMON_AUTO_PORTS=off` schaltet den Wächter ab (nur festgelegte Ports wie
  bisher). `DBGMON_IGNORE_PORTS` ist eine Komma-Liste aus Portnamen (`COM7`)
  und `VID:PID` (`1A86:7523`), die nie automatisch geöffnet werden — z. B. ein
  Board, das gerade ein anderes Programm (Arduino IDE) benutzt. Festgelegte Ports
  sind davon nicht betroffen.
- Ohne übergebenen Scanner läuft **kein** Wächter (Standard im Konstruktor):
  Tests und eingebettete Nutzung greifen so nie auf echte Ports zu. Nur
  `dbgmon serve` übergibt den System-Scanner (außer bei `DBGMON_AUTO_PORTS=off`).

### Verbindungen

- Die Verbindungstabelle ist die Vereinigung aus **festgelegten Ports** (wie
  heute) und den **vorhandenen automatischen Ports**. Ein Port hat weiter genau
  eine `Connection`; ist er zugleich festgelegt und automatisch, ist es dieselbe.
- **Auftauchen:** Ein neuer automatischer Port bekommt sofort eine Verbindung
  (RAM-Puffer, Boot-Marker, Routing wie heute).
- **Verschwinden:** Eine Verbindung, deren Port **kein** Projekt festlegt, wird
  geschlossen, sobald ihr Port in der Liste fehlt — aber nur in `connected`
  oder `connecting`, nie in `released`, `flashing` oder `identifying` (dort
  gehört der Port gerade einem Werkzeug; natives USB meldet sich dabei neu an).
  Vorher gilt die Verschwinden-Semantik von heute **genau einmal**
  ([[arch_verbindung_geraete#Identität]]: Identität und Zuordnung weg,
  `system`-Zeile „… unplugged“ im zugeordneten Projekt, Puffer geschrieben).
  Festgelegte Ports bleiben wie heute offen und versuchen es in `connecting`.
- **Pause beim Flashen:** Solange irgendeine Verbindung `released`, `flashing`
  oder `identifying` ist, öffnet der Wächter **keine neuen** Ports. Ein Board
  im Download-Modus (natives USB) kann als neuer COM-Port erscheinen, und
  `esptool` braucht ihn frei. Danach holt der Wächter nach, was noch da ist.
- **Baudrate** einer automatischen Verbindung ohne Zuordnung und ohne
  festlegendes Projekt: `DEFAULT_BAUD` (115200); sonst die Baudrate-Regel von
  heute ([[spec_rest_geraete#Baudrate]]).
- Das Öffnen setzt DTR/RTS weiter nicht: Ein automatisch geöffneter Port setzt
  das Board nicht zurück.

### Projekt ohne festen Port

- **Wirksamer Port** eines Projekts: der festgelegte Port, sonst der Port der
  Verbindung, die dem Projekt zugeordnet ist (bei mehreren: die zuletzt
  zugeordnete), sonst keiner.
- `Project.port` ist künftig der **wirksame** Port; neues Feld `port_pinned`
  (`true`, wenn der Port festgelegt ist). `POST`/`PATCH` mit `port` legen fest
  wie heute, `"port": null` entfernt die Festlegung.
- Zustand, `board`, `send`, `reset`, `release`/`acquire` per Projekt,
  `POST /api/flash` per Projekt, `identify`/`assign` ohne `--port` in der CLI
  wirken auf die Verbindung des wirksamen Ports.
- Ohne wirksamen Port bleibt der Zustand `no_port` (Bedeutung neu: „kein fester
  Port und gerade kein Board dieses Projekts verbunden“); `board` ist `null`,
  Fehler wie heute (`no_port_configured`, `port_not_connected`).
- `standby` zählt nur Projekte, die den Port **festlegen** (wie heute
  `projects_on_port`); ein Projekt ohne festen Port ist nie `standby`.
- Wechselt der wirksame Port (Board zugeordnet, ausgesteckt, umgehängt), bekommt
  das Projekt ein `status`-Ereignis.

### Freigabe per Port

- `release`/`acquire` mit `port` wirken auf **jede** Verbindung des Ports, auch
  eine automatische. `released: false` gibt es nur noch, wenn der Port gar keine
  Verbindung hat.
- `project` in der Antwort: das zugeordnete Projekt, sonst das älteste
  festlegende, sonst das System-Projekt `Unknown` (dorthin gehen die Zeilen der
  Verbindung ohnehin).

### Sichtbarkeit

- `Connection` bekommt `pinned` (`true`, wenn ein Projekt den Port festlegt);
  `GET /api/ports` bekommt `auto` (`true`, wenn der Wächter den Port öffnen
  würde: bekannter Chip, nicht ignoriert).
- CLI: `status`/`projects` zeigen den wirksamen Port, ohne Festlegung mit
  „(auto)“; `ports` markiert automatische Ports; Hilfetexte zu `--port`/`--no-port`
  sagen „fester Port (optional)“.
- Web-UI: Projekt-Dialog „Port (optional, sonst automatisch)“, die Checkbox
  entfernt die Festlegung; die Kopfzeile zeigt den wirksamen Port, ohne
  Festlegung mit „auto“.

## Tasks

| ID | Task | Status | Beleg |
|---|---|---|---|
| A1 | **Spec** nachziehen: [[spec]] (Scope), [[spec_rest]] (`Project.port`/`port_pinned`, Port-Zustände inkl. `no_port`, `GET /api/ports` `auto`), [[spec_rest_geraete]] (Eine Verbindung je Port, Baudrate, `Connection.pinned`), [[spec_rest_port]] (`release`/`acquire` per Port, `project` der Antwort), [[spec_rest_projekte]] (Port festlegen/entfernen), [[spec_cli]]-Teile (`--port`, `--no-port`, Anzeige). Abnahme: Konzept oben vollständig im Vertrag | erledigt | 2026-12-19, uncommittet |
| A2 | **Port-Wächter**: `PortScanner` + `system_port_infos()` (`link.py` oder neues Modul), `BOARD_VIDS`, Ignorier-Liste, Thread im `ProjectManager` (Start/Stop mit dem Manager), Auftauchen/Verschwinden/Pause wie oben; `_sync_connections` über die Vereinigung. Abnahme: Tests mit Fake-Scanner für Auftauchen, Verschwinden (genau eine „unplugged“-Zeile), Pause bei `released`/`flashing`/`identifying`, Ignorier-Liste, unbekannter VID, festgelegter Port bleibt bei Verschwinden | erledigt | 2026-12-19, uncommittet |
| A3 | **Wirksamer Port**: `Monitor`/`ProjectManager` — `port`/`port_pinned`, Zustand, `board`, `send`/`reset`, `release`/`acquire`/`flash` per Projekt, `status`-Ereignis bei Wechsel; `release`/`acquire` per Port auf automatische Verbindungen. Abnahme: Tests für Projekt ohne festen Port (Board per Boot-Marker zugeordnet → `connected` mit Port; ausgesteckt → `no_port`), Freigabe einer automatischen Verbindung per Port | erledigt | 2026-12-19, uncommittet |
| A4 | **Server/CLI**: `serve` übergibt den System-Scanner (`DBGMON_AUTO_PORTS`, `DBGMON_IGNORE_PORTS`), `GET /api/ports` `auto`, `Connection.pinned`, CLI-Anzeige und Hilfetexte; `run.sh`/`run.ps1` reichen die Variablen durch (Umgebung genügt). Abnahme: Tests für API-Felder und CLI-Ausgabe | erledigt | 2026-12-19, uncommittet |
| A5 | **Web-UI**: Projekt-Dialog und Kopfzeile wie oben. Abnahme: Test in `test_web.py` (wie bestehende UI-Tests) | erledigt | 2026-12-19, uncommittet |
| A6 | **Doku** (`doc-sync`): arch ([[arch_verbindung]], [[arch_verbindung_geraete]], [[arch_api_projekte]], [[arch_ui]]), howto ([[howto_betrieb]] Umgebungsvariablen, [[howto_betrieb_projekte]] „Port entfernen und teilen“, [[howto_esp32_einrichtung]]), Entscheidungs-Log | erledigt | 2026-12-19, uncommittet |
| A7 | **Hardwaretest** durch den Nutzer: Board an zwei verschiedenen USB-Buchsen einstecken, Projekt ohne festen Port bekommt die Zeilen; Daemon-Flash und Flash-Hook laufen weiter | offen | |

## Offene Entscheidungen

- Vorhandene Festlegungen (z. B. `COM3` in der Datenbank des Nutzers) bleiben
  bestehen; ob sie entfernt werden (`dbgmon project set NAME --no-port`),
  entscheidet der Nutzer. `run.sh COM3` legt weiter fest — ohne Port-Argument
  starten, wenn das Board automatisch gefunden werden soll.
