from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from dbgmon.parser import levels_at_least
from dbgmon.store import LineFilter, Store, default_db_path, epoch_of


def _ids(lines: list[dict]) -> list[int]:
    return [x["id"] for x in lines]


def test_add_and_query_default(store: Store) -> None:
    assert store.last_id == 0
    a = store.add_line("device", "info", "hallo", raw="\x1b[0;32m1 ] hallo", device_ms=1)
    b = store.add_line("host", "info", "status")
    lines, truncated = store.query_lines(LineFilter())
    assert _ids(lines) == [a["id"], b["id"]]
    assert lines[0] == a
    assert lines[0]["partial"] is False
    assert truncated is False
    assert store.last_id == b["id"]
    assert set(a) == {"id", "ts", "session", "source", "level", "device_ms", "text", "raw", "partial"}


def test_ts_is_iso_with_offset(store: Store) -> None:
    line = store.add_line("system", "info", "x")
    dt = datetime.fromisoformat(line["ts"])
    assert dt.tzinfo is not None
    assert "." in line["ts"]  # Millisekunden


def test_last_returns_newest_and_truncated(store: Store) -> None:
    for i in range(10):
        store.add_line("device", "raw", f"l{i}")
    lines, truncated = store.query_lines(LineFilter(), last=3)
    assert [x["text"] for x in lines] == ["l7", "l8", "l9"]
    assert truncated is True
    lines, truncated = store.query_lines(LineFilter(), last=10)
    assert len(lines) == 10 and truncated is False


def test_after_before(store: Store) -> None:
    ids = [store.add_line("device", "raw", str(i))["id"] for i in range(6)]
    lines, _ = store.query_lines(LineFilter(after=ids[1], before=ids[4]))
    assert _ids(lines) == ids[2:4]


def test_level_rank_and_raw(store: Store) -> None:
    for lvl in ("debug", "info", "warn", "error", "raw"):
        store.add_line("device", lvl, lvl)
    def texts(level: str) -> list[str]:
        return [x["text"] for x in store.query_lines(LineFilter(levels=levels_at_least(level)))[0]]
    assert texts("warn") == ["warn", "error"]
    assert texts("debug") == ["debug", "info", "warn", "error"]
    assert texts("raw") == ["raw"]


def test_source_multiple(store: Store) -> None:
    store.add_line("device", "raw", "d")
    store.add_line("host", "info", "h")
    store.add_line("system", "info", "s")
    lines, _ = store.query_lines(LineFilter(sources=("device", "system")))
    assert [x["text"] for x in lines] == ["d", "s"]


def test_grep_regex_before_last(store: Store) -> None:
    for i in range(100):
        store.add_line("device", "raw", f"WiFi connected #{i}" if i % 10 == 0 else f"noise {i}")
    lines, truncated = store.query_lines(LineFilter(grep=r"WiFi \w+ #\d+"), last=3)
    assert [x["text"] for x in lines] == ["WiFi connected #70", "WiFi connected #80", "WiFi connected #90"]
    assert truncated is True
    lines, truncated = store.query_lines(LineFilter(grep="WiFi"), last=10)
    assert len(lines) == 10 and truncated is False


def test_grep_case(store: Store) -> None:
    store.add_line("device", "raw", "Error here")
    assert store.query_lines(LineFilter(grep="error"))[0] == []
    assert len(store.query_lines(LineFilter(grep="(?i)error"))[0]) == 1


def test_since_until(store: Store) -> None:
    tz = timezone(timedelta(hours=1))
    base = datetime(2026, 11, 13, 14, 0, 0, tzinfo=tz)
    for i in range(5):
        store.add_line("device", "raw", str(i), when=base + timedelta(minutes=i))
    flt = LineFilter(since=epoch_of("2026-11-13T14:01:00+01:00"), until=epoch_of("2026-11-13T13:03:00+00:00"))
    assert [x["text"] for x in store.query_lines(flt)[0]] == ["1", "2"]


def test_sessions_and_counts(store: Store) -> None:
    store.add_line("system", "info", "vor der ersten Sitzung")
    n1 = store.start_session("connect", "COM3")
    first = store.add_line("system", "info", "Sitzung 1 beginnt")
    store.add_line("device", "warn", "w")
    store.add_line("device", "warn", "w2")
    store.add_line("device", "raw", "r")
    store.add_line("host", "info", "mark")  # zählt nicht
    last = store.add_line("system", "warn", "system zählt nicht")
    n2 = store.start_session("rom_reset", "COM3")
    store.set_boot_reason("ESP_RST_POWERON")
    assert (n1, n2) == (1, 2)
    assert store.current_session == 2

    s1 = store.get_session(1)
    assert s1 is not None
    assert s1["reason"] == "connect" and s1["port"] == "COM3"
    assert s1["first_id"] == first["id"] and s1["last_id"] == last["id"]
    assert s1["counts"] == {"debug": 0, "info": 0, "warn": 2, "error": 0, "raw": 1}
    assert s1["end"] is not None
    s2 = store.get_session(2)
    assert s2 is not None
    assert s2["end"] is None and s2["first_id"] is None
    assert s2["boot_reason"] == "ESP_RST_POWERON"

    assert [s["session"] for s in store.list_sessions()] == [2, 1]
    assert [s["session"] for s in store.list_sessions(last=1)] == [2]
    assert store.get_session(99) is None

    lines, _ = store.query_lines(LineFilter(session=1))
    assert lines[0]["id"] == first["id"] and len(lines) == 6


def test_scan_lines(store: Store) -> None:
    ids = [store.add_line("device", "raw", str(i))["id"] for i in range(10)]
    got = store.scan_lines(LineFilter(), after=ids[2], upto=ids[8], limit=3)
    assert _ids(got) == ids[3:6]


def test_config_and_reopen(tmp_path) -> None:
    path = tmp_path / "sub" / "h.db"
    s = Store(path)
    assert s.get_config("port") is None
    s.set_config("port", "COM3")
    s.set_config("port", "COM5")
    s.set_config("baud", "921600")
    s.start_session("connect", "COM5")
    line = s.add_line("device", "raw", "x")
    s.close()

    s = Store(path)
    try:
        assert s.get_config("port") == "COM5"
        assert s.get_config("baud") == "921600"
        assert s.last_id == line["id"]
        assert s.current_session == 1
        nxt = s.add_line("device", "raw", "y")
        assert nxt["id"] == line["id"] + 1 and nxt["session"] == 1
    finally:
        s.close()


def test_wal_mode(store: Store) -> None:
    conn = sqlite3.connect(store.path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        conn.close()


def test_rejects_unknown_values(store: Store) -> None:
    with pytest.raises(ValueError):
        store.add_line("board", "info", "x")
    with pytest.raises(ValueError):
        store.add_line("device", "fatal", "x")


def test_default_db_path(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DBGMON_DB", str(tmp_path / "x.db"))
    assert default_db_path() == tmp_path / "x.db"
    monkeypatch.delenv("DBGMON_DB")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert default_db_path() == tmp_path / "dbgmon" / "history.db"
