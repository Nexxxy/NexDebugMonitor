from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from dbgmon.parser import levels_at_least
from dbgmon.store import (
    KEEP,
    SCHEMA_VERSION,
    UNKNOWN_ID,
    UNKNOWN_NAME,
    LineFilter,
    SchemaError,
    Store,
    SystemProjectError,
    default_db_path,
    epoch_of,
)

MAC_1 = "24:0a:c4:12:34:56"
MAC_2 = "24:0a:c4:00:00:01"
MAC_3 = "f4:12:fa:aa:bb:cc"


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


def test_fresh_db_has_only_unknown_and_schema_v5(store: Store) -> None:
    [unknown] = store.list_projects()
    assert (unknown["id"], unknown["name"], unknown["port"]) == (UNKNOWN_ID, UNKNOWN_NAME, None)
    assert store.list_devices() == []
    conn = sqlite3.connect(store.path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 5
    finally:
        conn.close()


def test_project_crud(store: Store) -> None:
    a = store.create_project("alpha", "COM3", 921600)
    b = store.create_project("beta")
    assert a["baud"] == 921600 and b["port"] is None and b["baud"] == 115200
    assert a["id"] != b["id"] and len(a["id"]) == 36
    assert [p["name"] for p in store.list_projects()] == ["Unknown", "alpha", "beta"]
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
    assert [p["name"] for p in store.list_projects()] == ["Unknown", "alpha"]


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
    assert store.end_session(pid, "device_left") == 2
    s2 = store.get_session(pid, 2)
    assert s2 is not None and s2["end"] is not None and s2["end_reason"] == "device_left"
    assert store.end_session(pid, "port_removed") is None  # schon beendet
    assert store.get_session(pid, 2)["end_reason"] == "device_left"  # type: ignore[index]
    assert store.current_session(pid) == 2


def test_update_project_failure_changes_nothing(store: Store) -> None:
    a = store.create_project("a", "COM3")["id"]
    b = store.create_project("b", "COM3")["id"]  # mehrere Projekte dürfen denselben Port eintragen
    with pytest.raises(sqlite3.IntegrityError):
        store.update_project(a, name="b", port="COM4")
    assert store.get_project(a)["port"] == "COM3" and store.get_project(a)["name"] == "a"  # type: ignore[index]
    store.update_project(b, clear_port=True, baud=9600)
    assert store.get_project(b)["port"] is None and store.get_project(b)["baud"] == 9600  # type: ignore[index]


def test_migration_v2_to_current(tmp_path) -> None:
    path = tmp_path / "v2.db"
    s = Store(path)
    a = s.create_project("a", "COM3")["id"]
    s.start_session(a, "connect", "COM3")
    s.add_line(a, "device", "raw", "x")
    s.close()
    conn = sqlite3.connect(path)
    try:  # zurück auf v2: ohne end_reason, ohne Geräte-Tabellen
        conn.execute("ALTER TABLE sessions DROP COLUMN end_reason")
        conn.execute("DROP TABLE device_projects")
        conn.execute("DROP TABLE devices")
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
        assert s.upsert_device(MAC_1, a)[1] is True  # v3 → v5 lief mit
    finally:
        s.close()
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    finally:
        conn.close()


ID_X = "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33"
ID_Y = "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d"


def test_create_project_with_given_id(store: Store) -> None:
    p = store.create_project("fw", "COM3", project_id=ID_X)
    assert p["id"] == ID_X and store.get_project(ID_X) == p
    with pytest.raises(sqlite3.IntegrityError):
        store.create_project("anders", project_id=ID_X)  # id vergeben
    assert [x["name"] for x in store.list_projects()] == ["Unknown", "fw"]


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
    assert [p["id"] for p in store.list_projects()] == [UNKNOWN_ID, ID_X, b]  # Reihenfolge (created) bleibt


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


# ---------------------------------------------------------------- Geräte


def test_device_crud(store: Store) -> None:
    a = store.create_project("a")["id"]
    b = store.create_project("b")["id"]
    assert store.get_device(MAC_1) is None

    dev, created = store.upsert_device("24-0A-C4-12-34-56", a, chip="ESP32-D0WD-V3")
    assert created is True
    now = dev["first_seen"]
    assert dev == {"mac": MAC_1, "project_id": a, "label": None, "chip": "ESP32-D0WD-V3",
                   "first_seen": now, "last_seen": now,
                   "projects": [{"project_id": a, "added": now, "last_used": now}]}
    assert datetime.fromisoformat(dev["first_seen"]).tzinfo is not None and "." in dev["first_seen"]
    assert store.get_device("240AC4123456") == dev  # jedes Eingabeformat

    # label setzen; chip bleibt (KEEP ist Standard); der Eintrag bleibt unverändert
    dev2, created = store.upsert_device(MAC_1, a, label="Wohnzimmer")
    assert created is False
    assert (dev2["label"], dev2["chip"]) == ("Wohnzimmer", "ESP32-D0WD-V3")
    assert dev2["first_seen"] == dev["first_seen"] and dev2["projects"] == dev["projects"]
    # für b zusätzlich eintragen: a behält das Gerät, b ist das letzte Projekt; label unverändert
    dev3, created = store.upsert_device(MAC_1, b, label=KEEP)
    assert created is False
    assert dev3["project_id"] == b and dev3["label"] == "Wohnzimmer"
    assert [e["project_id"] for e in dev3["projects"]] == [b, a]
    assert dev3["projects"][1] == dev["projects"][0]
    # None löscht label bzw. chip
    dev4, _ = store.upsert_device(MAC_1, b, label=None, chip=None)
    assert dev4["label"] is None and dev4["chip"] is None
    assert dev4["last_seen"] == dev["last_seen"]  # upsert ist keine Sichtung
    assert [d["mac"] for d in store.list_devices(a)] == [MAC_1] == [d["mac"] for d in store.list_devices(b)]

    assert store.delete_device(MAC_1) is True  # ohne Projekt: das ganze Gerät
    assert store.delete_device(MAC_1) is False
    assert store.get_device(MAC_1) is None
    assert store.list_devices(a) == [] and store.list_devices(b) == []


def test_delete_device_entry(store: Store) -> None:
    a = store.create_project("a")["id"]
    b = store.create_project("b")["id"]
    store.upsert_device(MAC_1, a, label="L")
    store.upsert_device(MAC_1, b)
    assert store.delete_device(MAC_1, b) is True  # nur der Eintrag für b
    assert store.delete_device(MAC_1, b) is False
    dev = store.get_device(MAC_1)
    assert dev is not None and dev["project_id"] == a and dev["label"] == "L"
    assert [e["project_id"] for e in dev["projects"]] == [a]
    assert store.delete_device(MAC_2, a) is False  # unbekannte MAC
    # der letzte Eintrag: das Gerät ist danach gelöscht
    assert store.delete_device(MAC_1, a) is True
    assert store.get_device(MAC_1) is None and store.list_devices() == []


def test_device_invalid_mac_and_unknown_project(store: Store) -> None:
    a = store.create_project("a")["id"]
    for call in (
        lambda: store.upsert_device("24:0a:c4", a),
        lambda: store.get_device("xx:0a:c4:12:34:56"),
        lambda: store.delete_device(""),
        lambda: store.touch_device("24:0a:c4:12:34:56:78"),
    ):
        with pytest.raises(ValueError):
            call()
    with pytest.raises(sqlite3.IntegrityError):  # Fremdschlüssel: Projekt muss existieren
        store.upsert_device(MAC_1, "gibt-es-nicht")
    assert store.list_devices() == []
    store.upsert_device(MAC_1, a)
    with pytest.raises(sqlite3.IntegrityError):  # auch beim Hinzufügen eines Eintrags
        store.upsert_device(MAC_1, "gibt-es-nicht", label="neu")
    dev = store.get_device(MAC_1)
    assert dev is not None and dev["project_id"] == a and len(dev["projects"]) == 1
    assert dev["label"] is None  # nichts geändert


def test_touch_device(store: Store) -> None:
    a = store.create_project("a")["id"]
    assert store.touch_device(MAC_1) is False
    dev, _ = store.upsert_device(MAC_1, a, label="x", chip="ESP32")
    later = dev["last_seen"]
    while later == dev["last_seen"]:  # Millisekunden-Auflösung
        assert store.touch_device(MAC_1) is True
        later = store.get_device(MAC_1)["last_seen"]  # type: ignore[index]
    got = store.get_device(MAC_1)
    assert got is not None and got["chip"] == "ESP32" and got["label"] == "x"  # chip=None ändert nichts
    assert got["first_seen"] == dev["first_seen"] and got["last_seen"] > dev["last_seen"]
    assert store.touch_device(MAC_1, chip="ESP32-D0WD-V3") is True
    assert store.get_device(MAC_1)["chip"] == "ESP32-D0WD-V3"  # type: ignore[index]
    assert got["projects"] == dev["projects"]  # ohne project_id bleibt last_used


def test_touch_device_sets_last_project(store: Store) -> None:
    a = store.create_project("a")["id"]
    b = store.create_project("b")["id"]
    c = store.create_project("c")["id"]
    store.upsert_device(MAC_1, a)
    store.upsert_device(MAC_1, b)
    assert store.get_device(MAC_1)["project_id"] == b  # type: ignore[index]
    before = store.get_device(MAC_1)["projects"][1]["last_used"]  # type: ignore[index]
    while True:  # Millisekunden-Auflösung: so lange, bis a später benutzt ist als b
        assert store.touch_device(MAC_1, project_id=a) is True
        dev = store.get_device(MAC_1)
        assert dev is not None
        if dev["project_id"] == a:
            break
    assert [e["project_id"] for e in dev["projects"]] == [a, b]
    assert dev["projects"][0]["last_used"] > before
    # ein Projekt ohne Eintrag legt keinen an
    assert store.touch_device(MAC_1, project_id=c) is True
    assert [e["project_id"] for e in store.get_device(MAC_1)["projects"]] == [a, b]  # type: ignore[index]


def test_list_devices_sorted_by_project_then_mac(store: Store) -> None:
    # Projekt "z" zuerst angelegt: sortiert wird nach Projekt-Reihenfolge, nicht nach Name/id
    z = store.create_project("z", project_id=ID_X)["id"]
    a = store.create_project("a", project_id=ID_Y)["id"]
    store.upsert_device(MAC_3, a)
    store.upsert_device(MAC_1, z)
    store.upsert_device(MAC_2, a)
    store.upsert_device(MAC_3.upper(), a)  # dieselbe MAC: kein zweites Gerät
    assert [(d["project_id"], d["mac"]) for d in store.list_devices()] == [(z, MAC_1), (a, MAC_2), (a, MAC_3)]
    assert [d["mac"] for d in store.list_devices(a)] == [MAC_2, MAC_3]
    assert store.list_devices("gibt-es-nicht") == []
    # zusätzlich für z eingetragen: MAC_3 sortiert nach seinem letzten Projekt (z), der
    # Filter liefert es für beide Projekte
    store.upsert_device(MAC_3, z)
    assert [(d["project_id"], d["mac"]) for d in store.list_devices()] == [(z, MAC_1), (z, MAC_3), (a, MAC_2)]
    assert [d["mac"] for d in store.list_devices(a)] == [MAC_2, MAC_3]
    assert [d["mac"] for d in store.list_devices(z)] == [MAC_1, MAC_3]


def test_delete_project_removes_only_its_entries(store: Store) -> None:
    a = store.create_project("a")["id"]
    b = store.create_project("b")["id"]
    store.upsert_device(MAC_1, a)
    store.upsert_device(MAC_2, b, label="beide")
    store.upsert_device(MAC_2, a)  # MAC_2: für b und a, a ist das letzte Projekt
    store.upsert_device(MAC_3, b)
    assert store.delete_project(a) is True
    # MAC_1 hatte nur a: gelöscht; MAC_2 bleibt mit b (jetzt sein letztes Projekt)
    assert [d["mac"] for d in store.list_devices()] == [MAC_2, MAC_3]
    assert store.get_device(MAC_1) is None
    dev = store.get_device(MAC_2)
    assert dev is not None and dev["project_id"] == b and dev["label"] == "beide"
    assert [e["project_id"] for e in dev["projects"]] == [b]
    # MAC_1 ist neu für ein anderes Projekt
    assert store.upsert_device(MAC_1, b)[1] is True


def test_clear_project_keeps_devices(store: Store) -> None:
    a = store.create_project("a")["id"]
    store.start_session(a, "connect", "COM3")
    store.add_line(a, "device", "raw", "x")
    dev, _ = store.upsert_device(MAC_1, a, label="board")
    store.clear_project(a)
    assert store.list_devices(a) == [dev]


def test_rekey_project_moves_devices(store: Store) -> None:
    a = store.create_project("a")["id"]
    b = store.create_project("b")["id"]
    store.upsert_device(MAC_1, a, label="eins")
    store.upsert_device(MAC_2, a)
    store.upsert_device(MAC_3, b)
    store.upsert_device(MAC_3, a)  # MAC_3: für b und a
    entry = store.get_device(MAC_3)["projects"][0]  # type: ignore[index]
    assert store.rekey_project(a, ID_X) is not None
    assert store.list_devices(a) == []
    moved = store.list_devices(ID_X)
    assert [(d["mac"], d["label"]) for d in moved] == [(MAC_2, None), (MAC_1, "eins"), (MAC_3, None)]
    assert [d["mac"] for d in store.list_devices(b)] == [MAC_3]
    # der Eintrag zieht samt added/last_used mit, MAC_3 bleibt auch für b eingetragen
    dev = store.get_device(MAC_3)
    assert dev is not None and dev["project_id"] == ID_X
    assert dev["projects"][0] == {**entry, "project_id": ID_X}
    assert [e["project_id"] for e in dev["projects"]] == [ID_X, b]


def test_rekey_conflict_keeps_devices(store: Store) -> None:
    a = store.create_project("a")["id"]
    b = store.create_project("b", project_id=ID_Y)["id"]
    store.upsert_device(MAC_1, a)
    with pytest.raises(sqlite3.IntegrityError):
        store.rekey_project(a, b)  # id vergeben: nichts geändert
    assert store.get_device(MAC_1)["project_id"] == a  # type: ignore[index]
    assert store.list_devices(b) == []


def test_migration_v3_to_current(tmp_path) -> None:
    path = tmp_path / "v3.db"
    s = Store(path)
    a = s.create_project("a", "COM3")["id"]
    s.start_session(a, "connect", "COM3")
    line = s.add_line(a, "device", "raw", "x")
    s.close()
    conn = sqlite3.connect(path)
    try:  # zurück auf v3: ohne Geräte-Tabellen
        conn.execute("DROP TABLE device_projects")
        conn.execute("DROP TABLE devices")
        conn.execute("PRAGMA user_version = 3")
        conn.commit()
    finally:
        conn.close()

    s = Store(path)
    try:
        assert s.list_devices() == []
        assert s.query_lines(LineFilter(project=a))[0] == [line]
        dev, created = s.upsert_device(MAC_1, a, chip="ESP32")
        assert created and dev["project_id"] == a
        assert s.delete_project(a) is True and s.list_devices() == []
    finally:
        s.close()
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        assert "device_projects_project" in indexes
    finally:
        conn.close()

    s = Store(path)  # idempotent
    try:
        assert s.list_devices() == []
    finally:
        s.close()


# Schema v4: ein Gerät gehört genau einem Projekt (Spalte devices.project_id)
_V4_DEVICES = """
CREATE TABLE devices (
    mac        TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON UPDATE CASCADE ON DELETE CASCADE,
    label      TEXT,
    chip       TEXT,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL
)
"""


def test_migration_v4_to_v5(tmp_path) -> None:
    path = tmp_path / "v4.db"
    s = Store(path)
    a = s.create_project("a", "COM3")["id"]
    b = s.create_project("b", "COM4")["id"]
    s.start_session(a, "connect", "COM3")
    line = s.add_line(a, "device", "raw", "x")
    s.close()
    t1, t2, t3 = (f"2026-11-0{d}T10:00:00.000+01:00" for d in (1, 2, 3))
    _raw(
        path,
        ("DROP TABLE device_projects", ()),
        ("DROP TABLE devices", ()),
        (_V4_DEVICES, ()),
        ("CREATE INDEX devices_project ON devices(project_id, mac)", ()),
        ("INSERT INTO devices VALUES (?, ?, 'eins', 'ESP32', ?, ?)", (MAC_1, a, t1, t2)),
        ("INSERT INTO devices VALUES (?, ?, NULL, NULL, ?, ?)", (MAC_2, b, t2, t3)),
        # Altlast (nur bei ausgeschalteter Fremdschlüsselprüfung möglich): Projekt fehlt
        ("INSERT INTO devices VALUES (?, 'weg', NULL, NULL, ?, ?)", (MAC_3, t1, t1)),
        ("PRAGMA user_version = 4", ()),
    )

    s = Store(path)
    try:
        dev1 = s.get_device(MAC_1)
        assert dev1 == {"mac": MAC_1, "label": "eins", "chip": "ESP32", "first_seen": t1, "last_seen": t2,
                        "projects": [{"project_id": a, "added": t1, "last_used": t2}], "project_id": a}
        dev2 = s.get_device(MAC_2)
        assert dev2 is not None and dev2["projects"] == [{"project_id": b, "added": t2, "last_used": t3}]
        assert s.get_device(MAC_3) is None  # ohne gültigen Eintrag entfällt das Gerät
        assert s.query_lines(LineFilter(project=a))[0] == [line]
        # das neue Schema gilt: dasselbe Gerät für ein zweites Projekt
        dev, created = s.upsert_device(MAC_1, b)
        assert created is False and [e["project_id"] for e in dev["projects"]] == [b, a]
        assert s.delete_project(a) is True
        assert [e["project_id"] for e in s.get_device(MAC_1)["projects"]] == [b]  # type: ignore[index]
    finally:
        s.close()
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"devices", "device_projects"} <= tables and "devices_v4" not in tables
        cols = {r[1] for r in conn.execute("PRAGMA table_info(devices)")}
        assert cols == {"mac", "label", "chip", "first_seen", "last_seen"}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        assert "device_projects_project" in indexes and "devices_project" not in indexes
    finally:
        conn.close()

    s = Store(path)  # idempotent
    try:
        assert [d["mac"] for d in s.list_devices()] == [MAC_2, MAC_1]
    finally:
        s.close()


