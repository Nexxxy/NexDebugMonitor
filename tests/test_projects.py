"""Mehrere Projekte: Verwaltung, Trennung, Clear, Löschen, Migration v1 → v2."""

from __future__ import annotations

import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import FakeFactory, wait_until
from dbgmon import cli
from dbgmon import store as store_mod
from dbgmon.projects import ProjectError, ProjectManager, validate_name
from dbgmon.server import create_app
from dbgmon.store import LineFilter, Store

# Schema des Stands vor den Projekten (Git 066f5ae, src/dbgmon/store.py)
V1_SCHEMA = """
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


def _assert_error(resp, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) == {"error"} and body["error"]["code"] == code and body["error"]["message"]


def _texts(client: TestClient, project: str, query: str = "") -> list[str]:
    lines = client.get(f"/api/lines?project={project}&last=10000{query}").json()["lines"]
    return [x["text"] for x in lines]


def _later(delay: float, fn) -> threading.Timer:
    t = threading.Timer(delay, fn)
    t.start()
    return t


@pytest.fixture
def two(store: Store, factory: FakeFactory, manager: ProjectManager):
    """Zwei Projekte ``a`` (COM3) und ``b`` (COM4) mit Fake-Serial."""
    a = manager.create("a", "COM3")
    b = manager.create("b", "COM4")
    with TestClient(create_app(manager)) as client:
        for name in ("a", "b"):
            mon = manager.get(name)
            wait_until(lambda mon=mon: mon.status()["state"] == "connected")
        yield SimpleNamespace(
            client=client, manager=manager, store=store, factory=factory, a=a["id"], b=b["id"]
        )


def _inject(ctx, port: str, project: str, data: bytes, expect: str) -> None:
    ctx.factory.port(port).inject(data)
    wait_until(lambda: expect in _texts(ctx.client, project))


# ---------------------------------------------------------------- Verwaltung


def test_status_and_project_list(two) -> None:
    c = two.client
    body = c.get("/api/status").json()
    assert [p["name"] for p in body["projects"]] == ["a", "b"]
    assert [p["port"] for p in body["projects"]] == ["COM3", "COM4"]
    listed = c.get("/api/projects").json()
    assert set(listed) == {"projects"}
    assert [p["id"] for p in listed["projects"]] == [two.a, two.b]
    assert c.get(f"/api/projects/{two.a}").json()["name"] == "a"
    assert c.get("/api/projects/B").json()["id"] == two.b  # Name ohne Beachtung der Schreibweise
    _assert_error(c.get("/api/projects/zzz"), 404, "not_found")


def test_create_starts_connection_immediately(two) -> None:
    c = two.client
    r = c.post("/api/projects", json={"name": "neu", "port": "COM9", "baud": 9600})
    assert r.status_code == 201
    st = r.json()
    assert st["name"] == "neu" and st["port"] == "COM9" and st["baud"] == 9600 and st["created"]
    wait_until(lambda: c.get("/api/projects/neu").json()["state"] == "connected")
    texts = _texts(c, "neu", "&source=system")
    assert texts[0] == "Project created, port COM9 at 9600 baud"
    assert "Session 1 started (connect)" in texts

    r = c.post("/api/projects", json={"name": "ohne"})
    assert r.status_code == 201
    st = r.json()
    assert st["port"] is None and st["baud"] == 115200 and st["state"] == "no_port"
    assert st["last_error"] is None
    assert _texts(c, "ohne", "&source=system")[0] == "Project created, no port configured"


def test_create_validation(two) -> None:
    c = two.client
    for body in (
        {},
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 41},
        {"name": "mit\ttab"},
        {"name": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33"},
        {"name": 5},
        {"name": "ok", "baud": 0},
        {"name": "ok", "baud": "schnell"},
        {"name": "ok", "port": ""},
    ):
        _assert_error(c.post("/api/projects", json=body), 400, "invalid_param")
    assert c.post("/api/projects", json={"name": "x" * 40}).status_code == 201


def test_validate_name_strips_whitespace() -> None:
    assert validate_name("  wetter ") == "wetter"
    with pytest.raises(ProjectError):
        validate_name("6F1C0A528D3E4B7A9C215E0D4F7A1B33")  # UUID ohne Bindestriche


def test_name_taken(two) -> None:
    c = two.client
    _assert_error(c.post("/api/projects", json={"name": "A"}), 409, "name_taken")
    _assert_error(c.patch("/api/projects/b", json={"name": "A"}), 409, "name_taken")
    # eigener Name in anderer Schreibweise ist erlaubt
    st = c.patch("/api/projects/a", json={"name": "A"}).json()
    assert st["name"] == "A" and st["id"] == two.a
    assert two.store.get_project(two.a)["name"] == "A"


def test_port_in_use(two) -> None:
    c = two.client
    _assert_error(c.post("/api/projects", json={"name": "c", "port": "com3"}), 409, "port_in_use")
    _assert_error(c.patch("/api/projects/b", json={"port": "COM3"}), 409, "port_in_use")
    assert c.get("/api/projects/b").json()["port"] == "COM4"  # nichts geändert
    # der eigene Port ist kein Konflikt; URL-Ports sind ausgenommen
    assert c.patch("/api/projects/a", json={"port": "COM3"}).status_code == 200
    assert c.post("/api/projects", json={"name": "l1", "port": "loop://"}).status_code == 201
    assert c.post("/api/projects", json={"name": "l2", "port": "loop://"}).status_code == 201


def test_rename_keeps_connection(two) -> None:
    c = two.client
    before = c.get("/api/projects/a").json()
    st = c.patch("/api/projects/a", json={"name": "wetterstation"}).json()
    assert st["name"] == "wetterstation" and st["session"] == before["session"]
    assert st["state"] == "connected" and len(two.factory.opened) == 2
    _assert_error(c.get("/api/lines?project=a"), 404, "not_found")
    assert c.get("/api/lines?project=wetterstation").status_code == 200


def test_delete_project(two) -> None:
    c = two.client
    ser = two.factory.port("COM3")
    b_before = _texts(c, "b")
    assert c.delete("/api/projects/a").json() == {"deleted": True}
    assert not ser.is_open
    _assert_error(c.get("/api/projects/a"), 404, "not_found")
    _assert_error(c.get("/api/lines?project=a"), 404, "not_found")
    _assert_error(c.delete("/api/projects/a"), 404, "not_found")
    assert [p["name"] for p in c.get("/api/projects").json()["projects"]] == ["b"]
    assert two.store.query_lines(LineFilter(project=two.a))[0] == []
    assert two.store.list_sessions(two.a) == []
    assert _texts(c, "b")[: len(b_before)] == b_before
    # der Port ist wieder frei
    assert c.post("/api/projects", json={"name": "c", "port": "COM3"}).status_code == 201


# ---------------------------------------------------------------- vorgegebene id, Umschlüsseln

ID_X = "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33"
ID_Y = "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d"


def test_create_with_given_id(two) -> None:
    c = two.client
    r = c.post("/api/projects", json={"name": "fw", "port": "COM9", "id": ID_X.upper()})
    assert r.status_code == 201
    st = r.json()
    assert st["id"] == ID_X and st["name"] == "fw" and st["port"] == "COM9"  # kleingeschrieben
    wait_until(lambda: c.get(f"/api/projects/{ID_X}").json()["state"] == "connected")
    assert c.get(f"/api/projects/{ID_X.upper()}").json()["id"] == ID_X
    n_lines = len(_texts(c, ID_X))

    # wiederholt: 200, unverändert — name/port/baud des Requests zählen nicht
    r = c.post("/api/projects", json={"name": "anders", "port": "COM8", "baud": 9600, "id": ID_X})
    assert r.status_code == 200
    again = r.json()
    assert (again["id"], again["name"], again["port"], again["baud"]) == (ID_X, "fw", "COM9", 115200)
    assert c.get("/api/projects/anders").status_code == 404
    assert len(_texts(c, ID_X)) == n_lines  # keine Zeile, kein neuer Verbindungsaufbau
    assert len(two.factory.opened) == 3
    # auch mit einem Namen, den ein anderes Projekt hat: es zählt nur die id
    assert c.post("/api/projects", json={"name": "a", "id": ID_X}).status_code == 200
    assert [p["name"] for p in c.get("/api/projects").json()["projects"]] == ["a", "b", "fw"]


def test_create_with_invalid_id(two) -> None:
    c = two.client
    for bad in (
        "",
        "kein-uuid",
        ID_X.replace("-", ""),  # ohne Bindestriche
        "{" + ID_X + "}",
        " " + ID_X,
        ID_X[:-1] + "g",
        "urn:uuid:" + ID_X,
        5,
    ):
        _assert_error(c.post("/api/projects", json={"name": "fw", "id": bad}), 400, "invalid_param")
    c.post("/api/projects", json={"name": "fw", "id": ID_X})
    # Felder werden auch geprüft, wenn es die id schon gibt
    _assert_error(c.post("/api/projects", json={"name": "fw", "id": ID_X, "baud": 0}), 400, "invalid_param")
    _assert_error(c.post("/api/projects", json={"name": "", "id": ID_X}), 400, "invalid_param")


def test_create_with_new_id_name_taken(two) -> None:
    r = two.client.post("/api/projects", json={"name": "A", "id": ID_X})
    _assert_error(r, 409, "name_taken")
    message = r.json()["error"]["message"]
    assert two.a in message and "PATCH" in message and ID_X in message
    assert two.client.get(f"/api/projects/{ID_X}").status_code == 404


def test_rekey_moves_history_and_reopens_port(two) -> None:
    c = two.client
    boot = "rst:0x1 (POWERON_RESET)"
    _inject(two, "COM3", "a", f"vor dem Umschluesseln\r\n{boot}\r\n".encode(), boot)
    old_lines = c.get(f"/api/lines?project={two.a}&last=10000").json()["lines"]
    old_sessions = c.get(f"/api/sessions?project={two.a}").json()["sessions"]
    assert [s["session"] for s in old_sessions] == [2, 1]
    ser = two.factory.port("COM3")

    st = c.patch("/api/projects/a", json={"id": ID_X.upper()}).json()
    assert st["id"] == ID_X and st["name"] == "a" and st["port"] == "COM3"
    assert not ser.is_open  # Verbindung neu aufgebaut
    wait_until(lambda: c.get(f"/api/projects/{ID_X}").json()["session"] == 3)
    assert c.get(f"/api/projects/{ID_X}").json()["state"] == "connected"

    lines = c.get(f"/api/lines?project={ID_X}&last=10000").json()["lines"]
    assert lines[: len(old_lines)] == old_lines  # gleiche Zeilen, gleiche ids
    texts = [x["text"] for x in lines]
    assert f"Project ID changed (was {two.a}), port COM3 at 115200 baud" in texts
    sessions = c.get(f"/api/sessions?project={ID_X}").json()["sessions"]
    assert [s["session"] for s in sessions] == [3, 2, 1]
    assert sessions[0]["reason"] == "connect" and sessions[1]["end"] is not None
    assert c.get(f"/api/sessions/1?project={ID_X}").json() == old_sessions[1]

    # die alte id ist unbekannt, der Name gilt weiter
    _assert_error(c.get(f"/api/projects/{two.a}"), 404, "not_found")
    _assert_error(c.get(f"/api/lines?project={two.a}"), 404, "not_found")
    assert c.get("/api/projects/a").json()["id"] == ID_X
    assert two.store.query_lines(LineFilter(project=two.a))[0] == []
    # Reihenfolge der Liste bleibt; das andere Projekt ist unberührt
    assert [p["id"] for p in c.get("/api/projects").json()["projects"]] == [ID_X, two.b]
    assert c.get("/api/projects/b").json()["state"] == "connected"
    _inject(two, "COM3", "a", b"danach\r\n", "danach")


def test_rekey_combined_with_name_port_baud(two) -> None:
    c = two.client
    body = {"id": ID_X, "name": "fw", "port": "COM7", "baud": 9600}
    st = c.patch(f"/api/projects/{two.a}", json=body).json()
    assert (st["id"], st["name"], st["port"], st["baud"]) == (ID_X, "fw", "COM7", 9600)
    wait_until(lambda: c.get("/api/projects/fw").json()["state"] == "connected")
    assert two.factory.port("COM7").baudrate == 9600
    assert two.store.get_project(ID_X)["port"] == "COM7"  # type: ignore[index]
    note = f"Project ID changed (was {two.a}), port COM7 at 9600 baud"
    assert note in _texts(c, "fw", "&source=system")
    # der Port COM3 ist wieder frei
    assert c.post("/api/projects", json={"name": "c", "port": "COM3"}).status_code == 201


def test_rekey_conflicts_change_nothing(two) -> None:
    c = two.client
    before = c.get("/api/projects/a").json()
    _assert_error(c.patch("/api/projects/a", json={"id": two.b}), 409, "id_taken")
    _assert_error(c.patch("/api/projects/a", json={"id": two.b.upper()}), 409, "id_taken")
    _assert_error(c.patch("/api/projects/a", json={"id": ID_X, "name": "B"}), 409, "name_taken")
    _assert_error(c.patch("/api/projects/a", json={"id": ID_X, "port": "COM4"}), 409, "port_in_use")
    _assert_error(c.patch("/api/projects/a", json={"id": "kaputt"}), 400, "invalid_param")
    _assert_error(c.patch("/api/projects/zzz", json={"id": ID_X}), 404, "not_found")
    after = c.get("/api/projects/a").json()
    assert after["id"] == two.a and after["session"] == before["session"] and after["state"] == "connected"
    assert c.get(f"/api/projects/{ID_X}").status_code == 404
    assert len(two.factory.opened) == 2

    # die eigene id (auch in Großbuchstaben) ändert nichts
    st = c.patch("/api/projects/a", json={"id": two.a.upper()}).json()
    assert st["id"] == two.a and st["session"] == before["session"]
    assert len(two.factory.opened) == 2


def test_stream_gets_moved_to(two) -> None:
    with two.client.websocket_connect("/api/stream?project=a") as ws, \
            two.client.websocket_connect("/api/stream?project=b") as ws_b:
        assert ws.receive_json()["type"] == "status"
        assert ws_b.receive_json()["type"] == "status"
        two.client.patch("/api/projects/a", json={"id": ID_X})
        msgs = []
        while not msgs or msgs[-1]["type"] != "project_deleted":
            msgs.append(ws.receive_json())
        assert msgs[-1] == {"type": "project_deleted", "moved_to": ID_X}
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1000
        # andere Projekte bekommen nichts davon
        two.factory.port("COM4").inject(b"b lebt\r\n")
        msg = ws_b.receive_json()
        assert msg["type"] == "line" and msg["line"]["text"] == "b lebt"
    # unter der neuen id geht der Strom weiter
    with two.client.websocket_connect(f"/api/stream?project={ID_X}") as ws:
        first = ws.receive_json()
        assert first["type"] == "status" and first["status"]["id"] == ID_X


def test_wait_ends_with_timeout_on_rekey(two) -> None:
    result: dict = {}

    def waiter() -> None:
        result.update(two.client.get("/api/wait?project=a&pattern=never&timeout=30").json())

    t = threading.Thread(target=waiter)
    t.start()
    time.sleep(0.3)
    two.client.patch("/api/projects/a", json={"id": ID_X})
    t.join(10)
    assert not t.is_alive()
    assert result["result"] == "timeout" and result["waited_s"] < 10


def test_rekey_and_ensure_before_start(store: Store, factory: FakeFactory, manager: ProjectManager) -> None:
    """Ohne laufenden Daemon: umschlüsseln ohne Zeile und Verbindung; Start übernimmt die neue id."""
    a = manager.create("a", "COM3")["id"]
    store.start_session(a, "connect", "COM3")
    store.add_line(a, "device", "raw", "alt")
    st = manager.update("a", project_id=ID_X, baud=9600)
    assert st["id"] == ID_X and st["baud"] == 9600 and st["session"] == 1
    assert factory.attempts == 0
    assert [x["text"] for x in store.query_lines(LineFilter(project=ID_X))[0]] == ["alt"]
    project, created = manager.ensure(ID_X, "egal")
    assert created is False and project["name"] == "a"
    project, created = manager.ensure(ID_Y.upper(), "b")
    assert created is True and project["id"] == ID_Y
    with pytest.raises(ProjectError) as exc:
        manager.create("c", project_id=ID_Y)
    assert exc.value.code == "id_taken"
    manager.start()
    wait_until(lambda: manager.get(ID_X).status()["state"] == "connected")
    assert factory.port("COM3").baudrate == 9600


# ---------------------------------------------------------------- Pflichtparameter


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", "/api/lines", None),
        ("get", "/api/wait?pattern=x&timeout=0.1", None),
        ("get", "/api/sessions", None),
        ("get", "/api/sessions/current", None),
        ("post", "/api/send", {"text": "x"}),
        ("post", "/api/mark", {"text": "x"}),
        ("post", "/api/port/acquire", None),
        ("post", "/api/reset", None),
    ],
)
def test_project_param_required(two, method: str, path: str, body) -> None:
    c = two.client
    kw = {"json": body} if body is not None else {}
    _assert_error(getattr(c, method)(path, **kw), 400, "invalid_param")
    sep = "&" if "?" in path else "?"
    _assert_error(getattr(c, method)(f"{path}{sep}project=", **kw), 400, "invalid_param")
    _assert_error(getattr(c, method)(f"{path}{sep}project=zzz", **kw), 404, "not_found")
    assert getattr(c, method)(f"{path}{sep}project=a", **kw).status_code == 200


def test_stream_requires_known_project(two) -> None:
    for query, code in (("", "invalid_param"), ("?project=zzz", "not_found")):
        with two.client.websocket_connect(f"/api/stream{query}") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "error" and msg["error"]["code"] == code
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1008


# ---------------------------------------------------------------- Trennung


def test_lines_sessions_are_separate(two) -> None:
    c = two.client
    _inject(two, "COM3", "a", b"nur a\r\nrst:0x1 (POWERON_RESET)\r\n", "rst:0x1 (POWERON_RESET)")
    _inject(two, "COM4", "b", b"nur b\r\n", "nur b")
    assert "nur b" not in _texts(c, "a") and "nur a" not in _texts(c, "b")
    assert [s["session"] for s in c.get("/api/sessions?project=a").json()["sessions"]] == [2, 1]
    assert [s["session"] for s in c.get("/api/sessions?project=b").json()["sessions"]] == [1]
    assert c.get("/api/sessions/current?project=b").json()["session"] == 1
    _assert_error(c.get("/api/sessions/2?project=b"), 404, "not_found")
    ra = c.get("/api/lines?project=a").json()
    rb = c.get("/api/lines?project=b").json()
    assert ra["last_id"] == rb["last_id"]  # last_id ist daemonweit
    ids = [x["id"] for x in ra["lines"]] + [x["id"] for x in rb["lines"]]
    assert len(ids) == len(set(ids))  # globale ids
    assert c.post("/api/send?project=b", json={"text": "hi"}).json()["sent_bytes"] == 4
    assert bytes(two.factory.port("COM4").written) == b"hi\r\n"
    assert bytes(two.factory.port("COM3").written) == b""


def test_wait_is_separate(two) -> None:
    _later(0.2, lambda: two.factory.port("COM4").inject(b"READY\r\n"))
    r = two.client.get("/api/wait?project=a&pattern=READY&timeout=0.8").json()
    assert r["result"] == "timeout"
    assert all(x["text"] != "READY" for x in r["lines"])
    _later(0.2, lambda: two.factory.port("COM4").inject(b"READY\r\n"))
    r = two.client.get("/api/wait?project=b&pattern=READY&timeout=5").json()
    assert r["result"] == "match"


def test_stream_is_separate(two) -> None:
    with two.client.websocket_connect("/api/stream?project=a&source=device") as ws:
        first = ws.receive_json()
        assert first["type"] == "status" and first["status"]["id"] == two.a
        two.factory.port("COM4").inject(b"von b\r\n")
        two.factory.port("COM3").inject(b"von a\r\n")
        msg = ws.receive_json()
        assert msg["type"] == "line" and msg["line"]["text"] == "von a"


def test_two_loop_projects_in_parallel(tmp_path) -> None:
    """Zwei Projekte an echten ``loop://``-Ports: Echo landet nur im eigenen Projekt."""
    store = Store(tmp_path / "loop.db")
    manager = ProjectManager(store, retry_interval=0.05)
    try:
        manager.create("l1", "loop://")
        manager.create("l2", "loop://")
        with TestClient(create_app(manager)) as c:
            for name in ("l1", "l2"):
                wait_until(lambda name=name: c.get(f"/api/projects/{name}").json()["state"] == "connected")
            _later(0.2, lambda: c.post("/api/send?project=l1", json={"text": "ping"}))
            r = c.get("/api/wait?project=l1&pattern=^ping$&source=device&timeout=5").json()
            assert r["result"] == "match"
            c.post("/api/send?project=l2", json={"text": "pong"})
            wait_until(lambda: "pong" in _texts(c, "l2", "&source=device"))
            assert _texts(c, "l1", "&source=device") == ["ping"]
            assert _texts(c, "l2", "&source=device") == ["pong"]
    finally:
        manager.stop()
        store.close()


