"""Daemon-Flash über Manager, REST und Strom (spec_rest_flash) — mit Fake-Serial,
Fake-MAC-Leser und Fake-Runner (kein esptool, keine Hardware)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from conftest import FakeFactory, FakeMacReader, LocalClient, assign, connected, make_manager, wait_until
from dbgmon import flash as flash_mod
from dbgmon import flashjobs
from dbgmon.errors import ProjectError
from dbgmon.identify import IdentifyResult
from dbgmon.server import create_app
from dbgmon.store import UNKNOWN_ID, LineFilter, Store

MAC1 = "24:0a:c4:12:34:56"
RTS_PULSE = [("dtr", False), ("rts", True), ("rts", False)]


class FakeRunner:
    """``FlashRunner`` ohne esptool: Fortschritt je Datei in ``steps`` Schritten mit kleinen
    Pausen. Ist ``hold`` gesetzt, wartet er nach dem ersten Fortschritt auf ``go`` (oder den
    Abbruch); ``rc``/``error`` bestimmen das Ergebnis, ``raise_exc`` lässt ihn scheitern."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, str, str, float]] = []
        self.hold = threading.Event()
        self.go = threading.Event()
        self.waiting = threading.Event()
        self.rc = 0
        self.error: str | None = None
        self.raise_exc: Exception | None = None
        self.steps = 4
        self.pause = 0.01

    def __call__(
        self, request, port, after, on_event, timeout_s=600.0, *, cancel: threading.Event | None = None
    ) -> tuple[int, str | None]:
        self.calls.append((request, port, after, timeout_s))
        if self.raise_exc is not None:
            raise self.raise_exc
        on_event({"t": "msg", "level": "info", "text": "Connecting..."})
        for i, image in enumerate(request.images):
            for k in range(1, self.steps + 1):
                cur = k * image.size // self.steps
                on_event({"t": "progress", "file": i, "cur": cur, "total": image.size})
                time.sleep(self.pause)
                if self.hold.is_set():
                    self.waiting.set()
                    while not self.go.wait(0.01):
                        if cancel is not None and cancel.is_set():
                            error = f"flashing {port} was cancelled"
                            on_event({"t": "done", "rc": 1, "error": error})
                            return 1, error
        on_event({"t": "done", "rc": self.rc, "error": self.error})
        return self.rc, self.error


def _bin(tmp_path: Path, name: str, size: int) -> str:
    path = tmp_path / name
    path.write_bytes(b"\xe9" + b"\x00" * (size - 1))
    return str(path)


def _texts(store: Store, pid: str) -> list[str]:
    return [x["text"] for x in store.query_lines(LineFilter(project=pid), 10000)[0]]


