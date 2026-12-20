---
type: arch
topic: ui
status: aktuell
---

# Web-UI

Ist-Stand: wie die Web-UI im Browser gebaut ist. Sie ist statisch (HTML, JS,
CSS ohne Build-Schritt, ohne externe Ressourcen) und wird vom Daemon unter
`/` und `/ui/…` ausgeliefert, mit `Cache-Control: no-cache` (der Browser
revalidiert per ETag, s. [[arch_api]]). Sie spricht ausschließlich die API aus
[[spec_rest]]; Überblick über die Module in [[arch_system]].

## Dateien

| Datei | Inhalt |
|---|---|
| `web/index.html` | Gerüst: Kopfzeile (Status, Projektwahl, Port-Steuerung, Geräteleiste, Filter), Leerzustand „No project“, Protokollbereich, Sendezeile, Projekt-Dialog, Popup „Running ESP32 detected“ |
| `web/app.js` | gesamte Logik in einer Funktion ohne Abhängigkeiten |
| `web/style.css` | Layout und Farben als CSS-Variablen, helles und dunkles Schema (folgt der Systemeinstellung) |

Log-Text und alle Serverdaten kommen nur über `textContent` ins DOM, nie als
HTML. Alle Texte der Oberfläche (Beschriftungen, Knöpfe, Hinweise, Abzeichen)
sind englisch; die Doku zitiert sie im englischen Wortlaut.

## Datenfluss

