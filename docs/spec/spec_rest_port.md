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
Board-Reset.

## `POST /api/port/release`

Port eines Projekts freigeben (z. B. zum Flashen). Ist er bereits
freigegeben, wird der Lease auf den neuen Timeout gesetzt. Die Freigabe ist
in jedem Zustand mit konfiguriertem Port möglich, auch in `connecting` (z. B.
wenn der Port belegt ist). Ein Projekt im Zustand `no_port` hat nichts
freizugeben: mit `project` ohne `port` 409 `no_port_configured`, über `port`
wird es nie gefunden (`released: false`).

Das Projekt wird angegeben **entweder** über den Query-Parameter `project`
**oder** über das Body-Feld `port`. Flash-Werkzeuge kennen den Port, nicht
das Projekt: Mit `port` ohne `project` sucht der Daemon das Projekt, dessen
konfigurierter Port passt (Vergleich ohne Beachtung der Schreibweise) — nach
einer Port-Übernahme ([[spec_rest_projekte#Port-Übernahme (take_over)]]) also
das neue Projekt. Weder `project` noch `port`: 400 `invalid_param`.

**Request** (Body optional, wenn `project` gegeben ist; sonst mit `port`):

```json
{ "timeout_s": 120, "port": "COM3" }
```

| Feld | Bedeutung | Standard |
|---|---|---|
| `timeout_s` | Dauer des Lease, 1–3600 | `120` |
| `port` | ohne `project`: sucht das Projekt mit **genau diesem** Port. Zusammen mit `project`: nur freigeben, wenn dessen konfigurierter Port genau dieser ist | ohne Angabe: immer freigeben |

**Response 200:**

```json
{ "released": true, "project": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33", "status": { /* Project */ } }
```

- `released: true` — der Port ist geschlossen (die Antwort kommt erst
  danach), `status.state` ist `released`; `project` ist die `id` des
  betroffenen Projekts, damit der Flash-Hook danach `acquire` aufrufen kann.
- `released: false` — kein Projekt hat diesen Port konfiguriert (bzw.
  `port` passt nicht zum Port des angegebenen Projekts); der Daemon ändert
  nichts, `project` und `status` sind `null`.

**Fehler:** 400 `invalid_param`, 404 `not_found` (unbekanntes `project`),
409 `no_port_configured` (`project` ohne `port`, Projekt ohne Port)

## `POST /api/port/acquire`

Freigabe beenden, Port des Projekts (Query-Parameter `project`, **Pflicht**)
wieder öffnen. Im Zustand `connected` oder `connecting` ohne Wirkung; im
Zustand `no_port` 409 `no_port_configured`.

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
2. Vor dem Flashen `POST /api/port/release` mit
   `{"port": "<Flash-Port>", "timeout_s": 120}` und **0,5 s
   Verbindungs-Timeout**. Jeder Fehler (keine Verbindung, Timeout,
   HTTP-Fehler) heißt „kein Monitor“: eine Hinweiszeile ausgeben,
   weitermachen.
3. Flashen.
4. Nur wenn Schritt 2 `released: true` lieferte:
   `POST /api/port/acquire?project=<project aus der release-Antwort>` —
   **immer**, auch wenn das Flashen fehlschlug oder abgebrochen wurde.
   Fehler werden ignoriert.

Bricht das Skript zwischen 2 und 4 ab, holt der Daemon den Port nach
Ablauf des Lease selbst zurück. Der Hook braucht nur HTTP — keine
installierte CLI.

Ergänzungen für Flash-Werkzeuge:

- **Projekt-`id` aus Schritt 2 merken.** `release` ist der einzige
  projektbezogene Endpunkt, der ohne `project` auskommt. Jeder weitere Aufruf
  des Hooks — `acquire`, aber auch Marker — braucht `?project=<id>`; ohne ihn
  antwortet der Daemon mit 400 `invalid_param`. Ein `acquire` ohne `project`
  scheitert also immer, und der Port bleibt bis zum Ablauf des Lease
  freigegeben (Startzeilen des Boards nach dem Flashen fehlen dann in der
  History).
- **Marker (optional):** `POST /api/mark?project=<id>` mit
  `{"text": "flash start"}` vor und `{"text": "flash end rc=<n>"}` nach dem
  Flashen, Fehler ignorieren. Die `id` der Marker-Zeile taugt als `after`,
  um die ersten Zeilen der neuen Firmware zu lesen.
- **Welches Projekt hält einen Port?** (etwa für einen Hinweis, wenn ein
  eigener serieller Monitor den Port nicht öffnen kann): `GET /api/status`
  liefert `projects[]`; der Port steht in `projects[].port`, der Zustand in
  `projects[].state` (Vergleich ohne Beachtung der Schreibweise). Ein
  Feld `port` auf oberster Ebene gibt es nicht.

---

## `POST /api/reset`

Board des Projekts (Query-Parameter `project`, **Pflicht**) zurücksetzen:
RTS für 100 ms aktiv (zieht bei ESP32-Boards mit Auto-Reset-Schaltung EN auf
low). Startet über die Boot-Erkennung eine neue Sitzung des Projekts.

**Request:** kein Body

**Response 200:** `Project` · **Fehler:** 400 `invalid_param`,
404 `not_found`, 409 `port_not_connected`
