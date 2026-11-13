"""Serielle Verbindung: Öffnen ohne DTR/RTS, Lese-Schleife, Wiederverbinden, Freigabe-Lease.

Threading-Modell: Ein einziger Worker-Thread besitzt das Serial-Objekt. Alle
Operationen anderer Threads (Freigeben, Zurückholen, Konfigurieren, Senden, Reset)
gehen als Kommando in eine Queue und liefern ein ``concurrent.futures.Future``. Damit
greift nie mehr als ein Thread gleichzeitig auf den Port zu, und ``release`` kann erst
antworten, wenn der Port wirklich geschlossen ist.

Ereignisse meldet der Link an einen ``LinkListener`` (Aufruf im Worker-Thread).
"""

from __future__ import annotations

import contextlib
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import serial

CONNECTED = "connected"
CONNECTING = "connecting"
RELEASED = "released"

NO_PORT_ERROR = "kein Port konfiguriert"
READ_TIMEOUT = 0.05
RESET_PULSE_S = 0.1


class LinkError(Exception):
    """Fehler einer Link-Operation mit API-Fehlercode."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class SerialLike(Protocol):  # pragma: no cover - nur Typbeschreibung
    dtr: bool
    rts: bool

    @property
    def in_waiting(self) -> int: ...

    def read(self, size: int = 1) -> bytes: ...

    def write(self, data: bytes) -> int | None: ...

    def flush(self) -> None: ...

    def close(self) -> None: ...


SerialFactory = Callable[[str, int], SerialLike]


def open_serial(port: str, baud: int) -> SerialLike:
    """Port öffnen, ohne DTR oder RTS zu setzen (das Board wird nicht zurückgesetzt).

    Das Serial-Objekt entsteht ohne Port, DTR/RTS werden vor ``open()`` auf inaktiv
    gesetzt. URLs wie ``loop://`` gehen über ``serial_for_url``.
    """
    if "://" in port:
        ser = serial.serial_for_url(port, do_not_open=True)
    else:
        ser = serial.Serial()
        ser.port = port
    ser.dtr = False
    ser.rts = False
    ser.baudrate = baud
    ser.timeout = READ_TIMEOUT
    ser.write_timeout = 2
    ser.open()
    return ser


class LinkListener(Protocol):  # pragma: no cover - nur Typbeschreibung
    def link_opened(self, port: str, baud: int) -> None: ...

    def link_closed(self) -> None: ...

    def link_data(self, data: bytes) -> None: ...

    def link_idle(self) -> None: ...

    def link_event(self, text: str, level: str, status_changed: bool) -> None: ...


@dataclass(frozen=True)
class LinkStatus:
    state: str
    state_since: datetime
    port: str | None
    baud: int
    lease_remaining_s: float | None
    last_error: str | None
    open_port: str | None


@dataclass
class _Cmd:
    name: str
    args: tuple[Any, ...]
    future: Future[Any]


class Link:
    def __init__(
        self,
        listener: LinkListener,
        port: str | None = None,
        baud: int = 115200,
        serial_factory: SerialFactory = open_serial,
        retry_interval: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._listener = listener
        self._factory = serial_factory
        self._retry_interval = retry_interval
        self._clock = clock
        self._cmds: queue.Queue[_Cmd] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._ser: SerialLike | None = None
        self._next_attempt = 0.0

        self._lock = threading.Lock()  # schützt die Statusfelder für Leser anderer Threads
        self._port = port
        self._baud = baud
        self._state = CONNECTING
        self._state_since = datetime.now().astimezone()
        self._lease_until: float | None = None
        self._last_error: str | None = None if port else NO_PORT_ERROR
        self._open_port: str | None = None

    # ------------------------------------------------------------------ öffentlich

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="dbgmon-link", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        if self._thread is None:
            return
        self._submit("stop")
        self._thread.join(timeout)
        self._thread = None

    def status(self) -> LinkStatus:
        with self._lock:
            remaining = None
            if self._state == RELEASED and self._lease_until is not None:
                remaining = round(max(0.0, self._lease_until - self._clock()), 1)
            return LinkStatus(
                state=self._state,
                state_since=self._state_since,
                port=self._port,
                baud=self._baud,
                lease_remaining_s=remaining,
                last_error=self._last_error,
                open_port=self._open_port,
            )

    def configure(self, port: str | None = None, baud: int | None = None) -> Future[LinkStatus]:
        return self._submit("configure", port, baud)

    def release(self, timeout_s: float, port: str | None = None) -> Future[bool]:
        return self._submit("release", timeout_s, port)

    def acquire(self) -> Future[LinkStatus]:
        return self._submit("acquire")

    def send(self, data: bytes) -> Future[int]:
        return self._submit("send", data)

    def reset(self) -> Future[None]:
        return self._submit("reset")

    # ------------------------------------------------------------------ Worker

    def _submit(self, name: str, *args: Any) -> Future[Any]:
        fut: Future[Any] = Future()
        if self._thread is None and name != "stop":
            fut.set_exception(LinkError("internal", "Link läuft nicht"))
            return fut
        self._cmds.put(_Cmd(name, args, fut))
        return fut

    def _run(self) -> None:
        try:
            while not self._stopping:
                if self._ser is not None:
                    self._drain_commands()
                    if self._stopping or self._ser is None:
                        continue
                    self._read_once()
                    continue

                wait: float | None
                now = self._clock()
                if self._state == RELEASED:
                    remaining = (self._lease_until or now) - now
                    if remaining <= 0:
                        self._set_state(CONNECTING, "Freigabe abgelaufen")
                        self._try_open()
                        continue
                    wait = remaining
                elif self._port is None:
                    wait = None
                elif now >= self._next_attempt:
                    self._try_open()
                    continue
                else:
                    wait = self._next_attempt - now

                try:
                    cmd = self._cmds.get(timeout=wait)
                except queue.Empty:
                    continue
                self._handle(cmd)
        finally:
            self._close("Daemon beendet", new_state=None)
            while True:
                try:
                    cmd = self._cmds.get_nowait()
                except queue.Empty:
                    break
                if not cmd.future.done():
                    cmd.future.set_exception(LinkError("internal", "Link wurde beendet"))

    def _drain_commands(self) -> None:
        while True:
            try:
                cmd = self._cmds.get_nowait()
            except queue.Empty:
                return
            self._handle(cmd)
            if self._stopping:
                return

    def _handle(self, cmd: _Cmd) -> None:
        try:
            result = getattr(self, f"_cmd_{cmd.name}")(*cmd.args)
        except Exception as exc:  # an den Aufrufer weiterreichen
            cmd.future.set_exception(exc)
        else:
            cmd.future.set_result(result)

    def _read_once(self) -> None:
        ser = self._ser
        assert ser is not None
        try:
            data = ser.read(ser.in_waiting or 1)
        except (serial.SerialException, OSError, ValueError, TypeError) as exc:
            # USB gezogen o. ä.: Port weg, neu versuchen
            self._close(None, new_state=None)
            self._set_error(_error_text(exc))
            self._set_state(CONNECTING, f"Verbindung verloren: {self._last_error}", level="warn")
            self._next_attempt = self._clock() + self._retry_interval
            return
        if data:
            self._listener.link_data(data)
        self._listener.link_idle()

    def _try_open(self) -> None:
        self._next_attempt = self._clock() + self._retry_interval
        port = self._port
        if port is None:
            return
        try:
            ser = self._factory(port, self._baud)
        except Exception as exc:  # jede Ursache heißt: später neu versuchen
            msg = _error_text(exc)
            if msg != self._last_error:
                self._set_error(msg)
                self._listener.link_event(f"Port {port} lässt sich nicht öffnen: {msg}", "warn", True)
            return
        self._ser = ser
        with self._lock:
            self._open_port = port
            self._last_error = None
        self._listener.link_opened(port, self._baud)
        self._set_state(CONNECTED, f"{port} mit {self._baud} Baud geöffnet")

    def _close(self, detail: str | None, new_state: str | None) -> None:
        """Port schließen (falls offen); optional Zustand wechseln."""
        ser = self._ser
        if ser is not None:
            self._ser = None
            try:
                self._listener.link_closed()
            finally:
                with self._lock:
                    self._open_port = None
                with contextlib.suppress(Exception):  # Port ist ohnehin weg
                    ser.close()
        if new_state is not None:
            self._set_state(new_state, detail or "")

    def _set_error(self, msg: str | None) -> None:
        with self._lock:
            self._last_error = msg

    def _set_state(self, state: str, detail: str, level: str = "info") -> None:
        with self._lock:
            changed = state != self._state
            self._state = state
            if changed:
                self._state_since = datetime.now().astimezone()
            if state != RELEASED:
                self._lease_until = None
        if changed:
            text = f"Zustand {state}"
            if detail:
                text += f": {detail}"
            self._listener.link_event(text, level, True)

    # ------------------------------------------------------------------ Kommandos

    def _cmd_stop(self) -> None:
        self._stopping = True

    def _cmd_release(self, timeout_s: float, port: str | None) -> bool:
        if port is not None and (self._port is None or port.casefold() != self._port.casefold()):
            return False
        was_released = self._state == RELEASED
        until = self._clock() + timeout_s
        self._close(None, new_state=None)
        with self._lock:
            self._lease_until = until
        if was_released:
            self._listener.link_event(f"Freigabe verlängert auf {timeout_s:g} s", "info", True)
        else:
            self._set_state(RELEASED, f"Port {self._port} freigegeben für {timeout_s:g} s")
        return True

    def _cmd_acquire(self) -> LinkStatus:
        if self._port is None:
            raise LinkError("no_port_configured", "Es ist kein Port konfiguriert")
        if self._state == RELEASED:
            self._set_state(CONNECTING, "Freigabe beendet")
            self._try_open()
        return self.status()

    def _cmd_configure(self, port: str | None, baud: int | None) -> LinkStatus:
        with self._lock:
            if port is not None:
                self._port = port
            if baud is not None:
                self._baud = baud
        self._close(None, new_state=None)
        self._listener.link_event(f"Konfiguration: Port {self._port}, {self._baud} Baud", "info", False)
        if self._state != CONNECTING:
            self._set_state(CONNECTING, "neue Konfiguration")
        self._set_error(None if self._port else NO_PORT_ERROR)
        self._try_open()
        return self.status()

    def _require_open(self) -> SerialLike:
        if self._ser is None:
            port = self._port or "-"
            raise LinkError("port_not_connected", f"Port {port} ist nicht verbunden (Zustand: {self._state})")
        return self._ser

    def _cmd_send(self, data: bytes) -> int:
        ser = self._require_open()
        n = ser.write(data)
        ser.flush()
        return len(data) if n is None else n

    def _cmd_reset(self) -> None:
        ser = self._require_open()
        # ESP32-Auto-Reset: EN folgt RTS, solange DTR inaktiv ist
        ser.dtr = False
        ser.rts = True
        time.sleep(RESET_PULSE_S)
        ser.rts = False
        self._listener.link_event("Reset ausgelöst (RTS 100 ms)", "info", False)


def _error_text(exc: BaseException) -> str:
    text = str(exc).strip()
    return text or type(exc).__name__
