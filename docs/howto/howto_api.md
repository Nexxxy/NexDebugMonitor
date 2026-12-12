---
type: howto
topic: api
status: aktuell
---

# Als fremdes Projekt an debugMonitor andocken

Landeseite für jedes Projekt (und dessen KI-Agent), das debugMonitor nutzen
will, ohne daran mitzuarbeiten. debugMonitor ist die PC-Gegenseite zum
Debuggen von Arduino- und ESP32-Programmen: Ein Daemon hält die serielle
Verbindung zum Board, speichert jede Zeile und stellt sie über REST-API, CLI
`dbgmon` und Web-UI bereit. Ein fremdes Projekt kann darüber Logs mitlesen,
die History durchsuchen, auf bestimmte Ausgaben warten, an das Board senden
und den COM-Port zum Flashen freigeben. Diese Seite zeigt nur den Einstieg;
die Verträge stehen in den verlinkten Notes ([[#Wo steht was]]).

> [!important] Ändert sich die Version, Spec durchsehen
> Weicht die `version` des Daemons (Handshake bzw. Header `X-Dbgmon-Version`)
> von der Version ab, die dein Projekt kennt, **musst du die Spec auf
> Änderungen durchsehen, bevor du weiterarbeitest**: [[spec_rest]] (mit
> Teil-Notes), [[spec_cli]] und [[spec_protokoll]] gegen den eigenen Code bzw.
> den `CLAUDE.md`-Baustein ([[howto_esp32]]) abgleichen. Setze danach die
> Version, die du im Handshake mitschickst, auf die neue.
>
> - Prüfe bei jedem Versionswechsel (und bei der Einrichtung) auch die
>   **eigene Kopie der Firmware-Lib**: `dbgmon lib check <eigene Lib>` — der
>   Lib-Kern muss mit der Referenz `docs.lib` byte-identisch sein, auch wenn
>   dein Projekt die Lib sonst verändert hat ([[spec_lib]]).
> - Jedes Release erhöht die Version, auch bei reinen UI-Änderungen — ein
>   Durchsehen ohne Vertragsänderung ist gewollt.
> - `breaking: true` (andere `MAJOR`, vor 1.0 auch andere `MINOR`):
>   inkompatibel — vorher nicht weiterarbeiten, eigenen Code anpassen.
>   Sonst kompatibel; trotzdem durchsehen, es kann neue Möglichkeiten geben.
> - Es gibt bewusst keinen Changelog; die Änderungen zeigt
>   `git log -- docs/spec` im debugMonitor-Repo.
> - Wer den Arbeitsstand zwischen Releases aus dem Repo nutzt, bekommt keine
>   Warnung: Dort kann sich der Vertrag ändern, ohne dass die Version steigt.

## 1. Handshake

```sh
curl.exe -s --max-time 2 "http://127.0.0.1:3333/api/handshake?version=0.4.0"
dbgmon handshake --known 0.4.0
```

- Schicke die Version mit, die dein Projekt kennt (`version=`), und halte sie
  im eigenen Projekt fest, z. B. im `CLAUDE.md`-Baustein ([[howto_esp32]]).
- `spec_changed: false` — nichts zu tun. `spec_changed: true` — lies
  `docs.entry` (diese Seite) und die Specs neu, prüfe die eigene Lib-Kopie
  (`dbgmon lib check`), passe Baustein und Code an und halte die neue Version
  fest. `breaking: true` — erst danach
  weiterarbeiten. Ohne `version` sind beide Felder `null`.
- **Gib dein Projekt mit** (`project=<id aus .dbgmon.json>`; CLI:
  `dbgmon handshake` aus dem Repo, die Projektauswahl gilt): Dann steht in
  `project` der Stand des Projekts samt Board — werte `project.board` aus,
  bevor du flashst oder sendest:
  - `own` — dein Board steckt am Port (`project.devices` nennt die
    MAC): einfach weiterarbeiten.
  - `other` — am Port steckt das Board eines anderen Projekts
    (`project.board_owner`): **nicht flashen**, dem Nutzer melden.
  - `unknown` — das Board ist noch keinem Projekt zugeordnet: dem Nutzer
    melden und mit `dbgmon identify` und `dbgmon assign` bzw.
    `dbgmon device set` zuordnen ([[#5. Board und Geräte]]).
  - `null` — das Projekt hat keinen Port. Ein unbekanntes Projekt ist ein 404
    `not_found` (dann `dbgmon init`, [[howto_esp32]]).
- Jede HTTP-Antwort des Daemons trägt `X-Dbgmon-Version`; wer mitten in der
  Sitzung prüfen will, ob der Daemon aktualisiert wurde, vergleicht den Header
  mit der festgehaltenen Version.
- Basis-URL ist `http://127.0.0.1:3333`; clientseitig lesen CLI und Skripte
  die Umgebungsvariable `DBGMON_URL`, wenn der Daemon woanders lauscht.
- Der Daemon lauscht nur auf `127.0.0.1`, es gibt keine Authentifizierung.
- Antwortet nichts, läuft er nicht: Starte ihn nach [[howto_betrieb]]
  (`run.bat` bzw. `run.sh` im Root von debugMonitor).

## 2. Zugangswege

| Weg | Wofür | Aufruf |
|---|---|---|
| REST per HTTP | Skripte, beliebige Sprachen | `curl.exe -s "http://127.0.0.1:3333/api/lines?project=<name>&limit=50"` |
| CLI `dbgmon` | Skripte und KI-Agenten in der Shell | `uv run --project D:\projekte\arduino\debugMonitor dbgmon <befehl>` |
| WebSocket-Stream | Live-Zeilen ohne Polling | `WS /api/stream?project=<name>` |

Die CLI setzt auf der REST-API auf; die Befehle stehen in [[spec_cli]].
`uv run --project …` behält das aktuelle Verzeichnis des
aufrufenden Projekts, sodass dessen `.dbgmon.json` gefunden wird.

## 3. Projektangabe

Fast jeder Aufruf braucht den Parameter `project` (Name **oder** `id` des
Projekts, Pflicht, auch bei `POST`); ein Standardprojekt gibt es nicht. Im
Firmware-Repo legt `dbgmon init` die Projekt-Datei `.dbgmon.json` an, aus der
die CLI das Projekt ohne `-p` liest — Details in [[spec_cli#Projekt-Datei]]
und die Einrichtung in [[howto_esp32]].

## 4. Flashen: Port freigeben, Board schützen

Flash-Werkzeuge brauchen den COM-Port exklusiv. Am einfachsten:
`dbgmon flash --port COMx -- <Flash-Befehl>` (gibt den Port frei und holt ihn
zurück). Bindet dein Skript den Monitor selbst ein, folgt es dem
[[spec_rest_port#Flash-Hook (Vertrag für Flash-Werkzeuge)]]:

- `POST /api/port/release?project=<id aus .dbgmon.json>` mit dem Flash-Port im
  Body. **Gib das Projekt mit:** Nur dann prüft der Daemon, ob das Board am Port
  zu deinem Projekt gehört (Flash-Schutz).
- Antwortet der Daemon mit **409 `device_owned`**, gehört das Board einem
  anderen Projekt: **nicht flashen**, dem Nutzer melden (`held_by`). Mit
  `dbgmon flash` ist das Exit 5, und der Flash-Befehl startet nicht.
- **`force_flash: true` bzw. `--force-flash` nur nach ausdrücklicher Rückfrage
  beim Nutzer, nie als Standardweg** — es hängt das Board deinem Projekt um.
- Danach per `POST /api/port/acquire` mit `{"port": "<port aus der
  release-Antwort>"}` zurückholen, auch wenn das Flashen scheitert.

Kennt der Daemon dein Projekt nicht (404), gib den Port ohne `project` frei (nur
mit Port, ohne Schutz) und weise auf `dbgmon init` hin; die Einzelheiten stehen
in [[howto_esp32]].

## 5. Board und Geräte

Der Daemon erkennt Boards an ihrer MAC und ordnet die Zeilen dem Projekt zu,
dem das Board gehört; was keinem gehört, landet im System-Projekt `Unknown`
([[spec_rest_geraete]]). Die Befehle ([[spec_cli_geraete#Geräte und Zuordnung]]):

| Befehl | Zweck |
|---|---|
| `dbgmon devices [--all]` | Geräte des Projekts (ohne Projektauswahl und mit `--all`: alle) |
| `dbgmon identify [--port COMx]` | MAC des Boards am Port lesen (`esptool`, das Board startet neu; Exit 1: nichts identifiziert) |
| `dbgmon assign [--port COMx]` | Verbindung des Ports dem Projekt zuordnen; die Zeilen aus `Unknown` wandern mit |
| `dbgmon device set MAC [--label L]` | Gerät beim Projekt eintragen bzw. Label ändern |
| `dbgmon device rm MAC` | Gerät freigeben |

REST: `GET /api/devices`, `PUT`/`DELETE /api/devices/{mac}` und
`POST /api/connections/identify|assign|dismiss` ([[spec_rest_geraete]]).

Gehört das Board einem anderen Projekt, antworten `assign`, `device set`
und das Flashen mit 409 `device_owned` (CLI: Exit 5). **`--force` bzw.
`--force-flash` (API: `force`/`force_flash`) setzt du nur nach ausdrücklicher
Rückfrage beim Nutzer, nie als Standardweg und nie, um eine Meldung
loszuwerden** — es hängt das Board deinem Projekt um.

## Wo steht was

| Frage | Note |
|---|---|
| Versionierung, Handshake | [[spec_rest]] |
| Allgemeines, Fehlerformat, Datenobjekte, Port-Zustände | [[spec_rest]] |
| Projekte anlegen, ändern, löschen | [[spec_rest_projekte]] |
| Welches Board an einem Port steckt, wem es gehört, wohin die Zeilen gehen (Projekt `Unknown`) | [[spec_rest_geraete]] |
| Zeilen lesen, suchen, warten; Sitzungen; senden | [[spec_rest_zeilen]] |
| Port freigeben, wieder holen, Flash-Hook | [[spec_rest_port]] |
| Live-Stream (WebSocket) | [[spec_rest_stream]] |
| CLI-Befehle, Exit-Codes, Projekt-Datei | [[spec_cli]] |
| Zeilenformat, Level, Sitzungen | [[spec_protokoll]] |
| Firmware-Lib: Referenz-Kopie, Kern, Abgleich der eigenen Kopie | [[spec_lib]] |
| Kompletter Firmware-Workflow samt `CLAUDE.md`-Baustein | [[howto_esp32]] |
| Daemon starten und stoppen | [[howto_betrieb]] |

## Maschinenlesbar zur Laufzeit

Der laufende Daemon liefert die FastAPI-Standardseiten aus:

- `GET /openapi.json` — OpenAPI-Beschreibung aller `/api/...`-Endpunkte
- `GET /docs` — Swagger-UI
- `GET /redoc` — ReDoc

Das ist automatisch erzeugt und **ergänzend**. Verbindlich bleibt
[[spec_rest]] mit ihren Teil-Notes.
