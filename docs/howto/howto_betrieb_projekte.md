---
type: howto
topic: betrieb
status: aktuell
teil_von: howto_betrieb
---

# Projekte verwalten, Projekt-ID, Verlauf löschen, ältere Datenbank

Teil von [[howto_betrieb]] (Daemon starten, stoppen und ausprobieren). Hier
stehen die Abläufe rund um Projekte: anlegen, ändern, Port entfernen, dieselbe
`id` auf mehreren Rechnern, den Verlauf löschen und eine ältere Datenbank
übernehmen. Geräte und Verbindungen eines Projekts stehen in
[[howto_betrieb_geraete]]; die Befehle der CLI in [[spec_cli]].

## Projekte verwalten

Ein Projekt ist ein Board mit eigenen Zeilen und Sitzungen; der Daemon
betreut beliebig viele gleichzeitig. An welchem COM-Port das Board hängt,
spielt keine Rolle: Der Daemon findet es an jedem Port bekannter Chips. Ein
Port am Projekt ist nur eine optionale Festlegung. Die CLI braucht für
projektbezogene Befehle ein Projekt: `-p NAME` (vor oder nach dem Befehl),
sonst die Umgebungsvariable `DBGMON_PROJECT`, sonst die `id` aus der
Projekt-Datei `.dbgmon.json` (ab dem aktuellen Verzeichnis aufwärts gesucht;
sie entsteht mit `dbgmon init`, s. [[howto_esp32]]). Liefert keine Quelle ein
Projekt, nennt der Befehl alle drei und listet die vorhandenen Projekte.

```sh
uv run dbgmon projects                                   # alle Projekte
uv run dbgmon project add wetter --baud 115200           # ohne festen Port: Board wird automatisch gefunden
uv run dbgmon project add wetter --port COM5 --baud 115200   # mit festem Port
uv run dbgmon project set wetter --port COM7             # festen Port ändern (öffnet neu)
uv run dbgmon project set wetter --no-port               # feste Festlegung entfernen
uv run dbgmon project set wetter --name wetterstation    # umbenennen
uv run dbgmon project rm wetterstation                   # löschen, fragt nach
export DBGMON_PROJECT=wetterstation                      # Vorgabe für -p
uv run dbgmon tail -n 20                                 # wirkt auf wetterstation
uv run dbgmon -p default tail -n 20                      # anderes Projekt
uv run dbgmon status                                     # Tabelle aller Projekte
uv run dbgmon status -p wetterstation                    # Felder eines Projekts
```

`dbgmon config` gibt es nicht mehr: Port und Baudrate setzt `project set`
(oder die Web-UI).

### Fester Port: optional, entfernen und teilen

Ein Projekt braucht keinen Port. Ohne festen Port öffnet der Daemon jeden
COM-Port eines bekannten Board-Chips selbst (egal ob `COM3`, `COM4` oder
`COM5`); das Projekt, dem das Board zugeordnet ist, zeigt den Port als seinen
(in `status`/`projects` mit „(auto)“) und ist `connected`. Den Port musst du
nicht merken — wo das Board hängt, weiß der Daemon nur, solange es steckt.
Einen Port legst du nur fest, wenn der Daemon ihn immer halten soll (auch ohne
Board) oder dein USB-Chip nicht zu den bekannten gehört. Ein fest eingetragener
Port bleibt auch dann offen, wenn dort gerade kein Board hängt; vorhandene
Festlegungen aus früheren Versionen bleiben bestehen, bis du sie entfernst.

Mehrere Projekte dürfen denselben COM-Port festlegen; der Daemon öffnet ihn
trotzdem nur einmal. Die Zeilen bekommt das Projekt, dem das Board am Port
zugeordnet ist, sonst das System-Projekt `Unknown`
(`dbgmon tail -p Unknown`). Wie ein Board einem Projekt zugeordnet wird,
steht in [[spec_rest_geraete]]; ein Flash über `dbgmon flash` bzw.
`dbgmon release` mit Projekt ordnet das Board dem flashenden Projekt zu —
ist es nur für andere Projekte eingetragen, lehnt der Daemon die Freigabe ab
(Exit 5, Flash-Schutz; das zusätzliche Eintragen mit `--force-flash` nur nach
Rückfrage beim Nutzer, [[howto_esp32]]). Teilen sich mehrere Projekte den Port,
steht jedes Projekt, dem das Board gerade nicht zugeordnet ist, im Zustand
`standby` ([[howto_betrieb_geraete]]).

- **Festlegung entfernen:** `dbgmon project set <projekt> --no-port` entfernt
  den festen Port. Ist der Port ein bekannter Board-Chip, bleibt er für den
  Daemon offen (automatisch) — sonst schließt er; das Projekt steht dann im
  Zustand `no_port`, bis ihm ein Board zugeordnet ist. Zeilen, Sitzungen
  und Baudrate bleiben. Die laufende Sitzung endet mit dem Grund
  `port_removed`. Hatte das Projekt keinen festen Port, passiert nichts. `--no-port`
  zusammen mit `--port` ist ein Parameterfehler (Exit 4). In der Web-UI
  setzt du im Dialog „Edit project“ die Checkbox „no fixed port (find the
  board automatically)“.

