"""Eine Verbindung je Port: Link, Parser, Identität, Zuordnung, Zeilen-Routing, RAM-Puffer.

Vertrag: docs/spec/spec_rest_geraete.md. Der ``ProjectManager`` hält je Port, den
mindestens ein Projekt einträgt, genau eine ``Connection``. Sie ist der ``LinkListener``
ihres Links und verteilt alles, was der Link und der Parser liefern, an das
**Routing-Ziel**: das zugeordnete Projekt, sonst das System-Projekt ``Unknown``.

- Je Ziel-Projekt merkt sie sich die Sitzung, in die sie schreibt (``_sessions``), und
  gibt sie beim Schreiben ausdrücklich an; so bleiben die Sitzungen mehrerer Verbindungen
  in einem Projekt (zwei Boards eines Projekts, zwei unbekannte Boards in ``Unknown``)
  getrennt.
- **Strecke** (``_stretch``): die Sitzungen in ``Unknown``, die diese Verbindung seit
  dem Verlust bzw. ohne Zuordnung geschrieben hat. Wird die Verbindung zugeordnet,
  wandern sie ins Projekt (``Store.move_lines``).
- **RAM-Puffer**: Öffnet der Link ohne Zuordnung, hält die Verbindung alle Ereignisse
  (``connect``-Sitzung, system-Zeilen, Gerätezeilen) mit ihrer Originalzeit im Speicher,
  bis ``buffer_seconds`` vergangen oder ``buffer_lines`` Zeilen da sind (geprüft auch in
  ``link_idle``). Kommt in der Zeit eine Zuordnung, landet alles im Projekt; sonst in
  ``Unknown``, und alles Weitere direkt dort. Schließt der Port vorher, wird der Puffer
  sofort geschrieben.

Threads und Sperren: Die Link-Callbacks laufen im Link-Thread, Zuordnen/Identifizieren
in API-Threads. ``_lock`` (RLock) macht Routing, Parser, Puffer und Zuordnung atomar;
darunter nimmt der ``Monitor`` des Ziel-Projekts kurz seine eigene Sperre und der
``Store`` seine. Unter ``_lock`` wird **nie** auf ein Link-Future gewartet (der Link-Thread
braucht ``_lock`` für seine Callbacks) — Neu-Öffnen mit anderer Baudrate und das
Identifizieren warten außerhalb. ``_info`` ist eine Blatt-Sperre nur zum Lesen der
Statusfelder (``status()`` aus beliebigen Threads, auch aus Callbacks anderer
Verbindungen) und wird nie zusammen mit einer anderen Sperre angefordert.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from typing import TYPE_CHECKING, Any

from .errors import ProjectError
from .identify import DEFAULT_READER, IdentifyError, MacReader, normalize_mac
from .link import RELEASED, Link, LinkError, PortLister, SerialFactory, system_ports
from .parser import REASON_CLEAR, REASON_CONNECT, LineParser, ParsedLine
from .store import END_DEVICE_LEFT, REASON_ASSIGN, UNKNOWN_ID, iso, now_local

if TYPE_CHECKING:
    from .projects import ProjectManager

log = logging.getLogger(__name__)

# Identität (Feld ``identity``)
ID_UNKNOWN = "unknown"
ID_IDENTIFYING = "identifying"
ID_KNOWN = "known"
ID_FAILED = "failed"

# Herkunft der Zuordnung (Feld ``assigned_by``)
BY_DEVICE = "device"
BY_SELECT = "select"
BY_FLASH = "flash"

BUFFER_SECONDS = 5.0
BUFFER_LINES = 500
COMMAND_TIMEOUT_S = 35.0  # über read_mac (20 s) plus Wiederöffnen
IDENTIFY_TIMEOUT_S = 20.0
DEVICE_TOUCH_S = 60.0  # last_seen eines Geräts höchstens so oft aus Gerätezeilen aktualisieren

# Puffer-Ereignisse (in Originalreihenfolge, mit Originalzeit)
#   ("session", reason, boot_reason, when)
#   ("boot", boot_reason)
#   ("line", source, level, text, raw, device_ms, partial, when)
Event = tuple[Any, ...]


class Connection:
    def __init__(
        self,
        manager: ProjectManager,
        port: str,
        baud: int,
        serial_factory: SerialFactory,
        retry_interval: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        port_lister: PortLister = system_ports,
        mac_reader: MacReader = DEFAULT_READER,
        buffer_seconds: float = BUFFER_SECONDS,
        buffer_lines: int = BUFFER_LINES,
    ):
        self.port = port  # Schreibweise des Projekts, das ihn zuerst eingetragen hat
        self._manager = manager
        self._store = manager.store
        self._clock = clock
        self._mac_reader = mac_reader
        self._buffer_seconds = buffer_seconds
        self._buffer_lines = buffer_lines
        self.parser = LineParser(clock=clock)
        self.link = Link(self, port, baud, serial_factory, retry_interval, clock, port_lister)

        self._lock = threading.RLock()
        self._info = threading.Lock()
        self._identity = ID_UNKNOWN
        self._mac: str | None = None
        self._chip: str | None = None
        self._assigned: str | None = None
        self._assigned_by: str | None = None
        self._dismissed = False
        self._saw_device_lines = False

        self._sessions: dict[str, int] = {}  # Ziel-Projekt -> Sitzung dieser Verbindung
        self._stretch: list[int] = []  # Sitzungen in Unknown seit Verlust/ohne Zuordnung
        self._buffer: list[Event] | None = None
        self._buffer_since = 0.0
        self._buffer_count = 0
        self._last_touch = 0.0
        self._identify_future: Future[tuple[bool, str]] | None = None

    # ------------------------------------------------------------------ Lebenszyklus

    @property
    def key(self) -> str:
        return self.port.casefold()

    @property
    def lock(self) -> threading.RLock:
        """Sperre für Routing und Zuordnung (der Manager hält sie bei clear/rekey/delete)."""
        return self._lock

    def start(self) -> None:
        self.link.start()

    def stop(self) -> None:
        """Link stoppen (Port zu); ein offener Puffer wird dabei geschrieben."""
        self.link.stop()

    # ------------------------------------------------------------------ Status

    @property
    def identity(self) -> str:
        return self._identity

    @property
    def mac(self) -> str | None:
        return self._mac

    @property
    def assigned(self) -> str | None:
        """``id`` des zugeordneten Projekts oder ``None``."""
        return self._assigned

    @property
    def assigned_by(self) -> str | None:
        return self._assigned_by

    @property
    def target(self) -> str:
        """Routing-Ziel: das zugeordnete Projekt, sonst ``Unknown``."""
        return self._assigned or UNKNOWN_ID

    def session_of(self, project_id: str) -> int | None:
        """Sitzung, in die diese Verbindung im Projekt schreibt (``None``: keine)."""
        return self._sessions.get(project_id)

    def info(self) -> dict[str, Any]:
        """Momentaufnahme der Identitäts- und Zuordnungsfelder (Blatt-Sperre)."""
        with self._info:
            return {
                "identity": self._identity,
                "mac": self._mac,
                "chip": self._chip,
                "assigned": self._assigned,
                "assigned_by": self._assigned_by,
                "dismissed": self._dismissed,
                "saw_device_lines": self._saw_device_lines,
            }

    def needs_assignment(self) -> bool:
        i = self.info()
        return (
            i["assigned"] is None
            and i["identity"] != ID_IDENTIFYING
            and i["saw_device_lines"]
            and not i["dismissed"]
        )

    def status(self) -> dict[str, Any]:
        """Das ``Connection``-Objekt nach spec_rest_geraete."""
        st = self.link.status()
        i = self.info()
        return {
            "port": self.port,
            "baud": st.baud,
            "state": st.state,
            "state_since": iso(st.state_since),
            "lease_remaining_s": st.lease_remaining_s,
            "last_error": st.last_error,
            "identity": i["identity"],
            "mac": i["mac"] if i["identity"] == ID_KNOWN else None,
            "chip": i["chip"] if i["identity"] == ID_KNOWN else None,
            "project": self._manager.project_ref(i["assigned"]),
            "assigned_by": i["assigned_by"],
            "needs_assignment": self.needs_assignment(),
            "projects": self._manager.refs_on_port(self.port),
        }

    def _set_info(self, **fields: Any) -> None:
        with self._info:
            for name, value in fields.items():
                setattr(self, f"_{name}", value)

    # ------------------------------------------------------------------ Identität

    def identify(self, timeout_s: float = IDENTIFY_TIMEOUT_S) -> tuple[bool, str]:
        """MAC per ``esptool`` lesen (Link: Port zu, ``identifying``, wieder auf) und danach
        ``set_identity``; scheitert das Lesen: Identität ``failed``.

        Liefert ``(identified, message)``. Läuft schon ein Identifizieren, wartet der Aufruf
        auf dessen Ergebnis. ``LinkError`` (``port_released``, ``no_port_configured``)
        lässt die Identität unverändert.
        """
        with self._lock:
            running = self._identify_future
            if running is None:
                running = self._identify_future = Future()
                owner = True
                previous = self._identity
                self._set_info(identity=ID_IDENTIFYING)
            else:
                owner = False
        if not owner:
            return running.result(COMMAND_TIMEOUT_S + 5)
        self._changed()
        try:
            result = self._run_identify(timeout_s, previous)
        except BaseException as exc:
            running.set_exception(exc)
            raise
        finally:
            with self._lock:
                self._identify_future = None
        running.set_result(result)
        return result

    def _run_identify(self, timeout_s: float, previous: str) -> tuple[bool, str]:
        try:
            found = self.link.identify(self._mac_reader, timeout_s).result(COMMAND_TIMEOUT_S)
        except IdentifyError as exc:
            with self._lock:
                self._set_info(identity=ID_FAILED, mac=None, chip=None)
            self._changed()
            return False, str(exc)
        except BaseException:
            with self._lock:
                self._set_info(identity=previous)
            self._changed()
            raise
        self.set_identity(found.mac, found.chip)
        chip = f" ({found.chip})" if found.chip else ""
        return True, f"Board {normalize_mac(found.mac)}{chip} on {self.port}"

    def set_identity(self, mac: str, chip: str | None) -> None:
        """Identität ``known`` setzen; gehört die MAC einem Projekt, folgt die Zuordnung dorthin
        (``device``, ``last_seen`` aktualisiert). Eine unbekannte MAC ordnet nichts zu; eine
        Auswahl (``select``/``flash``) bleibt dann bestehen.

        Das Gerät wird unter ``_lock`` gelesen: Ein gleichzeitiges ``PUT``/``DELETE`` eines
        Geräts (``device_changed`` danach) kann so nicht von einem veralteten Stand überholt
        werden."""
        mac = normalize_mac(mac)
        with self._lock:
            before = self._assigned
            device = self._store.get_device(mac)
            self._set_info(identity=ID_KNOWN, mac=mac, chip=chip)
            if device is not None:
                self._store.touch_device(mac, chip)
                self._last_touch = self._clock()
                self._set_assignment(device["project_id"], BY_DEVICE)
            elif self._assigned_by == BY_DEVICE:  # anderes Board ohne Gerät: Zuordnung endet
                self._set_assignment(None, None)
        self._after_assignment(before)

    # ------------------------------------------------------------------ Zuordnung

    def assign(
        self, project_id: str, by: str = BY_SELECT, force: bool = False, check_released: bool = True
    ) -> str | None:
        """Verbindung dem Projekt zuordnen (Auswahl, Flash).

        Identität ``known``: Gehört die MAC niemandem, wird das Gerät beim Projekt
        eingetragen (``device``); gehört sie einem anderen Projekt, ist das
        ``device_owned`` — außer mit ``force`` (das Gerät wandert). Sonst gilt ``by``.
        Weicht die Baudrate ab, öffnet der Link neu; während einer Freigabe ist das
        ``port_released`` (nichts ändert sich) — ohne ``check_released`` (Freigabe zum
        Flashen) gilt die Zuordnung trotzdem, die Baudrate folgt beim ``acquire``.

        Ergebnis: ``id`` des Projekts, dem das Gerät per ``force`` genommen wurde, sonst ``None``.
        """
        with self._lock:
            before, taken = self._assign_locked(project_id, by, force, check_released)
        self._after_assignment(before, [taken] if taken is not None else [])
        return taken

    def _assign_locked(
        self, project_id: str, by: str, force: bool, check_released: bool
    ) -> tuple[str | None, str | None]:
        """Kern von ``assign`` (unter ``_lock``): ``(vorher zugeordnet, Gerät genommen von)``."""
        if project_id == UNKNOWN_ID:
            raise ProjectError("invalid_param", "A connection cannot be assigned to the system project")
        mon = self._manager.monitor(project_id)
        if mon is None:
            raise ProjectError("not_found", f"Project {project_id} does not exist")
        before = self._assigned
        taken: str | None = None
        st = self.link.status()
        if check_released and before != project_id and mon.baud != st.baud and st.state == RELEASED:
            raise ProjectError(
                "port_released",
                f"Port {self.port} is currently released — the baud rate cannot change now",
            )
        if self._identity == ID_KNOWN and self._mac is not None:
            device = self._store.get_device(self._mac)
            if device is not None and device["project_id"] != project_id:
                owner = device["project_id"]
                if not force:
                    ref = self._manager.project_ref(owner) or {"id": owner, "name": owner}
                    raise ProjectError(
                        "device_owned",
                        f"Board {self._mac} belongs to project {ref['name']}",
                        {"held_by": ref, "mac": self._mac},
                    )
                taken = owner
            if device is None or device["project_id"] != project_id:
                self._store.upsert_device(self._mac, project_id, chip=self._chip)
            by = BY_DEVICE
        self._set_assignment(project_id, by)
        return before, taken

    # ------------------------------------------------------------------ Freigabe zum Flashen

    def prepare_flash(self, timeout_s: float = IDENTIFY_TIMEOUT_S) -> None:
        """Vor der Freigabe zum Flashen (außerhalb aller Sperren): Ist die Identität
        ``unknown``, wird sie ermittelt; läuft gerade ein Ermitteln, wartet der Aufruf darauf.

        ``known`` und ``failed`` bleiben (``failed`` wird nicht wiederholt). Während einer
        Freigabe lässt sich nichts lesen — dann bleibt ``unknown``. Fehler des Ermittelns
        (z. B. Freigabe dazwischen, Timeout) lassen die Identität, wie sie ist: Die Freigabe
        folgt dann ohne Schutz.
        """
        with self._lock:
            running = self._identify_future
            unknown = self._identity == ID_UNKNOWN
        try:
            if running is not None:
                running.result(COMMAND_TIMEOUT_S + 5)
            elif unknown and self.link.status().state != RELEASED:
                self.identify(timeout_s)
        except Exception as exc:  # die Freigabe darf daran nicht scheitern
            log.warning("Identifying %s before flashing failed: %s", self.port, exc)

    def release_for_flash(
        self, project_id: str, force: bool, timeout_s: float, final: bool = False
    ) -> tuple[str | None, str | None] | None:
        """Flash-Schutz und Freigabe (der Aufrufer hält die Manager-Sperre).

        Unter ``_lock`` atomar: Zuordnung zum Projekt wie ``assign`` mit ``flash``
        (``device_owned`` ohne ``force``, sonst wandert das Gerät; eine unbekannte MAC wird
        eingetragen) und das Freigabe-Kommando an den Link. Gewartet wird außerhalb von
        ``_lock``; die Baudrate folgt beim ``acquire``.

        Läuft gerade ein Ermitteln der Identität, ist das Ergebnis ``None`` (der Aufrufer
        wartet es ab und versucht es erneut) — außer mit ``final``. Sonst
        ``(mac, Gerät genommen von)``; ``mac`` ist die Identität zum Zeitpunkt der Freigabe.
        """
        with self._lock:
            if self._identity == ID_IDENTIFYING and not final:
                return None
            before, taken = self._assign_locked(project_id, BY_FLASH, force, check_released=False)
            mac = self._mac if self._identity == ID_KNOWN else None
            fut = self.link.release(timeout_s)
        try:
            fut.result(COMMAND_TIMEOUT_S)
        finally:
            self._after_assignment(before, [taken] if taken is not None else [])
        return mac, taken

    def dismiss(self) -> None:
        """Popup verwerfen: ``needs_assignment`` bleibt ``false``, bis der Port verschwindet."""
        with self._lock:
            self._set_info(dismissed=True)
        self._changed()

    def device_changed(self, mac: str) -> None:
        """Ein Gerät wurde angelegt, umgehängt oder gelöscht: die Zuordnung folgt dem Store."""
        mac = normalize_mac(mac)
        with self._lock:
            before = self._assigned
            if self._identity != ID_KNOWN or self._mac != mac:
                return
            device = self._store.get_device(mac)
            if device is not None:
                self._set_assignment(device["project_id"], BY_DEVICE)
            elif self._assigned_by == BY_DEVICE:
                self._set_assignment(None, None)
        self._after_assignment(before)

    def project_removed(self, project_id: str) -> None:
        """Projekt gelöscht (der Aufrufer hält ``lock``): Zuordnung endet, neue Strecke."""
        with self._lock:
            self._sessions.pop(project_id, None)
            if self._assigned == project_id:
                self._set_info(assigned=None, assigned_by=None)
                self._begin_unknown_stretch()

    def project_rekeyed(self, old_id: str, new_id: str) -> None:
        """Projekt umgeschlüsselt (der Aufrufer hält ``lock``): Zuordnung und Sitzung folgen."""
        with self._lock:
            if old_id in self._sessions:
                self._sessions[new_id] = self._sessions.pop(old_id)
            if self._assigned == old_id:
                self._set_info(assigned=new_id)

    def after_clear(self, project_id: str) -> int | None:
        """Verlauf des Projekts gelöscht (der Aufrufer hält ``lock``).

        Die Sitzung dieser Verbindung im Projekt ist weg (bei ``Unknown`` auch die Strecke).
        Ist das Projekt das Routing-Ziel, wird der Parser-Zustand verworfen; ist der Port
        offen (und kein Puffer aktiv), beginnt sofort eine Sitzung ``clear`` — ihre Nummer
        ist das Ergebnis, sonst ``None``.
        """
        with self._lock:
            self._sessions.pop(project_id, None)
            if project_id == UNKNOWN_ID:
                self._stretch = []
            if self.target != project_id:
                return None
            self.parser.reset(REASON_CLEAR)
            if self._buffer is not None or self.link.status().open_port is None:
                return None
            self._apply(project_id, ("session", REASON_CLEAR, None, now_local()))
            return self._sessions.get(project_id)

    def _set_assignment(self, new: str | None, by: str | None) -> None:
        """Zuordnung wechseln (unter ``_lock``): altes Projekt bekommt eine system-Zeile und
        ``device_left``, die Strecke aus ``Unknown`` wandert ins neue Projekt (bzw. eine
        Sitzung ``assign`` beginnt), ein aktiver Puffer wird ins neue Ziel geschrieben."""
        old = self._assigned
        if old == new:
            self._set_info(assigned_by=by if new is not None else None)
            return
        board = self._mac or "unknown"
        if old is not None:
            mon_a = self._manager.monitor(old)
            if mon_a is not None:
                if new is None:
                    text = f"Board {board} on {self.port} no longer assigned"
                else:
                    name = (self._manager.project_ref(new) or {"name": new})["name"]
                    text = f"Board {board} on {self.port} now assigned to project {name}"
                nr = self._sessions.get(old)
                mon_a.system_line(text, session=nr)
                if nr is not None:
                    mon_a.end_session(END_DEVICE_LEFT, session=nr)
            self._sessions.pop(old, None)
        self._set_info(assigned=new, assigned_by=by if new is not None else None)
        if new is None:
            self._begin_unknown_stretch()
            return
        mon_b = self._manager.monitor(new)
        assert mon_b is not None
        if self._stretch:
            self._move_stretch(new)
        elif self._buffer is None and self.link.status().open_port is not None:
            self._apply(new, ("session", REASON_ASSIGN, None, now_local()))
        if self._buffer is not None:
            self._flush_buffer()
        mon_b.system_line(f"Board {board} on {self.port} assigned ({by})", session=self._sessions.get(new))

    def _move_stretch(self, new: str) -> None:
        """Die Strecke dieser Verbindung aus ``Unknown`` ins Projekt verschieben (unter ``_lock``)."""
        moved, first_id, last_id, nr = self._store.move_lines(
            UNKNOWN_ID, self._stretch, new, REASON_ASSIGN, self.port
        )
        self._stretch = []
        self._sessions.pop(UNKNOWN_ID, None)
        self._sessions[new] = nr
        mon_b = self._manager.monitor(new)
        assert mon_b is not None
        mon_b.lines_moved_in(moved, nr)
        unknown = self._manager.monitor(UNKNOWN_ID)
        if unknown is not None:
            if moved:
                ref = self._manager.project_ref(new) or {"id": new, "name": new}
                unknown.publish(
                    "lines_moved",
                    {
                        "port": self.port, "to": ref, "first_id": first_id, "last_id": last_id,
                        "count": len(moved),
                    },
                )
            unknown.publish_status()

    def _begin_unknown_stretch(self) -> None:
        """Ohne Zuordnung weiter (unter ``_lock``): neue Strecke; ist der Port offen, beginnt
        in ``Unknown`` eine Sitzung ``assign``."""
        self._stretch = []
        self._sessions.pop(UNKNOWN_ID, None)
        if self._buffer is None and self.link.status().open_port is not None:
            self._apply(UNKNOWN_ID, ("session", REASON_ASSIGN, None, now_local()))

    def _after_assignment(self, before: str | None, extra: Iterable[str] = ()) -> None:
        """Nach einer (möglichen) Zuordnungsänderung, außerhalb von ``_lock``: Status an die
        Betroffenen, Baudrate nach der Baudrate-Regel."""
        self._changed([p for p in (before, *extra) if p is not None])
        self._manager.sync_baud(self)

    def _changed(self, extra: Iterable[str] = ()) -> None:
        self._manager.connection_changed(self, extra)

    # ------------------------------------------------------------------ Routing

    def _emit(self, event: Event) -> None:
        """Ereignis ans Ziel (unter ``_lock``) — bzw. in den Puffer, solange er aktiv ist."""
        if self._buffer is not None:
            self._buffer.append(event)
            if event[0] == "line":
                self._buffer_count += 1
            self._check_buffer()
        else:
            self._apply(self.target, event)

    def _check_buffer(self) -> None:
        if self._buffer is None:
            return
        if (
            self._clock() - self._buffer_since >= self._buffer_seconds
            or self._buffer_count >= self._buffer_lines
        ):
            self._flush_buffer()

    def _flush_buffer(self) -> None:
        """Puffer in Originalreihenfolge ins aktuelle Ziel schreiben und beenden."""
        events, self._buffer = self._buffer, None
        self._buffer_count = 0
        for event in events or ():
            self._apply(self.target, event)

    def _apply(self, target: str, event: Event) -> None:
        """Ein Ereignis in den Verlauf des Ziel-Projekts schreiben (unter ``_lock``)."""
        mon = self._manager.monitor(target)
        if mon is None:  # Projekt gerade gelöscht
            target = UNKNOWN_ID
            mon = self._manager.monitor(UNKNOWN_ID)
            if mon is None:
                return
        kind = event[0]
        if kind == "session":
            _, reason, boot_reason, when = event
            nr = mon.start_session(reason, self.port, boot_reason, when=when)
            self._sessions[target] = nr
            if target == UNKNOWN_ID:
                self._stretch.append(nr)
        elif kind == "boot":
            nr = self._sessions.get(target)
            if nr is not None:
                mon.set_boot_reason(event[1], nr)
        else:
            _, source, level, text, raw, device_ms, partial, when = event
            mon.add_line(
                source, level, text, raw=raw, device_ms=device_ms, partial=partial, when=when,
                session=self._sessions.get(target),
            )

    def _handle_parsed(self, pl: ParsedLine) -> None:
        when = now_local()
        if pl.session_start is not None:
            self._emit(("session", pl.session_start, pl.boot_reason, when))
        elif pl.boot_reason is not None:
            self._emit(("boot", pl.boot_reason))
        self._emit(("line", "device", pl.level, pl.text, pl.raw, pl.device_ms, pl.partial, when))
        if not self._saw_device_lines:
            self._set_info(saw_device_lines=True)
            if self._assigned is None:  # needs_assignment kann jetzt true sein
                self._changed()
        if self._assigned_by == BY_DEVICE and self._mac is not None:
            now = self._clock()
            if now - self._last_touch >= DEVICE_TOUCH_S:
                self._last_touch = now
                self._store.touch_device(self._mac)

    def _system(self, text: str, level: str) -> None:
        self._emit(("line", "system", level, text, None, None, False, now_local()))

    # ------------------------------------------------------------------ LinkListener

    def link_opened(self, port: str, baud: int) -> None:
        with self._guard():
            self.parser.reset()
            if self._assigned is None:
                self._buffer = []
                self._buffer_since = self._clock()
                self._buffer_count = 0
            self._emit(("session", REASON_CONNECT, None, now_local()))

    def link_closed(self) -> None:
        with self._guard():
            for pl in self.parser.flush():
                self._handle_parsed(pl)
            if self._buffer is not None:
                self._flush_buffer()

    def link_data(self, data: bytes) -> None:
        with self._guard():
            for pl in self.parser.feed(data):
                self._handle_parsed(pl)

    def link_idle(self) -> None:
        if not self.parser.pending and self._buffer is None:
            return
        with self._guard():
            for pl in self.parser.tick():
                self._handle_parsed(pl)
            self._check_buffer()

    def link_event(self, text: str, level: str, status_changed: bool) -> None:
        with self._guard():
            self._system(text, level)
        if status_changed:
            self._changed()

    def link_port_vanished(self) -> None:
        """Port nicht mehr in der Port-Liste: Identität und Zuordnung zurücksetzen.

        Keine Sitzung endet vorzeitig (die nächste beendet sie). Die Strecke beginnt neu,
        der Puffer ist beim nächsten Öffnen wieder aktiv. Läuft im Link-Thread: die
        Baudrate wird nur angestoßen, nicht abgewartet.
        """
        before = self._assigned
        with self._guard():
            if before is not None:
                mon_a = self._manager.monitor(before)
                if mon_a is not None:
                    nr = self._sessions.get(before)
                    mon_a.system_line(
                        f"Board {self._mac or 'unknown'} on {self.port} unplugged — no longer assigned",
                        session=nr,
                    )
                self._sessions.pop(before, None)
            self._set_info(
                identity=ID_UNKNOWN, mac=None, chip=None, assigned=None, assigned_by=None,
                dismissed=False, saw_device_lines=False,
            )
            self._stretch = []
            self._sessions.pop(UNKNOWN_ID, None)
        self._changed([before] if before is not None else [])
        self._manager.sync_baud(self, wait=False)

    def _guard(self) -> _Guard:
        return _Guard(self._lock)


class _Guard:
    """``_lock`` halten; Fehler protokollieren statt den Link-Thread zu beenden."""

    def __init__(self, lock: threading.RLock) -> None:
        self._lk = lock

    def __enter__(self) -> None:
        self._lk.acquire()

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        self._lk.release()
        if exc is not None and isinstance(exc, Exception):
            log.exception("Error processing connection event", exc_info=exc)
            return True
        return False


__all__ = [
    "BUFFER_LINES",
    "BUFFER_SECONDS",
    "BY_DEVICE",
    "BY_FLASH",
    "BY_SELECT",
    "COMMAND_TIMEOUT_S",
    "Connection",
    "ID_FAILED",
    "ID_IDENTIFYING",
    "ID_KNOWN",
    "ID_UNKNOWN",
    "IDENTIFY_TIMEOUT_S",
    "LinkError",
]
