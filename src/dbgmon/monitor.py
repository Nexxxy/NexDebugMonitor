"""Verbindet Link, Parser und Store eines Projekts und verteilt Ereignisse an Abnehmer.

Je Projekt gibt es einen ``Monitor`` (verwaltet vom ``ProjectManager``). Abnehmer
registrieren sich mit ``add_listener``; sie werden mit ``("line", Line)``,
``("status", Project)`` und ``("cleared", {})`` aufgerufen — aus dem Thread, in dem das
Ereignis entsteht (Lese-Thread oder API-Thread). Sie dürfen nicht blockieren.

Alle Zeilen des Projekts entstehen unter der Monitor-Sperre; so sind Sitzungswechsel,
Parser-Zustand und Clear zueinander atomar.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from .link import NO_PORT_TEXT, Link, LinkError, SerialFactory, open_serial
from .parser import REASON_CLEAR, REASON_CONNECT, LineParser, ParsedLine
from .store import DEFAULT_BAUD, Store, iso

log = logging.getLogger(__name__)

Listener = Callable[[str, dict[str, Any]], None]

COMMAND_TIMEOUT_S = 10.0
CLEARED_TEXT = "History cleared"


class Monitor:
    def __init__(
        self,
        store: Store,
        project: dict[str, Any],
        serial_factory: SerialFactory = open_serial,
        retry_interval: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        """``project`` ist der Datensatz aus dem Store (``id``, ``name``, ``port``, ``baud``, ``created``)."""
        self.store = store
        self.project_id: str = project["id"]
        self.name: str = project["name"]
        self.created: str = project["created"]
        self.parser = LineParser(clock=clock)
        baud = project.get("baud") or DEFAULT_BAUD
        self.link = Link(self, project.get("port"), baud, serial_factory, retry_interval, clock)
        self._listeners: list[Listener] = []
        self._lock = threading.RLock()  # Sitzungswechsel + Zeile + Parser atomar
        self._closed = False  # Projekt gelöscht: keine Zeilen mehr

    # ------------------------------------------------------------------ Lebenszyklus

    def start(self, note: str = "Daemon started") -> None:
        st = self.link.status()
        if st.port is None:
            self._system(f"{note}, {NO_PORT_TEXT}", "info")
        else:
            self._system(f"{note}, port {st.port} at {st.baud} baud", "info")
        self.link.start()

    def stop(self) -> None:
        self.link.stop()

    def close(self) -> None:
        """Projekt wird gelöscht: Verbindung stoppen, danach keine Zeilen mehr annehmen."""
        self.link.stop()
        with self._lock:
            self._closed = True

    def announce_shutdown(self, reason: str) -> dict[str, Any]:
        """system-Zeile vor dem Beenden über ``POST /api/shutdown``."""
        return self._system(f"Daemon shutting down ({reason})", "info")

    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn: Listener) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    # ------------------------------------------------------------------ Status

    def status(self) -> dict[str, Any]:
        """Das ``Project``-Objekt nach spec_rest."""
        st = self.link.status()
        return {
            "id": self.project_id,
            "name": self.name,
            "state": st.state,
            "state_since": iso(st.state_since),
            "port": st.port,
            "baud": st.baud,
            "session": self.store.current_session(self.project_id),
            "last_id": self.store.last_id,
            "lease_remaining_s": st.lease_remaining_s,
            "last_error": st.last_error,
            "created": self.created,
        }

    @property
    def port(self) -> str | None:
        """Konfigurierter Port."""
        return self.link.status().port

    @property
    def state(self) -> str:
        """Port-Zustand (``connected``, ``connecting``, ``released``, ``no_port``)."""
        return self.link.status().state

    @property
    def open_port(self) -> str | None:
        """Port, der gerade offen ist, sonst ``None``."""
        return self.link.status().open_port

    # ------------------------------------------------------------------ API-Operationen

    def mark(self, text: str) -> dict[str, Any]:
        return self._add("host", "info", text)

    def send(self, text: str, eol: str = "\r\n") -> tuple[int, dict[str, Any]]:
        self._check_open()
        data = (text + eol).encode("utf-8")
        n = self.link.send(data).result(COMMAND_TIMEOUT_S)
        return n, self._add("host", "info", text, raw=text + eol)

    def configure(self, port: str | None = None, baud: int | None = None) -> dict[str, Any]:
        """Port/Baud im Projekt speichern und die Verbindung neu öffnen."""
        self._check_open()
        self.store.update_project(self.project_id, port=port, baud=baud)
        return self.apply_config(port, baud)

    def apply_config(
        self, port: str | None = None, baud: int | None = None, note: str | None = None
    ) -> dict[str, Any]:
        """Verbindung mit neuem Port/Baud neu öffnen (gespeichert hat der Aufrufer).

        ``note`` erscheint als system-Zeile vor der Konfigurationszeile.
        """
        self._check_open()
        self.link.configure(port, baud, note).result(COMMAND_TIMEOUT_S)
        return self.status()

    def drop_port(
        self, note: str | None = None, baud: int | None = None, refuse_released: bool = False
    ) -> dict[str, Any]:
        """Port schließen und entfernen (Zustand ``no_port``); gespeichert hat der Aufrufer.

        ``refuse_released``: hat das Projekt den Port gerade freigegeben, ändert sich nichts
        (``LinkError(port_released)``) — die Prüfung läuft atomar im Link-Thread.
        """
        self._check_open()
        self.link.drop_port(note, baud, refuse_released).result(COMMAND_TIMEOUT_S)
        return self.status()

    def end_session(self, reason: str) -> int | None:
        """Laufende Sitzung ohne Nachfolgerin beenden (``end_reason``), s. ``Store.end_session``."""
        with self._lock:
            return self.store.end_session(self.project_id, reason)

    def note(self, text: str) -> dict[str, Any]:
        """system-Zeile (``info``) in den Verlauf des Projekts."""
        return self._system(text, "info")

    def release(self, timeout_s: float, port: str | None = None) -> bool:
        self._check_open()
        return self.link.release(timeout_s, port).result(COMMAND_TIMEOUT_S)

    def acquire(self) -> dict[str, Any]:
        self._check_open()
        self.link.acquire().result(COMMAND_TIMEOUT_S)
        return self.status()

    def reset(self) -> dict[str, Any]:
        self._check_open()
        self.link.reset().result(COMMAND_TIMEOUT_S)
        return self.status()

    def clear(self) -> tuple[int, int]:
        """Zeilen und Sitzungen des Projekts löschen; liefert ``(zeilen, sitzungen)``.

        Der Parser-Zustand wird verworfen. Ist der Port offen, beginnt sofort Sitzung 1
        (``clear``) mit der system-Zeile „Verlauf gelöscht“; sonst beginnt Sitzung 1 mit
        dem nächsten Verbindungsaufbau. Das Ereignis ``cleared`` geht vor allen Zeilen der
        neuen Sitzung hinaus.
        """
        with self._lock:
            self._check_open()
            counts = self.store.clear_project(self.project_id)
            self.parser.reset(REASON_CLEAR)
            self._publish("cleared", {})
            port = self.link.status().open_port
            if port is not None:
                self._start_session(REASON_CLEAR, port, None)
                self._system(CLEARED_TEXT, "info")
            else:
                self._publish("status", self.status())
        return counts

    # ------------------------------------------------------------------ LinkListener

    def link_opened(self, port: str, baud: int) -> None:
        with self._lock:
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

    def _check_open(self) -> None:
        if self._closed:
            raise LinkError("not_found", f"Project {self.name} was deleted")

    def _guarded(self, produce: Callable[[], list[ParsedLine]]) -> None:
        try:
            with self._lock:
                for pl in produce():
                    self._handle_parsed(pl)
        except Exception:  # der Lese-Thread darf nicht sterben
            log.exception("Error processing received data")

    def _handle_parsed(self, pl: ParsedLine) -> None:
        with self._lock:
            if pl.session_start is not None:
                self._start_session(pl.session_start, self.link.status().open_port, pl.boot_reason)
            elif pl.boot_reason is not None:
                self.store.set_boot_reason(self.project_id, pl.boot_reason)
            self._add(
                "device", pl.level, pl.text, raw=pl.raw, device_ms=pl.device_ms, partial=pl.partial
            )

    def _start_session(self, reason: str, port: str | None, boot_reason: str | None) -> None:
        with self._lock:
            nr = self.store.start_session(self.project_id, reason, port, boot_reason)
            detail = f"{reason}, reason={boot_reason}" if boot_reason else reason
            self._system(f"Session {nr} started ({detail})", "info")
            self._publish("status", self.status())

    def _system(self, text: str, level: str) -> dict[str, Any]:
        return self._add("system", level, text)

    def _add(self, source: str, level: str, text: str, **kw: Any) -> dict[str, Any]:
        with self._lock:
            self._check_open()
            line = self.store.add_line(self.project_id, source, level, text, **kw)
            self._publish("line", line)
        return line

    def _publish(self, kind: str, payload: dict[str, Any]) -> None:
        for fn in list(self._listeners):
            try:
                fn(kind, payload)
            except Exception:
                log.exception("Listener error")


__all__ = ["CLEARED_TEXT", "COMMAND_TIMEOUT_S", "LinkError", "Monitor"]