def test_devices_survive_reopen(tmp_path) -> None:
    path = tmp_path / "h.db"
    s = Store(path)
    a = s.create_project("a")["id"]
    dev, _ = s.upsert_device(MAC_1, a, label="L", chip="ESP32-S3")
    s.close()
    s = Store(path)
    try:
        assert s.list_devices() == [dev]
    finally:
        s.close()


# ---------------------------------------------------------------- System-Projekt Unknown


def _raw(path, *statements: tuple[str, tuple]) -> None:
    """SQL direkt auf der Datei (ohne Store), z. B. um einen Altbestand herzustellen."""
    conn = sqlite3.connect(path)
    try:
        for sql, args in statements:
            conn.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def test_unknown_is_created_once_and_listed_first(tmp_path) -> None:
    path = tmp_path / "h.db"
    s = Store(path)
    a = s.create_project("a")["id"]
    created = s.get_project(UNKNOWN_ID)["created"]  # type: ignore[index]
    s.close()
    s = Store(path)  # idempotent
    try:
        assert [p["id"] for p in s.list_projects()] == [UNKNOWN_ID, a]
        assert s.get_project(UNKNOWN_ID)["created"] == created  # type: ignore[index]
    finally:
        s.close()


def test_existing_projects_named_unknown_are_renamed(tmp_path) -> None:
    path = tmp_path / "h.db"
    s = Store(path)
    a = s.create_project("a")["id"]
    s.close()
    # Altbestand: noch kein System-Projekt, dafür Projekte mit dem reservierten Namen
    _raw(
        path,
        ("DELETE FROM projects WHERE id = ?", (UNKNOWN_ID,)),
        ("UPDATE projects SET name = 'UNKNOWN' WHERE id = ?", (a,)),
        ("INSERT INTO projects (id, name, baud, created) VALUES ('x1', 'unknown-1', 115200, 'z')", ()),
    )
    s = Store(path)
    try:
        names = {p["id"]: p["name"] for p in s.list_projects()}
        assert names == {UNKNOWN_ID: "Unknown", a: "Unknown-2", "x1": "unknown-1"}
    finally:
        s.close()
    s = Store(path)  # einmalig: erneutes Öffnen benennt nichts mehr um
    try:
        assert s.get_project(a)["name"] == "Unknown-2"  # type: ignore[index]
    finally:
        s.close()