# ---------------------------------------------------------------- Clear


def test_clear_only_selected_project(two) -> None:
    c = two.client
    _inject(two, "COM3", "a", b"rst:0x1 (POWERON_RESET)\r\nalt a\r\n", "alt a")
    _inject(two, "COM4", "b", b"alt b\r\n", "alt b")
    n_a = len(_texts(c, "a"))
    b_before = c.get("/api/lines?project=b&last=10000").json()["lines"]
    last_id = c.get("/api/status").json()["projects"][0]["last_id"]

    r = c.post("/api/projects/a/clear").json()
    assert r["cleared"] == {"lines": n_a, "sessions": 2}
    assert r["project"]["id"] == two.a and r["project"]["session"] == 1
    assert _texts(c, "a") == ["Session 1 started (clear)", "History cleared"]
    [sess] = c.get("/api/sessions?project=a").json()["sessions"]
    assert sess["session"] == 1 and sess["reason"] == "clear" and sess["end"] is None
    lines = c.get("/api/lines?project=a").json()["lines"]
    assert min(x["id"] for x in lines) > last_id  # globale id-Folge läuft weiter
    assert c.get("/api/lines?project=b&last=10000").json()["lines"] == b_before
    assert [s["session"] for s in c.get("/api/sessions?project=b").json()["sessions"]] == [1]

    _inject(two, "COM3", "a", b"neu a\r\n", "neu a")
    assert c.get("/api/sessions/current?project=a").json()["counts"]["raw"] == 1
    _assert_error(c.post("/api/projects/zzz/clear"), 404, "not_found")


