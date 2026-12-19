---
type: howto
topic: betrieb
status: aktuell
teil_von: howto_betrieb
---

# Geräte, Verbindungen und Unknown (CLI und Web-UI)

Teil von [[howto_betrieb]] (Daemon starten, stoppen und ausprobieren). Hier
stehen die Abläufe rund um Boards: welches Board an welchem Port steckt, wie
es einem Projekt zugeordnet wird, was das System-Projekt `Unknown` tut und wie
die Web-UI dabei hilft (Popup, Geräteleiste). Projekte selbst verwalten:
[[howto_betrieb_projekte]]; die Befehle der CLI: [[spec_cli_geraete]].

## Geräte und Verbindungen

Der Daemon hält je COM-Port eine **Verbindung** — für festgelegte Ports und für
jeden Port eines bekannten Board-Chips, der gerade auftaucht (egal ob `COM3`
oder `COM5`) — und erkennt das Board daran
über seine MAC; ein Projekt hat eine Liste solcher Geräte, und dasselbe Board
darf für **mehrere** Projekte eingetragen sein (verschiedene, kompatible
Firmwares auf einem Board). `dbgmon status`
ohne Projektauswahl zeigt deshalb nach der Projekt-Tabelle eine zweite
Tabelle der Verbindungen (`PORT`, `STATE`, `MAC`, `PROJECT`). Ist die MAC noch
unbekannt, steht in `MAC` die Identität (`unknown`, `identifying`, `failed`),
und `PROJECT` ist `-`, solange nichts zugeordnet ist.

```sh
uv run dbgmon devices --all                      # alle Geräte (MAC, Label, Projekte, Port, Chip, zuletzt gesehen)
uv run dbgmon devices -p wetter                  # nur die Geräte, die für ein Projekt eingetragen sind
uv run dbgmon identify --port COM3               # MAC lesen (esptool); das Board startet neu, dauert bis etwa 20 s
uv run dbgmon assign -p wetter --port COM3       # Verbindung dem Projekt zuordnen
uv run dbgmon device set -p wetter 24:0a:c4:12:34:56 --label Wetter
uv run dbgmon device rm -p wetter 24:0a:c4:12:34:56   # Gerät nur aus diesem Projekt austragen
uv run dbgmon device rm 24:0a:c4:12:34:56        # Gerät ganz freigeben (aus allen Projekten)
```

- **Neues Board einstecken:** Der Daemon öffnet den Port sofort, liest aber
  nicht von selbst die MAC (`esptool` würde das Board neu starten). Zugeordnet
  wird es, wie unten beschrieben, über den Boot-Marker der Firmware, eine
  bekannte MAC (nach `identify`) oder von Hand. Zieht man es von einem nicht
  festgelegten Port ab, schließt der Daemon die Verbindung (Zeile „… unplugged“
  im Projekt) und das Projekt hat keinen Port mehr; beim nächsten Einstecken an
  beliebiger Buchse beginnt es von vorn. Festgelegte Ports bleiben offen. Während ein Flash läuft oder ein Port freigegeben ist, öffnet er keine
  neuen Ports.
- **Projekt `Unknown`:** Ein festes System-Projekt nimmt alle Zeilen auf, die
  sich keinem Projekt zuordnen lassen (keine Identität, unbekannte MAC). Es
  lässt sich weder löschen noch umbenennen. Mitlesen:
  `dbgmon tail -p Unknown`.
- **Zeilen aus `Unknown` herausholen:** Sobald die Verbindung einem Projekt
  zugeordnet wird, wandern ihre Zeilen (seit dem Verbindungsbeginn) dorthin —
  `dbgmon assign -p <projekt>` ordnet von Hand zu, `dbgmon identify` liest die
  MAC und ordnet zu, wenn sie für ein Projekt eingetragen ist (das zuletzt
  genutzte), `dbgmon device set` trägt eine unbekannte MAC beim Projekt ein,
  und ein Flash über `dbgmon flash` ordnet das Board dem flashenden Projekt zu.
  Meldet die Firmware ihr Projekt im Boot-Marker (Lib mit `NEXLOG_PROJECT_ID`,
  [[howto_api]]), ordnet der Daemon das Board nach dem Neustart des Boards
  von selbst diesem Projekt zu und trägt die MAC ohne Rückfrage ein — auch
  nach einem Flash auf einem anderen Rechner.
- **Board für ein weiteres Projekt eintragen:** Ist ein Board nur für andere
  Projekte eingetragen, lehnt der Daemon die Zuordnung zu einem neuen Projekt ab
  (Exit 5). Mit `--force` bzw. `--force-flash` trägst du es **zusätzlich** ein;
  es bleibt in seinen bisherigen Projekten. Das gehört **nur nach Rückfrage beim
  Nutzer** (er entscheidet, ob die Firmware zum Board passt); danach gilt die
  Kombination ohne Rückfrage.
