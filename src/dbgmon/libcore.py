"""Kern der Firmware-Lib NexLogMonitor gegen die Referenz prüfen (Vertrag: docs/spec/spec_lib.md).

Die Referenz-Kopie liegt im Checkout unter ``lib/NexLogMonitor``; ``CORE.sha256`` listet die
Kern-Dateien im Format von ``sha256sum`` (``<hash> *<pfad>``, Pfade relativ zum
Lib-Wurzelverzeichnis). ``check()`` vergleicht die Kern-Dateien einer Lib-Kopie mit diesen
Prüfsummen und ändert nichts (``dbgmon lib check``).

Neu erzeugen nach einer Kern-Änderung in der Referenz::

    uv run python -m dbgmon.libcore --update            # Prüfsummen der gelisteten Dateien
    uv run python -m dbgmon.libcore --update FILE ...   # neue Liste der Kern-Dateien
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .apiinfo import LIB_DIR, REPO_ROOT

REFERENCE_DIR = REPO_ROOT.joinpath(*LIB_DIR)
MANIFEST_NAME = "CORE.sha256"

OK = "ok"
DIFFERS = "differs"
MISSING = "missing"

# sha256sum-Zeile: 64 Hex-Zeichen, Leerzeichen, Modus (" " Text, "*" binär), Pfad
_LINE_RE = re.compile(r"(?P<hash>[0-9a-fA-F]{64}) (?P<mode>[ *])(?P<file>.+)")


class LibCheckError(Exception):
    """Prüfung nicht möglich: Pfad fehlt, ist kein Verzeichnis, oder die Referenz fehlt."""


@dataclass(frozen=True)
class CoreEntry:
    file: str  # relativ zum Lib-Wurzelverzeichnis, mit "/"
    sha256: str  # klein geschrieben


@dataclass(frozen=True)
class CheckResult:
    reference: Path
    path: Path
    files: list[tuple[str, str]]  # (Datei, Status)

    @property
    def identical(self) -> bool:
        return all(status == OK for _, status in self.files)

    def to_json(self) -> dict[str, Any]:
        return {
            "reference": str(self.reference),
            "path": str(self.path),
            "files": [{"file": f, "status": s} for f, s in self.files],
            "identical": self.identical,
        }


def _check_rel_path(file: str, where: str) -> str:
    rel = PurePosixPath(file.replace("\\", "/"))
    if rel.is_absolute() or ".." in rel.parts or ":" in file or not rel.parts:
        raise LibCheckError(f"{where}: invalid path {file!r} (must be relative to the lib root)")
    return rel.as_posix()


def parse_manifest(text: str, where: str = MANIFEST_NAME) -> list[CoreEntry]:
    """Inhalt von ``CORE.sha256`` → Einträge; Leerzeilen zählen nicht, andere Zeilen sind Fehler."""
    entries: list[CoreEntry] = []
    for no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        m = _LINE_RE.fullmatch(line.rstrip("\r"))
        if m is None:
            raise LibCheckError(f"{where}:{no}: not a sha256sum line: {line!r}")
        file = _check_rel_path(m["file"], f"{where}:{no}")
        entries.append(CoreEntry(file, m["hash"].lower()))
    if not entries:
        raise LibCheckError(f"{where}: lists no files")
    return entries


def read_manifest(reference: Path = REFERENCE_DIR) -> list[CoreEntry]:
    """Kern-Liste der Referenz; ``LibCheckError``, wenn ``CORE.sha256`` fehlt oder kaputt ist."""
    manifest = reference / MANIFEST_NAME
    try:
        text = manifest.read_bytes().decode("utf-8")
    except FileNotFoundError:
        raise LibCheckError(f"reference manifest not found: {manifest}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise LibCheckError(f"cannot read reference manifest {manifest}: {exc}") from None
    return parse_manifest(text, str(manifest))


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _status(target: Path, sha256: str) -> str:
    if not target.is_file():
        return MISSING
    return OK if file_sha256(target) == sha256 else DIFFERS


def check(path: Path, reference: Path | None = None) -> CheckResult:
    """Kern-Dateien unter ``path`` gegen ``CORE.sha256`` der Referenz prüfen (nur lesend).

    ``reference`` ist das Lib-Wurzelverzeichnis der Referenz, Standard ``REFERENCE_DIR``.
    """
    path = Path(path)
    if not path.exists():
        raise LibCheckError(f"path does not exist: {path}")
    if not path.is_dir():
        raise LibCheckError(f"not a directory: {path}")
    reference = Path(reference if reference is not None else REFERENCE_DIR).resolve()
    entries = read_manifest(reference)
    root = path.resolve()
    files: list[tuple[str, str]] = []
    for entry in entries:
        target = root.joinpath(*entry.file.split("/"))
        files.append((entry.file, _status(target, entry.sha256)))
    return CheckResult(reference=reference, path=root, files=files)


def format_manifest(lib: Path, files: Sequence[str]) -> str:
    """``CORE.sha256``-Inhalt (sha256sum-Binärmodus, LF) für ``files`` unter ``lib``."""
    lines = []
    for file in files:
        rel = _check_rel_path(file, "file list")
        target = lib.joinpath(*rel.split("/"))
        if not target.is_file():
            raise LibCheckError(f"core file not found: {target}")
        lines.append(f"{file_sha256(target)} *{rel}\n")
    return "".join(lines)


def update_manifest(lib: Path = REFERENCE_DIR, files: Sequence[str] | None = None) -> Path:
    """``CORE.sha256`` der Referenz neu schreiben: für ``files`` oder die bisher gelisteten Dateien."""
    if not files:
        files = [e.file for e in read_manifest(lib)]
    manifest = lib / MANIFEST_NAME
    manifest.write_bytes(format_manifest(lib, files).encode("utf-8"))
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    """Pflege-Werkzeug der Referenz: ``python -m dbgmon.libcore --update [FILE ...]``."""
    p = argparse.ArgumentParser(prog="python -m dbgmon.libcore", description=__doc__.splitlines()[0])
    p.add_argument("--update", action="store_true", required=True, help=f"rewrite {MANIFEST_NAME}")
    p.add_argument(
        "files", nargs="*", metavar="FILE", help="core files relative to the lib root (default: as listed)"
    )
    p.add_argument("--lib", type=Path, default=REFERENCE_DIR, help="lib root (default: the reference)")
    args = p.parse_args(argv)
    try:
        manifest = update_manifest(args.lib, args.files)
    except LibCheckError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"written: {manifest}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