def test_clear_while_released(two) -> None:
    c = two.client
    c.post("/api/port/release?project=a", json={"timeout_s": 60})
    r = c.post("/api/projects/a/clear").json()
    assert r["project"]["session"] is None and r["project"]["state"] == "released"
    assert _texts(c, "a") == []
    c.post("/api/port/acquire?project=a")
    wait_until(lambda: c.get("/api/projects/a").json()["session"] == 1)
    assert c.get("/api/sessions/1?project=a").json()["reason"] == "connect"


def test_stream_gets_cleared_before_new_session(two) -> None:
    c = two.client
    with c.websocket_connect("/api/stream?project=a") as ws, \
            c.websocket_connect("/api/stream?project=b") as ws_b:
        assert ws.receive_json()["type"] == "status"
        assert ws_b.receive_json()["type"] == "status"
        c.post("/api/projects/a/clear")
        msgs = []
        while not (msgs and msgs[-1].get("line", {}).get("text") == "History cleared"):
            msgs.append(ws.receive_json())
        kinds = [m["type"] for m in msgs]
        assert kinds.index("cleared") < kinds.index("line")
        texts = [m["line"]["text"] for m in msgs if m["type"] == "line"]
        assert texts == ["Session 1 started (clear)", "History cleared"]
        # Projekt b bekommt kein cleared
        two.factory.port("COM4").inject(b"b lebt\r\n")
        msg = ws_b.receive_json()
        assert msg == {"type": "line", "line": msg["line"]} and msg["line"]["text"] == "b lebt"


