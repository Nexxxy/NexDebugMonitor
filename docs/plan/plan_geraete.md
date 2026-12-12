---
type: plan
topic: verbindung
status: aktiv
---

# Plan: Boards per MAC erkennen — Geräte statt Port-Besitz

Was kommt. Futur, mit Ziel-Status je Task. Am erledigten Task steht ein
**Abschluss-Beleg** (Datum, Commit oder Verweis) — keine Testzahlen, ob die
Suite grün ist, sagt der Testlauf.

Ist alles erledigt: `status: abgeschlossen`, dann nach `archive/plans/`
verschieben und auf `eingefroren` setzen (s. [[doc-guide#7. Archivierung]]).

## Ziel

Der Daemon erkennt, **welches Board** an einem Port steckt, und ordnet es
dem richtigen Projekt zu. Heute „besitzt" ein Projekt einen Port; weil fast
jedes Board an COM3 hängt, muss jedes Projekt den Port per `take_over`
übernehmen, sobald umgesteckt wurde — die Übernahme ist der Normalfall statt
der Ausnahme und schützt nicht davor, das falsche Board zu flashen.

Künftig gilt:

- **Ein Projekt hat eine Liste von Geräten (MACs).** Der Port ist nur der
  Ort, an dem gerade eines steckt; mehrere Projekte dürfen denselben Port
  eintragen. `take_over` und `port_in_use` entfallen.
- **Der Daemon hält eine Verbindung je Port** (nicht je Projekt) und ordnet
  die Zeilen über die MAC dem Projekt zu, dem das Board gehört.
- **Meldet sich ein Projekt** (Handshake, `init`, `acquire`, `flash`),
  erfährt es: „auf COMx steckt dein Board" (einfach weiterarbeiten), „das
  Board von Projekt X" (Flashen wird abgelehnt) oder „unbekanntes Board".
- **Flash-Schutz:** Gehört das Board einem anderen Projekt, lehnt der Daemon
  die Port-Freigabe zum Flashen ab. `--force-flash` übernimmt das Board
  trotzdem — **nur nach Rückfrage beim Nutzer, nie als Standardweg**.

## Grundlage: Woher die MAC kommt

- Jeder ESP32 trägt ab Werk eine weltweit eindeutige Basis-MAC im eFuse.
- Der USB-Adapter hilft nicht: CH340-Boards (`VID:PID=1A86:7523`) melden
  keine Seriennummer, `LOCATION` ist die USB-Buchse, nicht das Board.
- **`esptool read_mac`** fragt die MAC direkt beim ROM-Bootloader des Chips
  ab — unabhängig von der Firmware, auch bei leerem Chip. Dazu gibt der
  Daemon den Port kurz frei; `esptool` versetzt das Board per DTR/RTS in den
  Download-Modus und startet es danach neu (Hard-Reset). `esptool` ist ein
  reines Python-Paket und wird Abhängigkeit von debugMonitor.
- **Die Identität gehört zur Verbindung**, nicht zum Boot: Ein Reset oder
  Absturz tauscht das Board nicht aus. Einmal ermittelt, gilt die MAC, bis
  der Port verschwindet (Abstecken); danach ist sie wieder unbekannt.
- Beim Flashen identifiziert der Daemon selbst: `release` mit `project`
  ermittelt die MAC, wenn sie noch unbekannt ist.
- Kein ESP (z. B. AVR) oder `esptool` scheitert: Die Identität bleibt
  unbekannt, es gibt keinen Schutz.

## Bereits entschieden (Nutzer)

- **Autodetect per `esptool`, keine Lib-Änderung.** Der Boot-Marker der Lib
  bleibt, wie er ist; eine MAC im Marker ist nicht nötig (s. Backlog).
- **Zeilen einer neuen Verbindung** bleiben kurz im RAM, bis die Identität
  feststeht, und werden dann nachträglich dem Projekt zugeordnet.
- **Board eines anderen Projekts:** Flashen wird abgelehnt; mit
  `--force-flash` (API: `force_flash: true`) übernimmt das Projekt das Board
  trotzdem. Nur nach Rückfrage beim Nutzer — das steht so in [[howto_api]],
  im `CLAUDE.md`-Baustein ([[howto_esp32]]) und in [[spec_cli]].
- **Versionierung:** Die App geht mit diesem Vorhaben auf `0.4.0`, ein
  `1.0`-Release kommt später. Es gibt keine eigene API-Version: Die
  App-Version ist die Vertragsversion, die fremde Projekte per Handshake
  sehen ([[spec_rest#Versionierung]]). Vor `1.0` meldet der Handshake den
  Sprung auf `0.4.0` als `breaking`.
- **Unbekanntes Board an einer neuen Verbindung (Popup):** Sobald auf einer
  Verbindung mit unbekannter Identität Ausgaben eintreffen, zeigt die Web-UI
  ein Popup **„Running ESP32 detected"** mit Dropdown aller Projekte und drei
  Knöpfen:
  - **Select** — die Verbindung gehört dem gewählten Projekt, die UI lädt es.
  - **Autodetect (ESP32 reset)** — `esptool read_mac` liest die MAC, das
    zugehörige Projekt wird zugeordnet und geladen; das Board startet neu.
  - **Abort** — nichts passiert, die Zeilen landen weiter in „Unknown".
  Für Skripte und Agenten gibt es dieselben Aktionen über die API (G7).
- **Projekt „Unknown“:** Ein festes System-Projekt nimmt alles auf, was
  sich keinem Projekt zuordnen lässt (keine Identität, unbekannte MAC,
  Abort). Es lässt sich weder löschen noch umbenennen.
- **O1 — Autodetect ohne Ergebnis.** Scheitert `esptool` (kein ESP, Board
  reagiert nicht), bleibt die Verbindung bei „Unknown“. Das Popup meldet das
  („no ESP32 ID“) und bietet nur noch **Select** und **Abort** an.
- **O2 — Unbekannte MAC nach Autodetect.** Das Popup fragt, zu welchem
  Projekt das Board gehört; **Select** trägt die MAC dort ein.
- **O3 — Wie ein Board in die Liste kommt.** Automatisch durch den Flash
  (das flashende Projekt bekommt ein unbekanntes Board), zusätzlich von Hand
  per `dbgmon device set` oder Popup. Ein bekanntes Board wechselt nur per
  `--force-flash` oder von Hand.
- **O4 — Wann das Popup kommt.** Einmal je Verbindung, sobald bei unbekannter
  Identität Ausgaben eintreffen; nach **Abort** erst wieder nach Umstecken.
  Ist keine Web-UI offen, landen die Zeilen in „Unknown“, bis jemand
  zuordnet.
- **O5 — Grenzen des RAM-Puffers.** Ab Verbindungsbeginn höchstens 5 s oder
  500 Zeilen; danach Zuordnung zu „Unknown“. Wird später zugeordnet, wandern
  die Zeilen dieser Verbindung aus „Unknown“ mit.

## Tasks

| ID | Task | Status | Beleg |
|---|---|---|---|
| G0 | Zu große Notes schneiden, bevor dieser Plan Doku ergänzt: `arch_api` (z. B. `### Projektverwaltung` nach `arch_api_projekte`) und `howto_esp32` (z. B. Abschnitte 1–3 Einrichtung) — beide stehen an der 400-Zeilen-Grenze | erledigt | `arch_api` geschnitten (`### Projektverwaltung` → [[arch_api_projekte]]); `howto_esp32` liegt nach dem Wegfall der Übernahme-Abschnitte unter 400 Zeilen und wurde nicht geschnitten |
| G1a | **Loopback-Test der Lib:** Kern + ESP32-Adapter mit g++ (msys2) gegen Ersatz-Header als Host-Programm bauen, Ausgabe über `loop://` in einen Monitor speisen, Level/Zeitstempel/Boot-Marker über die API prüfen; ohne Compiler wird der Test übersprungen. Dazu `dbgmon lib check`, `docs.lib` im Handshake, Test für `CORE.sha256` ([[spec_lib]]) | erledigt | Release `0.3.0` |
| G2 | **Spec zuerst:** [[spec_rest]] (Datenobjekt `Device`, `Project.devices`, Identität einer Verbindung, Zeilen-Zuordnung, Projekt „Unknown", Wegfall `take_over`/`port_in_use`/`port_released`); [[spec_rest_port]] (`release` mit `project`, `device_owned`, `force_flash`, Identifizieren vor dem Flash); [[spec_rest_projekte]]; [[spec_cli]] (`devices`, `device …`, `identify`, `flash --force-flash`, Wegfall `--take-over`) | erledigt | Spec (Commit folgt) |
| G3 | **`esptool` anbinden:** Abhängigkeit in `pyproject.toml`; Modul, das für einen Port die MAC liest (Port freigeben → `read_mac` → Port zurückholen), mit Zeitlimit und klarer Fehlermeldung (kein ESP, Port belegt, kein Download-Modus). Tests ohne Hardware über einen austauschbaren Leser. Live-Check an echter Hardware gelungen (COM3, ESP32-D0WD-V3, MAC in etwa 3 s; Port vorher per `release` freigegeben, danach zurückgeholt, Board startete normal) | erledigt | Commit folgt |
| G4 | **Store:** Tabelle `devices` (`mac` PK, `project_id`, `label`, `first_seen`, `last_seen`) mit Migration; Löschen eines Projekts gibt seine Geräte frei | erledigt | Commit folgt |
| G5 | **Verbindung je Port:** `link`/`monitor`/`projects` so umbauen, dass jeder eingetragene Port genau einmal geöffnet wird. Identität je Verbindung: `unknown` → `known(mac)` (Autodetect, Flash, Select), zurück auf `unknown` bei Verbindungsverlust. Zeilen ab Verbindungsbeginn im RAM puffern (Grenzen s. O5), dann dem Projekt zuordnen; sonst an „Unknown". System-Projekt „Unknown" anlegen (fest, nicht lösch-/umbenennbar) | erledigt | Commit folgt |
| G6 | **Flash-Schutz:** `POST /api/port/release` mit `project`: Ist die Identität unbekannt, liest der Daemon die MAC zuerst per `esptool` (das Board wird ohnehin geflasht). Gehört das Board einem anderen Projekt → 409 `device_owned` mit `held_by`; `force_flash: true` gibt frei und hängt die MAC zum anfragenden Projekt um. Unbekanntes Board → freigeben und dem flashenden Projekt zuordnen (O3). Keine Identität ermittelbar (kein ESP) → freigeben ohne Schutz. Dazu: Flash-Hook und CLI `release`/`flash` — `acquire` per Port aus der `release`-Antwort, Wiederholung ohne `project` bei 404, `--force-flash`, Exit 5, Lese-Timeout 45 s | erledigt | Commit folgt |
| G7 | **API + CLI:** `GET /api/devices`, `PUT`/`DELETE /api/devices/{mac}` (Label, Umhängen, Freigeben); Port-Status mit `device` (`mac`, Besitzer); Handshake/`init`/`acquire` melden, ob das eigene Board steckt; Aktionen des Popups für Skripte: Verbindung eines Ports einem Projekt zuordnen, Autodetect (`dbgmon identify`); CLI `dbgmon devices`, `dbgmon device set|remove`, `dbgmon flash --force-flash`; `--take-over` entfällt | erledigt | Commit folgt |
| G8 | **Web-UI:** Popup „Running ESP32 detected" (Dropdown aller Projekte; Select / Autodetect (ESP32 reset) / Abort, s. o.); Gerät/MAC je Projekt und am Port anzeigen, Besitzer, unbekanntes Board; Umhängen nur mit Bestätigung. Außerdem: den Code für `take_over`/`port_taken` aus `app.js` entfernen (Rückfrage „Take over?“, Popup „Port … taken over“, `ownTakeOvers`, `portTakenQuiet`), `lines_moved` im Strom von „Unknown“ behandeln (verschobene Zeilen aus der Anzeige nehmen) und die statischen JS-Tests in `tests/test_web.py` anpassen. Dazu: `app.js` ruft `release?project=…` und muss 409 `device_owned` behandeln (bisher nicht) — Meldung mit besitzendem Projekt, Umhängen nur nach Bestätigung (`force_flash`) | offen | |
| G9 | **Doku:** [[howto_api]], Baustein in [[howto_esp32]] (Handshake-Antwort zum Board auswerten; `--force-flash` nur nach Rückfrage beim Nutzer, nie Standard), [[howto_betrieb]] (Port-Übernahme entfällt), arch, [[decisions]] | teilweise | [[howto_api]], [[howto_esp32]] (samt Schnitt [[howto_esp32_einrichtung]]), [[howto_betrieb]], arch und [[decisions]] bis G7 nachgezogen. **Offen:** Web-UI-Teil (Popup, Gerät/MAC je Projekt, 409-Behandlung; [[arch_ui]], Web-UI-Abschnitte in [[howto_betrieb]]) mit G8; Versionsnummern in den Beispielen (`version=0.3.0`) mit G10; Einträge zu G8 in [[decisions]] |
| G10 | **Release `0.4.0`** über `release-agent` | offen | |
| G11 | Flash-Hook im ESP32-Projekt ([[plan_mvp]] M10): übergibt `project` aus `.dbgmon.json` an `release` (sonst greift der Schutz dort nicht), holt den Port per `acquire` mit dem `port` der `release`-Antwort zurück (Marker weiter an die `project`-`id`), wiederholt bei 404 `not_found` das `release` einmal nur mit dem Port (mit Hinweis) und flasht bei 409 `device_owned` nicht. Das ist ein fremdes Repo — nur auf ausdrückliche Anfrage des Nutzers anfassen | offen | |

Reihenfolge: G0 → G1a → G2 → G3/G4 parallel → G5 → G6/G7 → G8 → G9 → G10;
G11 folgt [[plan_mvp]] M10.

## Backlog

- **MAC im Boot-Marker der Lib** (`#NEXLOG BOOT reason=… mac=…`): würde die
  Identität bei jedem Boot ohne `esptool` liefern, etwa nach einem
  Daemon-Neustart bei laufendem Board. Zurückgestellt — das Popup deckt den
  Fall ab, und eine Kern-Änderung zwingt alle Projekt-Kopien zum Abgleich
  ([[spec_lib]]).
