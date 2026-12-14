"""SQLite-History: Projekte, Zeilen, Sitzungen, Geräte.

Alle Projekte teilen sich eine Datei. Die Zeilen-``id`` ist global (eine
AUTOINCREMENT-Folge über alle Projekte); Sitzungsnummern zählen je Projekt ab 1.

Geräte (Tabelle ``devices``) sind Boards, identifiziert über ihre normalisierte MAC
(``aa:bb:cc:dd:ee:ff``). Für welche Projekte ein Gerät eingetragen ist, steht in
``device_projects`` (eine Zeile je Kombination, mit ``added`` und ``last_used``); ein Gerät
hat immer mindestens einen Eintrag. Das **letzte Projekt** ist der Eintrag mit dem
jüngsten ``last_used``. Löschen eines Projekts trägt seine Geräte aus (ein Gerät ohne
weitere Einträge wird gelöscht), Umschlüsseln nimmt die Einträge mit, ``clear`` lässt sie
unberührt. Die Schreibverbindung prüft Fremdschlüssel (``PRAGMA foreign_keys``).

Schreibzugriffe laufen über eine Verbindung unter einer Sperre (Lese-Threads der Ports,
API-Threads). Lesezugriffe öffnen je Abfrage eine eigene Verbindung; im WAL-Modus
blockieren sie den Schreiber nicht.

Schema-Version über ``PRAGMA user_version``: 0 mit Tabelle ``lines`` ist der Stand vor
den Projekten (v1), 2 der Stand ohne ``sessions.end_reason``, 3 der Stand ohne
``devices``, 4 der Stand mit genau einem Projekt je Gerät (``devices.project_id``); alle
werden beim Öffnen in einer Transaktion auf die aktuelle Version (5) gebracht. v4 → v5:
jedes Gerät bekommt einen Eintrag für sein bisheriges Projekt (``added`` = ``first_seen``,
``last_used`` = ``last_seen``).

System-Projekt ``Unknown`` (``UNKNOWN_ID``, ``UNKNOWN_NAME``): ein Datensatz, den das
Öffnen anlegt, falls er fehlt (kein Schema-Wechsel). Dabei wird einmalig aufgeräumt: Ein
Projekt, das schon die Null-UUID trägt, aber nicht ``Unknown`` heißt, bekommt eine neue
UUID4 (samt Zeilen, Sitzungen, Geräten); ein Projekt namens ``Unknown`` (ohne Beachtung
der Schreibweise) heißt danach ``Unknown-1`` bzw. die nächste freie Nummer.
``list_projects`` liefert es zuerst. Name und ``id`` sind reserviert
(``sqlite3.IntegrityError`` wie bei vergebenem Namen bzw. vergebener ``id``); das Projekt
selbst lässt sich nicht ändern, umschlüsseln oder löschen (``SystemProjectError``) —
``clear_project`` und Zeilen/Sitzungen sind erlaubt.

Sitzungen je Verbindung: In ein Projekt können mehrere Verbindungen (Ports) gleichzeitig
schreiben. ``start_session`` beendet deshalb nur die offenen Sitzungen des Projekts mit
demselben Port (ohne Beachtung der Schreibweise) sowie solche ohne Port; eine Sitzung ohne
Port beendet alle offenen Sitzungen des Projekts. Die Nummern zählen je Projekt weiter
(höchste + 1). ``add_line``, ``end_session`` und ``set_boot_reason`` nehmen eine
ausdrückliche Sitzungsnummer an; ohne sie gilt die zuletzt begonnene Sitzung
(``current_session``). ``move_lines`` verschiebt die Zeilen ganzer Sitzungen in einer
Transaktion in ein anderes Projekt (nachträgliche Zuordnung aus ``Unknown``).
"""

from __future__ import annotations

import functools
import os
import re
import sqlite3
import threading
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from .identify import normalize_mac
from .parser import ALL_LEVELS

SOURCES = ("device", "host", "system")

SCHEMA_VERSION = 5
DEFAULT_BAUD = 115200
DEFAULT_PROJECT = "default"

# Sitzungsende ohne Nachfolge-Sitzung (Feld ``end_reason``)
END_PORT_REMOVED = "port_removed"
END_DEVICE_LEFT = "device_left"

# System-Projekt für alles, was keinem Projekt zugeordnet ist
UNKNOWN_ID = "00000000-0000-0000-0000-000000000000"
UNKNOWN_NAME = "Unknown"

REASON_ASSIGN = "assign"


class _Keep(Enum):
    KEEP = "keep"


KEEP = _Keep.KEEP
"""Platzhalter für „Feld unverändert lassen“ (im Unterschied zu ``None`` = auf NULL setzen)."""


class _Latest(Enum):
    LATEST = "latest"


LATEST = _Latest.LATEST
"""``add_line(session=LATEST)``: die zuletzt begonnene Sitzung des Projekts (``None`` = keine)."""

_DEVICES_TABLE = """
CREATE TABLE devices (
    mac        TEXT PRIMARY KEY,
    label      TEXT,
    chip       TEXT,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL
)
"""

_DEVICE_PROJECTS_TABLE = """
CREATE TABLE device_projects (
    mac        TEXT NOT NULL REFERENCES devices(mac) ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES projects(id) ON UPDATE CASCADE ON DELETE CASCADE,
    added      TEXT NOT NULL,
    last_used  TEXT NOT NULL,
    PRIMARY KEY (mac, project_id)
)
"""

_DEVICES_INDEX = "CREATE INDEX device_projects_project ON device_projects(project_id, mac)"

