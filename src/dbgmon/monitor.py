"""Verlauf und Abnehmer eines Projekts (ohne eigene Verbindung).

Je Projekt gibt es einen ``Monitor`` (verwaltet vom ``ProjectManager``), auch für das
System-Projekt ``Unknown``. Er schreibt die Zeilen und Sitzungen des Projekts — die
``device``- und ``system``-Zeilen kommen von der ``Connection``, der das Projekt gerade
Routing-Ziel ist; ``host``-Zeilen (``send``, ``mark``) und Projekt-Meldungen schreibt
er selbst — und verteilt Ereignisse an seine Abnehmer: ``("line", Line)``,
``("status", Project)``, ``("cleared", {})`` und ``("lines_moved", {...})``. Abnehmer
werden aus dem Thread aufgerufen, in dem das Ereignis entsteht, und dürfen nicht
blockieren.

``port`` ist der **feste** Port des Projekts (Konfiguration, ``None`` ohne). Die Verbindung
des Projekts ist die seines **wirksamen** Ports (``ProjectManager.project_connection``): mit
festem Port dessen Verbindung, sonst die zuletzt diesem Projekt zugeordnete.
``send``/``reset`` gehen an diese Verbindung: ohne sie und im Zustand ``standby``
``port_not_connected``. ``status()`` baut das ``Project``-Objekt: ``port`` (wirksam) und
``port_pinned``, Zustand, Freigabe und Fehler aus der Verbindung, ``board``/``board_owner``
aus deren Zuordnung, ``devices`` aus dem Store, ``flash`` (laufender Daemon-Flash, nur im
Zustand ``flashing``) vom Manager. Ist die Verbindung ``connected``, aber einem anderen
Projekt zugeordnet — oder niemandem, während mehrere Projekte den Port festlegen —, zeigt
das Projekt ``standby`` (nur Projekt-Sicht).

Die Sperre ``_lock`` ist eine Blatt-Sperre (außer dem Store wird darunter nichts
gesperrt, auf keinen Link gewartet): Sie macht „Sitzung beginnen + Sitzungszeile“ und
„Projekt gelöscht“ zu Zeilen atomar.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from .connection import COMMAND_TIMEOUT_S
from .errors import ProjectError
from .link import CONNECTED, CONNECTING, FLASHING, NO_PORT, NO_PORT_TEXT
from .store import LATEST, UNKNOWN_ID, Store, iso, now_local

if TYPE_CHECKING:
    from .connection import Connection
    from .projects import ProjectManager

log = logging.getLogger(__name__)

Listener = Callable[[str, dict[str, Any]], None]

CLEARED_TEXT = "History cleared"

# Text der host-Zeile bei ``send(obfuscate=True)`` — fest, unabhängig vom Geheimnis
OBFUSCATED_TEXT = "***"

# Projekt-Zustand: Port offen, aber die Verbindung ist nicht diesem Projekt zugeordnet
STANDBY = "standby"


class Monitor:
    def __init__(self, store: Store, project: dict[str, Any], manager: ProjectManager):
        """``project`` ist der Datensatz aus dem Store (``id``, ``name``, ``port``, ``baud``, ``created``)."""
        self.store = store
        self._manager = manager
        self.project_id: str = project["id"]
        self.name: str = project["name"]
        self.created: str = project["created"]
        self.port: str | None = project.get("port")
        self.baud: int = project["baud"]
        self._since = now_local()  # Zustand ohne Verbindung (no_port bzw. noch nicht gestartet)
        self._had_connection = False  # ohne festen Port: hatte das Projekt zuletzt eine Verbindung?
        self._listeners: list[Listener] = []
        self._lock = threading.RLock()
        self._closed = False  # Projekt gelöscht: keine Zeilen mehr

    @property
    def system(self) -> bool:
        """System-Projekt ``Unknown``."""
        return self.project_id == UNKNOWN_ID

    # ------------------------------------------------------------------ Lebenszyklus

    def close(self) -> None:
        """Projekt wird gelöscht bzw. umgeschlüsselt: danach keine Zeilen mehr annehmen."""
        with self._lock:
            self._closed = True

    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn: Listener) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def set_config(self, port: str | None, baud: int) -> None:
        """Konfiguration übernehmen (gespeichert hat der Manager)."""
        if (port is None) != (self.port is None):
            self._since = now_local()
        self.port = port
        self.baud = baud

    def config_text(self) -> str:
        return f"port {self.port} at {self.baud} baud" if self.port else NO_PORT_TEXT

    # ------------------------------------------------------------------ Status

    def connection(self) -> Connection | None:
        """Verbindung des wirksamen Ports (``None`` ohne wirksamen Port oder vor dem Start)."""
        return self._manager.project_connection(self)

    def status(self) -> dict[str, Any]:
        """Das ``Project``-Objekt nach spec_rest."""
        conn = self.connection()
        port = self.port if self.port is not None else (conn.port if conn is not None else None)
        board: str | None = None
        owner: dict[str, str] | None = None
        if self.port is None and not self.system:
            # ohne festen Port: der Zustand ohne Verbindung (no_port) beginnt, wenn sie wegfällt
            if conn is None and self._had_connection:
                self._since = now_local()
            self._had_connection = conn is not None
        if conn is None:
            state = NO_PORT if self.port is None else CONNECTING
            since, lease, error = self._since, None, None
        else:
            st = conn.link.status()
            state, since, lease, error = st.state, st.state_since, st.lease_remaining_s, st.last_error
            assigned = conn.assigned
            if assigned is None:
                board = "unknown"
            elif assigned == self.project_id:
                board = "own"
            else:
                board = "other"
                owner = self._manager.project_ref(assigned)
            if state == CONNECTED and not self._may_use(conn):
                state = STANDBY
        if self.port is not None and conn is None:
            board = "unknown"
        return {
            "id": self.project_id,
            "name": self.name,
            "state": state,
            "state_since": iso(since),
            "port": port,
            "port_pinned": self.port is not None,
            "baud": self.baud,
            "session": self.store.current_session(self.project_id),
            "last_id": self.store.last_id,
            "lease_remaining_s": lease,
            "last_error": error,
            "created": self.created,
            "system": self.system,
            "devices": self._devices(),
            "board": board,
            "board_owner": owner,
            # der laufende Daemon-Flash am wirksamen Port (spec_rest_flash), nur in flashing
            "flash": self._manager.flash_status(port) if state == FLASHING else None,
        }

    def _may_use(self, conn: Connection) -> bool:
        """Darf dieses Projekt die Verbindung bedienen (``send``/``reset``, Zustand nicht
        ``standby``)? Ja, wenn sie ihm zugeordnet ist — oder wenn sie niemandem zugeordnet ist
        und es als einziges Projekt ihren Port einträgt."""
        assigned = conn.assigned
        if assigned is not None:
            return assigned == self.project_id
        return [m.project_id for m in self._manager.projects_on_port(conn.port)] == [self.project_id]

    def _devices(self) -> list[dict[str, Any]]:
        if self.system:
            return []
        return [
            {"mac": d["mac"], "label": d["label"], "port": self._manager.port_of_mac(d["mac"])}
            for d in self.store.list_devices(self.project_id)
        ]

    @property
    def state(self) -> str:
        return self.status()["state"]

    # ------------------------------------------------------------------ Schreiben (Verbindungen, Manager)

    def start_session(
        self, reason: str, port: str | None, boot_reason: str | None = None, when: datetime | None = None
    ) -> int:
        """Sitzung beginnen und ihre erste Zeile „Session N started (…)“ schreiben."""
        with self._lock:
            self._check_open()
            nr = self.store.start_session(self.project_id, reason, port, boot_reason, when=when)
            detail = f"{reason}, reason={boot_reason}" if boot_reason else reason
            self.add_line("system", "info", f"Session {nr} started ({detail})", session=nr, when=when)
        self.publish_status()
        return nr

    def add_line(
        self, source: str, level: str, text: str, session: Any = LATEST, **kw: Any
    ) -> dict[str, Any]:
        with self._lock:
            self._check_open()
            line = self.store.add_line(self.project_id, source, level, text, session=session, **kw)
            self.publish("line", line)
        return line

    def system_line(self, text: str, level: str = "info", session: int | None = None) -> dict[str, Any]:
        """system-Zeile in die Sitzung ``session`` (``None``: die laufende des Projekts)."""
        return self.add_line("system", level, text, session=LATEST if session is None else session)

    def note(self, text: str) -> dict[str, Any]:
        """system-Zeile (``info``) in den Verlauf des Projekts (laufende Sitzung)."""
        return self.system_line(text)

    def set_boot_reason(self, boot_reason: str, session: int) -> None:
        self.store.set_boot_reason(self.project_id, boot_reason, session=session)

    def end_session(
        self, reason: str | None, session: int | None = None, port: str | None = None
    ) -> int | None:
        """Sitzung ohne Nachfolgerin beenden, s. ``Store.end_session``."""
        with self._lock:
            return self.store.end_session(self.project_id, reason, session=session, port=port)

    def lines_moved_in(self, moved: list[dict[str, Any]], nr: int) -> None:
        """Zeilen sind aus ``Unknown`` in die neue Sitzung ``nr`` gewandert: veröffentlichen und
        die Sitzungszeile „Session N started (assign, K lines moved from Unknown)“ anhängen."""
        with self._lock:
            for line in moved:
                self.publish("line", line)
            detail = f"assign, {len(moved)} lines moved from Unknown" if moved else "assign"
            self.add_line("system", "info", f"Session {nr} started ({detail})", session=nr)
        self.publish_status()

    def publish_status(self) -> None:
        self.publish("status", self.status())

    def publish(self, kind: str, payload: dict[str, Any]) -> None:
        for fn in list(self._listeners):
            try:
                fn(kind, payload)
            except Exception:
                log.exception("Listener error")

    # ------------------------------------------------------------------ API-Operationen

    def mark(self, text: str) -> dict[str, Any]:
        return self.add_line("host", "info", text)

    def send(self, text: str, eol: str = "\r\n", obfuscate: bool = False) -> tuple[int, dict[str, Any]]:
        """``text + eol`` ans Board senden und als host-Zeile speichern.

        ``obfuscate``: die echten Bytes gehen ans Board, gespeichert und veröffentlicht wird
        nur ``OBFUSCATED_TEXT`` (für Geheimnisse); ``sent_bytes`` bleibt die echte Anzahl.
        """
        conn = self._own_connection()
        data = (text + eol).encode("utf-8")
        n = conn.link.send(data).result(COMMAND_TIMEOUT_S)
        logged = OBFUSCATED_TEXT if obfuscate else text
        return n, self.add_line("host", "info", logged, raw=logged + eol)

    def reset(self) -> dict[str, Any]:
        self._own_connection().link.reset().result(COMMAND_TIMEOUT_S)
        return self.status()

    def announce_shutdown(self, reason: str) -> dict[str, Any]:
        """system-Zeile vor dem Beenden über ``POST /api/shutdown``."""
        return self.system_line(f"Daemon shutting down ({reason})")

    def _own_connection(self) -> Connection:
        """Verbindung für ``send``/``reset``: vorhanden und diesem Projekt zugeordnet — sonst
        ``port_not_connected`` (die Meldung nennt Zustand und Zuordnung)."""
        self._check_open()
        conn = self.connection()
        if conn is None:
            if self.port:
                message = f"Port {self.port} is not connected (state: {self.state})"
            else:
                message = f"No fixed port and no board of project {self.name} connected (state: {self.state})"
            raise ProjectError("port_not_connected", message)
        assigned = conn.assigned
        if not self._may_use(conn):
            board = f"board {conn.mac}" if conn.mac else f"the board on {conn.port}"
            if assigned is None:
                detail = f"{board} is not assigned to any project and several projects use this port"
            else:
                ref = self._manager.project_ref(assigned) or {"id": assigned, "name": assigned}
                detail = f"{board} is assigned to project {ref['name']}"
            raise ProjectError(
                "port_not_connected",
                f"Port {conn.port} is not connected for project {self.name} (state: {self.state}) — {detail}",
            )
        return conn

    def _check_open(self) -> None:
        if self._closed:
            raise ProjectError("not_found", f"Project {self.name} was deleted")


__all__ = ["CLEARED_TEXT", "COMMAND_TIMEOUT_S", "OBFUSCATED_TEXT", "STANDBY", "Monitor"]
