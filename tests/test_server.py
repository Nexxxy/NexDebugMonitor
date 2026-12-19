"""REST-API und Stream mit einem Projekt (``wetter`` an COM3); mehrere Projekte: test_projects.py."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from starlette.websockets import WebSocketDisconnect

from conftest import FakeFactory, LocalClient, assign, make_manager, wait_until
from dbgmon import server as server_mod
from dbgmon.monitor import OBFUSCATED_TEXT, Monitor
from dbgmon.server import create_app
from dbgmon.store import UNKNOWN_ID, Store

NAME = "wetter"

PROJECT_KEYS = {
    "id", "name", "state", "state_since", "port", "port_pinned", "baud", "session", "last_id",
    "lease_remaining_s", "last_error", "created", "system", "devices", "board", "board_owner", "flash",
}
CONNECTION_KEYS = {
    "port", "baud", "state", "state_since", "lease_remaining_s", "last_error", "identity", "mac",
    "chip", "project", "assigned_by", "needs_assignment", "projects", "pinned",
}


def q(path: str, project: str = NAME) -> str:
    """Pfad mit Pflichtparameter ``project``."""
    return f"{path}{'&' if '?' in path else '?'}project={project}"


def _make(store: Store, factory: FakeFactory, port: str | None = "COM3", **app_kw):
    manager = make_manager(store, factory)
    manager.create(NAME, port)
    return manager, LocalClient(create_app(manager, **app_kw))


@pytest.fixture
def ctx(store: Store, factory: FakeFactory):
    manager, client = _make(store, factory)
    with client:
        monitor = manager.get(NAME)
        assign(manager, "COM3", NAME)
        wait_until(lambda: monitor.status()["session"] == 1)
        yield SimpleNamespace(client=client, manager=manager, monitor=monitor, store=store, factory=factory)


def _inject(ctx, data: bytes, expect_text: str) -> None:
    """Board-Daten einspeisen und warten, bis die Zeile gespeichert ist."""
    ctx.factory.current.inject(data)

    def stored() -> bool:
        lines = ctx.client.get(q("/api/lines?last=10000")).json()["lines"]
        return any(x["text"] == expect_text for x in lines)

    wait_until(stored)


def _later(delay: float, fn) -> threading.Timer:
    t = threading.Timer(delay, fn)
    t.start()
    return t


def _assert_error(resp, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == code
    assert body["error"]["message"]


# ---------------------------------------------------------------- Status, Fehlerformat


def test_status(ctx) -> None:
    body = ctx.client.get("/api/status").json()
    assert set(body) == {"version", "projects", "connections"} and body["version"]
    unknown, st = body["projects"]  # das System-Projekt steht zuerst
    assert unknown["id"] == UNKNOWN_ID and unknown["state"] == "no_port" and unknown["system"] is True
    assert unknown["devices"] == [] and unknown["board"] is None
    assert st["name"] == NAME and st["id"] == ctx.monitor.project_id
    assert st["state"] == "connected" and st["system"] is False
    assert st["port"] == "COM3" and st["baud"] == 115200
    assert st["session"] == 1
    assert st["last_id"] >= 1
    assert st["lease_remaining_s"] is None and st["last_error"] is None
    assert st["board"] == "own" and st["board_owner"] is None and st["devices"] == []
    assert set(st) == PROJECT_KEYS
    [conn] = body["connections"]
    assert set(conn) == CONNECTION_KEYS
    assert conn["port"] == "COM3" and conn["baud"] == 115200 and conn["state"] == "connected"
    assert conn["identity"] == "unknown" and conn["mac"] is None and conn["chip"] is None
    assert conn["project"] == {"id": st["id"], "name": NAME} and conn["assigned_by"] == "select"
    assert conn["needs_assignment"] is False
    assert conn["projects"] == [{"id": st["id"], "name": NAME}]


def test_status_without_board(store: Store, factory: FakeFactory) -> None:
    factory.fail = FileNotFoundError(2, "Das System kann die angegebene Datei nicht finden")
    manager, client = _make(store, factory, port="COM99")
    with client:
        wait_until(lambda: manager.get(NAME).status()["last_error"] is not None)
        st = client.get(f"/api/projects/{NAME}").json()
        assert st["state"] == "connecting"
        assert "Datei nicht finden" in st["last_error"]
        _assert_error(client.post(q("/api/send"), json={"text": "x"}), 409, "port_not_connected")
        _assert_error(client.post(q("/api/reset")), 409, "port_not_connected")


def test_error_format(ctx) -> None:
    c = ctx.client
    _assert_error(c.get("/api/nope"), 404, "not_found")
    _assert_error(c.get(q("/api/lines?last=0")), 400, "invalid_param")
    _assert_error(c.get(q("/api/lines?last=abc")), 400, "invalid_param")
    _assert_error(c.get(q("/api/lines?grep=(unclosed")), 400, "invalid_param")
    _assert_error(c.get(q("/api/lines?level=fatal")), 400, "invalid_param")
    _assert_error(c.get(q("/api/lines?source=board")), 400, "invalid_param")
    _assert_error(c.get(q("/api/lines?since=gestern")), 400, "invalid_param")
    _assert_error(c.get(q("/api/lines?session=77")), 404, "not_found")
    _assert_error(c.get(q("/api/lines?session=abc")), 400, "invalid_param")
    _assert_error(c.post(q("/api/mark"), json={}), 400, "invalid_param")
    _assert_error(c.post(q("/api/mark"), content=b"{kaputt", headers={"content-type": "application/json"}),
                  400, "invalid_param")
    _assert_error(c.put("/api/config", json={"baud": 9600}), 404, "not_found")  # entfallen
    _assert_error(c.put("/api/status"), 405, "invalid_param")


# ---------------------------------------------------------------- Zeilen


def test_lines_filters(ctx) -> None:
    c = ctx.client
    _inject(
        ctx,
        b"\x1b[0;37m10 ] dbg\r\n\x1b[0;32m11 ] WiFi connected\r\n\x1b[0;34m12 ] MQTT reconnect failed\r\n"
        b"\x1b[0;31m13 ] boom\r\nplain\r\n",
        "plain",
    )
    c.post(q("/api/mark"), json={"text": "marker"})

    body = c.get(q("/api/lines")).json()
    assert body["truncated"] is False
    assert body["last_id"] == ctx.monitor.status()["last_id"]
    ids = [x["id"] for x in body["lines"]]
    assert ids == sorted(ids)

    def texts(query: str) -> list[str]:
        return [x["text"] for x in c.get(q(f"/api/lines?{query}")).json()["lines"]]

    assert texts("level=warn") == ["MQTT reconnect failed", "boom"]
    assert texts("level=raw&source=device") == ["plain"]
    assert texts("source=host") == ["marker"]
    assert texts("source=host&source=device&level=error") == ["boom"]
    assert texts("grep=(?i)wifi") == ["WiFi connected"]
    assert texts("session=current&source=device&last=2") == ["boom", "plain"]

    r = c.get(q("/api/lines?source=device&last=2")).json()
    assert r["truncated"] is True and len(r["lines"]) == 2
    assert texts("level=warn&last=1") == ["boom"]  # die neueste der Treffermenge
    warn = c.get(q("/api/lines?level=warn&last=2")).json()["lines"][0]
    assert warn["device_ms"] == 12 and warn["raw"] == "\x1b[0;34m12 ] MQTT reconnect failed"
    after = c.get(q(f"/api/lines?after={warn['id']}&source=device")).json()["lines"]
    assert [x["text"] for x in after] == ["boom", "plain"]
    before = c.get(q(f"/api/lines?before={warn['id']}&source=device")).json()["lines"]
    assert [x["text"] for x in before] == ["dbg", "WiFi connected"]
    assert texts("since=2000-01-01T00:00:00%2B01:00&until=2000-01-02T00:00:00Z") == []
    # Projekt über id statt Name
    by_id = c.get(q("/api/lines?source=host", ctx.monitor.project_id)).json()["lines"]
    assert [x["text"] for x in by_id] == ["marker"]


def test_sessions(ctx) -> None:
    c = ctx.client
    _inject(ctx, b"rst:0x1 (POWERON_RESET)\r\n", "rst:0x1 (POWERON_RESET)")
    sessions = c.get(q("/api/sessions")).json()["sessions"]
    assert [s["session"] for s in sessions] == [2, 1]
    assert sessions[0]["reason"] == "rom_reset" and sessions[1]["reason"] == "connect"
    assert sessions[1]["end"] is not None and sessions[0]["end"] is None
    cur = c.get(q("/api/sessions/current")).json()
    assert cur["session"] == 2 and cur["counts"]["raw"] == 1
    assert c.get(q("/api/sessions/1")).json()["port"] == "COM3"
    assert len(c.get(q("/api/sessions?last=1")).json()["sessions"]) == 1
    _assert_error(c.get(q("/api/sessions/9")), 404, "not_found")
    _assert_error(c.get(q("/api/sessions?last=0")), 400, "invalid_param")


# ---------------------------------------------------------------- wait


def test_wait_match(ctx) -> None:
    data = b"\x1b[0;32m500 ] booting\r\n\x1b[0;32m600 ] WiFi connected\r\n"
    _later(0.2, lambda: ctx.factory.current.inject(data))
    r = ctx.client.get(q("/api/wait?pattern=WiFi%20connected&timeout=5")).json()
    assert r["result"] == "match"
    assert r["line"]["text"] == "WiFi connected"
    assert [x["text"] for x in r["lines"]] == ["booting", "WiFi connected"]
    assert 0.1 < r["waited_s"] < 5
    assert r["last_id"] >= r["line"]["id"]


def test_wait_fail_pattern(ctx) -> None:
    _later(0.1, lambda: ctx.factory.current.inject(b"Guru Meditation Error\r\nWiFi connected\r\n"))
    params = {"pattern": "WiFi", "fail": "Guru", "timeout": 5, "project": NAME}
    r = ctx.client.get("/api/wait", params=params).json()
    assert r["result"] == "fail" and r["line"]["text"] == "Guru Meditation Error"


def test_wait_fail_and_match_same_line_is_fail(ctx) -> None:
    _later(0.1, lambda: ctx.factory.current.inject(b"WiFi failed\r\n"))
    params = {"pattern": "WiFi", "fail": "failed", "timeout": 5, "project": NAME}
    r = ctx.client.get("/api/wait", params=params).json()
    assert r["result"] == "fail"


def test_wait_fail_on_error(ctx) -> None:
    _later(0.1, lambda: ctx.factory.current.inject(b"\x1b[0;31m9 ] sensor dead\r\n"))
    r = ctx.client.get(q("/api/wait?pattern=never&fail_on_error=true&timeout=5")).json()
    assert r["result"] == "fail" and r["line"]["level"] == "error"


def test_wait_timeout(ctx) -> None:
    r = ctx.client.get(q("/api/wait?pattern=never&timeout=0.3")).json()
    assert r["result"] == "timeout"
    assert r["line"] is None
    assert r["waited_s"] >= 0.3


def test_wait_ignores_system_lines_by_default(ctx) -> None:
    _later(0.1, lambda: ctx.manager.release(NAME, None, 5))
    r = ctx.client.get(q("/api/wait?pattern=State&timeout=0.6")).json()
    assert r["result"] == "timeout"
    assert any(x["source"] == "system" for x in r["lines"])  # Kontext enthält alle Zeilen


def test_wait_after_uses_backlog(ctx) -> None:
    start = ctx.monitor.status()["last_id"]
    _inject(ctx, b"ready\r\n", "ready")
    r = ctx.client.get(q(f"/api/wait?pattern=ready&after={start}&timeout=1")).json()
    assert r["result"] == "match" and r["waited_s"] < 1
    # ohne after zählt nur, was nach dem Aufruf kommt
    r = ctx.client.get(q("/api/wait?pattern=ready&timeout=0.2")).json()
    assert r["result"] == "timeout"


def test_wait_host_marker_and_source_filter(ctx) -> None:
    _later(0.1, lambda: ctx.client.post(q("/api/mark"), json={"text": "flash end rc=0"}))
    r = ctx.client.get(q("/api/wait?pattern=flash%20end&timeout=5")).json()
    assert r["result"] == "match" and r["line"]["source"] == "host"
    _later(0.1, lambda: ctx.monitor.mark("nur host"))
    r = ctx.client.get(q("/api/wait?pattern=nur%20host&source=device&timeout=0.5")).json()
    assert r["result"] == "timeout"


def test_wait_errors(ctx) -> None:
    c = ctx.client
    _assert_error(c.get(q("/api/wait")), 400, "invalid_param")
    _assert_error(c.get(q("/api/wait?pattern=(x")), 400, "invalid_param")
    _assert_error(c.get(q("/api/wait?pattern=x&fail=[x")), 400, "invalid_param")
    _assert_error(c.get(q("/api/wait?pattern=x&timeout=0.01")), 400, "invalid_param")
    _assert_error(c.get(q("/api/wait?pattern=x&timeout=601")), 400, "invalid_param")


# ---------------------------------------------------------------- send / mark / reset / ports


def test_send(ctx) -> None:
    r = ctx.client.post(q("/api/send"), json={"text": "status"}).json()
    assert r["sent_bytes"] == 8
    assert r["line"]["source"] == "host" and r["line"]["text"] == "status"
    r = ctx.client.post(q("/api/send"), json={"text": "ab", "eol": ""}).json()
    assert r["sent_bytes"] == 2
    assert bytes(ctx.factory.current.written) == b"status\r\nab"
    _assert_error(ctx.client.post(q("/api/send"), json={"eol": ""}), 400, "invalid_param")


SECRET = "s3cr3t-T0ken"


def test_send_obfuscate(ctx) -> None:
    c = ctx.client
    with c.websocket_connect(q("/api/stream?source=host")) as ws:
        assert ws.receive_json()["type"] == "status"
        r = c.post(q("/api/send"), json={"text": SECRET, "obfuscate": True}).json()
        msg = ws.receive_json()
    assert r["sent_bytes"] == len(SECRET) + 2
    assert r["line"]["source"] == "host" and r["line"]["text"] == OBFUSCATED_TEXT == "***"
    assert r["line"]["raw"] == "***\r\n"
    assert msg["type"] == "line" and msg["line"]["text"] == "***" and msg["line"]["raw"] == "***\r\n"
    assert SECRET not in str(msg)
    # das Board bekommt die echten Bytes
    assert bytes(ctx.factory.current.written) == SECRET.encode() + b"\r\n"
    # ohne Zeilenende: Platzhalter ohne eol, sent_bytes echt
    r = c.post(q("/api/send"), json={"text": SECRET, "eol": "", "obfuscate": True}).json()
    assert r["sent_bytes"] == len(SECRET) and r["line"]["raw"] == "***"
    # weder über die API noch in der SQLite-Datei (inkl. WAL) im Klartext
    body = c.get(q("/api/lines?last=10000&raw=true")).text
    assert SECRET not in body
    assert SECRET not in c.get(q("/api/lines?grep=s3cr3t")).text
    db_files = [p for p in ctx.store.path.parent.iterdir() if p.name.startswith(ctx.store.path.name)]
    assert db_files
    for p in db_files:
        assert SECRET.encode() not in p.read_bytes(), p.name
    # obfuscate false = wie bisher
    r = c.post(q("/api/send"), json={"text": "plain", "obfuscate": False}).json()
    assert r["line"]["text"] == "plain" and r["line"]["raw"] == "plain\r\n"
    _assert_error(c.post(q("/api/send"), json={"text": "x", "obfuscate": "kaputt"}), 400, "invalid_param")


def test_mark_works_while_released(ctx) -> None:
    ctx.client.post(q("/api/port/release"), json={"timeout_s": 60})
    r = ctx.client.post(q("/api/mark"), json={"text": "flash start"}).json()
    assert r["line"]["text"] == "flash start" and r["line"]["source"] == "host"
    _assert_error(ctx.client.post(q("/api/send"), json={"text": "x"}), 409, "port_not_connected")


def test_release_acquire(ctx) -> None:
    c = ctx.client
    ser = ctx.factory.current
    r = c.post(q("/api/port/release"), json={"port": "COM7", "timeout_s": 60}).json()
    assert r == {
        "released": False, "project": None, "port": None, "mac": None, "forced": False, "status": None,
    }
    assert ctx.monitor.status()["state"] == "connected"

    r = c.post(q("/api/port/release"), json={"port": "com3", "timeout_s": 60}).json()
    assert r["released"] is True and r["project"] == ctx.monitor.project_id
    assert r["port"] == "COM3" and r["mac"] is None and r["forced"] is False
    assert r["status"]["state"] == "released"
    assert 0 < r["status"]["lease_remaining_s"] <= 60
    assert not ser.is_open

    st = c.post(q("/api/port/acquire")).json()
    assert st["state"] == "connected" and st["lease_remaining_s"] is None
    # Sitzung 2 begann beim Wiederöffnen nach dem Identifizieren vor der Freigabe (Flash-Schutz)
    assert st["session"] == 3
    st = c.post(q("/api/port/acquire")).json()  # ohne Wirkung
    assert st["state"] == "connected" and st["session"] == 3

    _assert_error(c.post(q("/api/port/release"), json={"timeout_s": 0}), 400, "invalid_param")
    _assert_error(c.post(q("/api/port/release"), json={"timeout_s": 3601}), 400, "invalid_param")


def test_release_without_body(ctx) -> None:
    r = ctx.client.post(q("/api/port/release")).json()
    assert r["released"] is True
    assert 119 <= r["status"]["lease_remaining_s"] <= 120


def test_acquire_without_port(store: Store, factory: FakeFactory) -> None:
    _manager, client = _make(store, factory, port=None)
    with client:
        st = client.get(f"/api/projects/{NAME}").json()
        assert st["port"] is None and st["state"] == "no_port"
        assert st["last_error"] is None
        _assert_error(client.post(q("/api/port/acquire")), 409, "no_port_configured")
        _assert_error(client.post(q("/api/port/release")), 409, "no_port_configured")
        _assert_error(client.post(q("/api/reset")), 409, "port_not_connected")
        _assert_error(
            client.post(q("/api/send"), json={"text": "x"}), 409, "port_not_connected"
        )


def test_reset(ctx) -> None:
    st = ctx.client.post(q("/api/reset")).json()
    assert st["state"] == "connected"
    assert ("rts", True) in ctx.factory.current.signal_log


def test_patch_port_and_baud(ctx) -> None:
    c = ctx.client
    com3 = ctx.factory.port("COM3")
    st = c.patch(f"/api/projects/{NAME}", json={"port": "COM5", "baud": 921600}).json()
    assert st["port"] == "COM5" and st["baud"] == 921600
    assert not com3.is_open  # kein Projekt trägt COM3 mehr ein
    # die Sitzung der alten Verbindung endet ohne end_reason; COM5 ist (noch) nicht zugeordnet
    assert st["session"] == 1 and st["board"] == "unknown"
    sess = c.get(q("/api/sessions/1")).json()
    assert sess["end"] is not None and sess["end_reason"] is None
    assert ctx.store.get_project(ctx.monitor.project_id)["port"] == "COM5"
    assign(ctx.manager, "COM5", NAME)
    assert ctx.factory.current.port == "COM5" and ctx.factory.current.baudrate == 921600
    st = c.get(f"/api/projects/{NAME}").json()
    assert st["state"] == "connected" and st["session"] == 2 and st["board"] == "own"
    _assert_error(c.patch(f"/api/projects/{NAME}", json={"baud": 0}), 400, "invalid_param")
    _assert_error(c.patch(f"/api/projects/{NAME}", json={"baud": "schnell"}), 400, "invalid_param")
    _assert_error(c.patch(f"/api/projects/{NAME}", json={"port": ""}), 400, "invalid_param")


def test_project_id_create_ensure_and_rekey(ctx) -> None:
    """POST mit id: 201/200; PATCH mit id: Zeilen und Sitzungen unter der neuen id."""
    c = ctx.client
    new_id = "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33"
    other = "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d"
    assert c.post("/api/projects", json={"name": "zwei", "id": other}).status_code == 201
    assert c.post("/api/projects", json={"name": "zwei", "id": other}).status_code == 200
    assert c.post("/api/projects", json={"name": "drei"}).status_code == 201

    old_id = ctx.monitor.project_id
    marker = c.post(q("/api/mark"), json={"text": "vorher"}).json()["line"]
    _assert_error(c.patch(f"/api/projects/{NAME}", json={"id": other}), 409, "id_taken")
    st = c.patch(f"/api/projects/{NAME}", json={"id": new_id}).json()
    assert st["id"] == new_id and st["name"] == NAME
    lines = c.get(q("/api/lines?last=10000", new_id)).json()["lines"]
    assert marker in lines
    assert c.get(q("/api/sessions/1", new_id)).json()["session"] == 1
    _assert_error(c.get(q("/api/lines", old_id)), 404, "not_found")
    _assert_error(c.post(q("/api/mark", old_id), json={"text": "x"}), 404, "not_found")
    assert c.post(q("/api/mark"), json={"text": "per Name"}).status_code == 200


def test_ports(ctx, monkeypatch) -> None:
    fake = [
        SimpleNamespace(device="COM3", description="CP210x", hwid="USB VID:PID=10C4:EA60"),
        SimpleNamespace(device="COM1", description="Kommunikationsanschluss", hwid="ACPI\\PNP0501"),
    ]
    monkeypatch.setattr(server_mod.list_ports, "comports", lambda: fake)
    ports = ctx.client.get("/api/ports").json()["ports"]
    assert [p["port"] for p in ports] == ["COM1", "COM3"]
    assert [p["in_use"] for p in ports] == [False, True]
    assert [p["used_by"] for p in ports] == [None, NAME]
    assert [p["mac"] for p in ports] == [None, None]
    assert ports[1]["description"] == "CP210x" and ports[1]["hwid"].startswith("USB")


# ---------------------------------------------------------------- WebSocket, Web-UI


def test_stream_backlog_and_live(ctx) -> None:
    _inject(ctx, b"\x1b[0;34m1 ] alt\r\n", "alt")
    with ctx.client.websocket_connect(q("/api/stream?after=0&source=device")) as ws:
        first = ws.receive_json()
        assert first["type"] == "status" and first["status"]["state"] == "connected"
        assert first["status"]["name"] == NAME
        msg = ws.receive_json()
        assert msg == {"type": "line", "line": msg["line"]}
        assert msg["line"]["text"] == "alt"
        ctx.factory.current.inject(b"\x1b[0;31m2 ] neu\r\n")
        msg = ws.receive_json()
        assert msg["type"] == "line" and msg["line"]["text"] == "neu"


def test_stream_filters_and_status(ctx) -> None:
    with ctx.client.websocket_connect(q("/api/stream?level=error&source=device")) as ws:
        assert ws.receive_json()["type"] == "status"
        ctx.factory.current.inject(b"\x1b[0;32m1 ] info\r\n\x1b[0;31m2 ] err\r\n")
        msg = ws.receive_json()
        assert msg["line"]["text"] == "err"
        ctx.manager.release(NAME, None, 30)
        states = []
        while "released" not in states:
            m = ws.receive_json()
            assert m["type"] == "status"
            states.append(m["status"]["state"])


def test_stream_invalid_param(ctx) -> None:
    with ctx.client.websocket_connect(q("/api/stream?grep=(")) as ws:
        msg = ws.receive_json()
        assert msg["type"] == "error" and msg["error"]["code"] == "invalid_param"
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1008


# ---------------------------------------------------------------- shutdown


@pytest.fixture
def stopping(store: Store, factory: FakeFactory):
    """Wie ``ctx``, aber mit aufgezeichnetem Shutdown-Hook."""
    calls: list[float] = []
    manager, client = _make(store, factory, on_shutdown=lambda: calls.append(time.monotonic()))
    with client:
        monitor: Monitor = manager.get(NAME)
        assign(manager, "COM3", NAME)
        wait_until(lambda: monitor.status()["session"] == 1)
        yield SimpleNamespace(client=client, monitor=monitor, store=store, factory=factory, calls=calls)


def _system_texts(ctx) -> list[str]:
    lines = ctx.client.get(q("/api/lines?source=system&last=10000")).json()["lines"]
    return [x["text"] for x in lines]


def test_shutdown_answers_logs_stops_and_calls_hook(stopping) -> None:
    ser = stopping.factory.current
    r = stopping.client.post("/api/shutdown", json={"reason": "Test"})
    assert r.status_code == 200 and r.json() == {"shutting_down": True}
    assert _system_texts(stopping)[-1] == "Daemon shutting down (Test)"
    wait_until(lambda: len(stopping.calls) == 1)
    assert not ser.is_open  # Port geschlossen
    # die Verbindungen sind weg
    _assert_error(stopping.client.post(q("/api/send"), json={"text": "x"}), 409, "port_not_connected")
    # ein zweiter Aufruf beendet nicht noch einmal
    assert stopping.client.post("/api/shutdown").json() == {"shutting_down": True}
    time.sleep(0.1)
    assert len(stopping.calls) == 1
    assert _system_texts(stopping).count("Daemon shutting down (Test)") == 1


def test_shutdown_default_reason(stopping) -> None:
    assert stopping.client.post("/api/shutdown").json() == {"shutting_down": True}
    assert _system_texts(stopping)[-1] == "Daemon shutting down (API)"


def test_shutdown_blank_reason_and_invalid_body(stopping) -> None:
    _assert_error(stopping.client.post("/api/shutdown", json={"reason": 5}), 400, "invalid_param")
    assert stopping.calls == []
    stopping.client.post("/api/shutdown", json={"reason": "  "})
    assert _system_texts(stopping)[-1] == "Daemon shutting down (API)"


def test_shutdown_while_released_closes_for_good(stopping) -> None:
    stopping.client.post(q("/api/port/release"), json={"timeout_s": 1})
    attempts = stopping.factory.attempts
    stopping.client.post("/api/shutdown", json={"reason": "Test"})
    wait_until(lambda: len(stopping.calls) == 1)
    time.sleep(1.5)  # Lease wäre abgelaufen: der Port bleibt trotzdem zu
    assert stopping.factory.attempts == attempts
    assert not stopping.factory.current.is_open


def test_shutdown_notifies_websocket(stopping) -> None:
    with stopping.client.websocket_connect(q("/api/stream?source=system")) as ws:
        assert ws.receive_json()["type"] == "status"
        stopping.client.post("/api/shutdown", json={"reason": "WS"})
        msgs = []
        while not msgs or msgs[-1]["type"] != "shutdown":
            msgs.append(ws.receive_json())
        assert msgs[-1] == {"type": "shutdown"}
        texts = [m["line"]["text"] for m in msgs if m["type"] == "line"]
        assert texts == ["Daemon shutting down (WS)"]  # die Zeile kommt vor der Nachricht
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1001
    assert len(stopping.calls) == 1


def test_shutdown_ends_open_wait_with_timeout(stopping) -> None:
    result: dict = {}

    def waiter() -> None:
        result.update(stopping.client.get(q("/api/wait?pattern=never&timeout=30")).json())

    t = threading.Thread(target=waiter)
    t.start()
    time.sleep(0.3)  # wait hängt
    stopping.client.post("/api/shutdown", json={"reason": "wait"})
    t.join(10)
    assert not t.is_alive()
    assert result["result"] == "timeout" and result["line"] is None
    assert result["waited_s"] < 10
    assert len(stopping.calls) == 1


def test_web_ui(ctx) -> None:
    r = ctx.client.get("/")
    assert r.status_code == 200 and "debugMonitor" in r.text
    assert ctx.client.get("/ui/index.html").status_code == 200
    _assert_error(ctx.client.get("/ui/fehlt.js"), 404, "not_found")
