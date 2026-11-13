"""Schneidet zu grosse Notes entlang ihrer Ueberschriften.

Die Quell-Note bleibt unter ihrem Namen als Subsystem-Hub bestehen (Praeambel
+ Links auf die Teile). Das ist Absicht: alle bestehenden Wikilinks auf den
alten Namen bleiben gueltig und landen auf einer sinnvollen Uebersichtsseite,
statt dass hunderte Links umgebogen werden muessten.

Gruppen werden ueber das Praefix ihrer ersten Ueberschrift adressiert; eine
Gruppe laeuft bis zum Beginn der naechsten. Was vor der ersten Gruppe steht
(Frontmatter, Einleitung), bleibt im Hub. Der Sonder-Slug "__REST__" haengt
eine Gruppe an den Hub an, statt sie auszulagern.

Aufruf (aus docs/): python _hooks/split.py [--dry-run]
"""

from __future__ import annotations

import sys
from pathlib import Path

VAULT = Path(__file__).resolve().parents[1]

# quelle -> [(slug, hub-beschriftung, praefix der ersten ueberschrift), ...]
#
# Beispiel:
#   "arch/arch_server.md": [
#       ("arch_server_api", "HTTP-Schnittstelle", "## 2. API"),
#       ("arch_server_betrieb", "Start und Betrieb", "## 3. Betrieb"),
#   ],
#
# Bereits ausgefuehrte Eintraege werden nach dem Lauf wieder entfernt: die
# Quell-Note ist danach ein Hub ohne die urspruenglichen Ueberschriften, ein
# erneuter Lauf faende sie nicht mehr (SystemExit). SPLITS listet daher immer
# nur die noch ausstehenden Schnitte.
SPLITS: dict[str, list[tuple[str, str, str]]] = {
}


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.index("\n---\n", 3)
    meta = {}
    for line in text[4:end].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, text[end + 5:]


def render_frontmatter(meta: dict[str, str]) -> str:
    order = ["type", "topic", "status", "hub", "archiviert", "teil_von"]
    lines = ["---"]
    for k in order:
        if k in meta:
            lines.append(f"{k}: {meta[k]}")
    lines.append("---")
    return "\n".join(lines) + "\n\n"


def split_file(src_rel: str, groups: list, dry: bool) -> list[str]:
    src = VAULT / src_rel
    meta, body = parse_frontmatter(src.read_text(encoding="utf-8"))
    lines = body.splitlines()

    # Startzeile jeder Gruppe finden
    starts: list[tuple[int, str, str]] = []
    for slug, label, prefix in groups:
        idx = next(
            (i for i, line in enumerate(lines) if line.startswith(prefix)), None
        )
        if idx is None:
            raise SystemExit(f"{src_rel}: Ueberschrift '{prefix}' nicht gefunden")
        starts.append((idx, slug, label))
    starts.sort()

    preamble = lines[:starts[0][0]]
    made: list[str] = []
    hub_links: list[tuple[str, str]] = []

    for n, (idx, slug, label) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        chunk = lines[idx:end]

        if slug == "__REST__":
            preamble += ["", *chunk]  # bleibt im Hub
            continue

        part_meta = {k: v for k, v in meta.items() if k in ("type", "topic", "status")}
        part_meta["teil_von"] = src.stem
        title = chunk[0].lstrip("#").strip()
        out = render_frontmatter(part_meta) + f"# {title}\n\n" + "\n".join(chunk[1:]).strip() + "\n"
        dest = src.parent / f"{slug}.md"
        if not dry:
            dest.write_text(out, encoding="utf-8", newline="\n")
        made.append(f"{dest.relative_to(VAULT).as_posix()} ({len(chunk)} Z.)")
        hub_links.append((slug, label))

    meta["hub"] = "true"
    hub = render_frontmatter(meta) + "\n".join(preamble).strip() + "\n"
    hub += "\n## Teil-Notes\n\n"
    for slug, label in hub_links:
        hub += f"- [[{slug}]] — {label}\n"
    if not dry:
        src.write_text(hub, encoding="utf-8", newline="\n")
    made.append(f"{src_rel} -> Hub ({len(hub.splitlines())} Z.)")
    return made


def main() -> int:
    dry = "--dry-run" in sys.argv
    if not SPLITS:
        print("Keine Schnitte deklariert (SPLITS ist leer).")
        return 0
    for src_rel, groups in SPLITS.items():
        print(f"\n{src_rel}")
        for line in split_file(src_rel, groups, dry):
            print(f"  {line}")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