# ---------------------------------------------------------------- Löschen: Stream, wait


def test_stream_gets_project_deleted(two) -> None:
    with two.client.websocket_connect("/api/stream?project=a") as ws:
        assert ws.receive_json()["type"] == "status"
        two.client.delete("/api/projects/a")
        msgs = []
        while not msgs or msgs[-1]["type"] != "project_deleted":
            msgs.append(ws.receive_json())
        assert msgs[-1] == {"type": "project_deleted"}
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1000


def test_wait_ends_with_timeout_on_delete(two) -> None:
    result: dict = {}

    def waiter() -> None:
        result.update(two.client.get("/api/wait?project=a&pattern=never&timeout=30").json())

    t = threading.Thread(target=waiter)
    t.start()
    time.sleep(0.3)
    two.client.delete("/api/projects/a")
    t.join(10)
    assert not t.is_alive()
    assert result["result"] == "timeout" and result["line"] is None and result["waited_s"] < 10


def test_operations_on_deleted_monitor_are_404(two) -> None:
    mon = two.manager.get("a")
    two.client.delete("/api/projects/a")
    with pytest.raises(Exception) as exc:
        mon.mark("zu spät")
    assert getattr(exc.value, "code", None) == "not_found"


# ---------------------------------------------------------------- release per Port, ports


