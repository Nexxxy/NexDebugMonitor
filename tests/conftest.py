"""Gemeinsame Test-Hilfen: Fake-Serial ohne Hardware, Warten auf Bedingungen."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
import serial
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession

from dbgmon.connection import Connection
from dbgmon.identify import IdentifyError, IdentifyResult
from dbgmon.projects import ProjectManager
from dbgmon.store import Store

LOCAL_BASE_URL = "http://127.0.0.1"


class LocalClient(TestClient):
    """``TestClient``, der den Daemon wie CLI und Web-UI über ``127.0.0.1`` anspricht.

    Der Standard-Host ``testserver`` des ``TestClient`` würde am Zugriffsschutz
    (``Host`` muss lokal sein) mit 403 scheitern; das gilt auch für
    ``websocket_connect``, das ohne Schema-Angabe immer ``ws://testserver`` nimmt.
    """

    def __init__(self, app: Any, base_url: str = LOCAL_BASE_URL, **kwargs: Any) -> None:
        super().__init__(app, base_url=base_url, **kwargs)

    def websocket_connect(self, url: str, *args: Any, **kwargs: Any) -> WebSocketTestSession:
        if "://" not in url:
            url = "ws://" + self.base_url.netloc.decode("ascii") + "/" + url.lstrip("/")
        return super().websocket_connect(url, *args, **kwargs)


def wait_until(cond: Callable[[], bool], timeout: float = 3.0, interval: float = 0.01) -> None:
    """Wartet, bis ``cond()`` wahr ist (für Threads im Hintergrund)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        time.sleep(interval)
    raise AssertionError("condition not met in time")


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
    """Serial-Fabrik für Link/Verbindung; ``fail`` lässt das Öffnen scheitern.

    Zugleich die Port-Liste des Systems (``listed``): jeder Port, der je geöffnet werden
    sollte, gilt als vorhanden — außer er steht in ``absent`` (Board abgezogen).
    """

    def __init__(self) -> None:
        self.fail: Exception | None = None
        self.opened: list[FakeSerial] = []
        self.attempts = 0
        self.requested: set[str] = set()
        self.absent: set[str] = set()

    def __call__(self, port: str, baud: int) -> FakeSerial:
        self.attempts += 1
        self.requested.add(port)
        if self.fail is not None:
            raise self.fail
        if port.casefold() in {p.casefold() for p in self.absent}:
            raise serial.SerialException(f"could not open port '{port}': FileNotFoundError")
        ser = FakeSerial(port, baud)
        self.opened.append(ser)
        return ser

    def listed(self) -> list[str]:
        """Port-Liste für ``port_lister`` (statt ``comports()``)."""
        absent = {p.casefold() for p in self.absent}
        return [p for p in sorted(self.requested) if p.casefold() not in absent]

    @property
    def current(self) -> FakeSerial:
        return self.opened[-1]

    def port(self, name: str) -> FakeSerial:
        """Zuletzt geöffnetes Serial für diesen Port (mehrere Projekte)."""
        return next(s for s in reversed(self.opened) if s.port == name)


class FakeMacReader:
    """``MacReader`` ohne esptool: ``macs[port]`` ist eine MAC (bzw. ``(mac, chip)``) oder
    eine Exception (z. B. ``IdentifyError``); fehlt der Port: ``IdentifyError``."""

    def __init__(self) -> None:
        self.macs: dict[str, str | tuple[str, str | None] | Exception] = {}
        self.calls: list[str] = []

    def __call__(self, port: str, timeout_s: float) -> IdentifyResult:
        self.calls.append(port)
        value = self.macs.get(port)
        if value is None:
            raise IdentifyError(f"No ESP chip found on {port}")
        if isinstance(value, Exception):
            raise value
        if isinstance(value, tuple):
            return IdentifyResult(value[0], value[1])
        return IdentifyResult(value, "ESP32-D0WD-V3")


def make_manager(
    store: Store, factory: FakeFactory, macs: FakeMacReader | None = None, **kw: Any
) -> ProjectManager:
    """ProjectManager mit Fake-Serial, Fake-Port-Liste und Fake-MAC-Leser (kein ``comports()``)."""
    return ProjectManager(
        store,
        serial_factory=factory,
        retry_interval=kw.pop("retry_interval", 0.05),
        port_lister=factory.listed,
        mac_reader=macs if macs is not None else FakeMacReader(),
        **kw,
    )


def connected(manager: ProjectManager, port: str) -> Connection:
    """Wartet, bis die Verbindung des Ports offen ist, und liefert sie."""
    wait_until(lambda: (c := manager.connection(port)) is not None and c.link.status().state == "connected")
    conn = manager.connection(port)
    assert conn is not None
    return conn


def assign(manager: ProjectManager, port: str, project: str) -> Connection:
    """Verbindung des Ports (nach dem Öffnen) dem Projekt zuordnen — so landen die Zeilen
    des Boards in diesem Projekt statt in ``Unknown``."""
    conn = connected(manager, port)
    manager.assign(port, project)
    return conn


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "history.db")
    yield s
    s.close()


@pytest.fixture
def factory() -> FakeFactory:
    return FakeFactory()


@pytest.fixture
def macs() -> FakeMacReader:
    return FakeMacReader()


@pytest.fixture
def manager(store: Store, factory: FakeFactory, macs: FakeMacReader):
    """ProjectManager mit Fake-Serial; noch nicht gestartet (das macht z. B. die App)."""
    m = make_manager(store, factory, macs)
    yield m
    m.stop()
