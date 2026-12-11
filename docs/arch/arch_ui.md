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
| `web/index.html` | Gerüst: Kopfzeile (Status, Projektwahl, Port-Steuerung, Filter), Leerzustand „No project“, Protokollbereich, Sendezeile, Projekt-Dialog, Dialog „Port taken over“ (`port-taken-dialog`) |
| `web/app.js` | gesamte Logik in einer Funktion ohne Abhängigkeiten |
| `web/style.css` | Layout und Farben als CSS-Variablen, helles und dunkles Schema (folgt der Systemeinstellung) |

Log-Text und alle Serverdaten kommen nur über `textContent` ins DOM, nie als
HTML. Alle Texte der Oberfläche (Beschriftungen, Knöpfe, Hinweise, Abzeichen)
sind englisch; die Doku zitiert sie im englischen Wortlaut.

## Datenfluss

Die UI zeigt immer genau **ein** Projekt; alle projektbezogenen Aufrufe
tragen `?project=<id>` ([[#Projekte]]).

1. Beim Start lädt die UI `/api/status` (Version, Projektliste), wählt das
   Projekt und lädt dessen `/api/sessions` und `/api/lines?last=500`;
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
5. Die Projektliste lädt die UI alle 3 s über `GET /api/projects` neu
   (Zustandspunkte, Umbenennungen, neue und gelöschte Projekte); der Status
   des gewählten Projekts kommt zusätzlich über den Strom.
6. Nachrichten im Strom: `cleared` leert die Ansicht ([[#Clear]]),
   `project_deleted` wechselt auf ein anderes Projekt — trägt es `moved_to`,
   auf dasselbe Projekt unter der neuen `id` ([[#Projekte]]), `error` mit Code
   `not_found` (Projekt gibt es nicht mehr) ebenso; `port_taken` öffnet die
   Rückfrage zum Wechsel ([[#Port von außen übernommen]]); jede andere
   `error`-Nachricht erscheint als Hinweis.

Zeilen werden gebündelt (alle 40 ms) ins DOM geschrieben. Im Live-Modus
hält die UI höchstens 20000 Zeilen; ältere werden entfernt.

## Projekte

- **Auswahl:** Die Kopfzeile zeigt links ein Dropdown mit allen Projekten
  (Zustandssymbol und Name; ein Zustandspunkt zeigt den Zustand des
  gewählten, grün/gelb/grau für `connected`/`connecting`/`released`; ein
  Projekt im Zustand `no_port` bekommt ein helleres Grau, das Abzeichen
  lautet „no port“ und die Portanzeige „no port configured“).
  Daneben stehen Knöpfe zum Anlegen, Ändern und Löschen.
- **Welches Projekt:** Reihenfolge ist das bereits gewählte, dann der URL-Hash
  `#project=<name>` (**hat Vorrang** vor dem Speicher), dann `localStorage`
  (`project` = `id`, `projectName` = Name), sonst das erste Projekt. Die UI
  schreibt Hash und `localStorage` bei jeder Wahl und beim Umbenennen. Ein
  Hash auf ein unbekanntes Projekt meldet einen Hinweis und lässt die
  Auswahl stehen; ein späterer Hashwechsel wechselt das Projekt.
- **Wechsel:** Ein Projektwechsel verwirft alles Projektbezogene —
  WebSocket, Cursor, Zeilen, Sitzungsliste, Ansicht — und lädt neu. Eine
  Generationszahl verwirft Antworten, die noch zum alten Projekt gehören.
- **Dialog:** Anlegen und Ändern teilen sich einen `<dialog>` mit Name, Port
  (freie Eingabe mit Vorschlägen aus `/api/ports`, belegte Ports mit dem
  Projektnamen), Baudrate und ID. Anlegen sendet `POST /api/projects` und wählt
  das neue Projekt; Ändern sendet nur die geänderten Felder per `PATCH` (ein
  leeres Port-Feld heißt „empty = unchanged“). Fehler wie `name_taken` oder
  `port_released` erscheinen im Dialog.
- **Port entfernen:** Beim Ändern eines Projekts mit Port zeigt der Dialog die
  Checkbox „no port (remove port)“. Ist sie angehakt, sendet die UI
  `"port": null` (sonst wird `port` nur bei Änderung geschickt) und das
  Port-Feld zählt nicht.
- **Port-Übernahme:** Antwortet `POST` oder `PATCH` mit 409 `port_in_use`
  (Anlegen, Ändern im Dialog und „Apply“ in der Steuerleiste), fragt
  `withTakeOver` per `window.confirm` „COM3 belongs to X. Take over?“, den
  Namen des haltenden Projekts aus `held_by` der Fehlerantwort. Bei Ja sendet
  sie dieselbe Anfrage erneut mit `"take_over": true`; bei Nein bleibt der
  Dialog offen und es ändert sich nichts. Trägt die erfolgreiche Antwort
  `taken_from`, löst `takeTakenFrom` den Hinweis „Port COM3 taken over from
  project X“ aus und entfernt das Feld, bevor die Antwort als `Project` in
  die Liste geht. Die Projektliste folgt dem abgebenden Projekt (jetzt
  `no_port`) über die 3-s-Abfrage und den Strom.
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
- **Leerzustand:** Gibt es kein Projekt, zeigt die UI statt der Zeilen den
  Hinweis „No project.“ mit dem Knopf „Create project“; alle projektbezogenen
  Bedienelemente sind gesperrt. Die 3-s-Abfrage der Projektliste ist dann auch
  die Daemon-Prüfung und wählt ein Projekt, sobald eines entsteht (auch per
  CLI).

### Port von außen übernommen

Übernimmt ein anderes Projekt den Port des gezeigten (CLI, API, anderer
Tab), kommt im Strom `port_taken` ([[spec_rest_stream]]); `onPortTaken` fragt
dann, ob die UI auf das übernehmende Projekt wechseln soll.

- **Dialog:** `<dialog id="port-taken-dialog">` (modal) mit dem Text „Port
  COM3 was taken over by project X. Switch to X?“ und drei Knöpfen: „No for
  this session“, „No“, „Yes“ (primär, bekommt den Fokus). Escape oder
  Schließen gilt als „No“. „Yes“ wechselt wie die Auswahl im Dropdown
  (`selectProject`); kennt die Projektliste die `id` noch nicht, lädt
  `portTakenYes` sie zuerst neu, und fehlt das Projekt dann noch, erscheint der
  Hinweis „Project X does not exist (anymore).“.
- **Lebensdauer:** Es gibt höchstens einen Dialog; ein weiteres `port_taken`
  bei offenem Dialog ersetzt nur den Text. Ein Projektwechsel (`setSelected`),
  `enterNoProject` und `enterStopped` schließen ihn (`closePortTaken`).
  Nachrichten, die nicht zum gezeigten Projekt gehören oder im Zustand
  „stopped“ eintreffen, werden ignoriert.
- **Stumm für den Tab:** „No for this session“ setzt `sessionStorage`
  `dbgmon.ui.portTakenQuiet` auf `1`. Das gilt nur für diesen Browser-Tab bis
  zu seinem Schließen; danach erscheint statt des Dialogs der Hinweis „Port
  COM3 was taken over by project X“. Ohne verfügbaren `sessionStorage` fragt
  die UI jedes Mal.
- **Eigene Übernahme:** Übernimmt dieser Tab selbst (die Rückfrage in
  `withTakeOver`), erscheint kein Dialog. `withTakeOver` merkt sich dafür vor
  dem Senden mit `take_over` einen Eintrag in `S.ownTakeOvers` (Port
  und `id`/Name des Zielprojekts, gültig `OWN_TAKE_OVER_MS` = 5 s), weil
  `port_taken` vor der HTTP-Antwort eintreffen kann; `isOwnTakeOver` vergleicht
  Port und `id` bzw. Name ohne Beachtung der Schreibweise. Die Antwort meldet
  die Übernahme selbst über `taken_from`.

### Clear

Der Knopf „Clear“ (Stil `danger`, in der Steuerleiste) fragt nach und sendet
`POST /api/projects/<id>/clear`. Die Ansicht leert nicht der Knopf, sondern die
WebSocket-Nachricht `cleared` — so reagieren auch andere Browser und Clear per
CLI: Die UI verwirft ausstehende und angezeigte Zeilen und die Sitzungsliste,
kehrt aus einer Sitzungsansicht zur Live-Ansicht zurück und zeigt einen
Hinweis „History cleared – new lines will appear here.“ Der Cursor bleibt, weil die Zeilen-`id`s global
weiter steigen; die Zeilen der neuen Sitzung folgen über den Strom. Ohne
offenen Strom lädt die UI das Projekt neu.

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
  `history cleared`. Fehlt die Sitzung in der geladenen Liste, leitet die UI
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
| Release | ein Port konfiguriert ist (nicht im Zustand `no_port`) | `POST /api/port/release?project=<id>` mit dem Timeout-Feld (1–3600 s) |
| Acquire | Zustand `released` | `POST /api/port/acquire?project=<id>` |
| Reset | Zustand `connected` (mit Rückfrage) | `POST /api/reset?project=<id>` |
| Apply | ein Projekt gewählt ist | `PATCH /api/projects/<id>` mit gewähltem Port und Baudrate (nur gesetzte Felder); bei `port_in_use` mit der Rückfrage zur Übernahme ([[#Projekte]]) |
| Clear | ein Projekt gewählt ist (mit Rückfrage) | `POST /api/projects/<id>/clear` |
| Create / Edit / Delete project (Symbolknöpfe) | anlegen immer, die anderen mit gewähltem Projekt (Löschen mit Rückfrage) | `POST`, `PATCH`, `DELETE /api/projects` |
| Stop daemon | solange der Daemon nicht beendet ist (mit Rückfrage) | `POST /api/shutdown` mit Anlass `web UI` |

Die Portliste kommt von `/api/ports` und lässt sich neu laden. Im Zustand
`released` zeigt die Kopfzeile einen Countdown bis zum Ende der Freigabe;
der letzte Fehler und der Verbindungszustand zum Daemon stehen daneben. Fehler
von Aktionen erscheinen als Hinweis-Einblendung.

Die Sendezeile schickt Text per `POST /api/send?project=<id>` mit gewähltem
Zeilenende („Line ending“: CRLF, LF oder none) und blättert mit ↑/↓ im Verlauf
der letzten 50 Eingaben. Der Knopf heißt „Send“. „Marker“ schreibt den Text per `POST /api/mark?project=<id>` in
die History des Projekts.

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
Apply, Clear, Send, Marker, Sitzungsauswahl, Stop daemon), sind
gesperrt, die Projektliste lädt nicht mehr nach. „Reconnect“ prüft
`/api/status`; nur bei einer Antwort kehrt die UI in die Live-Ansicht
zurück (Projektliste übernehmen, Status, Sitzungen und Ports neu laden,
WebSocket neu verbinden; ist das Projekt weg, wählt sie ein anderes bzw.
zeigt den Leerzustand), sonst erscheint ein Hinweis.

## Einstellungen im Browser

Level- und Quellenfilter, Zeilenende, Freigabe-Timeout und die Projektwahl
(`project`, `projectName`) liegen in `localStorage` (ein Schlüssel). Fehlt der
Speicher, funktioniert die UI ohne diese Merkhilfe. Die Projektwahl steht
zusätzlich im URL-Hash ([[#Projekte]]). In `sessionStorage` (nur dieser Tab)
liegt allein `dbgmon.ui.portTakenQuiet` ([[#Port von außen übernommen]]).
Alles andere (Suche, Ansicht) beginnt bei jedem Laden neu.
