"""Verbindet Link, Parser und Store und verteilt Ereignisse an Abnehmer.

Abnehmer (z. B. der Server) registrieren sich mit ``add_listener``; sie werden mit
``("line", Line)`` und ``("status", Status)`` aufgerufen — aus dem Thread, in dem das
Ereignis entsteht (Lese-Thread oder API-Thread). Sie dürfen nicht blockieren.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from . import __version__
from .link import Link, LinkError, SerialFactory, open_serial
from .parser import REASON_CONNECT, LineParser, ParsedLine
from .store import Store, iso

log = logging.getLogger(__name__)

Listener = Callable[[str, dict[str, Any]], None]

COMMAND_TIMEOUT_S = 10.0


class Monitor:
    def __init__(
        self,
        store: Store,
        port: str | None = None,
        baud: int = 115200,
        serial_factory: SerialFactory = open_serial,
        retry_interval: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.store = store
        self.parser = LineParser(clock=clock)
        self.link = Link(self, port, baud, serial_factory, retry_interval, clock)
        self._listeners: list[Listener] = []
        self._lock = threading.RLock()  # Sitzungswechsel + Zeile atomar

    # ------------------------------------------------------------------ Lebenszyklus

    def start(self) -> None:
        st = self.link.status()
        if st.port is None:
            self._system("Daemon gestartet, kein Port konfiguriert", "warn")
        else:
            self._system(f"Daemon gestartet, Port {st.port} mit {st.baud} Baud", "info")
        self.link.start()

    def stop(self) -> None:
        self.link.stop()

    def announce_shutdown(self, reason: str) -> dict[str, Any]:
        """system-Zeile vor dem Beenden über ``POST /api/shutdown``."""
        return self._system(f"Daemon wird beendet ({reason})", "info")

    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn: Listener) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    # ------------------------------------------------------------------ Status

    def status(self) -> dict[str, Any]:
        st = self.link.status()
        return {
            "version": __version__,
            "state": st.state,
            "state_since": iso(st.state_since),
            "port": st.port,
            "baud": st.baud,
            "session": self.store.current_session,
            "last_id": self.store.last_id,
            "lease_remaining_s": st.lease_remaining_s,
            "last_error": st.last_error,
        }

    @property
    def open_port(self) -> str | None:
        return self.link.status().open_port

    # ------------------------------------------------------------------ API-Operationen

    def mark(self, text: str) -> dict[str, Any]:
        return self._add("host", "info", text)

    def send(self, text: str, eol: str = "\r\n") -> tuple[int, dict[str, Any]]:
        data = (text + eol).encode("utf-8")
        n = self.link.send(data).result(COMMAND_TIMEOUT_S)
        return n, self._add("host", "info", text, raw=text + eol)

    def configure(self, port: str | None = None, baud: int | None = None) -> dict[str, Any]:
        if port is not None:
            self.store.set_config("port", port)
        if baud is not None:
            self.store.set_config("baud", str(baud))
        self.link.configure(port, baud).result(COMMAND_TIMEOUT_S)
        return self.status()

    def release(self, timeout_s: float, port: str | None = None) -> bool:
        return self.link.release(timeout_s, port).result(COMMAND_TIMEOUT_S)

    def acquire(self) -> dict[str, Any]:
        self.link.acquire().result(COMMAND_TIMEOUT_S)
        return self.status()

    def reset(self) -> dict[str, Any]:
        self.link.reset().result(COMMAND_TIMEOUT_S)
        return self.status()

    # ------------------------------------------------------------------ LinkListener

    def link_opened(self, port: str, baud: int) -> None:
        self.parser.reset()
        self._start_session(REASON_CONNECT, port, None)

    def link_closed(self) -> None:
        self._guarded(self.parser.flush)

    def link_data(self, data: bytes) -> None:
        self._guarded(lambda: self.parser.feed(data))

    def link_idle(self) -> None:
        if self.parser.pending:
            self._guarded(self.parser.tick)

    def link_event(self, text: str, level: str, status_changed: bool) -> None:
        self._system(text, level)
        if status_changed:
            self._publish("status", self.status())

    # ------------------------------------------------------------------ intern

    def _guarded(self, produce: Callable[[], list[ParsedLine]]) -> None:
        try:
            for pl in produce():
                self._handle_parsed(pl)
        except Exception:  # der Lese-Thread darf nicht sterben
            log.exception("Fehler beim Verarbeiten empfangener Daten")

    def _handle_parsed(self, pl: ParsedLine) -> None:
        with self._lock:
            if pl.session_start is not None:
                self._start_session(pl.session_start, self.link.status().open_port, pl.boot_reason)
            elif pl.boot_reason is not None:
                self.store.set_boot_reason(pl.boot_reason)
            self._add(
                "device", pl.level, pl.text, raw=pl.raw, device_ms=pl.device_ms, partial=pl.partial
            )

    def _start_session(self, reason: str, port: str | None, boot_reason: str | None) -> None:
        with self._lock:
            nr = self.store.start_session(reason, port, boot_reason)
            detail = f"{reason}, reason={boot_reason}" if boot_reason else reason
            self._system(f"Sitzung {nr} beginnt ({detail})", "info")
        self._publish("status", self.status())

    def _system(self, text: str, level: str) -> dict[str, Any]:
        return self._add("system", level, text)

    def _add(self, source: str, level: str, text: str, **kw: Any) -> dict[str, Any]:
        with self._lock:
            line = self.store.add_line(source, level, text, **kw)
        self._publish("line", line)
        return line

    def _publish(self, kind: str, payload: dict[str, Any]) -> None:
        for fn in list(self._listeners):
            try:
                fn(kind, payload)
            except Exception:
                log.exception("Listener-Fehler")


__all__ = ["COMMAND_TIMEOUT_S", "LinkError", "Monitor"]
