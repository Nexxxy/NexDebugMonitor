"""Projektverwaltung: ein gemeinsamer ``Store``, je Projekt ein ``Monitor``.

Der ``ProjectManager`` legt Projekte an, ändert und löscht sie, führt Clear aus, prüft
Namen und Port-Konflikte und verteilt die Ereignisse aller Monitore an seine Listener
als ``(project_id, kind, payload)``. ``kind`` ist ``line``, ``status``, ``cleared`` oder
``project_deleted``. Listener werden aus dem Thread aufgerufen, in dem das Ereignis
entsteht, und dürfen nicht blockieren.

Ein Projekt ist über seine ``id`` (UUID) oder seinen ``name`` ansprechbar (ohne
Beachtung der Groß-/Kleinschreibung). Die ``id`` lässt sich beim Anlegen vorgeben
(``ensure``: idempotent) und per ``update`` ändern („umschlüsseln“): Der Monitor der
alten ``id`` wird geschlossen, Projekt, Zeilen und Sitzungen wechseln in einer
Transaktion auf die neue ``id``, ein neuer Monitor übernimmt; die Abonnenten der alten
``id`` bekommen ``project_deleted`` mit ``moved_to``.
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
from .projectfile import canonical_uuid
from .store import DEFAULT_BAUD, Store

log = logging.getLogger(__name__)

ProjectListener = Callable[[str, str, dict[str, Any]], None]

NAME_MAX = 40


class ProjectError(Exception):
    """Fehler der Projektverwaltung mit API-Fehlercode.

    ``code`` ist ``invalid_param``, ``not_found``, ``name_taken``, ``id_taken`` oder
    ``port_in_use``.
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