def test_release_by_port_and_acquire_by_id(two) -> None:
    c = two.client
    r = c.post("/api/port/release", json={"port": "com4", "timeout_s": 60}).json()
    assert r["released"] is True and r["project"] == two.b
    assert r["status"]["name"] == "b" and r["status"]["state"] == "released"
    assert not two.factory.port("COM4").is_open
    assert c.get("/api/projects/a").json()["state"] == "connected"

    st = c.post(f"/api/port/acquire?project={r['project']}").json()
    assert st["state"] == "connected" and st["id"] == two.b

    assert c.post("/api/port/release", json={"port": "COM9"}).json() == {
        "released": False, "project": None, "status": None,
    }
    # project und port zusammen: nur freigeben, wenn der Port passt
    r = c.post("/api/port/release?project=a", json={"port": "COM4"}).json()
    assert r == {"released": False, "project": None, "status": None}
    assert c.get("/api/projects/a").json()["state"] == "connected"
    _assert_error(c.post("/api/port/release"), 400, "invalid_param")
    _assert_error(c.post("/api/port/release", json={"timeout_s": 60}), 400, "invalid_param")
    _assert_error(c.post("/api/port/release?project=zzz"), 404, "not_found")


def test_ports_used_by(two, monkeypatch) -> None:
    from types import SimpleNamespace as NS

    from dbgmon import server as server_mod

    fake = [NS(device=p, description="x", hwid="y") for p in ("COM3", "COM4", "COM5")]
    monkeypatch.setattr(server_mod.list_ports, "comports", lambda: fake)
    two.client.post("/api/port/release?project=b")
    ports = two.client.get("/api/ports").json()["ports"]
    assert [(p["port"], p["in_use"], p["used_by"]) for p in ports] == [
        ("COM3", True, "a"), ("COM4", False, None), ("COM5", False, None),
    ]


def test_shutdown_writes_line_per_project(two) -> None:
    two.client.post("/api/shutdown", json={"reason": "Test"})
    for name in ("a", "b"):
        assert _texts(two.client, name, "&source=system")[-1] == "Daemon shutting down (Test)"


# ---------------------------------------------------------------- Port entfernen (no_port)


def _last_session(client: TestClient, project: str) -> dict:
    sessions = client.get(f"/api/sessions?project={project}").json()["sessions"]
    return max(sessions, key=lambda s: s["session"])


def test_patch_port_null_removes_port(two) -> None:
    c = two.client
    ser = two.factory.port("COM3")
    st = c.patch("/api/projects/a", json={"port": None})
    assert st.status_code == 200, st.text
    st = st.json()
    assert st["port"] is None and st["state"] == "no_port" and st["last_error"] is None
    assert st["baud"] == 115200 and st["taken_from"] is None
    assert not ser.is_open
    assert _texts(c, "a", "&source=system")[-2:] == [
        "Port COM3 removed", "State no_port: no port configured",
    ]
    sess = _last_session(c, "a")
    assert sess["end"] is not None and sess["end_reason"] == "port_removed"
    assert two.store.get_project(two.a)["port"] is None

    # keine Öffnungsversuche, keine Wiederholungszeilen
    attempts, n_lines = two.factory.attempts, len(_texts(c, "a"))
    time.sleep(0.4)  # retry_interval 0.05 → sonst etliche Versuche
    assert two.factory.attempts == attempts and len(_texts(c, "a")) == n_lines
    st = c.get("/api/projects/a").json()
    assert st["state"] == "no_port" and st["last_error"] is None

    # erneutes null ändert nichts; Port-lose Befehle
    assert c.patch("/api/projects/a", json={"port": None}).json()["state"] == "no_port"
    assert len(_texts(c, "a")) == n_lines
    _assert_error(c.post("/api/port/acquire?project=a"), 409, "no_port_configured")
    _assert_error(c.post("/api/port/release?project=a"), 409, "no_port_configured")
    _assert_error(c.post("/api/reset?project=a"), 409, "port_not_connected")

    # wieder einen Port setzen → verbindet
    st = c.patch("/api/projects/a", json={"port": "COM3"}).json()
    wait_until(lambda: c.get("/api/projects/a").json()["state"] == "connected")
    assert st["port"] == "COM3"


def test_patch_without_port_keeps_port(two) -> None:
    c = two.client
    st = c.patch("/api/projects/b", json={"name": "bb", "baud": 9600}).json()
    assert st["port"] == "COM4" and st["name"] == "bb" and st["baud"] == 9600
    wait_until(lambda: c.get("/api/projects/bb").json()["state"] == "connected")
    # ohne Port: baud ändern lässt no_port stehen
    c.patch("/api/projects/a", json={"port": None})
    st = c.patch("/api/projects/a", json={"baud": 9600}).json()
    assert st["port"] is None and st["baud"] == 9600 and st["state"] == "no_port"
    # null zusammen mit baud: Port weg, baud gespeichert
    st = c.patch("/api/projects/bb", json={"port": None, "baud": 57600}).json()
    assert st["port"] is None and st["baud"] == 57600 and st["state"] == "no_port"