def _assert_error(resp, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    err = resp.json()["error"]
    assert err["code"] == code and err["message"]
    return err


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def after() -> dict[str, str]:
    return {"mode": "no-reset"}


@pytest.fixture
def api(store: Store, factory: FakeFactory, macs: FakeMacReader, runner: FakeRunner, after, tmp_path: Path):
    """App mit Projekten ``a`` und ``c`` an COM3; die Verbindung ist ``a`` zugeordnet."""
    m = make_manager(store, factory, macs, flash_runner=runner, flash_after=lambda port: after["mode"])
    a = m.create("a", "COM3")["id"]
    c = m.create("c", "COM3")["id"]
    boot = _bin(tmp_path, "boot.bin", 1000)
    fw = _bin(tmp_path, "fw.bin", 3000)
    body = {"images": [{"offset": "0x1000", "file": boot}, {"offset": 0x10000, "file": fw}]}
    with LocalClient(create_app(m)) as client:
        assign(m, "COM3", "a")
        yield SimpleNamespace(
            client=client, manager=m, store=store, factory=factory, macs=macs, runner=runner, a=a, c=c,
            body=body, tmp_path=tmp_path,
        )


def _done(api, job_id: str) -> dict[str, Any]:
    """Wartet auf das Ende des Jobs und das Wiederöffnen des Ports; liefert den Job."""
    wait_until(lambda: api.client.get(f"/api/flash/{job_id}").json()["state"] != "running", timeout=5)
    wait_until(lambda: not api.manager.is_flashing("COM3"), timeout=5)
    return api.client.get(f"/api/flash/{job_id}").json()


def _start(api, project: str | None = "a", **extra: Any) -> dict[str, Any]:
    url = f"/api/flash?project={project}" if project else "/api/flash"
    resp = api.client.post(url, json={**api.body, **extra})
    assert resp.status_code == 202, resp.text
    return resp.json()["job"]


# ---------------------------------------------------------------- Ablauf


def test_flash_success(api) -> None:
    m, store = api.manager, api.store
    job = _start(api)
    assert set(job) == {
        "id", "project", "port", "chip", "forced", "state", "phase", "percent", "file_index",
        "file_count", "bytes_done", "bytes_total", "started", "ended", "start_line_id", "rc", "error",
    }
    assert job["forced"] is False
    assert job["state"] == "running" and job["phase"] == "preparing" and job["percent"] == 0
    assert job["project"] == {"id": api.a, "name": "a"} and job["port"] == "COM3" and job["chip"] == "auto"
    assert job["file_count"] == 2 and job["bytes_total"] == 4000 and job["file_index"] == 0
    assert job["ended"] is None and job["rc"] is None and job["error"] is None
    assert isinstance(job["start_line_id"], int)

    final = _done(api, job["id"])
    assert final["state"] == "done" and final["phase"] == "finished" and final["percent"] == 100
    assert final["rc"] == 0 and final["error"] is None and final["ended"] is not None
    assert final["bytes_done"] == 4000 and final["file_index"] == 2
    [(request, port, mode, timeout_s)] = api.runner.calls
    assert port == "COM3" and mode == "no-reset" and timeout_s == flash_mod.DEFAULT_TIMEOUT_S
    assert [i.offset for i in request.images] == [0x1000, 0x10000]

    # genau zwei Flash-Zeilen, ohne „State flashing“ o. ä.; danach Reset per RTS
    texts = _texts(store, api.a)
    flash_lines = [t for t in texts if t.startswith("Flash ")]
    assert flash_lines[0] == f"Flash started: 2 files, 4000 bytes, chip auto, 460800 baud (job {job['id']})"
    assert len(flash_lines) == 2 and flash_lines[1].startswith("Flash finished in ")
    assert flash_lines[1].endswith(" s")
    assert not any(t.startswith("State flashing") or "flashing finished" in t for t in texts)
    lines = store.query_lines(LineFilter(project=api.a), 10000)[0]
    start = next(x for x in lines if x["id"] == job["start_line_id"])
    assert start["text"] == flash_lines[0] and start["source"] == "system" and start["level"] == "info"
    wait_until(lambda: "Reset after flashing (RTS 100 ms)" in _texts(store, api.a))
    assert m.connection("COM3").link.status().state == "connected"
    assert api.factory.current.signal_log == RTS_PULSE
    assert m.get("a").status()["flash"] is None


def test_flash_started_line_singular(api) -> None:
    """Eine Datei: „1 file“ (Singular) in der Startzeile."""
    one = {"images": [{"offset": 0, "file": _bin(api.tmp_path, "app.bin", 100)}]}
    resp = api.client.post("/api/flash?project=a", json=one)
    assert resp.status_code == 202, resp.text
    job = _done(api, resp.json()["job"]["id"])
    start = next(t for t in _texts(api.store, api.a) if t.startswith("Flash started"))
    assert start == f"Flash started: 1 file, 100 bytes, chip auto, 460800 baud (job {job['id']})"


def test_state_flashing_and_refusals(api) -> None:
    api.runner.hold.set()
    job = _start(api)
    assert api.runner.waiting.wait(5)
    c = api.client
    for name in ("a", "c"):  # alle Projekte am Port zeigen flashing und den Job
        st = c.get(f"/api/projects/{name}").json()
        assert st["state"] == "flashing" and st["lease_remaining_s"] is None
        assert st["flash"]["id"] == job["id"] and st["flash"]["start_line_id"] == job["start_line_id"]
    assert c.get("/api/flash?project=a").json()["job"]["id"] == job["id"]

    _assert_error(c.post("/api/send?project=a", json={"text": "x"}), 409, "port_not_connected")
    _assert_error(c.post("/api/reset?project=a"), 409, "port_not_connected")
    _assert_error(c.post("/api/port/release?project=a", json={"timeout_s": 30}), 409, "port_flashing")
    _assert_error(c.post("/api/port/release", json={"port": "com3"}), 409, "port_flashing")
    _assert_error(c.post("/api/port/acquire?project=a"), 409, "port_flashing")
    _assert_error(c.post("/api/connections/identify", json={"port": "COM3"}), 409, "port_flashing")
    resp = c.post("/api/connections/assign", json={"port": "COM3", "project": "c"})
    _assert_error(resp, 409, "port_flashing")
    _assert_error(c.patch("/api/projects/a", json={"baud": 9600}), 409, "port_flashing")
    _assert_error(c.patch("/api/projects/c", json={"port": "COM4"}), 409, "port_flashing")
    _assert_error(c.patch("/api/projects/c", json={"port": None}), 409, "port_flashing")
    _assert_error(c.delete("/api/projects/c"), 409, "port_flashing")
    err = _assert_error(c.post("/api/flash?project=a", json=api.body), 409, "flash_running")
    assert job["id"] in err["message"]
    _assert_error(c.post("/api/flash", json={**api.body, "port": "com3"}), 409, "flash_running")
    # ein anderes Projekt auf den geflashten Port umstellen geht auch nicht
    c.post("/api/projects", json={"name": "d", "port": "COM5"})
    _assert_error(c.patch("/api/projects/d", json={"port": "COM3"}), 409, "port_flashing")
    # erlaubt: mark, Umbenennen, Baud bei unveränderter Baudrate
    assert c.post("/api/mark?project=a", json={"text": "during flash"}).status_code == 200
    assert c.patch("/api/projects/c", json={"name": "c2", "baud": 115200}).status_code == 200
    assert api.manager.connection("COM3").assigned == api.a
    assert len(api.runner.calls) == 1

    api.runner.go.set()
    assert _done(api, job["id"])["state"] == "done"
    assert c.get("/api/projects/a").json()["state"] == "connected"
    assert c.post("/api/send?project=a", json={"text": "x"}).status_code == 200


def test_flash_failure_still_reopens_and_resets(api) -> None:
    api.runner.rc, api.runner.error = 2, "No ESP32 answered on COM3 (could not enter download mode)"
    job = _start(api)
    final = _done(api, job["id"])
    assert final["state"] == "failed" and final["phase"] == "finished"
    assert final["rc"] == 2 and final["error"] == api.runner.error and final["percent"] < 100
    lines = api.store.query_lines(LineFilter(project=api.a, sources=("system",)), 10000)[0]
    failed = [x for x in lines if x["text"].startswith("Flash failed")]
    assert [x["text"] for x in failed] == [f"Flash failed: {api.runner.error} (exit code 2)"]
    assert failed[0]["level"] == "error"
    wait_until(lambda: "Reset after flashing (RTS 100 ms)" in _texts(api.store, api.a))
    assert api.factory.current.signal_log == RTS_PULSE


@pytest.mark.parametrize("rc", [0, 2])
def test_reopen_after_flash_keeps_session(api, rc: int) -> None:
    """Das Wiederöffnen nach dem Flash (Erfolg wie Fehler) beginnt keine Sitzung ``connect``:
    „State connected“ und der Reset stehen in der Sitzung des Flashs; die nächste Sitzung
    beginnt erst mit der Boot-Erkennung (hier: Boot-Marker)."""
    store = api.store
    if rc:
        api.runner.rc, api.runner.error = rc, "No ESP32 answered on COM3"
    job = _start(api)
    _done(api, job["id"])
    wait_until(lambda: "Reset after flashing (RTS 100 ms)" in _texts(store, api.a))
    lines = store.query_lines(LineFilter(project=api.a), 10000)[0]
    start = next(x for x in lines if x["id"] == job["start_line_id"])
    nr = start["session"]
    sessions = store.list_sessions(api.a)
    assert sessions[0]["session"] == nr  # keine neue Sitzung nach dem Flash
    assert not any(x["text"].startswith("Session ") and x["id"] > start["id"] for x in lines)

    end = next(x for x in lines if x["text"].startswith(("Flash finished", "Flash failed")))
    after = [x for x in lines if x["id"] > end["id"]]
    assert [x["text"] for x in after] == [
        "State connected: COM3 opened at 115200 baud", "Reset after flashing (RTS 100 ms)",
    ]
    assert {x["session"] for x in (start, end, *after)} == {nr}

    # die Firmware startet: der Boot-Marker beginnt die nächste Sitzung
    api.factory.current.inject(b"\x1b[0;32m31 ] #NEXLOG BOOT reason=ESP_RST_SW\n")
    wait_until(lambda: store.list_sessions(api.a)[0]["session"] == nr + 1)
    sess = store.list_sessions(api.a)[0]
    assert sess["reason"] == "boot_marker" and sess["boot_reason"] == "ESP_RST_SW"
    assert [s["reason"] for s in store.list_sessions(api.a)[1:]] == [s["reason"] for s in sessions]


def test_runner_exception_ends_job(api) -> None:
    api.runner.raise_exc = RuntimeError("boom")
    job = _start(api)
    final = _done(api, job["id"])
    assert final["state"] == "failed" and final["rc"] == 1
    assert "boom" in final["error"]
    assert api.manager.connection("COM3").link.status().state == "connected"


@pytest.mark.parametrize("after", [{"mode": "hard-reset"}])
def test_hard_reset_mode_has_no_pulse(api) -> None:
    job = _start(api)
    _done(api, job["id"])
    assert api.runner.calls[0][2] == "hard-reset"
    assert api.manager.connection("COM3").link.status().state == "connected"
    assert api.factory.current.signal_log == []
    assert not any("Reset after flashing" in t for t in _texts(api.store, api.a))


def test_stream_flash_messages(api) -> None:
    api.runner.steps, api.runner.pause = 40, 0.01  # 80 Fortschritte in ~0,8 s
    with api.client.websocket_connect("/api/stream?project=a&source=system") as ws:
        assert ws.receive_json()["type"] == "status"
        job = _start(api)
        msgs: list[dict[str, Any]] = []
        while not (msgs and msgs[-1]["type"] == "flash" and msgs[-1]["flash"]["state"] != "running"):
            msgs.append(ws.receive_json())
    flash_msgs = [x["flash"] for x in msgs if x["type"] == "flash"]
    assert all(f["id"] == job["id"] for f in flash_msgs)
    assert flash_msgs[0]["state"] == "running" and flash_msgs[0]["phase"] == "preparing"
    assert flash_msgs[-1]["state"] == "done" and flash_msgs[-1]["percent"] == 100
    assert 3 <= len(flash_msgs) < 40  # gedrosselt
    percents = [f["percent"] for f in flash_msgs]
    assert percents == sorted(percents)
    # die Start-Zeile kommt vor der ersten flash-Nachricht, die Ende-Zeile vor der letzten
    kinds = [(x["type"], x.get("line", {}).get("text", "")) for x in msgs]
    first_flash = next(i for i, k in enumerate(kinds) if k[0] == "flash")
    assert any(t.startswith("Flash started") for _, t in kinds[:first_flash])
    assert any(t.startswith("Flash finished") for _, t in kinds[:-1])
    states = [x["status"]["state"] for x in msgs if x["type"] == "status"]
    assert "flashing" in states


# ---------------------------------------------------------------- Flash-Schutz


def test_device_owned_flashes_nothing(api) -> None:
    api.store.upsert_device(MAC1, api.c)
    api.macs.macs["COM3"] = MAC1
    err = _assert_error(api.client.post("/api/flash?project=a", json=api.body), 409, "device_owned")
    ref_c = {"id": api.c, "name": "c"}
    assert err["held_by"] == ref_c and err["projects"] == [ref_c] and err["mac"] == MAC1
    assert api.runner.calls == [] and not api.manager.is_flashing("COM3")
    wait_until(lambda: api.manager.connection("COM3").link.status().state == "connected")
    assert api.client.get("/api/flash?project=a").json() == {"job": None}

    job = _start(api, force_flash=True)  # nur nach Rückfrage: zusätzlich eintragen und flashen
    assert job["project"] == {"id": api.a, "name": "a"}
    assert job["forced"] is True  # neue Kombination per force_flash eingetragen (wie release)
    dev = api.store.get_device(MAC1)
    assert [e["project_id"] for e in dev["projects"]] == [api.a, api.c]
    assert api.manager.connection("COM3").assigned == api.a
    final = _done(api, job["id"])
    assert final["state"] == "done" and final["forced"] is True
    assert api.macs.calls == ["COM3"]  # einmal identifiziert, dann bekannt

    # die Kombination ist jetzt bekannt: erneut mit force_flash ist nichts mehr neu
    job = _start(api, force_flash=True)
    assert job["forced"] is False
    _done(api, job["id"])


def test_force_flash_on_own_board_is_not_forced(api) -> None:
    api.store.upsert_device(MAC1, api.a)
    api.macs.macs["COM3"] = MAC1
    job = _start(api, force_flash=True)
    assert job["forced"] is False
    _done(api, job["id"])


def test_unknown_mac_is_registered(api) -> None:
    api.macs.macs["COM3"] = MAC1
    job = _start(api, project="c")  # c übernimmt das Board per Flash
    assert job["forced"] is False  # unbekannte MAC: eingetragen, aber nicht per force_flash
    assert api.macs.calls == ["COM3"]
    assert api.store.get_device(MAC1)["project_id"] == api.c
    conn = api.manager.connection("COM3")
    assert conn.assigned == api.c and conn.assigned_by == "device"
    assert job["project"] == {"id": api.c, "name": "c"}
    _done(api, job["id"])
    texts = _texts(api.store, api.c)
    assert any(t.startswith("Flash started") for t in texts)
    assert any(t.startswith("Flash finished") for t in texts)
    assert not any(t.startswith("Flash ") for t in _texts(api.store, api.a))


def test_reopen_uses_baud_of_new_owner(api) -> None:
    """Übernimmt ein Projekt mit anderer Baudrate das Board per Flash, öffnet der Port nach
    dem Flash gleich mit dieser Baudrate (kein zweites Öffnen, das die Startausgabe kostet)."""
    assert api.client.patch("/api/projects/c", json={"baud": 9600}).status_code == 200
    assert api.manager.connection("COM3").link.status().baud == 115200  # zugeordnet: a
    job = _start(api, project="c")
    opened = len(api.factory.opened)
    _done(api, job["id"])
    st = api.manager.connection("COM3").link.status()
    assert st.state == "connected" and st.baud == 9600
    assert len(api.factory.opened) == opened + 1
    assert api.factory.current.baudrate == 9600 and api.factory.current.signal_log == RTS_PULSE


def test_port_only_has_no_protection(api) -> None:
    api.store.upsert_device(MAC1, api.c)
    api.macs.macs["COM3"] = MAC1
    job = _start(api, project=None, port="com3", force_flash=True)  # force_flash ohne Wirkung
    assert job["forced"] is False
    assert api.macs.calls == []
    assert job["project"] == {"id": api.a, "name": "a"} and job["port"] == "COM3"  # wie release
    assert api.manager.connection("COM3").assigned == api.a
    _done(api, job["id"])
    assert any(t.startswith("Flash finished") for t in _texts(api.store, api.a))


def test_port_without_connection(api) -> None:
    """Kein Projekt trägt den Port ein: trotzdem flashen, ohne Zeilen, nichts zu öffnen."""
    with api.client.websocket_connect(f"/api/stream?project={UNKNOWN_ID}") as ws:
        assert ws.receive_json()["type"] == "status"
        job = _start(api, project=None, port="COM7")
        assert job["project"] is None and job["start_line_id"] is None and job["port"] == "COM7"
        msgs: list[dict[str, Any]] = []
        while not (msgs and msgs[-1]["type"] == "flash" and msgs[-1]["flash"]["state"] != "running"):
            msgs.append(ws.receive_json())
    assert msgs[-1]["flash"]["state"] == "done"
    assert api.runner.calls[0][1] == "COM7"
    assert api.manager.connection("COM7") is None
    assert not any(t.startswith("Flash ") for p in (api.a, api.c, UNKNOWN_ID) for t in _texts(api.store, p))
    # mit Projekt und fremdem Port ebenso
    job = _start(api, project="a", port="COM8")
    assert job["project"] is None
    _done(api, job["id"])


# ---------------------------------------------------------------- Fehler


def test_validation_errors(api) -> None:
    c = api.client
    err = _assert_error(c.post("/api/flash", json=api.body), 400, "invalid_param")
    assert "project" in err["message"] and "port" in err["message"]
    _assert_error(c.post("/api/flash?project=nope", json=api.body), 404, "not_found")
    err = _assert_error(c.post("/api/flash?project=a", json={}), 400, "invalid_param")
    assert "images" in err["message"]
    err = _assert_error(c.post("/api/flash?project=a", json={**api.body, "extra": 1}), 400, "invalid_param")
    assert "extra" in err["message"]
    bad = {"images": [{"offset": 0, "file": "relative.bin"}]}
    err = _assert_error(c.post("/api/flash?project=a", json=bad), 400, "invalid_param")
    assert "images[0].file" in err["message"]
    err = _assert_error(c.post("/api/flash?project=a", json={**api.body, "baud": 1}), 400, "invalid_param")
    assert "baud" in err["message"]
    _assert_error(c.post("/api/flash?project=a", content=b"{nope"), 400, "invalid_param")
    _assert_error(c.post("/api/flash?project=a"), 400, "invalid_param")
    c.post("/api/projects", json={"name": "noport"})
    _assert_error(c.post("/api/flash?project=noport", json=api.body), 409, "no_port_configured")
    assert api.runner.calls == []


def test_esptool_missing(api, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    monkeypatch.setattr(flash_mod, "_chip_list_cache", None)
    monkeypatch.setitem(sys.modules, "esptool.targets", None)
    _assert_error(api.client.post("/api/flash?project=a", json=api.body), 503, "esptool_missing")


def test_released_port(api) -> None:
    api.client.post("/api/port/release", json={"port": "COM3", "timeout_s": 60})
    _assert_error(api.client.post("/api/flash?project=a", json=api.body), 409, "port_released")
    assert api.runner.calls == []
    assert api.manager.connection("COM3").link.status().state == "released"


def test_get_flash(api) -> None:
    c = api.client
    _assert_error(c.get("/api/flash/doesnotexist"), 404, "not_found")
    _assert_error(c.get("/api/flash"), 400, "invalid_param")
    _assert_error(c.get("/api/flash?project=nope"), 404, "not_found")
    assert c.get("/api/flash?project=a").json() == {"job": None}
    job = _start(api)
    _done(api, job["id"])
    assert c.get(f"/api/flash/{job['id']}").json()["state"] == "done"
    assert c.get("/api/flash?project=a").json()["job"]["id"] == job["id"]  # der letzte
    # c trägt denselben Port ein: der laufende Job zählt (wie Project.flash), ein beendeter nicht
    assert c.get("/api/flash?project=c").json() == {"job": None}
    api.runner.hold.set()
    job2 = _start(api)
    assert api.runner.waiting.wait(5)
    assert c.get("/api/flash?project=c").json()["job"]["id"] == job2["id"]
    api.runner.go.set()
    _done(api, job2["id"])
    assert c.get("/api/flash?project=a").json()["job"]["id"] == job2["id"]


def test_jobs_limit(api) -> None:
    ids = []
    for _ in range(flashjobs.JOBS_MAX + 1):
        job = _start(api, project=None, port="COM7")  # ohne Verbindung: schnell
        wait_until(lambda j=job: api.client.get(f"/api/flash/{j['id']}").json()["state"] != "running")
        wait_until(lambda: not api.manager.is_flashing("COM7"))
        ids.append(job["id"])
    _assert_error(api.client.get(f"/api/flash/{ids[0]}"), 404, "not_found")
    for job_id in ids[1:]:
        assert api.client.get(f"/api/flash/{job_id}").status_code == 200


class _GatedReader:
    def __init__(self) -> None:
        self.go = threading.Event()
        self.started = threading.Event()

    def __call__(self, port: str, timeout_s: float) -> IdentifyResult:
        self.started.set()
        assert self.go.wait(10)
        return IdentifyResult(MAC1, "ESP32-D0WD-V3")


def test_identifying_is_port_not_connected(
    store: Store, factory: FakeFactory, runner, tmp_path: Path
) -> None:
    reader = _GatedReader()
    m = make_manager(store, factory, reader, flash_runner=runner, flash_after=lambda p: "no-reset")
    m.start()
    try:
        m.create("a", "COM3")
        connected(m, "COM3")
        t = threading.Thread(target=m.identify, args=("COM3",), daemon=True)
        t.start()
        assert reader.started.wait(5)
        body = {"images": [{"offset": 0, "file": _bin(tmp_path, "x.bin", 100)}], "port": "COM3"}
        with pytest.raises(ProjectError) as exc:
            m.flash(None, body)
        assert exc.value.code == "port_not_connected"
        reader.go.set()
        t.join(10)
        assert runner.calls == []
    finally:
        reader.go.set()
        m.stop()


# ---------------------------------------------------------------- Daemon-Stopp


def test_daemon_stop_cancels_flash(store: Store, factory: FakeFactory, runner, tmp_path: Path) -> None:
    m = make_manager(store, factory, flash_runner=runner, flash_after=lambda p: "no-reset")
    m.start()
    stopped = False
    try:
        a = m.create("a", "COM3")["id"]
        assign(m, "COM3", "a")
        runner.hold.set()
        body = {"images": [{"offset": 0, "file": _bin(tmp_path, "x.bin", 100)}]}
        job = m.flash("a", body)
        assert runner.waiting.wait(5)
        opened = len(factory.opened)
        t0 = time.monotonic()
        m.stop()
        stopped = True
        assert time.monotonic() - t0 < 5
        final = m.flash_job(job["id"])
        assert final["state"] == "failed" and final["error"] == "daemon shutting down" and final["rc"] == 1
        assert final["ended"] is not None
        assert "Flash failed: daemon shutting down (exit code 1)" in _texts(store, a)
        assert len(factory.opened) == opened  # nicht wieder geöffnet
        assert m.connection("COM3") is None
    finally:
        runner.go.set()
        if not stopped:
            m.stop()
