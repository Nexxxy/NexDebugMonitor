"""Flash-Schutz bei ``POST /api/port/release`` (spec_rest_port): Identifizieren vor der
Freigabe, ``device_owned``, ``force_flash``, unbekannte MAC, ``failed``, nur Port — mit
Fake-Serial, Fake-Port-Liste und Fake-MAC-Leser."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import FakeFactory, FakeMacReader, assign, connected, make_manager, wait_until
from dbgmon.errors import ProjectError
from dbgmon.identify import IdentifyResult
from dbgmon.server import create_app
from dbgmon.store import LineFilter, Store

MAC1 = "24:0a:c4:12:34:56"


def _texts(store: Store, pid: str) -> list[str]:
    return [x["text"] for x in store.query_lines(LineFilter(project=pid), 10000)[0]]


def _state(m, port: str = "COM3") -> str:
    return m.connection(port).link.status().state


@pytest.fixture
def ctx(store: Store, factory: FakeFactory, macs: FakeMacReader):
    """Gestarteter Manager: Projekte ``a`` und ``c`` tragen beide COM3 ein; der Port ist offen."""
    m = make_manager(store, factory, macs, buffer_seconds=0.3, buffer_lines=50)
    m.start()
    a = m.create("a", "COM3")["id"]
    c = m.create("c", "COM3")["id"]
    connected(m, "COM3")
    yield SimpleNamespace(manager=m, store=store, factory=factory, macs=macs, a=a, c=c)
    m.stop()


# ---------------------------------------------------------------- mit project


def test_release_identifies_first_and_registers_unknown_mac(ctx) -> None:
    m, store = ctx.manager, ctx.store
    ctx.macs.macs["COM3"] = MAC1  # unbekannte MAC
    r = m.release("a", None, 30)
    assert ctx.macs.calls == ["COM3"]  # vor der Freigabe identifiziert
    assert r["released"] is True and r["project"] == ctx.a and r["port"] == "COM3"
    assert r["mac"] == MAC1 and r["forced"] is False and r["status"]["state"] == "released"
    assert store.get_device(MAC1)["project_id"] == ctx.a  # beim anfragenden Projekt eingetragen
    conn = m.connection("COM3")
    assert conn.identity == "known" and conn.assigned == ctx.a and conn.assigned_by == "device"
    assert _state(m) == "released"
    assert f"Board {MAC1} on COM3 assigned (device)" in _texts(store, ctx.a)

    # bekannte Identität: kein zweites Identifizieren, nur der Lease wird verlängert
    r = m.release("a", None, 60)
    assert r["released"] is True and ctx.macs.calls == ["COM3"]


def test_release_device_owned_releases_nothing(ctx) -> None:
    m, store = ctx.manager, ctx.store
    store.upsert_device(MAC1, ctx.c)
    ctx.macs.macs["COM3"] = MAC1
    with pytest.raises(ProjectError) as exc:
        m.release("a", None, 30)
    assert exc.value.code == "device_owned"
    ref_c = {"id": ctx.c, "name": "c"}
    assert exc.value.details == {"held_by": ref_c, "projects": [ref_c], "mac": MAC1}
    conn = m.connection("COM3")
    assert conn.identity == "known" and conn.assigned == ctx.c  # das Identifizieren ordnete c zu
    assert store.get_device(MAC1)["project_id"] == ctx.c
    wait_until(lambda: _state(m) == "connected")  # nichts freigegeben


def test_force_flash_adds_device_then_releases(ctx) -> None:
    m, store = ctx.manager, ctx.store
    store.upsert_device(MAC1, ctx.c)
    ctx.macs.macs["COM3"] = MAC1
    m.identify("COM3")
    conn = m.connection("COM3")
    assert conn.assigned == ctx.c
    session_c = m.get("c").status()["session"]
    assert session_c is not None

    r = m.release("a", None, 30, force_flash=True)
    assert r["released"] is True and r["forced"] is True and r["project"] == ctx.a and r["mac"] == MAC1
    assert ctx.macs.calls == ["COM3"]  # schon bekannt: nicht erneut identifiziert
    dev = store.get_device(MAC1)
    # zusätzlich für a eingetragen (das letzte Projekt), c behält das Gerät
    assert dev["project_id"] == ctx.a and [e["project_id"] for e in dev["projects"]] == [ctx.a, ctx.c]
    assert conn.assigned == ctx.a and conn.assigned_by == "device"
    assert _state(m) == "released"
    # system-Zeilen in beiden Projekten, das alte bekommt device_left
    assert f"Board {MAC1} on COM3 now assigned to project a" in _texts(store, ctx.c)
    assert store.get_session(ctx.c, session_c)["end_reason"] == "device_left"
    assert f"Board {MAC1} on COM3 assigned (device)" in _texts(store, ctx.a)

    # beide Kombinationen sind bekannt: c gibt ohne force_flash frei, forced ist false
    r = m.release("c", None, 30)
    assert r["released"] is True and r["forced"] is False and r["project"] == ctx.c
    assert conn.assigned == ctx.c and store.get_device(MAC1)["project_id"] == ctx.c


def test_force_flash_on_own_board_is_not_forced(ctx) -> None:
    ctx.store.upsert_device(MAC1, ctx.a)
    ctx.macs.macs["COM3"] = MAC1
    r = ctx.manager.release("a", None, 30, force_flash=True)
    assert r["released"] is True and r["forced"] is False and r["mac"] == MAC1


def test_failed_identity_releases_without_protection(ctx) -> None:
    m = ctx.manager
    r = m.release("a", None, 30)  # kein ESP32 am Port (Fake-Leser ohne Eintrag)
    assert r["released"] is True and r["mac"] is None and r["forced"] is False
    conn = m.connection("COM3")
    assert conn.identity == "failed" and conn.assigned == ctx.a and conn.assigned_by == "flash"
    m.acquire("a", None)
    wait_until(lambda: _state(m) == "connected")
    m.release("c", None, 30)
    assert ctx.macs.calls == ["COM3"]  # failed wird nicht wiederholt
    assert conn.assigned == ctx.c and conn.assigned_by == "flash"


def test_released_connection_is_not_identified(ctx) -> None:
    """Ist die Verbindung schon freigegeben, lässt sich nichts lesen: Lease verlängern."""
    m = ctx.manager
    m.release(None, "COM3", 30)
    r = m.release("a", None, 90)
    assert r["released"] is True and r["mac"] is None
    assert ctx.macs.calls == [] and m.connection("COM3").identity == "unknown"
    assert m.connection("COM3").assigned == ctx.a
    assert r["status"]["lease_remaining_s"] > 30


# ---------------------------------------------------------------- nur mit port


def test_port_only_has_no_protection(ctx) -> None:
    m, store = ctx.manager, ctx.store
    store.upsert_device(MAC1, ctx.c)
    ctx.macs.macs["COM3"] = MAC1
    r = m.release(None, "com3", 30, force_flash=True)  # force_flash ohne project: ohne Wirkung
    assert ctx.macs.calls == []  # ohne Projekt kein Identifizieren
    assert r["released"] is True and r["forced"] is False and r["project"] == ctx.a  # ältestes Projekt
    assert m.connection("COM3").assigned is None
    m.acquire(None, "COM3")
    wait_until(lambda: _state(m) == "connected")
    m.identify("COM3")  # Board gehört c: die Verbindung folgt dem Gerät
    r = m.release(None, "COM3", 30)
    assert r["released"] is True and r["project"] == ctx.c and r["mac"] == MAC1


# ---------------------------------------------------------------- Nebenläufigkeit


class _SlowReader:
    """MAC-Leser, der erst nach ``go`` antwortet."""

    def __init__(self) -> None:
        self.go = threading.Event()
        self.started = threading.Event()
        self.calls = 0

    def __call__(self, port: str, timeout_s: float) -> IdentifyResult:
        self.calls += 1
        self.started.set()
        assert self.go.wait(10)
        return IdentifyResult(MAC1, "ESP32-D0WD-V3")


def test_release_waits_for_running_identify(store: Store, factory: FakeFactory) -> None:
    reader = _SlowReader()
    m = make_manager(store, factory, reader)  # type: ignore[arg-type]
    m.start()
    try:
        m.create("a", "COM3")
        c = m.create("c", "COM3")["id"]
        store.upsert_device(MAC1, c)
        connected(m, "COM3")
        threading.Thread(target=m.identify, args=("COM3",), daemon=True).start()
        assert reader.started.wait(5)
        result: dict = {}

        def release() -> None:
            try:
                result["r"] = m.release("a", None, 30)
            except ProjectError as exc:
                result["e"] = exc

        t = threading.Thread(target=release, daemon=True)
        t.start()
        t.join(0.3)
        assert t.is_alive()  # wartet auf das laufende Identifizieren
        reader.go.set()
        t.join(10)
        assert not t.is_alive()
        assert result["e"].code == "device_owned"  # Ergebnis des laufenden Identifizierens
        assert reader.calls == 1
        assert m.connection("COM3").link.status().state != "released"
    finally:
        m.stop()


# ---------------------------------------------------------------- REST


@pytest.fixture
def api(store: Store, factory: FakeFactory, macs: FakeMacReader):
    m = make_manager(store, factory, macs)
    a = m.create("a", "COM3")["id"]
    c = m.create("c", "COM3")["id"]
    with TestClient(create_app(m)) as client:
        assign(m, "COM3", "a")
        yield SimpleNamespace(client=client, manager=m, a=a, c=c, macs=macs, store=store)


def test_rest_acquire_port_wins_over_project(api) -> None:
    """``acquire`` mit ``project`` und Body-``port``: der Port gilt (Flash-Hook Schritt 4)."""
    m = api.manager
    m.create("d", "COM4")
    connected(m, "COM4")
    r = api.client.post("/api/port/release?project=d", json={"port": "COM3", "timeout_s": 60}).json()
    assert r["released"] is True and r["project"] != api.a and r["port"] == "COM3"
    assert _state(m, "COM3") == "released"
    m.release(None, "COM4", 60)  # COM4 (eingetragener Port von d) ebenfalls frei

    resp = api.client.post(f"/api/port/acquire?project={r['project']}", json={"port": "com3"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["name"] == "d"  # Ergebnis: das angegebene Projekt
    assert _state(m, "COM3") != "released"  # der Port aus dem Body ist zurück
    assert _state(m, "COM4") == "released"  # der eingetragene Port von d nicht
    resp = api.client.post("/api/port/acquire?project=d", json={"port": "COM9"})
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"


def test_rest_device_owned_and_force_flash(api) -> None:
    api.store.upsert_device(MAC1, api.c)
    api.macs.macs["COM3"] = MAC1
    resp = api.client.post("/api/port/release?project=a", json={"timeout_s": 30})
    assert resp.status_code == 409, resp.text
    err = resp.json()["error"]
    assert err["code"] == "device_owned" and err["held_by"] == {"id": api.c, "name": "c"}
    assert err["projects"] == [{"id": api.c, "name": "c"}]
    assert err["mac"] == MAC1 and "project c" in err["message"]

    resp = api.client.post(
        "/api/port/release?project=a", json={"timeout_s": 30, "port": "com3", "force_flash": True}
    )
    assert resp.status_code == 200, resp.text
    r = resp.json()
    assert r["released"] is True and r["forced"] is True and r["mac"] == MAC1
    assert r["project"] == api.a and r["port"] == "COM3" and r["status"]["state"] == "released"
    assert api.store.get_device(MAC1)["project_id"] == api.a
    [conn] = api.client.get("/api/status").json()["connections"]
    assert conn["project"] == {"id": api.a, "name": "a"} and conn["assigned_by"] == "device"
    [dev] = api.client.get("/api/devices?project=c").json()["devices"]  # c behält das Gerät
    assert [p["name"] for p in dev["projects"]] == ["a", "c"]