def test_project_with_nil_id_gets_new_id(tmp_path) -> None:
    path = tmp_path / "h.db"
    s = Store(path)
    a = s.create_project("alt", "COM3")["id"]
    s.start_session(a, "connect", "COM3")
    line = s.add_line(a, "device", "raw", "x")
    s.upsert_device(MAC_1, a)
    s.close()
    _raw(
        path,
        ("DELETE FROM projects WHERE id = ?", (UNKNOWN_ID,)),
        ("UPDATE projects SET id = ? WHERE id = ?", (UNKNOWN_ID, a)),
        ("UPDATE lines SET project = ? WHERE project = ?", (UNKNOWN_ID, a)),
        ("UPDATE sessions SET project = ? WHERE project = ?", (UNKNOWN_ID, a)),
        ("UPDATE device_projects SET project_id = ? WHERE project_id = ?", (UNKNOWN_ID, a)),
    )
    s = Store(path)
    try:
        unknown, alt = s.list_projects()
        assert (unknown["id"], unknown["name"]) == (UNKNOWN_ID, UNKNOWN_NAME)
        assert alt["name"] == "alt" and alt["id"] not in (UNKNOWN_ID, a) and alt["port"] == "COM3"
        assert s.query_lines(LineFilter(project=alt["id"]))[0] == [line]
        assert s.current_session(alt["id"]) == 1 and s.current_session(UNKNOWN_ID) is None
        assert s.get_device(MAC_1)["project_id"] == alt["id"]  # type: ignore[index]
        assert s.query_lines(LineFilter(project=UNKNOWN_ID))[0] == []
    finally:
        s.close()


