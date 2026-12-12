"""SQLite-History: Projekte, Zeilen, Sitzungen, Geräte.

Alle Projekte teilen sich eine Datei. Die Zeilen-``id`` ist global (eine
AUTOINCREMENT-Folge über alle Projekte); Sitzungsnummern zählen je Projekt ab 1.

Geräte (Tabelle ``devices``) sind Boards, identifiziert über ihre normalisierte MAC
(``aa:bb:cc:dd:ee:ff``); jedes gehört genau einem Projekt. Löschen des Projekts löscht
seine Geräte, Umschlüsseln nimmt sie mit, ``clear`` lässt sie unberührt. Die
Schreibverbindung prüft Fremdschlüssel (``PRAGMA foreign_keys``).

Schreibzugriffe laufen über eine Verbindung unter einer Sperre (Lese-Threads der Ports,
API-Threads). Lesezugriffe öffnen je Abfrage eine eigene Verbindung; im WAL-Modus
blockieren sie den Schreiber nicht.

Schema-Version über ``PRAGMA user_version``: 0 mit Tabelle ``lines`` ist der Stand vor
den Projekten (v1), 2 der Stand ohne ``sessions.end_reason``, 3 der Stand ohne
``devices``; alle werden beim Öffnen in einer Transaktion auf die aktuelle Version (4)
gebracht.

Port-Übernahme: ``create_project``, ``update_project`` und ``rekey_project`` nehmen
``take_port_from`` (``id`` des abgebenden Projekts) an — dessen Port wird in derselben
Transaktion auf ``NULL`` gesetzt, in der das Zielprojekt ihn bekommt.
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

SCHEMA_VERSION = 4
DEFAULT_BAUD = 115200
DEFAULT_PROJECT = "default"

# Sitzungsende ohne Nachfolge-Sitzung (Feld ``end_reason``)
END_PORT_REMOVED = "port_removed"
END_PORT_TAKEN = "port_taken"


class _Keep(Enum):
    KEEP = "keep"


KEEP = _Keep.KEEP
"""Platzhalter für „Feld unverändert lassen“ (im Unterschied zu ``None`` = auf NULL setzen)."""

_DEVICES_TABLE = """
CREATE TABLE devices (
    mac        TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON UPDATE CASCADE ON DELETE CASCADE,
    label      TEXT,
    chip       TEXT,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL
)
"""

_DEVICES_INDEX = "CREATE INDEX devices_project ON devices(project_id, mac)"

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
{_DEVICES_TABLE}
"""

_INDEXES = f"""
CREATE INDEX lines_project ON lines(project, id);
CREATE INDEX lines_session ON lines(project, session, id);
CREATE INDEX lines_ts ON lines(ts_epoch);
{_DEVICES_INDEX}
"""

_LINE_COLS = "id, ts, session, source, level, device_ms, text, raw, partial"
_LINE_DATA_COLS = "ts, ts_epoch, session, source, level, device_ms, text, raw, partial"
_SESSION_DATA_COLS = (
    'session, start, "end", reason, boot_reason, port, first_id, last_id,'
    " n_debug, n_info, n_warn, n_error, n_raw"
)
_PROJECT_COLS = "id, name, port, baud, created"
_DEVICE_COLS = "mac, project_id, label, chip, first_seen, last_seen"


class SchemaError(Exception):
    """Die Datenbank hat eine unbekannte (neuere) Schema-Version."""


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


