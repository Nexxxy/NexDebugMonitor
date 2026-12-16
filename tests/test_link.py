from __future__ import annotations

import threading

import pytest
import serial

from conftest import FakeFactory, wait_until
from dbgmon import link as link_mod
from dbgmon.identify import IdentifyError, IdentifyResult
from dbgmon.link import (
    CONNECTED,
    CONNECTING,
    FLASHING,
    IDENTIFYING,
    NO_PORT,
    RELEASED,
    Link,
    LinkError,
    open_serial,
    system_ports,
)


class Recorder:
    """LinkListener, der alles mitschreibt."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.events: list[tuple[str, str, bool]] = []
        self.opened: list[tuple[str, int]] = []
        self.new_session: list[bool] = []  # je Öffnen: beginnt es eine Sitzung?
        self.closed = 0
        self.vanished = 0
        self._lock = threading.Lock()

    def link_opened(self, port: str, baud: int, new_session: bool = True) -> None:
        self.opened.append((port, baud))
        self.new_session.append(new_session)

    def link_closed(self) -> None:
        self.closed += 1

    def link_data(self, data: bytes) -> None:
        with self._lock:
            self.data.extend(data)

    def link_idle(self) -> None:
        pass

    def link_event(self, text: str, level: str, status_changed: bool) -> None:
        self.events.append((text, level, status_changed))

    def link_port_vanished(self) -> None:
        self.vanished += 1

    def texts(self) -> list[str]:
        return [e[0] for e in self.events]


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


@pytest.fixture
def present() -> list[str]:
    """Port-Liste des Systems für die Präsenzprüfung (Tests ändern sie)."""
    return ["COM3", "COM5"]


@pytest.fixture
def make_link(rec: Recorder, factory: FakeFactory, present: list[str]):
    links: list[Link] = []

    def _make(port: str | None = "COM3", **kw) -> Link:
        kw.setdefault("serial_factory", factory)
        kw.setdefault("retry_interval", 0.05)
        kw.setdefault("port_lister", lambda: list(present))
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


# ---------------------------------------------------------------- Identifizieren


class FakeReader:
    """``MacReader``: hält, bis ``go`` gesetzt ist, und merkt sich den Zustand beim Lesen."""

    def __init__(self, link_ref: list[Link], factory: FakeFactory, fail: str | None = None) -> None:
        self.link_ref = link_ref
        self.factory = factory
        self.fail = fail
        self.go = threading.Event()
        self.running = threading.Event()
        self.calls: list[tuple[str, float, str, bool]] = []

    def __call__(self, port: str, timeout_s: float) -> IdentifyResult:
        st = self.link_ref[0].status()
        self.calls.append((port, timeout_s, st.state, self.factory.current.is_open))
        self.running.set()
        self.go.wait(5)
        if self.fail:
            raise IdentifyError(self.fail)
        return IdentifyResult(mac="24:0a:c4:12:34:56", chip="ESP32-D0WD-V3")


def test_identify_closes_reads_and_reopens(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    reader = FakeReader([link], factory)
    reader.go.set()
    result = link.identify(reader, 7.5).result(5)
    assert result == IdentifyResult(mac="24:0a:c4:12:34:56", chip="ESP32-D0WD-V3")
    # gelesen bei geschlossenem Port im Zustand identifying
    assert reader.calls == [("COM3", 7.5, IDENTIFYING, False)]
    assert link.status().state == CONNECTED and len(factory.opened) == 2 and factory.current.is_open
    assert rec.opened == [("COM3", 115200), ("COM3", 115200)]
    assert rec.new_session == [True, True]  # Wiederöffnen nach identify: Sitzung wie gewohnt
    states = [t for t in rec.texts() if t.startswith("State ")]
    expected = ["State identifying", "State connecting", "State connected"]
    assert [s.split(":")[0] for s in states[-3:]] == expected
    assert rec.vanished == 0


def test_identify_failure_reopens_port(make_link, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    reader = FakeReader([link], factory, fail="No ESP32 answered on COM3")
    reader.go.set()
    with pytest.raises(IdentifyError, match="No ESP32 answered"):
        link.identify(reader, 1).result(5)
    assert link.status().state == CONNECTED and factory.current.is_open


def test_send_and_reset_fail_while_identifying(make_link, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    reader = FakeReader([link], factory)
    fut = link.identify(reader, 1)
    assert reader.running.wait(2)
    for cmd in (lambda: link.send(b"x"), link.reset):
        with pytest.raises(LinkError) as ei:
            cmd().result(0.5)  # sofort, nicht erst nach dem Lesen
        assert ei.value.code == "port_not_connected"
    reader.go.set()
    fut.result(5)
    assert link.send(b"x").result(2) == 1  # danach wieder offen
    assert bytes(factory.current.written) == b"x"


def test_identify_refused_when_released_or_without_port(make_link, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    reader = FakeReader([link], factory)
    reader.go.set()
    link.release(60).result(2)
    with pytest.raises(LinkError) as ei:
        link.identify(reader, 1).result(2)
    assert ei.value.code == "port_released"
    assert link.status().state == RELEASED and reader.calls == []
    link.drop_port().result(2)
    with pytest.raises(LinkError) as ei:
        link.identify(reader, 1).result(2)
    assert ei.value.code == "no_port_configured"


# ---------------------------------------------------------------- Flashen


class FlakyFactory:
    """Serial-Fabrik, deren nächste ``fail_next`` Öffnungen mit „Access is denied“ scheitern."""

    def __init__(self, inner: FakeFactory) -> None:
        self.inner = inner
        self.fail_next = 0
        self.denied = 0

    def __call__(self, port: str, baud: int):
        if self.fail_next > 0:
            self.fail_next -= 1
            self.denied += 1
            raise serial.SerialException(
                f"could not open port '{port}': PermissionError(13, 'Access is denied.')"
            )
        return self.inner(port, baud)


def _flashing(make_link, rec: Recorder, **kw) -> Link:
    link = make_link(**kw)
    wait_until(lambda: link.status().state == CONNECTED)
    link.flash_begin("Flash started").result(2)
    return link


def test_flash_begin_closes_port_and_sets_flashing(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    ser = factory.current
    assert link.flash_begin("Flash started").result(2) is None
    assert not ser.is_open  # Port ist zu, sobald die Antwort da ist
    st = link.status()
    assert st.state == FLASHING and st.open_port is None and st.port == "COM3"
    assert st.lease_remaining_s is None and st.last_error is None
    # der Wechsel nach flashing meldet nur den Status, ohne eigene Zeile (leerer Text)
    assert rec.events[-2:] == [("Flash started", "info", False), ("", "info", True)]
    assert rec.closed == 1


def test_send_and_reset_fail_immediately_while_flashing(make_link, rec: Recorder) -> None:
    link = _flashing(make_link, rec)
    for cmd in (lambda: link.send(b"x"), link.reset):
        fut = cmd()
        assert fut.done()  # ohne Queue
        with pytest.raises(LinkError) as ei:
            fut.result(0)
        assert ei.value.code == "port_not_connected"
        assert ei.value.message == "Port COM3 is not connected (state: flashing)"


def test_commands_refused_while_flashing(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = _flashing(make_link, rec)
    reader = FakeReader([link], factory)
    reader.go.set()
    cmds = {
        "release": lambda: link.release(60),
        "release_port": lambda: link.release(60, "com3"),
        "acquire": link.acquire,
        "identify": lambda: link.identify(reader, 1),
        "configure": lambda: link.configure("COM5", 9600),
        "configure_baud": lambda: link.configure(baud=9600),
        "drop_port": link.drop_port,
        "drop_port_refuse": lambda: link.drop_port(refuse_released=True),
        "flash_begin": link.flash_begin,
    }
    for name, cmd in cmds.items():
        with pytest.raises(LinkError) as ei:
            cmd().result(2)
        assert ei.value.code == "port_flashing", name
        assert ei.value.message == "Port COM3 is being flashed"
    # Freigabe für einen anderen Port betrifft diesen Link nicht
    assert link.release(60, "COM4").result(2) is False
    st = link.status()
    assert st.state == FLASHING and st.port == "COM3" and st.baud == 115200
    assert reader.calls == [] and len(factory.opened) == 1


def test_no_open_and_no_presence_check_while_flashing(
    make_link, rec: Recorder, factory: FakeFactory, present: list[str], monkeypatch
) -> None:
    monkeypatch.setattr(link_mod, "PRESENCE_INTERVAL_S", 0.05)
    calls: list[int] = []

    def lister() -> list[str]:
        calls.append(0)
        return list(present)

    link = _flashing(make_link, rec, port_lister=lister)
    attempts, listed = factory.attempts, len(calls)
    present.remove("COM3")  # natives USB meldet sich beim Flashen neu an
    threading.Event().wait(0.3)  # retry_interval 0.05
    assert factory.attempts == attempts and len(calls) == listed
    assert rec.vanished == 0 and link.status().state == FLASHING


def test_flash_begin_from_connecting_stops_retrying(make_link, rec: Recorder, factory: FakeFactory) -> None:
    factory.fail = serial.SerialException("could not open port 'COM3'")
    link = make_link()
    wait_until(lambda: factory.attempts >= 2)
    link.flash_begin().result(2)
    st = link.status()
    assert st.state == FLASHING and st.last_error is None
    attempts = factory.attempts
    threading.Event().wait(0.3)
    assert factory.attempts == attempts


def test_flash_end_reopens_and_pulses_reset(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = _flashing(make_link, rec)
    st = link.flash_end(pulse_reset=True).result(3)
    assert st.state == CONNECTED and st.open_port == "COM3" and st.last_error is None
    assert len(factory.opened) == 2 and factory.current.is_open
    assert factory.current.signal_log == [("dtr", False), ("rts", True), ("rts", False)]
    # das erste Öffnen beginnt eine Sitzung, das Wiederöffnen nach dem Flash nicht
    assert rec.opened == [("COM3", 115200), ("COM3", 115200)]
    assert rec.new_session == [True, False]
    # nach und aus flashing still (leerer Text), danach das normale Öffnen
    assert rec.texts()[-4:] == [
        "", "", "State connected: COM3 opened at 115200 baud", "Reset after flashing (RTS 100 ms)",
    ]
    assert not any(t.startswith(("State flashing", "State connecting")) for t in rec.texts())
    # danach normales Verhalten
    assert link.send(b"x").result(2) == 1
    factory.current.inject(b"boot")
    wait_until(lambda: bytes(rec.data) == b"boot")


def test_flash_end_without_reset(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = _flashing(make_link, rec)
    assert link.flash_end(pulse_reset=False).result(3).state == CONNECTED
    assert factory.current.signal_log == []
    assert not any("Reset" in t for t in rec.texts())
    assert rec.new_session == [True, False]


def test_flash_end_retries_open_after_access_denied(
    make_link, rec: Recorder, factory: FakeFactory
) -> None:
    flaky = FlakyFactory(factory)
    link = _flashing(make_link, rec, serial_factory=flaky)
    flaky.fail_next = 2  # Windows: direkt nach esptool noch belegt
    st = link.flash_end(pulse_reset=True).result(3)
    assert st.state == CONNECTED and st.last_error is None
    assert flaky.denied == 2 and len(factory.opened) == 2
    assert rec.new_session == [True, False]  # auch nach kurzer Wiederholung keine Sitzung
    assert factory.current.signal_log == [("dtr", False), ("rts", True), ("rts", False)]
    assert not any("Cannot open port" in t for t in rec.texts())  # kurze Wiederholung ist still
    assert rec.vanished == 0


def test_flash_end_open_fails_then_normal_reconnect(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = _flashing(make_link, rec)
    factory.fail = PermissionError(13, "Access is denied")
    attempts = factory.attempts
    st = link.flash_end(pulse_reset=True, reopen_timeout_s=0.3).result(3)
    assert st.state == CONNECTING and "Access is denied" in st.last_error
    assert factory.attempts - attempts >= 2  # mehrfach versucht
    assert sum("Cannot open port" in t for t in rec.texts()) == 1
    # normales Wiederverbinden; der Puls entfällt
    factory.fail = None
    wait_until(lambda: link.status().state == CONNECTED)
    assert factory.current.signal_log == []
    assert link.status().last_error is None
    assert rec.new_session == [True, True]  # normales Wiederverbinden: Sitzung connect


def test_flash_end_outside_flashing_is_internal_error(make_link) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    with pytest.raises(LinkError) as ei:
        link.flash_end(pulse_reset=True).result(2)
    assert ei.value.code == "internal"
    assert link.status().state == CONNECTED


def test_flash_begin_refused_when_released_or_without_port(make_link) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    link.release(60).result(2)
    with pytest.raises(LinkError) as ei:
        link.flash_begin().result(2)
    assert ei.value.code == "port_released"
    assert link.status().state == RELEASED
    link.drop_port().result(2)
    with pytest.raises(LinkError) as ei:
        link.flash_begin().result(2)
    assert ei.value.code == "no_port_configured"
    assert link.status().state == NO_PORT


def test_stop_while_flashing(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = _flashing(make_link, rec)
    worker = link._thread
    assert worker is not None
    link.stop(timeout=2)
    assert not worker.is_alive()
    assert len(factory.opened) == 1 and not factory.current.is_open
    with pytest.raises(LinkError) as ei:
        link.flash_end(pulse_reset=True).result(1)
    assert ei.value.code == "internal"


# ---------------------------------------------------------------- Port-Präsenz


def test_port_vanished_once_per_disappearance(
    make_link, rec: Recorder, factory: FakeFactory, present: list[str]
) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    # Abstecken: Lesefehler, Port fehlt in der Liste, Öffnen scheitert mehrfach
    factory.fail = serial.SerialException("FileNotFoundError: COM3")
    present.remove("COM3")
    factory.current.unplug()
    wait_until(lambda: rec.vanished == 1)
    attempts = factory.attempts
    wait_until(lambda: factory.attempts >= attempts + 3)
    assert rec.vanished == 1  # nur einmal je Verschwinden
    # wieder eingesteckt: öffnet, Meldung wieder scharf
    present.append("COM3")
    factory.fail = None
    wait_until(lambda: link.status().state == CONNECTED)
    factory.fail = serial.SerialException("FileNotFoundError: COM3")
    present.remove("COM3")
    factory.current.unplug()
    wait_until(lambda: rec.vanished == 2)


def test_busy_port_is_not_vanished(make_link, rec: Recorder, factory: FakeFactory) -> None:
    factory.fail = PermissionError(13, "Zugriff verweigert")  # belegt, aber vorhanden
    make_link()
    wait_until(lambda: factory.attempts >= 3)
    assert rec.vanished == 0


def test_missing_at_start_reports_once(make_link, rec: Recorder, factory: FakeFactory) -> None:
    factory.fail = serial.SerialException("FileNotFoundError: COM7")
    make_link("COM7")
    wait_until(lambda: factory.attempts >= 3)
    assert rec.vanished == 1


def test_port_vanished_while_released(
    make_link, rec: Recorder, factory: FakeFactory, present: list[str], monkeypatch
) -> None:
    monkeypatch.setattr(link_mod, "PRESENCE_INTERVAL_S", 0.05)
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    link.release(60).result(2)
    threading.Event().wait(0.2)
    assert rec.vanished == 0
    present.remove("COM3")
    wait_until(lambda: rec.vanished == 1)
    threading.Event().wait(0.2)
    assert rec.vanished == 1 and link.status().state == RELEASED
    attempts = factory.attempts
    present.append("COM3")  # wieder da: scharf
    threading.Event().wait(0.2)
    present.remove("COM3")
    wait_until(lambda: rec.vanished == 2)
    assert factory.attempts == attempts  # die Prüfung öffnet nichts


def test_presence_check_while_released_is_rate_limited(
    make_link, factory: FakeFactory, present: list[str]
) -> None:
    calls: list[float] = []

    def lister() -> list[str]:
        calls.append(0)
        return list(present)

    link = make_link(port_lister=lister)
    wait_until(lambda: link.status().state == CONNECTED)
    link.release(60).result(2)
    threading.Event().wait(0.5)
    assert 1 <= len(calls) <= 2  # höchstens einmal je Sekunde (PRESENCE_INTERVAL_S)


def test_url_ports_never_vanish(make_link, rec: Recorder, factory: FakeFactory, present: list[str]) -> None:
    present.clear()
    factory.fail = serial.SerialException("kaputt")
    make_link("loop://")
    wait_until(lambda: factory.attempts >= 3)
    assert rec.vanished == 0


def test_baud_change_is_not_vanished(make_link, rec: Recorder, factory: FakeFactory) -> None:
    link = make_link()
    wait_until(lambda: link.status().state == CONNECTED)
    st = link.configure(baud=9600).result(2)
    assert st.state == CONNECTED and st.port == "COM3" and st.baud == 9600
    assert factory.current.baudrate == 9600 and rec.vanished == 0


def test_lister_error_is_no_disappearance(make_link, rec: Recorder, factory: FakeFactory) -> None:
    def broken() -> list[str]:
        raise OSError("SetupAPI kaputt")

    factory.fail = serial.SerialException("FileNotFoundError: COM3")
    make_link(port_lister=broken)
    wait_until(lambda: factory.attempts >= 3)
    assert rec.vanished == 0


def test_system_ports_lists_device_names() -> None:
    ports = system_ports()  # ohne Hardware evtl. leer; Typ zählt
    assert isinstance(ports, list) and all(isinstance(p, str) for p in ports)
