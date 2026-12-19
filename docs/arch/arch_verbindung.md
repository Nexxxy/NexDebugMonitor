---
type: arch
topic: verbindung
status: aktuell
---

# Serielle Verbindung: Link

Ist-Stand: wie `link.py` den COM-Port besitzt, öffnet, liest, freigibt und
wieder verbindet. Die verbindlichen Zustände und Endpunkte stehen in
[[spec_rest#Port-Zustände]]; Überblick über die Module in [[arch_system]].

Jeder offene Port — ein Projekt legt ihn fest, oder der Port-Wächter öffnet ihn
automatisch ([[arch_verbindung_geraete#Port-Wächter]]) — besitzt genau **einen**
`Link` mit eigenem Worker-Thread, Zustand und Lease — der Link gehört dem Port, nicht
einem Projekt; mehrere COM-Ports laufen so parallel und unabhängig voneinander.
Den `Link` hält eine `Connection` und ist sein `LinkListener`: Sie ordnet die
Zeilen einem Projekt zu und kennt Identität und Zuordnung des Boards
([[arch_verbindung_geraete]]). Anlegen und Schließen der Verbindungen ist Sache
des `ProjectManager` ([[arch_api_projekte]]). Wird ein Projekt auf eine andere
`id` umgeschlüsselt, bleiben die Verbindungen offen; Zuordnung und Sitzungen
folgen der neuen `id`.

## Module

| Teil | Aufgabe |
|---|---|
| `Link` | Worker-Thread, Zustandsautomat, Kommandos; Konstruktor `Link(listener, port, baud, serial_factory, retry_interval, clock, port_lister)` |
| `open_serial(port, baud)` | öffnet den Port ohne DTR/RTS zu setzen |
| `SerialFactory` | `(port, baud) -> Serial`; austauschbar, die Tests setzen ein `FakeSerial` ein |
| `PortLister`, `system_ports()` | liefert die Namen der Ports, die das System gerade kennt (`serial.tools.list_ports`); austauschbar |
| `LinkListener` | Protokoll der Rückrufe: `link_opened`, `link_closed`, `link_data`, `link_idle`, `link_event`, `link_port_vanished` |
| `LinkStatus` | unveränderlicher Schnappschuss des Zustands für Leser anderer Threads |
| `LinkError` | Fehler einer Operation mit API-Fehlercode (`port_not_connected`, `no_port_configured`, `port_released`, `port_flashing`, `internal`) |

## Worker-Thread und Kommandos

Ein einziger Worker-Thread (`dbgmon-link`) besitzt das Serial-Objekt.
`release`, `acquire`, `configure`, `drop_port`, `identify`, `flash_begin`,
`flash_end`, `send`, `reset`, `vanished` und
`stop` anderer Threads laufen als Kommando über eine Queue; jeder Aufruf
liefert ein `concurrent.futures.Future`. Dadurch greifen nie zwei Threads
gleichzeitig auf den Port zu, und `release` antwortet erst, wenn der Port
wirklich geschlossen ist.

Die Schleife des Workers:

- **Port offen:** zuerst anstehende Kommandos abarbeiten, dann einmal lesen
  (Lese-Timeout 50 ms, `read(in_waiting or 1)`). Gelesene Bytes gehen an
  `link_data`, nach jedem Durchlauf folgt `link_idle`. Ein Kommando wartet
  also höchstens ein Lese-Timeout.
- **Port zu:** auf ein Kommando warten, höchstens bis zum nächsten
  Öffnungsversuch bzw. bis zum Ende des Lease. Ohne konfigurierten Port und im
  Zustand `flashing` wartet der Worker unbegrenzt auf ein Kommando.

Die Statusfelder (Zustand, Port, Baudrate, Lease, letzter Fehler) liegen
unter einer Sperre, damit andere Threads über `status()` einen konsistenten
Schnappschuss lesen. `open_port` ist der tatsächlich geöffnete Port (die
API markiert ihn in `/api/ports` als `in_use`).

## Zustände und Übergänge

| Auslöser | Übergang |
|---|---|
| Start mit Port | `connecting`, sofort erster Öffnungsversuch |
| Start ohne Port | `no_port` (kein Öffnungsversuch, keine Wiederholung, `last_error` leer) |
| Öffnen gelingt | `link_opened` (Parser zurücksetzen, Sitzung `connect`; nach `flash_end` ohne Sitzung), dann `connected` |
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
| `identify` | Port schließen (`link_closed`), Zustand `identifying`, der Leser läuft im Worker-Thread, danach `connecting` und sofort ein Öffnungsversuch — auch wenn das Lesen scheitert; `last_error` leer. Im Zustand `released` `LinkError port_released`, ohne Port `no_port_configured` |
| `send`/`reset` im Zustand `identifying` | sofort `LinkError port_not_connected`, ohne hinter dem Lesen zu warten; andere Kommandos warten, bis der Leser fertig ist |
| `flash_begin` | Port schließen (`link_closed`), `last_error` leer, Zustand `flashing` ([[#Flashen durch den Daemon]]); ohne Port `no_port_configured`, im Zustand `released` `port_released`, in `flashing` `port_flashing` |
| `flash_end` | Zustand `connecting`, Öffnen wiederholen, bei Erfolg `connected` und auf Wunsch der RTS-Puls; nur in `flashing` gültig, sonst `LinkError internal` |
| Kommandos im Zustand `flashing` | `send`/`reset` sofort `port_not_connected`; `release`, `acquire`, `identify`, `configure` und `drop_port` `port_flashing`; `stop` geht immer |
| `vanished` | `link_port_vanished` melden, falls dieses Verschwinden noch nicht gemeldet ist ([[#Port-Präsenz]]); Ergebnis `True`, wenn jetzt gemeldet wurde; ändert den Zustand nicht |
| `stop` | Schleife beenden, Port schließen; noch offene Futures enden mit `LinkError internal` |

`release` ist auch im Zustand `connecting` möglich (es gibt dann nur nichts
zu schließen). Ohne konfigurierten Port ist `release` mit `port`-Filter eine
Antwort `false`, sonst `LinkError no_port_configured`; ein Link ohne Port
wird nie `released`.

Der Zustand des Links kennt kein `standby`: Das ist eine Sicht des Projekts auf
eine `connected`-Verbindung ([[arch_verbindung_geraete#Zustand standby]]).

## Port-Präsenz

Ob der Port noch in der Port-Liste des Systems steht (`port_lister`, Vergleich
ohne Beachtung der Schreibweise), prüft der Link nach einem Lesefehler
(Verbindung verloren), nach jedem gescheiterten Öffnen und während einer
Freigabe höchstens einmal je Sekunde. Fehlt der Port, ruft der Link
`link_port_vanished()` — einmal je Verschwinden; sobald der Port wieder in der
Liste steht oder sich öffnen lässt, ist der Rückruf wieder scharf. Am Anfang gilt der Port als
vorhanden: Fehlt er schon beim Start, kommt der Rückruf beim ersten
gescheiterten Öffnen. URL-Ports (`://`) verschwinden nie. Ein Neu-Öffnen mit
anderer Baudrate (gleicher Port) ist kein Verschwinden; ein anderer Port macht
den Rückruf wieder scharf. Ist die Port-Liste nicht lesbar, folgert der Link
nichts. Was das Verschwinden für Identität und Zuordnung bedeutet:
[[arch_verbindung_geraete#Identität]].

Das Verschwinden kann auch von außen kommen: Der Port-Wächter ruft
`Link.vanished()`, bevor er die Verbindung eines automatischen Ports schließt.
Das Kommando läuft im Worker-Thread und teilt sich das Merkmal „schon gemeldet“
mit der Präsenzprüfung — der Rückruf kommt je Verschwinden höchstens einmal,
egal welcher Weg zuerst ist.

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

## Ereignisse an die Verbindung

Der Link ruft den `LinkListener` (die `Connection` des Ports) im
Worker-Thread. Jeder Rückruf, der Zeilen oder Sitzungen erzeugt, läuft unter
der Sperre der Verbindung; dieselbe Sperre hält `clear`, sodass Clear, ein
Sitzungswechsel und eine Zeile nie ineinandergreifen
([[arch_protokoll#Clear]]). Fehler in einem Rückruf werden protokolliert und
beenden den Worker-Thread nicht.

| Rückruf | Wirkung in der Verbindung |
|---|---|
| `link_opened(port, baud, new_session=True)` | Parser zurücksetzen; ohne Zuordnung den RAM-Puffer starten; Sitzung `connect` anlegen — nur bei `new_session` |
| `link_data` | Bytes in den Parser, fertige Zeilen ans Routing-Ziel |
| `link_idle` | Teilzeilen-Timeout des Parsers und die Fristen des Puffers prüfen |
| `link_closed` | angefangene Zeile als Teilzeile abschließen, Puffer schreiben |
| `link_event` | `system`-Zeile (Level `info` oder `warn`) ans Routing-Ziel; bei Zustandswechsel zusätzlich Status melden; mit leerem Text nur der Status (Wechsel nach und aus `flashing`), keine Zeile |
| `link_port_vanished` | Identität und Zuordnung zurücksetzen ([[arch_verbindung_geraete#Identität]]) |

Die `system`-Zeilen sind der Text der Zustandswechsel („State
connected: COM3 opened at 115200 baud“, „Cannot open port COM3: …“,
„State connecting: release expired“ u. a.).

## Flashen durch den Daemon

Der Daemon flasht ESP-Boards selbst ([[arch_api_flash]]); der Link stellt dafür
den Zustand `flashing` bereit. Er flasht nicht selbst — das läuft außerhalb im
Job-Thread und im Kindprozess —, der Worker-Thread **blockiert** also nicht und
nimmt weiter Kommandos an.

- **`flash_begin`:** schließt den Port und wechselt nach `flashing`. Der Wechsel
  meldet nur den Status, es entsteht keine „State …“-Zeile (`quiet`).
- **Während `flashing`:** Der Link öffnet nichts, versucht nichts erneut und
  prüft die Präsenz nicht — natives USB meldet sich beim Flashen neu an.
  Die Ablehnungen stehen in der Zustandstabelle ([[#Zustände und Übergänge]]).
- **`flash_end(pulse_reset, reopen_timeout_s, baud)`:** wechselt (wieder ohne
  Zeile) nach `connecting` und versucht das Öffnen bis zu 2 s lang alle 150 ms
  (Windows meldet direkt nach dem Schließen durch `esptool` teils „Access is
  denied“). Die Baudrate `baud` ist die des neuen Eigentümers der Verbindung
  (zugeordnetes Projekt, sonst Baudrate-Regel des Managers); sie gilt schon
  beim Öffnen, damit die Startausgabe nach dem Puls nicht durch ein zweites
  Öffnen verloren geht. Gelingt das Öffnen, gilt der normale Übergang nach
  `connected` — aber `link_opened` läuft mit `new_session=False` (`_attach`
  reicht den Wert durch): Der Parser wird zurückgesetzt, es beginnt jedoch
  keine Sitzung, „State connected …“ und die Reset-Zeilen stehen in der
  laufenden Sitzung (der des Flashs). Die nächste beginnt über die
  Boot-Erkennung des Parsers. Bei `pulse_reset` folgt der RTS-Puls (wie `reset`, Zeile
  „Reset after flashing (RTS 100 ms)“). Scheitert der Puls, steht eine Warnzeile
  „Reset after flashing failed: …“. Gelingt das Öffnen nicht, bleibt der Link in
  `connecting` und verbindet wie nach jedem gescheiterten Öffnen neu — **ohne**
  Puls.
- **`--after`-Modus** (`flash.after_mode`): Der Kindprozess lässt den Chip mit
  `--after no-reset` im Download-Modus; der Puls des Daemons startet die
  Firmware, sodass die Startausgabe vollständig im Log steht. Bei nativem
  USB-OTG von Espressif (USB-VID `0x303A`, nicht die USB-Serial-JTAG-PID
  `0x1001`) genügt der Puls nicht: Dort nimmt der Daemon `--after hard-reset`
  und pulst nicht; erste Startzeilen können fehlen. Das ist eine Annahme, nicht
  mit Hardware geprüft. URL-Ports und nicht ermittelbare Ports bekommen
  `no-reset`.

## Board identifizieren

`identify.py` liest die MAC eines ESP32 über `esptool`; es kennt weder
`Link` noch Daemon. `Link.identify(reader, timeout_s)` ruft den Leser im
Worker-Thread, nachdem es den Port geschlossen hat, und öffnet ihn danach
wieder; die `Connection` wertet das Ergebnis aus
([[arch_verbindung_geraete#Identität]]). Server und CLI rufen es noch nicht auf
([[plan_geraete]]).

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