def _row_to_device(row: Sequence[Any]) -> dict[str, Any]:
    keys = ("mac", "project_id", "label", "chip", "first_seen", "last_seen")
    return dict(zip(keys, row, strict=True))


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
        """Frische DB anlegen bzw. v1/v2/v3 migrieren — jeweils in einer Transaktion, idempotent."""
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
            if version == 3:  # v3 → v4: Geräte (Boards per MAC)
                db.execute(_DEVICES_TABLE)
                db.execute(_DEVICES_INDEX)
                version = 4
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
        """Alle Projekte in der Reihenfolge ihres Anlegens."""
        with self._reader() as conn:
            rows = conn.execute(f"SELECT {_PROJECT_COLS} FROM projects ORDER BY created, rowid").fetchall()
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
        take_port_from: str | None = None,
    ) -> dict[str, Any]:
        """Projekt anlegen; ``project_id`` vorgegeben (geprüft vom Aufrufer), sonst neue UUID4.

        ``take_port_from``: diesem Projekt in derselben Transaktion den Port nehmen.
        ``sqlite3.IntegrityError`` (nichts geändert) bei vergebenem Namen oder ``id``.
        """
        project = {"id": project_id or str(uuid.uuid4()), "name": name, "port": port, "baud": baud,
                   "created": iso(now_local())}
        db = self._db
        with self._lock:
            try:
                self._take_port(take_port_from)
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
        take_port_from: str | None = None,
    ) -> dict[str, Any] | None:
        """Nur die übergebenen Felder ändern — eine Transaktion; ``None`` bei unbekanntem Projekt.

        ``clear_port`` entfernt den Port; ``take_port_from`` nimmt diesem Projekt seinen
        Port (für die Übernahme durch ``project``).
        """
        fields = _project_fields(name=name, port=port, baud=baud, clear_port=clear_port)
        if fields or take_port_from:
            db = self._db
            with self._lock:
                try:
                    self._take_port(take_port_from)
                    if fields:
                        assignments = ", ".join(f"{k} = ?" for k in fields)
                        db.execute(
                            f"UPDATE projects SET {assignments} WHERE id = ?", (*fields.values(), project)
                        )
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
        take_port_from: str | None = None,
    ) -> dict[str, Any] | None:
        """Projekt samt Zeilen, Sitzungen und Geräten auf ``new_id`` umstellen — eine Transaktion.

        ``name``/``port``/``baud`` (sofern nicht ``None``), ``clear_port`` und
        ``take_port_from`` gelten in derselben Transaktion. ``None``, wenn es das Projekt
        nicht gibt; ``sqlite3.IntegrityError`` (nichts geändert), wenn ``new_id`` oder
        ``name`` schon vergeben ist.
        """
        fields: dict[str, Any] = {"id": new_id}
        fields.update(_project_fields(name=name, port=port, baud=baud, clear_port=clear_port))
        assignments = ", ".join(f"{k} = ?" for k in fields)
        db = self._db
        with self._lock:
            try:
                self._take_port(take_port_from)
                found = db.execute(
                    f"UPDATE projects SET {assignments} WHERE id = ?", (*fields.values(), project)
                ).rowcount
                if not found:
                    db.rollback()
                    return None
                db.execute("UPDATE lines SET project = ? WHERE project = ?", (new_id, project))
                db.execute("UPDATE sessions SET project = ? WHERE project = ?", (new_id, project))
                # ON UPDATE CASCADE hat die Geräte schon umgehängt; explizit, falls die
                # Fremdschlüsselprüfung einmal aus ist
                db.execute("UPDATE devices SET project_id = ? WHERE project_id = ?", (new_id, project))
                db.commit()
            except BaseException:
                db.rollback()
                raise
            current = self._sessions.pop(project, None)
            if current is not None:
                self._sessions[new_id] = current
        return self.get_project(new_id)

    def _take_port(self, project: str | None) -> None:
        """Port des Projekts entfernen — innerhalb der Transaktion des Aufrufers (unter ``_lock``)."""
        if project is not None:
            self._db.execute("UPDATE projects SET port = NULL WHERE id = ?", (project,))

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
        """Projekt samt Zeilen, Sitzungen und Geräten löschen; ``False``, wenn es das Projekt nicht gab."""
        with self._lock:
            self._db.execute("DELETE FROM lines WHERE project = ?", (project,))
            self._db.execute("DELETE FROM sessions WHERE project = ?", (project,))
            self._db.execute("DELETE FROM devices WHERE project_id = ?", (project,))
            found = self._db.execute("DELETE FROM projects WHERE id = ?", (project,)).rowcount > 0
            self._db.commit()
            self._sessions.pop(project, None)
        return found

    # ------------------------------------------------------------------ Geräte

    def list_devices(self, project_id: str | None = None) -> list[dict[str, Any]]:
        """Geräte (alle bzw. die eines Projekts), nach Projekt (Reihenfolge wie ``list_projects``),
        dann nach ``mac``."""
        where, args = ("WHERE d.project_id = ?", (project_id,)) if project_id is not None else ("", ())
        cols = ", ".join(f"d.{c.strip()}" for c in _DEVICE_COLS.split(","))
        with self._reader() as conn:
            rows = conn.execute(
                f"SELECT {cols} FROM devices d LEFT JOIN projects p ON p.id = d.project_id {where}"
                " ORDER BY p.created, p.rowid, d.project_id, d.mac",
                args,
            ).fetchall()
        return [_row_to_device(r) for r in rows]

    def get_device(self, mac: str) -> dict[str, Any] | None:
        """Gerät zur MAC (jedes Format nach ``normalize_mac``; sonst ``ValueError``)."""
        with self._reader() as conn:
            row = conn.execute(
                f"SELECT {_DEVICE_COLS} FROM devices WHERE mac = ?", (normalize_mac(mac),)
            ).fetchone()
        return _row_to_device(row) if row else None

    def upsert_device(
        self,
        mac: str,
        project_id: str,
        label: str | None | _Keep = KEEP,
        chip: str | None | _Keep = KEEP,
    ) -> tuple[dict[str, Any], bool]:
        """Gerät anlegen oder ändern (Besitzer ``project_id``); liefert ``(gerät, angelegt)``.

        ``label``/``chip``: ``KEEP`` lässt das Feld unverändert (beim Anlegen ``NULL``),
        ``None`` setzt es auf ``NULL``. Beim Anlegen sind ``first_seen`` und ``last_seen``
        jetzt; Ändern lässt beide unverändert. ``ValueError`` bei ungültiger MAC,
        ``sqlite3.IntegrityError`` (nichts geändert) bei unbekanntem Projekt.
        """
        mac = normalize_mac(mac)
        fields: dict[str, Any] = {"project_id": project_id}
        if label is not KEEP:
            fields["label"] = label
        if chip is not KEEP:
            fields["chip"] = chip
        db = self._db
        with self._lock:
            try:
                exists = db.execute("SELECT 1 FROM devices WHERE mac = ?", (mac,)).fetchone() is not None
                if exists:
                    assignments = ", ".join(f"{k} = ?" for k in fields)
                    db.execute(f"UPDATE devices SET {assignments} WHERE mac = ?", (*fields.values(), mac))
                else:
                    now = iso(now_local())
                    db.execute(
                        f"INSERT INTO devices ({_DEVICE_COLS}) VALUES (?, ?, ?, ?, ?, ?)",
                        (mac, project_id, fields.get("label"), fields.get("chip"), now, now),
                    )
                db.commit()
            except BaseException:
                db.rollback()
                raise
        device = self.get_device(mac)
        assert device is not None
        return device, not exists

    def touch_device(self, mac: str, chip: str | None = None) -> bool:
        """``last_seen`` auf jetzt setzen, ``chip`` nur wenn angegeben; ``False`` bei unbekannter MAC."""
        mac = normalize_mac(mac)
        with self._lock:
            found = self._db.execute(
                "UPDATE devices SET last_seen = ?, chip = COALESCE(?, chip) WHERE mac = ?",
                (iso(now_local()), chip, mac),
            ).rowcount > 0
            self._db.commit()
        return found

    def delete_device(self, mac: str) -> bool:
        """Gerät freigeben (löschen); ``False``, wenn es die MAC nicht gab."""
        mac = normalize_mac(mac)
        with self._lock:
            found = self._db.execute("DELETE FROM devices WHERE mac = ?", (mac,)).rowcount > 0
            self._db.commit()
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
    ) -> dict[str, Any]:
        if source not in SOURCES:
            raise ValueError(f"unknown source: {source}")
        if level not in ALL_LEVELS:
            raise ValueError(f"unknown level: {level}")
        when = when or now_local()
        ts = iso(when)
        raw = text if raw is None else raw
        with self._lock:
            session = self._sessions.get(project)
            cur = self._db.execute(
                f"INSERT INTO lines (project, {_LINE_DATA_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
        self, project: str, reason: str, port: str | None, boot_reason: str | None = None
    ) -> int:
        """Neue Sitzung des Projekts beginnen; die vorige endet jetzt."""
        ts = iso(now_local())
        with self._lock:
            current = self._sessions.get(project)
            if current is not None:
                self._db.execute(
                    'UPDATE sessions SET "end" = ? WHERE project = ? AND session = ? AND "end" IS NULL',
                    (ts, project, current),
                )
            nr = (current or 0) + 1
            self._db.execute(
                "INSERT INTO sessions (project, session, start, reason, boot_reason, port)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (project, nr, ts, reason, boot_reason, port),
            )
            self._db.commit()
            self._sessions[project] = nr
        return nr

    def end_session(self, project: str, reason: str) -> int | None:
        """Laufende Sitzung des Projekts ohne Nachfolgerin beenden (``end`` + ``end_reason``).

        Liefert ihre Nummer; ``None``, wenn es keine laufende gibt (keine Sitzung oder schon
        beendet). Sie bleibt die höchste Sitzung des Projekts (``current_session``).
        """
        ts = iso(now_local())
        with self._lock:
            current = self._sessions.get(project)
            if current is None:
                return None
            cur = self._db.execute(
                'UPDATE sessions SET "end" = ?, end_reason = ?'
                ' WHERE project = ? AND session = ? AND "end" IS NULL',
                (ts, reason, project, current),
            )
            self._db.commit()
        return current if cur.rowcount else None

    def set_boot_reason(self, project: str, boot_reason: str) -> None:
        """Boot-Grund an der laufenden Sitzung des Projekts speichern."""
        with self._lock:
            current = self._sessions.get(project)
            if current is None:
                return
            self._db.execute(
                "UPDATE sessions SET boot_reason = ? WHERE project = ? AND session = ?",
                (boot_reason, project, current),
            )
            self._db.commit()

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