def test_unknown_name_and_id_are_reserved(store: Store, pid: str) -> None:
    for call in (
        lambda: store.create_project("unknown"),
        lambda: store.create_project(" UNKNOWN "),
        lambda: store.create_project("x", project_id=UNKNOWN_ID),
        lambda: store.update_project(pid, name="Unknown"),
        lambda: store.rekey_project(pid, UNKNOWN_ID),
        lambda: store.rekey_project(pid, ID_X, name="unknown"),
    ):
        with pytest.raises(sqlite3.IntegrityError):
            call()
    assert store.get_project(pid)["name"] == "test"  # type: ignore[index]
    assert store.get_project(ID_X) is None


def test_unknown_cannot_be_changed_but_cleared(store: Store) -> None:
    for call in (
        lambda: store.update_project(UNKNOWN_ID, name="anders"),
        lambda: store.update_project(UNKNOWN_ID, port="COM3"),
        lambda: store.rekey_project(UNKNOWN_ID, ID_X),
        lambda: store.delete_project(UNKNOWN_ID),
    ):
        with pytest.raises(SystemProjectError):
            call()
    assert store.get_project(UNKNOWN_ID)["name"] == UNKNOWN_NAME  # type: ignore[index]
    store.start_session(UNKNOWN_ID, "connect", "COM3")
    store.add_line(UNKNOWN_ID, "device", "raw", "x")
    assert store.clear_project(UNKNOWN_ID) == (1, 1)
    assert store.get_project(UNKNOWN_ID) is not None


