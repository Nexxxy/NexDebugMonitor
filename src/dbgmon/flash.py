"""Daemon-Flash: Auftrag prüfen, ``esptool`` als Kindprozess steuern, Fortschritt bündeln.

Bausteine ohne Bezug zu Link oder Server:

- ``parse_request`` prüft den Body von ``POST /api/flash`` gegen feste Wertemengen
  (keine rohen esptool-Argumente) und liefert einen ``FlashRequest``; Fehler als
  ``FlashError`` (``invalid_param``, ``esptool_missing``) mit englischer Meldung.
- ``after_mode`` wählt den ``--after``-Modus nach USB-VID/PID des Ports.
- ``run_flash_process`` (Standard-``FlashRunner``) startet ``python -m dbgmon.flashrun``
  ohne Shell, schickt den Auftrag als JSON über stdin und reicht die JSON-Ereignisse
  (``msg``, ``progress``) an einen Callback; am Ende genau ein eigenes ``done``.
- ``ProgressAggregator`` rechnet die Fortschritte je Datei, gewichtet nach Dateigröße, zu
  einem Gesamtprozent zusammen und drosselt die Veröffentlichung.
- ``FlashJob`` ist das Datenobjekt eines Auftrags; Registry und Ablauf stehen in
  ``flashjobs.py``.

Der Runner ist austauschbar (wie ``identify.MacReader``), damit Tests ohne esptool und
ohne Hardware laufen.
"""

from __future__ import annotations

import collections
import json
import os
import queue
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from .identify import _failure_message as _identify_failure_message

# --- Wertemengen ---------------------------------------------------------------------

BAUD_RATES = (115200, 230400, 460800, 576000, 921600)
DEFAULT_BAUD = 460800
FLASH_MODES = ("keep", "qio", "qout", "dio", "dout")
FLASH_FREQS = (
    "keep", "80m", "64m", "60m", "48m", "40m", "32m", "30m", "26m", "24m", "20m", "16m", "15m", "12m",
)  # fmt: skip
FLASH_SIZES = (
    "keep", "detect", "256KB", "512KB", "1MB", "2MB", "2MB-c1", "4MB", "4MB-c1",
    "8MB", "16MB", "32MB", "64MB", "128MB",
)  # fmt: skip
DEFAULT_CHIP = "auto"
MAX_IMAGES = 16
SECTOR_SIZE = 0x1000
MAX_OFFSET = 0xFFFFFFFF

AFTER_NO_RESET = "no-reset"
AFTER_HARD_RESET = "hard-reset"
ESPRESSIF_VID = 0x303A
USB_SERIAL_JTAG_PID = 0x1001

DEFAULT_TIMEOUT_S = 600.0
PUBLISH_INTERVAL_S = 0.2  # höchstens ~5 Veröffentlichungen pro Sekunde

FLASHRUN_COMMAND: tuple[str, ...] = (sys.executable, "-m", "dbgmon.flashrun")

_REQUEST_FIELDS = frozenset(
    {"port", "chip", "baud", "flash_mode", "flash_freq", "flash_size", "erase_all", "force_flash", "images"}
)
_IMAGE_FIELDS = frozenset({"offset", "file"})
_HEX_RE = re.compile(r"0[xX][0-9a-fA-F]+")
_DEC_RE = re.compile(r"[0-9]+")
_BOX_RE = re.compile("[─-╿]")  # Rahmenzeichen der Click-/Rich-Ausgabe