Die UI zeigt immer genau **ein** Projekt; alle projektbezogenen Aufrufe
tragen `?project=<id>` ([[#Projekte]]).

1. Beim Start lädt die UI `/api/status` (Version, Projekte, Verbindungen),
   wählt das Projekt und lädt dessen `/api/sessions` und `/api/lines?last=500`;
   `last_id` der Antwort wird zum Cursor.
2. Danach verbindet sie `WS /api/stream?project=<id>&after=<letzte gesehene
   id>`. Neue Zeilen und Status-Nachrichten kommen von dort.
3. Bricht der WebSocket ab, verbindet die UI mit Backoff neu (1 s,
   verdoppelt bis 10 s) und setzt mit `after=<letzte gesehene id>` fort —
   ohne Lücke und ohne Doppelte (Zeilen mit bereits gesehener `id` werden
   verworfen).
4. Ist die `last_id` der ersten Status-Nachricht nach einem Neuverbinden
   kleiner als die zuletzt gesehene `id`, hat der Daemon eine andere History;
   die UI baut die Ansicht dann komplett neu auf.
5. Projekte und Verbindungen lädt die UI alle 3 s über `GET /api/status` neu
   (Zustandspunkte, Umbenennungen, neue und gelöschte Projekte, Board-Anzeige,
   Popup, s. [[#Verbindungen und Popup]]); der Status des gewählten Projekts
   kommt zusätzlich über den Strom. Eigene Änderungen erhöhen eine
   Epochenzahl (`listEpoch`), damit eine noch laufende ältere Abfrage ihren
   Stand nicht darüberlegt.
6. Nachrichten im Strom: `lines_moved` ([[#Zeilen verschieben]]), `cleared` leert die Ansicht ([[#Clear]]),
   `project_deleted` wechselt auf ein anderes Projekt — trägt es `moved_to`,
   auf dasselbe Projekt unter der neuen `id` ([[#Projekte]]), `error` mit Code
   `not_found` (Projekt gibt es nicht mehr) ebenso; jede andere
   `error`-Nachricht erscheint als Hinweis.

Zeilen werden gebündelt (alle 40 ms) ins DOM geschrieben. Im Live-Modus
hält die UI höchstens 20000 Zeilen; ältere werden entfernt.

## Projekte

- **Auswahl:** Die Kopfzeile zeigt links ein Dropdown mit allen Projekten
  (Zustandssymbol und Name; ein Zustandspunkt zeigt den Zustand des
  gewählten, grün/gelb/grau für `connected`/`connecting`/`released`; der
  Zustand `identifying` hat das Symbol ◌, `flashing` das Symbol ↯ und einen
  cyanfarbenen Punkt, `standby` das Symbol ◎ und einen
  grauen, hohlen Punkt; ein
  Projekt im Zustand `no_port` bekommt ein helleres Grau, das Abzeichen
  lautet „no port“ und die Portanzeige „auto – no board connected“ bzw. — nur
  mit einem älteren Daemon ohne `port_pinned` — „no port configured“). Die
  Kopfzeile, der Tooltip der Projektliste und die Projektauswahl zeigen den
  **wirksamen** Port (`Project.port`); ohne feste Port-Einstellung
  (`port_pinned: false`) mit dem Zusatz „(auto)“ (`portLabel`).
  Daneben stehen Knöpfe zum Anlegen, Ändern und Löschen. Das System-Projekt
  `Unknown` steht zuerst, mit „⚙“ und dem Zusatz „(system)“ ([[#Unknown]]).
- **Welches Projekt:** Reihenfolge ist das bereits gewählte, dann der URL-Hash
  `#project=<name>` (**hat Vorrang** vor dem Speicher), dann `localStorage`
  (`project` = `id`, `projectName` = Name), sonst das erste Projekt außer
  `Unknown`. Die UI
  schreibt Hash und `localStorage` bei jeder Wahl und beim Umbenennen. Ein
  Hash auf ein unbekanntes Projekt meldet einen Hinweis und lässt die
  Auswahl stehen; ein späterer Hashwechsel wechselt das Projekt.
- **Wechsel:** Ein Projektwechsel verwirft alles Projektbezogene —
  WebSocket, Cursor, Zeilen, Sitzungsliste, Ansicht — und lädt neu. Eine
  Generationszahl verwirft Antworten, die noch zum alten Projekt gehören.
- **Dialog:** Anlegen und Ändern teilen sich einen `<dialog>` mit Name, Port
  („Port (optional, otherwise automatic)“; freie Eingabe mit Vorschlägen aus
  `/api/ports`, jeweils mit „auto“, Board (MAC) und Projekt der Verbindung),
  Baudrate und ID. Anlegen sendet `POST /api/projects` und wählt
  das neue Projekt; Ändern sendet nur die geänderten Felder per `PATCH` (ein
  leeres Port-Feld heißt „empty = unchanged“). Fehler wie `name_taken` oder
  `port_released` erscheinen im Dialog.
- **Nur der feste Port:** Das Port-Feld des Dialogs und die Port-Auswahl der
  Konfigurationsleiste zeigen ausschließlich den **festen** Port (`pinnedPort`:
  `port` nur bei `port_pinned`); ein automatisch gefundener Port ist dort nie der
  gewählte Wert, damit „Save“ und „Apply“ ihn nicht versehentlich festlegen. Ohne feste Port-Einstellung
  ist das Feld leer (Platzhalter „empty = find the board automatically“).
- **Leer-Eintrag der Port-Auswahl:** Der Eintrag mit dem Wert `''` legt nie etwas
  fest („Apply“ ändert damit den Port nicht), benennt aber den Auto-Port
  (`autoPortText`, `syncEmptyPortOption`): bei `port_pinned: false` und
  wirksamem Port „– auto: COM4 –“, ohne Port „– auto: no board connected –“;
  sonst — fester Port, System-Projekt `Unknown`, Daemon ohne `port_pinned`,
  noch kein Status — „– select port –“. Der Text folgt jedem Statuswechsel,
  auch bei ungespeicherter Auswahl, und fällt beim Projektwechsel zurück.
- **Festlegung entfernen:** Beim Ändern eines Projekts mit festem Port zeigt der
  Dialog die Checkbox „no fixed port (find the board automatically)“. Ist sie
  angehakt, sendet die UI `"port": null` (sonst wird `port` nur bei Änderung
  geschickt) und das Port-Feld zählt nicht.
- **ID:** Beim Anlegen ist das Feld „ID (optional, UUID)“ frei; die UI prüft
  die kanonische UUID-Form vor dem Senden (leer: der Daemon erzeugt eine) und
  schickt sie kleingeschrieben als `id`. Antwortet `POST` mit 200, gab es das
  Projekt mit dieser `id` schon: ein Hinweis „… already exists – unchanged“
  statt „… created“, das Projekt wird trotzdem gewählt. Beim Ändern ist das
  Feld schreibgeschützt und hat einen Knopf „Copy“ (Zwischenablage, Ausweichen auf Markieren
  und `execCommand('copy')`); die `id` lässt sich nur per CLI oder API ändern.
- **Umschlüsseln:** Bekommt das gewählte Projekt eine neue `id`
  (`project_deleted` mit `moved_to` im Strom), wechselt die UI auf die neue
  `id` desselben Projekts (`projectMoved`, `followMove`) und zeigt einen
  Hinweis. Kennt die Projektliste die neue `id` noch nicht, lädt die UI sie
  nach. Ohne offenen Strom — z. B. beim Umschlüsseln per CLI — erkennt die
  3-s-Abfrage das Verschwinden der alten `id` und folgt dem Projekt über
  `moved_to` oder, falls das fehlt, über den Namen (`movedProject`); nur ohne
  Nachfolger gilt das Projekt als gelöscht.
- **Löschen:** Nach Rückfrage `DELETE /api/projects/<id>`; danach wechselt die
  UI auf das nächste Projekt.
- **Leerzustand:** Gibt es kein Projekt außer `Unknown`, zeigt die UI statt der Zeilen den
  Hinweis „No project.“ mit dem Knopf „Create project“; alle projektbezogenen
  Bedienelemente sind gesperrt. Die 3-s-Abfrage der Projektliste ist dann auch
  die Daemon-Prüfung und wählt ein Projekt, sobald eines entsteht (auch per
  CLI).

### Clear

Der Knopf „Clear“ (Stil `danger`, in der Steuerleiste) fragt nach und sendet
`POST /api/projects/<id>/clear`. Die Ansicht leert nicht der Knopf, sondern die
WebSocket-Nachricht `cleared` — so reagieren auch andere Browser und Clear per
CLI: Die UI verwirft ausstehende und angezeigte Zeilen und die Sitzungsliste,
kehrt aus einer Sitzungsansicht zur Live-Ansicht zurück und zeigt einen
Hinweis „History cleared – new lines will appear here.“ Der Cursor bleibt, weil die Zeilen-`id`s global
weiter steigen; die Zeilen der neuen Sitzung folgen über den Strom. Ohne
offenen Strom lädt die UI das Projekt neu.

## Verbindungen und Popup

Die 3-s-Abfrage ([[#Datenfluss]]) liefert neben den Projekten die
Verbindungen. Daraus entstehen die Board-Anzeige ([[#Geräteleiste]]) und das
Popup „Running ESP32 detected“ (`<dialog>`, modal). Es öffnet sich für die
erste Verbindung mit `needs_assignment` und zeigt ihren Port; es gibt immer
nur eines, die nächste Verbindung folgt nach dem Schließen. Solange der
Projekt-Dialog offen ist, öffnet sich kein Popup — die nächste Abfrage holt es
nach. Eine Anfrage des Popups (`busy`) und `listEpoch` verhindern, dass ein
noch laufender älterer Abruf das Popup nach der Aktion für denselben Port
erneut öffnet.

- **Dropdown:** alle Projekte außer `Unknown`. Trägt ein Projekt aus
  `Connection.projects` den Port ein, ist es vorgewählt; sonst ist Select
  gesperrt, bis ein Projekt gewählt ist.
- **Select:** `POST /api/connections/assign`, danach lädt die UI das Projekt,
  dem die Verbindung gehört.
- **Autodetect (ESP32 reset):** `POST /api/connections/identify` mit einem
  Fetch-Timeout von 35 s und einem Wartehinweis (der Daemon braucht bis etwa
  20 s). Gehört die MAC einem Projekt, lädt die UI es und schließt das Popup.
  Bei einer unbekannten MAC (O2) zeigt das Popup MAC und Chip; Select trägt
  sie beim gewählten Projekt ein. Ohne Ergebnis (O1) meldet es „No ESP32 ID:
  <Meldung>“. In O1 und O2 ist der Autodetect-Knopf ausgeblendet; es bleiben
  Select und Abort.
- **Abort:** `POST /api/connections/dismiss`, die Zeilen bleiben in `Unknown`.
- **Escape** schließt das Popup nicht (`cancel` wird unterdrückt); nur die drei
  Knöpfe entscheiden.
- **Ruhendes Popup:** Fragt die Verbindung nicht mehr nach einer Zuordnung (in
  einem anderen Browser zugeordnet, abgesteckt), schließt es sich bei der
  nächsten Abfrage von selbst. Ist die Identität schon bekannt, wenn es sich
  öffnet (z. B. per CLI identifiziert), beginnt es gleich in O1 bzw. O2.

## Geräteleiste

Unter der Steuerleiste zeigt eine Leiste das Board des gewählten Projekts aus
`Project.board` und `board_owner`:

| Anzeige | Bedeutung |
|---|---|
| `own board <mac>` | die Verbindung am wirksamen Port gehört dem Projekt |
| `board of project X` | das Board am Port ist einem anderen Projekt zugeordnet; dieses Projekt steht im Zustand `standby` |
| `unknown board …` | nicht in einem Projekt (mit MAC), „no ESP32 ID“ oder „not identified“ |
| `none (no port)` | das Projekt hat keinen wirksamen Port (kein fester Port, kein Board verbunden) |

Daneben listet sie die Geräte des Projekts (`GET /api/devices?project=<id>`,
geladen bei geänderter Geräteliste) mit MAC, Label, Port und Chip. Ist ein
Gerät auch für andere Projekte eingetragen, steht dahinter „also in: …“
(`otherProjects`, aus `Device.projects`). ✎ ändert
das Label über `window.prompt` per `PUT /api/devices/{mac}` (leer löscht es),
✕ trägt das Gerät nach Rückfrage nur aus **diesem** Projekt aus
(`DELETE /api/devices/{mac}?project=<id>`); die Rückfrage nennt die übrigen
Projekte, die es behalten.

### Zustand standby

Die UI folgt allein `Project.state` (kein eigener Zustand aus `board`).
Im Zustand `standby` ist das Symbol ◎, der Punkt grau und hohl, das Abzeichen
„standby“; Senden ist gesperrt (`applyControls`; ein Klick zeigt nur einen
Hinweis), Reset wie in jedem anderen Zustand außer `connected`. Release und
Acquire bleiben bedienbar.

### Eintragen nur nach Rückfrage

Antwortet eine Aktion mit 409 `device_owned` (Select, Label ändern, Release),
fragt die UI über den Helfer `withRegisterConfirm` „Board <mac> is registered
for project(s) X — also register it for project Y?“ (Namen aus `projects` des
Fehlers, sonst `held_by`). Nur bei Ja wiederholt sie die Anfrage mit
`force: true` (`assign`, `PUT /api/devices`) bzw. `force_flash: true`
(`release`); das Gerät wird zusätzlich eingetragen, kein Projekt verliert es.
Bei Nein bleibt alles unverändert. Ohne Rückfrage geht nie ein
`force` hinaus. Eine bekannte Kombination fragt nie. `send`/`reset` haben kein
`device_owned` mehr (ein Projekt im Zustand `standby` bekommt
`port_not_connected`).

## Unknown

Das System-Projekt steht in der Liste als „⚙ Unknown (system)“, die Kopfzeile
trägt das Zusatzfeld „system“ und das Abzeichen „system“ statt des Zustands.
Statt der Geräteleiste steht dort ein Hinweis. Gesperrt sind Ändern, Löschen,
Port, Baudrate, Apply, Release, Acquire, Reset und Senden; Clear und Marker
bleiben erlaubt. Beim Start ohne Hash und ohne gemerkte Wahl zeigt die UI das
erste Projekt außer `Unknown`.

### Zeilen verschieben

Die Strom-Nachricht `lines_moved` (nur im Strom von `Unknown`) meldet, dass
Zeilen in ein Projekt gewandert sind. Die UI zeigt „N lines moved to project X“
und nimmt die Zeilen aus der Ansicht: Liegt der Bereich `first_id..last_id`
ganz in der geladenen Live-Liste und stimmt die Zahl der Treffer mit `count`
überein, entfernt sie genau diese Zeilen. Sonst (Bereich nur teilweise geladen,
anderes `count`, Archivansicht) lädt sie die Ansicht neu; mehrere Meldungen
innerhalb von 300 ms bündelt sie zu einem Neuladen.

## Ansichten

- **Live:** die laufende Liste, Auto-Scroll am Ende. Scrollt der Nutzer nach
  oben, pausiert Auto-Scroll; ein Knopf zeigt die Zahl neuer Zeilen und
  springt ans Ende.
- **Archiv:** Die Sitzungsauswahl lädt `/api/lines?session=<nr>&last=10000`
  und zeigt sie fest an. Ein Banner weist darauf hin, dass neue Zeilen dort
  nicht erscheinen, und führt mit dem Knopf „Back to live“ zurück zu live.
- Zwischen Zeilen verschiedener Sitzungen steht ein Trenner („Session <nr>“)
  mit Grund, Beginn und Port der Sitzung. Die Gründe erscheinen als
  `port opened`, `ROM reset`, `board time jumped back`, `boot marker` und
  `history cleared` und `board assigned`. Fehlt die Sitzung in der geladenen Liste, leitet die UI
  den Trenner aus der `system`-Zeile `Session <nr> started (…)` ab und
  erkennt dabei auch die deutsche Form `Sitzung <nr> beginnt (…)` aus
  bestehenden History-Datenbanken.

## Filter

Level-Filter („Level“), Quellenfilter („Source“: Board, PC, System) und Suche
(„Search“) wirken **clientseitig** auf die
geladenen Zeilen: Nicht passende Zeilen werden ausgeblendet (`hidden`),
nicht neu geladen. Die Suche ist eine JavaScript-Regex auf den Text; ein
`(?i)` am Anfang schaltet die Groß-/Kleinschreibung ab (wie in der API),
eine ungültige Regex wird gemeldet und filtert nicht.

## Darstellung

- Jede Zeile zeigt `id`, Uhrzeit, Level, `device_ms` und Text. Das Level
  färbt die Zeile; `warn` ist **Amber** (bewusst anders als das Lib-Blau,
  weil lesbarer), `error` rot, `debug` gedämpft.
- `host`-Zeilen sind blau hinterlegt und mit „PC“ markiert, `system`-Zeilen
  grau und mit „System“; Teilzeilen tragen die Marke „partial“.
- Steuerzeichen im Text (außer Tab) erscheinen als sichtbare Symbole, z. B.
  ESC als `␛`.

## Steuerung

Die Knöpfe wirken auf das gewählte Projekt und folgen dem Zustand aus dessen
Status:

| Knopf | Aktiv, wenn | Aufruf |
|---|---|---|
| Release | ein wirksamer Port da ist (nicht im Zustand `no_port`) | `POST /api/port/release?project=<id>` mit dem Timeout-Feld (1–3600 s); Lese-Timeout 45 s, weil der Daemon zuerst das Board identifizieren kann; merkt sich den `port` der Antwort |
| Acquire | Zustand `released` | `POST /api/port/acquire?project=<id>`; nach der eigenen Freigabe mit dem Body `{"port": …}` |
| Reset | Zustand `connected` (mit Rückfrage) | `POST /api/reset?project=<id>` |
| Apply | ein Projekt gewählt ist | `PATCH /api/projects/<id>` mit gewähltem (festem) Port und Baudrate (nur gesetzte Felder) |
| Clear | ein Projekt gewählt ist (mit Rückfrage) | `POST /api/projects/<id>/clear` |
| Create / Edit / Delete project (Symbolknöpfe) | anlegen immer, die anderen mit gewähltem Projekt (Löschen mit Rückfrage) | `POST`, `PATCH`, `DELETE /api/projects` |
| Stop daemon | solange der Daemon nicht beendet ist (mit Rückfrage) | `POST /api/shutdown` mit Anlass `web UI` |

Die Knöpfe für Ändern, Löschen, Port, Baudrate, Apply, Release, Acquire,
Reset und Senden sind beim System-Projekt gesperrt ([[#Unknown]]); im Zustand
`flashing` sperrt die UI Release, Acquire, Reset, Senden, Port, Baudrate und
Apply ([[#Flash-Fortschritt]]).

Die Portliste kommt von `/api/ports`, nennt zu jedem Port, ob der Daemon ihn
automatisch öffnet („auto“), Board (MAC) und
Projekt der Verbindung und lässt sich neu laden. Im Zustand
`released` zeigt die Kopfzeile einen Countdown bis zum Ende der Freigabe;
der letzte Fehler und der Verbindungszustand zum Daemon stehen daneben. Fehler
von Aktionen erscheinen als Hinweis-Einblendung.

Die Sendezeile schickt Text per `POST /api/send?project=<id>` mit gewähltem
Zeilenende („Line ending“: CRLF, LF oder none) und blättert mit ↑/↓ im Verlauf
der letzten 50 Eingaben. Der Knopf heißt „Send“. „Marker“ schreibt den Text per `POST /api/mark?project=<id>` in
die History des Projekts.

Rechts neben „Line ending“ steht die Checkbox „Obfuscate log data“. Ist sie
an, schickt `send` `obfuscate: true`
([[spec_rest_zeilen#`POST /api/send`]]): Der Verlauf zeigt nur `***`. Die
Eingabezeile bleibt lesbar (normales Textfeld, kein Passwortfeld) und wird beim
Ausschalten nicht geleert — verschleiert wird nur, was in History, DB und
Stream landet ([[decisions]]). Der gesendete Text kommt nicht in den
↑/↓-Verlauf, und ↑/↓ blättert nicht. Der
Marker-Knopf ist gesperrt (Tooltip erklärt den Grund), weil ein Marker im
Klartext geloggt würde. Der Zustand wird wie das
Zeilenende in den Einstellungen gespeichert ([[#Einstellungen im Browser]]).
Die Checkbox ist nur bei gestopptem Daemon bzw. ohne Projekt gesperrt; beim
System-Projekt `Unknown` bleibt sie bedienbar, damit der dort gesperrte
Marker nicht ohne Ausweg bleibt.

### Zustand „stopped“

Nach der Antwort auf `POST /api/shutdown` verbindet die UI nicht von
selbst neu. Sie wartet bis zu 2 s auf die WebSocket-Nachricht `shutdown`
(so erscheint noch die Zeile „Daemon shutting down …“); kommt sie nicht oder
bricht die Verbindung vor ihr ab, gilt der Daemon trotzdem als beendet.
Dasselbe tritt ein, wenn `shutdown` ohne eigenen Knopfdruck eintrifft
(Beenden per CLI oder API-Aufruf).

Im Zustand „stopped“ ist der WebSocket geschlossen, der Verbindungszustand
lautet „Daemon: stopped“, das Zustandsabzeichen „stopped“, und ein Banner
nennt den Neustart mit `./run.sh` bzw. `run.bat`. Alle Bedienelemente, die die API brauchen
(Projektwahl und -verwaltung, Portwahl, Release, Acquire, Reset,
Apply, Clear, Send, Marker, Obfuscate-Checkbox, Sitzungsauswahl, Geräteknöpfe, Stop daemon), sind
gesperrt, ein offenes Popup schließt sich, die Projektliste lädt nicht mehr
nach. „Reconnect“ prüft
`/api/status`; nur bei einer Antwort kehrt die UI in die Live-Ansicht
zurück (Projektliste übernehmen, Status, Sitzungen und Ports neu laden,
WebSocket neu verbinden; ist das Projekt weg, wählt sie ein anderes bzw.
zeigt den Leerzustand), sonst erscheint ein Hinweis.

## Flash-Fortschritt

Flasht der Daemon einen Port ([[arch_api_flash]], Vertrag
[[spec_rest_flash]]), zeigt die UI nur den **Fortschritt** — es gibt keinen
Flash-Dialog und kein eigenes UI-Element. Der Balken steht **inline in der
`system`-Zeile „Flash started …“** (`FlashJob.start_line_id`), hinter ihrem
Text.

- **Aufbau:** Ein `span.flash-bar` (`role="progressbar"`, `aria-valuemin`/
  `aria-valuemax`, `aria-valuenow` bei bekanntem Wert) mit einer Schiene
  (`.flash-track`, **15 cm** breit, höchstens 45 % der Fensterbreite) samt
  Füllung und einem Text dahinter. Der Tooltip nennt Job, Port, Bytes und bei
  einem Fehler die Meldung.
- **Anzeige** (`flashView`): laufend `42 % · file 2/4`; Phase `verifying`
  `… · verifying …`; Phase `preparing` (Verbinden oder Löschen ohne
  Fortschritt) ein **animierter** Balken `connecting …` (ein Stück wandert
  durch; bei `prefers-reduced-motion` stattdessen eine blasse volle Schiene);
  `done` grün und `100 %`; `failed` rot mit dem erreichten Stand und
  „· failed“. Der Balken bleibt nach dem Ende stehen, das Ergebnis steht in der
  folgenden `system`-Zeile.
- **Haken:** `makeRow` hängt bei jeder `system`-Zeile, deren `id` in der Map
  `S.flashJobs` steht, den Balken an (`renderFlashBar`), auch nach jedem
  Neuaufbau der Ansicht. `S.flashJobs` ist nach `start_line_id` indiziert (die
  Zeilen-`id`s sind global, die Map gilt also über Projektwechsel hinweg) und
  hält höchstens 50 Jobs.
- **Quellen** (`onFlash`): die WebSocket-Nachricht `flash` (aktualisiert nur
  die eine Zeile); `Project.flash` in jeder Statusmeldung — so stellt ein
  Neuladen den Balken wieder her; `GET /api/flash?project=<id>` beim Laden eines
  Projekts (vor dem Aufbau der Zeilen, auch der letzte abgeschlossene Job) und
  nach dem Ende eines Flashs, falls der Strom das Ende nicht geliefert hat. Ein
  älterer Stand desselben Jobs (z. B. eine verspätete GET-Antwort) überschreibt
  keinen neueren (Rangfolge aus Zustand, Phase, Prozent). Ist die Zeile nicht
  geladen oder ausgefiltert, trägt `makeRow` den Balken beim Einfügen bzw.
  verborgen mit. Antwortet der Daemon auf `GET /api/flash` nicht (älterer
  Daemon), bleibt das still.
- **Zustand `flashing`:** Er erscheint im vorhandenen Zustandsabzeichen
  („flashing …“, Symbol ↯, cyan) und im Punkt der Projektauswahl.
- **Sperren:** Send, Reset, Release, Acquire, Port-Auswahl, Baudrate und Apply
  sind gesperrt, solange `flashing` gilt; ein Klick auf Send zeigt einen
  Hinweis, die Tooltips von Send und Reset nennen den Grund. Im Popup „Running
  ESP32 detected“ sind Autodetect und Select für einen Port im Zustand
  `flashing` gesperrt (Tooltip mit Grund).
- **Fehlertexte:** `port_flashing` und `flash_running` zeigt die UI als „The
  daemon is flashing this port right now – try again once the flash has
  finished“ mit dem Fehlercode in Klammern.

## Einstellungen im Browser

Level- und Quellenfilter, Zeilenende, Obfuscate-Checkbox, Freigabe-Timeout und die Projektwahl
(`project`, `projectName`) liegen in `localStorage` (ein Schlüssel). Fehlt der
Speicher, funktioniert die UI ohne diese Merkhilfe. Die Projektwahl steht
zusätzlich im URL-Hash ([[#Projekte]]). Alles andere (Suche, Ansicht) beginnt
bei jedem Laden neu.
