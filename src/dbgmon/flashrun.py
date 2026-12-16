"""Kindprozess des Daemon-Flashs: ``python -m dbgmon.flashrun``.

Liest einen JSON-Auftrag von stdin (vom Daemon fertig geprüft, s. ``flash.job_payload``)::

    {"chip": "auto", "port": "COM3", "baud": 460800, "after": "no-reset",
     "flash_mode": "keep", "flash_freq": "keep", "flash_size": "keep",
     "erase_all": false, "images": [{"offset": 4096, "file": "D:/…/bootloader.bin"}, …]}

baut daraus das argv für ``esptool`` (v5, nur Bindestrich-Formen) und ruft ``esptool.main``
im eigenen Prozess auf. Statt der Textausgabe setzt er einen eigenen esptool-Logger
(``JsonLineLogger``), der jede Meldung und jeden Fortschritt als JSON-Zeile auf das
ursprüngliche stdout schreibt; ``sys.stdout`` selbst zeigt auf stderr, damit nichts anderes
das Protokoll stört. Ereignisse::

    {"t": "msg", "level": "info|note|warning|error", "text": "…"}
    {"t": "progress", "file": 0, "cur": 16384, "total": 50210}
    {"t": "done", "rc": 0, "error": null}

``file`` ist 0-basiert; ``cur``/``total`` sind die (mit ``-z`` komprimierten) Bytes der
Datei. ``write-flash`` öffnet je Datei einen Balken, der bei Erfolg mit ``cur == total``
endet; ein Neuversuch nach einem Verbindungsabbruch öffnet einen neuen Balken für dieselbe
Datei (ohne vorheriges ``cur == total``). Die nächste Datei beginnt deshalb beim ersten
Aufruf nach einem Aufruf mit ``cur == total``. ``done`` kommt genau einmal am Ende; der
Exit-Code des Prozesses ist ``rc``.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import IO, Any

try:  # nur für den Typ der Basisklasse; ohne esptool meldet run() den Fehler sauber
    from esptool.logger import TemplateLogger
except ImportError:  # pragma: no cover - esptool ist Abhängigkeit
    TemplateLogger = object  # type: ignore[assignment,misc]


class _Emitter:
    """Schreibt Ereignisse als JSON-Zeilen (ASCII, daher unabhängig vom Encoding)."""

    def __init__(self, out: IO[str]) -> None:
        self._out = out

    def __call__(self, event: dict[str, Any]) -> None:
        self._out.write(json.dumps(event) + "\n")
        self._out.flush()


class JsonLineLogger(TemplateLogger):  # type: ignore[misc,valid-type]
    """esptool-Logger (``TemplateLogger``-Vertrag, sieben Methoden) → JSON-Zeilen.

    Ausgaben mit ``end=""`` (z. B. ``Connecting...`` und die Punkte danach) sammelt er, bis
    eine normale Zeile kommt, und gibt sie dann als eine Meldung aus; leere Meldungen
    entfallen.
    """

    def __init__(self, out: IO[str] | Callable[[dict[str, Any]], None]) -> None:
        self._emit = out if callable(out) and not hasattr(out, "write") else _Emitter(out)  # type: ignore[arg-type]
        self._partial = ""
        self._file = 0
        self._last_complete = False
        self._started = False

    # --- Meldungen -------------------------------------------------------------------

    def _message(self, level: str, text: str) -> None:
        text = text.strip()
        if text:
            self._emit({"t": "msg", "level": level, "text": text})

    def flush_partial(self) -> None:
        """Gesammelte ``end=""``-Fragmente als Meldung ausgeben (falls vorhanden)."""
        if self._partial:
            text, self._partial = self._partial, ""
            self._message("info", text)

    def print(self, *args: Any, **kwargs: Any) -> None:
        sep = kwargs.get("sep")
        text = (" " if sep is None else str(sep)).join(str(a) for a in args)
        if kwargs.get("end", "\n") == "":
            self._partial += text
            return
        if self._partial:
            text, self._partial = self._partial + text, ""
        self._message("info", text)

    def note(self, message: str) -> None:
        self.flush_partial()
        self._message("note", str(message))

    def warning(self, message: str) -> None:
        self.flush_partial()
        self._message("warning", str(message))

    def error(self, message: str) -> None:
        self.flush_partial()
        self._message("error", str(message))

    def stage(self, finish: bool = False) -> None:
        pass

    def set_verbosity(self, verbosity: str) -> None:
        pass

    # --- Fortschritt -----------------------------------------------------------------

    def progress_bar(
        self,
        cur_iter: int,
        total_iters: int,
        prefix: str = "",
        suffix: str = "",
        bar_length: int = 30,
    ) -> None:
        self.flush_partial()
        if self._started and self._last_complete:
            self._file += 1
        self._started = True
        cur, total = int(cur_iter), int(total_iters)
        self._last_complete = cur >= total
        self._emit({"t": "progress", "file": self._file, "cur": cur, "total": total})


def build_argv(job: dict[str, Any]) -> list[str]:
    """esptool-argv (v5) aus dem Auftrag; Reihenfolge wie im Flash-Hook des ESP32-Projekts."""
    argv = [
        "--chip", str(job["chip"]),
        "--port", str(job["port"]),
        "--baud", str(int(job["baud"])),
        "--before", "default-reset",
        "--after", str(job["after"]),
        "write-flash", "-z",
    ]  # fmt: skip
    if job.get("erase_all"):
        argv.append("--erase-all")
    argv += [
        "--flash-mode", str(job["flash_mode"]),
        "--flash-freq", str(job["flash_freq"]),
        "--flash-size", str(job["flash_size"]),
    ]  # fmt: skip
    for image in job["images"]:
        argv += [f"0x{int(image['offset']):x}", str(image["file"])]
    return argv


def _exit_code(code: object) -> int:
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    return 1  # SystemExit("Text") → wie Python selbst


def run(job: dict[str, Any], out: IO[str], esp: Any = None) -> int:
    """Auftrag ausführen, Ereignisse nach ``out`` schreiben; liefert den Exit-Code.

    ``esp`` ersetzt das verbundene Gerät (``esptool.main(argv, esp=…)``) — nur für Tests.
    """
    emit = _Emitter(out)
    try:
        argv = build_argv(job)
    except (KeyError, TypeError, ValueError) as e:
        emit({"t": "done", "rc": 1, "error": f"invalid flash job: {e!r}"})
        return 1
    try:
        import esptool
        import serial
        from esptool.logger import log
    except ImportError as e:
        emit({"t": "done", "rc": 1, "error": f"esptool is not installed ({e})"})
        return 1

    logger = JsonLineLogger(emit)
    log.set_logger(logger)
    rc = 0
    error: str | None = None
    try:
        esptool.main(argv, esp=esp)
    except SystemExit as e:
        rc = _exit_code(e.code)
        if rc != 0 and isinstance(e.code, str):
            error = e.code
    except esptool.FatalError as e:
        rc, error = 2, str(e)
    except StopIteration:
        rc, error = 2, "The chip stopped responding."
    except KeyboardInterrupt:
        rc, error = 2, "Run cancelled."
    except serial.SerialException as e:
        rc, error = 1, str(e)
    except Exception as e:  # noqa: BLE001 - jeder Fehler endet als done-Ereignis
        rc, error = 1, f"{type(e).__name__}: {e}"
    logger.flush_partial()
    emit({"t": "done", "rc": rc, "error": error})
    return rc


def main() -> int:
    out = sys.stdout  # eigenes Handle für das JSON-Protokoll
    sys.stdout = sys.stderr  # alles andere (Click-Hilfe, print) landet auf stderr
    try:
        job = json.loads(sys.stdin.read())
        if not isinstance(job, dict):
            raise ValueError("flash job must be a JSON object")
    except ValueError as e:
        _Emitter(out)({"t": "done", "rc": 1, "error": f"invalid flash job: {e}"})
        return 1
    return run(job, out)


if __name__ == "__main__":
    raise SystemExit(main())
