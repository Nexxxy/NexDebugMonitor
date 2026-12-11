"""Projektverwaltung: ein gemeinsamer ``Store``, je Projekt ein ``Monitor``.

Der ``ProjectManager`` legt Projekte an, ändert und löscht sie, führt Clear aus, prüft
Namen und Port-Konflikte und verteilt die Ereignisse aller Monitore an seine Listener
als ``(project_id, kind, payload)``. ``kind`` ist ``line``, ``status``, ``cleared`` oder
``project_deleted``. Listener werden aus dem Thread aufgerufen, in dem das Ereignis
entsteht, und dürfen nicht blockieren.

Ein Projekt ist über seine ``id`` (UUID) oder seinen ``name`` ansprechbar (ohne
Beachtung der Groß-/Kleinschreibung).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable
from typing import Any

from .link import SerialFactory, open_serial
from .monitor import Monitor
from .store import DEFAULT_BAUD, Store

log = logging.getLogger(__name__)

ProjectListener = Callable[[str, str, dict[str, Any]], None]

NAME_MAX = 40


class ProjectError(Exception):
    """Fehler der Projektverwaltung mit API-Fehlercode.

    ``code`` ist ``invalid_param``, ``not_found``, ``name_taken`` oder ``port_in_use``.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------- Prüfungen


def validate_name(name: Any) -> str:
    """Projektname prüfen; liefert ihn ohne umgebenden Leerraum."""
    if not isinstance(name, str):
        raise ProjectError("invalid_param", "name muss ein Text sein")
    name = name.strip()
    if not name:
        raise ProjectError("invalid_param", "name darf nicht leer sein")
    if len(name) > NAME_MAX:
        raise ProjectError("invalid_param", f"name darf höchstens {NAME_MAX} Zeichen haben")
    if any(unicodedata.category(c) == "Cc" for c in name):
        raise ProjectError("invalid_param", "name darf keine Steuerzeichen enthalten")
    if _looks_like_uuid(name):
        raise ProjectError("invalid_param", "name darf nicht wie eine UUID aussehen")
    return name


def _looks_like_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def validate_port(port: Any) -> str | None:
    if port is None:
        return None
    if not isinstance(port, str) or not port.strip():
        raise ProjectError("invalid_param", "port darf nicht leer sein")
    return port.strip()


def validate_baud(baud: Any) -> int | None:
    if baud is None:
        return None
    if isinstance(baud, bool) or not isinstance(baud, int) or baud <= 0:
        raise ProjectError("invalid_param", "baud muss eine positive Ganzzahl sein")
    return baud


def is_url_port(port: str) -> bool:
    """URL-Ports (``loop://`` …) sind von der Port-Konflikt-Prüfung ausgenommen."""
    return "://" in port


# ---------------------------------------------------------------------- Manager


