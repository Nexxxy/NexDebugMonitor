from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from dbgmon.parser import levels_at_least
from dbgmon.store import SCHEMA_VERSION, LineFilter, SchemaError, Store, default_db_path, epoch_of


def _ids(lines: list[dict]) -> list[int]:
    return [x["id"] for x in lines]


@pytest.fixture
def pid(store: Store) -> str:
    return store.create_project("test", "COM3")["id"]


def test_add_and_query_default(store: Store, pid: str) -> None:
    assert store.last_id == 0
    a = store.add_line(pid, "device", "info", "hallo", raw="\x1b[0;32m1 ] hallo", device_ms=1)
    b = store.add_line(pid, "host", "info", "status")
    lines, truncated = store.query_lines(LineFilter(project=pid))
    assert _ids(lines) == [a["id"], b["id"]]
    assert lines[0] == a
    assert lines[0]["partial"] is False
    assert truncated is False
    assert store.last_id == b["id"]
    assert set(a) == {"id", "ts", "session", "source", "level", "device_ms", "text", "raw", "partial"}


def test_ts_is_iso_with_offset(store: Store, pid: str) -> None:
    line = store.add_line(pid, "system", "info", "x")
    dt = datetime.fromisoformat(line["ts"])
    assert dt.tzinfo is not None
    assert "." in line["ts"]  # Millisekunden


def test_last_returns_newest_and_truncated(store: Store, pid: str) -> None:
    for i in range(10):
        store.add_line(pid, "device", "raw", f"l{i}")
    lines, truncated = store.query_lines(LineFilter(project=pid), last=3)
    assert [x["text"] for x in lines] == ["l7", "l8", "l9"]
    assert truncated is True
    lines, truncated = store.query_lines(LineFilter(project=pid), last=10)
    assert len(lines) == 10 and truncated is False


def test_after_before(store: Store, pid: str) -> None:
    ids = [store.add_line(pid, "device", "raw", str(i))["id"] for i in range(6)]
    lines, _ = store.query_lines(LineFilter(project=pid, after=ids[1], before=ids[4]))
    assert _ids(lines) == ids[2:4]


def test_level_rank_and_raw(store: Store, pid: str) -> None:
    for lvl in ("debug", "info", "warn", "error", "raw"):
        store.add_line(pid, "device", lvl, lvl)

    def texts(level: str) -> list[str]:
        return [x["text"] for x in store.query_lines(LineFilter(levels=levels_at_least(level)))[0]]

    assert texts("warn") == ["warn", "error"]
    assert texts("debug") == ["debug", "info", "warn", "error"]
    assert texts("raw") == ["raw"]


def test_source_multiple(store: Store, pid: str) -> None:
    store.add_line(pid, "device", "raw", "d")
    store.add_line(pid, "host", "info", "h")
    store.add_line(pid, "system", "info", "s")
    lines, _ = store.query_lines(LineFilter(sources=("device", "system")))
    assert [x["text"] for x in lines] == ["d", "s"]


def test_grep_regex_before_last(store: Store, pid: str) -> None:
    for i in range(100):
        store.add_line(pid, "device", "raw", f"WiFi connected #{i}" if i % 10 == 0 else f"noise {i}")
    lines, truncated = store.query_lines(LineFilter(grep=r"WiFi \w+ #\d+"), last=3)
    assert [x["text"] for x in lines] == ["WiFi connected #70", "WiFi connected #80", "WiFi connected #90"]
    assert truncated is True
    lines, truncated = store.query_lines(LineFilter(grep="WiFi"), last=10)
    assert len(lines) == 10 and truncated is False


def test_grep_case(store: Store, pid: str) -> None:
    store.add_line(pid, "device", "raw", "Error here")
    assert store.query_lines(LineFilter(grep="error"))[0] == []
    assert len(store.query_lines(LineFilter(grep="(?i)error"))[0]) == 1


def test_since_until(store: Store, pid: str) -> None:
    tz = timezone(timedelta(hours=1))
    base = datetime(2026, 11, 13, 14, 0, 0, tzinfo=tz)
    for i in range(5):
        store.add_line(pid, "device", "raw", str(i), when=base + timedelta(minutes=i))
    flt = LineFilter(since=epoch_of("2026-11-13T14:01:00+01:00"), until=epoch_of("2026-11-13T13:03:00+00:00"))
    assert [x["text"] for x in store.query_lines(flt)[0]] == ["1", "2"]


