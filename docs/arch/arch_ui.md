---
type: arch
topic: ui
status: aktuell
---

# Web-UI

Ist-Stand: wie die Web-UI im Browser gebaut ist. Sie ist statisch (HTML, JS,
CSS ohne Build-Schritt, ohne externe Ressourcen) und wird vom Daemon unter
`/` und `/ui/…` ausgeliefert. Sie spricht ausschließlich die API aus
[[spec_rest]]; Überblick über die Module in [[arch_system]].

## Dateien

| Datei | Inhalt |
|---|---|
| `web/index.html` | Gerüst: Kopfzeile (Status, Port-Steuerung, Filter), Protokollbereich, Sendezeile |
| `web/app.js` | gesamte Logik in einer Funktion ohne Abhängigkeiten |
| `web/style.css` | Layout und Farben als CSS-Variablen, helles und dunkles Schema (folgt der Systemeinstellung) |

Log-Text und alle Serverdaten kommen nur über `textContent` ins DOM, nie als
HTML.

## Datenfluss

1. Beim Start lädt die UI `/api/status`, `/api/sessions` und
   `/api/lines?last=500`; `last_id` der Antwort wird zum Cursor.
2. Danach verbindet sie `WS /api/stream?after=<letzte gesehene id>`. Neue
   Zeilen und Status-Nachrichten kommen von dort.
3. Bricht der WebSocket ab, verbindet die UI mit Backoff neu (1 s,
   verdoppelt bis 10 s) und setzt mit `after=<letzte gesehene id>` fort —
   ohne Lücke und ohne Doppelte (Zeilen mit bereits gesehener `id` werden
   verworfen).
4. Ist die `last_id` der ersten Status-Nachricht nach einem Neuverbinden
   kleiner als die zuletzt gesehene `id`, hat der Daemon eine andere History;
   die UI baut die Ansicht dann komplett neu auf.

Zeilen werden gebündelt (alle 40 ms) ins DOM geschrieben. Im Live-Modus
hält die UI höchstens 20000 Zeilen; ältere werden entfernt.

## Ansichten

- **Live:** die laufende Liste, Auto-Scroll am Ende. Scrollt der Nutzer nach
  oben, pausiert Auto-Scroll; ein Knopf zeigt die Zahl neuer Zeilen und
  springt ans Ende.
- **Archiv:** Die Sitzungsauswahl lädt `/api/lines?session=<nr>&last=10000`
  und zeigt sie fest an. Ein Banner weist darauf hin, dass neue Zeilen dort
  nicht erscheinen, und führt mit einem Knopf zurück zu live.
- Zwischen Zeilen verschiedener Sitzungen steht ein Trenner mit Nummer,
  Grund, Beginn und Port der Sitzung.

## Filter

Level-Filter, Quellenfilter und Suche wirken **clientseitig** auf die
geladenen Zeilen: Nicht passende Zeilen werden ausgeblendet (`hidden`),
nicht neu geladen. Die Suche ist eine JavaScript-Regex auf den Text; ein
`(?i)` am Anfang schaltet die Groß-/Kleinschreibung ab (wie in der API),
eine ungültige Regex wird gemeldet und filtert nicht.

## Darstellung

- Jede Zeile zeigt `id`, Uhrzeit, Level, `device_ms` und Text. Das Level
  färbt die Zeile; `warn` ist **Amber** (bewusst anders als das Lib-Blau,
  weil lesbarer), `error` rot, `debug` gedämpft.
- `host`-Zeilen sind blau hinterlegt und mit „PC“ markiert, `system`-Zeilen
  grau und mit „System“; Teilzeilen tragen die Marke „Teilzeile“.
- Steuerzeichen im Text (außer Tab) erscheinen als sichtbare Symbole, z. B.
  ESC als `␛`.

## Steuerung

Die Knöpfe folgen dem Zustand aus dem Status:

| Knopf | Aktiv, wenn | Aufruf |
|---|---|---|
| Freigeben | ein Port konfiguriert ist | `POST /api/port/release` mit dem Timeout-Feld (1–3600 s) |
| Zurückholen | Zustand `released` | `POST /api/port/acquire` |
| Reset | Zustand `connected` (mit Rückfrage) | `POST /api/reset` |
| Übernehmen | immer | `PUT /api/config` mit gewähltem Port und Baudrate |
| Daemon beenden | solange der Daemon nicht beendet ist (mit Rückfrage) | `POST /api/shutdown` mit Anlass `Web-UI` |

Die Portliste kommt von `/api/ports` und lässt sich neu laden. Im Zustand
`released` zeigt die Kopfzeile einen Countdown bis zum Ende der Freigabe;
der letzte Fehler und der Verbindungszustand zum Daemon stehen daneben. Fehler
von Aktionen erscheinen als Hinweis-Einblendung.

Die Sendezeile schickt Text per `POST /api/send` mit gewähltem Zeilenende
(CRLF, LF oder keins) und blättert mit ↑/↓ im Verlauf der letzten 50
Eingaben. „Marker“ schreibt den Text per `POST /api/mark` in die History.

### Zustand „beendet“

Nach der Antwort auf `POST /api/shutdown` verbindet die UI nicht von
selbst neu. Sie wartet bis zu 2 s auf die WebSocket-Nachricht `shutdown`
(so erscheint noch die Zeile „Daemon wird beendet …“); kommt sie nicht oder
bricht die Verbindung vor ihr ab, gilt der Daemon trotzdem als beendet.
Dasselbe tritt ein, wenn `shutdown` ohne eigenen Knopfdruck eintrifft
(Beenden per CLI oder API-Aufruf).

Im Zustand „beendet“ ist der WebSocket geschlossen, der Verbindungszustand
lautet „Daemon: beendet“, das Zustandsabzeichen „beendet“, und ein Banner
nennt den Neustart mit `./run.sh`. Alle Bedienelemente, die die API brauchen
(Portwahl, Freigeben, Zurückholen, Reset, Übernehmen, Senden, Marker,
Sitzungsauswahl, Daemon beenden), sind gesperrt. „Erneut verbinden“ prüft
`/api/status`; nur bei einer Antwort kehrt die UI in die Live-Ansicht
zurück (Status, Sitzungen und Ports neu laden, WebSocket neu verbinden),
sonst erscheint ein Hinweis.

## Einstellungen im Browser

Level- und Quellenfilter, Zeilenende und Freigabe-Timeout liegen in
`localStorage` (ein Schlüssel). Fehlt der Speicher, funktioniert die UI
ohne diese Merkhilfe. Alles andere (Suche, Ansicht) beginnt bei jedem Laden
neu.