def test_post_port_null_is_like_missing(two) -> None:
    r = two.client.post("/api/projects", json={"name": "x", "port": None, "take_over": True})
    assert r.status_code == 201
    st = r.json()
    assert st["port"] is None and st["state"] == "no_port" and st["taken_from"] is None


def test_set_and_clear_port_together_is_invalid(two) -> None:
    with pytest.raises(ProjectError) as exc:
        two.manager.update("a", port="COM5", clear_port=True)
    assert exc.value.code == "invalid_param"
    assert two.manager.get("a").port == "COM3"


# ---------------------------------------------------------------- Port-Übernahme (take_over)


def test_port_in_use_names_holder(two) -> None:
    c = two.client
    for resp in (
        c.post("/api/projects", json={"name": "c", "port": "COM3"}),
        c.patch("/api/projects/b", json={"port": "com3"}),
        c.post("/api/projects", json={"name": "c", "port": "COM3", "take_over": False}),
    ):
        _assert_error(resp, 409, "port_in_use")
        err = resp.json()["error"]
        assert err["held_by"] == {"id": two.a, "name": "a"}
        assert "project a" in err["message"] and '"take_over": true' in err["message"]
    assert c.get("/api/projects/c").status_code == 404
    assert c.get("/api/projects/b").json()["port"] == "COM4"
    assert c.get("/api/projects/a").json()["state"] == "connected"


def test_take_over_with_post(two) -> None:
    c = two.client
    old = two.factory.port("COM3")
    for i in range(3):
        old.inject(f"alt {i}\n".encode())
    wait_until(lambda: "alt 2" in _texts(c, "a"))
    r = c.post("/api/projects", json={"name": "c", "port": "COM3", "take_over": True})
    assert r.status_code == 201, r.text
    st = r.json()
    assert st["port"] == "COM3" and st["taken_from"] == {"id": two.a, "name": "a"}
    wait_until(lambda: c.get("/api/projects/c").json()["state"] == "connected")
    assert not old.is_open and two.factory.port("COM3") is not old

    a = c.get("/api/projects/a").json()
    assert a["port"] is None and a["state"] == "no_port" and a["last_error"] is None
    assert a["baud"] == 115200
    assert _texts(c, "a", "&source=system")[-2:] == [
        "Port COM3 handed over to project c", "State no_port: no port configured",
    ]
    assert {"alt 0", "alt 1", "alt 2"} <= set(_texts(c, "a"))  # Historie bleibt
    sess = _last_session(c, "a")
    assert sess["end"] is not None and sess["end_reason"] == "port_taken"

    texts = _texts(c, "c", "&source=system")
    assert "Port COM3 taken over from project a" in texts
    assert "Project created, port COM3 at 115200 baud" in texts
    assert texts.index("Port COM3 taken over from project a") < texts.index("Session 1 started (connect)")
    # beide Projekte in der DB umgezogen
    assert two.store.get_project(two.a)["port"] is None
    assert two.store.get_project(st["id"])["port"] == "COM3"

    # der Flash-Hook findet per Port das neue Projekt
    r = c.post("/api/port/release", json={"port": "COM3", "timeout_s": 60}).json()
    assert r["released"] is True and r["project"] == st["id"]
    assert c.get("/api/projects/a").json()["state"] == "no_port"


def test_take_over_with_patch(two) -> None:
    c = two.client
    com4 = two.factory.port("COM4")
    st = c.patch("/api/projects/b", json={"port": "COM3", "take_over": True})
    assert st.status_code == 200, st.text
    assert st.json()["taken_from"] == {"id": two.a, "name": "a"}
    wait_until(lambda: c.get("/api/projects/b").json()["state"] == "connected")
    assert not com4.is_open
    assert c.get("/api/projects/a").json()["state"] == "no_port"
    texts = _texts(c, "b", "&source=system")
    i = texts.index("Port COM3 taken over from project a")
    assert texts[i + 1] == "Configuration: port COM3, 115200 baud"
    assert "Port COM3 handed over to project b" in _texts(c, "a", "&source=system")
    # danach ist COM4 frei und COM3 gehört b
    ports = {p["id"]: p["port"] for p in c.get("/api/projects").json()["projects"]}
    assert ports[two.a] is None and ports[two.b].upper() == "COM3"


def test_take_over_with_rekey(two) -> None:
    c = two.client
    st = c.patch("/api/projects/b", json={"id": ID_X, "port": "COM3", "take_over": True}).json()
    assert st["id"] == ID_X and st["port"] == "COM3" and st["taken_from"]["id"] == two.a
    wait_until(lambda: c.get(f"/api/projects/{ID_X}").json()["state"] == "connected")
    assert c.get("/api/projects/a").json()["state"] == "no_port"


def test_take_over_open_fails_keeps_config_moved(two) -> None:
    import serial

    c = two.client
    two.factory.fail = serial.SerialException("could not open port COM3")
    r = c.post("/api/projects", json={"name": "c", "port": "COM3", "take_over": True})
    assert r.status_code == 201, r.text
    wait_until(lambda: c.get("/api/projects/c").json()["last_error"] is not None)
    st = c.get("/api/projects/c").json()
    assert st["state"] == "connecting" and st["port"] == "COM3"
    a = c.get("/api/projects/a").json()
    assert a["state"] == "no_port" and a["port"] is None and a["last_error"] is None
    two.factory.fail = None
    wait_until(lambda: c.get("/api/projects/c").json()["state"] == "connected")