# ---------------------------------------------------------------- Sitzungen je Verbindung


def _session(store: Store, project: str, nr: int) -> dict:
    s = store.get_session(project, nr)
    assert s is not None
    return s


def test_start_session_ends_only_same_port(store: Store, pid: str) -> None:
    assert store.start_session(pid, "connect", "COM3") == 1
    assert store.start_session(pid, "connect", "COM4") == 2
    assert _session(store, pid, 1)["end"] is None  # anderer Port: läuft weiter
    assert store.start_session(pid, "rom_reset", "com3") == 3  # Schreibweise egal
    assert _session(store, pid, 1)["end"] is not None and _session(store, pid, 1)["end_reason"] is None
    assert _session(store, pid, 2)["end"] is None
    assert store.current_session(pid) == 3

    # ausdrückliche Sitzung: Zeile und Zähler gehören zu ihr
    on_2 = store.add_line(pid, "device", "warn", "von COM4", session=2)
    on_3 = store.add_line(pid, "device", "error", "von COM3", session=3)
    latest = store.add_line(pid, "host", "info", "mark")  # ohne: zuletzt begonnene
    assert (on_2["session"], on_3["session"], latest["session"]) == (2, 3, 3)
    s2 = _session(store, pid, 2)
    assert (s2["first_id"], s2["last_id"], s2["counts"]["warn"]) == (on_2["id"], on_2["id"], 1)
    s3 = _session(store, pid, 3)
    assert (s3["first_id"], s3["last_id"], s3["counts"]["error"]) == (on_3["id"], latest["id"], 1)
    assert [x["text"] for x in store.query_lines(LineFilter(project=pid, session=2))[0]] == ["von COM4"]


