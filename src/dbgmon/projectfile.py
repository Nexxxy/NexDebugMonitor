"""Projekt-``id`` und Projekt-Datei ``.dbgmon.json`` (Vertrag: docs/spec/spec_cli.md).

Ein Firmware-Projekt hält seine Projekt-``id`` in ``.dbgmon.json`` im eigenen Repo, damit
mehrere Rechner (je eigener Daemon) es unter derselben ``id`` führen. Dieses Modul kennt
nur Dateisystem und JSON — keinen Daemon — und braucht nur die Standardbibliothek; es
wird von der CLI und (für ``canonical_uuid``) von der Projektverwaltung genutzt.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

PROJECT_FILE = ".dbgmon.json"

_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def canonical_uuid(value: object) -> str | None:
    """UUID in kanonischer 36-Zeichen-Form (Groß-/Kleinschreibung egal) → kleingeschrieben.

    Alles andere (andere Schreibweisen, Leerraum, kein Text) liefert ``None``.
    """
    if isinstance(value, str) and _UUID_RE.fullmatch(value):
        return value.lower()
    return None


class ProjectFileError(Exception):
    """Projekt-Datei ist nicht lesbar oder ungültig; ``path`` nennt sie."""

    def __init__(self, path: Path, message: str):
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


@dataclass(frozen=True)
class ProjectFile:
    path: Path
    id: str
    name: str


def find_project_file(start: Path | None = None) -> Path | None:
    """Erste ``.dbgmon.json`` ab ``start`` (Standard: aktuelles Verzeichnis) aufwärts bis zur Wurzel."""
    here = (start if start is not None else Path.cwd()).absolute()
    for directory in (here, *here.parents):
        candidate = directory / PROJECT_FILE
        if candidate.is_file():
            return candidate
    return None


def read_project_file(path: Path) -> ProjectFile:
    """Projekt-Datei lesen und prüfen; ``ProjectFileError`` mit Pfad, wenn sie kaputt ist."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProjectFileError(path, f"nicht lesbar ({exc})") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ProjectFileError(path, f"kein gültiges JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise ProjectFileError(path, "muss ein JSON-Objekt mit id und name sein")
    pid = canonical_uuid(data.get("id"))
    if pid is None:
        raise ProjectFileError(path, f"id fehlt oder ist keine UUID: {data.get('id')!r}")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ProjectFileError(path, f"name fehlt oder ist leer: {name!r}")
    return ProjectFile(path=path, id=pid, name=name.strip())


def write_project_file(path: Path, project_id: str, name: str) -> ProjectFile:
    """Projekt-Datei schreiben: UTF-8, eingerückt, LF, Zeilenende am Schluss."""
    pid = canonical_uuid(project_id)
    if pid is None:
        raise ValueError(f"keine UUID: {project_id!r}")
    content = json.dumps({"id": pid, "name": name}, indent=2, ensure_ascii=False) + "\n"
    path.write_text(content, encoding="utf-8", newline="\n")
    return ProjectFile(path=path, id=pid, name=name)


__all__ = [
    "PROJECT_FILE",
    "ProjectFile",
    "ProjectFileError",
    "canonical_uuid",
    "find_project_file",
    "read_project_file",
    "write_project_file",
]