Ein Projekt ohne wirksamen Port (`no_port`: kein fester Port und gerade kein
Board verbunden) kann weder `send`, `reset`, `acquire` noch `release`; stecke
das Board an oder lege einen Port fest.

## Projekt-ID und mehrere Rechner

Jedes Projekt hat eine `id` (UUID); der Daemon erzeugt sie beim Anlegen. Soll
dasselbe Firmware-Projekt auf mehreren PCs (je eigener Daemon) unter
derselben `id` laufen, gibst du sie vor oder stellst ein vorhandenes Projekt
darauf um:

```sh
uv run dbgmon project add wetter --id 6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33 --port COM5
uv run dbgmon project set wetter --id 6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33
```

- `project add --id …` ist idempotent: Gibt es die `id` schon, bleibt das
  Projekt unverändert (Hinweis „project already exists (id …) — unchanged“, Exit 0). Ist der Name
  schon an ein Projekt mit anderer `id` vergeben, endet `add` mit
  `name_taken` und nennt den passenden `project set`-Befehl.
- `project set … --id …` **schlüsselt um**: Projekt, Zeilen und Sitzungen
  wechseln auf die neue `id` und bleiben vollständig erhalten. Der Daemon
  öffnet den Port neu (neue Sitzung, eine Freigabe endet). Eine `id`, die ein
  anderes Projekt hat, ist ein Fehler (`id_taken`). Offene `tail -f` und
  Web-UI folgen der neuen `id`.
- Die `id` muss eine UUID in kanonischer Form sein (8-4-4-4-12 Hex-Ziffern).

Der bequeme Weg ist `dbgmon init` im Firmware-Repo: Es legt `.dbgmon.json`
mit der `id` an, die man einchecken kann. Das Vorgehen auf einem zweiten PC
(Projekt einrichten, gleichnamiges Projekt umschlüsseln) beschreibt
[[howto_esp32]].

In der Web-UI wählst du das Projekt im Dropdown links in der Steuerleiste; die
Knöpfe daneben legen Projekte an, ändern sie oder löschen sie (mit Rückfrage).
Der Dialog hat ein Feld „ID (optional, UUID)“: Beim Anlegen kannst du eine UUID vorgeben (leer:
der Daemon erzeugt eine; gibt es die `id` schon, bleibt das Projekt
unverändert); beim Ändern zeigt es die `id` nur an, der Knopf „Copy“ kopiert sie.
Die Wahl bleibt über ein Neuladen erhalten (`localStorage`) und steht im
Adressfeld als `#project=<name>`; ein Link mit diesem Hash öffnet das Projekt
direkt und hat Vorrang vor der gemerkten Wahl.

## Verlauf löschen (Clear)

Clear löscht **alle** Zeilen und Sitzungen eines Projekts endgültig; die
Sitzungsnummern beginnen danach wieder bei 1. Andere Projekte bleiben
unberührt.

```sh
uv run dbgmon clear -p wetterstation          # fragt nach ([y/N])
uv run dbgmon clear -p wetterstation --yes    # ohne Rückfrage, für Skripte
```

`project rm` und `clear` fragen nur an einem Terminal nach; ohne Terminal
brauchen sie `--yes`, sonst tun sie nichts (Exit 4). Die Rückfrage akzeptiert
nur `y` oder `yes`. In der Web-UI ist es der Knopf „Clear“ in der Steuerleiste (mit Rückfrage); auch andere offene Browser
und ein laufendes `dbgmon tail -f` bekommen es mit.

## Daten einer älteren Datenbank

Eine History-Datenbank aus der Zeit ohne Projekte migriert der Daemon beim
ersten Start selbst: Alles landet im Projekt `default`, mit dem bisherigen Port
und der Baudrate. Eine Sicherungskopie von `history.db` vor dem ersten
Start mit einer neuen Version ist trotzdem ratsam. Soll dieses Projekt die
`id` eines Firmware-Projekts bekommen, schlüssele es um (`dbgmon project set
default --id <uuid> --name <name>`, [[howto_esp32]]).

Dasselbe gilt für eine Datenbank aus der Zeit vor dem Sitzungsfeld
`end_reason` (Schema 2): Der Daemon hebt sie beim ersten Start automatisch auf
Schema 4 (das mit der Tabelle `devices` für Boards je Projekt). **Ein Daemon
einer älteren Version kann eine Schema-4-Datenbank
danach nicht mehr öffnen** und bricht mit „unknown schema version“ ab. Willst
du zur älteren Version zurück, brauchst du eine Sicherungskopie von
`history.db` aus der Zeit vor dem Wechsel.