_TABLES = f"""
CREATE TABLE projects (
    id      TEXT PRIMARY KEY,
    name    TEXT NOT NULL UNIQUE COLLATE NOCASE,
    port    TEXT,
    baud    INTEGER NOT NULL DEFAULT {DEFAULT_BAUD},
    created TEXT NOT NULL
);
CREATE TABLE lines (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    project   TEXT    NOT NULL,
    ts        TEXT    NOT NULL,
    ts_epoch  REAL    NOT NULL,
    session   INTEGER,
    source    TEXT    NOT NULL,
    level     TEXT    NOT NULL,
    device_ms INTEGER,
    text      TEXT    NOT NULL,
    raw       TEXT    NOT NULL,
    partial   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE sessions (
    project     TEXT    NOT NULL,
    session     INTEGER NOT NULL,
    start       TEXT    NOT NULL,
    "end"       TEXT,
    reason      TEXT    NOT NULL,
    boot_reason TEXT,
    port        TEXT,
    first_id    INTEGER,
    last_id     INTEGER,
    n_debug     INTEGER NOT NULL DEFAULT 0,
    n_info      INTEGER NOT NULL DEFAULT 0,
    n_warn      INTEGER NOT NULL DEFAULT 0,
    n_error     INTEGER NOT NULL DEFAULT 0,
    n_raw       INTEGER NOT NULL DEFAULT 0,
    end_reason  TEXT,
    PRIMARY KEY (project, session)
);
{_DEVICES_TABLE};
{_DEVICE_PROJECTS_TABLE}
"""

_INDEXES = f"""
CREATE INDEX lines_project ON lines(project, id);
CREATE INDEX lines_session ON lines(project, session, id);
CREATE INDEX lines_ts ON lines(ts_epoch);
{_DEVICES_INDEX}
"""

_LINE_COLS = "id, ts, session, source, level, device_ms, text, raw, partial"
_LINE_DATA_COLS = "ts, ts_epoch, session, source, level, device_ms, text, raw, partial"
_INSERT_LINE = f"INSERT INTO lines (project, {_LINE_DATA_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
_SESSION_DATA_COLS = (
    'session, start, "end", reason, boot_reason, port, first_id, last_id,'
    " n_debug, n_info, n_warn, n_error, n_raw"
)
_PROJECT_COLS = "id, name, port, baud, created"
_DEVICE_COLS = "mac, label, chip, first_seen, last_seen"
# Einträge eines Geräts: das letzte Projekt zuerst (bei gleichem last_used der jüngere Eintrag)
_ENTRY_ORDER = "ORDER BY last_used DESC, rowid DESC"
_ENTRY_COLS = "mac, project_id, added, last_used"
_DELETE_ORPHAN_DEVICES = "DELETE FROM devices WHERE mac NOT IN (SELECT mac FROM device_projects)"


class SchemaError(Exception):
    """Die Datenbank hat eine unbekannte (neuere) Schema-Version."""


class SystemProjectError(Exception):
    """Das System-Projekt ``Unknown`` lässt sich nicht ändern, umschlüsseln oder löschen."""


def is_reserved_name(name: str | None) -> bool:
    """``True`` für den Namen des System-Projekts (ohne Beachtung der Schreibweise)."""
    return name is not None and name.strip().casefold() == UNKNOWN_NAME.casefold()


def _check_reserved(name: str | None = None, project_id: str | None = None) -> None:
    """Reservierten Namen bzw. die Null-UUID abweisen — wie ein vergebener Name bzw. ``id``."""
    if is_reserved_name(name):
        raise sqlite3.IntegrityError("UNIQUE constraint failed: projects.name (reserved name Unknown)")
    if project_id is not None and project_id.lower() == UNKNOWN_ID:
        raise sqlite3.IntegrityError("UNIQUE constraint failed: projects.id (reserved id of Unknown)")


def _check_not_system(project: str) -> None:
    if project == UNKNOWN_ID:
        raise SystemProjectError(f"{UNKNOWN_NAME} is the system project and cannot be changed")


def default_db_path() -> Path:
    """``DBGMON_DB``, sonst ``%LOCALAPPDATA%\\dbgmon\\history.db``."""
    env = os.environ.get("DBGMON_DB")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "dbgmon" / "history.db"


def now_local() -> datetime:
    return datetime.now().astimezone()


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="milliseconds")


def parse_iso(value: str) -> datetime:
    """ISO 8601 lesen; ohne Offset gilt die lokale Zeitzone."""
    dt = datetime.fromisoformat(value.strip())
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


@functools.lru_cache(maxsize=64)
def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def _regexp(pattern: str, value: str | None) -> bool:
    return value is not None and _compile(pattern).search(value) is not None


@dataclass
class LineFilter:
    """Filter für Zeilenabfragen (Semantik nach spec_rest ``/api/lines``).

    ``project`` ist die Projekt-``id``; ``None`` heißt alle Projekte (nur intern/Tests).
    """

    project: str | None = None
    after: int | None = None
    before: int | None = None
    since: float | None = None  # Epoch-Sekunden, inklusiv
    until: float | None = None  # Epoch-Sekunden, exklusiv
    session: int | None = None
    levels: Sequence[str] | None = None
    sources: Sequence[str] | None = None
    grep: str | None = None  # Python-Regex auf ``text``

    def where(self) -> tuple[str, list[Any]]:
        cond: list[str] = []
        args: list[Any] = []
        if self.project is not None:
            cond.append("project = ?")
            args.append(self.project)
        if self.after is not None:
            cond.append("id > ?")
            args.append(self.after)
        if self.before is not None:
            cond.append("id < ?")
            args.append(self.before)
        if self.since is not None:
            cond.append("ts_epoch >= ?")
            args.append(self.since)
        if self.until is not None:
            cond.append("ts_epoch < ?")
            args.append(self.until)
        if self.session is not None:
            cond.append("session = ?")
            args.append(self.session)
        if self.levels is not None:
            cond.append(f"level IN ({','.join('?' * len(self.levels))})")
            args.extend(self.levels)
        if self.sources is not None:
            cond.append(f"source IN ({','.join('?' * len(self.sources))})")
            args.extend(self.sources)
        if self.grep is not None:
            cond.append("text REGEXP ?")
            args.append(self.grep)
        return (" AND ".join(cond) if cond else "1"), args