def test_sessions_and_counts(store: Store, pid: str) -> None:
    store.add_line(pid, "system", "info", "vor der ersten Sitzung")
    n1 = store.start_session(pid, "connect", "COM3")
    first = store.add_line(pid, "system", "info", "Session 1 started")
    store.add_line(pid, "device", "warn", "w")
    store.add_line(pid, "device", "warn", "w2")
    store.add_line(pid, "device", "raw", "r")
    store.add_line(pid, "host", "info", "mark")  # zählt nicht
    last = store.add_line(pid, "system", "warn", "system zählt nicht")
    n2 = store.start_session(pid, "rom_reset", "COM3")
    store.set_boot_reason(pid, "ESP_RST_POWERON")
    assert (n1, n2) == (1, 2)
    assert store.current_session(pid) == 2

    s1 = store.get_session(pid, 1)
    assert s1 is not None
    assert s1["reason"] == "connect" and s1["port"] == "COM3"
    assert s1["first_id"] == first["id"] and s1["last_id"] == last["id"]
    assert s1["counts"] == {"debug": 0, "info": 0, "warn": 2, "error": 0, "raw": 1}
    assert s1["end"] is not None
    s2 = store.get_session(pid, 2)
    assert s2 is not None
    assert s2["end"] is None and s2["first_id"] is None
    assert s2["boot_reason"] == "ESP_RST_POWERON"

    assert [s["session"] for s in store.list_sessions(pid)] == [2, 1]
    assert [s["session"] for s in store.list_sessions(pid, last=1)] == [2]
    assert store.get_session(pid, 99) is None

    lines, _ = store.query_lines(LineFilter(project=pid, session=1))
    assert lines[0]["id"] == first["id"] and len(lines) == 6


def test_scan_lines(store: Store, pid: str) -> None:
    ids = [store.add_line(pid, "device", "raw", str(i))["id"] for i in range(10)]
    got = store.scan_lines(LineFilter(project=pid), after=ids[2], upto=ids[8], limit=3)
    assert _ids(got) == ids[3:6]


