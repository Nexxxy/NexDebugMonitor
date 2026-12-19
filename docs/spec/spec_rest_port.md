---
type: spec
topic: api
status: aktuell
teil_von: spec_rest
---

# REST: Port-Freigabe, Flash-Hook und Reset

Teil der REST-Referenz ([[spec_rest]]: Allgemeines, Fehlerformat,
Datenobjekte, [[spec_rest#Port-Zustände]]). Endpunkte zum Freigeben und
Zurückholen des COM-Ports, der Vertrag für Flash-Werkzeuge und der
Board-Reset. Identität, Zuordnung und Besitz der Verbindung:
[[spec_rest_geraete]].

Dies ist der Weg für **eigene** Flash-Werkzeuge (der Aufrufer flasht selbst).
Dass der Daemon ESP-Boards selbst flasht, steht in [[spec_rest_flash]]; während
dieses Flashs (Zustand `flashing`) sind `release` und `acquire` 409
`port_flashing`.

## `POST /api/port/release`

Die Verbindung eines Ports freigeben (z. B. zum Flashen). Ist sie bereits
freigegeben, wird der Lease auf den neuen Timeout gesetzt. Die Freigabe ist
in jedem Zustand einer Verbindung möglich, auch in `connecting` (z. B.
wenn der Port belegt ist) — an festen wie an automatischen Ports
([[spec_rest_geraete#Eine Verbindung je Port]]). Ein Projekt im Zustand
`no_port` (kein wirksamer Port) hat nichts freizugeben: mit `project` ohne
`port` 409 `no_port_configured`.

Angegeben wird **mindestens eins** von Query-Parameter `project` und
Body-Feld `port`; fehlen beide: 400 `invalid_param`. Flash-Werkzeuge kennen
den Port, nicht das Projekt; kennt ein Werkzeug das Projekt (z. B. aus
`.dbgmon.json`), schickt es beides, und der Flash-Schutz greift.

**Request** (Body optional, wenn `project` gegeben ist; sonst mit `port`):

```json
{ "timeout_s": 120, "port": "COM3", "force_flash": false }
```

| Feld | Bedeutung | Standard |
|---|---|---|
| `timeout_s` | Dauer des Lease, 1–3600 | `120` |
| `port` | der freizugebende Port (Vergleich ohne Beachtung der Schreibweise) | mit `project`: der wirksame Port des Projekts ([[spec_rest_geraete#Wirksamer Port eines Projekts]]) |
| `force_flash` | nur mit `project`: ein Board, das nur für andere Projekte eingetragen ist, zusätzlich für das anfragende Projekt eintragen, zuordnen und freigeben ([[spec_rest_geraete#Geräte und Projekte]]). Ohne `project` hat das Feld keine Wirkung. **Nur nach Rückfrage beim Nutzer, nie als Standardweg.** | `false` |

### Mit `project` (Flash-Schutz)

1. Der Port ist `port` aus dem Body, sonst der wirksame Port des
   Projekts. Hat der Port keine Verbindung, ist `released: false`.
2. Ist die Identität der Verbindung `unknown`, ermittelt der Daemon sie
   zuerst (Zustand `identifying`; das Board startet neu, es wird ohnehin
   geflasht). `failed` wiederholt er nicht
   ([[spec_rest_geraete#Identität]]). Eine Verbindung, die schon `released`
   ist, wird nicht identifiziert (der Port ist nicht lesbar): Der Lease
   wird verlängert, und ein Schutz greift nur, wenn die Identität schon
   bekannt ist. Scheitert das Identifizieren mit einem internen Fehler (nicht
   nur „kein ESP32“), gibt der Daemon **ohne Schutz** frei, statt mit 500 zu
   antworten — ein 500 ließe den Flash-Hook den Monitor als „nicht da“
   behandeln und in einen offenen Port flashen.
3. Ist das Gerät für das anfragende Projekt eingetragen, folgt die
   Freigabe ohne Rückfrage — auch wenn es zusätzlich für andere Projekte
   eingetragen ist.
4. Ist die MAC nur für andere Projekte eingetragen: 409 `device_owned` mit
   `held_by`, `projects` und `mac` ([[spec_rest#Fehlerformat]]); nichts wird
   freigegeben.
5. Mit `force_flash: true` trägt der Daemon das Gerät **zusätzlich** für das
   anfragende Projekt ein (die anderen Projekte behalten es), dann folgt die
   Freigabe. War die Verbindung einem anderen Projekt zugeordnet, wechselt
   sie wie bei jeder Zuordnung (`system`-Zeilen in beiden Projekten, das
   alte bekommt `device_left`).
6. Ist die MAC für kein Projekt eingetragen, wird das Gerät für das
   anfragende Projekt eingetragen, dann folgt die Freigabe.
7. Ist die Identität `failed` (kein ESP32), gibt der Daemon ohne Schutz frei.
8. Danach ist die Verbindung in jedem Fall dem anfragenden Projekt
   zugeordnet (`assigned_by` `device` bzw. `flash`), und es ist das letzte
   Projekt der MAC.

### Nur mit `port`

Ohne `project` gibt es keinen Schutz. Freigegeben wird jede Verbindung des
Ports, auch eine automatische, die kein Projekt festlegt. `project` in der
Antwort ist das der Verbindung zugeordnete Projekt, sonst das älteste Projekt
(ohne System-Projekt), das den Port festlegt, sonst das System-Projekt
`Unknown` (dorthin gehen die Zeilen der Verbindung). Hat der Port keine
Verbindung, ist `released: false`.

**Response 200:**

```json
{ "released": true, "project": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "port": "COM3", "mac": "24:0a:c4:12:34:56", "forced": false, "status": { /* Project */ } }
```

- `released: true` — der Port ist geschlossen (die Antwort kommt erst
  danach), `status.state` ist `released`; `port` ist der freigegebene Port,
  mit dem der Flash-Hook danach `acquire` aufruft, `project` die `id` des
  betroffenen Projekts, an die er seine Marker schickt.
- `released: false` — der Port hat keine Verbindung (kein Projekt legt ihn
  fest, und er ist kein vorhandener automatischer Port); der Daemon
  ändert nichts, `project`, `port`, `mac` und `status` sind `null`,
  `forced` ist `false`.
- `mac` ist die Identität der Verbindung zum Zeitpunkt der Freigabe, sonst
  `null`.
- `forced` ist `true`, wenn per `force_flash` eine neue Kombination Gerät ↔
  Projekt eingetragen wurde.

Das Lese-Timeout der Clients beträgt 45 s, weil das Identifizieren (bis
20 s) und das Schließen des Ports zusammen länger dauern können.

**Fehler:** 400 `invalid_param`, 404 `not_found` (unbekanntes `project`),
409 `no_port_configured` (`project` ohne `port`, Projekt ohne Port),
409 `device_owned`, 409 `port_flashing`

## `POST /api/port/acquire`

Freigabe beenden, Port wieder öffnen. Angegeben wird das Projekt
(Query-Parameter `project`, dessen wirksamer Port) oder der Port im Body
`{ "port": "…" }`. Sind beide angegeben, gilt `port`: So bekommt ein Flash
auf einen anderen als den wirksamen Port des Projekts den richtigen Port
zurück. Mit `port` wirkt `acquire` auf jede Verbindung des Ports, auch eine
automatische. Im Zustand `connected`, `standby` oder `connecting` ohne
Wirkung; mit nur `project` und ohne wirksamen Port 409 `no_port_configured`;
mit einem `port` ohne Verbindung 404 `not_found`.

**Response 200:** `Project` — bei `project` das angegebene Projekt, nur mit
`port` das Projekt der Verbindung (wie `project` der `release`-Antwort:
zugeordnet, sonst das älteste festlegende, sonst `Unknown`). Der
Zustand ist danach `connected` (bzw. `standby`, [[spec_rest#Port-Zustände]])
oder, wenn der Port noch belegt ist,
`connecting`.
**Fehler:** 400 `invalid_param`, 404 `not_found`, 409 `no_port_configured`,
409 `port_flashing`

```sh
curl -X POST http://127.0.0.1:3333/api/port/release -H "Content-Type: application/json" -d "{\"timeout_s\":60,\"port\":\"COM3\"}"
# … flashen …
curl -X POST http://127.0.0.1:3333/api/port/acquire -H "Content-Type: application/json" -d "{\"port\":\"COM3\"}"
```

## Flash-Hook (Vertrag für Flash-Werkzeuge)

So bindet ein fremdes Flash-Skript den Monitor ein, **ohne von ihm
abzuhängen**. Ist kein Monitor installiert oder läuft er nicht, verhält
sich das Skript wie ohne Hook.

1. Adresse aus `DBGMON_URL`, sonst `http://127.0.0.1:3333`. Ist
   `DBGMON_URL` gleich `off`, entfallen die Schritte 2 und 4.
2. Vor dem Flashen `POST /api/port/release?project=<id>` (die Projekt-`id`,
   wenn bekannt, z. B. aus `.dbgmon.json`) mit
   `{"port": "<Flash-Port>", "timeout_s": 120}` und **0,5 s
   Verbindungs-Timeout**; das Lese-Timeout beträgt mindestens 45 s. Nur mit
   `project` greift der Flash-Schutz.
   - Antwortet der Daemon mit 409 `device_owned`, ist das Board nur für
     andere Projekte eingetragen: **nicht flashen**, eine Meldung ausgeben
     (Board ist für Projekt(e) X eingetragen) und abbrechen; `force_flash`
     (trägt zusätzlich ein) nur nach Rückfrage beim Nutzer.
   - Antwortet er mit 404 `not_found` (er kennt das Projekt nicht), wiederholt
     der Hook das `release` **einmal ohne `project`**, nur mit dem Port, und
     gibt dazu einen Hinweis aus (ohne Flash-Schutz; das Projekt ist dem
     Daemon mit `dbgmon init` bekannt zu machen).
   - Jeder andere Fehler (keine Verbindung, Timeout, HTTP-Fehler) heißt „kein
     Monitor“: eine Hinweiszeile ausgeben, weitermachen.
3. Flashen.
4. Nur wenn Schritt 2 `released: true` lieferte:
   `POST /api/port/acquire` mit dem Body
   `{"port": "<port aus der release-Antwort>"}` — **immer**, auch wenn das
   Flashen fehlschlug oder abgebrochen wurde. Fehler werden ignoriert.

Bricht das Skript zwischen 2 und 4 ab, holt der Daemon den Port nach
Ablauf des Lease selbst zurück. Der Hook braucht nur HTTP — keine
installierte CLI.

Ergänzungen für Flash-Werkzeuge:

- **Port und Projekt-`id` aus Schritt 2 merken.** `acquire` braucht den Port
  (Body `{"port": …}`, der `port` der `release`-Antwort), die Marker brauchen
  die Projekt-`id` (`?project=<id>`, die `id` aus der `release`-Antwort). Der
  Port der Antwort ist der Port der Verbindung, nicht zwingend der wirksame
  Port des Projekts — so holt der Hook auch bei einem Flash auf einen anderen
  Port den richtigen zurück. Ein `acquire` ohne `project` und ohne `port`
  scheitert mit 400 `invalid_param`, und der Port bliebe bis zum Ablauf des
  Lease freigegeben (Startzeilen des Boards nach dem Flashen fehlen dann in
  der History).
- **Marker (optional):** `POST /api/mark?project=<id>` mit
  `{"text": "flash start"}` vor und `{"text": "flash end rc=<n>"}` nach dem
  Flashen, Fehler ignorieren. Die `id` der Marker-Zeile taugt als `after`,
  um die ersten Zeilen der neuen Firmware zu lesen.
- **Wem gehört die Verbindung eines Ports?** (etwa für einen Hinweis, wenn
  ein eigener serieller Monitor den Port nicht öffnen kann):
  `GET /api/status` liefert `connections[]`; der Port steht in
  `connections[].port`, das zugeordnete Projekt in `connections[].project`,
  der Zustand in `connections[].state` (Vergleich ohne Beachtung der
  Schreibweise). Ein Feld `port` auf oberster Ebene gibt es nicht.

---

## `POST /api/reset`

Board des Projekts (Query-Parameter `project`, **Pflicht**) zurücksetzen:
RTS für 100 ms aktiv (zieht bei ESP32-Boards mit Auto-Reset-Schaltung EN auf
low). Startet über die Boot-Erkennung eine neue Sitzung des Projekts. Steht
das Projekt im Zustand `standby` (die Verbindung ist einem anderen Projekt
zugeordnet bzw. keinem, während mehrere Projekte den Port festlegen,
[[spec_rest#Port-Zustände]]) oder `flashing`, setzt der Daemon nichts zurück:
409 `port_not_connected`.

**Request:** kein Body

**Response 200:** `Project` · **Fehler:** 400 `invalid_param`,
404 `not_found`, 409 `port_not_connected`
