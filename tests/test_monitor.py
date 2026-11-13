from __future__ import annotations

import pytest

from conftest import FakeFactory, wait_until
from dbgmon.monitor import Monitor
from dbgmon.store import LineFilter, Store


@pytest.fixture
def monitor(store: Store, factory: FakeFactory):
    m = Monitor(store, port="COM3", baud=115200, serial_factory=factory, retry_interval=0.05)
    events: list[tuple[str, dict]] = []
    m.add_listener(lambda kind, payload: events.append((kind, payload)))
    m.events = events  # type: ignore[attr-defined]
    m.start()
    wait_until(lambda: m.status()["state"] == "connected")
    yield m
    m.stop()


def _texts(store: Store, source: str | None = None) -> list[str]:
    flt = LineFilter(sources=(source,) if source else None)
    return [x["text"] for x in store.query_lines(flt, last=1000)[0]]


def test_connect_starts_session(monitor: Monitor, store: Store) -> None:
    st = monitor.status()
    assert st["session"] == 1 and st["port"] == "COM3" and st["last_error"] is None
    sess = store.get_session(1)
    assert sess["reason"] == "connect" and sess["port"] == "COM3"
    system = _texts(store, "system")
    assert system[0].startswith("Daemon gestartet")
    assert "Sitzung 1 beginnt (connect)" in system
    assert any(t.startswith("Zustand connected") for t in system)


def test_device_lines_and_rom_reset(monitor: Monitor, store: Store, factory: FakeFactory) -> None:
    factory.current.inject(b"\x1b[0;34m53120 ] MQTT reconnect failed\r\nrst:0x1 (POWERON_RESET)\r\n")
    wait_until(lambda: monitor.status()["session"] == 2)
    wait_until(lambda: "rst:0x1 (POWERON_RESET)" in _texts(store, "device"))
    lines = store.query_lines(LineFilter(), last=1000)[0]
    warn = next(x for x in lines if x["level"] == "warn")
    assert warn["session"] == 1 and warn["device_ms"] == 53120
    rst = next(x for x in lines if x["text"].startswith("rst:"))
    sysline = next(x for x in lines if x["text"] == "Sitzung 2 beginnt (rom_reset)")
    assert rst["session"] == 2 and sysline["session"] == 2 and sysline["id"] < rst["id"]
    assert store.get_session(1)["counts"]["warn"] == 1


def test_boot_marker_reason_stored(monitor: Monitor, store: Store, factory: FakeFactory) -> None:
    factory.current.inject(b"\x1b[0;32m70000 ] laeuft\n\x1b[0;32m31 ] #NEXLOG BOOT reason=ESP_RST_PANIC\n")
    wait_until(lambda: monitor.status()["session"] == 2)
    sess = store.get_session(2)
    assert sess["reason"] == "boot_marker" and sess["boot_reason"] == "ESP_RST_PANIC"
    wait_until(lambda: "Sitzung 2 beginnt (boot_marker, reason=ESP_RST_PANIC)" in _texts(store, "system"))


def test_partial_line_via_idle_tick(monitor: Monitor, store: Store, factory: FakeFactory) -> None:
    factory.current.inject(b"prompt> ")
    wait_until(lambda: "prompt> " in _texts(store, "device"), timeout=2)
    line = store.query_lines(LineFilter(sources=("device",)))[0][-1]
    assert line["partial"] is True


def test_release_flushes_partial_and_logs(monitor: Monitor, store: Store, factory: FakeFactory) -> None:
    factory.current.inject(b"halb")
    wait_until(lambda: monitor.parser.pending)
    assert monitor.release(30) is True
    assert "halb" in _texts(store, "device")
    st = monitor.status()
    assert st["state"] == "released" and st["lease_remaining_s"] > 0
    assert any(k == "status" and p["state"] == "released" for k, p in monitor.events)


def test_send_and_mark(monitor: Monitor, store: Store, factory: FakeFactory) -> None:
    n, line = monitor.send("status")
    assert n == 8 and line["source"] == "host" and line["text"] == "status"
    assert bytes(factory.current.written) == b"status\r\n"
    mark = monitor.mark("Test X startet")
    assert mark["source"] == "host" and mark["session"] == 1
    assert ("line", mark) in monitor.events


def test_configure_persists(monitor: Monitor, store: Store, factory: FakeFactory) -> None:
    st = monitor.configure(baud=921600)
    assert st["baud"] == 921600 and st["state"] == "connected"
    assert store.get_config("baud") == "921600"
    assert st["session"] == 2  # Wiederöffnen beginnt eine neue Sitzung
