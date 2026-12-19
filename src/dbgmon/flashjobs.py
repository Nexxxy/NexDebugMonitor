"""Daemon-Flash: Job-Registry und Ablauf je Job im Hintergrund-Thread (spec_rest_flash).

``FlashJobs`` gehört dem ``ProjectManager``. Der Manager prüft den Auftrag, wendet den
Flash-Schutz an und schaltet den Link nach ``flashing`` (``Link.flash_begin``); dann
übernimmt ``FlashJobs``:

- **Registry**: Jobs nur im Speicher, die letzten ``JOBS_MAX``; je Port (ohne Beachtung
  der Schreibweise) höchstens ein laufender (``reserve`` → sonst ``flash_running``). Der
  Port bleibt reserviert, bis der Link nach dem Flash wieder geöffnet ist.
- **Ablauf** (``_run``, eigener Thread): der ``FlashRunner`` (Kindprozess ``esptool``)
  meldet Ereignisse, der ``ProgressAggregator`` bündelt sie, gedrosselt geht
  ``("flash", FlashJob)`` an das Projekt, in dessen Verlauf die Flash-Zeilen stehen
  (ohne Verbindung: ``Unknown``). Am Ende: Job ``done``/``failed``, system-Zeile
  „Flash finished …“ bzw. „Flash failed …“, letzte ``flash``-Nachricht, dann
  ``Link.flash_end`` (Port öffnen, bei ``--after no-reset`` RTS-Reset) — auch nach einem
  Fehler. Ausnahmen beenden den Job trotzdem; der Link bleibt nie in ``flashing``.
- **Daemon-Stopp** (``stop``): laufende Flashs abbrechen (``cancel``), kurz auf die
  Threads warten; der Job endet ``failed`` mit „daemon shutting down“, der Link wird nicht
  wieder geöffnet (der Manager stoppt ihn danach; das Board bleibt im Download-Modus).

Sperren: ``_lock`` ist eine Blatt-Sperre für Registry und Reservierungen. Der Thread
braucht die Manager-Sperre nicht (Monitore und Verbindungen liest der Manager ohne Sperre).
"""

from __future__ import annotations

import collections
import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .connection import COMMAND_TIMEOUT_S, Connection
from .errors import ProjectError
from .flash import (
    AFTER_NO_RESET,
    DEFAULT_TIMEOUT_S,
    JOB_DONE,
    JOB_FAILED,
    JOB_RUNNING,
    FlashJob,
    FlashRequest,
    FlashRunner,
    ProgressAggregator,
)
from .store import iso, now_local

if TYPE_CHECKING:
    from .projects import ProjectManager

log = logging.getLogger(__name__)

JOBS_MAX = 20
STOP_JOIN_S = 5.0  # so lange wartet der Daemon-Stopp insgesamt auf abgebrochene Flashs
SHUTDOWN_ERROR = "daemon shutting down"

AfterMode = Callable[[str], str]


def new_job_id() -> str:
    return uuid.uuid4().hex[:12]


def start_text(job: FlashJob, request: FlashRequest) -> str:
    """Text der system-Zeile beim Start (spec_rest_flash#Ablauf)."""
    n = len(request.images)
    return (
        f"Flash started: {n} {'file' if n == 1 else 'files'}, {request.total_bytes} bytes, "
        f"chip {request.chip}, {request.baud} baud (job {job.id})"
    )


@dataclass(eq=False)
class FlashRun:
    """Ein laufender Flash: Job, Auftrag und Verbindung (``None``: kein Projekt trägt den
    Port ein — keine Zeilen, nichts wieder zu öffnen)."""

    job: FlashJob
    request: FlashRequest
    port: str
    conn: Connection | None
    line_project: str  # Projekt der Flash-Zeilen und der flash-Nachrichten
    started: float = field(default_factory=time.monotonic)
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None


