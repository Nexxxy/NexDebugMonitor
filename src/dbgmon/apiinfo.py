"""Versionsvergleich und Doku-Pfade für den Handshake (``GET /api/handshake``, ``dbgmon handshake``).

Die App-Version (``__version__``, Format ``MAJOR.MINOR.PATCH``) ist zugleich die Version des
REST-/CLI-Vertrags (docs/spec/spec_rest.md); jedes Release erhöht sie. Fremde Projekte geben
beim Handshake die Version an, die sie kennen, und erfahren, ob sie sich geändert hat
(``spec_changed``) und ob die Änderung inkompatibel sein kann (``breaking``: MAJOR verschieden,
oder vor 1.0 — beide MAJOR ``0`` — MINOR verschieden).

Die Doku-Pfade zeigen in den Checkout, aus dem das Paket läuft (``src/dbgmon`` → Repo-Root);
ohne ``docs/`` (z. B. als installiertes Paket) sind sie ``None``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

SERVICE = "debugMonitor"
OPENAPI_PATH = "/openapi.json"
VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)", re.ASCII)  # fullmatch: Client, match: Server-Präfix

Version = tuple[int, int, int]

# Repo-Root des Checkouts: src/dbgmon/apiinfo.py → parents[0] dbgmon, [1] src, [2] Root
REPO_ROOT = Path(__file__).resolve().parents[2]

DOC_FILES = {
    "entry": ("docs", "howto", "howto_api.md"),
    "rest": ("docs", "spec", "spec_rest.md"),
    "cli": ("docs", "spec", "spec_cli.md"),
    "protocol": ("docs", "spec", "spec_protokoll.md"),
}

# Referenz-Kopie der Firmware-Lib (Verzeichnis, unabhängig von docs/) und ihre Spec
LIB_DIR = ("lib", "NexLogMonitor")
LIB_SPEC_FILE = ("docs", "spec", "spec_lib.md")


def parse_version(value: str) -> Version:
    """``"MAJOR.MINOR.PATCH"`` → ``(major, minor, patch)``; anderes Format → ``ValueError``."""
    m = VERSION_RE.fullmatch(value)
    if m is None:
        raise ValueError(f"version must have the form MAJOR.MINOR.PATCH (e.g. 0.2.0): {value!r}")
    return int(m[1]), int(m[2]), int(m[3])


def _leading_version(value: str) -> Version | None:
    """Die ersten drei Zahlen einer (Server-)Version, tolerant gegen Suffixe; sonst ``None``."""
    m = VERSION_RE.match(value)
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def compare(server: str, client: str | None) -> tuple[bool | None, bool | None]:
    """``(spec_changed, breaking)`` der Client-Version gegen die Server-Version.

    Beide ``None`` ohne Client-Version. ``client`` muss das Format haben (``parse_version``);
    ``server`` wird auf seinen ersten drei Zahlen verglichen — fehlen sie, gilt die Version
    als geändert und inkompatibel.
    """
    if client is None:
        return None, None
    c = parse_version(client)
    s = _leading_version(server)
    if s is None:
        return True, True
    breaking = s[0] != c[0] or (s[0] == 0 and s[1] != c[1])
    return s != c, breaking


def docs_paths(root: Path = REPO_ROOT) -> dict[str, Any]:
    """Absolute Doku-Pfade (OS-Format) des Checkouts; fehlende Einträge sind ``None``.

    ``lib`` ist das Verzeichnis der Lib-Referenz (gilt auch ohne ``docs/``), ``lib_spec``
    die Note ``docs/spec/spec_lib.md``.
    """
    has_docs = (root / "docs").is_dir()
    docs: dict[str, Any] = {"root": str(root) if has_docs else None}
    for key, parts in DOC_FILES.items():
        path = root.joinpath(*parts)
        docs[key] = str(path) if has_docs and path.is_file() else None
    lib = root.joinpath(*LIB_DIR)
    docs["lib"] = str(lib) if lib.is_dir() else None
    lib_spec = root.joinpath(*LIB_SPEC_FILE)
    docs["lib_spec"] = str(lib_spec) if has_docs and lib_spec.is_file() else None
    docs["openapi"] = OPENAPI_PATH
    return docs


def handshake(
    client_version: str | None,
    docs: dict[str, Any],
    version: str,
    project: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Antwort von ``GET /api/handshake`` (``client_version`` bereits geprüft).

    ``project`` ist das ``Project``-Objekt (mit ``board``, ``board_owner``, ``devices``), wenn
    der Client ein Projekt angegeben hat, sonst ``None``.
    """
    spec_changed, breaking = compare(version, client_version)
    return {
        "service": SERVICE,
        "version": version,
        "client_version": client_version,
        "spec_changed": spec_changed,
        "breaking": breaking,
        "project": project,
        "docs": docs,
    }