class FlashError(Exception):
    """Auftrag abgelehnt; ``code`` ist der API-Fehlercode, die Meldung englisch."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class FlashImage:
    offset: int
    file: str
    size: int  # unkomprimiert, in Bytes


@dataclass(frozen=True)
class FlashRequest:
    images: tuple[FlashImage, ...]
    chip: str = DEFAULT_CHIP
    baud: int = DEFAULT_BAUD
    flash_mode: str = "keep"
    flash_freq: str = "keep"
    flash_size: str = "keep"
    erase_all: bool = False
    force_flash: bool = False
    port: str | None = None

    @property
    def total_bytes(self) -> int:
        return sum(image.size for image in self.images)


# --- Chip-Liste (zur Laufzeit von esptool) -------------------------------------------

_chip_list_cache: tuple[str, ...] | None = None


def chip_choices() -> tuple[str, ...]:
    """``auto`` plus die Chips von ``esptool.targets.CHIP_LIST``; ohne esptool ``FlashError``."""
    global _chip_list_cache
    if _chip_list_cache is None:
        try:
            from esptool.targets import CHIP_LIST
        except ImportError:
            raise FlashError("esptool_missing", "esptool is not installed") from None
        _chip_list_cache = (DEFAULT_CHIP, *(str(c).lower() for c in CHIP_LIST))
    return _chip_list_cache


# --- Prüfung des Auftrags ------------------------------------------------------------


def _invalid(message: str) -> FlashError:
    return FlashError("invalid_param", message)


def _choice(field: str, value: Any, choices: Iterable[str], default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise _invalid(f"{field}: expected a string")
    by_key = {c.lower(): c for c in choices}
    key = value.strip().lower()
    if key in by_key:
        return by_key[key]
    raise _invalid(f"{field}: unsupported value {value!r} (allowed: {', '.join(by_key.values())})")


def _chip(value: Any, choices: tuple[str, ...]) -> str:
    if value is None:
        return DEFAULT_CHIP
    if not isinstance(value, str):
        raise _invalid("chip: expected a string")
    key = value.strip().lower()
    for candidate in (key, key.replace("-", "").replace("_", "")):
        if candidate in choices:
            return candidate
    raise _invalid(f"chip: unsupported value {value!r} (allowed: {', '.join(choices)})")


def _strict_bool(field: str, value: Any) -> bool:
    if value is None:
        return False
    if not isinstance(value, bool):
        raise _invalid(f"{field}: expected true or false")
    return value


def _offset(field: str, value: Any) -> int:
    if isinstance(value, bool):
        raise _invalid(f"{field}: expected an integer or a string like '0x1000'")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str):
        text = value.strip()
        if _HEX_RE.fullmatch(text):
            number = int(text[2:], 16)
        elif _DEC_RE.fullmatch(text):
            number = int(text, 10)
        else:
            raise _invalid(f"{field}: {value!r} is not a hex (0x…) or decimal offset")
    else:
        raise _invalid(f"{field}: expected an integer or a string like '0x1000'")
    if number < 0:
        raise _invalid(f"{field}: must not be negative")
    if number > MAX_OFFSET:
        raise _invalid(f"{field}: 0x{number:x} is beyond the 32-bit address range")
    return number


def _image_file(field: str, value: Any) -> tuple[str, int]:
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"{field}: expected an absolute file path")
    path = value.strip()
    if not os.path.isabs(path):
        raise _invalid(f"{field}: path must be absolute: {path!r}")
    if not path.lower().endswith(".bin"):
        raise _invalid(f"{field}: only .bin files can be flashed: {path!r}")
    try:
        info = os.stat(path)
    except FileNotFoundError:
        raise _invalid(f"{field}: file not found: {path!r}") from None
    except OSError as e:
        raise _invalid(f"{field}: cannot access {path!r}: {e.strerror or e}") from None
    if not stat.S_ISREG(info.st_mode):
        raise _invalid(f"{field}: not a regular file: {path!r}")
    if info.st_size == 0:
        raise _invalid(f"{field}: file is empty: {path!r}")
    try:
        with open(path, "rb") as fh:
            first = fh.read(1)
    except OSError as e:
        raise _invalid(f"{field}: cannot read {path!r}: {e.strerror or e}") from None
    if first == b":":
        raise _invalid(f"{field}: looks like an Intel HEX file, expected a raw binary: {path!r}")
    return path, info.st_size


def _sector_range(image: FlashImage) -> tuple[int, int]:
    start = image.offset - image.offset % SECTOR_SIZE
    end = -(-(image.offset + image.size) // SECTOR_SIZE) * SECTOR_SIZE
    return start, end


def _images(value: Any) -> tuple[FlashImage, ...]:
    if not isinstance(value, list):
        raise _invalid("images: expected a list of {offset, file}")
    if not 1 <= len(value) <= MAX_IMAGES:
        raise _invalid(f"images: expected 1 to {MAX_IMAGES} entries, got {len(value)}")
    images: list[FlashImage] = []
    for i, entry in enumerate(value):
        field = f"images[{i}]"
        if not isinstance(entry, dict):
            raise _invalid(f"{field}: expected an object with offset and file")
        unknown = sorted(set(entry) - _IMAGE_FIELDS)
        if unknown:
            raise _invalid(f"{field}: unknown field(s): {', '.join(map(str, unknown))}")
        for key in ("offset", "file"):
            if key not in entry:
                raise _invalid(f"{field}.{key}: missing")
        offset = _offset(f"{field}.offset", entry["offset"])
        path, size = _image_file(f"{field}.file", entry["file"])
        images.append(FlashImage(offset=offset, file=path, size=size))
    ranges = [_sector_range(image) for image in images]
    for i, (start, end) in enumerate(ranges):
        for j in range(i):
            other_start, other_end = ranges[j]
            if start < other_end and other_start < end:
                raise _invalid(
                    f"images[{i}]: range 0x{start:x}-0x{end:x} overlaps images[{j}] "
                    f"(0x{other_start:x}-0x{other_end:x}, rounded to 4 KiB sectors)"
                )
    return tuple(images)


def parse_request(body: Any) -> FlashRequest:
    """Body von ``POST /api/flash`` prüfen; ``FlashError`` bei unzulässigen Werten.

    ``esptool_missing`` kommt vor allen Parameterfehlern: ohne esptool kann kein Auftrag
    laufen.
    """
    chips = chip_choices()
    if not isinstance(body, dict):
        raise _invalid("request body must be a JSON object")
    unknown = sorted(set(body) - _REQUEST_FIELDS)
    if unknown:
        raise _invalid(f"unknown field(s): {', '.join(map(str, unknown))}")
    if "images" not in body:
        raise _invalid("images: missing")

    port = body.get("port")
    if port is not None and (not isinstance(port, str) or not port.strip()):
        raise _invalid("port: expected a non-empty string")
    baud = body.get("baud", DEFAULT_BAUD)
    if baud is None:
        baud = DEFAULT_BAUD
    if isinstance(baud, bool) or not isinstance(baud, int) or baud not in BAUD_RATES:
        allowed = ", ".join(str(b) for b in BAUD_RATES)
        raise _invalid(f"baud: unsupported value {baud!r} (allowed: {allowed})")

    return FlashRequest(
        images=_images(body["images"]),
        chip=_chip(body.get("chip"), chips),
        baud=baud,
        flash_mode=_choice("flash_mode", body.get("flash_mode"), FLASH_MODES, "keep"),
        flash_freq=_choice("flash_freq", body.get("flash_freq"), FLASH_FREQS, "keep"),
        flash_size=_choice("flash_size", body.get("flash_size"), FLASH_SIZES, "keep"),
        erase_all=_strict_bool("erase_all", body.get("erase_all")),
        force_flash=_strict_bool("force_flash", body.get("force_flash")),
        port=port.strip() if isinstance(port, str) else None,
    )


# --- --after-Modus -------------------------------------------------------------------


def after_mode(port: str, ports: Iterable[Any] | None = None) -> str:
    """``hard-reset`` für natives USB-OTG von Espressif, sonst ``no-reset``.

    Bei ``no-reset`` bleibt der Chip im Download-Modus und der Daemon startet ihn nach dem
    Wiederöffnen per RTS-Puls (so landet die komplette Startausgabe im Log). Bei nativem
    USB-OTG (VID 0x303A, nicht USB-Serial-JTAG PID 0x1001) trägt der Puls nicht — dort
    setzt esptool selbst zurück. ``ports`` (Einträge mit ``device``/``vid``/``pid``) ist für
    Tests austauschbar; Standard ``serial.tools.list_ports.comports()``.
    """
    if "://" in port:
        return AFTER_NO_RESET
    if ports is None:
        try:
            from serial.tools import list_ports

            ports = list_ports.comports()
        except Exception:  # noqa: BLE001 - ohne Portliste bleibt es beim Daemon-Reset
            return AFTER_NO_RESET
    wanted = os.path.normcase(port)
    for info in ports:
        device = getattr(info, "device", None)
        if not isinstance(device, str) or os.path.normcase(device) != wanted:
            continue
        vid, pid = getattr(info, "vid", None), getattr(info, "pid", None)
        if vid == ESPRESSIF_VID and pid is not None and pid != USB_SERIAL_JTAG_PID:
            return AFTER_HARD_RESET
        return AFTER_NO_RESET
    return AFTER_NO_RESET


# --- Fortschritt ---------------------------------------------------------------------

PHASE_PREPARING = "preparing"
PHASE_WRITING = "writing"
PHASE_VERIFYING = "verifying"
PHASE_FINISHED = "finished"


class ProgressAggregator:
    """Bündelt ``progress``/``msg``/``done``-Ereignisse zu einem Gesamtstand.

    Gewicht je Datei ist ihre unkomprimierte Größe; Gesamt = (Summe der fertigen Dateien
    + Gewicht × cur/total der laufenden) / Summe. Der Wert läuft nie rückwärts (ein
    Neuversuch derselben Datei beginnt bei 0) und erreicht 100 erst mit ``done`` rc 0.
    Phasen: ``preparing`` bis zum ersten Fortschritt (auch während ``--erase-all``),
    ``writing``, ``verifying`` nach dem letzten Block der letzten Datei (MD5-Prüfung),
    ``finished`` nach ``done``.
    """

    def __init__(self, sizes: Iterable[int], interval_s: float = PUBLISH_INTERVAL_S) -> None:
        self._sizes = [max(0, int(s)) for s in sizes]
        self._prefix = [sum(self._sizes[:i]) for i in range(len(self._sizes))]
        self._interval = interval_s
        self.bytes_total = sum(self._sizes)
        self.file_count = len(self._sizes)
        self.file_index = 0
        self.bytes_done = 0
        self.percent = 0
        self.phase = PHASE_PREPARING
        self.rc: int | None = None
        self.error: str | None = None
        self.last_error_message: str | None = None
        self._published: tuple[int, str, int] | None = None
        self._published_at = 0.0

    def update(self, event: dict[str, Any]) -> None:
        kind = event.get("t")
        if kind == "progress":
            self._progress(event)
        elif kind == "msg":
            if event.get("level") == "error" and isinstance(event.get("text"), str):
                self.last_error_message = event["text"]
        elif kind == "done":
            rc = event.get("rc")
            self.rc = rc if isinstance(rc, int) and not isinstance(rc, bool) else 1
            error = event.get("error")
            self.error = error if isinstance(error, str) else None
            self.phase = PHASE_FINISHED
            if self.rc == 0:
                self.bytes_done = self.bytes_total
                self.percent = 100

    def _progress(self, event: dict[str, Any]) -> None:
        if self.phase == PHASE_FINISHED or not self._sizes:
            return
        try:
            index = int(event.get("file", 0))
            cur = int(event.get("cur", 0))
            total = int(event.get("total", 0))
        except (TypeError, ValueError):
            return
        index = min(max(index, 0), self.file_count - 1)
        fraction = 1.0 if total <= 0 else min(max(cur / total, 0.0), 1.0)
        done = self._prefix[index] + int(self._sizes[index] * fraction)
        self.bytes_done = max(self.bytes_done, done)
        self.file_index = max(self.file_index, index + 1)
        if self.bytes_total > 0:
            percent = int(self.bytes_done * 100 // self.bytes_total)
        else:
            percent = 100 if fraction >= 1.0 else 0
        self.percent = max(self.percent, min(percent, 99))
        last_complete = index == self.file_count - 1 and total > 0 and cur >= total
        if last_complete:
            self.phase = PHASE_VERIFYING
        elif self.phase == PHASE_PREPARING:
            self.phase = PHASE_WRITING

    def snapshot(self) -> dict[str, Any]:
        return {
            "percent": self.percent,
            "phase": self.phase,
            "file_index": self.file_index,
            "file_count": self.file_count,
            "bytes_done": self.bytes_done,
            "bytes_total": self.bytes_total,
        }

    def should_publish(self, now: float | None = None) -> bool:
        """True, wenn der Stand veröffentlicht werden soll (und merkt ihn dann als gesendet).

        Änderungen von ``percent`` höchstens alle ``interval_s``; Phasen- und Dateiwechsel
        sowie das Ende sofort. Ohne Änderung nie.
        """
        now = time.monotonic() if now is None else now
        state = (self.percent, self.phase, self.file_index)
        previous = self._published
        if state == previous:
            return False
        urgent = previous is None or previous[1] != self.phase or previous[2] != self.file_index
        if not urgent and now - self._published_at < self._interval:
            return False
        self._published = state
        self._published_at = now
        return True


# --- Job -----------------------------------------------------------------------------

JOB_RUNNING = "running"
JOB_DONE = "done"
JOB_FAILED = "failed"


class FlashJob:
    """Ein Flash-Auftrag (``FlashJob`` in spec_rest_flash), nur im Speicher.

    Der Hintergrund-Thread des Jobs schreibt, API-Threads lesen (``to_dict``); eine
    Blatt-Sperre hält die Felder konsistent.
    """

    def __init__(
        self,
        job_id: str,
        project: dict[str, str] | None,
        port: str,
        chip: str,
        file_count: int,
        bytes_total: int,
        started: str,
    ) -> None:
        self._lock = threading.Lock()
        self.id = job_id
        self.project = project
        self.port = port
        self.chip = chip
        self.forced = False  # Flash-Schutz hat per force_flash eine Kombination eingetragen
        self.state = JOB_RUNNING
        self.phase = PHASE_PREPARING
        self.percent = 0
        self.file_index = 0
        self.file_count = file_count
        self.bytes_done = 0
        self.bytes_total = bytes_total
        self.started = started
        self.ended: str | None = None
        self.start_line_id: int | None = None
        self.rc: int | None = None
        self.error: str | None = None

    @property
    def running(self) -> bool:
        with self._lock:
            return self.state == JOB_RUNNING

    def update(self, **fields: Any) -> None:
        with self._lock:
            for name, value in fields.items():
                if not hasattr(self, name) or name.startswith("_"):
                    raise AttributeError(name)
                setattr(self, name, value)

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "id": self.id,
                "project": dict(self.project) if self.project is not None else None,
                "port": self.port,
                "chip": self.chip,
                "forced": self.forced,
                "state": self.state,
                "phase": self.phase,
                "percent": self.percent,
                "file_index": self.file_index,
                "file_count": self.file_count,
                "bytes_done": self.bytes_done,
                "bytes_total": self.bytes_total,
                "started": self.started,
                "ended": self.ended,
                "start_line_id": self.start_line_id,
                "rc": self.rc,
                "error": self.error,
            }


# --- Runner --------------------------------------------------------------------------

EventCallback = Callable[[dict[str, Any]], None]
CANCEL_POLL_S = 0.1  # so oft prüft der Runner das Abbruch-Signal


class FlashRunner(Protocol):
    """Führt den Flash aus: (Request, Port, after-Modus, Ereignis-Callback, Timeout) → (rc, error).

    Der Callback bekommt ``msg``- und ``progress``-Ereignisse und zum Schluss genau ein
    ``done`` mit denselben Werten, die der Runner zurückgibt. Ist ``cancel`` gesetzt, bricht
    der Runner ab (Kindprozess beenden) und liefert ``rc`` ≠ 0.
    """

    def __call__(
        self,
        request: FlashRequest,
        port: str,
        after: str,
        on_event: EventCallback,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        *,
        cancel: threading.Event | None = None,
    ) -> tuple[int, str | None]: ...


def job_payload(request: FlashRequest, port: str, after: str) -> dict[str, Any]:
    """JSON-Auftrag für ``dbgmon.flashrun`` (stdin)."""
    return {
        "chip": request.chip,
        "port": port,
        "baud": request.baud,
        "after": after,
        "flash_mode": request.flash_mode,
        "flash_freq": request.flash_freq,
        "flash_size": request.flash_size,
        "erase_all": request.erase_all,
        "images": [{"offset": image.offset, "file": image.file} for image in request.images],
    }


def _child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("ESPTOOL_")}
    env.update({"NO_COLOR": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
    return env


def _failure_message(port: str, rc: int, error: str | None, output: str) -> str:
    """Verständliche Meldung zu einem gescheiterten Flash (Muster wie bei ``identify``)."""
    text = f"{output}\n{error or ''}"
    known = ("No module named esptool", "Could not open", "could not open port", "Failed to connect",
             "chip stopped responding")  # fmt: skip
    if any(marker in text for marker in known):
        return _identify_failure_message(port, rc, text)
    detail = ""
    if error:
        detail = next((x.strip() for x in error.splitlines() if x.strip()), "")
    if not detail:
        detail = _output_detail(output)
    suffix = f": {detail}" if detail else ""
    return f"esptool failed on {port} (exit code {rc}){suffix}"


def _output_detail(output: str) -> str:
    """Letzte aussagekräftige Zeile; ein Rahmen ``┌─ Error ─┐ … └─┘`` (Click-Fehler) als Ganzes."""
    lines = [" ".join(_BOX_RE.sub(" ", x).split()) for x in output.splitlines()]
    lines = [x for x in lines if x]
    if "Error" in lines:
        start = len(lines) - lines[::-1].index("Error")
        body = " ".join(lines[start:])
        if body:
            return body
    return lines[-1] if lines else ""


_EOF = object()


def _pump(stream: Any, sink: queue.Queue[Any] | collections.deque[str]) -> None:
    try:
        for line in stream:
            if isinstance(sink, queue.Queue):
                sink.put(line)
            else:
                sink.append(line)
    except (OSError, ValueError):
        pass
    finally:
        if isinstance(sink, queue.Queue):
            sink.put(_EOF)


def _parse_line(line: str) -> dict[str, Any] | None:
    text = line.strip()
    if not text:
        return None
    try:
        event = json.loads(text)
    except ValueError:
        event = None
    if isinstance(event, dict) and event.get("t") in ("msg", "progress", "done"):
        return event
    return {"t": "msg", "level": "info", "text": text}


def run_flash_process(
    request: FlashRequest,
    port: str,
    after: str,
    on_event: EventCallback,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    *,
    cancel: threading.Event | None = None,
    command: Iterable[str] | None = None,
) -> tuple[int, str | None]:
    """Standard-``FlashRunner``: ``python -m dbgmon.flashrun`` als Kindprozess.

    Ohne Shell, unter Windows ohne Konsolenfenster, ohne ``ESPTOOL_*``-Variablen und in
    einem leeren Arbeitsverzeichnis (esptool liest sonst ``esptool.cfg`` u. a.). Der
    Callback läuft im Thread des Aufrufers. Nach ``timeout_s`` bzw. sobald ``cancel``
    gesetzt ist (Daemon-Stopp; geprüft alle ``CANCEL_POLL_S``), wird der Prozess beendet.
    ``command`` ersetzt das Kommando (Tests).
    """
    argv = list(command) if command is not None else list(FLASHRUN_COMMAND)
    payload = json.dumps(job_payload(request, port, after))
    stderr_tail: collections.deque[str] = collections.deque(maxlen=40)
    error_msgs: list[str] = []
    child_error: str | None = None
    rc: int
    error: str | None

    with tempfile.TemporaryDirectory(prefix="dbgmon-flash-", ignore_cleanup_errors=True) as workdir:
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=workdir,
                env=_child_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as e:
            error = f"Could not start esptool: {e}"
            on_event({"t": "done", "rc": 1, "error": error})
            return 1, error

        lines: queue.Queue[Any] = queue.Queue()
        readers = [
            threading.Thread(target=_pump, args=(proc.stdout, lines), daemon=True),
            threading.Thread(target=_pump, args=(proc.stderr, stderr_tail), daemon=True),
        ]
        for reader in readers:
            reader.start()
        timed_out = False
        cancelled = False
        try:
            try:
                assert proc.stdin is not None
                proc.stdin.write(payload)
                proc.stdin.close()
            except OSError:
                pass  # Kind schon beendet; Ergebnis zeigt der Exit-Code
            deadline = time.monotonic() + timeout_s
            while True:
                if cancel is not None and cancel.is_set():
                    cancelled = True
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                wait = min(remaining, CANCEL_POLL_S) if cancel is not None else remaining
                try:
                    item = lines.get(timeout=wait)
                except queue.Empty:
                    continue  # Abbruch bzw. Frist oben prüfen
                if item is _EOF:
                    break
                event = _parse_line(item)
                if event is None:
                    continue
                if event["t"] == "done":
                    value = event.get("error")
                    child_error = value if isinstance(value, str) and value else None
                    continue
                if event["t"] == "msg" and event.get("level") == "error":
                    error_msgs.append(str(event.get("text", "")))
                on_event(event)
            if not timed_out and not cancelled:
                try:
                    proc.wait(timeout=max(deadline - time.monotonic(), 1.0))
                except subprocess.TimeoutExpired:
                    timed_out = True
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for reader in readers:
                reader.join(timeout=5.0)

    if cancelled:
        rc = proc.returncode if proc.returncode not in (0, None) else 1
        error = f"flashing {port} was cancelled"
    elif timed_out:
        rc = proc.returncode if proc.returncode not in (0, None) else 1
        error = f"esptool did not finish within {timeout_s:g} s on {port}"
    else:
        rc = proc.returncode
        if rc == 0:
            error = None
        else:
            output = "\n".join([*error_msgs, *(x.rstrip("\r\n") for x in stderr_tail)])
            error = _failure_message(port, rc, child_error, output)
    on_event({"t": "done", "rc": rc, "error": error})
    return rc, error


DEFAULT_RUNNER: FlashRunner = run_flash_process
