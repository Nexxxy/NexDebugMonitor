from __future__ import annotations

import threading

import pytest
import serial

from conftest import FakeFactory, wait_until
from dbgmon.link import CONNECTED, CONNECTING, NO_PORT, RELEASED, Link, LinkError, open_serial


class Recorder:
    """LinkListener, der alles mitschreibt."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.events: list[tuple[str, str, bool]] = []
        self.opened: list[tuple[str, int]] = []
        self.closed = 0
        self._lock = threading.Lock()

    def link_opened(self, port: str, baud: int) -> None:
        self.opened.append((port, baud))

    def link_closed(self) -> None:
        self.closed += 1

    def link_data(self, data: bytes) -> None:
        with self._lock:
            self.data.extend(data)

    def link_idle(self) -> None:
        pass

    def link_event(self, text: str, level: str, status_changed: bool) -> None:
        self.events.append((text, level, status_changed))

    def texts(self) -> list[str]:
        return [e[0] for e in self.events]


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


@pytest.fixture
def make_link(rec: Recorder, factory: FakeFactory):
    links: list[Link] = []

    def _make(port: str | None = "COM3", **kw) -> Link:
        kw.setdefault("serial_factory", factory)
        kw.setdefault("retry_interval", 0.05)
        link = Link(rec, port, 115200, **kw)
        link.start()
        links.append(link)
        return link

    yield _make
    for link in links:
        link.stop()


# ---------------------------------------------------------------- loop:// (echtes pyserial)


def test_open_serial_loop_without_dtr_rts() -> None:
    ser = open_serial("loop://", 115200)
    try:
        assert ser.is_open
        assert ser.dtr is False and ser.rts is False
        assert ser.baudrate == 115200
        ser.write(b"ping\n")
        assert ser.read(5) == b"ping\n"
    finally:
        ser.close()


def test_open_serial_does_not_toggle_dtr_rts(monkeypatch) -> None:
    """Auf einem echten Port darf ``open()`` DTR/RTS nicht aktivieren."""
    seen: dict[str, object] = {}

    class SpySerial(serial.Serial):
        def open(self) -> None:  # kein echter Port
            seen.update(port=self.port, dtr=self._dtr_state, rts=self._rts_state, baud=self.baudrate)
            self.is_open = True

    monkeypatch.setattr(serial, "Serial", SpySerial)
    ser = open_serial("COM42", 921600)
    assert seen == {"port": "COM42", "dtr": False, "rts": False, "baud": 921600}
    ser.is_open = False


def test_link_over_loop_url(rec: Recorder) -> None:
    link = Link(rec, "loop://", 115200, retry_interval=0.05)
    link.start()
    try:
        wait_until(lambda: link.status().state == CONNECTED)
        assert link.send(b"hello\r\n").result(2) == 7
        wait_until(lambda: bytes(rec.data) == b"hello\r\n")
    finally:
        link.stop()


# ---------------------------------------------------------------- Zustände


def test_connects_and_reports_state(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    st = link.status()
    assert st.port == "COM3" and st.open_port == "COM3" and st.last_error is None
    assert rec.opened == [("COM3", 115200)]
    assert any("State connected" in t for t in rec.texts())
    factory.current.inject(b"abc")
    wait_until(lambda: bytes(rec.data) == b"abc")


def test_open_failure_retries_every_interval(make_link, rec: Recorder, factory: FakeFactory) -> None:
    factory.fail = serial.SerialException(
        "could not open port 'COM3': PermissionError(13, 'Zugriff verweigert')"
    )
    link = make_link()
    wait_until(lambda: factory.attempts >= 3)
    st = link.status()
    assert st.state == CONNECTING
    assert "Zugriff verweigert" in st.last_error
    # derselbe Fehler wird nur einmal protokolliert
    assert sum("Cannot open port" in t for t in rec.texts()) == 1
    factory.fail = None
    wait_until(lambda: link.status().state == CONNECTED)
    assert link.status().last_error is None


def test_unplug_goes_to_connecting_and_reconnects(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    first = factory.current
    factory.fail = serial.SerialException("FileNotFoundError: COM3")
    first.unplug()
    wait_until(lambda: link.status().state == CONNECTING)
    assert link.status().last_error
    assert rec.closed == 1
    assert not first.is_open
    factory.fail = None
    wait_until(lambda: link.status().state == CONNECTED)
    assert len(factory.opened) == 2


def test_no_port_configured(make_link) -> None:
    link = make_link(port=None)
    st = link.status()
    assert st.state == NO_PORT and st.last_error is None
    with pytest.raises(LinkError) as ei:
        link.acquire().result(2)
    assert ei.value.code == "no_port_configured"
    with pytest.raises(LinkError) as ei:
        link.release(5).result(2)
    assert ei.value.code == "no_port_configured"
    for cmd in (link.reset, lambda: link.send(b"x")):
        with pytest.raises(LinkError) as ei:
            cmd().result(2)
        assert ei.value.code == "port_not_connected"
    assert link.status().state == NO_PORT


def test_no_port_never_opens(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = make_link(port=None)
    threading.Event().wait(0.3)  # retry_interval 0.05
    assert factory.attempts == 0 and rec.opened == []
    assert link.status().state == NO_PORT and link.status().last_error is None
    assert not any("Cannot open port" in t for t in rec.texts())


def test_drop_port_goes_to_no_port(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    ser = factory.current
    st = link.drop_port(baud=9600).result(2)
    assert st.state == NO_PORT and st.port is None and st.baud == 9600 and st.last_error is None
    assert not ser.is_open
    assert rec.texts()[-2:] == ["Port COM3 removed", "State no_port: no port configured"]
    attempts = factory.attempts
    threading.Event().wait(0.3)
    assert factory.attempts == attempts
    # neue Konfiguration mit Port verbindet wieder
    link.configure("COM5").result(2)
    wait_until(lambda: link.status().state == CONNECTED)
    assert factory.current.port == "COM5"


def test_drop_port_from_connecting_clears_error(make_link, factory: FakeFactory) -> None:
    factory.fail = serial.SerialException("could not open port 'COM3'")
    link = make_link()
    wait_until(lambda: link.status().last_error is not None)
    st = link.drop_port(note="Port COM3 handed over to project x").result(2)
    assert st.state == NO_PORT and st.last_error is None


def test_drop_port_while_released(make_link, rec: Recorder) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    link.release(60).result(2)
    with pytest.raises(LinkError) as ei:
        link.drop_port(refuse_released=True).result(2)
    assert ei.value.code == "port_released"
    assert link.status().state == RELEASED and link.status().port == "COM3"
    # ohne refuse_released endet die Freigabe
    assert link.drop_port().result(2).state == NO_PORT


def test_configure_without_port_goes_to_no_port(make_link, rec: Recorder) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    link.configure(baud=9600).result(2)
    wait_until(lambda: link.status().state == CONNECTED)
    st = link.drop_port().result(2)
    assert st.state == NO_PORT
    n = len(rec.events)
    assert link.drop_port(baud=4800).result(2).baud == 4800  # schon ohne Port: keine Zeile
    assert len(rec.events) == n
    link.configure(baud=57600, note="Hinweis").result(2)
    st = link.status()
    assert st.state == NO_PORT and st.baud == 57600
    assert rec.texts()[-2:] == ["Hinweis", "Configuration: no port configured, 57600 baud"]


# ---------------------------------------------------------------- Freigabe / Lease


def test_release_closes_port_before_answer(make_link, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    ser = factory.current
    assert link.release(60).result(2) is True
    assert not ser.is_open  # Port ist zu, sobald die Antwort da ist
    st = link.status()
    assert st.state == RELEASED and st.open_port is None
    assert 59 <= st.lease_remaining_s <= 60
    attempts = factory.attempts
    threading.Event().wait(0.2)
    assert factory.attempts == attempts  # während der Freigabe kein Öffnen


def test_release_port_filter(make_link) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    assert link.release(60, "COM4").result(2) is False
    assert link.status().state == CONNECTED
    assert link.release(60, "com3").result(2) is True
    assert link.status().state == RELEASED


def test_release_again_extends_lease(make_link) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    link.release(10).result(2)
    link.release(300).result(2)
    assert link.status().lease_remaining_s > 250


def test_lease_expires(make_link, rec: Recorder) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    link.release(0.2).result(2)
    assert link.status().state == RELEASED
    wait_until(lambda: link.status().state == CONNECTED)
    assert any("release expired" in t for t in rec.texts())
    assert link.status().lease_remaining_s is None


def test_acquire(make_link, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    assert link.acquire().result(2).state == CONNECTED  # ohne Wirkung
    assert len(factory.opened) == 1
    link.release(60).result(2)
    st = link.acquire().result(2)
    assert st.state == CONNECTED
    assert len(factory.opened) == 2


def test_acquire_when_port_busy(make_link, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    link.release(60).result(2)
    factory.fail = PermissionError(13, "Zugriff verweigert")
    st = link.acquire().result(2)
    assert st.state == CONNECTING
    assert "Zugriff verweigert" in st.last_error


# ---------------------------------------------------------------- Senden, Reset, Konfiguration


def test_send(make_link, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    assert link.send(b"status\r\n").result(2) == 8
    assert bytes(factory.current.written) == b"status\r\n"


def test_send_requires_connection(make_link) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    link.release(60).result(2)
    with pytest.raises(LinkError) as ei:
        link.send(b"x").result(2)
    assert ei.value.code == "port_not_connected"
    with pytest.raises(LinkError):
        link.reset().result(2)


def test_reset_pulses_rts(make_link, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    link.reset().result(2)
    assert factory.current.signal_log == [("dtr", False), ("rts", True), ("rts", False)]


def test_configure_reopens(make_link, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    first = factory.current
    link.release(60).result(2)
    st = link.configure("COM5", 921600).result(2)
    assert st.state == CONNECTED and st.port == "COM5" and st.baud == 921600
    assert not first.is_open
    assert (factory.current.port, factory.current.baudrate) == ("COM5", 921600)


def test_stop_closes_port(rec: Recorder, factory: FakeFactory) -> None:
    link = Link(rec, "COM3", 115200, serial_factory=factory, retry_interval=0.05)
    link.start()
    wait_until(lambda: link.status().state == CONNECTED)
    link.stop()
    assert not factory.current.is_open
