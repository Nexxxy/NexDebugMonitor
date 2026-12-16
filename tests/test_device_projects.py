"""Geräte in mehreren Projekten, Zuordnung per Boot-Marker (``firmware``) und der Projekt-
Zustand ``standby`` (spec_rest_geraete#Zuordnung) — mit Fake-Serial und Fake-MAC-Leser."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import FakeFactory, FakeMacReader, LocalClient, connected, make_manager, wait_until
from dbgmon.errors import ProjectError
from dbgmon.server import create_app
from dbgmon.store import UNKNOWN_ID, LineFilter, Store

MAC1 = "24:0a:c4:12:34:56"
ID_Q = "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33"
ID_FREMD = "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d"


def _lines(store: Store, pid: str) -> list[dict]:
    return store.query_lines(LineFilter(project=pid), 10000)[0]


def _texts(store: Store, pid: str) -> list[str]:
    return [x["text"] for x in _lines(store, pid)]


def _marker_text(project: str | None, reason: str = "ESP_RST_POWERON") -> str:
    return f"#NEXLOG BOOT reason={reason}" + (f" project={project}" if project else "")


def _marker(project: str | None, ms: int = 21, reason: str = "ESP_RST_POWERON") -> bytes:
    """Boot-Marker der Lib NexLogMonitor (Level info) — ``project`` wie im Marker (jede Schreibweise)."""
    return f"\x1b[0;32m{ms} ] {_marker_text(project, reason)}\r\n".encode()


def _line(store: Store, pid: str, text: str) -> dict:
    return next(x for x in _lines(store, pid) if x["text"] == text)


@pytest.fixture
def ctx(store: Store, factory: FakeFactory, macs: FakeMacReader):
    """Gestarteter Manager mit kurzem RAM-Puffer: ``a`` und ``q`` (id ``ID_Q``) tragen beide
    COM3 ein (gleiche Baudrate); der Port ist offen, nichts zugeordnet."""
    m = make_manager(store, factory, macs, buffer_seconds=0.3, buffer_lines=50)
    m.start()
    a = m.create("a", "COM3")["id"]
    q = m.create("q", "COM3", project_id=ID_Q)["id"]
    conn = connected(m, "COM3")
    events: list[tuple[str, str, dict]] = []
    m.add_listener(lambda pid, kind, payload: events.append((pid, kind, payload)))
    yield SimpleNamespace(
        manager=m, store=store, factory=factory, macs=macs, a=a, q=q, conn=conn, events=events,
    )
    m.stop()


def _inject(ctx, data: bytes) -> None:
    """Ins zuletzt geöffnete Serial von COM3 (identify öffnet den Port neu)."""
    ctx.factory.port("COM3").inject(data)


# ---------------------------------------------------------------- identify: letztes Projekt


def test_identify_assigns_last_project(ctx) -> None:
    m, store = ctx.manager, ctx.store
    store.upsert_device(MAC1, ctx.q)
    store.upsert_device(MAC1, ctx.a)  # a ist das letzte Projekt
    ctx.macs.macs["COM3"] = MAC1
    conn = m.identify("COM3")["connection"]
    assert conn["project"] == {"id": ctx.a, "name": "a"} and conn["assigned_by"] == "device"

    # die Zuordnung macht q zum letzten Projekt; nach dem Umstecken folgt die Verbindung q
    m.assign("COM3", "q")
    assert store.get_device(MAC1)["project_id"] == ctx.q
    ctx.factory.absent.add("COM3")
    ctx.factory.port("COM3").unplug()
    wait_until(lambda: ctx.conn.assigned is None)
    ctx.factory.absent.clear()
    connected(m, "COM3")
    assert m.identify("COM3")["connection"]["project"] == {"id": ctx.q, "name": "q"}


def test_identify_keeps_selection_of_registered_project(ctx) -> None:
    """Per Auswahl einem Projekt zugeordnet, für das das Board eingetragen ist (nicht das
    letzte): Die Zuordnung bleibt (jetzt ``device``)."""
    m, store = ctx.manager, ctx.store
    store.upsert_device(MAC1, ctx.a)
    store.upsert_device(MAC1, ctx.q)  # q ist das letzte Projekt
    m.assign("COM3", "a")
    ctx.macs.macs["COM3"] = MAC1
    conn = m.identify("COM3")["connection"]
    assert conn["project"]["id"] == ctx.a and conn["assigned_by"] == "device"
    assert store.get_device(MAC1)["project_id"] == ctx.a  # last_used folgt der Zuordnung


def test_force_adds_and_every_project_keeps_the_board(ctx) -> None:
    m, store = ctx.manager, ctx.store
    b = m.create("b", "COM3")["id"]
    store.upsert_device(MAC1, ctx.a)
    ctx.macs.macs["COM3"] = MAC1
    m.identify("COM3")
    m.assign("COM3", "q", force=True)
    m.assign("COM3", "b", force=True)
    dev = store.get_device(MAC1)
    assert [e["project_id"] for e in dev["projects"]] == [b, ctx.q, ctx.a]
    # zwischen den eingetragenen Projekten ohne force
    for name, pid in (("a", ctx.a), ("q", ctx.q), ("b", b)):
        assert m.assign("COM3", name)["project"]["id"] == pid
    # ein viertes Projekt: device_owned mit allen dreien (das letzte zuerst)
    m.create("d", "COM3")
    with pytest.raises(ProjectError) as exc:
        m.assign("COM3", "d")
    assert [r["name"] for r in exc.value.details["projects"]] == ["b", "q", "a"]
    assert exc.value.details["held_by"]["name"] == "b"


# ---------------------------------------------------------------- Boot-Marker mit Projekt


def test_marker_assigns_and_moves_lines_from_unknown(ctx) -> None:
    store = ctx.store
    _inject(ctx, b"vorher\r\n")
    wait_until(lambda: "vorher" in _texts(store, UNKNOWN_ID))  # nach dem RAM-Puffer
    ctx.events.clear()

    _inject(ctx, _marker(ID_Q.upper()))  # Schreibweise im Marker egal
    wait_until(lambda: _marker_text(ID_Q.upper()) in _texts(store, ctx.q))
    assert ctx.conn.assigned == ctx.q and ctx.conn.assigned_by == "firmware"
    assert "vorher" in _texts(store, ctx.q) and _lines(store, UNKNOWN_ID) == []

    # Strecke aus Unknown (Sitzung assign), dann die Sitzung des Markers mit der Zeile
    marker = _line(store, ctx.q, _marker_text(ID_Q.upper()))
    sess = store.get_session(ctx.q, marker["session"])
    assert sess["reason"] == "boot_marker" and sess["boot_reason"] == "ESP_RST_POWERON"
    assert _line(store, ctx.q, "vorher")["session"] == marker["session"] - 1
    nr = marker["session"]
    started = _line(store, ctx.q, f"Session {nr} started (boot_marker, reason=ESP_RST_POWERON)")
    note = _line(store, ctx.q, "Board unknown on COM3 assigned (firmware)")
    assert started["id"] < note["id"] < marker["id"]
    assert note["session"] == marker["session"]
    assert store.list_devices() == []  # ohne bekannte MAC kein Gerät

    # Status an die Betroffenen (nach dem Link-Callback)
    wait_until(lambda: any(pid == ctx.q and kind == "status" for pid, kind, _ in ctx.events))
    assert ctx.manager.get("q").status()["state"] == "connected"
    assert ctx.manager.get("a").status()["state"] == "standby"
    # danach geht alles direkt nach q
    _inject(ctx, b"\x1b[0;32m30 ] weiter\r\n")
    wait_until(lambda: "weiter" in _texts(store, ctx.q))
    assert _line(store, ctx.q, "weiter")["session"] == marker["session"]


def test_marker_triggers_baud_of_project(ctx) -> None:
    """Hat das gemeldete Projekt eine andere Baudrate, wird sie (asynchron, aus dem
    Link-Thread angestoßen) übernommen — ohne Verklemmung."""
    ctx.manager.assign("COM3", "a")
    ctx.manager.update("q", baud=9600)  # ändert nichts, solange a zugeordnet ist
    assert ctx.conn.link.status().baud == 115200
    _inject(ctx, _marker(ID_Q))
    wait_until(lambda: ctx.conn.assigned == ctx.q)
    wait_until(lambda: ctx.conn.link.status().baud == 9600 and ctx.factory.port("COM3").baudrate == 9600)
    connected(ctx.manager, "COM3")
    _inject(ctx, b"\x1b[0;32m40 ] danach\r\n")
    wait_until(lambda: "danach" in _texts(ctx.store, ctx.q))


def test_marker_within_buffer_lands_completely_in_project(store: Store, factory: FakeFactory) -> None:
    """Marker innerhalb des RAM-Puffers: alles (auch die Sitzung connect) im Projekt."""
    m = make_manager(store, factory, buffer_seconds=60, buffer_lines=50)
    m.start()
    try:
        q = m.create("q", "COM3", project_id=ID_Q)["id"]
        conn = connected(m, "COM3")
        factory.port("COM3").inject(b"frueh\r\n" + _marker(ID_Q))
        wait_until(lambda: _marker_text(ID_Q) in _texts(store, q))
        assert conn.assigned == q and conn.assigned_by == "firmware"
        texts = _texts(store, q)
        assert "Session 1 started (connect)" in texts and "frueh" in texts
        assert [s["reason"] for s in reversed(store.list_sessions(q))] == ["connect", "boot_marker"]
        assert _lines(store, UNKNOWN_ID) == []
    finally:
        m.stop()


def test_marker_with_known_mac_registers_without_asking(ctx) -> None:
    """Board von a (per ``device`` zugeordnet) meldet q: q bekommt es ohne Rückfrage dazu,
    a behält es; die Sitzung des Markers beginnt gleich in q (keine Sitzung assign)."""
    m, store = ctx.manager, ctx.store
    store.upsert_device(MAC1, ctx.a)
    ctx.macs.macs["COM3"] = MAC1
    m.identify("COM3")
    assert ctx.conn.assigned == ctx.a
    _inject(ctx, b"\x1b[0;32m50 ] bei a\r\n")
    wait_until(lambda: "bei a" in _texts(store, ctx.a))
    session_a = m.get("a").status()["session"]
    ctx.events.clear()

    _inject(ctx, _marker(ID_Q))
    wait_until(lambda: _marker_text(ID_Q) in _texts(store, ctx.q))
    assert ctx.conn.assigned == ctx.q and ctx.conn.assigned_by == "firmware"
    dev = store.get_device(MAC1)
    assert [e["project_id"] for e in dev["projects"]] == [ctx.q, ctx.a]
    # a: system-Zeile und device_left; „bei a“ bleibt in a
    assert f"Board {MAC1} on COM3 now assigned to project q" in _texts(store, ctx.a)
    assert store.get_session(ctx.a, session_a)["end_reason"] == "device_left"
    assert "bei a" not in _texts(store, ctx.q)
    # q: nur die Sitzung des Markers, darin die Zuordnungszeile vor dem Marker
    assert [s["reason"] for s in store.list_sessions(ctx.q)] == ["boot_marker"]
    note = _line(store, ctx.q, f"Board {MAC1} on COM3 assigned (firmware)")
    assert note["id"] < _line(store, ctx.q, _marker_text(ID_Q))["id"]
    wait_until(lambda: any(pid == ctx.a and kind == "status" for pid, kind, _ in ctx.events))

    # erneutes identify: firmware bleibt (die Kombination gibt es schon)
    ctx.macs.calls.clear()
    conn = m.identify("COM3")["connection"]
    assert conn["project"]["id"] == ctx.q and conn["assigned_by"] == "firmware"

    # derselbe Marker noch einmal: keine weitere Zuordnungszeile
    n = _texts(store, ctx.q).count(f"Board {MAC1} on COM3 assigned (firmware)")
    _inject(ctx, _marker(ID_Q, ms=22, reason="ESP_RST_SW"))
    wait_until(lambda: _marker_text(ID_Q, "ESP_RST_SW") in _texts(store, ctx.q))
    assert _texts(store, ctx.q).count(f"Board {MAC1} on COM3 assigned (firmware)") == n


def test_marker_moves_from_selected_project(ctx) -> None:
    """Per Auswahl an a, Zeilen in a; der Marker meldet q: a behält seine Zeilen."""
    m, store = ctx.manager, ctx.store
    m.assign("COM3", "a")
    _inject(ctx, b"\x1b[0;32m50 ] bei a\r\n")
    wait_until(lambda: "bei a" in _texts(store, ctx.a))
    _inject(ctx, _marker(ID_Q))
    wait_until(lambda: _marker_text(ID_Q) in _texts(store, ctx.q))
    assert ctx.conn.assigned == ctx.q and ctx.conn.assigned_by == "firmware"
    assert "Board unknown on COM3 now assigned to project q" in _texts(store, ctx.a)
    assert "bei a" in _texts(store, ctx.a) and "bei a" not in _texts(store, ctx.q)
    assert _marker_text(ID_Q) not in _texts(store, ctx.a)


def test_identify_after_marker_registers_board(ctx) -> None:
    """Unbekanntes Board, per Marker an q: identify trägt es für q ein, firmware bleibt."""
    m, store = ctx.manager, ctx.store
    _inject(ctx, _marker(ID_Q))
    wait_until(lambda: ctx.conn.assigned == ctx.q)
    ctx.macs.macs["COM3"] = MAC1
    conn = m.identify("COM3")["connection"]
    assert conn["project"]["id"] == ctx.q and conn["assigned_by"] == "firmware"
    dev = store.get_device(MAC1)
    assert dev is not None and [e["project_id"] for e in dev["projects"]] == [ctx.q]


def test_marker_with_unknown_project_warns(ctx) -> None:
    m, store = ctx.manager, ctx.store
    m.assign("COM3", "a")
    _inject(ctx, _marker(ID_FREMD))
    warn = f"Board reports project {ID_FREMD}, which is not known here"
    wait_until(lambda: warn in _texts(store, ctx.a))
    assert _line(store, ctx.a, warn)["level"] == "warn"
    assert _line(store, ctx.a, warn)["id"] < _line(store, ctx.a, _marker_text(ID_FREMD))["id"]
    assert ctx.conn.assigned == ctx.a and ctx.conn.assigned_by == "select"
    assert all(x["source"] == "system" for x in _lines(store, ctx.q))  # nichts vom Board in q


def test_marker_without_project_changes_nothing(ctx) -> None:
    m, store = ctx.manager, ctx.store
    m.assign("COM3", "a")
    _inject(ctx, _marker(None) + _marker(UNKNOWN_ID, ms=5))  # auch die Null-UUID nicht
    wait_until(lambda: _marker_text(UNKNOWN_ID) in _texts(store, ctx.a))
    assert _marker_text(None) in _texts(store, ctx.a)
    assert ctx.conn.assigned == ctx.a and ctx.conn.assigned_by == "select"
    assert not any("firmware" in t or "not known here" in t for t in _texts(store, ctx.a))


def test_marker_assignment_is_kept_on_device_changes(ctx) -> None:
    """``firmware`` bleibt, auch wenn ein Eintrag des Boards entfernt wird."""
    m, store = ctx.manager, ctx.store
    store.upsert_device(MAC1, ctx.a)
    ctx.macs.macs["COM3"] = MAC1
    m.identify("COM3")
    _inject(ctx, _marker(ID_Q))
    wait_until(lambda: ctx.conn.assigned == ctx.q)
    m.delete_device(MAC1, "a")
    assert ctx.conn.assigned == ctx.q and ctx.conn.assigned_by == "firmware"


# ---------------------------------------------------------------- standby


@pytest.fixture
def api(store: Store, factory: FakeFactory, macs: FakeMacReader):
    m = make_manager(store, factory, macs)
    a = m.create("a", "COM3")["id"]
    c = m.create("c", "COM3")["id"]
    with LocalClient(create_app(m)) as client:
        connected(m, "COM3")
        yield SimpleNamespace(client=client, manager=m, a=a, c=c)


def test_single_project_without_assignment_is_connected(store: Store, factory: FakeFactory) -> None:
    """Trägt nur ein Projekt den Port ein, ist es auch ohne Zuordnung connected: send/reset gehen."""
    m = make_manager(store, factory)
    m.create("solo", "COM5")
    with LocalClient(create_app(m)) as client:
        conn = connected(m, "COM5")
        assert conn.assigned is None
        st = client.get("/api/projects/solo").json()
        assert st["state"] == "connected" and st["board"] == "unknown"
        resp = client.post("/api/send?project=solo", json={"text": "hi"})
        assert resp.status_code == 200 and resp.json()["sent_bytes"] == 4
        assert bytes(factory.port("COM5").written) == b"hi\r\n"
        assert client.post("/api/reset?project=solo").status_code == 200
        assert conn.assigned is None  # send/reset ordnen nichts zu


def test_standby_follows_number_of_projects_on_port(store: Store, factory: FakeFactory) -> None:
    """Kommt ein Projekt an den Port dazu oder geht es weg, wechselt der Zustand der anderen
    (mit status-Ereignis)."""
    m = make_manager(store, factory)
    a = m.create("a", "COM5")["id"]
    events: list[tuple[str, str]] = []
    m.add_listener(lambda pid, kind, payload: events.append((pid, payload.get("state", kind))))
    with LocalClient(create_app(m)) as client:
        connected(m, "COM5")

        def state(name: str) -> str:
            return client.get(f"/api/projects/{name}").json()["state"]

        def told(expected: str) -> bool:
            return (a, expected) in events

        assert state("a") == "connected"
        client.post("/api/projects", json={"name": "b", "port": "com5"})  # zweites Projekt am Port
        assert state("a") == "standby" and state("b") == "standby"
        assert told("standby")
        _assert_send(client, "a", 409)

        events.clear()
        client.patch("/api/projects/b", json={"port": "COM6"})  # b geht an einen anderen Port
        assert state("a") == "connected" and told("connected")
        _assert_send(client, "a", 200)

        events.clear()
        client.patch("/api/projects/b", json={"port": "COM5"})  # zurück
        assert state("a") == "standby" and told("standby")
        events.clear()
        client.patch("/api/projects/b", json={"port": None})  # Port entfernt
        assert state("a") == "connected" and told("connected")

        client.patch("/api/projects/b", json={"port": "COM5"})
        assert state("a") == "standby"
        events.clear()
        client.delete("/api/projects/b")  # gelöscht
        assert state("a") == "connected" and told("connected")
        _assert_send(client, "a", 200)


def _assert_send(client: TestClient, project: str, status: int) -> None:
    resp = client.post(f"/api/send?project={project}", json={"text": "x"})
    assert resp.status_code == status, resp.text
    if status == 409:
        assert resp.json()["error"]["code"] == "port_not_connected"


def test_standby_without_assignment(api) -> None:
    """Port offen, Board keinem Projekt zugeordnet, zwei Projekte am Port: beide standby,
    send/reset 409."""
    for name in ("a", "c"):
        st = api.client.get(f"/api/projects/{name}").json()
        assert st["state"] == "standby" and st["board"] == "unknown"
        for resp in (
            api.client.post(f"/api/send?project={name}", json={"text": "x"}),
            api.client.post(f"/api/reset?project={name}"),
        ):
            assert resp.status_code == 409, resp.text
            err = resp.json()["error"]
            assert err["code"] == "port_not_connected"
            assert "standby" in err["message"] and "not assigned to any project" in err["message"]
    # die Verbindung selbst ist connected; mark und lines gehen
    assert api.client.get("/api/connections").json()["connections"][0]["state"] == "connected"
    assert api.client.post("/api/mark?project=a", json={"text": "m"}).status_code == 200

    # zugeordnet: a connected (send geht), c standby
    api.manager.assign("COM3", "a")
    assert api.client.get("/api/projects/a").json()["state"] == "connected"
    assert api.client.get("/api/projects/c").json()["state"] == "standby"
    assert api.client.post("/api/send?project=a", json={"text": "x"}).status_code == 200


def test_standby_allows_release_and_acquire(api) -> None:
    api.manager.assign("COM3", "a")
    r = api.client.post("/api/port/release?project=c", json={"timeout_s": 30}).json()
    assert r["released"] is True and r["project"] == api.c  # Flashen übernimmt die Verbindung
    assert api.client.get("/api/projects/c").json()["state"] == "released"
    assert api.client.get("/api/projects/a").json()["state"] == "released"  # nur standby ist projektbezogen
    st = api.client.post("/api/port/acquire?project=c").json()
    assert st["state"] in ("connected", "connecting")
    wait_until(lambda: api.client.get("/api/projects/c").json()["state"] == "connected")
    assert api.client.get("/api/projects/a").json()["state"] == "standby"