def _row_to_line(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "id": row[0],
        "ts": row[1],
        "session": row[2],
        "source": row[3],
        "level": row[4],
        "device_ms": row[5],
        "text": row[6],
        "raw": row[7],
        "partial": bool(row[8]),
    }


def _row_to_session(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "session": row["session"],
        "start": row["start"],
        "end": row["end"],
        "end_reason": row["end_reason"],
        "reason": row["reason"],
        "boot_reason": row["boot_reason"],
        "port": row["port"],
        "first_id": row["first_id"],
        "last_id": row["last_id"],
        "counts": {lvl: row[f"n_{lvl}"] for lvl in ALL_LEVELS},
    }


def _row_to_project(row: Sequence[Any]) -> dict[str, Any]:
    return {"id": row[0], "name": row[1], "port": row[2], "baud": row[3], "created": row[4]}


def _row_to_device(row: Sequence[Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Gerät mit seinen Einträgen (``projects``, das letzte Projekt zuerst); ``project_id``
    ist das letzte Projekt (``None`` nur, falls ein Gerät keinen Eintrag hat)."""
    keys = ("mac", "label", "chip", "first_seen", "last_seen")
    device = dict(zip(keys, row, strict=True))
    device["projects"] = entries
    device["project_id"] = entries[0]["project_id"] if entries else None
    return device


def _entries_by_mac(rows: Sequence[Sequence[Any]]) -> dict[str, list[dict[str, Any]]]:
    """Zeilen ``(mac, project_id, added, last_used)`` (schon sortiert) je MAC gruppieren."""
    out: dict[str, list[dict[str, Any]]] = {}
    for mac, project_id, added, last_used in rows:
        out.setdefault(mac, []).append({"project_id": project_id, "added": added, "last_used": last_used})
    return out


def _project_fields(
    name: str | None, port: str | None, baud: int | None, clear_port: bool
) -> dict[str, Any]:
    """Zu ändernde Projektspalten: ``None`` heißt unverändert, ``clear_port`` setzt ``port = NULL``."""
    given = (("name", name), ("port", port), ("baud", baud))
    fields: dict[str, Any] = {k: v for k, v in given if v is not None}
    if clear_port:
        fields["port"] = None
    return fields


def _statements(script: str) -> list[str]:
    return [s.strip() for s in script.split(";") if s.strip()]


class Store:
    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = self._connect()
        try:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._ensure_schema()
            self._ensure_unknown()
            self._last_id: int = self._load_last_id()
            rows = self._db.execute("SELECT project, MAX(session) FROM sessions GROUP BY project").fetchall()
            self._sessions: dict[str, int] = dict(rows)
        except BaseException:
            self._db.close()
            raise

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        conn.create_function("REGEXP", 2, _regexp, deterministic=True)
        return conn

    @contextmanager
    def _reader(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ------------------------------------------------------------------ Schema

    def _ensure_schema(self) -> None:
        """Frische DB anlegen bzw. v1–v4 migrieren — jeweils in einer Transaktion, idempotent."""
        db = self._db
        db.execute("BEGIN IMMEDIATE")
        try:
            found = version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                if self._has_table("lines"):
                    self._migrate_v1()
                else:
                    for stmt in _statements(_TABLES) + _statements(_INDEXES):
                        db.execute(stmt)
                version = SCHEMA_VERSION
            if version == 2:  # v2 → v3: Sitzungsende ohne Nachfolgerin
                db.execute("ALTER TABLE sessions ADD COLUMN end_reason TEXT")
                version = 3
            if version == 3:  # v3 → v5: Geräte (Boards per MAC) samt Projekt-Einträgen
                db.execute(_DEVICES_TABLE)
                db.execute(_DEVICE_PROJECTS_TABLE)
                db.execute(_DEVICES_INDEX)
                version = SCHEMA_VERSION
            if version == 4:  # v4 → v5: ein Gerät kann für mehrere Projekte eingetragen sein
                self._migrate_v4()
                version = SCHEMA_VERSION
            if version != SCHEMA_VERSION:
                raise SchemaError(
                    f"{self.path}: unknown schema version {found} (expected {SCHEMA_VERSION})"
                )
            if found != SCHEMA_VERSION:
                db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            db.commit()
        except BaseException:
            db.rollback()
            raise

    def _ensure_unknown(self) -> None:
        """System-Projekt ``Unknown`` anlegen, falls es fehlt — eine Transaktion, idempotent.

        Vorher einmalig aufräumen: ein Projekt mit der Null-UUID, das nicht ``Unknown``
        heißt, bekommt eine neue UUID4; ein Projekt namens ``Unknown`` (ohne Beachtung der
        Schreibweise) wird in ``Unknown-<n>`` (kleinstes freies ``n`` ab 1) umbenannt.
        """
        db = self._db
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT name FROM projects WHERE id = ?", (UNKNOWN_ID,)).fetchone()
            if row is not None and row[0] != UNKNOWN_NAME:
                new_id = str(uuid.uuid4())
                db.execute("UPDATE projects SET id = ? WHERE id = ?", (new_id, UNKNOWN_ID))
                self._move_project_rows(UNKNOWN_ID, new_id)
                row = None
            if row is None:
                names = [r[0] for r in db.execute("SELECT name FROM projects").fetchall()]
                taken = {n.casefold() for n in names}
                for name in names:
                    if is_reserved_name(name):
                        n = 1
                        while f"{UNKNOWN_NAME}-{n}".casefold() in taken:
                            n += 1
                        new_name = f"{UNKNOWN_NAME}-{n}"
                        taken.add(new_name.casefold())
                        db.execute("UPDATE projects SET name = ? WHERE name = ?", (new_name, name))
                db.execute(
                    f"INSERT INTO projects ({_PROJECT_COLS}) VALUES (?, ?, NULL, ?, ?)",
                    (UNKNOWN_ID, UNKNOWN_NAME, DEFAULT_BAUD, iso(now_local())),
                )
            db.commit()
        except BaseException:
            db.rollback()
            raise

    def _move_project_rows(self, old_id: str, new_id: str) -> None:
        """Zeilen, Sitzungen und Geräte-Einträge auf die neue Projekt-``id`` umhängen, nachdem
        der Projekt-Datensatz sie bekommen hat (Transaktion des Aufrufers)."""
        db = self._db
        db.execute("UPDATE lines SET project = ? WHERE project = ?", (new_id, old_id))
        db.execute("UPDATE sessions SET project = ? WHERE project = ?", (new_id, old_id))
        # ON UPDATE CASCADE hat die Einträge schon umgehängt; explizit, falls die
        # Fremdschlüsselprüfung einmal aus ist
        db.execute("UPDATE device_projects SET project_id = ? WHERE project_id = ?", (new_id, old_id))

    def _has_table(self, name: str) -> bool:
        row = self._db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,))
        return row.fetchone() is not None

    def _migrate_v1(self) -> None:
        """v1 (ohne Projekte) → aktuelles Schema: alles gehört danach dem Projekt ``default``.

        Port und Baudrate kommen aus der Tabelle ``config``, die danach entfällt. Läuft
        innerhalb der Transaktion von ``_ensure_schema``.
        """
        db = self._db
        config: dict[str, Any] = {}
        if self._has_table("config"):
            config = dict(db.execute("SELECT key, value FROM config").fetchall())
        port = config.get("port") or None
        try:
            baud = int(config.get("baud") or DEFAULT_BAUD)
        except ValueError:
            baud = DEFAULT_BAUD
        if baud <= 0:
            baud = DEFAULT_BAUD
        row = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'lines'").fetchone()
        seq = row[0] if row else 0

        db.execute("DROP INDEX IF EXISTS lines_session")
        db.execute("DROP INDEX IF EXISTS lines_ts")
        db.execute("ALTER TABLE lines RENAME TO lines_v1")
        if self._has_table("sessions"):
            db.execute("ALTER TABLE sessions RENAME TO sessions_v1")
        for stmt in _statements(_TABLES):
            db.execute(stmt)

        pid = str(uuid.uuid4())
        db.execute(
            f"INSERT INTO projects ({_PROJECT_COLS}) VALUES (?, ?, ?, ?, ?)",
            (pid, DEFAULT_PROJECT, port, baud, iso(now_local())),
        )
        db.execute(
            f"INSERT INTO lines (id, project, {_LINE_DATA_COLS})"
            f" SELECT id, ?, {_LINE_DATA_COLS} FROM lines_v1 ORDER BY id",
            (pid,),
        )
        if self._has_table("sessions_v1"):
            db.execute(
                f"INSERT INTO sessions (project, {_SESSION_DATA_COLS})"
                f" SELECT ?, {_SESSION_DATA_COLS} FROM sessions_v1",
                (pid,),
            )
            db.execute("DROP TABLE sessions_v1")
        db.execute("DROP TABLE lines_v1")
        db.execute("DROP TABLE IF EXISTS config")
        # die id-Folge läuft weiter, auch wenn die höchsten Zeilen schon fehlten
        if db.execute("SELECT 1 FROM sqlite_sequence WHERE name = 'lines'").fetchone():
            db.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'lines'", (seq,))
        elif seq:
            db.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('lines', ?)", (seq,))
        for stmt in _statements(_INDEXES):
            db.execute(stmt)

    def _migrate_v4(self) -> None:
        """v4 (``devices.project_id``) → v5 (``device_projects``), in der Transaktion von
        ``_ensure_schema``.

        Die alte Tabelle wird zuerst umbenannt: So verweist ``device_projects`` auf die neue
        ``devices``, und das Löschen der alten Tabelle löst kein ``ON DELETE CASCADE`` aus.
        """
        db = self._db
        db.execute("DROP INDEX IF EXISTS devices_project")
        db.execute("ALTER TABLE devices RENAME TO devices_v4")
        db.execute(_DEVICES_TABLE)
        db.execute(_DEVICE_PROJECTS_TABLE)
        db.execute(
            f"INSERT INTO devices ({_DEVICE_COLS}) SELECT {_DEVICE_COLS} FROM devices_v4 ORDER BY rowid"
        )
        db.execute(
            "INSERT INTO device_projects (mac, project_id, added, last_used)"
            " SELECT mac, project_id, first_seen, last_seen FROM devices_v4"
            " WHERE project_id IN (SELECT id FROM projects) ORDER BY rowid"
        )
        db.execute("DROP TABLE devices_v4")
        # ein Gerät ohne Projekt (nur bei ausgeschalteter Fremdschlüsselprüfung möglich) entfällt
        db.execute(_DELETE_ORPHAN_DEVICES)
        db.execute(_DEVICES_INDEX)

    def _load_last_id(self) -> int:
        """Höchste je vergebene Zeilen-id (auch wenn die Zeile gelöscht wurde)."""
        row = self._db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'lines'").fetchone()
        seq = row[0] if row else 0
        row = self._db.execute("SELECT COALESCE(MAX(id), 0) FROM lines").fetchone()
        return max(seq, row[0])

    # ------------------------------------------------------------------ Zustand

    @property
    def last_id(self) -> int:
        """Höchste vergebene Zeilen-id des Daemons (projektübergreifend)."""
        return self._last_id

    def current_session(self, project: str) -> int | None:
        """Höchste Sitzungsnummer des Projekts (die laufende bzw. zuletzt begonnene)."""
        return self._sessions.get(project)

    # ------------------------------------------------------------------ Projekte

    def list_projects(self) -> list[dict[str, Any]]:
        """Alle Projekte: ``Unknown`` zuerst, danach in der Reihenfolge ihres Anlegens."""
        with self._reader() as conn:
            rows = conn.execute(
                f"SELECT {_PROJECT_COLS} FROM projects ORDER BY id <> ?, created, rowid", (UNKNOWN_ID,)
            ).fetchall()
        return [_row_to_project(r) for r in rows]

    def get_project(self, project: str) -> dict[str, Any] | None:
        with self._reader() as conn:
            row = conn.execute(f"SELECT {_PROJECT_COLS} FROM projects WHERE id = ?", (project,)).fetchone()
        return _row_to_project(row) if row else None

    def create_project(
        self,
        name: str,
        port: str | None = None,
        baud: int = DEFAULT_BAUD,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        """Projekt anlegen; ``project_id`` vorgegeben (geprüft vom Aufrufer), sonst neue UUID4.

        ``sqlite3.IntegrityError`` (nichts geändert) bei vergebenem Namen oder ``id`` —
        auch beim Namen ``Unknown`` und der Null-UUID.
        """
        _check_reserved(name, project_id)
        project = {"id": project_id or str(uuid.uuid4()), "name": name, "port": port, "baud": baud,
                   "created": iso(now_local())}
        db = self._db
        with self._lock:
            try:
                db.execute(
                    f"INSERT INTO projects ({_PROJECT_COLS}) VALUES (?, ?, ?, ?, ?)",
                    tuple(project[k] for k in ("id", "name", "port", "baud", "created")),
                )
                db.commit()
            except BaseException:
                db.rollback()
                raise
        return project

    def update_project(
        self,
        project: str,
        name: str | None = None,
        port: str | None = None,
        baud: int | None = None,
        clear_port: bool = False,
    ) -> dict[str, Any] | None:
        """Nur die übergebenen Felder ändern — eine Transaktion; ``None`` bei unbekanntem Projekt.

        ``clear_port`` entfernt den Port. ``SystemProjectError`` für ``Unknown``,
        ``sqlite3.IntegrityError`` beim reservierten Namen.
        """
        _check_not_system(project)
        _check_reserved(name)
        fields = _project_fields(name=name, port=port, baud=baud, clear_port=clear_port)
        if fields:
            db = self._db
            with self._lock:
                try:
                    assignments = ", ".join(f"{k} = ?" for k in fields)
                    db.execute(f"UPDATE projects SET {assignments} WHERE id = ?", (*fields.values(), project))
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise
        return self.get_project(project)

    def rekey_project(
        self,
        project: str,
        new_id: str,
        name: str | None = None,
        port: str | None = None,
        baud: int | None = None,
        clear_port: bool = False,
    ) -> dict[str, Any] | None:
        """Projekt samt Zeilen, Sitzungen und Geräte-Einträgen auf ``new_id`` umstellen — eine
        Transaktion.

        ``name``/``port``/``baud`` (sofern nicht ``None``) und ``clear_port`` gelten in
        derselben Transaktion. ``None``, wenn es das Projekt
        nicht gibt; ``sqlite3.IntegrityError`` (nichts geändert), wenn ``new_id`` oder
        ``name`` schon vergeben bzw. reserviert ist. ``SystemProjectError`` für ``Unknown``.
        """
        _check_not_system(project)
        _check_reserved(name, new_id)
        fields: dict[str, Any] = {"id": new_id}
        fields.update(_project_fields(name=name, port=port, baud=baud, clear_port=clear_port))
        assignments = ", ".join(f"{k} = ?" for k in fields)
        db = self._db
        with self._lock:
            try:
                found = db.execute(
                    f"UPDATE projects SET {assignments} WHERE id = ?", (*fields.values(), project)
                ).rowcount
                if not found:
                    db.rollback()
                    return None
                self._move_project_rows(project, new_id)
                db.commit()
            except BaseException:
                db.rollback()
                raise
            current = self._sessions.pop(project, None)
            if current is not None:
                self._sessions[new_id] = current
        return self.get_project(new_id)

    def clear_project(self, project: str) -> tuple[int, int]:
        """Alle Zeilen und Sitzungen des Projekts löschen; liefert ``(zeilen, sitzungen)``.

        Die Geräte des Projekts bleiben.
        """
        with self._lock:
            n_lines = self._db.execute("DELETE FROM lines WHERE project = ?", (project,)).rowcount
            n_sessions = self._db.execute("DELETE FROM sessions WHERE project = ?", (project,)).rowcount
            self._db.commit()
            self._sessions.pop(project, None)
        return n_lines, n_sessions

    def delete_project(self, project: str) -> bool:
        """Projekt samt Zeilen und Sitzungen löschen und seine Geräte austragen (ein Gerät ohne
        weitere Einträge wird gelöscht); ``False``, wenn es das Projekt nicht gab.

        ``SystemProjectError`` für ``Unknown``.
        """
        _check_not_system(project)
        db = self._db
        with self._lock:
            try:
                db.execute("DELETE FROM lines WHERE project = ?", (project,))
                db.execute("DELETE FROM sessions WHERE project = ?", (project,))
                db.execute("DELETE FROM device_projects WHERE project_id = ?", (project,))
                db.execute(_DELETE_ORPHAN_DEVICES)
                found = db.execute("DELETE FROM projects WHERE id = ?", (project,)).rowcount > 0
                db.commit()
            except BaseException:
                db.rollback()
                raise
            self._sessions.pop(project, None)
        return found

    # ------------------------------------------------------------------ Geräte

    def list_devices(self, project_id: str | None = None) -> list[dict[str, Any]]:
        """Geräte samt Einträgen (Form wie ``get_device``).

        Ohne ``project_id`` alle, nach ihrem letzten Projekt (Reihenfolge wie
        ``list_projects``), dann nach ``mac``; mit ``project_id`` die Geräte, die für dieses
        Projekt eingetragen sind (auch wenn es nicht ihr letztes ist), nach ``mac``.
        """
        with self._reader() as conn:
            if project_id is None:
                rows = conn.execute(f"SELECT {_DEVICE_COLS} FROM devices ORDER BY mac").fetchall()
            else:
                rows = conn.execute(
                    f"SELECT {_DEVICE_COLS} FROM devices WHERE mac IN"
                    " (SELECT mac FROM device_projects WHERE project_id = ?) ORDER BY mac",
                    (project_id,),
                ).fetchall()
            entries = _entries_by_mac(
                conn.execute(f"SELECT {_ENTRY_COLS} FROM device_projects {_ENTRY_ORDER}").fetchall()
            )
            order = {
                r[0]: i
                for i, r in enumerate(
                    conn.execute("SELECT id FROM projects ORDER BY id <> ?, created, rowid", (UNKNOWN_ID,))
                )
            }
        devices = [_row_to_device(r, entries.get(r[0], [])) for r in rows]
        if project_id is None:
            devices.sort(key=lambda d: (order.get(d["project_id"], len(order)), d["mac"]))
        return devices

    def get_device(self, mac: str) -> dict[str, Any] | None:
        """Gerät zur MAC (jedes Format nach ``normalize_mac``; sonst ``ValueError``).

        ``{mac, label, chip, first_seen, last_seen, projects, project_id}``: ``projects`` sind
        die Einträge ``{project_id, added, last_used}``, das letzte Projekt zuerst;
        ``project_id`` ist das letzte Projekt.
        """
        mac = normalize_mac(mac)
        with self._reader() as conn:
            row = conn.execute(f"SELECT {_DEVICE_COLS} FROM devices WHERE mac = ?", (mac,)).fetchone()
            if row is None:
                return None
            rows = conn.execute(
                f"SELECT {_ENTRY_COLS} FROM device_projects WHERE mac = ? {_ENTRY_ORDER}", (mac,)
            ).fetchall()
        return _row_to_device(row, _entries_by_mac(rows).get(mac, []))

    def upsert_device(
        self,
        mac: str,
        project_id: str,
        label: str | None | _Keep = KEEP,
        chip: str | None | _Keep = KEEP,
    ) -> tuple[dict[str, Any], bool]:
        """Gerät für ``project_id`` eintragen bzw. ändern; liefert ``(gerät, angelegt)``.

        Fehlt das Gerät, wird es angelegt (``first_seen`` und ``last_seen`` jetzt). Fehlt der
        Eintrag ``(mac, project_id)``, entsteht er mit ``added`` = ``last_used`` = jetzt — das
        Projekt ist damit das letzte. Ein vorhandener Eintrag bleibt unverändert (``last_used``
        setzt ``touch_device``). ``label``/``chip``: ``KEEP`` lässt das Feld unverändert (beim
        Anlegen ``NULL``), ``None`` setzt es auf ``NULL``. ``angelegt`` heißt: das Gerät war
        neu. ``ValueError`` bei ungültiger MAC, ``sqlite3.IntegrityError`` (nichts geändert)
        bei unbekanntem Projekt.
        """
        mac = normalize_mac(mac)
        fields: dict[str, Any] = {}
        if label is not KEEP:
            fields["label"] = label
        if chip is not KEEP:
            fields["chip"] = chip
        db = self._db
        now = iso(now_local())
        with self._lock:
            try:
                exists = db.execute("SELECT 1 FROM devices WHERE mac = ?", (mac,)).fetchone() is not None
                if not exists:
                    db.execute(
                        f"INSERT INTO devices ({_DEVICE_COLS}) VALUES (?, ?, ?, ?, ?)",
                        (mac, fields.get("label"), fields.get("chip"), now, now),
                    )
                elif fields:
                    assignments = ", ".join(f"{k} = ?" for k in fields)
                    db.execute(f"UPDATE devices SET {assignments} WHERE mac = ?", (*fields.values(), mac))
                db.execute(
                    f"INSERT OR IGNORE INTO device_projects ({_ENTRY_COLS}) VALUES (?, ?, ?, ?)",
                    (mac, project_id, now, now),
                )
                db.commit()
            except BaseException:
                db.rollback()
                raise
        device = self.get_device(mac)
        assert device is not None
        return device, not exists

    def touch_device(self, mac: str, chip: str | None = None, project_id: str | None = None) -> bool:
        """``last_seen`` auf jetzt setzen, ``chip`` nur wenn angegeben; mit ``project_id`` auch
        ``last_used`` dieses Eintrags (falls es ihn gibt — das Projekt wird so das letzte).
        ``False`` bei unbekannter MAC."""
        mac = normalize_mac(mac)
        now = iso(now_local())
        with self._lock:
            found = self._db.execute(
                "UPDATE devices SET last_seen = ?, chip = COALESCE(?, chip) WHERE mac = ?",
                (now, chip, mac),
            ).rowcount > 0
            if found and project_id is not None:
                self._db.execute(
                    "UPDATE device_projects SET last_used = ? WHERE mac = ? AND project_id = ?",
                    (now, mac, project_id),
                )
            self._db.commit()
        return found

    def delete_device(self, mac: str, project_id: str | None = None) -> bool:
        """Gerät austragen bzw. ganz löschen.

        Mit ``project_id`` nur den Eintrag ``(mac, project_id)``; war es der letzte, ist das
        Gerät danach gelöscht. Ohne ``project_id`` das Gerät mit allen Einträgen. ``False``,
        wenn es die MAC (bzw. den Eintrag) nicht gab.
        """
        mac = normalize_mac(mac)
        db = self._db
        with self._lock:
            try:
                if project_id is None:
                    db.execute("DELETE FROM device_projects WHERE mac = ?", (mac,))
                    found = db.execute("DELETE FROM devices WHERE mac = ?", (mac,)).rowcount > 0
                else:
                    found = db.execute(
                        "DELETE FROM device_projects WHERE mac = ? AND project_id = ?", (mac, project_id)
                    ).rowcount > 0
                    db.execute(
                        "DELETE FROM devices WHERE mac = ?"
                        " AND NOT EXISTS (SELECT 1 FROM device_projects WHERE mac = ?)",
                        (mac, mac),
                    )
                db.commit()
            except BaseException:
                db.rollback()
                raise
        return found

    # ------------------------------------------------------------------ Schreiben

    def add_line(
        self,
        project: str,
        source: str,
        level: str,
        text: str,
        raw: str | None = None,
        device_ms: int | None = None,
        partial: bool = False,
        when: datetime | None = None,
        session: int | None | _Latest = LATEST,
    ) -> dict[str, Any]:
        """Zeile anhängen; ``session`` ist die Sitzung, zu der sie gehört.

        ``LATEST`` (Standard) ist die zuletzt begonnene Sitzung des Projekts
        (``current_session``, vor der ersten ``None``); ``None`` heißt ausdrücklich ohne
        Sitzung. ``when`` ist die Empfangszeit (Standard: jetzt), etwa für Zeilen aus
        einem Zwischenpuffer.
        """
        if source not in SOURCES:
            raise ValueError(f"unknown source: {source}")
        if level not in ALL_LEVELS:
            raise ValueError(f"unknown level: {level}")
        when = when or now_local()
        ts = iso(when)
        raw = text if raw is None else raw
        with self._lock:
            if session is LATEST:
                session = self._sessions.get(project)
            assert not isinstance(session, _Latest)
            cur = self._db.execute(
                _INSERT_LINE,
                (project, ts, when.timestamp(), session, source, level, device_ms, text, raw, int(partial)),
            )
            line_id = cur.lastrowid
            assert line_id is not None
            if session is not None:
                count = f", n_{level} = n_{level} + 1" if source == "device" else ""
                self._db.execute(
                    f"UPDATE sessions SET first_id = COALESCE(first_id, ?), last_id = ?{count}"
                    " WHERE project = ? AND session = ?",
                    (line_id, line_id, project, session),
                )
            self._db.commit()
            self._last_id = line_id
        return {
            "id": line_id,
            "ts": ts,
            "session": session,
            "source": source,
            "level": level,
            "device_ms": device_ms,
            "text": text,
            "raw": raw,
            "partial": partial,
        }

    def start_session(
        self,
        project: str,
        reason: str,
        port: str | None,
        boot_reason: str | None = None,
        when: datetime | None = None,
    ) -> int:
        """Neue Sitzung des Projekts beginnen; liefert ihre Nummer (höchste + 1).

        Es enden (ohne ``end_reason``) die offenen Sitzungen des Projekts, die zur
        selben Verbindung gehören können: mit demselben ``port`` (ohne Beachtung der
        Schreibweise) oder ohne Port. Eine neue Sitzung ohne ``port`` beendet alle offenen
        Sitzungen des Projekts. Sitzungen anderer Ports laufen weiter. ``when`` ist der
        Beginn (Standard: jetzt) und zugleich das Ende der beendeten Sitzungen.
        """
        ts = iso(when or now_local())
        with self._lock:
            try:
                nr = self._start_session_locked(project, reason, port, boot_reason, ts, ts)
                self._db.commit()
            except BaseException:
                self._db.rollback()
                self._reload_session(project)
                raise
        return nr

    def _start_session_locked(
        self,
        project: str,
        reason: str,
        port: str | None,
        boot_reason: str | None,
        start: str,
        now: str,
    ) -> int:
        """Sitzung anlegen (unter ``_lock``, Transaktion des Aufrufers); ``now`` beendet die
        offenen Sitzungen desselben Ports, ``start`` ist der Beginn der neuen."""
        db = self._db
        if port is None:
            db.execute('UPDATE sessions SET "end" = ? WHERE project = ? AND "end" IS NULL', (now, project))
        else:
            db.execute(
                'UPDATE sessions SET "end" = ? WHERE project = ? AND "end" IS NULL'
                " AND (port IS NULL OR port = ? COLLATE NOCASE)",
                (now, project, port),
            )
        nr = (self._sessions.get(project) or 0) + 1
        db.execute(
            "INSERT INTO sessions (project, session, start, reason, boot_reason, port)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (project, nr, start, reason, boot_reason, port),
        )
        self._sessions[project] = nr  # nach einem Rollback liest der Aufrufer neu (_reload_session)
        return nr

    def _reload_session(self, project: str) -> None:
        """``current_session`` des Projekts aus der Datenbank neu lesen (unter ``_lock``)."""
        row = self._db.execute("SELECT MAX(session) FROM sessions WHERE project = ?", (project,)).fetchone()
        if row[0] is None:
            self._sessions.pop(project, None)
        else:
            self._sessions[project] = row[0]

    def end_session(
        self, project: str, reason: str | None, session: int | None = None, port: str | None = None
    ) -> int | None:
        """Offene Sitzung ohne Nachfolgerin beenden (``end`` + ``end_reason``; ``None`` lässt
        ``end_reason`` leer — wie beim Beginn einer Nachfolgerin).

        Welche: ``session`` (diese Nummer), sonst ``port`` (die offenen Sitzungen mit
        diesem Port, ohne Beachtung der Schreibweise), sonst die zuletzt begonnene
        (``current_session``). Liefert die (höchste) beendete Nummer; ``None``, wenn keine
        offen war. Die Sitzungsnummern bleiben (``current_session`` unverändert).
        """
        ts = iso(now_local())
        with self._lock:
            if session is None and port is None:
                session = self._sessions.get(project)
                if session is None:
                    return None
            if session is not None:
                cond, args = "session = ?", [session]
            else:
                cond, args = "port = ? COLLATE NOCASE", [port]
            rows = self._db.execute(
                f'SELECT session FROM sessions WHERE project = ? AND "end" IS NULL AND {cond}',
                (project, *args),
            ).fetchall()
            if not rows:
                return None
            self._db.execute(
                'UPDATE sessions SET "end" = ?, end_reason = ?'
                f' WHERE project = ? AND "end" IS NULL AND {cond}',
                (ts, reason, project, *args),
            )
            self._db.commit()
        return max(r[0] for r in rows)

    def set_boot_reason(self, project: str, boot_reason: str, session: int | None = None) -> None:
        """Boot-Grund an der Sitzung ``session`` (Standard: zuletzt begonnene) speichern."""
        with self._lock:
            if session is None:
                session = self._sessions.get(project)
            if session is None:
                return
            self._db.execute(
                "UPDATE sessions SET boot_reason = ? WHERE project = ? AND session = ?",
                (boot_reason, project, session),
            )
            self._db.commit()

    def move_lines(
        self,
        src_project: str,
        src_sessions: Sequence[int],
        dst_project: str,
        dst_reason: str = REASON_ASSIGN,
        port: str | None = None,
    ) -> tuple[list[dict[str, Any]], int | None, int | None, int]:
        """Zeilen ganzer Sitzungen in ein anderes Projekt verschieben — eine Transaktion.

        Im Zielprojekt beginnt eine Sitzung ``dst_reason`` mit ``port`` (Regeln wie
        ``start_session``); sie beginnt mit der ersten verschobenen Zeile (``start`` = deren
        ``ts``, ohne Zeilen jetzt) und übernimmt den ``boot_reason`` der höchsten
        Quell-Sitzung. Alle Zeilen der Sitzungen ``src_sessions`` von ``src_project``
        werden nach ``id`` geordnet mit **neuen** ``id``s in diese Sitzung eingefügt
        (``ts``, ``source``, ``level``, ``device_ms``, ``text``, ``raw``, ``partial``
        bleiben), die Zähler der Sitzung entsprechend gesetzt. Danach sind Quell-Zeilen und
        Quell-Sitzungen gelöscht; ``current_session`` des Quellprojekts ist wieder die
        höchste verbliebene Sitzung.

        Liefert ``(verschobene Zeilen mit neuen ids, kleinste alte id, größte alte id,
        neue Sitzungsnummer)``; ohne Zeilen sind die alten ids ``None`` (nur die
        Zielsitzung beginnt).
        """
        if src_project == dst_project:
            raise ValueError("source and destination project must differ")
        sessions = sorted(set(src_sessions))
        now = iso(now_local())
        db = self._db
        with self._lock:
            try:
                rows: list[Any] = []
                boot_reason: str | None = None
                if sessions:
                    marks = ",".join("?" * len(sessions))
                    rows = db.execute(
                        f"SELECT id, {_LINE_DATA_COLS} FROM lines"
                        f" WHERE project = ? AND session IN ({marks}) ORDER BY id",
                        (src_project, *sessions),
                    ).fetchall()
                    row = db.execute(
                        f"SELECT boot_reason FROM sessions WHERE project = ? AND session IN ({marks})"
                        " ORDER BY session DESC LIMIT 1",
                        (src_project, *sessions),
                    ).fetchone()
                    boot_reason = row[0] if row else None
                start = rows[0][1] if rows else now
                nr = self._start_session_locked(dst_project, dst_reason, port, boot_reason, start, now)
                moved: list[dict[str, Any]] = []
                counts = dict.fromkeys(ALL_LEVELS, 0)
                for r in rows:
                    _old_id, ts, ts_epoch, _session, source, level, device_ms, text, raw, partial = r
                    cur = db.execute(
                        _INSERT_LINE,
                        (dst_project, ts, ts_epoch, nr, source, level, device_ms, text, raw, partial),
                    )
                    assert cur.lastrowid is not None
                    if source == "device":
                        counts[level] += 1
                    new = (cur.lastrowid, ts, nr, source, level, device_ms, text, raw, partial)
                    moved.append(_row_to_line(new))
                if moved:
                    db.execute(
                        "UPDATE sessions SET first_id = ?, last_id = ?, "
                        + ", ".join(f"n_{lvl} = ?" for lvl in ALL_LEVELS)
                        + " WHERE project = ? AND session = ?",
                        (moved[0]["id"], moved[-1]["id"], *counts.values(), dst_project, nr),
                    )
                if sessions:
                    marks = ",".join("?" * len(sessions))
                    for table in ("lines", "sessions"):
                        db.execute(
                            f"DELETE FROM {table} WHERE project = ? AND session IN ({marks})",
                            (src_project, *sessions),
                        )
                db.commit()
            except BaseException:
                db.rollback()
                self._reload_session(dst_project)
                raise
            self._reload_session(src_project)
            if moved:
                self._last_id = max(self._last_id, moved[-1]["id"])
        first_old = rows[0][0] if rows else None
        last_old = rows[-1][0] if rows else None
        return moved, first_old, last_old, nr

    # ------------------------------------------------------------------ Lesen

    def query_lines(self, flt: LineFilter, last: int = 100) -> tuple[list[dict[str, Any]], bool]:
        """Die neuesten ``last`` Treffer, aufsteigend sortiert, plus ``truncated``."""
        where, args = flt.where()
        with self._reader() as conn:
            rows = conn.execute(
                f"SELECT {_LINE_COLS} FROM lines WHERE {where} ORDER BY id DESC LIMIT ?",
                [*args, last + 1],
            ).fetchall()
        truncated = len(rows) > last
        rows = rows[:last]
        rows.reverse()
        return [_row_to_line(r) for r in rows], truncated

    def scan_lines(self, flt: LineFilter, after: int, upto: int, limit: int = 1000) -> list[dict[str, Any]]:
        """Treffer mit ``after < id <= upto``, aufsteigend, höchstens ``limit``."""
        where, args = flt.where()
        with self._reader() as conn:
            rows = conn.execute(
                f"SELECT {_LINE_COLS} FROM lines WHERE id > ? AND id <= ? AND {where} ORDER BY id LIMIT ?",
                [after, upto, *args, limit],
            ).fetchall()
        return [_row_to_line(r) for r in rows]

    def get_session(self, project: str, nr: int) -> dict[str, Any] | None:
        with self._reader() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE project = ? AND session = ?", (project, nr)
            ).fetchone()
        return _row_to_session(row) if row else None

    def list_sessions(self, project: str, last: int = 20) -> list[dict[str, Any]]:
        with self._reader() as conn:
            rows = conn.execute(
                "SELECT * FROM sessions WHERE project = ? ORDER BY session DESC LIMIT ?", (project, last)
            ).fetchall()
        return [_row_to_session(r) for r in rows]


def epoch_of(value: str) -> float:
    """ISO-Zeitpunkt in Epoch-Sekunden (für ``since``/``until``)."""
    return parse_iso(value).timestamp()