def test_take_over_while_released_changes_nothing(two) -> None:
    c = two.client
    assert c.post("/api/port/release?project=a", json={"timeout_s": 60}).json()["released"] is True
    for resp in (
        c.post("/api/projects", json={"name": "c", "port": "COM3", "take_over": True}),
        c.patch("/api/projects/b", json={"port": "COM3", "take_over": True}),
    ):
        _assert_error(resp, 409, "port_released")
        assert resp.json()["error"]["held_by"] == {"id": two.a, "name": "a"}
    assert c.get("/api/projects/c").status_code == 404
    a = c.get("/api/projects/a").json()
    assert a["state"] == "released" and a["port"] == "COM3"
    b = c.get("/api/projects/b").json()
    assert b["state"] == "connected" and b["port"] == "COM4"
    assert two.store.get_project(two.a)["port"] == "COM3"
    assert two.store.get_project(two.b)["port"] == "COM4"


def test_take_over_without_effect(two) -> None:
    c = two.client
    # freier Port, eigener Port, URL-Port: wie ohne take_over
    st = c.post("/api/projects", json={"name": "c", "port": "COM5", "take_over": True}).json()
    assert st["taken_from"] is None
    st = c.patch("/api/projects/a", json={"port": "COM3", "take_over": True}).json()
    assert st["taken_from"] is None and st["port"] == "COM3"
    st = c.post("/api/projects", json={"name": "l", "port": "loop://", "take_over": True}).json()
    assert st["taken_from"] is None
    # take_over ohne port wirkt nicht
    st = c.patch("/api/projects/b", json={"name": "bb", "take_over": True}).json()
    assert st["taken_from"] is None and st["port"] == "COM4"
    # POST mit bestehender id ändert nie etwas, auch nicht mit take_over
    r = c.post("/api/projects", json={"id": two.b, "name": "bb", "port": "COM3", "take_over": True})
    assert r.status_code == 200 and r.json()["taken_from"] is None and r.json()["port"] == "COM4"
    assert c.get("/api/projects/a").json()["port"] == "COM3"


def _until_type(ws, kind: str) -> list[dict]:
    """WS-Nachrichten bis einschließlich der ersten vom Typ ``kind``."""
    msgs: list[dict] = []
    while not msgs or msgs[-1]["type"] != kind:
        msgs.append(ws.receive_json())
    return msgs


def test_stream_gets_port_taken_after_handed_over_line(two) -> None:
    c = two.client
    with c.websocket_connect("/api/stream?project=a") as ws, \
            c.websocket_connect("/api/stream?project=b") as ws_b:
        assert ws.receive_json()["type"] == "status"
        assert ws_b.receive_json()["type"] == "status"
        st = c.post("/api/projects", json={"name": "c", "port": "com3", "take_over": True}).json()
        msgs = _until_type(ws, "port_taken")
        # Port in der Schreibweise des abgebenden Projekts, by = übernehmendes Projekt
        assert msgs[-1] == {"type": "port_taken", "port": "COM3", "by": {"id": st["id"], "name": "c"}}
        texts = [m["line"]["text"] if m["type"] == "line" else m["type"] for m in msgs]
        i_line = texts.index("Port COM3 handed over to project c")
        i_status = next(
            i for i, m in enumerate(msgs) if m["type"] == "status" and m["status"]["state"] == "no_port"
        )
        assert i_line < i_status < len(msgs) - 1
        assert [m["type"] for m in msgs].count("port_taken") == 1
        # die Verbindung bleibt offen
        c.post("/api/mark?project=a", json={"text": "noch da"})
        msgs = _until_type(ws, "line")
        assert msgs[-1]["line"]["text"] == "noch da"
        # andere Projekte bekommen nichts davon
        two.factory.port("COM4").inject(b"b lebt\r\n")
        msg = ws_b.receive_json()
        assert msg["type"] == "line" and msg["line"]["text"] == "b lebt"


def test_stream_port_taken_with_patch_rename_and_rekey(two) -> None:
    c = two.client
    with c.websocket_connect("/api/stream?project=a") as ws:
        assert ws.receive_json()["type"] == "status"
        c.patch("/api/projects/b", json={"name": "bb", "port": "COM3", "take_over": True})
        assert _until_type(ws, "port_taken")[-1] == {
            "type": "port_taken", "port": "COM3", "by": {"id": two.b, "name": "bb"},
        }
    # b gibt COM3 per Umschlüsseln an a zurück
    with c.websocket_connect("/api/stream?project=bb") as ws:
        assert ws.receive_json()["type"] == "status"
        c.patch("/api/projects/a", json={"id": ID_X, "port": "COM3", "take_over": True})
        assert _until_type(ws, "port_taken")[-1] == {
            "type": "port_taken", "port": "COM3", "by": {"id": ID_X, "name": "a"},
        }


def test_stream_no_port_taken_without_take_over(two) -> None:
    c = two.client
    with c.websocket_connect("/api/stream?project=a") as ws:
        assert ws.receive_json()["type"] == "status"
        # Port entfernen und gescheiterte Übernahme (Freigabe läuft): kein port_taken
        c.patch("/api/projects/a", json={"port": None})
        c.patch("/api/projects/a", json={"port": "COM3"})
        wait_until(lambda: c.get("/api/projects/a").json()["state"] == "connected")
        assert c.post("/api/port/release?project=a", json={"timeout_s": 60}).json()["released"]
        r = c.post("/api/projects", json={"name": "c", "port": "COM3", "take_over": True})
        assert r.status_code == 409
        c.post("/api/mark?project=a", json={"text": "ende"})
        msgs = []
        while not (msgs and msgs[-1]["type"] == "line" and msgs[-1]["line"]["text"] == "ende"):
            msgs.append(ws.receive_json())
        assert "port_taken" not in [m["type"] for m in msgs]


def test_take_over_before_start(store: Store, factory: FakeFactory, manager: ProjectManager) -> None:
    """Ohne laufenden Daemon: Übernahme nur in der DB, Sitzung des Abgebenden endet."""
    a = manager.create("a", "COM3")["id"]
    store.start_session(a, "connect", "COM3")
    events: list[tuple[str, str, dict]] = []
    manager.add_listener(lambda pid, kind, payload: events.append((pid, kind, payload)))
    st = manager.create("c", "COM3", take_over=True)
    assert st["taken_from"] == {"id": a, "name": "a"}
    assert events == [(a, "port_taken", {"port": "COM3", "by": {"id": st["id"], "name": "c"}})]
    assert factory.attempts == 0
    assert manager.get("a").port is None and store.get_project(a)["port"] is None
    sess = store.get_session(a, 1)
    assert sess["end"] is not None and sess["end_reason"] == "port_taken"
    manager.start()
    wait_until(lambda: manager.get("c").status()["state"] == "connected")
    assert manager.get("a").status()["state"] == "no_port"


