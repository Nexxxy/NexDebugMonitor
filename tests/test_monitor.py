"""Monitor eines Projekts im Verbund mit seiner Verbindung (Manager gestartet, Port zugeordnet)."""

from __future__ import annotations

import pytest

from conftest import FakeFactory, assign, wait_until
from dbgmon.errors import ProjectError
from dbgmon.monitor import Monitor
from dbgmon.projects import ProjectManager
from dbgmon.store import LineFilter, Store

PROJECT_KEYS = {
    "id", "name", "state", "state_since", "port", "port_pinned", "baud", "session", "last_id",
    "lease_remaining_s", "last_error", "created", "system", "devices", "board", "board_owner", "flash",
}


@pytest.fixture
def monitor(manager: ProjectManager):
    manager.start()
    manager.create("wetter", "COM3")
    m = manager.get("wetter")
    events: list[tuple[str, dict]] = []
    m.add_listener(lambda kind, payload: events.append((kind, payload)))
    m.events = events  # type: ignore[attr-defined]
    assign(manager, "COM3", m.project_id)
    wait_until(lambda: m.status()["session"] == 1)
    return m


def _texts(m: Monitor, source: str | None = None) -> list[str]:
    flt = LineFilter(project=m.project_id, sources=(source,) if source else None)
    return [x["text"] for x in m.store.query_lines(flt, last=1000)[0]]


def _parser(manager: ProjectManager):
    conn = manager.connection("COM3")
    assert conn is not None
    return conn.parser


def test_connect_starts_session(monitor: Monitor, store: Store) -> None:
    st = monitor.status()
    assert set(st) == PROJECT_KEYS
    assert st["id"] == monitor.project_id and st["name"] == "wetter" and st["created"]
    assert st["session"] == 1 and st["port"] == "COM3" and st["last_error"] is None
    assert st["system"] is False and st["devices"] == []
    assert st["board"] == "own" and st["board_owner"] is None
    sess = store.get_session(monitor.project_id, 1)
    assert sess["reason"] == "connect" and sess["port"] == "COM3"
    system = _texts(monitor, "system")
    assert system[0] == "Project created, port COM3 at 115200 baud"
    assert "Session 1 started (connect)" in system
    wait_until(lambda: any(t.startswith("State connected") for t in _texts(monitor, "system")))
    assert "Board unknown on COM3 assigned (select)" in system


def test_device_lines_and_rom_reset(monitor: Monitor, store: Store, factory: FakeFactory) -> None:
    factory.port("COM3").inject(b"\x1b[0;34m53120 ] MQTT reconnect failed\r\nrst:0x1 (POWERON_RESET)\r\n")
    wait_until(lambda: monitor.status()["session"] == 2)
    wait_until(lambda: "rst:0x1 (POWERON_RESET)" in _texts(monitor, "device"))
    lines = store.query_lines(LineFilter(project=monitor.project_id), last=1000)[0]
    warn = next(x for x in lines if x["level"] == "warn" and x["source"] == "device")
    assert warn["session"] == 1 and warn["device_ms"] == 53120
    rst = next(x for x in lines if x["text"].startswith("rst:"))
    sysline = next(x for x in lines if x["text"] == "Session 2 started (rom_reset)")
    assert rst["session"] == 2 and sysline["session"] == 2 and sysline["id"] < rst["id"]
    assert store.get_session(monitor.project_id, 1)["counts"]["warn"] == 1


def test_boot_marker_reason_stored(monitor: Monitor, store: Store, factory: FakeFactory) -> None:
    factory.port("COM3").inject(
        b"\x1b[0;32m70000 ] laeuft\n\x1b[0;32m31 ] #NEXLOG BOOT reason=ESP_RST_PANIC\n"
    )
    wait_until(lambda: monitor.status()["session"] == 2)
    sess = store.get_session(monitor.project_id, 2)
    assert sess["reason"] == "boot_marker" and sess["boot_reason"] == "ESP_RST_PANIC"
    wait_until(lambda: "Session 2 started (boot_marker, reason=ESP_RST_PANIC)" in _texts(monitor, "system"))


def test_garbage_before_boot_marker_is_split(monitor: Monitor, store: Store, factory: FakeFactory) -> None:
    """ROM-Müll ohne Zeilenende direkt vor dem Marker: zwei Zeilen, Sitzung ``boot_marker``."""
    factory.port("COM3").inject(
        b"x\xff\xfe\x00SH\xfe\x1b[0;32m21 ] #NEXLOG BOOT reason=ESP_RST_POWERON\r\n"
    )
    wait_until(lambda: monitor.status()["session"] == 2)
    sess = store.get_session(monitor.project_id, 2)
    assert sess["reason"] == "boot_marker" and sess["boot_reason"] == "ESP_RST_POWERON"
    flt = LineFilter(project=monitor.project_id, sources=("device",))
    wait_until(lambda: len(store.query_lines(flt, last=1000)[0]) == 2)
    garbage, marker = store.query_lines(flt, last=1000)[0]
    assert garbage["id"] < marker["id"]
    assert garbage["level"] == "raw" and garbage["session"] == 1
    assert garbage["raw"] == "x��\x00SH�"
    assert (marker["level"], marker["device_ms"], marker["session"]) == ("info", 21, 2)
    assert marker["raw"] == "\x1b[0;32m21 ] #NEXLOG BOOT reason=ESP_RST_POWERON"
    assert marker["text"] == "#NEXLOG BOOT reason=ESP_RST_POWERON"


