"""Gemeinsame Test-Hilfen: Fake-Serial ohne Hardware, Warten auf Bedingungen."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import pytest
import serial

from dbgmon.projects import ProjectManager
from dbgmon.store import Store


def wait_until(cond: Callable[[], bool], timeout: float = 3.0, interval: float = 0.01) -> None:
    """Wartet, bis ``cond()`` wahr ist (für Threads im Hintergrund)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        time.sleep(interval)
    raise AssertionError("Bedingung nicht rechtzeitig erfüllt")


class FakeSerial:
    """Serial-Ersatz: Testcode schiebt Board-Daten mit ``inject`` hinein."""

    def __init__(self, port: str, baud: int):
        self.port = port
        self.baudrate = baud
        self.is_open = True
        self.written = bytearray()
        self.signal_log: list[tuple[str, bool]] = []
        self._dtr = False
        self._rts = False
        self._buf = bytearray()
        self._cond = threading.Condition()
        self._broken: Exception | None = None

    @property
    def dtr(self) -> bool:
        return self._dtr

    @dtr.setter
    def dtr(self, value: bool) -> None:
        self._dtr = value
        self.signal_log.append(("dtr", value))

    @property
    def rts(self) -> bool:
        return self._rts

    @rts.setter
    def rts(self, value: bool) -> None:
        self._rts = value
        self.signal_log.append(("rts", value))

    @property
    def in_waiting(self) -> int:
        if self._broken:
            raise self._broken
        return len(self._buf)

    def inject(self, data: bytes) -> None:
        with self._cond:
            self._buf.extend(data)
            self._cond.notify_all()

    def unplug(self, message: str = "Das Gerät erkennt den Befehl nicht.") -> None:
        with self._cond:
            self._broken = serial.SerialException(message)
            self._cond.notify_all()

    def read(self, size: int = 1) -> bytes:
        with self._cond:
            if not self._buf and self._broken is None and self.is_open:
                self._cond.wait(0.02)
            if self._broken is not None:
                raise self._broken
            data = bytes(self._buf[:size])
            del self._buf[:size]
            return data

    def write(self, data: bytes) -> int:
        if not self.is_open:
            raise serial.SerialException("Port ist geschlossen")
        self.written.extend(data)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        with self._cond:
            self.is_open = False
            self._cond.notify_all()


class FakeFactory:
    """Serial-Fabrik für Link/Monitor; ``fail`` lässt das Öffnen scheitern."""

    def __init__(self) -> None:
        self.fail: Exception | None = None
        self.opened: list[FakeSerial] = []
        self.attempts = 0

    def __call__(self, port: str, baud: int) -> FakeSerial:
        self.attempts += 1
        if self.fail is not None:
            raise self.fail
        ser = FakeSerial(port, baud)
        self.opened.append(ser)
        return ser

    @property
    def current(self) -> FakeSerial:
        return self.opened[-1]

    def port(self, name: str) -> FakeSerial:
        """Zuletzt geöffnetes Serial für diesen Port (mehrere Projekte)."""
        return next(s for s in reversed(self.opened) if s.port == name)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "history.db")
    yield s
    s.close()


@pytest.fixture
def factory() -> FakeFactory:
    return FakeFactory()


@pytest.fixture
def manager(store: Store, factory: FakeFactory):
    """ProjectManager mit Fake-Serial; noch nicht gestartet (das macht z. B. die App)."""
    m = ProjectManager(store, serial_factory=factory, retry_interval=0.05)
    yield m
    m.stop()
