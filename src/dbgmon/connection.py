"""Eine Verbindung je Port: Link, Parser, Identität, Zuordnung, Zeilen-Routing, RAM-Puffer.

Vertrag: docs/spec/spec_rest_geraete.md. Der ``ProjectManager`` hält je Port, den
mindestens ein Projekt festlegt oder den der Port-Wächter automatisch öffnet, genau eine
``Connection``. Sie ist der ``LinkListener``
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

Zuordnung (spec_rest_geraete#Zuordnung), ``assigned_by``: ``firmware`` (Boot-Marker mit
``project=``, ``_firmware_assignment``), ``flash`` (Freigabe zum Flashen), ``device``
(über den Geräte-Eintrag der MAC: letztes Projekt, bzw. Auswahl/Freigabe mit bekannter
MAC), ``select`` (Auswahl ohne bekannte MAC). Ein Gerät kann für mehrere Projekte
eingetragen sein (``device_projects``); eine neue Kombination ist ohne ``force``
``device_owned`` — außer beim Boot-Marker, der ohne Rückfrage einträgt.

Threads und Sperren: Die Link-Callbacks laufen im Link-Thread, Zuordnen/Identifizieren
in API-Threads. ``_lock`` (RLock) macht Routing, Parser, Puffer und Zuordnung atomar;
darunter nimmt der ``Monitor`` des Ziel-Projekts kurz seine eigene Sperre und der
``Store`` seine. Unter ``_lock`` wird **nie** auf ein Link-Future gewartet (der Link-Thread
braucht ``_lock`` für seine Callbacks) — Neu-Öffnen mit anderer Baudrate und das
Identifizieren warten außerhalb. Ordnet ein Boot-Marker im Link-Thread zu, merkt sich
``_handle_parsed`` das nur (``_deferred``); nach dem Verlassen von ``_lock`` meldet der
Callback den Status und stößt die Baudrate nur an (``sync_baud(wait=False)``), ohne zu
warten — das Neu-Öffnen erledigt derselbe Link-Thread danach. Die Projekt-Tabellen des
Managers werden dabei ohne Manager-Sperre gelesen (copy-on-write); Löschen und
Umschlüsseln eines Projekts halten die Sperren aller Verbindungen, ein Projekt kann also
nicht verschwinden, während ``_lock`` gehalten wird. ``_info`` ist eine Blatt-Sperre nur
zum Lesen der Statusfelder (``status()`` aus beliebigen Threads, auch aus Callbacks
anderer Verbindungen) und wird nie zusammen mit einer anderen Sperre angefordert.
"""

from __future__ import annotations

import itertools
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
from .store import END_DEVICE_LEFT, KEEP, REASON_ASSIGN, UNKNOWN_ID, iso, now_local

if TYPE_CHECKING:
    from .projects import ProjectManager

log = logging.getLogger(__name__)

# Identität (Feld ``identity``)
ID_UNKNOWN = "unknown"
ID_IDENTIFYING = "identifying"
ID_KNOWN = "known"
ID_FAILED = "failed"

# Herkunft der Zuordnung (Feld ``assigned_by``)
BY_FIRMWARE = "firmware"
BY_DEVICE = "device"
BY_SELECT = "select"
BY_FLASH = "flash"

BUFFER_SECONDS = 5.0
BUFFER_LINES = 500
COMMAND_TIMEOUT_S = 35.0  # über read_mac (20 s) plus Wiederöffnen
IDENTIFY_TIMEOUT_S = 20.0
DEVICE_TOUCH_S = 60.0  # last_seen eines Geräts höchstens so oft aus Gerätezeilen aktualisieren

