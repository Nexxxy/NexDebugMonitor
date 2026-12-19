"""Projektverwaltung: ein gemeinsamer ``Store``, je Projekt ein ``Monitor``, je Port eine ``Connection``.

Der ``ProjectManager`` legt Projekte an, ändert und löscht sie, führt Clear aus, prüft
Namen und verteilt die Ereignisse aller Monitore an seine Listener als
``(project_id, kind, payload)``. ``kind`` ist ``line``, ``status``, ``cleared``,
``lines_moved`` oder ``project_deleted``. Listener werden aus dem Thread aufgerufen, in
dem das Ereignis entsteht, und dürfen nicht blockieren.

Ein Projekt ist über seine ``id`` (UUID) oder seinen ``name`` ansprechbar (ohne
Beachtung der Groß-/Kleinschreibung). Das System-Projekt ``Unknown`` hat immer einen
Monitor, nie einen Port; ``PATCH``/``DELETE`` darauf sind ``system_project``.

Verbindungen (spec_rest_geraete): Läuft der Daemon, gibt es je **festem** Port (mindestens
ein Projekt legt ihn fest, ``Monitor.port``) und je **automatischem** Port (``_auto``, vom
Port-Wächter) genau eine ``Connection`` (Vergleich ohne Beachtung der Schreibweise,
URL-Ports eingeschlossen). Anlegen, Ändern und Löschen öffnen bzw. schließen sie nach
Bedarf (``_sync_connections`` über die Vereinigung beider).

Port-Wächter (``poll_ports``, Thread ``dbgmon-portwatch``, nur mit ``port_scanner``): liest
jede Sekunde die Port-Liste mit USB-Kennung; ein neuer Port eines bekannten Board-Chips
kommt nach ``_auto`` — außer, solange eine Verbindung ``released``/``flashing``/
``identifying`` ist oder ein Daemon-Flash läuft (Pause). Fehlt ein automatischer Port,
verlässt er ``_auto`` (nicht in den genannten Zuständen); legt ihn kein Projekt fest, meldet
der Link vorher das Verschwinden genau einmal (``Link.vanished``), dann schließt
``_sync_connections`` die Verbindung. Ohne Scanner läuft kein Wächter (Tests, eingebettete
Nutzung) — nur ``dbgmon serve`` übergibt den System-Scanner.

Wirksamer Port eines Projekts (``project_connection``): der feste Port, sonst der Port der
zuletzt diesem Projekt zugeordneten Verbindung, sonst der einer Freigabe, die das Projekt
angefordert hat und die noch läuft (``_lease_owner``). ``Monitor.status``, ``send``/``reset``,
``release``/``acquire``/``flash`` per Projekt nutzen ihn.

``identify``, ``assign`` und ``dismiss`` wirken je Port auf
eine Verbindung (``/api/connections/*``); ``put_device``/``delete_device`` ändern Geräte
(``/api/devices/{mac}``) und lassen Verbindungen mit dieser MAC sofort dem Store folgen.
Ein Gerät kann für mehrere Projekte eingetragen sein; ``device_owned_error`` baut den
409 für eine neue Kombination ohne ``force``.

**Baudrate-Regel** (``connection_baud``): Eine zugeordnete Verbindung läuft mit der
``baud`` ihres Projekts, sonst mit der des Projekts, das den Port zuletzt eingetragen
oder geändert hat (Anlegen, ``PATCH`` mit ``port``/``baud``). Diese „letzte Änderung“
merkt sich der Manager nur im Speicher; nach einem Daemon-Start gilt das älteste
Projekt (nach ``created``), das den Port einträgt.

Threads und Sperren: ``_lock`` (RLock) serialisiert die Verwaltungsoperationen der
API-Threads und des Port-Wächters. Die Tabellen ``_monitors``, ``_connections``, ``_auto``
und ``_lease_owner`` werden nur unter ``_lock`` und nur durch Ersetzen geändert
(copy-on-write); gelesen werden sie ohne Sperre — so
können Link-Threads in ihren Callbacks Monitore und Verbindungen finden, ohne je
``_lock`` zu brauchen (API-Threads warten unter ``_lock`` auf Link-Futures).
Reihenfolge der Sperren: Manager → Verbindung(en, nach Port sortiert) → Monitor → Store.
Clear, Umschlüsseln und Löschen halten die Sperren aller Verbindungen, damit keine
Zeile in einen gelöschten bzw. umgehängten Verlauf fällt.
Die Freigabe mit Flash-Schutz identifiziert das Board ohne Sperre (das dauert Sekunden)
und prüft, ordnet zu und gibt danach unter ``_lock`` und der Verbindungs-Sperre frei
(``_release_protected``).

Daemon-Flash (spec_rest_flash, ``flash``): dieselben Runden des Flash-Schutzes
(``_flash_protected_rounds``), aber ``Link.flash_begin`` statt der Freigabe; Registry und
Hintergrund-Thread je Job stehen in ``flashjobs.FlashJobs``. Solange ein Port geflasht
wird, sind alle Operationen, die ihn anfassen würden (``release``, ``acquire``,
``identify``, ``assign``, Port-/Baud-Änderung, Löschen eines Projekts mit diesem Port),
409 ``port_flashing``; ``sync_baud`` wartet bis nach dem Flash. ``stop`` bricht laufende
Flashs ab.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from .connection import (
    BUFFER_LINES,
    BUFFER_SECONDS,
    BY_SELECT,
    COMMAND_TIMEOUT_S,
    ID_KNOWN,
    IDENTIFY_TIMEOUT_S,
    Connection,
)
from .errors import ProjectError
from .flash import (
    DEFAULT_RUNNER,
    DEFAULT_TIMEOUT_S,
    FlashError,
    FlashJob,
    FlashRequest,
    FlashRunner,
    after_mode,
    parse_request,
)
from .flashjobs import AfterMode, FlashJobs, FlashRun, new_job_id, start_text
from .identify import DEFAULT_READER, MacReader, normalize_mac
from .link import FLASHING, IDENTIFYING, RELEASED, PortLister, SerialFactory, open_serial, system_ports
from .monitor import CLEARED_TEXT, Monitor
from .portwatch import WATCH_INTERVAL_S, IgnoreList, PortInfo, PortScanner, is_board_port
from .projectfile import canonical_uuid
from .store import DEFAULT_BAUD, END_PORT_REMOVED, KEEP, UNKNOWN_ID, UNKNOWN_NAME, Store, iso, now_local

log = logging.getLogger(__name__)

ProjectListener = Callable[[str, str, dict[str, Any]], None]

NAME_MAX = 40
LABEL_MAX = 40

# Antwort von release, wenn kein Projekt den Port einträgt
_NOT_RELEASED: dict[str, Any] = {
    "released": False, "project": None, "port": None, "mac": None, "forced": False, "status": None,
}
# Runden der Freigabe mit Flash-Schutz (neu, wenn dazwischen ein anderes Identifizieren begann)
_RELEASE_ROUNDS = 3
# Zustände, in denen ein Werkzeug den Port hat: der Port-Wächter öffnet dann nichts Neues und
# schließt eine automatische Verbindung in diesem Zustand nie
_BUSY_STATES = frozenset({RELEASED, FLASHING, IDENTIFYING})
WATCH_JOIN_S = 5.0


class _Retry(Exception):
    """Daemon-Flash mit Schutz: gerade läuft ein anderes Ermitteln — neue Runde."""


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


def validate_mac(mac: Any) -> str:
    """MAC in jedem Eingabeformat (spec_rest_geraete#Identität) → ``aa:bb:cc:dd:ee:ff``."""
    try:
        return normalize_mac(mac)
    except ValueError as exc:
        raise ProjectError("invalid_param", str(exc)) from exc


def validate_label(label: Any) -> Any:
    """Label eines Geräts: Text mit 0–40 Zeichen, ``None`` (löschen) oder ``KEEP``."""
    if label is KEEP or label is None:
        return label
    if not isinstance(label, str):
        raise ProjectError("invalid_param", "label must be a string or null")
    if len(label) > LABEL_MAX:
        raise ProjectError("invalid_param", f"label must be at most {LABEL_MAX} characters long")
    return label


def _key(port: str) -> str:
    return port.casefold()


def _project_ids(device: dict[str, Any] | None) -> list[str]:
    """Projekte, für die ein Gerät eingetragen ist, das letzte zuerst (ohne Gerät: leer)."""
    return [e["project_id"] for e in device["projects"]] if device is not None else []


# ---------------------------------------------------------------------- Manager


class ProjectManager:
    def __init__(
        self,
        store: Store,
        serial_factory: SerialFactory = open_serial,
        retry_interval: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        port_lister: PortLister = system_ports,
        mac_reader: MacReader = DEFAULT_READER,
        buffer_seconds: float = BUFFER_SECONDS,
        buffer_lines: int = BUFFER_LINES,
        flash_runner: FlashRunner = DEFAULT_RUNNER,
        flash_after: AfterMode = after_mode,
        flash_timeout_s: float = DEFAULT_TIMEOUT_S,
        port_scanner: PortScanner | None = None,
        ignore_ports: IgnoreList | None = None,
        watch_interval: float = WATCH_INTERVAL_S,
    ):
        """``port_scanner``: Port-Liste mit USB-Kennung für den Port-Wächter; ``None`` (Standard)
        heißt kein Wächter — nur feste Ports. ``ignore_ports`` öffnet der Wächter nie."""
        self.store = store
        self._scanner = port_scanner
        self._ignore = ignore_ports or IgnoreList()
        self._watch_interval = watch_interval
        self._watch_stop = threading.Event()
        self._watch_thread: threading.Thread | None = None
        self._auto: dict[str, str] = {}  # automatischer Port (casefold) -> Name laut Port-Liste
        self._lease_owner: dict[str, str] = {}  # Port (casefold) -> Projekt, das ihn freigeben ließ
        self._flash = FlashJobs(self, flash_runner, flash_after, flash_timeout_s)
        self._factory = serial_factory
        self._retry_interval = retry_interval
        self._clock = clock
        self._port_lister = port_lister
        self._mac_reader = mac_reader
        self._buffer_seconds = buffer_seconds
        self._buffer_lines = buffer_lines
        self._lock = threading.RLock()
        self._monitors: dict[str, Monitor] = {}  # id -> Monitor: Unknown zuerst, dann nach created
        self._connections: dict[str, Connection] = {}  # Port (casefold) -> Verbindung
        self._baud_source: dict[str, str] = {}  # Port (casefold) -> Projekt, das ihn zuletzt änderte
        self._listeners: list[ProjectListener] = []
        self._started = False
        monitors: dict[str, Monitor] = {}
        for project in store.list_projects():
            mon = self._make_monitor(project)
            monitors[mon.project_id] = mon
            if mon.port is not None:
                self._baud_source.setdefault(_key(mon.port), mon.project_id)  # das älteste
        self._monitors = monitors

    # ------------------------------------------------------------------ Lebenszyklus

    def start(self) -> None:
        """Verbindungen öffnen (Daemonstart); später nötige öffnen sofort."""
        with self._lock:
            if self._started:
                return
            self._started = True
            self._flash.reset()
            for mon in self.monitors:
                if not mon.system:
                    mon.note(f"Daemon started, {mon.config_text()}")
            self._sync_connections()
            if self._scanner is not None:
                self._watch_stop.clear()
                self._watch_thread = threading.Thread(
                    target=self._watch, name="dbgmon-portwatch", daemon=True
                )
                self._watch_thread.start()

    def stop(self) -> None:
        """Port-Wächter beenden, laufende Flashs abbrechen (kurz auf sie warten), alle
        Verbindungen schließen."""
        self._watch_stop.set()
        thread, self._watch_thread = self._watch_thread, None
        if thread is not None:
            thread.join(WATCH_JOIN_S)  # ohne _lock: poll_ports braucht ihn
        self._flash.stop()
        with self._lock:
            self._started = False
            conns = list(self._connections.values())
            self._connections = {}
            self._auto = {}
            self._lease_owner = {}
        for conn in conns:
            conn.stop()

    @property
    def auto_ports(self) -> bool:
        """Läuft (bzw. liefe nach ``start``) der Port-Wächter?"""
        return self._scanner is not None

    def is_auto_port(self, info: PortInfo) -> bool:
        """``GET /api/ports`` ``auto``: würde der Wächter diesen Port öffnen?"""
        return self._scanner is not None and is_board_port(info, self._ignore)

    @property
    def ignore_ports(self) -> IgnoreList:
        return self._ignore

    def _watch(self) -> None:
        """Thread des Port-Wächters: sofort, dann alle ``watch_interval`` Sekunden."""
        while not self._watch_stop.is_set():
            try:
                self.poll_ports()
            except Exception:  # der Wächter darf nicht sterben
                log.exception("Port watcher error")
            self._watch_stop.wait(self._watch_interval)

    def poll_ports(self) -> None:
        """Eine Runde des Port-Wächters: Port-Liste lesen, ``_auto`` anpassen, Verbindungen
        öffnen bzw. schließen (spec_rest_geraete#Automatische Ports (Port-Wächter)).

        Die Liste wird ohne Sperre gelesen (das dauert); unter ``_lock``: Fehlt ein Port, verlässt
        er ``_auto`` — außer seine Verbindung ist ``released``/``flashing``/``identifying``. Legt
        ihn kein Projekt fest, meldet der Link vorher das Verschwinden (``Link.vanished``, im
        Link-Thread vor dem ``stop`` aus ``_sync_connections``, also genau einmal). Neue Ports
        kommen nur dazu, solange keine Verbindung in diesen Zuständen ist und kein Flash läuft
        (ein Port, der schon eine Verbindung hat, zählt immer)."""
        scanner = self._scanner
        if scanner is None:
            return
        try:
            infos = list(scanner())
        except Exception:  # Liste nicht lesbar: nichts folgern
            log.exception("Could not list serial ports")
            return
        present: dict[str, str] = {}
        for info in infos:
            if is_board_port(info, self._ignore):
                present.setdefault(_key(info.device), info.device)
        with self._lock:
            if not self._started:
                return
            conns = self._connections
            auto = dict(self._auto)
            gone: list[Connection] = []
            for key in list(auto):
                if key in present:
                    continue
                conn = conns.get(key)
                if conn is not None and conn.link.status().state in _BUSY_STATES:
                    continue  # das Werkzeug hat den Port; später erneut prüfen
                del auto[key]
                if conn is not None and not self.projects_on_port(conn.port):
                    gone.append(conn)
            paused = self._ports_busy()
            for key, device in present.items():
                if key not in auto and (not paused or key in conns):
                    auto[key] = device
            if auto == self._auto:
                return
            for conn in gone:
                conn.link.vanished()  # vor dem stop in der Queue des Links: wird noch ausgeführt
            self._auto = auto
            self._sync_connections()

    def _ports_busy(self) -> bool:
        """Pause des Wächters: eine Verbindung ``released``/``flashing``/``identifying`` oder ein
        laufender Daemon-Flash (auch ohne Verbindung am Port)."""
        if self._flash.any_active():
            return True
        return any(c.link.status().state in _BUSY_STATES for c in self._connections.values())

    def announce_shutdown(self, reason: str) -> None:
        """Je Projekt (ohne ``Unknown``) die system-Zeile „Daemon shutting down (…)“."""
        for mon in self.monitors:
            if not mon.system:
                mon.announce_shutdown(reason)

    def add_listener(self, fn: ProjectListener) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn: ProjectListener) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    # ------------------------------------------------------------------ Abfragen (ohne Sperre)

    @property
    def monitors(self) -> list[Monitor]:
        return list(self._monitors.values())

    def projects(self) -> list[dict[str, Any]]:
        """Alle ``Project``-Objekte: ``Unknown`` zuerst, dann nach ``created``."""
        return [mon.status() for mon in self.monitors]

    def exists(self, project_id: str) -> bool:
        return project_id in self._monitors

    def monitor(self, project_id: str | None) -> Monitor | None:
        return self._monitors.get(project_id) if project_id is not None else None

    def project_ref(self, project_id: str | None) -> dict[str, str] | None:
        mon = self.monitor(project_id)
        return _ref(mon) if mon is not None else None

    def get(self, ref: str) -> Monitor:
        """Projekt über ``id`` oder ``name``; ``ProjectError(not_found)``, wenn es fehlt."""
        monitors = self._monitors
        mon = monitors.get(ref)
        if mon is not None:
            return mon
        key = ref.strip().casefold()
        for mon in monitors.values():
            if mon.project_id == key or mon.name.casefold() == key:
                return mon
        raise ProjectError("not_found", f"Project {ref} does not exist")

    def connection(self, port: str | None) -> Connection | None:
        """Verbindung des Ports (ohne Beachtung der Schreibweise), sonst ``None``."""
        return self._connections.get(_key(port)) if port else None

    def connections(self) -> list[Connection]:
        """Alle Verbindungen, nach Port sortiert."""
        return sorted(self._connections.values(), key=lambda c: c.key)

    def project_connection(self, mon: Monitor) -> Connection | None:
        """Verbindung des wirksamen Ports eines Projekts (spec_rest_geraete#Wirksamer Port eines
        Projekts): mit festem Port dessen Verbindung (``None`` vor dem Start); sonst die zuletzt
        diesem Projekt zugeordnete, sonst eine Freigabe, die das Projekt angefordert hat und die
        noch läuft (die Zuordnung kann dabei enden, wenn sich natives USB neu anmeldet)."""
        if mon.port is not None:
            return self.connection(mon.port)
        if mon.system:
            return None
        pid = mon.project_id
        best: Connection | None = None
        for conn in self._connections.values():
            if conn.assigned == pid and (best is None or conn.assigned_seq > best.assigned_seq):
                best = conn
        if best is not None:
            return best
        for key, owner in self._lease_owner.items():
            if owner == pid:
                conn = self._connections.get(key)
                if conn is not None and conn.link.status().state == RELEASED:
                    return conn
        return None

    def effective_port(self, mon: Monitor) -> str | None:
        """Wirksamer Port eines Projekts (``Project.port``), ``None`` ohne."""
        if mon.port is not None:
            return mon.port
        conn = self.project_connection(mon)
        return conn.port if conn is not None else None

    def projects_on_port(self, port: str) -> list[Monitor]:
        """Projekte, die den Port festlegen, nach ``created``."""
        key = _key(port)
        return [m for m in self.monitors if m.port is not None and _key(m.port) == key]

    def refs_on_port(self, port: str) -> list[dict[str, str]]:
        return [_ref(m) for m in self.projects_on_port(port)]

    def port_of_mac(self, mac: str) -> str | None:
        """Port, an dem das Gerät gerade identifiziert steckt."""
        for conn in self._connections.values():
            if conn.identity == ID_KNOWN and conn.mac == mac:
                return conn.port
        return None

    def connection_baud(self, conn: Connection) -> int:
        """Baudrate-Regel: zugeordnetes Projekt, sonst das, das den Port zuletzt änderte."""
        mon = self.monitor(conn.assigned) or self.monitor(self._baud_source.get(conn.key))
        if mon is None:
            on_port = self.projects_on_port(conn.port)
            mon = on_port[0] if on_port else None
        return mon.baud if mon is not None else DEFAULT_BAUD

    def port_owner(self, conn: Connection) -> Monitor | None:
        """Projekt einer Verbindung für ``release``/``acquire`` per Port: das zugeordnete,
        sonst das älteste (ohne System-Projekt), das den Port einträgt."""
        mon = self.monitor(conn.assigned)
        if mon is not None:
            return mon
        on_port = self.projects_on_port(conn.port)
        return on_port[0] if on_port else None

    # ------------------------------------------------------------------ Ereignisse

    def connection_changed(self, conn: Connection, extra: Iterable[str] = ()) -> None:
        """``status`` an alle Projekte, die eine Verbindung betrifft (festgelegt, zugeordnet,
        Freigabe angefordert, ``extra``) — aus beliebigem Thread, ohne Sperre."""
        ids = {m.project_id for m in self.projects_on_port(conn.port)}
        ids.update(p for p in (conn.assigned, self._lease_owner.get(conn.key), *extra) if p is not None)
        for mon in self.monitors:
            if mon.project_id in ids:
                mon.publish_status()

    def sync_baud(self, conn: Connection, wait: bool = True, end_release: bool = False) -> None:
        """Baudrate der Verbindung nach der Baudrate-Regel setzen (Neu-Öffnen).

        Während einer Freigabe nur mit ``end_release`` (Konfigurationsänderung); sonst gilt
        die Baudrate beim ``acquire``. ``wait=False`` (aus dem Link-Thread): nur anstoßen.
        """
        if conn is not self._connections.get(conn.key):
            return
        st = conn.link.status()
        baud = self.connection_baud(conn)
        # während flashing gilt die Baudrate beim Wiederöffnen nach dem Flash
        if st.baud == baud or st.state == FLASHING or (st.state == RELEASED and not end_release):
            return
        fut = conn.link.configure(baud=baud)
        if wait:
            fut.result(COMMAND_TIMEOUT_S)

    # ------------------------------------------------------------------ Verbindungen: Operationen

    def _conn_for(self, port: Any) -> Connection:
        if not isinstance(port, str) or not port.strip():
            raise ProjectError("invalid_param", "port is missing")
        conn = self.connection(port.strip())
        if conn is None:
            raise ProjectError("not_found", f"There is no connection for port {port}")
        return conn

    def identify(self, port: str | None, timeout_s: float = IDENTIFY_TIMEOUT_S) -> dict[str, Any]:
        """Identität der Verbindung ermitteln: ``{identified, message, connection}``."""
        conn = self._conn_for(port)
        self._refuse_flashing(conn.port)
        identified, message = conn.identify(timeout_s)
        return {"identified": identified, "message": message, "connection": conn.status()}

    def assign(self, port: str | None, project: str | None, force: bool = False) -> dict[str, Any]:
        """Verbindung einem Projekt zuordnen (Auswahl): ``Connection``."""
        conn = self._conn_for(port)
        if not isinstance(project, str) or not project.strip():
            raise ProjectError("invalid_param", "project is missing")
        mon = self.get(project)
        with self._lock:
            self._refuse_flashing(conn.port)
            conn.assign(mon.project_id, BY_SELECT, force=force)
        return conn.status()

    def dismiss(self, port: str | None) -> dict[str, Any]:
        conn = self._conn_for(port)
        conn.dismiss()
        return conn.status()

    # ------------------------------------------------------------------ Geräte

    def device_status(self, device: dict[str, Any]) -> dict[str, Any]:
        """Das ``Device``-Objekt (spec_rest_geraete) zu einem Gerät des Stores."""
        projects = []
        for entry in device["projects"]:
            ref = self.project_ref(entry["project_id"])
            if ref is not None:  # gerade gelöschtes Projekt
                projects.append({**ref, "added": entry["added"], "last_used": entry["last_used"]})
        return {
            "mac": device["mac"],
            "label": device["label"],
            "chip": device["chip"],
            "port": self.port_of_mac(device["mac"]),
            "first_seen": device["first_seen"],
            "last_seen": device["last_seen"],
            "projects": projects,
            "project": {"id": projects[0]["id"], "name": projects[0]["name"]} if projects else None,
        }

    def device_owned_error(self, mac: str, project_ids: list[str], wanted: str) -> ProjectError:
        """409 ``device_owned``: das Gerät ist für ``project_ids`` eingetragen (das letzte zuerst),
        nicht für ``wanted``. Details: ``held_by`` (letztes Projekt), ``projects``, ``mac``."""
        refs = [self.project_ref(pid) or {"id": pid, "name": pid} for pid in project_ids]
        target = (self.project_ref(wanted) or {"name": wanted})["name"]
        noun = "project" if len(refs) == 1 else "projects"
        names = ", ".join(r["name"] for r in refs)
        return ProjectError(
            "device_owned",
            f"Board {mac} is registered for {noun} {names} — not for {target}",
            {"held_by": refs[0], "projects": refs, "mac": mac},
        )

    def devices(self, project: str | None = None) -> list[dict[str, Any]]:
        """``GET /api/devices``: alle Geräte (nach letztem Projekt, dann ``mac``) bzw. die, die für
        ein Projekt eingetragen sind (nach ``mac``)."""
        pid = self.get(project).project_id if project else None
        return [self.device_status(d) for d in self.store.list_devices(pid)]

    def put_device(
        self, mac: Any, project: Any, label: Any = KEEP, force: bool = False
    ) -> tuple[dict[str, Any], bool]:
        """``PUT /api/devices/{mac}``: Gerät für ein Projekt eintragen oder sein Label ändern —
        ``(Device, Gerät angelegt)``.

        ``label``: ``KEEP`` lässt es unverändert (beim Anlegen ``null``), ``None`` löscht es.
        Ist das Gerät nur für andere Projekte eingetragen, ist das ``device_owned`` — außer
        mit ``force`` (zusätzlich eintragen; die anderen behalten es). Eine neue Kombination
        wird das letzte Projekt der MAC. Steckt das Gerät gerade identifiziert an einer
        Verbindung, folgt deren Zuordnung (``Connection.device_changed``).
        """
        mac = validate_mac(mac)
        if not isinstance(project, str) or not project.strip():
            raise ProjectError("invalid_param", "project is missing")
        label = validate_label(label)
        with self._lock:
            mon = self.get(project)
            if mon.system:
                raise ProjectError(
                    "invalid_param", f"A device cannot belong to the system project {UNKNOWN_NAME}"
                )
            pids = _project_ids(self.store.get_device(mac))
            if pids and mon.project_id not in pids and not force:
                raise self.device_owned_error(mac, pids, mon.project_id)
            device, created = self.store.upsert_device(mac, mon.project_id, label=label)
            self._device_changed(mac, *pids, mon.project_id)
            device = self.store.get_device(mac) or device  # nach einer Zuordnung (last_used)
            return self.device_status(device), created

    def delete_device(self, mac: Any, project: Any = None) -> None:
        """``DELETE /api/devices/{mac}``: mit ``project`` nur diese Kombination austragen (die
        letzte: Gerät gelöscht), sonst das Gerät ganz. Verbindungen mit dieser MAC folgen
        (``Connection.device_changed``). ``not_found``: unbekannte MAC, unbekanntes Projekt
        oder Gerät nicht für das Projekt eingetragen."""
        mac = validate_mac(mac)
        with self._lock:
            existing = self.store.get_device(mac)
            if existing is None:
                raise ProjectError("not_found", f"Device {mac} does not exist")
            pids = _project_ids(existing)
            if project:
                mon = self.get(project)
                if mon.project_id not in pids:
                    raise ProjectError(
                        "not_found", f"Device {mac} is not registered for project {mon.name}"
                    )
                self.store.delete_device(mac, mon.project_id)
            else:
                self.store.delete_device(mac)
            self._device_changed(mac, *pids)

    def _device_changed(self, mac: str, *project_ids: str | None) -> None:
        """Nach dem Ändern eines Geräts (unter ``_lock``): Verbindungen mit dieser MAC folgen dem
        Store, die betroffenen Projekte melden ihren Status (``devices`` hat sich geändert)."""
        for conn in self.connections():
            conn.device_changed(mac)
        for pid in dict.fromkeys(p for p in project_ids if p is not None):
            mon = self.monitor(pid)
            if mon is not None:
                mon.publish_status()

    def release(
        self, project: str | None, port: str | None, timeout_s: float, force_flash: bool = False
    ) -> dict[str, Any]:
        """``POST /api/port/release``: Verbindung freigeben (spec_rest_port).

        Mit Projekt (nicht ``Unknown``) greift der Flash-Schutz (``_release_protected``);
        nur mit Port (bzw. mit ``Unknown``) wird ohne Schutz freigegeben, und ``force_flash``
        hat keine Wirkung.
        """
        with self._lock:
            mon = self.get(project) if project else None
            if mon is not None and port is None:
                port = self.effective_port(mon)
                if port is None:
                    raise ProjectError(
                        "no_port_configured",
                        f"Project {mon.name} has no fixed port and no board connected — nothing to release",
                    )
            if port is None:
                raise ProjectError("invalid_param", "project (query) or port (body) is missing")
            self._refuse_flashing(port)
            if mon is None or mon.system:
                return self._release_unprotected(port, timeout_s)
        return self._release_protected(mon.project_id, port, timeout_s, force_flash)

    def _set_lease_owner(self, conn: Connection, project_id: str | None) -> None:
        """Projekt, das die Freigabe des Ports angefordert hat (unter ``_lock``; ``None``: keins)."""
        owners = {k: v for k, v in self._lease_owner.items() if k != conn.key}
        if project_id is not None:
            owners[conn.key] = project_id
        self._lease_owner = owners

    def _release_unprotected(self, port: str, timeout_s: float) -> dict[str, Any]:
        """Freigabe nur per Port (unter ``_lock``): keine Zuordnung, kein Schutz — auch für eine
        automatische Verbindung. Projekt der Antwort: ``port_owner``, sonst ``Unknown``."""
        conn = self.connection(port)
        if conn is None:
            return dict(_NOT_RELEASED)
        mac = conn.mac if conn.identity == ID_KNOWN else None
        conn.link.release(timeout_s).result(COMMAND_TIMEOUT_S)
        self._set_lease_owner(conn, None)
        affected = self.port_owner(conn) or self.monitor(UNKNOWN_ID)
        assert affected is not None
        return {
            "released": True, "project": affected.project_id, "port": conn.port, "mac": mac,
            "forced": False, "status": affected.status(),
        }

    def _release_protected(
        self, project_id: str, port: str, timeout_s: float, force_flash: bool
    ) -> dict[str, Any]:
        """Freigabe mit Flash-Schutz (Schritte 2–7 in spec_rest_port).

        Reihenfolge und Sperren:

        1. Ohne Sperre: Identität ermitteln, wenn sie ``unknown`` ist, bzw. ein laufendes
           Ermitteln abwarten (``Connection.prepare_flash``; dauert Sekunden, das Board
           startet neu). Der Link-Thread braucht dafür die Verbindungs-Sperre, und andere
           Verwaltungsoperationen sollen solange nicht an ``_lock`` hängen.
        2. Unter ``_lock`` (kein ``assign`` dazwischen) prüft und ordnet
           ``Connection.release_for_flash`` unter der Verbindungs-Sperre atomar zu
           (``device_owned``, ``force_flash`` trägt zusätzlich ein, unbekannte MAC eintragen)
           und schickt das
           Freigabe-Kommando an den Link, bevor ein anderes Kommando (etwa ein neues
           Identifizieren) dazwischenkommt. Gewartet wird außerhalb der Verbindungs-Sperre.

        Hat in der Zwischenzeit ein anderes Ermitteln begonnen oder wurde die Verbindung des
        Ports ersetzt, beginnt die Runde neu (höchstens ``_RELEASE_ROUNDS``).
        """

        def release(conn: Connection, mon: Monitor, final: bool) -> dict[str, Any] | None:
            self._refuse_flashing(conn.port)  # ein Daemon-Flash kann dazwischen begonnen haben
            result = conn.release_for_flash(project_id, force_flash, timeout_s, final=final)
            if result is None:
                return None
            self._set_lease_owner(conn, project_id)
            mac, forced = result
            return {
                "released": True, "project": mon.project_id, "port": conn.port, "mac": mac,
                "forced": forced, "status": mon.status(),
            }

        # ohne Verbindung bzw. wenn sie ständig ersetzt wurde: nichts freigegeben
        return self._flash_protected_rounds(project_id, port, release) or dict(_NOT_RELEASED)

    def _flash_protected_rounds(
        self, project_id: str, port: str, action: Callable[[Connection, Monitor, bool], Any]
    ) -> Any:
        """Runden des Flash-Schutzes (``release`` und ``flash``): ohne Sperre die Identität
        ermitteln (``prepare_flash``), dann unter ``_lock`` ``action(conn, mon, final)`` — das
        prüft, ordnet zu und schickt das Link-Kommando. ``action`` liefert ``None``, wenn
        gerade ein anderes Ermitteln läuft (neue Runde). Ergebnis: das von ``action`` bzw.
        ``None`` ohne Verbindung (oder wenn sie in jeder Runde ersetzt wurde)."""
        for round_nr in range(_RELEASE_ROUNDS):
            conn = self.connection(port)
            if conn is None:
                self.get(project_id)  # Projekt inzwischen gelöscht: not_found
                return None
            conn.prepare_flash()
            with self._lock:
                mon = self.get(project_id)
                if self.connection(port) is not conn:
                    continue
                result = action(conn, mon, round_nr == _RELEASE_ROUNDS - 1)
                if result is not None:
                    return result
        return None

    def acquire(self, project: str | None, port: str | None) -> dict[str, Any]:
        """``POST /api/port/acquire``: Freigabe beenden; Ergebnis ``Project``.

        Mit Port (Body) gilt dieser Port — auch wenn zusätzlich ``project`` angegeben ist, und
        auch für eine automatische Verbindung; das Ergebnis ist dann das angegebene Projekt,
        sonst das Projekt der Verbindung (``port_owner``, sonst ``Unknown``). Nur mit
        ``project``: dessen wirksamer Port.
        """
        with self._lock:
            mon: Monitor | None = self.get(project) if project else None
            if port:
                conn = self.connection(port)
                if conn is None:
                    raise ProjectError("not_found", f"There is no connection for port {port}")
                if mon is None:
                    mon = self.port_owner(conn) or self.monitor(UNKNOWN_ID)
            elif mon is not None:
                conn = self.project_connection(mon)
                if conn is None and mon.port is None:
                    raise ProjectError(
                        "no_port_configured", f"Project {mon.name} has no fixed port and no board connected"
                    )
            else:
                raise ProjectError("invalid_param", "project (query) or port (body) is missing")
            if conn is not None:
                self._refuse_flashing(conn.port)
                conn.link.acquire().result(COMMAND_TIMEOUT_S)
                self._set_lease_owner(conn, None)
                self.sync_baud(conn)
            assert mon is not None
            return mon.status()

    # ------------------------------------------------------------------ Daemon-Flash

    def is_flashing(self, port: str | None) -> bool:
        """Läuft am Port ein Daemon-Flash (Job reserviert bzw. Verbindung in ``flashing``)?"""
        if not port:
            return False
        if self._flash.active(port) is not None:
            return True
        conn = self.connection(port)
        return conn is not None and conn.link.status().state == FLASHING

    def _refuse_flashing(self, port: str | None) -> None:
        """409 ``port_flashing``, solange der Daemon den Port flasht (spec_rest_flash#Ablauf)."""
        if self.is_flashing(port):
            raise ProjectError("port_flashing", f"Port {port} is being flashed")

    def flash_status(self, port: str | None) -> dict[str, Any] | None:
        """``Project.flash``: der Job, der den Port gerade belegt (der Aufrufer prüft ``flashing``)."""
        job = self._flash.active(port)
        return job.to_dict() if job is not None else None

    def flash_job(self, job_id: str) -> dict[str, Any]:
        """``GET /api/flash/{job}``; ``not_found`` für unbekannte (bzw. herausgefallene) Jobs."""
        job = self._flash.get(job_id)
        if job is None:
            raise ProjectError("not_found", f"Flash job {job_id} does not exist")
        return job.to_dict()

    def flash_job_of(self, project: str) -> dict[str, Any] | None:
        """``GET /api/flash?project=``: laufender Job des Projekts, sonst sein letzter."""
        mon = self.get(project)
        job = self._flash.for_project(mon.project_id, self.effective_port(mon))
        return job.to_dict() if job is not None else None

    def flash(self, project: str | None, body: Any) -> dict[str, Any]:
        """``POST /api/flash``: Auftrag prüfen, Flash starten, ``FlashJob`` (läuft im Hintergrund).

        Semantik von Projekt und Port wie ``release`` (spec_rest_flash): mit Projekt (nicht
        ``Unknown``) und einer Verbindung am Port greift der Flash-Schutz
        (``_flash_protected_rounds`` mit ``Connection.begin_flash`` statt der Freigabe); nur
        mit Port bzw. mit ``Unknown`` ohne Schutz. Ohne Verbindung am Port (kein Projekt trägt
        ihn ein) flasht der Daemon ohne Zeilen und ohne Link.
        """
        try:
            request = parse_request(body)
        except FlashError as exc:
            raise ProjectError(exc.code, exc.message) from exc
        port = request.port
        with self._lock:
            mon = self.get(project) if project else None
            if mon is not None and port is None:
                port = self.effective_port(mon)
                if port is None:
                    raise ProjectError(
                        "no_port_configured",
                        f"Project {mon.name} has no fixed port and no board connected — nothing to flash",
                    )
            if port is None:
                raise ProjectError("invalid_param", "project (query) or port (body) is missing")
            conn = self.connection(port)
            self._check_flash_start(port, conn, entry=True)
            if conn is None:
                return self._start_flash(request, port, None, None, UNKNOWN_ID, lambda job: None)
            if mon is None or mon.system:
                owner = self.port_owner(conn)

                def begin(job: FlashJob) -> None:
                    conn.link.flash_begin().result(COMMAND_TIMEOUT_S)

                return self._start_flash(
                    request, conn.port, conn, owner.project_id if owner else None, conn.target, begin
                )
            project_id = mon.project_id

        def protected(conn: Connection, mon: Monitor, final: bool) -> dict[str, Any] | None:
            def begin(job: FlashJob) -> None:
                result = conn.begin_flash(
                    project_id, request.force_flash, final=final,
                    check=lambda: self._check_flash_start(conn.port, conn, entry=False),
                )
                if result is None:  # gerade läuft ein anderes Ermitteln: neue Runde
                    raise _Retry
                job.update(forced=result[1])  # per force_flash eingetragen (wie release)

            try:
                return self._start_flash(request, conn.port, conn, project_id, project_id, begin)
            except _Retry:
                return None

        job = self._flash_protected_rounds(project_id, port, protected)
        if job is None:
            raise ProjectError(
                "port_not_connected", f"The connection of port {port} changed — try again"
            )
        return job

    def _check_flash_start(self, port: str, conn: Connection | None, entry: bool) -> None:
        """Zustandsprüfungen vor dem Start (unter ``_lock``): ``flash_running``,
        ``port_released`` und — nur beim Eintritt (``entry``), bevor der Flash-Schutz selbst
        identifiziert — ``port_not_connected`` in ``identifying``. Ohne ``entry`` (unter der
        Verbindungs-Sperre, der eigene Job ist schon reserviert) zählt nur der Link."""
        job = self._flash.active(port) if entry else None
        if job is not None:
            raise ProjectError("flash_running", f"Port {job.port} is already being flashed (job {job.id})")
        if conn is None:
            return
        state = conn.link.status().state
        if state == FLASHING:
            raise ProjectError("flash_running", f"Port {conn.port} is already being flashed")
        if state == RELEASED:
            raise ProjectError("port_released", f"Port {conn.port} is currently released")
        if entry and state == IDENTIFYING:
            raise ProjectError(
                "port_not_connected", f"Port {conn.port} is not connected (state: {state})"
            )

    def _start_flash(
        self,
        request: FlashRequest,
        port: str,
        conn: Connection | None,
        owner: str | None,
        line_project: str,
        begin: Callable[[FlashJob], None],
    ) -> dict[str, Any]:
        """Job anlegen, Port reservieren, ``begin`` (Link nach ``flashing``), Start-Zeile,
        Hintergrund-Thread. Scheitert ``begin``, ist der Port wieder frei."""
        job = FlashJob(
            new_job_id(), self.project_ref(owner), port, request.chip, len(request.images),
            request.total_bytes, iso(now_local()),
        )
        self._flash.reserve(port, job)
        try:
            begin(job)
        except BaseException:
            self._flash.unreserve(port, job)
            raise
        run = FlashRun(job, request, port, conn, line_project)
        if conn is not None:
            try:
                line = conn.flash_line(line_project, start_text(job, request))
            except Exception:  # der Flash läuft trotzdem
                log.exception("Could not write the flash start line")
                line = None
            if line is not None:
                job.update(start_line_id=line["id"])
        started = job.to_dict()  # Antwort 202: Stand vor dem ersten Fortschritt (preparing)
        self._flash.start(run)
        if conn is not None:
            self.connection_changed(conn)  # Project.flash mit start_line_id
        return started

    def publish(self, project_id: str, kind: str, payload: dict[str, Any]) -> None:
        """Ereignis an die Listener (``flash`` aus dem Flash-Thread)."""
        self._publish(project_id, kind, payload)

    # ------------------------------------------------------------------ Projekte ändern

    def create(self, name: Any, port: Any = None, baud: Any = None, project_id: Any = None) -> dict[str, Any]:
        """Projekt anlegen; läuft der Daemon, öffnet die Verbindung des Ports, falls nötig.

        ``project_id`` gibt die ``id`` vor (sonst neue UUID4); gibt es sie schon:
        ``ProjectError(id_taken)``. Idempotentes Anlegen: ``ensure``.
        """
        status, _created = self._create(name, port, baud, project_id, existing_ok=False)
        return status

    def ensure(
        self, project_id: Any, name: Any, port: Any = None, baud: Any = None
    ) -> tuple[dict[str, Any], bool]:
        """Projekt mit dieser ``id`` sicherstellen: ``(Project, angelegt)``.

        Gibt es die ``id`` schon, bleibt das Projekt unverändert; die übrigen Felder werden
        trotzdem geprüft.
        """
        if project_id is None:
            raise ProjectError("invalid_param", "id is missing")
        return self._create(name, port, baud, project_id, existing_ok=True)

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
                if existing_ok and pid != UNKNOWN_ID:  # POST ändert nie ein vorhandenes Projekt
                    return existing.status(), False
                raise ProjectError("id_taken", f"The id {pid} already belongs to project {existing.name}")
            self._check_name_free(name, None, wanted_id=pid)
            try:
                project = self.store.create_project(name, port, baud or DEFAULT_BAUD, pid)
            except sqlite3.IntegrityError as exc:
                raise ProjectError("name_taken", f"A project named {name} already exists") from exc
            mon = self._make_monitor(project)
            self._monitors = {**self._monitors, mon.project_id: mon}
            if port is not None:
                self._baud_source[_key(port)] = mon.project_id
            if self._started:
                mon.note(f"Project created, {mon.config_text()}")
                self._sync_connections()
                self._sync_port_baud(port)
                self._publish_port_status(port, skip=mon)  # ein weiteres Projekt am Port: standby
            status = mon.status()
        return status, True

    def update(
        self,
        ref: str,
        name: Any = None,
        port: Any = None,
        baud: Any = None,
        project_id: Any = None,
        clear_port: bool = False,
    ) -> dict[str, Any]:
        """Name, Port, Baudrate oder ``id`` ändern bzw. den Port entfernen.

        Neu geöffnet wird nur, wenn sich dadurch eine Verbindung ändert (neuer Port, alter
        Port ohne Projekt, Baudrate nach der Baudrate-Regel); eine reine Umbenennung
        berührt keine Verbindung. Hatte die Verbindung des alten Ports eine Sitzung in
        diesem Projekt (zugeordnet), endet sie: beim Entfernen mit ``port_removed``, beim
        Wechsel auf einen anderen Port ohne ``end_reason``. Eine neue ``id`` schlüsselt um
        (``_rekey``); die übrigen Felder desselben Aufrufs gelten mit.
        """
        name = validate_name(name) if name is not None else None
        port = validate_port(port)
        baud = validate_baud(baud)
        new_id = validate_project_id(project_id)
        if clear_port and port is not None:
            raise ProjectError("invalid_param", "port cannot be set and removed at the same time")
        with self._lock:
            mon = self.get(ref)
            _check_not_system(mon)
            if name is not None:
                self._check_name_free(name, mon)
            rekey = new_id is not None and new_id != mon.project_id
            if rekey and new_id in self._monitors:
                other = self._monitors[new_id]
                raise ProjectError("id_taken", f"The id {new_id} already belongs to project {other.name}")
            clear_port = clear_port and mon.port is not None  # ohne Port: nichts zu entfernen
            old_port, old_baud = mon.port, mon.baud
            port_change = clear_port or (
                port is not None and (old_port is None or _key(port) != _key(old_port))
            )
            if port_change or (baud is not None and baud != old_baud):
                # Port/Baud eines Ports, der gerade geflasht wird (alter wie neuer): nichts ändern
                self._refuse_flashing(old_port)
                self._refuse_flashing(port)
            if rekey:
                assert new_id is not None
                old_id: str | None = mon.project_id
                mon = self._rekey(mon, new_id, name, port, baud, clear_port)
            else:
                old_id = None
                self._save(mon, name, port, baud, clear_port)
            self._apply_config(mon, old_port, old_baud, port, baud, clear_port)
            status = mon.status()
        if old_id is not None:
            self._publish(old_id, "project_deleted", {"moved_to": new_id})
        return status

    def _save(
        self, mon: Monitor, name: str | None, port: str | None, baud: int | None, clear_port: bool
    ) -> None:
        """Name/Port/Baud speichern (unter ``_lock``, geprüft)."""
        if name is None and port is None and baud is None and not clear_port:
            return
        try:
            project = self.store.update_project(
                mon.project_id, name=name, port=port, baud=baud, clear_port=clear_port
            )
        except sqlite3.IntegrityError as exc:
            raise ProjectError("name_taken", f"A project named {name} already exists") from exc
        assert project is not None
        mon.name = project["name"]
        mon.set_config(project["port"], project["baud"])

    def _apply_config(
        self,
        mon: Monitor,
        old_port: str | None,
        old_baud: int,
        port: str | None,
        baud: int | None,
        clear_port: bool,
    ) -> None:
        """Nach dem Speichern: Sitzungen, Zeilen und Verbindungen an Port/Baud anpassen."""
        port_changed = clear_port or (port is not None and (old_port is None or _key(port) != _key(old_port)))
        if port is not None or (baud is not None and mon.port is not None):
            self._baud_source[_key(mon.port or "")] = mon.project_id
        if not port_changed and (baud is None or baud == old_baud):
            return
        if old_port is not None and port_changed:
            old_conn = self.connection(old_port)
            if old_conn is not None and old_conn.assigned == mon.project_id:
                nr = old_conn.session_of(mon.project_id)
                if nr is not None:
                    mon.end_session(END_PORT_REMOVED if clear_port else None, session=nr)
            if self._baud_source.get(_key(old_port)) == mon.project_id:
                others = self.projects_on_port(old_port)
                if others:
                    self._baud_source[_key(old_port)] = others[0].project_id
                else:
                    self._baud_source.pop(_key(old_port), None)
        if clear_port:
            mon.note(f"Port {old_port} removed")
        elif self._started:
            mon.note(f"Configuration: {mon.config_text()}")
        if not self._started:
            return
        self._sync_connections()
        self._sync_port_baud(old_port)
        self._sync_port_baud(mon.port)
        mon.publish_status()
        if port_changed:  # standby der anderen Projekte hängt an der Zahl der Projekte am Port
            self._publish_port_status(old_port, mon.port, skip=mon)

    def _publish_port_status(self, *ports: str | None, skip: Monitor | None = None) -> None:
        """``status`` an alle Projekte, die einen der Ports eintragen (außer ``skip``)."""
        for port in dict.fromkeys(p for p in ports if p):
            for other in self.projects_on_port(port):
                if other is not skip:
                    other.publish_status()

    def _sync_port_baud(self, port: str | None) -> None:
        conn = self.connection(port)
        if conn is not None:
            self.sync_baud(conn, end_release=True)

    def _rekey(
        self,
        mon: Monitor,
        new_id: str,
        name: str | None,
        port: str | None,
        baud: int | None,
        clear_port: bool,
    ) -> Monitor:
        """Projekt auf ``new_id`` umschlüsseln (unter ``_lock``, alles geprüft).

        Unter den Sperren aller Verbindungen: Monitor schließen, Projekt, Zeilen, Sitzungen
        und Geräte in einer Transaktion umstellen, neuen Monitor an derselben Stelle
        einsetzen; Zuordnungen und Sitzungen der Verbindungen folgen. Die Verbindungen
        bleiben offen. Scheitert die Transaktion, läuft das Projekt unter der alten ``id``
        weiter.
        """
        old_id = mon.project_id
        with self._all_connections_locked() as conns:
            mon.close()
            try:
                project = self.store.rekey_project(
                    old_id, new_id, name=name, port=port, baud=baud, clear_port=clear_port
                )
            except BaseException as exc:
                self._replace_monitor(old_id, self._make_monitor_from_store(old_id))
                if not isinstance(exc, sqlite3.IntegrityError):
                    raise
                if "projects.name" in str(exc):
                    raise ProjectError("name_taken", f"A project named {name} already exists") from exc
                raise ProjectError("id_taken", f"The id {new_id} is already taken") from exc
            if project is None:  # kann unter der Sperre nicht passieren
                self._monitors = {k: v for k, v in self._monitors.items() if k != old_id}
                raise ProjectError("not_found", f"Project {old_id} does not exist")
            new = self._make_monitor(project)
            new._since = mon._since
            self._monitors = {
                (new_id if pid == old_id else pid): (new if pid == old_id else m)
                for pid, m in self._monitors.items()
            }
            for conn in conns:
                conn.project_rekeyed(old_id, new_id)
            for key, pid in list(self._baud_source.items()):
                if pid == old_id:
                    self._baud_source[key] = new_id
        if self._started:
            new.note(f"Project ID changed (was {old_id}), {new.config_text()}")
        return new

    def delete(self, ref: str) -> None:
        """Projekt samt Zeilen und Sitzungen löschen und seine Geräte austragen; eine
        Verbindung, die ihm zugeordnet war, folgt dem letzten verbleibenden Projekt ihrer MAC
        (sonst nicht zugeordnet). Ports ohne Projekt werden geschlossen."""
        with self._lock:
            mon = self.get(ref)
            _check_not_system(mon)
            self._refuse_flashing(self.effective_port(mon))  # sein Port wird gerade geflasht
            pid = mon.project_id
            with self._all_connections_locked() as conns:
                affected = [c for c in conns if c.assigned == pid]
                mon.close()
                self.store.delete_project(pid)
                self._monitors = {k: v for k, v in self._monitors.items() if k != pid}
                for conn in conns:
                    conn.project_removed(pid)
            for key, source in list(self._baud_source.items()):
                if source == pid:
                    del self._baud_source[key]
            if self._started:
                self._sync_connections()
            for conn in affected:  # nur, was noch läuft (der Port ist weiter eingetragen)
                mac = conn.mac
                if conn is self.connection(conn.port) and conn.identity == ID_KNOWN and mac is not None:
                    conn.device_changed(mac)
            if self._started:
                for conn in self.connections():
                    self.sync_baud(conn)
                    self.connection_changed(conn)
        self._publish(pid, "project_deleted", {})

    def clear(self, ref: str) -> dict[str, Any]:
        """Zeilen und Sitzungen des Projekts löschen (Antwort von ``POST …/clear``).

        Ist eine Verbindung offen, deren Routing-Ziel das Projekt ist, beginnt sofort eine
        Sitzung ``clear`` (die erste mit „History cleared“); sonst beginnt Sitzung 1 mit dem
        nächsten Verbindungsaufbau. ``cleared`` geht vor allen Zeilen der neuen Sitzung hinaus.
        """
        with self._lock:
            mon = self.get(ref)
            pid = mon.project_id
            with self._all_connections_locked() as conns:
                lines, sessions = self.store.clear_project(pid)
                mon.publish("cleared", {})
                first: int | None = None
                for conn in conns:
                    nr = conn.after_clear(pid)
                    if nr is not None and first is None:
                        first = nr
                        mon.system_line(CLEARED_TEXT, session=nr)
            if first is None:
                mon.publish_status()
        return {"cleared": {"lines": lines, "sessions": sessions}, "project": mon.status()}

    # ------------------------------------------------------------------ intern

    @contextlib.contextmanager
    def _all_connections_locked(self) -> Iterator[list[Connection]]:
        """Sperren aller Verbindungen (nach Port sortiert) halten."""
        conns = self.connections()
        with contextlib.ExitStack() as stack:
            for conn in conns:
                stack.enter_context(conn.lock)
            yield conns

    def _sync_connections(self) -> None:
        """Je festem und je automatischem Port eine laufende Verbindung; überzählige schließen
        (unter ``_lock``). Projekte, denen eine geschlossene Verbindung zugeordnet war, melden
        danach ihren Status (ihr wirksamer Port ist weg)."""
        if not self._started:
            return
        wanted: dict[str, tuple[str, Monitor | None]] = {}
        for mon in self.monitors:
            if mon.port is not None:
                wanted.setdefault(_key(mon.port), (mon.port, mon))
        for key, device in self._auto.items():
            wanted.setdefault(key, (device, None))
        current = dict(self._connections)
        removed = [conn for key, conn in current.items() if key not in wanted]
        added: list[Connection] = []
        for key, (port, mon) in wanted.items():
            if key not in current:
                conn = Connection(
                    self, port, self._initial_baud(key, mon), self._factory, self._retry_interval,
                    self._clock, self._port_lister, self._mac_reader,
                    self._buffer_seconds, self._buffer_lines,
                )
                current[key] = conn
                added.append(conn)
        for conn in removed:
            del current[conn.key]
        self._connections = current
        if removed:
            gone = {conn.key for conn in removed}
            self._lease_owner = {k: v for k, v in self._lease_owner.items() if k not in gone}
        for conn in removed:
            conn.stop()
        for pid in dict.fromkeys(c.assigned for c in removed if c.assigned is not None):
            mon = self.monitor(pid)
            if mon is not None and mon.port is None:  # mit festem Port meldet die Port-Änderung
                mon.publish_status()
        for conn in added:
            conn.start()

    def _initial_baud(self, key: str, fallback: Monitor | None) -> int:
        """Baudrate einer neuen Verbindung: Baudrate-Regel ohne Zuordnung, ohne festlegendes
        Projekt (automatischer Port) ``DEFAULT_BAUD``."""
        mon = self.monitor(self._baud_source.get(key)) or fallback
        return mon.baud if mon is not None else DEFAULT_BAUD

    def _make_monitor(self, project: dict[str, Any]) -> Monitor:
        mon = Monitor(self.store, project, self)
        pid = mon.project_id
        mon.add_listener(lambda kind, payload: self._publish(pid, kind, payload))
        return mon

    def _make_monitor_from_store(self, project_id: str) -> Monitor:
        project = self.store.get_project(project_id)
        assert project is not None
        return self._make_monitor(project)

    def _replace_monitor(self, project_id: str, mon: Monitor) -> None:
        self._monitors = {pid: (mon if pid == project_id else m) for pid, m in self._monitors.items()}

    def _check_name_free(self, name: str, own: Monitor | None, wanted_id: str | None = None) -> None:
        key = name.casefold()
        for mon in self._monitors.values():
            if mon is not own and mon.name.casefold() == key:
                message = f"A project named {mon.name} already exists"
                if wanted_id is not None and not mon.system:
                    message += (
                        f" (id {mon.project_id}) — to move it to the id {wanted_id}:"
                        f' PATCH /api/projects/{mon.project_id} with {{"id": "{wanted_id}"}}'
                    )
                raise ProjectError("name_taken", message)

    def _publish(self, project_id: str, kind: str, payload: dict[str, Any]) -> None:
        for fn in list(self._listeners):
            try:
                fn(project_id, kind, payload)
            except Exception:
                log.exception("Listener error")


def _check_not_system(mon: Monitor) -> None:
    """``PATCH``/``DELETE`` des System-Projekts ``Unknown``: ``system_project``."""
    if mon.project_id == UNKNOWN_ID:
        raise ProjectError("system_project", f"{UNKNOWN_NAME} is the system project and cannot be changed")


def _ref(mon: Monitor) -> dict[str, str]:
    return {"id": mon.project_id, "name": mon.name}


__all__ = [
    "ProjectError",
    "ProjectListener",
    "ProjectManager",
    "validate_label",
    "validate_mac",
    "validate_name",
    "validate_project_id",
]