def test_start_session_with_and_without_port(store: Store, pid: str) -> None:
    store.start_session(pid, "connect", None)  # 1: ohne Port
    store.start_session(pid, "connect", "COM4")  # 2: beendet die Sitzung ohne Port
    assert _session(store, pid, 1)["end"] is not None
    store.start_session(pid, "connect", "COM5")  # 3
    assert _session(store, pid, 2)["end"] is None
    assert store.start_session(pid, "clear", None) == 4  # ohne Port: beendet alle offenen
    assert _session(store, pid, 2)["end"] is not None and _session(store, pid, 3)["end"] is not None
    assert _session(store, pid, 4)["end"] is None


def test_end_session_by_number_or_port(store: Store, pid: str) -> None:
    store.start_session(pid, "connect", "COM3")  # 1
    store.start_session(pid, "connect", "COM4")  # 2
    assert store.end_session(pid, "device_left", port="com3") == 1
    assert _session(store, pid, 1)["end_reason"] == "device_left"
    assert _session(store, pid, 2)["end"] is None
    assert store.end_session(pid, "device_left", port="COM3") is None  # schon beendet
    assert store.end_session(pid, "port_removed", session=1) is None
    assert store.end_session(pid, "port_removed", session=2) == 2
    assert _session(store, pid, 2)["end_reason"] == "port_removed"
    assert store.end_session(pid, "port_removed") is None  # zuletzt begonnene ist zu
    assert store.current_session(pid) == 2