class FlashJobs:
    def __init__(
        self,
        manager: ProjectManager,
        runner: FlashRunner,
        after: AfterMode,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self._manager = manager
        self._runner = runner
        self._after = after
        self._timeout = timeout_s
        self._lock = threading.Lock()
        self._jobs: collections.OrderedDict[str, FlashJob] = collections.OrderedDict()
        self._active: dict[str, FlashRun | FlashJob] = {}  # Port (casefold) -> Reservierung/Lauf
        self._shutting_down = False

    # ------------------------------------------------------------------ Abfragen

    def active(self, port: str | None) -> FlashJob | None:
        """Der Job, der den Port gerade belegt (laufend bzw. noch beim Wiederöffnen)."""
        if not port:
            return None
        with self._lock:
            entry = self._active.get(port.casefold())
        return entry.job if isinstance(entry, FlashRun) else entry

    def any_active(self) -> bool:
        """Belegt gerade irgendein Flash einen Port (Pause des Port-Wächters)?"""
        with self._lock:
            return bool(self._active)

    def get(self, job_id: str) -> FlashJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def for_project(self, project_id: str, port: str | None) -> FlashJob | None:
        """Der laufende Job des Projekts (zugeordnet oder an seinem Port), sonst sein letzter."""
        key = port.casefold() if port else None
        with self._lock:
            jobs = list(self._jobs.values())
        mine = [
            j for j in jobs
            if (j.project is not None and j.project["id"] == project_id)
            or (key is not None and j.port.casefold() == key)
        ]
        running = [j for j in mine if j.running]
        if running:
            return running[-1]
        own = [j for j in mine if j.project is not None and j.project["id"] == project_id]
        return own[-1] if own else None

    # ------------------------------------------------------------------ Lebenszyklus

    def reset(self) -> None:
        """Daemon (wieder) gestartet: neue Flashs sind erlaubt."""
        with self._lock:
            self._shutting_down = False

    def reserve(self, port: str, job: FlashJob) -> None:
        """Port für ``job`` belegen; ``flash_running``, wenn dort schon einer läuft."""
        with self._lock:
            if self._shutting_down:
                raise ProjectError("port_not_connected", "The daemon is shutting down")
            other = self._active.get(port.casefold())
            if other is not None:
                running = other.job if isinstance(other, FlashRun) else other
                raise ProjectError(
                    "flash_running", f"Port {running.port} is already being flashed (job {running.id})"
                )
            self._active[port.casefold()] = job

    def unreserve(self, port: str, job: FlashJob) -> None:
        """Reservierung aufheben (Start gescheitert)."""
        with self._lock:
            entry = self._active.get(port.casefold())
            if entry is job:
                del self._active[port.casefold()]

    def start(self, run: FlashRun) -> None:
        """Job eintragen, erste ``flash``-Nachricht, Thread starten (Port ist reserviert)."""
        with self._lock:
            self._active[run.port.casefold()] = run
            self._jobs[run.job.id] = run.job
            self._trim()
        self._publish(run)
        thread = threading.Thread(
            target=self._run, args=(run,), name=f"dbgmon-flash-{run.job.id}", daemon=True
        )
        run.thread = thread
        thread.start()

    def stop(self, timeout: float = STOP_JOIN_S) -> None:
        """Daemon-Stopp: laufende Flashs abbrechen und kurz auf ihr Ende warten."""
        with self._lock:
            self._shutting_down = True
            runs = [r for r in self._active.values() if isinstance(r, FlashRun)]
        for run in runs:
            run.cancel.set()
        deadline = time.monotonic() + timeout
        for run in runs:
            if run.thread is not None:
                run.thread.join(max(0.0, deadline - time.monotonic()))
                if run.thread.is_alive():
                    log.warning("Flash job %s did not stop in time", run.job.id)

    def _trim(self) -> None:
        """Höchstens ``JOBS_MAX`` Jobs; die ältesten beendeten fallen weg (unter ``_lock``)."""
        excess = len(self._jobs) - JOBS_MAX
        if excess <= 0:
            return
        for job_id in [i for i, j in self._jobs.items() if j.state != JOB_RUNNING][:excess]:
            del self._jobs[job_id]

    # ------------------------------------------------------------------ Ablauf

    def _publish(self, run: FlashRun) -> None:
        self._manager.publish(run.line_project, "flash", run.job.to_dict())

    def _run(self, run: FlashRun) -> None:
        job, request = run.job, run.request
        aggregator = ProgressAggregator(image.size for image in request.images)
        pulse_reset = True
        rc: int = 1
        error: str | None = None
        try:
            after = self._after(run.port)
            pulse_reset = after == AFTER_NO_RESET

            def on_event(event: dict[str, Any]) -> None:
                try:
                    aggregator.update(event)
                    if event.get("t") != "done" and aggregator.should_publish():
                        job.update(**aggregator.snapshot())
                        self._publish(run)
                except Exception:  # der Flash darf am Melden nicht scheitern
                    log.exception("Error publishing flash progress")

            rc, error = self._runner(request, run.port, after, on_event, self._timeout, cancel=run.cancel)
        except Exception as exc:
            log.exception("Flash job %s failed", job.id)
            rc, error = 1, f"internal error: {type(exc).__name__}: {exc}"
        finally:
            self._finish(run, rc, error, aggregator, pulse_reset)

    def _finish(
        self, run: FlashRun, rc: int, error: str | None, aggregator: ProgressAggregator, pulse_reset: bool
    ) -> None:
        job = run.job
        with self._lock:
            shutting_down = self._shutting_down
        if rc != 0 and run.cancel.is_set() and shutting_down:
            error = SHUTDOWN_ERROR
        if rc != 0 and not error:
            error = "esptool failed"
        try:
            aggregator.update({"t": "done", "rc": rc, "error": error})
            job.update(
                **aggregator.snapshot(),
                state=JOB_DONE if rc == 0 else JOB_FAILED,
                rc=rc,
                error=None if rc == 0 else error,
                ended=iso(now_local()),
            )
            elapsed = time.monotonic() - run.started
            if rc == 0:
                text, level = f"Flash finished in {elapsed:.1f} s", "info"
            else:
                text, level = f"Flash failed: {error} (exit code {rc})", "error"
            if run.conn is not None:
                try:
                    run.conn.flash_line(run.line_project, text, level)
                except Exception:
                    log.exception("Could not write the flash result line")
            self._publish(run)
        finally:
            self._reopen(run, pulse_reset, shutting_down)

    def _reopen(self, run: FlashRun, pulse_reset: bool, shutting_down: bool) -> None:
        """Link aus ``flashing`` holen (außer beim Daemon-Stopp), Reservierung aufheben."""
        conn = run.conn
        try:
            if conn is not None and not shutting_down:
                baud = self._manager.connection_baud(conn)
                conn.link.flash_end(pulse_reset, baud=baud).result(COMMAND_TIMEOUT_S)
        except Exception:
            log.exception("Could not reopen %s after flashing", run.port)
        finally:
            with self._lock:
                if self._active.get(run.port.casefold()) is run:
                    del self._active[run.port.casefold()]
        if conn is not None and not shutting_down:
            try:
                self._manager.sync_baud(conn)
                self._manager.connection_changed(conn)
            except Exception:
                log.exception("Error after flashing %s", run.port)


__all__ = ["JOBS_MAX", "SHUTDOWN_ERROR", "FlashJobs", "FlashRun", "new_job_id", "start_text"]
