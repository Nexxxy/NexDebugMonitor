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

## `POST /api/port/release`

Die Verbindung eines Ports freigeben (z. B. zum Flashen). Ist sie bereits
freigegeben, wird der Lease auf den neuen Timeout gesetzt. Die Freigabe ist
in jedem Zustand mit eingetragenem Port möglich, auch in `connecting` (z. B.
wenn der Port belegt ist). Ein Projekt im Zustand `no_port` hat nichts
freizugeben: mit `project` ohne `port` 409 `no_port_configured`.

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
| `port` | der freizugebende Port (Vergleich ohne Beachtung der Schreibweise) | mit `project`: der eingetragene Port des Projekts |
| `force_flash` | nur mit `project`: ein Board, das einem anderen Projekt gehört, trotzdem dem anfragenden Projekt zuordnen und freigeben. **Nur nach Rückfrage beim Nutzer, nie als Standardweg.** | `false` |

### Mit `project` (Flash-Schutz)

1. Der Port ist `port` aus dem Body, sonst der eingetragene Port des
   Projekts. Trägt kein Projekt den Port ein, ist `released: false`.
2. Ist die Identität der Verbindung `unknown`, ermittelt der Daemon sie
   zuerst (Zustand `identifying`; das Board startet neu, es wird ohnehin
   geflasht). `failed` wiederholt er nicht
   ([[spec_rest_geraete#Identität]]).
3. Gehört die MAC einem anderen Projekt: 409 `device_owned` mit `held_by`
   und `mac`; nichts wird freigegeben.
4. Mit `force_flash: true` wandert das Gerät zum anfragenden Projekt
   (`system`-Zeilen in beiden Projekten, das alte Projekt bekommt
   `device_left`), dann folgt die Freigabe.
5. Ist die MAC unbekannt, wird das Gerät beim anfragenden Projekt
   eingetragen, dann folgt die Freigabe.
6. Ist die Identität `failed` (kein ESP32), gibt der Daemon ohne Schutz frei.
7. Danach ist die Verbindung in jedem Fall dem anfragenden Projekt
   zugeordnet (`assigned_by` `device` bzw. `flash`).

### Nur mit `port`

Ohne `project` gibt es keinen Schutz. `project` in der Antwort ist das der
Verbindung zugeordnete Projekt, sonst das älteste Projekt (ohne
System-Projekt), das den Port einträgt. Trägt kein Projekt den Port ein, ist
`released: false`.

**Response 200:**

```json
{ "released": true, "project": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "port": "COM3", "mac": "24:0a:c4:12:34:56", "forced": false, "status": { /* Project */ } }
```

- `released: true` — der Port ist geschlossen (die Antwort kommt erst
  danach), `status.state` ist `released`; `project` ist die `id` des
  betroffenen Projekts, damit der Flash-Hook danach `acquire` aufrufen kann.
- `released: false` — kein Projekt hat diesen Port eingetragen; der Daemon
  ändert nichts, `project`, `port`, `mac` und `status` sind `null`,
  `forced` ist `false`.
- `mac` ist die Identität der Verbindung zum Zeitpunkt der Freigabe, sonst
  `null`.
- `forced` ist `true`, wenn ein Gerät per `force_flash` umgehängt wurde.

Das Lese-Timeout der Clients beträgt mindestens 30 s, weil das Identifizieren
einige Sekunden dauert.

**Fehler:** 400 `invalid_param`, 404 `not_found` (unbekanntes `project`),
409 `no_port_configured` (`project` ohne `port`, Projekt ohne Port),
409 `device_owned`

## `POST /api/port/acquire`

Freigabe beenden, Port wieder öffnen. Angegeben wird **entweder** das
Projekt (Query-Parameter `project`, dessen eingetragener Port) **oder** der
Port im Body `{ "port": "…" }`. Im Zustand `connected` oder `connecting` ohne
Wirkung; ohne eingetragenen Port 409 `no_port_configured`.

**Response 200:** `Project` — der Zustand ist danach `connected` oder, wenn
der Port noch belegt ist, `connecting`.
**Fehler:** 400 `invalid_param`, 404 `not_found`, 409 `no_port_configured`

```sh
curl -X POST http://127.0.0.1:3333/api/port/release -H "Content-Type: application/json" -d "{\"timeout_s\":60,\"port\":\"COM3\"}"
# … flashen …
curl -X POST "http://127.0.0.1:3333/api/port/acquire?project=6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33"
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
   Verbindungs-Timeout**; das Lese-Timeout beträgt mindestens 30 s. Nur mit
   `project` greift der Flash-Schutz. Antwortet der Daemon mit 409
   `device_owned`, gehört das Board einem anderen Projekt: **nicht flashen**,
   eine Meldung ausgeben (Board gehört Projekt X) und abbrechen;
   `force_flash` nur nach Rückfrage beim Nutzer. Jeder andere Fehler (keine
   Verbindung, Timeout, HTTP-Fehler) heißt „kein Monitor“: eine Hinweiszeile
   ausgeben, weitermachen.
3. Flashen.
4. Nur wenn Schritt 2 `released: true` lieferte:
   `POST /api/port/acquire?project=<project aus der release-Antwort>` —
   **immer**, auch wenn das Flashen fehlschlug oder abgebrochen wurde.
   Fehler werden ignoriert.

Bricht das Skript zwischen 2 und 4 ab, holt der Daemon den Port nach
Ablauf des Lease selbst zurück. Der Hook braucht nur HTTP — keine
installierte CLI.

Ergänzungen für Flash-Werkzeuge:

- **Projekt-`id` aus Schritt 2 merken.** Auch wenn `release` mit `port`
  allein auskommt: Jeder weitere Aufruf des Hooks — `acquire`, aber auch
  Marker — braucht `?project=<id>` (die `id` aus der `release`-Antwort);
  ohne sie antwortet der Daemon mit 400 `invalid_param`. Ein `acquire` ohne
  `project` und ohne `port` scheitert also, und der Port bleibt bis zum
  Ablauf des Lease freigegeben (Startzeilen des Boards nach dem Flashen
  fehlen dann in der History).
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
low). Startet über die Boot-Erkennung eine neue Sitzung des Projekts. Ist die
Verbindung des eingetragenen Ports einem anderen Projekt zugeordnet, ist
die Antwort 409 `device_owned`.

**Request:** kein Body

**Response 200:** `Project` · **Fehler:** 400 `invalid_param`,
404 `not_found`, 409 `port_not_connected`, 409 `device_owned`