def validate_project_id(project_id: Any) -> str | None:
    """Projekt-``id``: kanonische UUID (36 Zeichen) → kleingeschrieben; ``None`` bleibt ``None``."""
    if project_id is None:
        return None
    pid = canonical_uuid(project_id)
    if pid is None:
        raise ProjectError(
            "invalid_param", "id muss eine UUID in kanonischer Form sein (8-4-4-4-12 Hex-Ziffern)"
        )
    return pid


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

    def create(self, name: Any, port: Any = None, baud: Any = None, project_id: Any = None) -> dict[str, Any]:
        """Projekt anlegen; läuft der Daemon, startet die Verbindung sofort.

        ``project_id`` gibt die ``id`` vor (sonst neue UUID4); gibt es sie schon:
        ``ProjectError(id_taken)``. Idempotentes Anlegen: ``ensure``.
        """
        status, _created = self._create(name, port, baud, project_id, existing_ok=False)
        return status

    def ensure(
        self, project_id: Any, name: Any, port: Any = None, baud: Any = None
    ) -> tuple[dict[str, Any], bool]:
        """Projekt mit dieser ``id`` sicherstellen: ``(Project, angelegt)``.

        Gibt es die ``id`` schon, bleibt das Projekt unverändert (``angelegt`` ist
        ``False``); die übrigen Felder werden trotzdem geprüft.
        """
        if project_id is None:
            raise ProjectError("invalid_param", "id fehlt")
        return self._create(name, port, baud, project_id, existing_ok=True)

    def update(
        self, ref: str, name: Any = None, port: Any = None, baud: Any = None, project_id: Any = None
    ) -> dict[str, Any]:
        """Name, Port, Baudrate oder ``id`` ändern.

        Port/Baud öffnen die Verbindung neu (neue ``connect``-Sitzung, Freigabe endet);
        eine reine Umbenennung berührt die Verbindung nicht. Eine neue ``id`` schlüsselt
        das Projekt um (``_rekey``); Name/Port/Baud desselben Aufrufs gelten mit.
        """
        name = validate_name(name) if name is not None else None
        port = validate_port(port)
        baud = validate_baud(baud)
        new_id = validate_project_id(project_id)
        with self._lock:
            mon = self.get(ref)
            if name is not None:
                self._check_name_free(name, mon)
            self._check_port_free(port, mon)
            if new_id is not None and new_id != mon.project_id:
                if new_id in self._monitors:
                    other = self._monitors[new_id]
                    raise ProjectError("id_taken", f"Die id {new_id} hat schon das Projekt {other.name}")
                old_id = mon.project_id
                status = self._rekey(mon, new_id, name, port, baud)
            else:
                old_id = None
                status = self._update_in_place(mon, name, port, baud)
        if old_id is not None:
            self._publish(old_id, "project_deleted", {"moved_to": new_id})
        return status

    def _update_in_place(
        self, mon: Monitor, name: str | None, port: str | None, baud: int | None
    ) -> dict[str, Any]:
        """Name, Port, Baudrate ändern (unter ``self._lock``, alles geprüft)."""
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

    def _rekey(
        self, mon: Monitor, new_id: str, name: str | None, port: str | None, baud: int | None
    ) -> dict[str, Any]:
        """Projekt auf ``new_id`` umschlüsseln (unter ``self._lock``, alles geprüft).

        Erst den Monitor schließen (danach entstehen keine Zeilen unter der alten ``id``
        mehr), dann Projekt, Zeilen und Sitzungen in einer Transaktion umstellen, zuletzt
        einen Monitor unter der neuen ``id`` an derselben Stelle der Reihenfolge einsetzen.
        Läuft der Daemon, öffnet er die Verbindung neu (neue ``connect``-Sitzung).
        Scheitert die Transaktion, läuft das Projekt unter der alten ``id`` weiter.
        """
        old_id = mon.project_id
        mon.close()
        try:
            project = self.store.rekey_project(old_id, new_id, name=name, port=port, baud=baud)
        except sqlite3.IntegrityError as exc:
            self._reopen(old_id, "Projekt-ID nicht geändert")
            if "projects.name" in str(exc):
                raise ProjectError("name_taken", f"Ein Projekt namens {name} gibt es schon") from exc
            raise ProjectError("id_taken", f"Die id {new_id} ist schon vergeben") from exc
        if project is None:  # kann unter der Sperre nicht passieren
            del self._monitors[old_id]
            raise ProjectError("not_found", f"Projekt {old_id} gibt es nicht")
        new = self._make_monitor(project)
        self._monitors = {
            (new_id if pid == old_id else pid): (new if pid == old_id else m)
            for pid, m in self._monitors.items()
        }
        if self._started:
            new.start(f"Projekt-ID geändert (war {old_id})")
        return new.status()

    def _reopen(self, project_id: str, note: str) -> None:
        """Monitor eines Projekts neu aufbauen (gleiche Stelle) und ggf. starten."""
        project = self.store.get_project(project_id)
        if project is None:
            self._monitors.pop(project_id, None)
            return
        mon = self._add_monitor(project)
        if self._started:
            mon.start(note)

    def _create(
        self, name: Any, port: Any, baud: Any, project_id: Any, existing_ok: bool
    ) -> tuple[dict[str, Any], bool]:
        name = validate_name(name)
        port = validate_port(port)
        baud = validate_baud(baud)
        pid = validate_project_id(project_id)
        with self._lock:
            if pid is not None and pid in self._monitors:
                existing = self._monitors[pid]
                if existing_ok:
                    return existing.status(), False
                raise ProjectError("id_taken", f"Die id {pid} hat schon das Projekt {existing.name}")
            self._check_name_free(name, None, wanted_id=pid)
            self._check_port_free(port, None)
            try:
                project = self.store.create_project(name, port, baud or DEFAULT_BAUD, pid)
            except sqlite3.IntegrityError as exc:
                raise ProjectError("name_taken", f"Ein Projekt namens {name} gibt es schon") from exc
            mon = self._add_monitor(project)
            if self._started:
                mon.start("Projekt angelegt")
        return mon.status(), True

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

    def _make_monitor(self, project: dict[str, Any]) -> Monitor:
        mon = Monitor(self.store, project, self._factory, self._retry_interval, self._clock)
        pid = mon.project_id
        mon.add_listener(lambda kind, payload: self._publish(pid, kind, payload))
        return mon

    def _add_monitor(self, project: dict[str, Any]) -> Monitor:
        """Monitor bauen und eintragen (vorhandene ``id``: an derselben Stelle ersetzen)."""
        mon = self._make_monitor(project)
        self._monitors[mon.project_id] = mon
        return mon

    def _check_name_free(self, name: str, own: Monitor | None, wanted_id: str | None = None) -> None:
        key = name.casefold()
        for mon in self._monitors.values():
            if mon is not own and mon.name.casefold() == key:
                message = f"Ein Projekt namens {mon.name} gibt es schon"
                if wanted_id is not None:
                    message += (
                        f" (id {mon.project_id}) — um es unter der id {wanted_id} zu führen:"
                        f' PATCH /api/projects/{mon.project_id} mit {{"id": "{wanted_id}"}}'
                    )
                raise ProjectError("name_taken", message)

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


__all__ = ["ProjectError", "ProjectListener", "ProjectManager", "validate_name", "validate_project_id"]