def test_partial_line_via_idle_tick(monitor: Monitor, factory: FakeFactory) -> None:
    factory.port("COM3").inject(b"prompt> ")
    wait_until(lambda: "prompt> " in _texts(monitor, "device"), timeout=2)
    line = monitor.store.query_lines(LineFilter(project=monitor.project_id, sources=("device",)))[0][-1]
    assert line["partial"] is True


def test_release_flushes_partial_and_logs(
    monitor: Monitor, manager: ProjectManager, factory: FakeFactory
) -> None:
    factory.port("COM3").inject(b"halb")
    wait_until(lambda: _parser(manager).pending)
    result = manager.release("wetter", None, 30)
    assert result["released"] is True and result["project"] == monitor.project_id
    assert "halb" in _texts(monitor, "device")
    st = monitor.status()
    assert st["state"] == "released" and st["lease_remaining_s"] > 0
    wait_until(lambda: any(k == "status" and p["state"] == "released" for k, p in monitor.events))


def test_send_and_mark(monitor: Monitor, factory: FakeFactory) -> None:
    n, line = monitor.send("status")
    assert n == 8 and line["source"] == "host" and line["text"] == "status"
    assert bytes(factory.port("COM3").written) == b"status\r\n"
    mark = monitor.mark("Test X startet")
    assert mark["source"] == "host" and mark["session"] == 1
    assert ("line", mark) in monitor.events


def test_baud_change_reopens(monitor: Monitor, manager: ProjectManager, store: Store) -> None:
    st = manager.update("wetter", baud=921600)
    assert st["baud"] == 921600
    assert store.get_project(monitor.project_id)["baud"] == 921600
    conn = manager.connection("COM3")
    assert conn is not None and conn.link.status().baud == 921600
    wait_until(lambda: monitor.status()["session"] == 2)  # Wiederöffnen beginnt eine neue Sitzung
    assert store.get_session(monitor.project_id, 2)["reason"] == "connect"


def test_clear_while_connected_starts_session_1(
    monitor: Monitor, manager: ProjectManager, store: Store, factory: FakeFactory
) -> None:
    factory.port("COM3").inject(b"rst:0x1 (POWERON_RESET)\r\nhalb")
    wait_until(lambda: monitor.status()["session"] == 2 and _parser(manager).pending)
    monitor.events.clear()

    result = manager.clear("wetter")
    assert result["cleared"]["sessions"] == 2 and result["cleared"]["lines"] > 0
    assert not _parser(manager).pending  # angefangene Zeile verworfen
    assert monitor.status()["session"] == 1
    sess = store.get_session(monitor.project_id, 1)
    assert sess["reason"] == "clear" and sess["port"] == "COM3"
    assert _texts(monitor) == ["Session 1 started (clear)", "History cleared"]
    kinds = [k for k, _ in monitor.events]
    assert kinds[0] == "cleared"  # vor den Zeilen der neuen Sitzung
    assert "status" in kinds

    factory.port("COM3").inject(b"weiter\r\n")
    wait_until(lambda: "weiter" in _texts(monitor, "device"))
    assert _texts(monitor, "device") == ["weiter"]  # nichts von "halb"


def test_clear_while_released_waits_for_connect(
    monitor: Monitor, manager: ProjectManager, store: Store
) -> None:
    manager.release("wetter", None, 30)
    result = manager.clear("wetter")
    # zwei Sitzungen: connect und das Wiederöffnen nach dem Identifizieren vor der Freigabe
    assert result["cleared"]["sessions"] == 2 and result["cleared"]["lines"] > 0
    assert monitor.status()["session"] is None
    assert _texts(monitor) == []
    manager.acquire("wetter", None)
    wait_until(lambda: monitor.status()["session"] == 1)
    assert store.get_session(monitor.project_id, 1)["reason"] == "connect"


def test_closed_monitor_rejects_operations(monitor: Monitor) -> None:
    monitor.close()
    with pytest.raises(ProjectError) as exc:
        monitor.mark("x")
    assert exc.value.code == "not_found"
    with pytest.raises(ProjectError):
        monitor.send("x")