class ProjectManager:
    def __init__(
        self,
        store: Store,
        serial_factory: SerialFactory = open_serial,
        retry_interval: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.store = store
        self._factory = serial_factory
        self._retry_interval = retry_interval
        self._clock = clock
        self._lock = threading.RLock()
        self._monitors: dict[str, Monitor] = {}  # id -> Monitor, in der Reihenfolge des Anlegens
        self._listeners: list[ProjectListener] = []
        self._started = False
        for project in store.list_projects():
            self._add_monitor(project)

    # ------------------------------------------------------------------ Lebenszyklus

    def start(self) -> None:
        """Alle Monitore starten (Daemonstart); später angelegte starten sofort."""
        with self._lock:
            if self._started:
                return
            self._started = True
            for mon in self._monitors.values():
                mon.start()

    def stop(self) -> None:
        """Alle Verbindungen schließen."""
        with self._lock:
            self._started = False
            monitors = list(self._monitors.values())
        for mon in monitors:
            mon.stop()

    def announce_shutdown(self, reason: str) -> None:
        """Je Projekt die system-Zeile „Daemon wird beendet (…)“."""
        for mon in self.monitors:
            mon.announce_shutdown(reason)

    def add_listener(self, fn: ProjectListener) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn: ProjectListener) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    # ------------------------------------------------------------------ Abfragen

    @property
    def monitors(self) -> list[Monitor]:
        with self._lock:
            return list(self._monitors.values())

    def projects(self) -> list[dict[str, Any]]:
        """Alle ``Project``-Objekte in der Reihenfolge des Anlegens."""
        return [mon.status() for mon in self.monitors]

    def exists(self, project_id: str) -> bool:
        with self._lock:
            return project_id in self._monitors

    def get(self, ref: str) -> Monitor:
        """Projekt über ``id`` oder ``name``; ``ProjectError(not_found)``, wenn es fehlt."""
        with self._lock:
            mon = self._monitors.get(ref)
            if mon is not None:
                return mon
            key = ref.strip().casefold()
            for mon in self._monitors.values():
                if mon.project_id == key or mon.name.casefold() == key:
                    return mon
        raise ProjectError("not_found", f"Projekt {ref} gibt es nicht")

    def find_by_port(self, port: str) -> Monitor | None:
        """Projekt, dessen konfigurierter Port ``port`` ist (ohne Beachtung der Schreibweise)."""
        key = port.casefold()
        for mon in self.monitors:
            if mon.port is not None and mon.port.casefold() == key:
                return mon
        return None

    def port_users(self) -> dict[str, str]:
        """Geöffnete Ports (casefold) → Name des Projekts, das sie offen hat."""
        users: dict[str, str] = {}
        for mon in self.monitors:
            port = mon.open_port
            if port is not None:
                users.setdefault(port.casefold(), mon.name)
        return users

    # ------------------------------------------------------------------ Ändern

    def create(self, name: Any, port: Any = None, baud: Any = None) -> dict[str, Any]:
        """Projekt anlegen; läuft der Daemon, startet die Verbindung sofort."""
        name = validate_name(name)
        port = validate_port(port)
        baud = validate_baud(baud)
        with self._lock:
            self._check_name_free(name, None)
            self._check_port_free(port, None)
            try:
                project = self.store.create_project(name, port, baud or DEFAULT_BAUD)
            except sqlite3.IntegrityError as exc:
                raise ProjectError("name_taken", f"Ein Projekt namens {name} gibt es schon") from exc
            mon = self._add_monitor(project)
            if self._started:
                mon.start("Projekt angelegt")
        return mon.status()

    def update(self, ref: str, name: Any = None, port: Any = None, baud: Any = None) -> dict[str, Any]:
        """Name, Port oder Baudrate ändern.

        Port/Baud öffnen die Verbindung neu (neue ``connect``-Sitzung, Freigabe endet);
        eine reine Umbenennung berührt die Verbindung nicht.
        """
        name = validate_name(name) if name is not None else None
        port = validate_port(port)
        baud = validate_baud(baud)
        with self._lock:
            mon = self.get(ref)
            if name is not None:
                self._check_name_free(name, mon)
            self._check_port_free(port, mon)
            if name is not None and name != mon.name:
                try:
                    self.store.update_project(mon.project_id, name=name)
                except sqlite3.IntegrityError as exc:
                    raise ProjectError("name_taken", f"Ein Projekt namens {name} gibt es schon") from exc
                mon.name = name
            if port is not None or baud is not None:
                if self._started:
                    mon.configure(port, baud)
                else:  # Link läuft noch nicht: Monitor mit neuer Konfiguration neu bauen
                    project = self.store.update_project(mon.project_id, port=port, baud=baud)
                    assert project is not None
                    mon = self._add_monitor(project)
        return mon.status()

    def delete(self, ref: str) -> None:
        """Verbindung stoppen, Projekt samt Zeilen und Sitzungen löschen."""
        with self._lock:
            mon = self.get(ref)
            mon.close()
            del self._monitors[mon.project_id]
            self.store.delete_project(mon.project_id)
        self._publish(mon.project_id, "project_deleted", {})

    def clear(self, ref: str) -> dict[str, Any]:
        """Zeilen und Sitzungen des Projekts löschen (Antwort von ``POST …/clear``)."""
        mon = self.get(ref)
        lines, sessions = mon.clear()
        return {"cleared": {"lines": lines, "sessions": sessions}, "project": mon.status()}

    # ------------------------------------------------------------------ intern

    def _add_monitor(self, project: dict[str, Any]) -> Monitor:
        mon = Monitor(self.store, project, self._factory, self._retry_interval, self._clock)
        pid = mon.project_id
        mon.add_listener(lambda kind, payload: self._publish(pid, kind, payload))
        self._monitors[pid] = mon
        return mon

    def _check_name_free(self, name: str, own: Monitor | None) -> None:
        key = name.casefold()
        for mon in self._monitors.values():
            if mon is not own and mon.name.casefold() == key:
                raise ProjectError("name_taken", f"Ein Projekt namens {mon.name} gibt es schon")

    def _check_port_free(self, port: str | None, own: Monitor | None) -> None:
        if port is None or is_url_port(port):
            return
        key = port.casefold()
        for mon in self._monitors.values():
            if mon is not own and mon.port is not None and mon.port.casefold() == key:
                raise ProjectError("port_in_use", f"Port {port} ist schon im Projekt {mon.name} konfiguriert")

    def _publish(self, project_id: str, kind: str, payload: dict[str, Any]) -> None:
        for fn in list(self._listeners):
            try:
                fn(project_id, kind, payload)
            except Exception:
                log.exception("Listener-Fehler")


__all__ = ["ProjectError", "ProjectListener", "ProjectManager", "validate_name"]
