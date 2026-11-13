"""Vergibt Block-IDs an die 9.x-Befunde und generiert den Index in research.md.

Die 9.x-Nummerierung ist projektweit stabil und wird zitiert
(„research_<topic> 9.15"). Damit daraus ein echter, pruefbarer Link wird,
bekommt jeder Befund eine Block-ID `^9-15` am ersten Absatz unter seiner
Ueberschrift. Verlinkt wird dann als [[research_<topic>#^9-15]].

Der Index in research.md zwischen den Markern wird komplett neu erzeugt -
er ist damit kein handgepflegtes Artefakt.

Idempotent: mehrfaches Ausfuehren aendert nichts.
Aufruf (aus docs/): python _hooks/befunde.py [--check]
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

VAULT = Path(__file__).resolve().parents[1]
RESEARCH = VAULT / "research"
HUB = RESEARCH / "research.md"

START = "<!-- BEFUNDE:START -->"
END = "<!-- BEFUNDE:END -->"

# H1 zaehlt mit: beim Schneiden wird die Befund-Ueberschrift zum Titel der
# neuen Note (s. _hooks/split.py).
HEADING = re.compile(r"^#{1,6}\s+9\.(\d+)\s+(.*?)\s*$")
BLOCK_ID = re.compile(r"\s*\^9-\d+\s*$")


def sort_key(nr: str) -> tuple[int, int]:
    return (9, int(nr))


def process(path: Path, apply: bool) -> list[tuple[str, str, str]]:
    """Setzt Block-IDs ans ENDE des ersten Absatzes, liefert [(nr, titel, slug)].

    Obsidian bindet eine Block-ID an den Block, an dessen letzter Zeile sie
    steht. Steht sie am Ende der ersten Zeile eines mehrzeiligen Absatzes,
    greift der Sprung nicht und die ID wird als Text mitgerendert.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    # Alte, moeglicherweise falsch platzierte IDs entfernen
    lines = [
        BLOCK_ID.sub("", line).rstrip() if BLOCK_ID.search(line) else line
        for line in lines
    ]

    found: list[tuple[str, str, str]] = []
    for i, line in enumerate(lines):
        m = HEADING.match(line)
        if not m:
            continue
        nr, title = m.group(1), m.group(2)
        found.append((nr, title, path.stem))

        # erste inhaltliche Zeile nach der Ueberschrift
        j = i + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        if j >= len(lines):
            continue
        if lines[j].lstrip().startswith(("#", "```", "|", ">")):
            continue  # Tabelle/Codeblock/Zitat: keine sinnvolle ID-Position

        # bis zum Ende dieses Blocks laufen (Leerzeile oder neue Struktur)
        k = j
        while (k + 1 < len(lines) and lines[k + 1].strip()
               and not lines[k + 1].lstrip().startswith(("#", "```"))):
            k += 1
        lines[k] = f"{lines[k].rstrip()} ^9-{nr}"

    if apply:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return found


def render_index(entries: list[tuple[str, str, str]]) -> str:
    rows = [
        "| Nr. | Befund | Note |",
        "|---|---|---|",
    ]
    for nr, title, slug in sorted(entries, key=lambda e: sort_key(e[0])):
        # Datums-/Status-Klammern am Titelende kuerzen den Index unnoetig auf.
        short = re.sub(r"\s*\((?:[^()]*\d{4}-\d{2}-\d{2}[^()]*)\)", "", title)
        short = re.sub(r"\s*—\s*✅.*$", " ✅", short).strip()
        rows.append(f"| 9.{nr} | [[{slug}#^9-{nr}\\|{short}]] | [[{slug}]] |")
    return "\n".join(rows)


def main() -> int:
    check = "--check" in sys.argv
    entries: list[tuple[str, str, str]] = []
    for f in sorted(RESEARCH.glob("research_*.md")):
        entries.extend(process(f, apply=not check))

    text = HUB.read_text(encoding="utf-8")
    if START not in text or END not in text:
        print(f"Marker {START}/{END} fehlen in {HUB.name}", file=sys.stderr)
        return 1

    table = render_index(entries)
    new = re.sub(
        re.escape(START) + r".*?" + re.escape(END),
        lambda _: f"{START}\n{table}\n{END}",
        text,
        flags=re.DOTALL,
    )
    changed = new != text
    if not check and changed:
        HUB.write_text(new, encoding="utf-8", newline="\n")

    if not entries:
        print("0 Befunde — naechste freie Nummer: 9.1")
    else:
        nums = sorted(int(n) for n, _, _ in entries)
        dupes = {n for n in nums if nums.count(n) > 1}
        print(f"{len(entries)} Befunde, 9.{nums[0]} bis 9.{nums[-1]} — "
              f"naechste freie Nummer: 9.{nums[-1] + 1}")
        if dupes:
            print(f"WARNUNG doppelte Nummern: {sorted(dupes)}", file=sys.stderr)
        missing = [n for n in range(nums[0], nums[-1] + 1) if n not in nums]
        if missing:
            print(f"Luecken in der Nummerierung: {missing}")
    if check and changed:
        print("Index in research.md ist nicht aktuell", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