def test_wal_mode(store: Store) -> None:
    conn = sqlite3.connect(store.path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        conn.close()


def test_rejects_unknown_values(store: Store, pid: str) -> None:
    with pytest.raises(ValueError):
        store.add_line(pid, "board", "info", "x")
    with pytest.raises(ValueError):
        store.add_line(pid, "device", "fatal", "x")


def test_default_db_path(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DBGMON_DB", str(tmp_path / "x.db"))
    assert default_db_path() == tmp_path / "x.db"
    monkeypatch.delenv("DBGMON_DB")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert default_db_path() == tmp_path / "dbgmon" / "history.db"


# ---------------------------------------------------------------- Projekte


def test_fresh_db_has_no_projects_and_schema_v3(store: Store) -> None:
    assert store.list_projects() == []
    conn = sqlite3.connect(store.path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 3
    finally:
        conn.close()


def test_project_crud(store: Store) -> None:
    a = store.create_project("alpha", "COM3", 921600)
    b = store.create_project("beta")
    assert a["baud"] == 921600 and b["port"] is None and b["baud"] == 115200
    assert a["id"] != b["id"] and len(a["id"]) == 36
    assert [p["name"] for p in store.list_projects()] == ["alpha", "beta"]
    assert store.get_project(a["id"]) == a
    with pytest.raises(sqlite3.IntegrityError):
        store.create_project("ALPHA")  # Name ohne Beachtung der Schreibweise eindeutig

    upd = store.update_project(b["id"], port="COM5")
    assert upd is not None and upd["port"] == "COM5" and upd["name"] == "beta"
    upd = store.update_project(b["id"], name="gamma", baud=9600)
    assert upd is not None and upd["name"] == "gamma" and upd["baud"] == 9600 and upd["port"] == "COM5"
    assert store.update_project("gibt-es-nicht", name="x") is None

    assert store.delete_project(b["id"]) is True
    assert store.delete_project(b["id"]) is False
    assert [p["name"] for p in store.list_projects()] == ["alpha"]


def test_projects_are_separate_and_ids_global(store: Store) -> None:
    a = store.create_project("a")["id"]
    b = store.create_project("b")["id"]
    assert store.start_session(a, "connect", "COM3") == 1
    assert store.start_session(a, "rom_reset", "COM3") == 2
    assert store.start_session(b, "connect", "COM4") == 1  # Sitzungszähler je Projekt
    la = store.add_line(a, "device", "raw", "von a")
    lb = store.add_line(b, "device", "raw", "von b")
    assert lb["id"] == la["id"] + 1  # eine globale Folge
    assert la["session"] == 2 and lb["session"] == 1
    assert [x["text"] for x in store.query_lines(LineFilter(project=a))[0]] == ["von a"]
    assert [x["text"] for x in store.query_lines(LineFilter(project=b))[0]] == ["von b"]
    assert [s["session"] for s in store.list_sessions(b)] == [1]
    assert store.get_session(b, 2) is None
    assert store.get_session(a, 1)["end"] is not None  # type: ignore[index]
    assert store.get_session(b, 1)["counts"]["raw"] == 1  # type: ignore[index]


def test_clear_project_only_touches_that_project(store: Store) -> None:
    a = store.create_project("a")["id"]
    b = store.create_project("b")["id"]
    store.start_session(a, "connect", "COM3")
    store.start_session(a, "rom_reset", "COM3")
    store.start_session(b, "connect", "COM4")
    for i in range(3):
        store.add_line(a, "device", "raw", f"a{i}")
    kept = store.add_line(b, "device", "raw", "b0")
    top = store.add_line(a, "device", "raw", "a-letzte")

    assert store.clear_project(a) == (4, 2)
    assert store.current_session(a) is None
    assert store.query_lines(LineFilter(project=a))[0] == []
    assert store.list_sessions(a) == []
    assert store.query_lines(LineFilter(project=b))[0] == [kept]
    assert store.current_session(b) == 1
    assert store.last_id == top["id"]  # globale Folge bleibt
    assert store.start_session(a, "clear", "COM3") == 1
    nxt = store.add_line(a, "system", "info", "History cleared")
    assert nxt["id"] == top["id"] + 1 and nxt["session"] == 1


def test_reopen_keeps_projects_sessions_and_id_sequence(tmp_path) -> None:
    path = tmp_path / "sub" / "h.db"
    s = Store(path)
    a = s.create_project("a", "COM5", 921600)["id"]
    s.start_session(a, "connect", "COM5")
    s.add_line(a, "device", "raw", "x")
    top = s.add_line(a, "device", "raw", "y")
    s.clear_project(a)  # die höchste id ist danach gelöscht
    s.close()

    s = Store(path)
    try:
        assert s.get_project(a)["port"] == "COM5"  # type: ignore[index]
        assert s.last_id == top["id"]
        assert s.current_session(a) is None
        assert s.add_line(a, "device", "raw", "z")["id"] == top["id"] + 1
    finally:
        s.close()


def test_end_session_sets_end_reason(store: Store, pid: str) -> None:
    assert store.end_session(pid, "port_removed") is None  # keine Sitzung
    store.start_session(pid, "connect", "COM3")
    store.start_session(pid, "rom_reset", "COM3")
    assert store.get_session(pid, 1)["end_reason"] is None  # type: ignore[index]  # Nachfolgerin
    assert store.end_session(pid, "port_taken") == 2
    s2 = store.get_session(pid, 2)
    assert s2 is not None and s2["end"] is not None and s2["end_reason"] == "port_taken"
    assert store.end_session(pid, "port_removed") is None  # schon beendet
    assert store.get_session(pid, 2)["end_reason"] == "port_taken"  # type: ignore[index]
    assert store.current_session(pid) == 2


def test_take_port_in_one_transaction(store: Store) -> None:
    a = store.create_project("a", "COM3")["id"]
    c = store.create_project("c", "COM3", take_port_from=a)
    assert store.get_project(a)["port"] is None and c["port"] == "COM3"  # type: ignore[index]
    b = store.create_project("b", "COM4")["id"]
    store.update_project(b, port="COM3", take_port_from=c["id"])
    assert store.get_project(c["id"])["port"] is None  # type: ignore[index]
    assert store.get_project(b)["port"] == "COM3"  # type: ignore[index]
    # scheitert die Änderung, behält der Abgebende den Port
    with pytest.raises(sqlite3.IntegrityError):
        store.update_project(a, name="b", port="COM3", take_port_from=b)
    assert store.get_project(b)["port"] == "COM3"  # type: ignore[index]
    assert store.get_project(a)["port"] is None  # type: ignore[index]
    store.update_project(b, clear_port=True, baud=9600)
    assert store.get_project(b)["port"] is None and store.get_project(b)["baud"] == 9600  # type: ignore[index]


def test_migration_v2_to_v3(tmp_path) -> None:
    path = tmp_path / "v2.db"
    s = Store(path)
    a = s.create_project("a", "COM3")["id"]
    s.start_session(a, "connect", "COM3")
    s.add_line(a, "device", "raw", "x")
    s.close()
    conn = sqlite3.connect(path)
    try:  # zurück auf v2: ohne end_reason
        conn.execute("ALTER TABLE sessions DROP COLUMN end_reason")
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    finally:
        conn.close()

    s = Store(path)
    try:
        sess = s.get_session(a, 1)
        assert sess is not None and sess["end_reason"] is None and sess["port"] == "COM3"
        assert s.end_session(a, "port_removed") == 1
        assert s.get_session(a, 1)["end_reason"] == "port_removed"  # type: ignore[index]
        assert len(s.query_lines(LineFilter(project=a))[0]) == 1
    finally:
        s.close()
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    finally:
        conn.close()


ID_X = "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33"
ID_Y = "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d"


def test_create_project_with_given_id(store: Store) -> None:
    p = store.create_project("fw", "COM3", project_id=ID_X)
    assert p["id"] == ID_X and store.get_project(ID_X) == p
    with pytest.raises(sqlite3.IntegrityError):
        store.create_project("anders", project_id=ID_X)  # id vergeben
    assert [x["name"] for x in store.list_projects()] == ["fw"]


def test_rekey_project_moves_lines_and_sessions(store: Store) -> None:
    a = store.create_project("a", "COM3")["id"]
    b = store.create_project("b")["id"]
    store.start_session(a, "connect", "COM3")
    store.start_session(a, "rom_reset", "COM3")
    la = [store.add_line(a, "device", "raw", f"a{i}")["id"] for i in range(3)]
    lb = store.add_line(b, "device", "raw", "b0")

    moved = store.rekey_project(a, ID_X, name="a2", port="COM7", baud=9600)
    assert moved is not None
    assert (moved["id"], moved["name"], moved["port"], moved["baud"]) == (ID_X, "a2", "COM7", 9600)
    assert store.get_project(a) is None
    assert store.query_lines(LineFilter(project=a))[0] == []
    assert store.list_sessions(a) == [] and store.current_session(a) is None
    assert _ids(store.query_lines(LineFilter(project=ID_X))[0]) == la  # ids bleiben
    assert [s["session"] for s in store.list_sessions(ID_X)] == [2, 1]
    assert store.get_session(ID_X, 2)["counts"]["raw"] == 3  # type: ignore[index]
    # der Sitzungszähler läuft unter der neuen id weiter
    assert store.current_session(ID_X) == 2
    assert store.start_session(ID_X, "connect", "COM7") == 3
    assert store.add_line(ID_X, "system", "info", "weiter")["session"] == 3
    assert store.query_lines(LineFilter(project=b))[0] == [lb]  # anderes Projekt unberührt
    assert [p["id"] for p in store.list_projects()] == [ID_X, b]  # Reihenfolge (created) bleibt


def test_rekey_project_conflicts_change_nothing(store: Store) -> None:
    a = store.create_project("a")["id"]
    b = store.create_project("b", project_id=ID_Y)["id"]
    store.start_session(a, "connect", "COM3")
    line = store.add_line(a, "device", "raw", "x")
    with pytest.raises(sqlite3.IntegrityError):
        store.rekey_project(a, b)  # id vergeben
    with pytest.raises(sqlite3.IntegrityError):
        store.rekey_project(a, ID_X, name="B")  # Name vergeben: auch die id bleibt
    assert store.get_project(ID_X) is None and store.get_project(a)["name"] == "a"  # type: ignore[index]
    assert store.query_lines(LineFilter(project=a))[0] == [line]
    assert store.current_session(a) == 1
    assert store.rekey_project("gibt-es-nicht", ID_X) is None
    # danach funktionieren Schreibzugriffe normal weiter
    assert store.add_line(a, "device", "raw", "y")["session"] == 1


def test_unknown_schema_version_is_rejected(tmp_path) -> None:
    path = tmp_path / "neu.db"
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(SchemaError):
        Store(path)
