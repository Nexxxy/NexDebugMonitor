"""Projektverwaltung: ein gemeinsamer ``Store``, je Projekt ein ``Monitor``.

Der ``ProjectManager`` legt Projekte an, ändert und löscht sie, führt Clear aus, prüft
Namen und Port-Konflikte und verteilt die Ereignisse aller Monitore an seine Listener
als ``(project_id, kind, payload)``. ``kind`` ist ``line``, ``status``, ``cleared``,
``project_deleted`` oder ``port_taken`` (Payload ``{port, by: {id, name}}``, an das
abgebende Projekt einer Port-Übernahme). Listener werden aus dem Thread aufgerufen, in dem das Ereignis
entsteht, und dürfen nicht blockieren.

Ein Projekt ist über seine ``id`` (UUID) oder seinen ``name`` ansprechbar (ohne
Beachtung der Groß-/Kleinschreibung). Die ``id`` lässt sich beim Anlegen vorgeben
(``ensure``: idempotent) und per ``update`` ändern („umschlüsseln“): Der Monitor der
alten ``id`` wird geschlossen, Projekt, Zeilen und Sitzungen wechseln in einer
Transaktion auf die neue ``id``, ein neuer Monitor übernimmt; die Abonnenten der alten
``id`` bekommen ``project_deleted`` mit ``moved_to``.

Port entfernen (``update(clear_port=True)``): Verbindung schließen, Zustand ``no_port``,
die laufende Sitzung endet mit ``port_removed``. Port-Übernahme (``take_over``): Hat ein
anderes Projekt den Port konfiguriert, schließt es ihn (atomar im Link-Thread geprüft:
nicht während einer Freigabe), dann wechselt die Konfiguration beider Projekte in einer
Transaktion, die Sitzung des abgebenden Projekts endet mit ``port_taken``, seine
Abonnenten bekommen das Ereignis ``port_taken``, zuletzt öffnet das neue Projekt den
Port. Scheitert die Transaktion, öffnet das abgebende Projekt seinen
Port wieder. Alles läuft unter der Manager-Sperre.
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

from .link import RELEASED, LinkError, SerialFactory, open_serial
from .monitor import Monitor
from .projectfile import canonical_uuid
from .store import DEFAULT_BAUD, END_PORT_REMOVED, END_PORT_TAKEN, Store

log = logging.getLogger(__name__)

ProjectListener = Callable[[str, str, dict[str, Any]], None]

NAME_MAX = 40


class ProjectError(Exception):
    """Fehler der Projektverwaltung mit API-Fehlercode.

    ``code`` ist ``invalid_param``, ``not_found``, ``name_taken``, ``id_taken``,
    ``port_in_use`` oder ``port_released``. ``details`` sind zusätzliche Felder des
    Fehlerobjekts (``held_by`` bei ``port_in_use``/``port_released``).
    """

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


# ---------------------------------------------------------------------- Prüfungen


def validate_name(name: Any) -> str:
    """Projektname prüfen; liefert ihn ohne umgebenden Leerraum."""
    if not isinstance(name, str):
        raise ProjectError("invalid_param", "name must be a string")
    name = name.strip()
    if not name:
        raise ProjectError("invalid_param", "name must not be empty")
    if len(name) > NAME_MAX:
        raise ProjectError("invalid_param", f"name must be at most {NAME_MAX} characters long")
    if any(unicodedata.category(c) == "Cc" for c in name):
        raise ProjectError("invalid_param", "name must not contain control characters")
    if _looks_like_uuid(name):
        raise ProjectError("invalid_param", "name must not look like a UUID")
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
            "invalid_param", "id must be a UUID in canonical form (8-4-4-4-12 hex digits)"
        )
    return pid


def validate_port(port: Any) -> str | None:
    if port is None:
        return None
    if not isinstance(port, str) or not port.strip():
        raise ProjectError("invalid_param", "port must not be empty")
    return port.strip()


def validate_baud(baud: Any) -> int | None:
    if baud is None:
        return None
    if isinstance(baud, bool) or not isinstance(baud, int) or baud <= 0:
        raise ProjectError("invalid_param", "baud must be a positive integer")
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
        raise ProjectError("not_found", f"Project {ref} does not exist")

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

    def create(
        self, name: Any, port: Any = None, baud: Any = None, project_id: Any = None, take_over: bool = False
    ) -> dict[str, Any]:
        """Projekt anlegen; läuft der Daemon, startet die Verbindung sofort.

        ``project_id`` gibt die ``id`` vor (sonst neue UUID4); gibt es sie schon:
        ``ProjectError(id_taken)``. Idempotentes Anlegen: ``ensure``. ``take_over``
        übernimmt den Port von dem Projekt, das ihn konfiguriert hat. Ergebnis: ``Project``
        plus ``taken_from``.
        """
        status, _created = self._create(name, port, baud, project_id, existing_ok=False, take_over=take_over)
        return status

    def ensure(
        self, project_id: Any, name: Any, port: Any = None, baud: Any = None, take_over: bool = False
    ) -> tuple[dict[str, Any], bool]:
        """Projekt mit dieser ``id`` sicherstellen: ``(Project plus taken_from, angelegt)``.

        Gibt es die ``id`` schon, bleibt das Projekt unverändert (``angelegt`` ist
        ``False``, auch ``take_over`` wirkt nicht); die übrigen Felder werden trotzdem
        geprüft.
        """
        if project_id is None:
            raise ProjectError("invalid_param", "id is missing")
        return self._create(name, port, baud, project_id, existing_ok=True, take_over=take_over)

    def update(
        self,
        ref: str,
        name: Any = None,
        port: Any = None,
        baud: Any = None,
        project_id: Any = None,
        clear_port: bool = False,
        take_over: bool = False,
    ) -> dict[str, Any]:
        """Name, Port, Baudrate oder ``id`` ändern, Port entfernen bzw. übernehmen.

        Port/Baud öffnen die Verbindung neu (neue ``connect``-Sitzung, Freigabe endet);
        eine reine Umbenennung berührt die Verbindung nicht. ``clear_port`` entfernt den
        Port (``no_port``, Sitzung endet mit ``port_removed``). Eine neue ``id`` schlüsselt
        das Projekt um (``_rekey``); die übrigen Felder desselben Aufrufs gelten mit.
        Ergebnis: ``Project`` plus ``taken_from``.
        """
        name = validate_name(name) if name is not None else None
        port = validate_port(port)
        baud = validate_baud(baud)
        new_id = validate_project_id(project_id)
        if clear_port and port is not None:
            raise ProjectError("invalid_param", "port cannot be set and removed at the same time")
        with self._lock:
            mon = self.get(ref)
            if name is not None:
                self._check_name_free(name, mon)
            holder = self._port_holder(port, mon, take_over)
            rekey = new_id is not None and new_id != mon.project_id
            if rekey and new_id in self._monitors:
                other = self._monitors[new_id]
                raise ProjectError("id_taken", f"The id {new_id} already belongs to project {other.name}")
            clear_port = clear_port and mon.port is not None  # ohne Port: nichts zu entfernen
            if rekey:
                assert new_id is not None
                old_id: str | None = mon.project_id
                status = self._rekey(mon, new_id, name, port, baud, clear_port, holder)
            else:
                old_id = None
                status = self._update_in_place(mon, name, port, baud, clear_port, holder)
        if old_id is not None:
            self._publish(old_id, "project_deleted", {"moved_to": new_id})
        return status

    def _update_in_place(
        self,
        mon: Monitor,
        name: str | None,
        port: str | None,
        baud: int | None,
        clear_port: bool,
        holder: Monitor | None,
    ) -> dict[str, Any]:
        """Name, Port, Baudrate ändern, Port entfernen/übernehmen (unter ``self._lock``, geprüft)."""
        if name is not None and name != mon.name:
            try:
                self.store.update_project(mon.project_id, name=name)
            except sqlite3.IntegrityError as exc:
                raise ProjectError("name_taken", f"A project named {name} already exists") from exc
            mon.name = name
        if port is None and baud is None and not clear_port:
            return _with_taken_from(mon.status(), None)
        holder_port = self._detach_holder(holder, mon.name) if holder is not None else None
        try:
            project = self.store.update_project(
                mon.project_id, port=port, baud=baud, clear_port=clear_port, take_port_from=_id_of(holder)
            )
        except BaseException:
            if holder is not None:
                self._restore_holder(holder, holder_port)
            raise
        assert project is not None
        if holder is not None:
            self._finish_holder(holder, holder_port, _ref(mon))
        if not self._started:  # Link läuft noch nicht: Monitor mit neuer Konfiguration neu bauen
            if clear_port:
                self.store.end_session(mon.project_id, END_PORT_REMOVED)
            mon = self._add_monitor(project)
        elif clear_port:
            mon.drop_port(baud=baud)
            mon.end_session(END_PORT_REMOVED)
        else:
            mon.apply_config(port, baud, _taken_note(port, holder))
        return _with_taken_from(mon.status(), holder)

    def _rekey(
        self,
        mon: Monitor,
        new_id: str,
        name: str | None,
        port: str | None,
        baud: int | None,
        clear_port: bool,
        holder: Monitor | None,
    ) -> dict[str, Any]:
        """Projekt auf ``new_id`` umschlüsseln (unter ``self._lock``, alles geprüft).

        Erst den Monitor schließen (danach entstehen keine Zeilen unter der alten ``id``
        mehr), dann Projekt, Zeilen und Sitzungen in einer Transaktion umstellen, zuletzt
        einen Monitor unter der neuen ``id`` an derselben Stelle der Reihenfolge einsetzen.
        Läuft der Daemon, öffnet er die Verbindung neu (neue ``connect``-Sitzung).
        Scheitert die Transaktion, läuft das Projekt unter der alten ``id`` weiter (und ein
        abgebendes Projekt mit seinem Port).
        """
        old_id = mon.project_id
        holder_port = self._detach_holder(holder, name or mon.name) if holder is not None else None
        mon.close()
        try:
            project = self.store.rekey_project(
                old_id, new_id, name=name, port=port, baud=baud, clear_port=clear_port,
                take_port_from=_id_of(holder),
            )
        except BaseException as exc:
            self._reopen(old_id, "Project ID not changed")
            if holder is not None:
                self._restore_holder(holder, holder_port)
            if not isinstance(exc, sqlite3.IntegrityError):
                raise
            if "projects.name" in str(exc):
                raise ProjectError("name_taken", f"A project named {name} already exists") from exc
            raise ProjectError("id_taken", f"The id {new_id} is already taken") from exc
        if project is None:  # kann unter der Sperre nicht passieren
            del self._monitors[old_id]
            raise ProjectError("not_found", f"Project {old_id} does not exist")
        if holder is not None:
            self._finish_holder(holder, holder_port, {"id": new_id, "name": project["name"]})
        if clear_port:
            self.store.end_session(new_id, END_PORT_REMOVED)
        new = self._make_monitor(project)
        self._monitors = {
            (new_id if pid == old_id else pid): (new if pid == old_id else m)
            for pid, m in self._monitors.items()
        }
        if self._started:
            note = _taken_note(port, holder)
            if note is not None:
                new.note(note)
            new.start(f"Project ID changed (was {old_id})")
        return _with_taken_from(new.status(), holder)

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
        self, name: Any, port: Any, baud: Any, project_id: Any, existing_ok: bool, take_over: bool = False
    ) -> tuple[dict[str, Any], bool]:
        name = validate_name(name)
        port = validate_port(port)
        baud = validate_baud(baud)
        pid = validate_project_id(project_id)
        with self._lock:
            if pid is not None and pid in self._monitors:
                existing = self._monitors[pid]
                if existing_ok:  # POST ändert nie ein vorhandenes Projekt, auch kein take_over
                    return _with_taken_from(existing.status(), None), False
                raise ProjectError("id_taken", f"The id {pid} already belongs to project {existing.name}")
            self._check_name_free(name, None, wanted_id=pid)
            holder = self._port_holder(port, None, take_over)
            holder_port = self._detach_holder(holder, name) if holder is not None else None
            try:
                project = self.store.create_project(
                    name, port, baud or DEFAULT_BAUD, pid, take_port_from=_id_of(holder)
                )
            except BaseException as exc:
                if holder is not None:
                    self._restore_holder(holder, holder_port)
                if isinstance(exc, sqlite3.IntegrityError):
                    raise ProjectError("name_taken", f"A project named {name} already exists") from exc
                raise
            if holder is not None:
                self._finish_holder(holder, holder_port, {"id": project["id"], "name": project["name"]})
            mon = self._add_monitor(project)
            if self._started:
                note = _taken_note(port, holder)
                if note is not None:
                    mon.note(note)
                mon.start("Project created")
            status = _with_taken_from(mon.status(), holder)
        return status, True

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
                message = f"A project named {mon.name} already exists"
                if wanted_id is not None:
                    message += (
                        f" (id {mon.project_id}) — to move it to the id {wanted_id}:"
                        f' PATCH /api/projects/{mon.project_id} with {{"id": "{wanted_id}"}}'
                    )
                raise ProjectError("name_taken", message)

    def _port_holder(self, port: str | None, own: Monitor | None, take_over: bool) -> Monitor | None:
        """Anderes Projekt, das ``port`` konfiguriert hat (unter ``self._lock``), sonst ``None``.

        Ohne ``take_over`` ist ein solches Projekt ein Konflikt (``port_in_use``); mit
        ``take_over`` ist es der Abgebende, außer es hat den Port gerade freigegeben
        (``port_released``). URL-Ports sind ausgenommen.
        """
        if port is None or is_url_port(port):
            return None
        key = port.casefold()
        for mon in self._monitors.values():
            if mon is not own and mon.port is not None and mon.port.casefold() == key:
                if not take_over:
                    raise ProjectError(
                        "port_in_use",
                        f'Port {port} is already configured in project {mon.name} — take it over with'
                        f' "take_over": true',
                        {"held_by": _ref(mon)},
                    )
                if mon.state == RELEASED:
                    raise _released_error(mon)
                return mon
        return None

    def _detach_holder(self, holder: Monitor, new_name: str) -> str | None:
        """Abgebendes Projekt schließt seinen Port (unter ``self._lock``); liefert den Port.

        Läuft der Daemon, prüft der Link-Thread atomar, dass keine Freigabe läuft.
        """
        port = holder.port
        if self._started:
            try:
                holder.drop_port(f"Port {port} handed over to project {new_name}", refuse_released=True)
            except LinkError as exc:
                if exc.code == "port_released":
                    raise _released_error(holder) from exc
                raise
        return port

    def _restore_holder(self, holder: Monitor, port: str | None) -> None:
        """Transaktion gescheitert: das abgebende Projekt öffnet seinen Port wieder."""
        if not self._started or port is None:
            return
        try:
            holder.apply_config(port, note=f"Port takeover failed, port {port} reopened")
        except Exception:
            log.exception("Could not reopen port %s of project %s", port, holder.name)

    def _finish_holder(self, holder: Monitor, port: str | None, by: dict[str, str]) -> None:
        """Nach der Transaktion: Sitzung des abgebenden Projekts endet mit ``port_taken``.

        Danach geht das Ereignis ``port_taken`` (``{port, by}``) an die Abonnenten des
        abgebenden Projekts — nach dessen „handed over“-Zeile und ``status`` (``no_port``),
        die ``_detach_holder`` schon erzeugt hat.
        """
        holder.end_session(END_PORT_TAKEN)
        if not self._started:  # Link läuft nicht: Monitor ohne Port neu bauen
            project = self.store.get_project(holder.project_id)
            if project is not None:
                self._add_monitor(project)
        self._publish(holder.project_id, "port_taken", {"port": port, "by": dict(by)})

    def _publish(self, project_id: str, kind: str, payload: dict[str, Any]) -> None:
        for fn in list(self._listeners):
            try:
                fn(project_id, kind, payload)
            except Exception:
                log.exception("Listener error")


def _ref(mon: Monitor) -> dict[str, str]:
    return {"id": mon.project_id, "name": mon.name}


def _id_of(mon: Monitor | None) -> str | None:
    return mon.project_id if mon is not None else None


def _released_error(holder: Monitor) -> ProjectError:
    return ProjectError(
        "port_released",
        f"Port {holder.port} of project {holder.name} is currently released (e.g. flashing)"
        " — try again once it is acquired again",
        {"held_by": _ref(holder)},
    )


def _taken_note(port: str | None, holder: Monitor | None) -> str | None:
    """system-Zeile des übernehmenden Projekts."""
    return f"Port {port} taken over from project {holder.name}" if holder is not None else None


def _with_taken_from(status: dict[str, Any], holder: Monitor | None) -> dict[str, Any]:
    """Antwort von POST/PATCH: ``Project`` plus ``taken_from`` (``{id, name}`` oder ``None``)."""
    status["taken_from"] = _ref(holder) if holder is not None else None
    return status


__all__ = ["ProjectError", "ProjectListener", "ProjectManager", "validate_name", "validate_project_id"]
