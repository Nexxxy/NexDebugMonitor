"""REST: ``/api/connections*`` und ``/api/devices*`` (spec_rest_geraete) — mit Fake-Serial,
Fake-Port-Liste und Fake-MAC-Leser, ohne Hardware."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import FakeFactory, FakeMacReader, connected, make_manager, wait_until
from dbgmon.server import create_app
from dbgmon.store import UNKNOWN_ID, LineFilter, Store

MAC1 = "24:0a:c4:12:34:56"
MAC2 = "24:0a:c4:65:43:21"

CONNECTION_KEYS = {
    "port", "baud", "state", "state_since", "lease_remaining_s", "last_error", "identity", "mac",
    "chip", "project", "assigned_by", "needs_assignment", "projects",
}
DEVICE_KEYS = {"mac", "project", "label", "chip", "port", "first_seen", "last_seen"}


def _texts(store: Store, pid: str) -> list[str]:
    return [x["text"] for x in store.query_lines(LineFilter(project=pid), 10000)[0]]


def _error(resp, status: int, code: str) -> dict:
    assert resp.status_code == status, resp.text
    err = resp.json()["error"]
    assert err["code"] == code and err["message"]
    return err


@pytest.fixture
def api(store: Store, factory: FakeFactory, macs: FakeMacReader):
    """Projekte ``a`` und ``c`` an COM3, ``d`` an COM4 (9600 Baud); kurzer RAM-Puffer."""
    m = make_manager(store, factory, macs, buffer_seconds=0.3, buffer_lines=50)
    a = m.create("a", "COM3")["id"]
    c = m.create("c", "COM3")["id"]
    d = m.create("d", "COM4", 9600)["id"]
    events: list[tuple[str, str, dict]] = []
    m.add_listener(lambda pid, kind, payload: events.append((pid, kind, payload)))
    with TestClient(create_app(m)) as client:
        connected(m, "COM3")
        connected(m, "COM4")
        yield SimpleNamespace(
            client=client, manager=m, store=store, factory=factory, macs=macs, a=a, c=c, d=d,
            events=events,
        )


# ---------------------------------------------------------------- GET /api/connections


def test_connections_list(api) -> None:
    resp = api.client.get("/api/connections")
    assert resp.status_code == 200
    conns = resp.json()["connections"]
    assert [c["port"] for c in conns] == ["COM3", "COM4"]  # nach Port sortiert
    assert all(set(c) == CONNECTION_KEYS for c in conns)
    com3 = conns[0]
    assert com3["identity"] == "unknown" and com3["mac"] is None and com3["project"] is None
    assert [p["name"] for p in com3["projects"]] == ["a", "c"]
    assert conns[1]["baud"] == 9600
    assert api.client.get("/api/status").json()["connections"] == conns


# ---------------------------------------------------------------- identify


def test_identify(api) -> None:
    api.macs.macs["COM3"] = (MAC1, "ESP32-D0WD-V3")
    resp = api.client.post("/api/connections/identify", json={"port": "com3"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"identified", "message", "connection"}
    assert body["identified"] is True and MAC1 in body["message"]
    conn = body["connection"]
    assert conn["identity"] == "known" and conn["mac"] == MAC1 and conn["chip"] == "ESP32-D0WD-V3"
    assert conn["project"] is None  # unbekannte MAC: keine Zuordnung (Regel 2)

    api.store.upsert_device(MAC1, api.c)  # gehört c: Regel 1
    body = api.client.post("/api/connections/identify", json={"port": "COM3"}).json()
    assert body["connection"]["project"] == {"id": api.c, "name": "c"}
    assert body["connection"]["assigned_by"] == "device"
    assert api.macs.calls == ["COM3", "COM3"]  # Port der Verbindung, nicht die Schreibweise der Anfrage


def test_identify_failed(api) -> None:
    body = api.client.post("/api/connections/identify", json={"port": "COM3"}).json()
    assert body["identified"] is False and "No ESP chip" in body["message"]
    assert body["connection"]["identity"] == "failed" and body["connection"]["mac"] is None


def test_identify_errors(api) -> None:
    _error(api.client.post("/api/connections/identify", json={}), 400, "invalid_param")
    _error(api.client.post("/api/connections/identify"), 400, "invalid_param")  # ohne Body
    _error(api.client.post("/api/connections/identify", json={"port": " "}), 400, "invalid_param")
    _error(api.client.post("/api/connections/identify", json={"port": "COM9"}), 404, "not_found")
    api.manager.release(None, "COM3", 30)
    _error(api.client.post("/api/connections/identify", json={"port": "COM3"}), 409, "port_released")
    assert api.manager.connection("COM3").identity == "unknown"  # unverändert


# ---------------------------------------------------------------- assign


def test_assign_select_and_device(api) -> None:
    resp = api.client.post("/api/connections/assign", json={"port": "COM3", "project": "C"})
    assert resp.status_code == 200, resp.text
    conn = resp.json()
    assert set(conn) == CONNECTION_KEYS
    assert conn["project"] == {"id": api.c, "name": "c"} and conn["assigned_by"] == "select"

    # bekannte, unbekannte MAC: das Gerät wird beim Projekt eingetragen
    api.macs.macs["COM3"] = MAC1
    api.manager.identify("COM3")
    conn = api.client.post("/api/connections/assign", json={"port": "COM3", "project": api.a}).json()
    assert conn["project"]["id"] == api.a and conn["assigned_by"] == "device"
    assert api.store.get_device(MAC1)["project_id"] == api.a


def test_assign_device_owned_and_force(api) -> None:
    api.store.upsert_device(MAC1, api.a)
    api.macs.macs["COM3"] = MAC1
    api.manager.identify("COM3")
    resp = api.client.post("/api/connections/assign", json={"port": "COM3", "project": "c"})
    err = _error(resp, 409, "device_owned")
    assert err["held_by"] == {"id": api.a, "name": "a"} and err["mac"] == MAC1
    resp = api.client.post("/api/connections/assign", json={"port": "COM3", "project": "c", "force": True})
    assert resp.status_code == 200 and resp.json()["project"]["id"] == api.c
    assert api.store.get_device(MAC1)["project_id"] == api.c


def test_assign_errors(api) -> None:
    post = api.client.post
    _error(post("/api/connections/assign", json={"project": "a"}), 400, "invalid_param")
    _error(post("/api/connections/assign", json={"port": "COM3"}), 400, "invalid_param")
    _error(post("/api/connections/assign", json={"port": "COM3", "project": "Unknown"}), 400, "invalid_param")
    _error(post("/api/connections/assign", json={"port": "COM9", "project": "a"}), 404, "not_found")
    _error(post("/api/connections/assign", json={"port": "COM3", "project": "zzz"}), 404, "not_found")
    # freigegeben und andere Baudrate: Neu-Öffnen geht nicht
    api.manager.release(None, "COM4", 30)
    _error(post("/api/connections/assign", json={"port": "COM4", "project": "a"}), 409, "port_released")
    assert api.manager.connection("COM4").assigned is None


# ---------------------------------------------------------------- dismiss


def test_dismiss(api) -> None:
    conn = api.manager.connection("COM3")
    api.factory.port("COM3").inject(b"hallo\r\n")
    wait_until(conn.needs_assignment)
    assert api.client.get("/api/connections").json()["connections"][0]["needs_assignment"] is True
    resp = api.client.post("/api/connections/dismiss", json={"port": "COM3"})
    assert resp.status_code == 200 and resp.json()["needs_assignment"] is False
    assert set(resp.json()) == CONNECTION_KEYS
    _error(api.client.post("/api/connections/dismiss", json={}), 400, "invalid_param")
    _error(api.client.post("/api/connections/dismiss", json={"port": "COM9"}), 404, "not_found")


# ---------------------------------------------------------------- GET /api/devices


def test_devices_list_and_filter(api) -> None:
    assert api.client.get("/api/devices").json() == {"devices": []}
    api.store.upsert_device(MAC2, api.a, label="Küche")
    api.store.upsert_device(MAC1, api.c)
    api.store.upsert_device("aa:bb:cc:dd:ee:ff", api.a)
    api.macs.macs["COM3"] = MAC1
    api.manager.identify("COM3")

    devices = api.client.get("/api/devices").json()["devices"]
    assert all(set(d) == DEVICE_KEYS for d in devices)
    # nach Projekt (a vor c), dann nach mac
    assert [(d["project"]["name"], d["mac"]) for d in devices] == [
        ("a", MAC2), ("a", "aa:bb:cc:dd:ee:ff"), ("c", MAC1),
    ]
    assert devices[0]["label"] == "Küche" and devices[0]["port"] is None
    assert devices[2]["port"] == "COM3" and devices[2]["chip"] == "ESP32-D0WD-V3"
    assert devices[2]["project"] == {"id": api.c, "name": "c"}

    only_c = api.client.get("/api/devices", params={"project": "C"}).json()["devices"]
    assert [d["mac"] for d in only_c] == [MAC1]
    assert api.client.get("/api/devices", params={"project": api.d}).json() == {"devices": []}
    _error(api.client.get("/api/devices", params={"project": "zzz"}), 404, "not_found")


# ---------------------------------------------------------------- PUT /api/devices/{mac}


def test_put_device_create_and_change(api) -> None:
    resp = api.client.put("/api/devices/24-0A-C4-12-34-56", json={"project": "a", "label": "Küche"})
    assert resp.status_code == 201, resp.text
    dev = resp.json()
    assert set(dev) == DEVICE_KEYS
    assert dev["mac"] == MAC1 and dev["project"] == {"id": api.a, "name": "a"} and dev["label"] == "Küche"
    assert dev["port"] is None and dev["chip"] is None and dev["first_seen"] == dev["last_seen"]

    resp = api.client.put("/api/devices/240AC4123456", json={"project": api.a})  # label weggelassen
    assert resp.status_code == 200 and resp.json()["label"] == "Küche"
    resp = api.client.put(f"/api/devices/{MAC1}", json={"project": "a", "label": None})  # löscht
    assert resp.status_code == 200 and resp.json()["label"] is None
    resp = api.client.put(f"/api/devices/{MAC1}", json={"project": "a", "label": ""})
    assert resp.status_code == 200 and resp.json()["label"] == ""
    assert api.manager.get("a").status()["devices"] == [{"mac": MAC1, "label": "", "port": None}]


def test_put_device_errors(api) -> None:
    put = api.client.put
    for mac in ("24:0a:c4:12:34", "zz:0a:c4:12:34:56", "24:0a-c4:12:34:56", "x"):
        _error(put(f"/api/devices/{mac}", json={"project": "a"}), 400, "invalid_param")
    _error(put(f"/api/devices/{MAC1}", json={}), 400, "invalid_param")
    _error(put(f"/api/devices/{MAC1}"), 400, "invalid_param")
    _error(put(f"/api/devices/{MAC1}", json={"project": "a", "label": "x" * 41}), 400, "invalid_param")
    _error(put(f"/api/devices/{MAC1}", json={"project": "Unknown"}), 400, "invalid_param")
    _error(put(f"/api/devices/{MAC1}", json={"project": UNKNOWN_ID}), 400, "invalid_param")
    _error(put(f"/api/devices/{MAC1}", json={"project": "zzz"}), 404, "not_found")
    assert api.store.get_device(MAC1) is None
    assert put(f"/api/devices/{MAC1}", json={"project": "a", "label": "x" * 40}).status_code == 201


def test_put_device_owned_and_force(api) -> None:
    api.store.upsert_device(MAC1, api.a, label="alt")
    err = _error(api.client.put(f"/api/devices/{MAC1}", json={"project": "c"}), 409, "device_owned")
    assert err["held_by"] == {"id": api.a, "name": "a"} and err["mac"] == MAC1
    assert api.store.get_device(MAC1)["project_id"] == api.a
    resp = api.client.put(f"/api/devices/{MAC1}", json={"project": "c", "force": True})
    assert resp.status_code == 200 and resp.json()["project"]["id"] == api.c
    assert resp.json()["label"] == "alt"  # label weggelassen: unverändert


def test_put_moves_connected_device(api) -> None:
    """Steckt das Gerät an einer Verbindung, folgt die Zuordnung sofort (device_left beim alten)."""
    api.store.upsert_device(MAC1, api.a)
    api.macs.macs["COM3"] = MAC1
    api.manager.identify("COM3")
    conn = api.manager.connection("COM3")
    assert conn.assigned == api.a
    api.factory.port("COM3").inject(b"bei a\r\n")
    wait_until(lambda: "bei a" in _texts(api.store, api.a))
    session_a = api.manager.get("a").status()["session"]

    resp = api.client.put(f"/api/devices/{MAC1}", json={"project": "c", "force": True})
    assert resp.status_code == 200 and resp.json()["port"] == "COM3"
    assert conn.assigned == api.c and conn.assigned_by == "device"
    assert api.store.get_session(api.a, session_a)["end_reason"] == "device_left"
    assert f"Board {MAC1} on COM3 now assigned to project c" in _texts(api.store, api.a)
    assert f"Board {MAC1} on COM3 assigned (device)" in _texts(api.store, api.c)
    assert api.manager.get("a").status()["board"] == "other"
    assert api.manager.get("c").status()["board"] == "own"
    api.factory.port("COM3").inject(b"bei c\r\n")
    wait_until(lambda: "bei c" in _texts(api.store, api.c))
    assert "bei c" not in _texts(api.store, api.a)


def test_put_assigns_unknown_board_and_moves_lines(api) -> None:
    """Bekannte MAC ohne Gerät, Zeilen in Unknown: PUT ordnet zu, die Strecke wandert."""
    api.macs.macs["COM3"] = MAC1
    api.manager.identify("COM3")
    api.factory.port("COM3").inject(b"verwaist\r\n")
    wait_until(lambda: "verwaist" in _texts(api.store, UNKNOWN_ID))
    api.events.clear()

    resp = api.client.put(f"/api/devices/{MAC1}", json={"project": "a"})
    assert resp.status_code == 201
    conn = api.manager.connection("COM3")
    assert conn.assigned == api.a and conn.assigned_by == "device"
    assert "verwaist" in _texts(api.store, api.a) and "verwaist" not in _texts(api.store, UNKNOWN_ID)
    assert any(pid == UNKNOWN_ID and kind == "lines_moved" for pid, kind, _ in api.events)
    assert any(pid == api.a and kind == "status" for pid, kind, _ in api.events)


# ---------------------------------------------------------------- DELETE /api/devices/{mac}


def test_delete_device_unassigns_connection(api) -> None:
    api.store.upsert_device(MAC1, api.a)
    api.macs.macs["COM3"] = MAC1
    api.manager.identify("COM3")
    conn = api.manager.connection("COM3")
    api.factory.port("COM3").inject(b"zeile\r\n")
    wait_until(lambda: "zeile" in _texts(api.store, api.a))
    session_a = api.manager.get("a").status()["session"]

    resp = api.client.delete("/api/devices/240ac4123456")
    assert resp.status_code == 200 and resp.json() == {"deleted": True}
    assert api.store.get_device(MAC1) is None
    assert conn.assigned is None and conn.identity == "known"
    assert api.store.get_session(api.a, session_a)["end_reason"] == "device_left"
    assert f"Board {MAC1} on COM3 no longer assigned" in _texts(api.store, api.a)
    st = api.client.get("/api/connections").json()["connections"][0]
    assert st["project"] is None and st["needs_assignment"] is True  # Gerätezeilen gesehen
    api.factory.port("COM3").inject(b"danach\r\n")
    wait_until(lambda: "danach" in _texts(api.store, UNKNOWN_ID))


def test_delete_device_errors(api) -> None:
    _error(api.client.delete(f"/api/devices/{MAC1}"), 404, "not_found")
    _error(api.client.delete("/api/devices/nope"), 400, "invalid_param")
