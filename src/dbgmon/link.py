"""Serielle Verbindung: Öffnen ohne DTR/RTS, Lese-Schleife, Wiederverbinden, Freigabe-Lease.

Threading-Modell: Ein einziger Worker-Thread besitzt das Serial-Objekt. Alle
Operationen anderer Threads (Freigeben, Zurückholen, Konfigurieren, Senden, Reset)
gehen als Kommando in eine Queue und liefern ein ``concurrent.futures.Future``. Damit
greift nie mehr als ein Thread gleichzeitig auf den Port zu, und ``release`` kann erst
antworten, wenn der Port wirklich geschlossen ist.

Ereignisse meldet der Link an einen ``LinkListener`` (Aufruf im Worker-Thread).

Ohne Port steht der Link im Zustand ``no_port``: Er öffnet nichts, versucht nichts erneut
und hat keinen ``last_error``. ``drop_port`` schließt den Port und entfernt ihn (Port
entfernen, Port-Übernahme durch ein anderes Projekt).

Identifizieren (``identify``): Der Link schließt den Port, wechselt nach ``identifying``,
lässt im Worker-Thread den ``MacReader`` laufen (``esptool``) und öffnet den Port danach
wieder (``connecting`` → ``connected``) — auch wenn das Lesen scheitert. Solange es
läuft, sind ``send``/``reset`` sofort ``port_not_connected``; andere Kommandos warten.

Flashen (``flash_begin``/``flash_end``): ``flash_begin`` schließt den Port und wechselt
nach ``flashing``; geflasht wird außerhalb des Links (eigener Thread/Kindprozess), der
Worker-Thread blockiert also nicht. Solange ``flashing`` gilt, öffnet der Link nichts,
versucht nichts erneut und prüft die Präsenz nicht (natives USB meldet sich beim Flashen
neu an). ``send``/``reset`` sind sofort ``port_not_connected``; ``release``, ``acquire``,
``identify``, ``configure`` und ``drop_port`` scheitern mit ``port_flashing``; ``stop``
geht immer. ``flash_end`` wechselt nach ``connecting`` und versucht das Öffnen eine
kurze Zeit lang wiederholt (Windows meldet direkt nach dem Schließen durch esptool teils
„Access is denied“); gelingt es, folgt auf Wunsch der RTS-Reset-Puls, damit die
Startausgabe der neuen Firmware vollständig im Log landet; dieses Wiederöffnen beginnt
keine neue Sitzung (``link_opened(..., new_session=False)``). Gelingt es nicht, gilt das
normale Wiederverbinden wie nach einem gescheiterten Öffnen (ohne Puls). Die Wechsel nach
und aus ``flashing`` melden nur den Status, ohne „State …“-Zeile (``quiet``).

Port-Präsenz: Ob der Port noch in der Port-Liste des Systems steht (``port_lister``,
Standard ``serial.tools.list_ports.comports()``, Vergleich ohne Beachtung der
Schreibweise), prüft der Link nach einem Lesefehler (Verbindung verloren), nach jedem
gescheiterten Öffnen und während einer Freigabe höchstens einmal je Sekunde. Fehlt er,
meldet ``link_port_vanished()`` das einmal je Verschwinden; sobald der Port wieder da
ist (gefunden oder geöffnet), ist die Meldung wieder scharf. Am Anfang gilt der Port als
vorhanden — fehlt er schon beim Start, kommt die Meldung beim ersten gescheiterten
Öffnen. URL-Ports (``://``) verschwinden nie. Neu-Öffnen mit anderer Baudrate (gleicher
Port) ist kein Verschwinden; ein neuer Port macht die Meldung wieder scharf.
``vanished()`` meldet das Verschwinden von außen (Port-Wächter, bevor er eine
automatische Verbindung schließt) — im Worker-Thread und mit derselben Sperre gegen eine
zweite Meldung, also höchstens einmal je Verschwinden.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import serial

from .identify import IdentifyResult, MacReader

log = logging.getLogger(__name__)

CONNECTED = "connected"
CONNECTING = "connecting"
IDENTIFYING = "identifying"
FLASHING = "flashing"
RELEASED = "released"
NO_PORT = "no_port"

NO_PORT_TEXT = "no port configured"
READ_TIMEOUT = 0.05
RESET_PULSE_S = 0.1
PRESENCE_INTERVAL_S = 1.0  # Präsenzprüfung während einer Freigabe
REOPEN_PAUSE_S = 0.15  # Pause zwischen Öffnungsversuchen nach dem Flashen

PortLister = Callable[[], Iterable[str]]
"""Liefert die Gerätenamen der Ports, die das System gerade kennt (z. B. ``COM3``)."""


def system_ports() -> list[str]:
    """Ports laut ``serial.tools.list_ports.comports()`` (Feld ``device``)."""
    from serial.tools import list_ports

    return [p.device for p in list_ports.comports()]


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
    def link_opened(self, port: str, baud: int, new_session: bool = True) -> None:
        """Port geöffnet. ``new_session`` falsch (Wiederöffnen nach dem Flashen): keine neue
        Sitzung — die nächste beginnt erst mit der Boot-Erkennung des Parsers."""
        ...

    def link_closed(self) -> None: ...

    def link_data(self, data: bytes) -> None: ...

    def link_idle(self) -> None: ...

    def link_event(self, text: str, level: str, status_changed: bool) -> None:
        """Ereignis als system-Zeile; leerer ``text``: keine Zeile, nur Statuswechsel."""
        ...

    def link_port_vanished(self) -> None: ...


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
        port_lister: PortLister = system_ports,
    ):
        self._listener = listener
        self._factory = serial_factory
        self._retry_interval = retry_interval
        self._clock = clock
        self._port_lister = port_lister
        self._cmds: queue.Queue[_Cmd] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._ser: SerialLike | None = None
        self._next_attempt = 0.0
        self._vanished = False  # Verschwinden schon gemeldet (bis der Port wieder da ist)
        self._next_presence = 0.0  # nächste Präsenzprüfung während einer Freigabe

        self._lock = threading.Lock()  # schützt die Statusfelder für Leser anderer Threads
        self._port = port
        self._baud = baud
        self._state = CONNECTING if port else NO_PORT
        self._state_since = datetime.now().astimezone()
        self._lease_until: float | None = None
        self._last_error: str | None = None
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

    def configure(
        self, port: str | None = None, baud: int | None = None, note: str | None = None
    ) -> Future[LinkStatus]:
        """Port/Baud setzen (``None``: unverändert) und neu öffnen; ``note`` als Zeile davor."""
        return self._submit("configure", port, baud, note)

    def drop_port(
        self, note: str | None = None, baud: int | None = None, refuse_released: bool = False
    ) -> Future[LinkStatus]:
        """Port schließen und entfernen → ``no_port``; ``note`` ersetzt „Port … entfernt“.

        ``refuse_released``: im Zustand ``released`` nichts tun, ``LinkError(port_released)``.
        """
        return self._submit("drop_port", note, baud, refuse_released)

    def vanished(self) -> Future[bool]:
        """Der Port fehlt in der Port-Liste (Port-Wächter, vor dem Schließen):
        ``link_port_vanished`` melden, falls dieses Verschwinden noch nicht gemeldet ist.
        Ergebnis ``True``, wenn jetzt gemeldet wurde."""
        return self._submit("vanished")

    def release(self, timeout_s: float, port: str | None = None) -> Future[bool]:
        return self._submit("release", timeout_s, port)

    def acquire(self) -> Future[LinkStatus]:
        return self._submit("acquire")

    def send(self, data: bytes) -> Future[int]:
        return self._reject_not_connected() or self._submit("send", data)

    def reset(self) -> Future[None]:
        return self._reject_not_connected() or self._submit("reset")

    def flash_begin(self, note: str | None = None) -> Future[None]:
        """Port schließen und nach ``flashing`` wechseln; ``note`` als Zeile davor.

        Geflasht wird außerhalb des Links; danach ``flash_end``. ``LinkError``:
        ``no_port_configured`` ohne Port, ``port_released`` während einer Freigabe,
        ``port_flashing`` wenn schon geflasht wird.
        """
        return self._submit("flash_begin", note)

    def flash_end(
        self, pulse_reset: bool, reopen_timeout_s: float = 2.0, baud: int | None = None
    ) -> Future[LinkStatus]:
        """Flashen beenden: ``connecting``, Öffnen bis ``reopen_timeout_s`` wiederholen.

        Gelingt das Öffnen, ist der Zustand ``connected`` und bei ``pulse_reset`` folgt
        der RTS-Puls (Zeile „Reset after flashing (RTS 100 ms)“). Dieses Wiederöffnen
        beginnt keine neue Sitzung (``link_opened(..., new_session=False)``): „State
        connected“ und der Reset stehen in der Sitzung des Flashs, die nächste beginnt erst
        mit der Boot-Erkennung des Parsers. Sonst bleibt der Link in ``connecting`` und
        verbindet wie nach einem gescheiterten Öffnen neu (ohne Puls, mit der üblichen
        ``connect``-Sitzung). ``baud`` (nicht ``None``) gilt ab dem Wiederöffnen — so
        öffnet der Port gleich mit der Baudrate, die nach dem Flash gilt, und die
        Startausgabe nach dem Puls geht nicht durch ein zweites Öffnen verloren. Nur in
        ``flashing`` gültig, sonst ``LinkError(internal)``.
        """
        return self._submit("flash_end", pulse_reset, reopen_timeout_s, baud)

    def identify(self, reader: MacReader, timeout_s: float) -> Future[IdentifyResult]:
        """MAC am Port lesen: Port schließen, ``identifying``, ``reader(port, timeout_s)``,
        Port wieder öffnen.

        Ergebnis ``IdentifyResult``, Fehler des Lesens als ``IdentifyError`` — in beiden
        Fällen ist der Port danach wieder offen (bzw. ``connecting``). ``LinkError``:
        ``port_released`` während einer Freigabe, ``no_port_configured`` ohne Port.
        """
        return self._submit("identify", reader, timeout_s)

    def _reject_not_connected(self) -> Future[Any] | None:
        """Während ``identifying``/``flashing`` sofort scheitern statt in die Queue zu gehen."""
        with self._lock:
            state = self._state
            if state not in (IDENTIFYING, FLASHING):
                return None
            port = self._port or "-"
        fut: Future[Any] = Future()
        message = f"Port {port} is not connected (state: {state})"
        fut.set_exception(LinkError("port_not_connected", message))
        return fut

    # ------------------------------------------------------------------ Worker

    def _submit(self, name: str, *args: Any) -> Future[Any]:
        fut: Future[Any] = Future()
        if self._thread is None and name != "stop":
            fut.set_exception(LinkError("internal", "Link is not running"))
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
                        if self._port is None:  # Sicherheitsnetz: release verlangt einen Port
                            self._set_state(NO_PORT, "release expired")
                            continue
                        self._set_state(CONNECTING, "release expired")
                        self._try_open()
                        continue
                    if now >= self._next_presence:
                        self._next_presence = now + PRESENCE_INTERVAL_S
                        self._check_presence()
                    wait = min(remaining, max(0.0, self._next_presence - now))
                elif self._state == FLASHING or self._port is None:
                    wait = None  # flashing: esptool hat den Port; kein Port: nichts zu öffnen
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
            self._close("daemon stopped", new_state=None)
            while True:
                try:
                    cmd = self._cmds.get_nowait()
                except queue.Empty:
                    break
                if not cmd.future.done():
                    cmd.future.set_exception(LinkError("internal", "Link was stopped"))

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
            self._set_state(CONNECTING, f"connection lost: {self._last_error}", level="warn")
            self._next_attempt = self._clock() + self._retry_interval
            self._check_presence()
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
            self._open_failed(port, exc)
            return
        self._attach(ser, port)

    def _open_failed(self, port: str, exc: BaseException) -> None:
        """Gescheitertes Öffnen melden (derselbe Fehler nur einmal), Präsenz prüfen."""
        msg = _error_text(exc)
        if msg != self._last_error:
            self._set_error(msg)
            self._listener.link_event(f"Cannot open port {port}: {msg}", "warn", True)
        self._check_presence()

    def _attach(self, ser: SerialLike, port: str, new_session: bool = True) -> None:
        """Geöffneten Port übernehmen → ``connected``; ``new_session`` geht an ``link_opened``."""
        self._ser = ser
        self._vanished = False  # geöffnet heißt vorhanden
        with self._lock:
            self._open_port = port
            self._last_error = None
        self._listener.link_opened(port, self._baud, new_session)
        self._set_state(CONNECTED, f"{port} opened at {self._baud} baud")

    def _check_presence(self) -> None:
        """Steht der Port noch in der Port-Liste? Wenn nicht: einmal ``link_port_vanished``."""
        port = self._port
        if port is None or "://" in port:
            return
        try:
            present = {name.casefold() for name in self._port_lister()}
        except Exception:  # Liste nicht lesbar: nichts folgern
            log.exception("Could not list serial ports")
            return
        if port.casefold() in present:
            self._vanished = False
            return
        self._report_vanished()

    def _report_vanished(self) -> bool:
        """``link_port_vanished`` einmal je Verschwinden melden; ``True``, wenn jetzt gemeldet."""
        if self._vanished:
            return False
        self._vanished = True
        try:
            self._listener.link_port_vanished()
        except Exception:  # der Worker-Thread darf nicht sterben
            log.exception("Listener error (port vanished)")
        return True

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

    def _set_state(self, state: str, detail: str, level: str = "info", quiet: bool = False) -> None:
        """Zustand wechseln; ein Wechsel meldet ``link_event`` mit „State …“.

        ``quiet`` (Wechsel nach und aus ``flashing``): ``link_event`` mit leerem Text — nur
        der Status ändert sich, es entsteht keine Zeile (die Flash-Zeilen stehen an ihrer
        Stelle, spec_rest#Port-Zustände).
        """
        with self._lock:
            changed = state != self._state
            self._state = state
            if changed:
                self._state_since = datetime.now().astimezone()
            if state != RELEASED:
                self._lease_until = None
        if changed:
            text = ""
            if not quiet:
                text = f"State {state}"
                if detail:
                    text += f": {detail}"
            self._listener.link_event(text, level, True)

    # ------------------------------------------------------------------ Kommandos

    def _cmd_stop(self) -> None:
        self._stopping = True

    def _cmd_vanished(self) -> bool:
        # im Worker-Thread: zusammen mit _check_presence höchstens eine Meldung je Verschwinden
        return self._report_vanished()

    def _refuse_flashing(self) -> None:
        if self._state == FLASHING:
            raise LinkError("port_flashing", f"Port {self._port} is being flashed")

    def _cmd_release(self, timeout_s: float, port: str | None) -> bool:
        if port is not None and (self._port is None or port.casefold() != self._port.casefold()):
            return False
        if self._port is None:
            raise LinkError("no_port_configured", "No port is configured — nothing to release")
        self._refuse_flashing()
        was_released = self._state == RELEASED
        until = self._clock() + timeout_s
        self._close(None, new_state=None)
        with self._lock:
            self._lease_until = until
        if was_released:
            self._listener.link_event(f"Release extended to {timeout_s:g} s", "info", True)
        else:
            self._set_state(RELEASED, f"port {self._port} released for {timeout_s:g} s")
        return True

    def _cmd_acquire(self) -> LinkStatus:
        if self._port is None:
            raise LinkError("no_port_configured", "No port is configured")
        self._refuse_flashing()
        if self._state == RELEASED:
            self._set_state(CONNECTING, "release ended")
            self._try_open()
        return self.status()

    def _cmd_configure(self, port: str | None, baud: int | None, note: str | None = None) -> LinkStatus:
        self._refuse_flashing()
        if port is not None and (self._port is None or port.casefold() != self._port.casefold()):
            self._vanished = False  # anderer Port: Meldung wieder scharf
        with self._lock:
            if port is not None:
                self._port = port
            if baud is not None:
                self._baud = baud
        self._close(None, new_state=None)
        if note:
            self._listener.link_event(note, "info", False)
        where = f"port {self._port}" if self._port else NO_PORT_TEXT
        self._listener.link_event(f"Configuration: {where}, {self._baud} baud", "info", False)
        self._set_error(None)
        if self._port is None:  # nur die Baudrate eines Projekts ohne Port geändert
            self._set_state(NO_PORT, NO_PORT_TEXT)
            return self.status()
        if self._state != CONNECTING:
            self._set_state(CONNECTING, "new configuration")
        self._try_open()
        return self.status()

    def _cmd_drop_port(self, note: str | None, baud: int | None, refuse_released: bool) -> LinkStatus:
        self._refuse_flashing()
        if refuse_released and self._state == RELEASED:
            raise LinkError("port_released", f"Port {self._port} is currently released")
        old = self._port
        if old is None:  # schon ohne Port: nur die Baudrate übernehmen, keine Zeile
            with self._lock:
                if baud is not None:
                    self._baud = baud
            return self.status()
        self._close(None, new_state=None)
        self._vanished = False
        with self._lock:
            self._port = None
            if baud is not None:
                self._baud = baud
            self._last_error = None
        self._listener.link_event(note or f"Port {old} removed", "info", False)
        self._set_state(NO_PORT, NO_PORT_TEXT)
        return self.status()

    def _cmd_identify(self, reader: MacReader, timeout_s: float) -> IdentifyResult:
        port = self._port
        if port is None:
            raise LinkError("no_port_configured", "No port is configured — nothing to identify")
        if self._state == RELEASED:
            raise LinkError("port_released", f"Port {port} is currently released")
        self._refuse_flashing()
        self._close(None, new_state=None)
        self._set_state(IDENTIFYING, f"reading the board's MAC on {port}")
        try:
            return reader(port, timeout_s)
        finally:
            self._set_error(None)
            self._set_state(CONNECTING, "identification finished")
            self._try_open()

    def _cmd_flash_begin(self, note: str | None) -> None:
        port = self._port
        if port is None:
            raise LinkError("no_port_configured", "No port is configured — nothing to flash")
        if self._state == RELEASED:
            raise LinkError("port_released", f"Port {port} is currently released")
        self._refuse_flashing()
        self._close(None, new_state=None)
        if note:
            self._listener.link_event(note, "info", False)
        self._set_error(None)
        self._set_state(FLASHING, f"flashing via esptool on {port}", quiet=True)

    def _cmd_flash_end(
        self, pulse_reset: bool, reopen_timeout_s: float, baud: int | None = None
    ) -> LinkStatus:
        port = self._port
        if self._state != FLASHING or port is None:
            raise LinkError("internal", f"Port {port or '-'} is not being flashed (state: {self._state})")
        if baud is not None:
            with self._lock:
                self._baud = baud
        self._set_state(CONNECTING, "flashing finished", quiet=True)
        deadline = self._clock() + max(0.0, reopen_timeout_s)
        while True:
            try:
                ser = self._factory(port, self._baud)
            except Exception as exc:  # direkt nach esptool oft noch belegt: kurz warten
                left = deadline - self._clock()
                if left <= 0:
                    # Zeit um: normales Wiederverbinden wie nach gescheitertem Öffnen
                    self._next_attempt = self._clock() + self._retry_interval
                    self._open_failed(port, exc)
                    return self.status()
                time.sleep(min(REOPEN_PAUSE_S, left))
                continue
            self._attach(ser, port, new_session=False)  # Zeilen bleiben in der Flash-Sitzung
            if pulse_reset:
                try:
                    self._pulse_reset("Reset after flashing (RTS 100 ms)")
                except Exception as exc:  # Port ist offen; ein Lesefehler folgt ggf. von selbst
                    self._listener.link_event(
                        f"Reset after flashing failed: {_error_text(exc)}", "warn", False
                    )
            return self.status()

    def _require_open(self) -> SerialLike:
        if self._ser is None:
            port = self._port or "-"
            raise LinkError("port_not_connected", f"Port {port} is not connected (state: {self._state})")
        return self._ser

    def _cmd_send(self, data: bytes) -> int:
        ser = self._require_open()
        n = ser.write(data)
        ser.flush()
        return len(data) if n is None else n

    def _cmd_reset(self) -> None:
        self._pulse_reset("Reset triggered (RTS 100 ms)")

    def _pulse_reset(self, event_text: str) -> None:
        ser = self._require_open()
        # ESP32-Auto-Reset: EN folgt RTS, solange DTR inaktiv ist
        ser.dtr = False
        ser.rts = True
        time.sleep(RESET_PULSE_S)
        ser.rts = False
        self._listener.link_event(event_text, "info", False)


def _error_text(exc: BaseException) -> str:
    text = str(exc).strip()
    return text or type(exc).__name__
