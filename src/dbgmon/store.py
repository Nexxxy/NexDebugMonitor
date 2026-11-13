"""SQLite-History: Zeilen, Sitzungen, Konfiguration.

Schreibzugriffe laufen über eine Verbindung unter einer Sperre (Lese-Thread des Ports,
API-Threads). Lesezugriffe öffnen je Abfrage eine eigene Verbindung; im WAL-Modus
blockieren sie den Schreiber nicht.
"""

from __future__ import annotations

import functools
import os
import re
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .parser import ALL_LEVELS

SOURCES = ("device", "host", "system")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lines (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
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
CREATE INDEX IF NOT EXISTS lines_session ON lines(session, id);
CREATE INDEX IF NOT EXISTS lines_ts ON lines(ts_epoch);
CREATE TABLE IF NOT EXISTS sessions (
    session     INTEGER PRIMARY KEY,
    start       TEXT NOT NULL,
    "end"       TEXT,
    reason      TEXT NOT NULL,
    boot_reason TEXT,
    port        TEXT,
    first_id    INTEGER,
    last_id     INTEGER,
    n_debug     INTEGER NOT NULL DEFAULT 0,
    n_info      INTEGER NOT NULL DEFAULT 0,
    n_warn      INTEGER NOT NULL DEFAULT 0,
    n_error     INTEGER NOT NULL DEFAULT 0,
    n_raw       INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS config (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

_LINE_COLS = "id, ts, session, source, level, device_ms, text, raw, partial"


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
    """Filter für Zeilenabfragen (Semantik nach spec_rest ``/api/lines``)."""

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
        "reason": row["reason"],
        "boot_reason": row["boot_reason"],
        "port": row["port"],
        "first_id": row["first_id"],
        "last_id": row["last_id"],
        "counts": {lvl: row[f"n_{lvl}"] for lvl in ALL_LEVELS},
    }


class Store:
    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = self._connect()
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(_SCHEMA)
        self._db.commit()
        row = self._db.execute("SELECT COALESCE(MAX(id), 0) FROM lines").fetchone()
        self._last_id: int = row[0]
        row = self._db.execute("SELECT MAX(session) FROM sessions").fetchone()
        self._session: int | None = row[0]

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

    # ------------------------------------------------------------------ Zustand

    @property
    def last_id(self) -> int:
        return self._last_id

    @property
    def current_session(self) -> int | None:
        """Höchste Sitzungsnummer (die laufende bzw. zuletzt begonnene)."""
        return self._session

    # ------------------------------------------------------------------ Schreiben

    def add_line(
        self,
        source: str,
        level: str,
        text: str,
        raw: str | None = None,
        device_ms: int | None = None,
        partial: bool = False,
        when: datetime | None = None,
    ) -> dict[str, Any]:
        if source not in SOURCES:
            raise ValueError(f"unbekannte Quelle: {source}")
        if level not in ALL_LEVELS:
            raise ValueError(f"unbekanntes Level: {level}")
        when = when or now_local()
        ts = iso(when)
        raw = text if raw is None else raw
        with self._lock:
            session = self._session
            cur = self._db.execute(
                "INSERT INTO lines (ts, ts_epoch, session, source, level, device_ms, text, raw, partial)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ts, when.timestamp(), session, source, level, device_ms, text, raw, int(partial)),
            )
            line_id = cur.lastrowid
            if session is not None:
                count = f", n_{level} = n_{level} + 1" if source == "device" else ""
                self._db.execute(
                    f"UPDATE sessions SET first_id = COALESCE(first_id, ?), last_id = ?{count}"
                    " WHERE session = ?",
                    (line_id, line_id, session),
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

    def start_session(self, reason: str, port: str | None, boot_reason: str | None = None) -> int:
        """Neue Sitzung beginnen; die vorige endet jetzt."""
        ts = iso(now_local())
        with self._lock:
            if self._session is not None:
                self._db.execute(
                    'UPDATE sessions SET "end" = ? WHERE session = ? AND "end" IS NULL', (ts, self._session)
                )
            nr = (self._session or 0) + 1
            self._db.execute(
                "INSERT INTO sessions (session, start, reason, boot_reason, port) VALUES (?, ?, ?, ?, ?)",
                (nr, ts, reason, boot_reason, port),
            )
            self._db.commit()
            self._session = nr
        return nr

    def set_boot_reason(self, boot_reason: str) -> None:
        """Boot-Grund an der laufenden Sitzung speichern."""
        with self._lock:
            if self._session is None:
                return
            self._db.execute(
                "UPDATE sessions SET boot_reason = ? WHERE session = ?", (boot_reason, self._session)
            )
            self._db.commit()

    def get_config(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM config WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_config(self, key: str, value: str | None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO config (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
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

    def get_session(self, nr: int) -> dict[str, Any] | None:
        with self._reader() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE session = ?", (nr,)).fetchone()
        return _row_to_session(row) if row else None

    def list_sessions(self, last: int = 20) -> list[dict[str, Any]]:
        with self._reader() as conn:
            rows = conn.execute("SELECT * FROM sessions ORDER BY session DESC LIMIT ?", (last,)).fetchall()
        return [_row_to_session(r) for r in rows]


def epoch_of(value: str) -> float:
    """ISO-Zeitpunkt in Epoch-Sekunden (für ``since``/``until``)."""
    return parse_iso(value).timestamp()
