"""Verbindungen je Port (spec_rest_geraete): Routing, RAM-Puffer, Identität, Zuordnung,
Baudrate-Regel, Abstecken, ``device_owned`` — mit Fake-Serial, Fake-Port-Liste und Fake-MAC-Leser."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import FakeFactory, FakeMacReader, assign, connected, make_manager, wait_until
from dbgmon import server as server_mod
from dbgmon.errors import ProjectError
from dbgmon.projects import ProjectManager
from dbgmon.server import create_app
from dbgmon.store import UNKNOWN_ID, LineFilter, Store

MAC1 = "24:0a:c4:12:34:56"
MAC2 = "24:0a:c4:65:43:21"


def _lines(store: Store, pid: str) -> list[dict]:
    return store.query_lines(LineFilter(project=pid), 10000)[0]


def _texts(store: Store, pid: str) -> list[str]:
    return [x["text"] for x in _lines(store, pid)]


@pytest.fixture
def quick(store: Store, factory: FakeFactory, macs: FakeMacReader):
    """Gestarteter Manager mit kurzem RAM-Puffer (0,3 s bzw. 50 Zeilen)."""
    m = make_manager(store, factory, macs, buffer_seconds=0.3, buffer_lines=50)
    m.start()
    events: list[tuple[str, str, dict]] = []
    m.add_listener(lambda pid, kind, payload: events.append((pid, kind, payload)))
    yield SimpleNamespace(manager=m, store=store, factory=factory, macs=macs, events=events)
    m.stop()


def _unknown_has(ctx, text: str) -> None:
    wait_until(lambda: text in _texts(ctx.store, UNKNOWN_ID))


# ---------------------------------------------------------------- Routing, Puffer


def test_two_projects_one_connection_routing(quick) -> None:
    m, store = quick.manager, quick.store
    a = m.create("a", "COM3")["id"]
    c = m.create("c", "com3")["id"]
    connected(m, "COM3")
    assert len(m.connections()) == 1 and len(quick.factory.opened) == 1
    quick.factory.port("COM3").inject(b"vorher\r\n")
    _unknown_has(quick, "vorher")  # nicht zugeordnet: nach dem Puffer in Unknown
    assert "vorher" not in _texts(store, a) + _texts(store, c)

    m.assign("COM3", "a")
    assert "vorher" in _texts(store, a) and "vorher" not in _texts(store, UNKNOWN_ID)
    quick.factory.port("COM3").inject(b"nachher\r\n")
    wait_until(lambda: "nachher" in _texts(store, a))
    assert "nachher" not in _texts(store, c) + _texts(store, UNKNOWN_ID)
    assert m.get("c").status()["board"] == "other" and m.get("a").status()["board"] == "own"


def test_buffer_assignment_in_time_lands_in_project(manager: ProjectManager, store: Store,
                                                    factory: FakeFactory) -> None:
    """Zuordnung innerhalb von 5 s: alles (auch ``connect``) im Projekt, nichts in Unknown."""
    manager.start()
    a = manager.create("a", "COM3")["id"]
    connected(manager, "COM3")
    factory.port("COM3").inject(b"frueh\r\n")
    wait_until(lambda: manager.connection("COM3").info()["saw_device_lines"])
    assert _lines(store, UNKNOWN_ID) == [] and "frueh" not in _texts(store, a)
    manager.assign("COM3", "a")
    texts = _texts(store, a)
    assert "Session 1 started (connect)" in texts and "frueh" in texts
    assert texts[-1] == "Board unknown on COM3 assigned (select)"
    assert store.get_session(a, 1)["reason"] == "connect"
    assert _lines(store, UNKNOWN_ID) == []


def test_buffer_expires_then_lines_move(quick) -> None:
    m, store = quick.manager, quick.store
    a = m.create("a", "COM3")["id"]
    connected(m, "COM3")
    quick.factory.port("COM3").inject(b"eins\r\nzwei\r\n")
    _unknown_has(quick, "zwei")
    old = _lines(store, UNKNOWN_ID)
    assert old[0]["text"] == "Session 1 started (connect)"
    assert store.get_session(UNKNOWN_ID, 1)["port"] == "COM3"
    assert m.connection("COM3").status()["needs_assignment"] is True
    quick.events.clear()

    m.assign("COM3", a)
    assert _lines(store, UNKNOWN_ID) == [] and store.list_sessions(UNKNOWN_ID) == []
    new = _lines(store, a)
    moved = new[1 : 1 + len(old)]  # vor ihnen nur „Project created“
    assert [x["text"] for x in moved] == [x["text"] for x in old]  # unverändert
    assert [x["ts"] for x in moved] == [x["ts"] for x in old]  # gleiche Zeit
    assert all(n["id"] > o["id"] for n, o in zip(moved, old, strict=True))  # neue ids
    sess = store.get_session(a, moved[0]["session"])
    assert sess["reason"] == "assign" and sess["port"] == "COM3"
    texts = [x["text"] for x in new]
    assert f"Session {sess['session']} started (assign, {len(old)} lines moved from Unknown)" in texts
    assert texts[-1] == "Board unknown on COM3 assigned (select)"
    [ev] = [e for e in quick.events if e[1] == "lines_moved"]
    assert ev[0] == UNKNOWN_ID and ev[2] == {
        "port": "COM3", "to": {"id": a, "name": "a"}, "first_id": old[0]["id"], "last_id": old[-1]["id"],
        "count": len(old),
    }
    # danach geht alles direkt ins Projekt
    quick.factory.port("COM3").inject(b"drei\r\n")
    wait_until(lambda: "drei" in _texts(store, a))
    assert next(x for x in _lines(store, a) if x["text"] == "drei")["session"] == sess["session"]


def test_buffer_flushes_after_line_limit(store: Store, factory: FakeFactory) -> None:
    m = make_manager(store, factory, buffer_seconds=60, buffer_lines=5)
    m.start()
    try:
        m.create("a", "COM3")
        connected(m, "COM3")
        factory.port("COM3").inject(b"".join(f"z{i}\r\n".encode() for i in range(6)))
        wait_until(lambda: "z5" in _texts(store, UNKNOWN_ID))  # ohne 60 s zu warten
    finally:
        m.stop()


def test_two_unknown_connections_keep_sessions_apart(quick) -> None:
    m, store = quick.manager, quick.store
    a = m.create("a", "COM3")["id"]
    m.create("b", "COM4")
    connected(m, "COM3")
    connected(m, "COM4")
    quick.factory.port("COM3").inject(b"von drei\r\n")
    quick.factory.port("COM4").inject(b"von vier\r\n")
    _unknown_has(quick, "von drei")
    _unknown_has(quick, "von vier")
    lines = _lines(store, UNKNOWN_ID)
    s3 = next(x for x in lines if x["text"] == "von drei")["session"]
    s4 = next(x for x in lines if x["text"] == "von vier")["session"]
    assert s3 != s4
    assert store.get_session(UNKNOWN_ID, s3)["port"] == "COM3"
    assert store.get_session(UNKNOWN_ID, s4)["port"] == "COM4"
    quick.factory.port("COM3").inject(b"noch drei\r\n")
    wait_until(lambda: "noch drei" in _texts(store, UNKNOWN_ID))
    assert next(x for x in _lines(store, UNKNOWN_ID) if x["text"] == "noch drei")["session"] == s3

    m.assign("COM3", a)  # nur die Strecke von COM3 wandert
    assert "von vier" in _texts(store, UNKNOWN_ID) and "von drei" not in _texts(store, UNKNOWN_ID)
    assert {"von drei", "noch drei"} <= set(_texts(store, a))


# ---------------------------------------------------------------- Identität, Geräte


def test_known_mac_assigns_automatically(quick) -> None:
    m, store = quick.manager, quick.store
    a = m.create("a", "COM3")["id"]
    m.create("c", "COM3")
    store.upsert_device(MAC1, a)
    connected(m, "COM3")
    quick.macs.macs["COM3"] = MAC1.upper()
    result = m.identify("COM3")
    assert result["identified"] is True and MAC1 in result["message"]
    conn = result["connection"]
    assert conn["identity"] == "known" and conn["mac"] == MAC1 and conn["chip"] == "ESP32-D0WD-V3"
    assert conn["project"] == {"id": a, "name": "a"} and conn["assigned_by"] == "device"
    assert store.get_device(MAC1)["chip"] == "ESP32-D0WD-V3"
    assert f"Board {MAC1} on COM3 assigned (device)" in _texts(store, a)
    st = m.get("a").status()
    assert st["board"] == "own" and st["devices"] == [{"mac": MAC1, "label": None, "port": "COM3"}]


def test_unknown_mac_no_assignment_until_assign(quick) -> None:
    m, store = quick.manager, quick.store
    b = m.create("b", "COM4")["id"]
    connected(m, "COM4")
    quick.macs.macs["COM4"] = MAC2
    result = m.identify("COM4")
    assert result["identified"] is True and result["connection"]["project"] is None
    assert store.get_device(MAC2) is None
    conn = m.assign("COM4", "b")
    assert conn["project"] == {"id": b, "name": "b"} and conn["assigned_by"] == "device"
    assert store.get_device(MAC2)["project_id"] == b


def test_identify_failure_sets_failed(quick) -> None:
    m = quick.manager
    m.create("a", "COM3")
    connected(m, "COM3")
    result = m.identify("COM3")  # kein Eintrag im Fake: IdentifyError
    assert result["identified"] is False and "No ESP chip" in result["message"]
    assert result["connection"]["identity"] == "failed" and result["connection"]["mac"] is None
    wait_until(lambda: m.connection("COM3").link.status().state == "connected")  # wieder offen


def test_device_owned_and_force(quick) -> None:
    m, store = quick.manager, quick.store
    a = m.create("a", "COM3")["id"]
    c = m.create("c", "COM3")["id"]
    store.upsert_device(MAC1, a)
    connected(m, "COM3")
    quick.macs.macs["COM3"] = MAC1
    m.identify("COM3")
    session_a = m.get("a").status()["session"]

    with pytest.raises(ProjectError) as exc:
        m.assign("COM3", "c")
    assert exc.value.code == "device_owned"
    ref_a = {"id": a, "name": "a"}
    assert exc.value.details == {"held_by": ref_a, "projects": [ref_a], "mac": MAC1}
    assert exc.value.message == f"Board {MAC1} is registered for project a — not for c"
    assert m.connection("COM3").assigned == a

    # force trägt das Board zusätzlich für c ein — a behält es
    conn = m.assign("COM3", "c", force=True)
    assert conn["project"] == {"id": c, "name": "c"} and conn["assigned_by"] == "device"
    dev = store.get_device(MAC1)
    assert dev["project_id"] == c and [e["project_id"] for e in dev["projects"]] == [c, a]
    assert f"Board {MAC1} on COM3 now assigned to project c" in _texts(store, a)
    assert store.get_session(a, session_a)["end_reason"] == "device_left"
    assert f"Board {MAC1} on COM3 assigned (device)" in _texts(store, c)
    st_a = m.get("a").status()
    assert st_a["board"] == "other" and st_a["state"] == "standby"
    assert st_a["devices"] == [{"mac": MAC1, "label": None, "port": "COM3"}]  # weiter eingetragen

    # zurück nach a: kein device_owned mehr (beide Kombinationen sind bekannt)
    conn = m.assign("COM3", "a")
    assert conn["project"] == ref_a and store.get_device(MAC1)["project_id"] == a


def test_assign_to_unknown_is_invalid(quick) -> None:
    quick.manager.create("a", "COM3")
    connected(quick.manager, "COM3")
    with pytest.raises(ProjectError) as exc:
        quick.manager.assign("COM3", UNKNOWN_ID)
    assert exc.value.code == "invalid_param"


# ---------------------------------------------------------------- Abstecken, dismiss


def test_port_vanished_resets_identity_and_assignment(quick) -> None:
    m, store, factory = quick.manager, quick.store, quick.factory
    a = m.create("a", "COM3")["id"]
    connected(m, "COM3")
    quick.macs.macs["COM3"] = MAC1
    m.identify("COM3")
    m.assign("COM3", "a")
    factory.absent.add("COM3")
    factory.port("COM3").unplug()
    conn = m.connection("COM3")
    wait_until(lambda: conn.assigned is None)
    st = conn.status()
    assert st["identity"] == "unknown" and st["mac"] is None and st["project"] is None
    assert f"Board {MAC1} on COM3 unplugged — no longer assigned" in _texts(store, a)
    # wieder eingesteckt: das Gerät gehört a, Autodetect ordnet es wieder zu
    factory.absent.clear()
    connected(m, "COM3")
    assert m.identify("COM3")["connection"]["project"] == {"id": a, "name": "a"}


def test_dismiss_until_port_vanishes(quick) -> None:
    m, factory = quick.manager, quick.factory
    m.create("a", "COM3")
    conn = connected(m, "COM3")
    assert conn.needs_assignment() is False  # noch keine Gerätezeilen
    factory.port("COM3").inject(b"hallo\r\n")
    wait_until(conn.needs_assignment)
    assert m.dismiss("COM3")["needs_assignment"] is False
    factory.port("COM3").inject(b"weiter\r\n")
    _unknown_has(quick, "weiter")
    assert conn.needs_assignment() is False
    factory.absent.add("COM3")
    factory.port("COM3").unplug()
    wait_until(lambda: not conn.info()["saw_device_lines"] and not conn.info()["dismissed"])
    factory.absent.clear()
    connected(m, "COM3")
    factory.port("COM3").inject(b"neu\r\n")
    wait_until(conn.needs_assignment)  # nach dem Verschwinden wieder das Popup


# ---------------------------------------------------------------- Baudrate-Regel


def test_baud_rule(quick) -> None:
    m, factory = quick.manager, quick.factory
    m.create("a", "COM3", 9600)
    m.create("c", "COM3", 57600)  # zuletzt eingetragen
    conn = connected(m, "COM3")
    assert conn.link.status().baud == 57600
    m.assign("COM3", "a")  # zugeordnet: Baudrate des Projekts
    assert conn.link.status().baud == 9600
    wait_until(lambda: factory.port("COM3").baudrate == 9600)
    m.update("c", baud=19200)  # ändert nichts, solange a zugeordnet ist
    assert conn.link.status().baud == 9600
    m.delete("a")  # nicht mehr zugeordnet: das Projekt mit der letzten Änderung
    assert conn.link.status().baud == 19200


def test_baud_rule_after_restart_uses_oldest(store: Store, factory: FakeFactory) -> None:
    first = make_manager(store, factory)
    first.create("a", "COM3", 9600)
    first.create("c", "COM3", 57600)
    second = make_manager(store, factory)  # „Daemon-Neustart“: nur die DB zählt
    second.start()
    try:
        assert connected(second, "COM3").link.status().baud == 9600
    finally:
        second.stop()


# ---------------------------------------------------------------- Projekte und Verbindungen


def test_delete_assigned_project_releases_connection(quick) -> None:
    m, store = quick.manager, quick.store
    m.create("a", "COM3")
    c = m.create("c", "COM3")["id"]
    assign(m, "COM3", "a")
    m.delete("a")
    conn = m.connection("COM3")
    assert conn is not None and conn.assigned is None and conn.link.status().state == "connected"
    assert m.get("c").status()["board"] == "unknown"
    assert store.get_session(UNKNOWN_ID, 1)["reason"] == "assign"  # neue Strecke in Unknown
    quick.factory.port("COM3").inject(b"danach\r\n")
    wait_until(lambda: "danach" in _texts(store, UNKNOWN_ID))
    assert "danach" not in _texts(store, c)


def test_delete_project_removes_its_devices(quick) -> None:
    m, store = quick.manager, quick.store
    a = m.create("a", "COM3")["id"]
    store.upsert_device(MAC1, a)
    m.delete("a")
    assert store.get_device(MAC1) is None


# ---------------------------------------------------------------- REST: device_owned, ports


@pytest.fixture
def api(store: Store, factory: FakeFactory, macs: FakeMacReader):
    m = make_manager(store, factory, macs)
    a = m.create("a", "COM3")["id"]
    c = m.create("c", "COM3")["id"]
    with TestClient(create_app(m)) as client:
        assign(m, "COM3", "a")
        yield SimpleNamespace(client=client, manager=m, a=a, c=c, macs=macs, store=store)


def test_send_reset_on_other_projects_board(api) -> None:
    for resp in (
        api.client.post("/api/send?project=c", json={"text": "x"}),
        api.client.post("/api/reset?project=c"),
    ):
        assert resp.status_code == 409, resp.text
        err = resp.json()["error"]
        assert err["code"] == "port_not_connected" and "standby" in err["message"]
        assert "assigned to project a" in err["message"]
    assert api.client.get("/api/projects/c").json()["state"] == "standby"
    assert api.client.post("/api/send?project=a", json={"text": "x"}).status_code == 200
    assert api.client.post("/api/mark?project=c", json={"text": "m"}).status_code == 200  # ohne Board


def test_ports_and_status_show_mac(api, monkeypatch) -> None:
    api.store.upsert_device(MAC1, api.a)
    api.macs.macs["COM3"] = MAC1
    api.manager.identify("COM3")
    fake = [SimpleNamespace(device="COM3", description="CP210x", hwid="USB")]
    monkeypatch.setattr(server_mod.list_ports, "comports", lambda: fake)
    [port] = api.client.get("/api/ports").json()["ports"]
    assert port["mac"] == MAC1 and port["used_by"] == "a"
    wait_until(lambda: api.client.get("/api/ports").json()["ports"][0]["in_use"])
    [conn] = api.client.get("/api/status").json()["connections"]
    assert conn["mac"] == MAC1 and conn["identity"] == "known"
    assert [p["name"] for p in conn["projects"]] == ["a", "c"]
    r = api.client.post("/api/port/release?project=a", json={"timeout_s": 30}).json()
    assert r["released"] is True and r["mac"] == MAC1 and r["port"] == "COM3"


def test_unknown_project_cannot_be_patched_or_deleted(api) -> None:
    for resp in (
        api.client.patch(f"/api/projects/{UNKNOWN_ID}", json={"baud": 9600}),
        api.client.delete("/api/projects/Unknown"),
    ):
        assert resp.status_code == 409 and resp.json()["error"]["code"] == "system_project"
    st = api.client.get("/api/projects/Unknown").json()
    assert st["system"] is True and st["port"] is None and st["devices"] == []