# ---------------------------------------------------------------- Migration v1 → v2


def _make_v1(path) -> list[int]:
    conn = sqlite3.connect(path)
    conn.executescript(V1_SCHEMA)
    conn.execute("INSERT INTO config (key, value) VALUES ('port', 'COM7'), ('baud', '921600')")
    conn.execute("INSERT INTO sessions (session, start, reason, port, first_id, last_id, n_raw)"
                 " VALUES (1, '2026-11-01T10:00:00.000+01:00', 'connect', 'COM7', 1, 3, 2)")
    ids = []
    for i, (src, lvl) in enumerate((("system", "info"), ("device", "raw"), ("device", "raw"))):
        cur = conn.execute(
            "INSERT INTO lines (ts, ts_epoch, session, source, level, text, raw)"
            " VALUES ('2026-11-01T10:00:00.000+01:00', 0, 1, ?, ?, ?, ?)",
            (src, lvl, f"v1-{i}", f"v1-{i}"),
        )
        ids.append(cur.lastrowid)
    # die höchste je vergebene id fehlt schon (gelöschte Zeile): die Folge muss weiterlaufen
    cur = conn.execute("INSERT INTO lines (ts, ts_epoch, source, level, text, raw)"
                       " VALUES ('x', 0, 'system', 'info', 'weg', 'weg')")
    conn.execute("DELETE FROM lines WHERE id = ?", (cur.lastrowid,))
    conn.commit()
    conn.close()
    return [*ids, cur.lastrowid]


def test_migration_v1_to_current(tmp_path) -> None:
    path = tmp_path / "v1.db"
    ids = _make_v1(path)
    s = Store(path)
    try:
        [proj] = s.list_projects()
        assert proj["name"] == "default" and proj["port"] == "COM7" and proj["baud"] == 921600
        pid = proj["id"]
        lines = s.query_lines(LineFilter(project=pid))[0]
        assert [x["id"] for x in lines] == ids[:3] and [x["text"] for x in lines] == ["v1-0", "v1-1", "v1-2"]
        sess = s.get_session(pid, 1)
        assert sess is not None and sess["counts"]["raw"] == 2 and sess["first_id"] == 1
        assert s.current_session(pid) == 1
        assert s.last_id == ids[3]
        assert s.add_line(pid, "host", "info", "neu")["id"] == ids[3] + 1
    finally:
        s.close()

    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
        assert "end_reason" in cols
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"projects", "lines", "sessions", "devices"} <= tables
        assert not tables & {"config", "lines_v1", "sessions_v1"}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        assert {"lines_project", "lines_session", "lines_ts", "devices_project"} <= indexes
    finally:
        conn.close()

    # idempotent: erneutes Öffnen ändert nichts
    s = Store(path)
    try:
        [again] = s.list_projects()
        assert again["id"] == pid
        assert len(s.query_lines(LineFilter(project=pid))[0]) == 4
    finally:
        s.close()


def test_migration_rolls_back_on_error(tmp_path, monkeypatch) -> None:
    path = tmp_path / "v1.db"
    _make_v1(path)

    def boom():
        raise RuntimeError("Abbruch mitten in der Migration")

    monkeypatch.setattr(store_mod.uuid, "uuid4", boom)
    with pytest.raises(RuntimeError):
        Store(path)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"lines", "sessions", "config"} <= tables and "projects" not in tables
        assert conn.execute("SELECT COUNT(*) FROM lines").fetchone()[0] == 3
    finally:
        conn.close()
    monkeypatch.undo()
    s = Store(path)  # danach klappt sie
    try:
        assert [p["name"] for p in s.list_projects()] == ["default"]
    finally:
        s.close()


def test_migrated_db_runs_as_project_default(tmp_path, factory: FakeFactory) -> None:
    path = tmp_path / "v1.db"
    _make_v1(path)
    store = Store(path)
    manager = ProjectManager(store, serial_factory=factory, retry_interval=0.05)
    try:
        with TestClient(create_app(manager)) as c:
            wait_until(lambda: c.get("/api/projects/default").json()["state"] == "connected")
            st = c.get("/api/projects/default").json()
            assert st["port"] == "COM7" and st["baud"] == 921600 and st["session"] == 2
            assert _texts(c, "default")[:3] == ["v1-0", "v1-1", "v1-2"]
            assert factory.current.baudrate == 921600
    finally:
        manager.stop()
        store.close()


# ---------------------------------------------------------------- dbgmon serve: Projektauswahl


def test_serve_prepare_creates_default(manager: ProjectManager) -> None:
    cli._prepare_projects(manager, None, "COM3", None)
    [mon] = manager.monitors
    assert mon.name == "default" and mon.port == "COM3"


def test_serve_prepare_single_project_gets_port(manager: ProjectManager) -> None:
    manager.create("einzig", "COM3")
    cli._prepare_projects(manager, None, None, 9600)
    [mon] = manager.monitors
    assert mon.port == "COM3" and mon.status()["baud"] == 9600
    assert manager.store.get_project(mon.project_id)["baud"] == 9600


def test_serve_prepare_named_project(manager: ProjectManager) -> None:
    manager.create("a", "COM3")
    manager.create("b", "COM4")
    cli._prepare_projects(manager, None, None, None)  # nichts zu tun, alle starten
    assert [m.name for m in manager.monitors] == ["a", "b"]
    with pytest.raises(ProjectError) as exc:
        cli._prepare_projects(manager, None, "COM5", None)
    assert "a, b" in exc.value.message
    cli._prepare_projects(manager, "B", "COM5", None)
    assert manager.get("b").port == "COM5"
    cli._prepare_projects(manager, "c", "COM6", 9600)  # wird angelegt
    assert manager.get("c").port == "COM6"
    with pytest.raises(ProjectError) as exc:
        cli._prepare_projects(manager, "d", "COM6", None)
    assert exc.value.code == "port_in_use"
