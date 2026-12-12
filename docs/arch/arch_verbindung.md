---
type: arch
topic: verbindung
status: aktuell
---

# Serielle Verbindung: Link

Ist-Stand: wie `link.py` den COM-Port besitzt, öffnet, liest, freigibt und
wieder verbindet. Die verbindlichen Zustände und Endpunkte stehen in
[[spec_rest#Port-Zustände]]; Überblick über die Module in [[arch_system]].

Jedes Projekt besitzt genau **einen** `Link` mit eigenem Worker-Thread,
Zustand und Lease; mehrere COM-Ports laufen so parallel und unabhängig
voneinander. Der `Monitor` des Projekts ist der `LinkListener` seines Links
(`Monitor(store, project, serial_factory, retry_interval, clock)`, `project` ist
der Datensatz mit `id`, `name`, `port`, `baud`, `created`); die
Port-Konflikt-Prüfung zwischen Projekten liegt nicht im Link, sondern im
`ProjectManager` ([[arch_api#Projektverwaltung]]). Wird ein Projekt auf eine
andere `id` umgeschlüsselt, schließt der Manager den `Monitor` samt Link und
baut beides unter der neuen `id` neu auf; der Port öffnet dann neu, eine
laufende Freigabe endet.

## Module

| Teil | Aufgabe |
|---|---|
| `Link` | Worker-Thread, Zustandsautomat, Kommandos |
| `open_serial(port, baud)` | öffnet den Port ohne DTR/RTS zu setzen |
| `SerialFactory` | `(port, baud) -> Serial`; austauschbar, die Tests setzen ein `FakeSerial` ein |
| `LinkListener` | Protokoll der Rückrufe: `link_opened`, `link_closed`, `link_data`, `link_idle`, `link_event` |
| `LinkStatus` | unveränderlicher Schnappschuss des Zustands für Leser anderer Threads |
| `LinkError` | Fehler einer Operation mit API-Fehlercode (`port_not_connected`, `no_port_configured`, `port_released`, `internal`) |

## Worker-Thread und Kommandos

Ein einziger Worker-Thread (`dbgmon-link`) besitzt das Serial-Objekt.
`release`, `acquire`, `configure`, `drop_port`, `send`, `reset` und `stop` anderer Threads
laufen als Kommando über eine Queue; jeder Aufruf liefert ein
`concurrent.futures.Future`. Dadurch greifen nie zwei Threads gleichzeitig
auf den Port zu, und `release` antwortet erst, wenn der Port wirklich
geschlossen ist.

Die Schleife des Workers:

- **Port offen:** zuerst anstehende Kommandos abarbeiten, dann einmal lesen
  (Lese-Timeout 50 ms, `read(in_waiting or 1)`). Gelesene Bytes gehen an
  `link_data`, nach jedem Durchlauf folgt `link_idle`. Ein Kommando wartet
  also höchstens ein Lese-Timeout.
- **Port zu:** auf ein Kommando warten, höchstens bis zum nächsten
  Öffnungsversuch bzw. bis zum Ende des Lease. Ohne konfigurierten Port wartet
  der Worker unbegrenzt auf ein Kommando.

Die Statusfelder (Zustand, Port, Baudrate, Lease, letzter Fehler) liegen
unter einer Sperre, damit andere Threads über `status()` einen konsistenten
Schnappschuss lesen. `open_port` ist der tatsächlich geöffnete Port (die
API markiert ihn in `/api/ports` als `in_use`).

## Zustände und Übergänge

| Auslöser | Übergang |
|---|---|
| Start mit Port | `connecting`, sofort erster Öffnungsversuch |
| Start ohne Port | `no_port` (kein Öffnungsversuch, keine Wiederholung, `last_error` leer) |
| Öffnen gelingt | `link_opened` (Parser zurücksetzen, Sitzung `connect`), dann `connected` |
| Öffnen scheitert | bleibt `connecting`; neuer Versuch jede Sekunde; Fehlertext in `last_error`; die `system`-Zeile (`warn`) entsteht nur, wenn sich der Fehlertext ändert |
| Lesefehler (z. B. USB gezogen) | Port schließen, `connecting` („connection lost: …“, `warn`), nächster Versuch nach einer Sekunde |
| `release` | Port schließen (`link_closed`), `released`, Lease-Ende merken; Antwort danach |
| `release` im Zustand `released` | Lease auf den neuen Timeout verlängern, `system`-Zeile |
| `release` mit nicht passendem `port` | Antwort `false`, nichts ändert sich (Vergleich ohne Groß-/Kleinschreibung) |
| Lease abgelaufen | `connecting` („release expired“), sofort ein Öffnungsversuch |
| `acquire` im Zustand `released` | `connecting` („release ended“), sofort ein Öffnungsversuch |
| `acquire` sonst | keine Wirkung; ohne Port `no_port_configured` |
| `configure` mit Port | Port/Baudrate setzen, Port schließen, `connecting`, `last_error` zurücksetzen, sofort ein Öffnungsversuch |
| `configure` ohne Port (nur Baudrate eines Projekts ohne Port) | Baudrate setzen, `no_port` |
| `drop_port` | Port schließen und entfernen: `system`-Zeile „Port COM3 removed“ (oder der übergebene Text), `last_error` leer, `no_port`; eine laufende Freigabe endet. Hatte der Link keinen Port, ändert sich nur die Baudrate (keine Zeile) |
| `drop_port` mit `refuse_released` | im Zustand `released` keine Änderung, `LinkError port_released`; die Prüfung läuft im Worker-Thread, ein gleichzeitiges `release` kann also nicht dazwischenkommen |
| `stop` | Schleife beenden, Port schließen; noch offene Futures enden mit `LinkError internal` |

`release` ist auch im Zustand `connecting` möglich (es gibt dann nur nichts
zu schließen). Ohne konfigurierten Port ist `release` mit `port`-Filter eine
Antwort `false`, sonst `LinkError no_port_configured`; ein Link ohne Port
wird nie `released`.

## Öffnen

`open_serial` legt das Serial-Objekt **ohne Port** an, setzt `dtr` und
`rts` auf `False`, dann Baudrate, Lese-Timeout (50 ms) und Schreib-Timeout
(2 s) und ruft erst danach `open()` — das Öffnen setzt das Board deshalb
nicht zurück. Ein Port-Name mit `://` (z. B. `loop://`) geht über
`serial_for_url`.

## Senden und Reset

- `send` schreibt die Bytes und leert den Puffer (`flush`); ohne offenen Port
  `port_not_connected`.
- `reset` setzt `dtr=False`, `rts=True`, wartet 100 ms und setzt
  `rts=False` — alles im Worker-Thread. Das ist der Auto-Reset-Puls von
  ESP32-Boards (EN folgt RTS, solange DTR inaktiv ist). Der Link schreibt
  eine `system`-Zeile „Reset triggered (RTS 100 ms)“; die neue Sitzung
  entsteht erst über die Boot-Erkennung des Parsers
  ([[arch_protokoll#Boot-Erkennung]]).

## Ereignisse an den Monitor

Der Link ruft den `LinkListener` (der `Monitor` des Projekts) im
Worker-Thread. Jeder Rückruf, der Zeilen oder Sitzungen erzeugt, läuft unter
der Sperre des Monitors; dieselbe Sperre hält `clear`, sodass Clear, ein
Sitzungswechsel und eine Zeile nie ineinandergreifen
([[arch_protokoll#Clear]]).

| Rückruf | Wirkung im Monitor |
|---|---|
| `link_opened` | Parser zurücksetzen, Sitzung `connect` anlegen |
| `link_data` | Bytes in den Parser, fertige Zeilen speichern |
| `link_idle` | Teilzeilen-Timeout des Parsers prüfen |
| `link_closed` | angefangene Zeile als Teilzeile abschließen |
| `link_event` | `system`-Zeile schreiben (Level `info` oder `warn`); bei Zustandswechsel zusätzlich Status melden |

Die `system`-Zeilen sind der Text der Zustandswechsel („State
connected: COM3 opened at 115200 baud“, „Cannot open port COM3: …“,
„State connecting: release expired“ u. a.).

## Board identifizieren

`identify.py` liest die MAC eines ESP32 über `esptool`; es kennt weder
`Link` noch Daemon und ist noch an keine Verbindung, keinen Server und keine
CLI angeschlossen. Der Aufrufer gibt den Port selbst frei
(`release`) und holt ihn anschließend zurück (`acquire`).

| Teil | Aufgabe |
|---|---|
| `read_mac(port, timeout_s=20)` | startet `python -m esptool --port <port> read-mac` als Subprozess und liefert ein `IdentifyResult(mac, chip)` oder wirft `IdentifyError` |
| `normalize_mac` | akzeptiert `aa:bb:…`, `aa-bb-…` und zwölf Hexziffern; liefert kleingeschrieben mit Doppelpunkten |
| `parse_esptool_output` | liest die Ausgabe von esptool v5 (`Chip type:`, `MAC:`) und v4 (`Chip is`, `MAC:`); bei EUI64-Chips gilt `BASE MAC`; der Chipname ohne `(revision …)` |
| `MacReader`, `DEFAULT_READER` | austauschbare Leser-Funktion, damit Tests ohne Hardware laufen |

- **Subprozess statt Python-API:** Hängt `esptool`, wird der Prozess nach dem
  Zeitlimit beendet ([[decisions]]). Aufruf ohne Shell, unter Windows mit
  `CREATE_NO_WINDOW`; `NO_COLOR`, `TERM=dumb` und `COLUMNS=250` halten die
  Ausgabe parsebar, ANSI-Sequenzen werden entfernt.
- **Board-Neustart:** `esptool` versetzt das Board per DTR/RTS in den
  Download-Modus und startet es danach per Hard-Reset neu.
- **Fehler** (`IdentifyError` mit Klartext): Port existiert nicht, Port
  belegt, kein ESP32 hat geantwortet, Zeitlimit, `esptool` nicht installiert,
  sonstiger Fehler mit Exit-Code.
