---
type: arch
topic: api
status: aktuell
teil_von: arch_api
---

# Projektverwaltung im Daemon

Teil von [[arch_api]]. Ist-Stand: wie `projects.py` die Projektmenge und die
Verbindungen verwaltet; `server.py` ruft nur dessen Methoden auf
(`/api/projects*`, `/api/port/*`, `/api/connections*`, `/api/devices*`).
Der Vertrag steht in
[[spec_rest_projekte]] und [[spec_rest_geraete]]. Wie eine `Connection`
Zeilen zuordnet, steht in [[arch_verbindung_geraete]].

## Aufbau

`ProjectManager` besitzt den gemeinsamen `Store`, je Projekt einen `Monitor`
(auch für das System-Projekt `Unknown`, das immer einen hat und nie einen
Port) und je offenem Port eine `Connection`: je Port, den mindestens ein Projekt
festlegt, und je automatischem Port, den der Port-Wächter öffnet
([[arch_verbindung_geraete#Port-Wächter]]). Er erzeugt die `Monitor` beim Aufbau aus den Projekten des Stores und
startet die Verbindungen erst mit `start()` (Lifespan der App). Ein Projekt
ist über `id` oder `name` ansprechbar (`get`, ohne Beachtung der
Schreibweise); `PATCH` und `DELETE` auf `Unknown` sind `system_project`
(`_check_not_system`).

Abfragen ohne Sperre: `projects()` (`Unknown` zuerst), `monitor(id)`,
`project_ref(id)`, `connection(port)`, `connections()` (nach Port
sortiert), `projects_on_port(port)` (die Projekte, die den Port festlegen),
`project_connection(mon)` und `effective_port(mon)` (wirksamer Port eines
Projekts, [[arch_verbindung_geraete#Wirksamer Port]]), `is_auto_port(info)`.
Die Tabellen dahinter sind copy-on-write
([[arch_verbindung_geraete#Der ProjectManager und die Verbindungen]]).

## Anlegen und Ändern

- **Prüfungen:** Name, Port, Baudrate und eine vorgegebene `id` werden geprüft
  (Namen und Ports von Leerraum befreit; Namen 1–40 Zeichen, ohne
  Steuerzeichen, nicht UUID-förmig; Baudrate positive Ganzzahl; `id` eine
  kanonische UUID, `validate_project_id` über `canonical_uuid`, gespeichert
  kleingeschrieben). Namenskonflikte (ohne Beachtung der Schreibweise)
  liefern `name_taken`, auch für den reservierten Namen `Unknown`; die
  Null-UUID ist `id_taken`. Es gibt keine Prüfung auf einen Port, den schon
  ein anderes Projekt festlegt: Mehrere Projekte dürfen ihn festlegen
  ([[arch_verbindung_geraete]]). Der Port ist optional; er legt nur fest und
  hat keinen Einfluss darauf, ob der Daemon das Board eines Projekts findet.
- **Anlegen:** `create` (`POST` ohne `id`: neue UUID, Status 201) und
  `ensure` (`POST` mit `id`): Gibt es die `id` schon, liefert `ensure` das
  vorhandene Projekt unverändert (Status 200, keine Zeile, kein
  Verbindungsaufbau), sonst legt es das Projekt mit dieser `id` an (201). Die
  übrigen Felder prüft es immer. Eine neue `id` mit vergebenem Namen ist
  `name_taken`; die Meldung nennt die `id` des vorhandenen Projekts und das
  `PATCH` zum Umschlüsseln. Läuft der Daemon, schreibt das neue Projekt
  „Project created, …“, `_sync_connections` öffnet die Verbindung des Ports,
  falls noch keine läuft, und die Baudrate folgt der Baudrate-Regel. Ohne
  festen Port steht das Projekt im Zustand `no_port`, bis ihm eine Verbindung
  zugeordnet ist.
- **Ändern:** `PATCH` ist ein JSON-Merge-Patch: Das Request-Modell merkt sich
  über `model_fields_set`, ob `port` ausdrücklich gesetzt war; `"port": null`
  wird so zu `clear_port=True`, ein fehlendes Feld lässt den Port
  unverändert. Bei `POST` ist `null` wie ein fehlendes Feld. `update` prüft
  alle Felder zuerst und speichert dann in einer Transaktion
  (`Store.update_project`).
- **Folgen einer Port- oder Baudrate-Änderung** (`_apply_config`): Eine reine
  Umbenennung berührt keine Verbindung. Sonst gilt: Das Projekt wird der
  Eintrag, der die Baudrate des Ports bestimmt (`_baud_source`); hatte die
  Verbindung des **alten** Ports eine Sitzung in diesem Projekt (zugeordnet),
  endet sie — beim Entfernen des Ports mit `end_reason` `port_removed`, beim
  Wechsel auf einen anderen Port ohne. Das Projekt schreibt „Port … removed“
  bzw. „Configuration: …“; `_sync_connections` öffnet neue und schließt
  verwaiste Verbindungen (ein Port, den kein Projekt mehr festlegt und der
  nicht automatisch geöffnet wird), danach
  setzt `_sync_port_baud` die Baudrate beider Ports neu (beendet dabei eine
  Freigabe, `end_release`). Weil der Zustand `standby` an der Zahl der Projekte
  am Port hängt ([[arch_verbindung_geraete#Zustand standby]]), veröffentlicht
  `_publish_port_status` bei einer Port-Änderung und beim Anlegen eines Projekts
  mit Port `status` an die übrigen Projekte des alten und des neuen Ports.

## Umschlüsseln, Löschen, Clear

- **Umschlüsseln:** `update` mit einer neuen `id` (`_rekey`, unter der Sperre
  des Managers; eine `id` eines anderen Projekts ist `id_taken`): Unter den
  Sperren aller Verbindungen wird der alte `Monitor` geschlossen, und
  `Store.rekey_project` stellt Projekt, Zeilen, Sitzungen und Geräte-Einträge in einer
  Transaktion um ([[arch_history#Projekte]]; `name`, `port`, `baud` und Port
  entfernen des Aufrufs gelten in derselben Transaktion). Ein neuer `Monitor`
  übernimmt an derselben Stelle der Reihenfolge, die Verbindungen übertragen
  Zuordnung und Sitzungen auf die neue `id` (`project_rekeyed`), und die
  Verbindungen bleiben offen. Läuft der Daemon, beginnt der neue Monitor mit der
  `system`-Zeile „Project ID changed (was …)“. Scheitert die Transaktion, baut
  der Manager den Monitor unter der alten `id` neu auf. Danach geht an die
  Abonnenten der alten `id` das Ereignis `project_deleted` mit
  `{"moved_to": <neue id>}`.
- **Löschen:** Unter den Sperren aller Verbindungen schließt `Monitor.close()`
  den Monitor — danach schreibt er keine Zeilen mehr, und jede Operation darauf
  endet mit `not_found` —, `Store.delete_project` löscht das Projekt samt
  Zeilen und Sitzungen und trägt seine Geräte aus (ein Gerät ohne weiteres
  Projekt wird gelöscht), und die Verbindungen lösen ihre Zuordnung
  (`project_removed`; das Routing fällt auf `Unknown` zurück). Dann schließt
  `_sync_connections` Ports ohne Projekt; eine Verbindung, die dem Projekt
  zugeordnet war und weiterläuft, folgt über `device_changed` dem letzten
  verbleibenden Projekt ihrer MAC. `sync_baud` und ein Statusereignis
  folgen für die übrigen; zuletzt geht `project_deleted` hinaus.
- **Clear:** `ProjectManager.clear` löscht unter den Sperren aller Verbindungen
  Zeilen und Sitzungen (`Store.clear_project`), veröffentlicht `cleared` und
  lässt jede Verbindung ihre Sitzung im Projekt vergessen (`after_clear`,
  [[arch_protokoll#Clear]]). Die erste Verbindung, die dabei eine Sitzung
  `clear` beginnt, schreibt „History cleared“; beginnt keine, meldet der Manager
  nur den Status. Die Antwort trägt die Anzahlen und das `Project`-Objekt.

## Port-Operationen

`release`, `acquire`, `identify`, `assign` und `dismiss` sind Operationen auf
einer `Connection`, die der Manager unter seiner Sperre ausführt
([[arch_verbindung_geraete#Zuordnung]]). `server.py` ruft `release` und
`acquire` über `/api/port/*`: ohne Projekt wird der Port aus dem Body gesucht,
mit Projekt dessen wirksamer Port ([[arch_verbindung_geraete#Wirksamer Port]]);
`acquire` mit beiden nimmt den Port aus dem Body. Ein Port aus dem Body wirkt auf
jede Verbindung, auch eine automatische; das `project` der Antwort ist dann das
zugeordnete bzw. älteste festlegende Projekt, sonst `Unknown`. `release` mit Projekt (nicht `Unknown`) läuft mit Flash-Schutz
(Identifizieren ohne Sperre, dann Prüfen, Zuordnen und Freigeben unter der
Manager- und der Verbindungs-Sperre, bis zu drei Runden;
[[arch_verbindung_geraete#Der ProjectManager und die Verbindungen]]);
`force_flash` aus `ReleaseBody` reicht der Server durch. Ohne Projekt gibt
`release` nur frei. Der Daemon-Flash (`POST /api/flash`, `flash`) nutzt dieselben Runden des
Flash-Schutzes (`_flash_protected_rounds`) mit einer anderen Aktion; er steht
in [[arch_api_flash]]. Solange ein Port geflasht wird, lehnen `release`,
`acquire`, `identify`, `assign`, Port-/Baud-Änderungen (auch auf diesen Port
hin) und das Löschen eines Projekts mit diesem Port mit `port_flashing` ab
(`_refuse_flashing`). Ohne Verbindung für den Port ist
`release` ein `released: false`, `acquire` mit `port` ein 404 `not_found`. `GET
/api/ports` setzt `in_use` (Port offen), `used_by` (Name des zugeordneten
Projekts) und `mac` (bei bekannter Identität) aus der Verbindung des Ports und
`auto` aus `is_auto_port` (die USB-Kennung liefert `port_info` aus
`serial.tools.list_ports`);
`GET /api/status` nennt zusätzlich alle Verbindungen (`connections`).

## Geräte und Verbindungen

Die Endpunkte `/api/connections*` und `/api/devices*` sind daemonweit (kein
`project`-Parameter); `server.py` reicht Body bzw. Pfad an den Manager durch.

- **Verbindungen:** `GET /api/connections` liefert `status()` jeder
  `connections()`. `identify`, `assign` und `dismiss` lösen den `port` über
  `_conn_for` auf (fehlt er: `invalid_param`, ohne Verbindung: `not_found`).
  `identify` läuft im Threadpool und dauert bis etwa 20 s; `assign` löst das
  Projekt über `get` auf (fehlt es im Body: `invalid_param`) und ordnet unter
  der Manager-Sperre zu (Art `select`, `force` aus dem Body). Alle drei
  antworten mit dem `Connection`-Objekt, `identify` mit
  `{identified, message, connection}`. Die Body-Modelle (`PortBody`,
  `AssignBody`) erlauben einen fehlenden Body; die Pflichtfelder prüft der
  Manager.
- **Geräte:** `devices(project)` listet nach dem letzten Projekt, dann `mac`
  (mit `project`: die für dieses Projekt eingetragenen Geräte);
  `device_status` baut das `Device`-Objekt (`projects` mit `added` und
  `last_used`, `project` = das letzte Projekt, `port` aus
  `port_of_mac`, also der Port einer identifizierten Verbindung mit dieser
  MAC). `validate_mac` (über `normalize_mac`) und `validate_label` (Text bis
  `LABEL_MAX` = 40 Zeichen, `None` löscht, `KEEP` lässt es unverändert) werfen
  `invalid_param`. `DeviceBody` merkt sich über `model_fields_set`, ob `label`
  im Body stand (`label_value`): fehlt es, ist es `KEEP`, ein `null` löscht.
- **`put_device`/`delete_device`** laufen unter der Manager-Sperre.
  `put_device` lehnt das System-Projekt ab (`invalid_param`), prüft die
  Einträge der MAC (eine neue Kombination mit schon vorhandenen anderen
  Projekten ist `device_owned` über `device_owned_error`, außer mit `force`),
  schreibt über `Store.upsert_device` und liefert `(Device, angelegt)`; der
  Server setzt daraus 201 bzw. 200. `delete_device(mac, project)` trägt mit
  `project` nur diese Kombination aus, sonst das Gerät ganz; eine unbekannte
  MAC, ein unbekanntes Projekt oder ein Gerät, das für das Projekt nicht
  eingetragen ist, meldet es als `not_found`.
- **`_device_changed(mac, *project_ids)`** (unter der Manager-Sperre, nach
  jeder Änderung): Jede Verbindung ruft `device_changed(mac)` und folgt damit
  dem Store ([[arch_verbindung_geraete#Folgen von Geräteänderungen]]); danach
  veröffentlicht der Monitor jedes betroffenen Projekts seinen Status
  (`publish_status`) — bei `put_device` alle Projekte des Geräts vor der
  Änderung und das angefragte, bei `delete_device` alle Projekte des Geräts, weil sich
  deren `devices` geändert haben.
- **Handshake:** `GET /api/handshake` nimmt den optionalen `project`; der
  Server löst ihn über den Manager auf (unbekannt: 404 `not_found`) und gibt
  `Monitor.status()` an `apiinfo.handshake` weiter ([[arch_api#Versionierung]]).

## Ereignisse

Der Manager hängt sich als Listener an jeden Monitor und veröffentlicht
`(project_id, kind, payload)` mit `kind` `line`, `status`, `cleared`,
`lines_moved` (nur von `Unknown`), `project_deleted` (beim Umschlüsseln mit
`moved_to` im Payload) oder `flash` (der `FlashJob`, aus dem Flash-Thread über
`ProjectManager.publish`, [[arch_api_flash]]). Listener werden im auslösenden Thread aufgerufen und
dürfen nicht blockieren. `connection_changed` meldet `status` an alle Projekte,
die eine Verbindung betrifft: die den Port festlegen, das zugeordnete, das die
Freigabe angefordert hat und übergebene weitere.