def test_set_boot_reason_on_given_session(store: Store, pid: str) -> None:
    store.start_session(pid, "connect", "COM3")
    store.start_session(pid, "connect", "COM4")
    store.set_boot_reason(pid, "ESP_RST_PANIC", session=1)
    store.set_boot_reason(pid, "ESP_RST_POWERON")
    assert _session(store, pid, 1)["boot_reason"] == "ESP_RST_PANIC"
    assert _session(store, pid, 2)["boot_reason"] == "ESP_RST_POWERON"


# ---------------------------------------------------------------- Zeilen verschieben


def test_move_lines_from_unknown(store: Store, pid: str) -> None:
    tz = timezone(timedelta(hours=1))
    base = datetime(2026, 11, 13, 14, 0, 0, tzinfo=tz)
    U = UNKNOWN_ID
    # zwei unbekannte Boards gleichzeitig in Unknown: COM3 (Sitzungen 1, 3) und COM4 (2)
    store.start_session(U, "connect", "COM3")
    store.start_session(U, "connect", "COM4")
    src = [
        store.add_line(U, "system", "info", "Session 1 started (connect)", session=1, when=base),
        store.add_line(U, "device", "raw", "rst:0x1", session=1, when=base + timedelta(seconds=1)),
        store.add_line(U, "device", "info", "von COM4", session=2, when=base + timedelta(seconds=2)),
    ]
    store.start_session(U, "rom_reset", "COM3", boot_reason="ESP_RST_SW")
    src += [
        store.add_line(U, "device", "warn", "w", raw="\x1b[0;34m5 ] w", device_ms=5, session=3,
                       when=base + timedelta(seconds=3)),
        store.add_line(U, "device", "raw", "prompt> ", partial=True, session=3,
                       when=base + timedelta(seconds=4)),
    ]
    # im Ziel läuft schon eine Sitzung an COM3 (endet) und eine an COM4 (läuft weiter)
    store.start_session(pid, "connect", "COM3")  # 1
    store.start_session(pid, "connect", "COM4")  # 2
    last_before = store.last_id

    moved, first_old, last_old, nr = store.move_lines(U, [3, 1], pid, port="COM3")

    from_com3 = [src[0], src[1], src[3], src[4]]
    assert (first_old, last_old, nr) == (src[0]["id"], src[4]["id"], 3)
    assert [m["id"] for m in moved] == list(range(last_before + 1, last_before + 5))  # neue ids
    keys = ("ts", "source", "level", "device_ms", "text", "raw", "partial")
    assert [{k: m[k] for k in keys} for m in moved] == [{k: x[k] for k in keys} for x in from_com3]
    assert all(m["session"] == 3 for m in moved)
    assert store.last_id == moved[-1]["id"]
    assert store.query_lines(LineFilter(project=pid, session=3))[0] == moved

    sess = _session(store, pid, 3)
    assert (sess["reason"], sess["port"], sess["boot_reason"]) == ("assign", "COM3", "ESP_RST_SW")
    assert sess["start"] == src[0]["ts"] and sess["end"] is None
    assert (sess["first_id"], sess["last_id"]) == (moved[0]["id"], moved[-1]["id"])
    assert sess["counts"] == {"debug": 0, "info": 0, "warn": 1, "error": 0, "raw": 2}
    assert _session(store, pid, 1)["end"] is not None  # gleicher Port: beendet
    assert _session(store, pid, 2)["end"] is None  # COM4 läuft weiter
    assert store.current_session(pid) == 3

    # Unknown: nur noch COM4; die verschobenen Sitzungen sind weg
    assert store.query_lines(LineFilter(project=U))[0] == [src[2]]
    assert [s["session"] for s in store.list_sessions(U)] == [2]
    assert store.current_session(U) == 2
    assert store.add_line(U, "device", "raw", "weiter")["session"] == 2


