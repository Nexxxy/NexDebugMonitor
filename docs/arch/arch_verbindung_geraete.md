---
type: arch
topic: verbindung
status: aktuell
teil_von: arch_verbindung
---

# Verbindung je Port: Connection, Identität, Zuordnung

Teil von [[arch_verbindung]] (der `Link` besitzt den COM-Port). Ist-Stand: wie
`connection.py` die Zeilen eines Ports einem Projekt zuordnet. Der Vertrag
steht in [[spec_rest_geraete]]; die Projektverwaltung, die Verbindungen
anlegt und schließt, in [[arch_api_projekte]].

## Aufbau

Der `ProjectManager` hält für jeden Port, den mindestens ein Projekt einträgt,
genau eine `Connection` (Schlüssel: der Port ohne Beachtung der Schreibweise,
URL-Ports wie `loop://` eingeschlossen; `Connection.port` trägt die
Schreibweise des Projekts, das ihn zuerst eingetragen hat). Sie besitzt den
`Link` des Ports, den `LineParser`, die Identität, die Zuordnung und den
RAM-Puffer und ist der `LinkListener` ihres Links
([[arch_verbindung#Ereignisse an die Verbindung]]).

| Teil | Aufgabe |
|---|---|
| `Connection` | Routing der Zeilen, Identität, Zuordnung, RAM-Puffer, `status()` als `Connection`-Objekt |
| `Monitor` (je Projekt, auch `Unknown`) | Verlauf des Projekts: schreibt `host`-Zeilen und Projektmeldungen selbst, die `device`- und `system`-Zeilen einer Verbindung auf deren Anweisung; verteilt Ereignisse an Listener; baut das `Project`-Objekt |
| `ProjectError` (`errors.py`) | Fehler der Projekt- und Verbindungsverwaltung mit API-Code und optionalen `details` (`held_by`, `mac`) |

Der `Monitor` kennt keinen Link. `send` und `reset` gehen über die Verbindung
des eingetragenen Ports: ohne Port bzw. ohne Verbindung (auch im Projekt
`Unknown`) `port_not_connected`; ist die Verbindung einem anderen Projekt
zugeordnet, `device_owned` mit `held_by` und `mac`. `Monitor.status()` liest
Zustand, Freigabe und Fehler aus der Verbindung des eingetragenen Ports;
`board` ist `own`, `other` oder `unknown` nach deren Zuordnung, `null` ohne
Port. Ein Projekt mit Port, für den noch keine Verbindung läuft (Daemon nicht
gestartet), meldet `connecting` und `board: "unknown"`.

## Identität

Die Felder `identity` (`unknown`, `identifying`, `known`, `failed`), `mac` und
`chip` liegen hinter der Blatt-Sperre `_info`; `status()` liefert `mac` und
`chip` nur bei `known`.

- **`identify(timeout_s)`:** setzt `identifying` unter `_lock`, lässt dann den
  Link die MAC lesen ([[arch_verbindung#Board identifizieren]]) — **außerhalb**
  von `_lock`, denn der Link-Thread braucht die Sperre für seine Rückrufe. Läuft
  schon ein Identifizieren, wartet der Aufruf auf dessen Ergebnis (gemeinsames
  `Future`). Ergebnis `(identified, message)`.
- **Lesen scheitert** (`IdentifyError`): Identität `failed`, MAC leer; eine
  bestehende Zuordnung bleibt unverändert. Scheitert der Link-Befehl selbst
  (`port_released`, `no_port_configured`), setzt die Verbindung die Identität auf
  den Wert vor dem Aufruf zurück und reicht den Fehler weiter.
- **`set_identity(mac, chip)`:** setzt `known`. Gehört die MAC einem Projekt, folgt
  die Zuordnung dorthin (`device`, `last_seen` aktualisiert). Eine unbekannte MAC
  ordnet nichts zu; eine Auswahl (`select`, `flash`) bleibt bestehen, eine
  Zuordnung `device` zu einem anderen Board endet.
- **Port verschwindet** (`link_port_vanished`): Identität `unknown`, MAC, Chip und
  Zuordnung weg, `dismissed` und „Gerätezeilen gesehen“ zurückgesetzt. Das
  zugeordnete Projekt bekommt eine `system`-Zeile („… unplugged — no longer
  assigned“); keine Sitzung endet vorzeitig, die nächste beendet sie. Der
  Rückruf läuft im Link-Thread, die Baudrate wird deshalb nur angestoßen
  (`sync_baud(wait=False)`).
- **`needs_assignment`:** nicht zugeordnet, Identität nicht `identifying`,
  seit Verbindungsbeginn `device`-Zeilen eingetroffen, kein `dismiss` seit dem
  letzten Verschwinden des Ports.

Zeitlimits: `esptool` liest höchstens `IDENTIFY_TIMEOUT_S` (20 s); auf ein
Link-Future wartet die Verbindung höchstens `COMMAND_TIMEOUT_S` (35 s — das Lesen
plus Wiederöffnen), ein zweiter Aufrufer, der sich an ein laufendes
Identifizieren hängt, 5 s länger. Einen Identifizier-Versuch wiederholt die
Verbindung nie von selbst.

## Zuordnung

`assign(project_id, by, force, check_released)` ordnet die Verbindung einem
Projekt zu (`by`: `select`, `flash`; `device` entsteht aus der MAC):

- Das System-Projekt ist `invalid_param`, ein unbekanntes Projekt `not_found`.
- Mit `check_released` und abweichender Baudrate des Zielprojekts ist eine
  freigegebene Verbindung `port_released` (nichts ändert sich). Die Freigabe
  zum Flashen ruft ohne `check_released`: Die Zuordnung gilt trotzdem, die
  Baudrate folgt beim `acquire`.
- Bei Identität `known` prüft sie den Store: Gehört die MAC einem anderen
  Projekt, ist das `device_owned` (mit `held_by`, `mac`), außer mit `force` —
  dann wandert das Gerät, und das abgebende Projekt bekommt sein Statusereignis.
  Sonst trägt sie das Gerät beim Projekt ein; `assigned_by` ist dann `device`.
- `_set_assignment` wechselt unter `_lock`: Das alte Projekt bekommt eine
  `system`-Zeile, und die Sitzung dieser Verbindung dort endet mit
  `device_left`. Wird zugeordnet, wandert die Strecke ([[#Strecke und Puffer]]),
  oder, ohne Strecke und bei offenem Port, beginnt im neuen Projekt eine
  Sitzung `assign`; ein aktiver Puffer geht ins neue Ziel. Das neue Projekt
  schreibt „Board … assigned (<Art>)“.
- Danach, außerhalb von `_lock` (`_after_assignment`): `status` an alle
  Betroffenen und `sync_baud`.

`dismiss` setzt `needs_assignment` auf `false`, `device_changed(mac)` lässt
die Zuordnung dem Store folgen, wenn ein Gerät angelegt, umgehängt oder gelöscht
wurde. `project_removed` und `project_rekeyed` (der Manager hält dafür die
Sperre) beenden bzw. übertragen Zuordnung und Sitzung; `after_clear` vergisst
die Sitzung im geleerten Projekt und beginnt, wenn das Projekt Routing-Ziel
und der Port offen ist, sofort eine Sitzung `clear`. Der `ProjectManager` bietet
`identify`, `assign` und `dismiss` je Port an; der Server ruft sie noch nicht
auf ([[plan_geraete]]).

## Routing

Alle Ereignisse einer Verbindung — Sitzungsbeginn, Boot-Grund, Zeilen — laufen
als Tupel mit ihrer Originalzeit durch `_emit` und erreichen über `_apply` das
**Routing-Ziel**: das zugeordnete Projekt, sonst `Unknown`.

- Je Ziel-Projekt merkt sich die Verbindung die Sitzung, in die sie schreibt
  (`_sessions`), und übergibt sie dem `Monitor` bei jeder Zeile. Mehrere
  Verbindungen können so zugleich in dasselbe Projekt schreiben (zwei Boards
  eines Projekts, zwei unbekannte Boards in `Unknown`), ohne ihre Sitzungen zu
  vermischen. `Store.start_session` beendet dabei nur Sitzungen desselben Ports
  ([[arch_history#Sitzungen je Verbindung]]).
- Gibt es das Ziel-Projekt nicht mehr (gerade gelöscht), landet das Ereignis in
  `Unknown`.
- **Zuordnung endet bei offenem Port** (Projekt gelöscht, Gerät freigegeben oder
  umgehängt): Das Routing fällt auf `Unknown` zurück, und dort beginnt sofort
  eine neue Sitzung `assign` (`_begin_unknown_stretch`), damit die Zeilen
  nicht in die Sitzung einer anderen Strecke fallen.
- Der Parser ([[arch_protokoll]]) gehört der Verbindung, nicht dem Projekt;
  `link_opened` setzt ihn zurück.
- `last_seen` des zugeordneten Geräts aktualisiert die Verbindung aus
  `device`-Zeilen höchstens alle 60 s (`DEVICE_TOUCH_S`).

### Strecke und Puffer

- **Strecke** (`_stretch`): die Sitzungen in `Unknown`, die diese Verbindung seit
  Verbindungsbeginn bzw. seit dem Verlust der Zuordnung geschrieben hat. Wird
  zugeordnet, verschiebt `Store.move_lines` ihre Zeilen in einer Transaktion
  ins Projekt (neue Zeilen-`id`s, Sitzung `assign`, [[arch_history#Zeilen verschieben]]);
  das Projekt veröffentlicht die verschobenen Zeilen als `line`-Ereignisse und
  schreibt „Session N started (assign, K lines moved from Unknown)“, `Unknown`
  meldet `lines_moved` mit `port`, `to`, `first_id`, `last_id` und `count` und
  seinen neuen Status. Ohne verschobene Zeilen entfällt `lines_moved`.
- **RAM-Puffer:** Öffnet der Link ohne Zuordnung, hält die Verbindung alle
  Ereignisse (Sitzung `connect`, `system`- und Gerätezeilen) mit ihrer
  Originalzeit im Speicher, bis `buffer_seconds` (5 s) vergangen oder
  `buffer_lines` (500) Zeilen da sind; geprüft bei jedem Ereignis und in
  `link_idle`. Kommt in der Zeit eine Zuordnung, geht alles ins Projekt; sonst
  nach `Unknown` (das Ende der Frist leert den Puffer ins aktuelle Ziel), und
  alles Weitere direkt dorthin. Schließt der Port, bevor die Frist abläuft, schreibt `link_closed`
  den Puffer sofort. Ist die Verbindung beim Öffnen schon zugeordnet, gibt es
  keinen Puffer.

## Der ProjectManager und die Verbindungen

- **Anlegen und Schließen:** `_sync_connections` (unter dem Sperrbereich des
  Managers) öffnet für jeden eingetragenen Port, der noch keine Verbindung hat,
  eine neue und schließt die, deren Port kein Projekt mehr einträgt. Gestartet
  wird erst nach dem Austausch der Tabelle.
- **Baudrate-Regel** (`connection_baud`): Eine zugeordnete Verbindung läuft mit
  der `baud` ihres Projekts; sonst mit der des Projekts, das den Port zuletzt
  eingetragen oder geändert hat. Das merkt sich der Manager nur im Speicher
  (`_baud_source`); nach einem Start des Daemons gilt das älteste Projekt (nach
  `created`), das den Port einträgt. `sync_baud` setzt sie per
  `Link.configure(baud=…)` um — nicht während einer Freigabe, außer eine
  Konfigurationsänderung beendet sie (`end_release`); `wait=False` aus dem
  Link-Thread.
- **`release`:** Mit Projekt (nicht `Unknown`) ordnet der Manager die Verbindung
  ihm zu (`assign` ohne `check_released`): Bei Identität `known` und einer MAC,
  die ihm gehört oder niemandem, ist die Art `device` (im zweiten Fall trägt
  `assign` das Gerät bei ihm ein), sonst `flash`; gehört die MAC einem anderen
  Projekt, bleibt die Zuordnung unverändert und der Port wird trotzdem
  freigegeben (der Flash-Schutz und das Identifizieren vor dem Flash fehlen
  noch, [[plan_geraete]]). Dann gibt der Link den Port frei. Die Antwort nennt das Projekt (das angefragte,
  sonst das zugeordnete bzw. älteste auf dem Port), den Port, die MAC und den
  `Project`-Status. `acquire` ruft `Link.acquire` und danach `sync_baud`, damit
  eine während der Freigabe aufgeschobene Baudrate gilt.
- **Sperren:** Reihenfolge Manager (`_lock`) → Verbindungen (nach Port sortiert,
  `_all_connections_locked`) → `Monitor` → `Store`. Clear, Umschlüsseln und
  Löschen halten die Sperren aller Verbindungen, damit keine Zeile in einen
  gelöschten oder umgehängten Verlauf fällt. `Connection._info` ist eine
  Blatt-Sperre nur für die Statusfelder und wird nie zusammen mit einer anderen
  angefordert. Unter `Connection._lock` wartet niemand auf ein Link-Future.
- **Copy-on-write:** Die Tabellen `_monitors` und `_connections` ersetzt der
  Manager nur unter `_lock` als Ganzes; gelesen werden sie ohne Sperre. So finden
  Link-Threads in ihren Rückrufen Monitore und Verbindungen, ohne je `_lock` zu
  brauchen — API-Threads halten ihn, während sie auf Link-Futures warten.