_ASSIGN_SEQ = itertools.count(1)  # Reihenfolge der Zuordnungen über alle Verbindungen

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
        self._assigned_seq = 0  # wann zugeordnet (steigend über alle Verbindungen): die jüngste zählt
        self._dismissed = False
        self._saw_device_lines = False

        self._sessions: dict[str, int] = {}  # Ziel-Projekt -> Sitzung dieser Verbindung
        self._stretch: list[int] = []  # Sitzungen in Unknown seit Verlust/ohne Zuordnung
        self._buffer: list[Event] | None = None
        self._buffer_since = 0.0
        self._buffer_count = 0
        self._last_touch = 0.0
        self._identify_future: Future[tuple[bool, str]] | None = None
        # Zuordnung per Boot-Marker im Link-Thread: Projekte (vorher zugeordnet), deren Status
        # nach dem Verlassen von _lock zu melden ist; None = nichts offen
        self._deferred: list[str | None] | None = None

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
    def assigned_seq(self) -> int:
        """Reihenfolge der Zuordnungen (wirksamer Port: die zuletzt zugeordnete Verbindung)."""
        return self._assigned_seq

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
            "pinned": bool(self._manager.projects_on_port(self.port)),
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
        """Identität ``known`` setzen; die Zuordnung folgt spec_rest_geraete#Zuordnung:

        - per ``firmware`` oder ``flash`` an P zugeordnet: bleibt P; das Gerät wird für P
          eingetragen, falls es fehlt;
        - per Auswahl an ein Projekt, für das das Gerät eingetragen ist: bleibt (``device``);
        - sonst, hat die MAC Einträge: ihr letztes Projekt (``device``);
        - ohne Einträge: eine Auswahl (``select``) bleibt, eine ``device``-Zuordnung (anderes
          Board) endet.

        Die Zuordnung setzt ``last_used`` der Kombination (und ``last_seen``). Das Gerät wird
        unter ``_lock`` gelesen: Ein gleichzeitiges ``PUT``/``DELETE`` eines Geräts
        (``device_changed`` danach) kann so nicht von einem veralteten Stand überholt werden."""
        mac = normalize_mac(mac)
        with self._lock:
            before = self._assigned
            self._set_info(identity=ID_KNOWN, mac=mac, chip=chip)
            pids = _project_ids(self._store.get_device(mac))
            target, by = self._assigned, self._assigned_by
            if target is not None and by in (BY_FIRMWARE, BY_FLASH):
                self._store.upsert_device(mac, target, chip=chip if chip is not None else KEEP)
            elif target is not None and target in pids:
                by = BY_DEVICE
            elif pids:
                target, by = pids[0], BY_DEVICE
            elif by == BY_DEVICE:  # anderes Board ohne Eintrag: Zuordnung endet
                target, by = None, None
            self._set_assignment(target, by)
            self._store.touch_device(mac, chip, project_id=target)
            self._last_touch = self._clock()
        self._after_assignment(before)

    # ------------------------------------------------------------------ Zuordnung

    def assign(
        self, project_id: str, by: str = BY_SELECT, force: bool = False, check_released: bool = True
    ) -> bool:
        """Verbindung dem Projekt zuordnen (Auswahl, Flash).

        Identität ``known`` (dann ``device``): Ist das Gerät für das Projekt eingetragen oder
        für gar keins, wird zugeordnet (bzw. zuerst eingetragen). Ist es nur für andere
        Projekte eingetragen, ist das ``device_owned`` — außer mit ``force``: Dann wird es
        **zusätzlich** eingetragen, die anderen Projekte behalten es. Sonst gilt ``by``.
        Die Zuordnung macht das Projekt zum letzten der MAC (``last_used``).
        Weicht die Baudrate ab, öffnet der Link neu; während einer Freigabe ist das
        ``port_released`` (nichts ändert sich) — ohne ``check_released`` (Freigabe zum
        Flashen) gilt die Zuordnung trotzdem, die Baudrate folgt beim ``acquire``.

        Ergebnis: ``True``, wenn per ``force`` eine neue Kombination eingetragen wurde.
        """
        with self._lock:
            before, forced = self._assign_locked(project_id, by, force, check_released)
        self._after_assignment(before)
        return forced

    def _assign_locked(
        self, project_id: str, by: str, force: bool, check_released: bool
    ) -> tuple[str | None, bool]:
        """Kern von ``assign`` (unter ``_lock``): ``(vorher zugeordnet, per force eingetragen)``."""
        if project_id == UNKNOWN_ID:
            raise ProjectError("invalid_param", "A connection cannot be assigned to the system project")
        mon = self._manager.monitor(project_id)
        if mon is None:
            raise ProjectError("not_found", f"Project {project_id} does not exist")
        before = self._assigned
        forced = False
        st = self.link.status()
        if check_released and before != project_id and mon.baud != st.baud and st.state == RELEASED:
            raise ProjectError(
                "port_released",
                f"Port {self.port} is currently released — the baud rate cannot change now",
            )
        mac = self._mac if self._identity == ID_KNOWN else None
        if mac is not None:
            pids = _project_ids(self._store.get_device(mac))
            if project_id not in pids:
                if pids and not force:
                    raise self._manager.device_owned_error(mac, pids, project_id)
                forced = bool(pids)
                self._store.upsert_device(mac, project_id, chip=self._chip if self._chip else KEEP)
            by = BY_DEVICE
        self._set_assignment(project_id, by)
        if mac is not None:
            self._store.touch_device(mac, project_id=project_id)
            self._last_touch = self._clock()
        return before, forced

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
    ) -> tuple[str | None, bool] | None:
        """Flash-Schutz und Freigabe (der Aufrufer hält die Manager-Sperre).

        Unter ``_lock`` atomar: Zuordnung zum Projekt wie ``assign`` mit ``flash``
        (``device_owned`` für eine neue Kombination ohne ``force``, mit ``force`` wird sie
        zusätzlich eingetragen; eine unbekannte MAC wird eingetragen) und das
        Freigabe-Kommando an den Link. Gewartet wird außerhalb von ``_lock``; die Baudrate
        folgt beim ``acquire``.

        Läuft gerade ein Ermitteln der Identität, ist das Ergebnis ``None`` (der Aufrufer
        wartet es ab und versucht es erneut) — außer mit ``final``. Sonst
        ``(mac, per force eingetragen)``; ``mac`` ist die Identität zum Zeitpunkt der Freigabe.
        """
        return self._protected(project_id, force, final, lambda: self.link.release(timeout_s))

    def begin_flash(
        self, project_id: str, force: bool, final: bool = False, check: Callable[[], None] | None = None
    ) -> tuple[str | None, bool] | None:
        """Flash-Schutz wie ``release_for_flash``, dann ``Link.flash_begin`` statt der Freigabe
        (Daemon-Flash, spec_rest_flash). ``check`` läuft unter ``_lock`` vor der Zuordnung und
        darf mit einem Fehler abbrechen (dann ändert sich nichts)."""
        return self._protected(project_id, force, final, self.link.flash_begin, check)

    def _protected(
        self,
        project_id: str,
        force: bool,
        final: bool,
        command: Callable[[], Future[Any]],
        check: Callable[[], None] | None = None,
    ) -> tuple[str | None, bool] | None:
        """Gemeinsamer Kern von ``release_for_flash`` und ``begin_flash``: unter ``_lock``
        zuordnen (``flash``) und das Link-Kommando abschicken, außerhalb darauf warten."""
        with self._lock:
            if self._identity == ID_IDENTIFYING and not final:
                return None
            if check is not None:
                check()
            before, forced = self._assign_locked(project_id, BY_FLASH, force, check_released=False)
            mac = self._mac if self._identity == ID_KNOWN else None
            fut = command()
        try:
            fut.result(COMMAND_TIMEOUT_S)
        finally:
            self._after_assignment(before)
        return mac, forced

    def flash_line(self, project_id: str, text: str, level: str = "info") -> dict[str, Any] | None:
        """system-Zeile des Daemon-Flashs (Start/Ende) in die laufende Sitzung dieser
        Verbindung im Projekt schreiben (ohne Puffer; der Port ist zu). Fehlt das Projekt,
        gilt das Routing-Ziel. Ergebnis: die Zeile (``None``, wenn nichts geschrieben wurde)."""
        with self._lock:
            if self._buffer is not None:  # kann nach dem Schließen nicht sein; sicher ist sicher
                self._flush_buffer()
            mon = self._manager.monitor(project_id)
            if mon is None:
                project_id = self.target
                mon = self._manager.monitor(project_id)
                if mon is None:
                    return None
            return mon.system_line(text, level, session=self._sessions.get(project_id))

    def dismiss(self) -> None:
        """Popup verwerfen: ``needs_assignment`` bleibt ``false``, bis der Port verschwindet."""
        with self._lock:
            self._set_info(dismissed=True)
        self._changed()

    def device_changed(self, mac: str) -> None:
        """Die Einträge eines Geräts haben sich geändert (``PUT``/``DELETE``, Projekt gelöscht).

        Ist die Verbindung per ``device`` oder gar nicht zugeordnet, folgt sie dem letzten
        Projekt der MAC (ohne Einträge: nicht zugeordnet). ``firmware``, ``flash`` und
        ``select`` bleiben."""
        mac = normalize_mac(mac)
        with self._lock:
            before = self._assigned
            if self._identity != ID_KNOWN or self._mac != mac:
                return
            if before is not None and self._assigned_by != BY_DEVICE:
                return
            pids = _project_ids(self._store.get_device(mac))
            if pids:
                self._set_assignment(pids[0], BY_DEVICE)
                self._store.touch_device(mac, project_id=pids[0])
            else:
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

    def _set_assignment(self, new: str | None, by: str | None, session_follows: bool = False) -> str | None:
        """Zuordnung wechseln (unter ``_lock``): altes Projekt bekommt eine system-Zeile und
        ``device_left``, die Strecke aus ``Unknown`` wandert ins neue Projekt (bzw. eine
        Sitzung ``assign`` beginnt), ein aktiver Puffer wird ins neue Ziel geschrieben.

        ``session_follows`` (Boot-Marker, der eine Sitzung beginnt): Ohne Strecke beginnt keine
        Sitzung ``assign`` — die des Markers folgt sofort —, und die system-Zeile „assigned“
        schreibt nicht diese Methode: Sie liefert ihren Text, der Aufrufer schreibt ihn nach
        dem Sitzungsbeginn. Sonst ist das Ergebnis ``None``."""
        old = self._assigned
        if old == new:
            self._set_info(assigned_by=by if new is not None else None)
            return None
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
        self._set_info(
            assigned=new, assigned_by=by if new is not None else None,
            assigned_seq=next(_ASSIGN_SEQ) if new is not None else 0,
        )
        if new is None:
            self._begin_unknown_stretch()
            return None
        mon_b = self._manager.monitor(new)
        assert mon_b is not None
        if self._stretch:
            self._move_stretch(new)
        elif self._buffer is None and self.link.status().open_port is not None and not session_follows:
            self._apply(new, ("session", REASON_ASSIGN, None, now_local()))
        if self._buffer is not None:
            self._flush_buffer()
        text = f"Board {board} on {self.port} assigned ({by})"
        if session_follows:
            return text
        mon_b.system_line(text, session=self._sessions.get(new))
        return None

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
        """Eine Zeile vom Board verteilen (unter ``_lock``, im Link-Thread).

        Meldet der Boot-Marker ein Projekt, wechselt die Zuordnung **vor** dem Schreiben der
        Marker-Sitzung und der Marker-Zeile (``_firmware_assignment``); beide landen so
        schon im neuen Projekt."""
        when = now_local()
        note = None
        if pl.project_id is not None:
            note = self._firmware_assignment(pl.project_id, session_follows=pl.session_start is not None)
        if pl.session_start is not None:
            self._emit(("session", pl.session_start, pl.boot_reason, when))
        elif pl.boot_reason is not None:
            self._emit(("boot", pl.boot_reason))
        if note is not None:
            self._system(*note)
        self._emit(("line", "device", pl.level, pl.text, pl.raw, pl.device_ms, pl.partial, when))
        if not self._saw_device_lines:
            self._set_info(saw_device_lines=True)
            if self._assigned is None:  # needs_assignment kann jetzt true sein
                self._changed()
        if self._assigned is not None and self._identity == ID_KNOWN and self._mac is not None:
            now = self._clock()
            if now - self._last_touch >= DEVICE_TOUCH_S:
                self._last_touch = now
                self._store.touch_device(self._mac, project_id=self._assigned)

    def _firmware_assignment(self, project_id: str, session_follows: bool) -> tuple[str, str] | None:
        """Boot-Marker mit ``project=`` (unter ``_lock``, im Link-Thread).

        Kennt der Daemon das Projekt, wird die Verbindung ihm zugeordnet (``firmware``) und —
        bei bekannter MAC — das Gerät ohne Rückfrage dafür eingetragen; Status und Baudrate
        folgen nach dem Verlassen von ``_lock`` (``_run_deferred``). Ein unbekanntes Projekt
        ändert nichts; die Null-UUID des System-Projekts wird ignoriert.

        Ergebnis: eine system-Zeile ``(text, level)``, die der Aufrufer nach dem
        Sitzungsbeginn schreibt (``assigned (firmware)`` bzw. die Warnung), sonst ``None``.
        """
        if project_id == UNKNOWN_ID:
            return None
        if self._manager.monitor(project_id) is None:
            return f"Board reports project {project_id}, which is not known here", "warn"
        mac = self._mac if self._identity == ID_KNOWN else None
        if mac is not None:
            self._store.upsert_device(mac, project_id, chip=self._chip if self._chip else KEEP)
        before = self._assigned
        changed = before != project_id or self._assigned_by != BY_FIRMWARE
        text = self._set_assignment(project_id, BY_FIRMWARE, session_follows=session_follows)
        if mac is not None:
            self._store.touch_device(mac, project_id=project_id)
            self._last_touch = self._clock()
        if changed or mac is not None:  # Status (auch devices des Projekts), ggf. Baudrate
            self._deferred = [*(self._deferred or []), before]
        return (text, "info") if text is not None else None

    def _run_deferred(self) -> None:
        """Nach einem Link-Callback, außerhalb von ``_lock``: Status an die Betroffenen einer
        Zuordnung per Boot-Marker, Baudrate nur anstoßen (wir sind im Link-Thread)."""
        with self._lock:
            pending, self._deferred = self._deferred, None
        if pending is None:
            return
        try:
            self._changed([p for p in pending if p is not None])
            self._manager.sync_baud(self, wait=False)
        except Exception:  # den Link-Thread nicht beenden
            log.exception("Error after a boot marker assignment")

    def _system(self, text: str, level: str) -> None:
        self._emit(("line", "system", level, text, None, None, False, now_local()))

    # ------------------------------------------------------------------ LinkListener

    def link_opened(self, port: str, baud: int, new_session: bool = True) -> None:
        """Parser zurücksetzen, ohne Zuordnung den Puffer starten; bei ``new_session`` eine
        Sitzung ``connect`` beginnen (nicht beim Wiederöffnen nach dem Flashen — dort
        beginnt die nächste Sitzung erst mit der Boot-Erkennung des Parsers)."""
        with self._guard():
            self.parser.reset()
            if self._assigned is None:
                self._buffer = []
                self._buffer_since = self._clock()
                self._buffer_count = 0
            if new_session:
                self._emit(("session", REASON_CONNECT, None, now_local()))

    def link_closed(self) -> None:
        with self._guard():
            for pl in self.parser.flush():
                self._handle_parsed(pl)
            if self._buffer is not None:
                self._flush_buffer()
        self._run_deferred()

    def link_data(self, data: bytes) -> None:
        with self._guard():
            for pl in self.parser.feed(data):
                self._handle_parsed(pl)
        self._run_deferred()

    def link_idle(self) -> None:
        if not self.parser.pending and self._buffer is None:
            return
        with self._guard():
            for pl in self.parser.tick():
                self._handle_parsed(pl)
            self._check_buffer()
        self._run_deferred()

    def link_event(self, text: str, level: str, status_changed: bool) -> None:
        if text:  # leer: nur Statuswechsel (nach/aus flashing), keine Zeile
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


def _project_ids(device: dict[str, Any] | None) -> list[str]:
    """Projekte, für die ein Gerät eingetragen ist, das letzte zuerst (ohne Gerät: leer)."""
    return [e["project_id"] for e in device["projects"]] if device is not None else []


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
    "BY_FIRMWARE",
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
