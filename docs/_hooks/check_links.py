"""Vault-Linter: Wikilinks, Frontmatter, Ist-Stand-Regel und Notengroesse.

Prueft sechs Dinge und meldet sie getrennt:

1. **Links** — jeder `[[ziel]]`, `[[ziel#Ueberschrift]]`, `[[ziel#^block-id]]`
   und jedes Embed `![[ziel]]` zeigt auf eine existierende Note bzw. auf eine
   dort tatsaechlich vorhandene Ueberschrift/Block-ID. Kaputte Links sind ein
   Fehler (Exit 2). Wikilinks in Inline-Code und Codebloecken sind Beispiele
   und werden uebersprungen. Das Archiv wird mitgeprueft (doc-guide 7).
2. **Frontmatter** — jede Note traegt `type` und `status` aus dem
   vereinbarten Vokabular; Nicht-Hubs zusaetzlich ein `topic`. Type und
   Ordner muessen zusammenpassen. Fehler.
3. **Ist-Stand** — in arch/spec sind Datumsangaben ein Fehler (ISO
   `JJJJ-MM-TT` und auch das deutsche `TT.MM.JJJJ`), Altstand-Formulierungen
   eine Warnung mit Fundstelle (doc-guide 1).
4. **Testzahlen** — Testzaehlungen ("11 Tests", "Tests: 11", "+3 Tests",
   "233 -> 225 Unit-Tests", "517 passed") sind in jeder Note ausser
   `archive/` ein Fehler: die Zahl ist beim naechsten Task ohnehin falsch.
5. **Artefakte** — Zeilen in arch/spec, die mit einem Komma oder mit `und**`
   beginnen, sind Reste herausgeloeschter Datumsangaben. Warnung.
6. **Groesse** — Notes ueber MAX_LINES sind nur eine Warnung; sie aendert
   den Exit-Code nicht (nicht jeder lange Text laesst sich sinnvoll teilen).

Einen Orphan-Check gibt es nicht: Der Bestand wird ueber Bases aus dem
Frontmatter erzeugt, eine Note kann also nicht aus dem Index fallen.

Aufruf (aus docs/): python _hooks/check_links.py
Als Claude-Code-SubagentStop-Hook: python docs/_hooks/check_links.py --hook
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

VAULT = Path(__file__).resolve().parents[1]
MAX_LINES = 600  # Richtwert 400 (doc-guide 5), gemeldet wird ab hier

# In Markdown-Tabellen wird der Alias-Pipe als \| escaped - der Backslash
# gehoert nicht zum Anker und darf den Vergleich nicht verfaelschen.
WIKILINK = re.compile(
    r"!?\[\[([^\]|#^]+)(?:#\^([^\]|\\]+)|#([^\]|\\]+))?\\?(?:\|[^\]]*)?\]\]"
)
HEADING = re.compile(r"^#{1,6}\s+(.*?)\s*$")
BLOCKID = re.compile(r"\^([A-Za-z0-9-]+)\s*$")

# Codebloecke und Inline-Code enthalten Beispiel-Links (doc-guide 4), keine
# Vault-Navigation. Sie werden vor der Link-Pruefung entfernt.
CODE_FENCE = re.compile(r"^```.*?^```", re.M | re.S)
CODE_INLINE = re.compile(r"`[^`\n]+`")

# arch/spec beschreiben NUR den Ist-Stand (doc-guide 1). Datumsangaben sind
# dort ein Fehler; Formulierungen, die einen Altstand erzaehlen, eine Warnung
# (sie brauchen Umformulierung, keine mechanische Loeschung).
# Neben dem ISO-Format zaehlt auch das deutsche TT.MM.JJJJ als Datum. Die
# Ziffernzahl ist dort exakt 2-2-4 mit Wortgrenzen, damit Versionsnummern
# ("16.17", "0.7.0") und Zeitangaben ("9.4") nicht anschlagen.
DATUM = re.compile(r"\d{4}-\d{2}-\d{2}|\b\d{2}\.\d{2}\.\d{4}\b")
DATUM_OK = re.compile(r"review-\d{4}-\d{2}-\d{2}")
ALTSTAND = re.compile(
    r"\b(?:bisher|vorher|früher|seither|ursprünglich|urspruenglich|inzwischen|mittlerweile"
    r"|vormals|damals|Vorgeschichte|Seit\s+Schema|gemergt|umbenannt"
    r"|ersetzt\s+(?:die\s+alte|den\s+alten|das\s+alte)|ersatzlos\s+entfallen)\w*",
    re.I,
)
# "ENTFERNT" nur in Grossschreibung (typisch "**ENTFERNT:**") - das
# kleingeschriebene "entfernt" ist normales Deutsch und kein Altstand-Marker.
ALTSTAND_CS = re.compile(r"\bENTFERNT\b")
# Der Altstand-Regex ist rein wortbasiert und trifft auch korrekte Prosa:
# "bisher angeforderte Anzahl" (Laufzeitzaehler), "alte Datei vorher
# geloescht" (Reihenfolge im Schreibvorgang), "ursprünglicher Wert"
# (Feldsemantik). Ob ein Wort Doku-Historie meint oder den Ist-Zustand des
# laufenden Systems, ist Semantik — das entscheidet der Mensch, nicht der Regex.
# Eine so gepruefte Zeile bekommt diesen Marker und wird uebersprungen; in
# Obsidian ist der HTML-Kommentar unsichtbar.
ALTSTAND_OK = re.compile(r"<!--\s*altstand-ok\s*-->")
ISTSTAND_ORDNER = ("arch", "spec")

# Testzahlen sind ueberall verboten (doc-guide 1) - ob die Suite gruen ist,
# sagt der Testlauf, nicht die Doku. Bewusst gross-/kleinschreibungsempfindlich:
# das kleingeschriebene "tests/" ist ein Pfad, kein Zaehler, und
# "`tests/test_x.py` (Felder ...)" darf nicht anschlagen.
# Es gibt keinen Ausnahme-Marker - die Regel kennt keine Ausnahme.
TESTZAHL = re.compile(
    # "11 Tests", "7 neue Tests", "5 Faelle", "+3 Tests", "225 Unit-Tests"
    r"\b\d+\s*(?:(?:neue|neuen|neuer|neues|weitere|weiteren"
    r"|zusätzliche|zusätzlichen|zusaetzliche|zusaetzlichen)\s+)?"
    r"(?:[\w`]+-)*(?:Tests?|Testfälle|Testfaelle|Fälle|Faelle)\b"
    # "Tests: 11", "Tests: +5"
    r"|\bTests?\s*:\s*\+?\s*\d+"
    # "517 passed"
    r"|\b\d+\s+passed\b"
)

# Beim Entfernen von Datumsangaben bleiben Satzreste stehen: eine Zeile, die
# mit einem Komma anfaengt, oder ein "**Zwischen <Datum> und**", von dem nur
# noch " und**" auf eigener Zeile uebrig ist.
ARTEFAKT = re.compile(r"^\s*(?:,|und\*\*)")

VOCAB_TYPE = {"arch", "spec", "decision", "research", "plan", "howto", "review", "meta"}
VOCAB_STATUS = {"aktuell", "aktiv", "abgeschlossen", "eingefroren"}
TYPE_FOLDER = {
    "arch": "arch", "spec": "spec", "decision": "decisions",
    "research": "research", "plan": "plan", "howto": "howto",
}

TRIGGER_AGENTS = ("doc-sync",)
AGENT_KEYS = ("agent_type", "subagent_type", "agent_name", "agent", "name")


def hook_filter() -> bool:
    """True = pruefen. Faellt bei unbekanntem Payload auf 'pruefen' zurueck."""
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return True
    candidates = [payload[k] for k in AGENT_KEYS if isinstance(payload.get(k), str)]
    ti = payload.get("tool_input")
    if isinstance(ti, dict) and isinstance(ti.get("subagent_type"), str):
        candidates.append(ti["subagent_type"])
    if not candidates:
        return True
    return any(any(t in c for t in TRIGGER_AGENTS) for c in candidates)


def parse_frontmatter(text: str) -> dict[str, str]:
    if not text.startswith("---\n"):
        return {}
    try:
        end = text.index("\n---\n", 3)
    except ValueError:
        return {}
    meta = {}
    for line in text[4:end].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip("\"'")
    return meta


def slug_variants(heading: str) -> set[str]:
    """Obsidian matcht Ueberschriften-Anker weitgehend woertlich, toleriert
    aber Gross-/Kleinschreibung. Markup wird fuer den Vergleich entfernt."""
    plain = re.sub(r"[`*_]", "", heading).strip()
    return {heading.lower(), plain.lower()}


def strip_code(text: str) -> str:
    return CODE_INLINE.sub("", CODE_FENCE.sub("", text))


def main() -> int:
    if "--hook" in sys.argv and not hook_filter():
        return 0

    notes: dict[str, Path] = {}
    bases: set[str] = set()
    for p in VAULT.rglob("*.md"):
        parts = p.relative_to(VAULT).parts
        # Punkt-Ordner und Vorlagen sind kein Doku-Bestand.
        if any(part.startswith(".") for part in parts) or parts[0] == "_templates":
            continue
        notes[p.stem] = p
    for p in VAULT.rglob("*.base"):
        bases.add(p.name)
        bases.add(p.stem)

    headings: dict[str, set[str]] = {}
    blockids: dict[str, set[str]] = {}
    for slug, p in notes.items():
        hs, bs = set(), set()
        for line in p.read_text(encoding="utf-8").splitlines():
            m = HEADING.match(line)
            if m:
                hs |= slug_variants(m.group(1))
            b = BLOCKID.search(line)
            if b:
                bs.add(b.group(1))
        headings[slug], blockids[slug] = hs, bs

    broken: list[str] = []
    meta_err: list[str] = []
    oversize: list[str] = []
    datum_err: list[str] = []
    altstand: list[tuple[str, int]] = []
    testzahl: list[str] = []
    artefakt: list[str] = []

    for slug, p in sorted(notes.items()):
        rel = p.relative_to(VAULT).as_posix()
        text = p.read_text(encoding="utf-8")
        lines = text.splitlines()
        teile = p.relative_to(VAULT).parts
        folder = teile[0] if len(teile) > 1 else ""

        # archive/ ist ausgenommen: Archiv-Notes werden inhaltlich nicht
        # fortgeschrieben, ein Schnitt waere reine Beschaeftigung.
        if len(lines) > MAX_LINES and folder != "archive":
            oversize.append(f"{rel}: {len(lines)} Zeilen")

        # --- Testzahlen: ueberall verboten, nur das eingefrorene Archiv bleibt
        # so stehen, wie es war.
        if folder != "archive":
            for i, line in enumerate(lines, 1):
                m_tz = TESTZAHL.search(line)
                if m_tz:
                    testzahl.append(f"{rel}:{i}: {m_tz.group().strip()}")

        # --- Ist-Stand-Regel fuer arch/ und spec/
        if folder in ISTSTAND_ORDNER:
            for i, line in enumerate(lines, 1):
                ohne_ref = DATUM_OK.sub("", line)
                if DATUM.search(ohne_ref):
                    datum_err.append(f"{rel}:{i}: {DATUM.search(ohne_ref).group()}")
                if ARTEFAKT.match(line):
                    artefakt.append(f"{rel}:{i}: {line.strip()[:60]}")
            n_altstand = sum(
                len(ALTSTAND.findall(line)) + len(ALTSTAND_CS.findall(line))
                for line in lines
                if not ALTSTAND_OK.search(line)
            )
            if n_altstand:
                altstand.append((rel, n_altstand))

        # --- Frontmatter
        meta = parse_frontmatter(text)

        if not meta:
            meta_err.append(f"{rel}: kein Frontmatter")
        else:
            t, st = meta.get("type"), meta.get("status")
            if t not in VOCAB_TYPE:
                meta_err.append(f"{rel}: type '{t}' nicht im Vokabular")
            if st not in VOCAB_STATUS:
                meta_err.append(f"{rel}: status '{st}' nicht im Vokabular")
            if meta.get("hub") != "true" and "topic" not in meta and folder != "archive":
                meta_err.append(f"{rel}: kein topic (nur Hubs duerfen ohne)")
            expect = TYPE_FOLDER.get(t or "")
            if expect and folder not in (expect, "archive") and folder != "":
                meta_err.append(f"{rel}: type '{t}' gehoert nach {expect}/, liegt in {folder}/")

        # --- Links (auch im Archiv: kaputte Links werden dort repariert,
        # doc-guide 7)
        for m in WIKILINK.finditer(strip_code(text)):
            target, block, head = m.group(1).strip(), m.group(2), m.group(3)
            if target in bases or target.endswith(".base"):
                continue
            if target not in notes:
                broken.append(f"{rel} -> [[{target}]] (Note fehlt)")
                continue
            if block and block not in blockids[target]:
                broken.append(f"{rel} -> [[{target}#^{block}]] (Block-ID fehlt)")
            elif head and head.lower() not in headings[target]:
                broken.append(f"{rel} -> [[{target}#{head}]] (Ueberschrift fehlt)")

    out = sys.stderr
    if oversize:
        print(f"[check] Hinweis: {len(oversize)} Note(s) ueber {MAX_LINES} Zeilen:", file=out)
        for o in oversize:
            print(f"  {o}", file=out)

    if altstand:
        gesamt = sum(n for _, n in altstand)
        print(f"[check] Hinweis: {gesamt} Altstand-Formulierung(en) in "
              f"{len(altstand)} Note(s) - arch/spec sollen nur den Ist-Stand "
              f"beschreiben (doc-guide 1):", file=out)
        for rel, n in sorted(altstand, key=lambda x: -x[1]):
            print(f"  {rel}: {n}x", file=out)

    if artefakt:
        print(f"[check] Hinweis: {len(artefakt)} Satzrest(e) in arch/spec - Zeile "
              f"beginnt mit Komma oder 'und**', da stand mal ein Datum:", file=out)
        for a in artefakt:
            print(f"  {a}", file=out)

    if testzahl:
        print(f"[check] {len(testzahl)} Testzahl(en) - keine Testzahlen, nirgends "
              f"(doc-guide 1); der Testlauf sagt, ob die Suite gruen ist:", file=out)
        for t in testzahl[:40]:
            print(f"  {t}", file=out)
        if len(testzahl) > 40:
            print(f"  ... und {len(testzahl) - 40} weitere", file=out)

    if datum_err:
        print(f"[check] {len(datum_err)} Datumsangabe(n) in arch/spec "
              f"(nur review-<Datum>-Referenzen sind erlaubt):", file=out)
        for d in datum_err[:20]:
            print(f"  {d}", file=out)

    if meta_err:
        print(f"[check] {len(meta_err)} Frontmatter-Problem(e):", file=out)
        for e in meta_err:
            print(f"  {e}", file=out)

    if broken:
        print(f"[check] {len(broken)} kaputte(r) Link(s):", file=out)
        for b in broken:
            print(f"  {b}", file=out)

    if broken or meta_err or datum_err or testzahl:
        print("[check] Regeln: doc-guide.md", file=out)
        return 2

    # Die ok-Zeile ist die Belohnung fuer einen sauberen Vault: Sie erscheint
    # nur, wenn keine einzige Pruefung etwas zu sagen hatte (doc-guide 8).
    if oversize or altstand or artefakt:
        return 0

    print(f"[check] ok — {len(notes)} Notes, keine kaputten Links, Frontmatter vollstaendig")
    return 0


if __name__ == "__main__":
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