- `identify`, `assign` und `device set` brauchen ein Projekt (`-p`, Projekt-Datei);
  `identify --port` und `device rm` kommen ohne aus, `devices` ohne Projekt
  listet alle Geräte. Bei `device rm` zählt nur ein ausdrückliches `-p` (nie
  die Umgebungsvariable oder die Projekt-Datei).
- **Zustand `standby`:** Teilen sich mehrere Projekte einen Port, steht nur das
  Projekt, dem das Board zugeordnet ist, auf `connected`; die übrigen zeigen
  `standby` (auch ein Projekt, dem das Board nicht zugeordnet ist, solange die
  Verbindung einem anderen gehört). Legt nur ein Projekt den Port fest und ist
  das Board noch nicht zugeordnet, ist es `connected`. Ein Projekt ohne festen
  Port ist nie `standby`: Es hat entweder ein zugeordnetes Board
  (`connected`) oder keins (`no_port`). In `standby` sind
  `send` und `reset` gesperrt (Exit 4); `release` und `acquire` gehen.

## Web-UI: Popup, Geräteleiste und Unknown

Die Web-UI bietet dieselben Aktionen wie die Befehle oben ([[arch_ui]]):

- **Popup „Running ESP32 detected“:** Es öffnet sich, sobald ein Board an
  einem Port Ausgaben schickt, aber keinem Projekt zugeordnet ist (immer nur
  eines zur Zeit, mit dem Port im Text). Die Zeilen gehen bis dahin nach
  `Unknown`. Das Dropdown listet alle Projekte außer `Unknown`; legt ein
  Projekt den Port fest, ist es vorgewählt. Escape schließt das Popup nicht —
  entscheide mit einem der Knöpfe:
  - **Select** ordnet die Verbindung dem gewählten Projekt zu (eine bekannte
    MAC trägt es dort ein) und lädt das Projekt; ohne Auswahl bleibt der Knopf
    gesperrt.
  - **Autodetect (ESP32 reset)** liest die MAC per `esptool` (bis etwa 20 s,
    mit Wartehinweis; das Board startet neu). Gehört sie einem Projekt, lädt
    die UI es. Ist die MAC unbekannt, zeigt das Popup sie samt Chip — dann
    wählst du das Projekt und drückst Select. Klappt es nicht („No ESP32 ID:
    …“), bleibt nur Select oder Abort. In beiden Fällen entfällt der
    Autodetect-Knopf.
  - **Abort** verwirft die Frage bis zum Umstecken; die Zeilen bleiben in
    `Unknown`.
- **Geräteleiste** unter der Steuerleiste: „Board“ zeigt, ob das Board am
  Port dem Projekt gehört (`own board`), einem anderen zugeordnet ist (`board
  of project X`, das Projekt steht dann in `standby`), unbekannt ist oder das
  Projekt keinen Port hat (`none`: kein fester Port, kein Board verbunden).
  „Devices“ listet die für das Projekt
  eingetragenen Geräte, bei weiteren Projekten mit „also in: …“; ✎ ändert das
  Label, ✕ trägt das Gerät nach Rückfrage nur aus **diesem** Projekt aus. Die
  Portlisten nennen zu jedem Port, ob der Daemon ihn automatisch öffnet
  („auto“), Board (MAC) und Projekt. In `standby` ist
  Send gesperrt (Punkt grau, hohl).
- **Rückfrage beim Eintragen:** Ist ein Board nur für andere Projekte
  eingetragen (Select, Label ändern, Release), fragt die UI „Board <mac> is
  registered for project(s) X — also register it for project Y?“ und
  wiederholt die Aktion nur bei Ja mit `force` bzw. `force_flash`. Bei Nein
  bleibt alles, wie es ist.
- **Release und Acquire:** Release mit Projekt kann bis zu 45 s dauern (das
  Board wird erst identifiziert); Acquire nach der eigenen Freigabe holt genau
  den freigegebenen Port zurück.
- **Projekt `Unknown`:** Es steht als „⚙ Unknown (system)“ in der Liste, mit
  dem Zusatz „system“. Ändern, Löschen, Port, Baudrate, Apply, Release,
  Acquire, Reset und Senden sind gesperrt; Clear und Marker gehen. Beim Start
  zeigt die UI das erste Projekt außer `Unknown`. Ordnest du eine Verbindung zu,
  meldet die UI „N lines moved to project X“ und nimmt die Zeilen aus der
  Ansicht von `Unknown`.
