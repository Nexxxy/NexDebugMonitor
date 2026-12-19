---
type: howto
topic: api
status: aktuell
teil_von: howto_esp32
---

# Firmware-Projekt einrichten, zweiter PC, Board-Wechsel

Teil von [[howto_esp32]] (Mitlesen, Warten und Flashen aus einem
Firmware-Projekt). Hier steht die einmalige Einrichtung: Projekt-Datei
anlegen, dasselbe Projekt auf einem zweiten Rechner einrichten und ein Board,
das vorher zu einem anderen Projekt gehörte. Im Folgenden steht `dbgmon` für
den Aufruf aus [[howto_esp32#Voraussetzungen]].

## 1. Projekt einrichten

Einmalig, im Firmware-Repo, bei laufendem Daemon:

```sh
cd D:\projekte\arduino\ESP32_NodeMCU            # Wurzel des Firmware-Repos
dbgmon init wetter                              # NAME wetter, Board wird an jedem Port gefunden
git add .dbgmon.json
```

`init` legt `.dbgmon.json` im aktuellen Verzeichnis an (ohne `NAME`: mit dem
Namen des Verzeichnisses) und stellt das Projekt im Daemon sicher. Der Port ist
**optional**: Ohne `--port` findet der Daemon das Board an jedem COM-Port
bekannter USB-Seriell-Chips (egal ob `COM3` oder `COM5`) und ordnet es per
Boot-Marker oder eingetragener MAC dem Projekt zu. Mit `--port COM3` legst du
den Port fest (nur im Daemon, nicht in der Datei) — nötig nur, wenn der Daemon
ihn immer halten soll oder dein Chip nicht zu den bekannten gehört. Die Datei
enthält nur `id` und `name`:

```json
{
  "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33",
  "name": "wetter"
}
```

- **Checke die Datei ein.** Sie trägt die Projekt-`id`, die jeder Rechner
  mit eigenem Daemon für dieses Firmware-Projekt verwendet ([[#2. Zweiter PC]]).
  Den COM-Port enthält sie bewusst nicht — er ist je Rechner (und je Buchse)
  verschieden; eine Festlegung steht nur im Daemon.
- **Die `id` entsteht beim ersten `init`** (zufällige UUID) und wird in der
  Datei gespeichert; der Daemon übernimmt sie als `id` des Projekts. Die `id`
  eines vorhandenen Projekts schreibst du stattdessen von Hand in die Datei
  (`dbgmon projects` zeigt sie; `name` ist dessen Name) — `init` stellt dann
  nur noch sicher, dass der Daemon es kennt. Soll ein neues Projekt eine
  vorgegebene `id` bekommen: `dbgmon project add wetter --id <uuid> --port COM3`.
- **`init` ist wiederholbar.** Gibt es das Projekt mit dieser `id` schon,
  bleibt es unverändert (Zeile „Daemon: project already existed“). Gibst du `--port`
  oder `--baud` an, trägt `init` sie beim vorhandenen Projekt nach, z. B.
  einen festen Port: `dbgmon init --port COM5`. Hält ein anderes Projekt
  den Port, siehe [[#3. Board war vorher ein anderes Projekt]]. Ein `NAME`, der vom
  `name` der Datei abweicht, ist ein Fehler (Exit 4); die Datei überschreibt
  `init` nie.
- Läuft der Daemon nicht, legt `init` die Datei trotzdem an, meldet ihren
  Pfad und endet mit Exit 3. Starte den Daemon und führe `dbgmon init` erneut
  aus.

Mit `curl.exe` entspricht dem ein `POST` mit `id` — idempotent: Status `201`,
wenn das Projekt neu entstand, `200` (unverändert), wenn es die `id` schon
gab:

```sh
curl.exe -s -w "\nHTTP %{http_code}\n" -X POST http://127.0.0.1:3333/api/projects -H "Content-Type: application/json" -d "{\"id\":\"6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33\",\"name\":\"wetter\",\"port\":\"COM3\"}"
```

## 2. Zweiter PC

Dasselbe Firmware-Projekt läuft auf einem weiteren Rechner mit eigenem Daemon
und eigener History — nur die Projekt-`id` ist gemeinsam:

1. Klone das Repo; `.dbgmon.json` ist dabei.
2. Starte den Daemon ([[howto_betrieb]]).
3. Führe im Repo `dbgmon init` aus (optional mit `--port COMy`, dem festen
   Port dieses Rechners).

Gibt es auf dem Daemon dieses Rechners noch kein Projekt mit dieser `id` oder
diesem Namen, entsteht es mit der `id` aus der Datei — fertig.

Hat der Daemon schon ein **gleichnamiges Projekt mit anderer `id`** (frühere
Nutzung, oder das Projekt `default` aus der Migration einer älteren
Datenbank), endet `init` mit Exit 4 und der Meldung `name_taken`. Stelle das
vorhandene Projekt auf die `id` aus der Datei um; Zeilen und Sitzungen
bleiben dabei erhalten:

```sh
dbgmon project set wetter --id 6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33
dbgmon project set default --id 6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33 --name wetter   # Projekt „default“ übernehmen
dbgmon init                                     # danach wie gewohnt
```

Das Umschlüsseln öffnet den Port des Projekts neu (neue Sitzung, eine
laufende Freigabe endet); ein offenes `dbgmon tail -f` oder die Web-UI
wechseln selbst auf die neue `id`. Per `curl.exe`:

```sh
curl.exe -s -X PATCH http://127.0.0.1:3333/api/projects/wetter -H "Content-Type: application/json" -d "{\"id\":\"6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33\"}"
```

Die Web-UI zeigt die `id` im Dialog „Edit project <name>“ (Knopf „Copy“); beim
Anlegen kannst du dort eine `id` vorgeben. Die Histories der Rechner
gleichen sich nicht ab.

## 3. Board war vorher ein anderes Projekt

Ein Board wechselt das Firmware-Projekt (neues Repo, eigene `.dbgmon.json`),
der COM-Port bleibt (oder wechselt — das ist egal, der Daemon findet das Board
an jedem Port bekannter Chips). Mehrere Projekte dürfen denselben Port
festlegen; der Daemon öffnet ihn einmal, eine Übernahme gibt es nicht mehr.
Lege das neue Projekt einfach an:

```sh
cd D:\projekte\arduino\<neues-firmware-repo>
dbgmon init                                          # Projekt entsteht neu oder gab es schon
```

Welches Projekt die Zeilen bekommt, entscheidet das Board am Port: Meldet die
Firmware ihr Projekt im Boot-Marker oder ist das Board für ein Projekt
eingetragen, gehen die Zeilen dorthin, sonst ins System-Projekt `Unknown`
(`dbgmon tail -p Unknown`); sie wandern ins Projekt, sobald das Board
zugeordnet wird. Dasselbe Board darf für mehrere Projekte eingetragen sein;
ein neues Projekt braucht dafür einmal die Rückfrage beim Nutzer
(`--force-flash` bzw. `--force`). Ein Flash über `dbgmon flash` ordnet das
Board dem flashenden Projekt zu; ohne Flash geht es per `dbgmon identify` und
`dbgmon assign` bzw. `dbgmon device set` ([[howto_esp32#7. Boards und Geräte]]).
Die Regeln stehen in [[spec_rest_geraete]]. Ältere Anleitungen mit
`--take-over`: Das Flag gibt es nicht mehr.