def test_move_lines_without_lines_starts_only_the_session(store: Store, pid: str) -> None:
    assert store.move_lines(UNKNOWN_ID, [], pid, port="COM3") == ([], None, None, 1)
    store.start_session(UNKNOWN_ID, "connect", "COM3")  # Sitzung ohne Zeilen
    moved, first_old, last_old, nr = store.move_lines(UNKNOWN_ID, [1], pid, port="COM3")
    assert (moved, first_old, last_old, nr) == ([], None, None, 2)
    s = _session(store, pid, 2)
    assert s["reason"] == "assign" and s["first_id"] is None and s["start"] is not None
    assert _session(store, pid, 1)["end"] is not None
    assert store.list_sessions(UNKNOWN_ID) == [] and store.current_session(UNKNOWN_ID) is None
    with pytest.raises(ValueError):
        store.move_lines(pid, [1], pid)


def test_move_lines_is_one_transaction(store: Store, pid: str) -> None:
    store.start_session(UNKNOWN_ID, "connect", "COM3")
    before = [store.add_line(UNKNOWN_ID, "device", "raw", t)["id"] for t in ("ok", "boom")]
    # das Einfügen der zweiten Zeile ins Ziel scheitert
    _raw(store.path, (
        f"CREATE TRIGGER fail BEFORE INSERT ON lines WHEN NEW.project <> '{UNKNOWN_ID}' AND NEW.text = 'boom'"
        " BEGIN SELECT RAISE(ABORT, 'boom'); END", (),
    ))
    with pytest.raises(sqlite3.IntegrityError):
        store.move_lines(UNKNOWN_ID, [1], pid, port="COM3")
    assert _ids(store.query_lines(LineFilter(project=UNKNOWN_ID))[0]) == before
    assert [s["session"] for s in store.list_sessions(UNKNOWN_ID)] == [1]
    assert store.query_lines(LineFilter(project=pid))[0] == []
    assert store.list_sessions(pid) == [] and store.current_session(pid) is None
    assert store.last_id == before[-1]
