"""Zerlegt den Byte-Strom des Boards in Zeilen (Vertrag: docs/spec/spec_protokoll.md).

Der Parser ist inkrementell: ``feed()`` nimmt beliebige Byte-Stücke an und liefert die
fertigen Zeilen. Angefangene Zeilen, die länger als ``partial_timeout`` Sekunden nicht
weiterkommen, schließt ``tick()`` als Teilzeile ab. Die Uhr ist injizierbar, damit sich
das ohne ``sleep`` testen lässt.

Der Parser erkennt außerdem den Beginn neuer Sitzungen (ROM-Reset, Zeitsprung,
Boot-Marker); das Anlegen der Sitzung selbst übernimmt der Aufrufer.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass

LEVELS = ("debug", "info", "warn", "error")
"""Lib-Level in aufsteigender Rangfolge; ``raw`` steht außerhalb."""

ALL_LEVELS = (*LEVELS, "raw")

# Farbziffer der Lib-Sequenz ESC[0;3<c>m -> Level
_COLOR_LEVEL = {"7": "debug", "2": "info", "4": "warn", "1": "error"}

# beliebige ANSI-Escape-Sequenz: CSI (ESC [ ... Endbyte) oder ein Zwei-Byte-Escape
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_]")
# Lib-Präfix: nur ANSI-Sequenzen, dann "<millis> ] "
_LIB_PREFIX_RE = re.compile(r"^(?P<ansi>(?:\x1b\[[0-?]*[ -/]*[@-~])*)(?P<ms>\d+) \] ")
_SGR_RE = re.compile(r"\x1b\[([0-9;]*)m")
_LIB_COLOR_RE = re.compile(r"(?:0;)?3([1247])")
_BOOT_MARKER_RE = re.compile(r"^#NEXLOG BOOT reason=(?P<reason>\S.*?)\s*$")

MILLIS_JUMP_MS = 1000

# Gründe für einen Sitzungsbeginn (spec_rest: Session.reason)
REASON_CONNECT = "connect"
REASON_ROM_RESET = "rom_reset"
REASON_MILLIS_JUMP = "millis_jump"
REASON_BOOT_MARKER = "boot_marker"
REASON_CLEAR = "clear"


@dataclass(frozen=True)
class ParsedLine:
    """Eine fertig zerlegte Zeile vom Board.

    ``session_start`` ist der Grund, wenn mit dieser Zeile eine neue Sitzung beginnt.
    ``boot_reason`` ist der Wert aus dem Boot-Marker. Ist ``boot_reason`` gesetzt,
    ``session_start`` aber nicht, gehört der Marker zur laufenden Sitzung (die mit der
    ROM-Meldung desselben Boots begann) und ergänzt nur deren Boot-Grund.
    """

    text: str
    raw: str
    level: str
    device_ms: int | None
    partial: bool = False
    session_start: str | None = None
    boot_reason: str | None = None


def strip_ansi(s: str) -> str:
    return _ANSI_RE.sub("", s)


def level_from_prefix(ansi: str) -> str:
    """Level aus der letzten Farbsequenz im Präfix; andere Farben zählen nicht."""
    sgrs = _SGR_RE.findall(ansi)
    if not sgrs:
        return "raw"
    m = _LIB_COLOR_RE.fullmatch(sgrs[-1])
    return _COLOR_LEVEL[m.group(1)] if m else "raw"


def parse_line(raw: str) -> tuple[str, str, int | None]:
    """Zerlegt eine dekodierte Zeile (ohne Zeilenende) in ``(level, text, device_ms)``."""
    m = _LIB_PREFIX_RE.match(raw)
    if m:
        level = level_from_prefix(m.group("ansi"))
        if level != "raw":
            return level, strip_ansi(raw[m.end():]), int(m.group("ms"))
    return "raw", strip_ansi(raw), None


class LineParser:
    """Inkrementeller Zeilen-Parser mit Boot-Erkennung."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, partial_timeout: float = 0.2):
        self._clock = clock
        self._partial_timeout = partial_timeout
        self._buf = bytearray()
        self._last_rx = 0.0
        self._last_device_ms: int | None = None
        # Art des laufenden Sitzungsbeginns und ob seither eine Lib-Zeile kam
        self._session_kind: str | None = None
        self._lib_seen = False

    @property
    def pending(self) -> bool:
        """True, wenn eine angefangene Zeile im Puffer liegt."""
        return bool(self._buf)

    def reset(self, session_kind: str = REASON_CONNECT) -> None:
        """Port wurde (wieder) geöffnet bzw. Verlauf gelöscht: Puffer und Boot-Zustand verwerfen.

        Die Sitzung (``connect`` bzw. ``clear``) legt der Aufrufer an.
        """
        self._buf.clear()
        self._last_device_ms = None
        self._session_kind = session_kind
        self._lib_seen = False

    def feed(self, data: bytes) -> list[ParsedLine]:
        """Bytes anhängen, fertige Zeilen zurückgeben."""
        out: list[ParsedLine] = []
        if not data:
            return out
        self._buf.extend(data)
        while True:
            idx = self._buf.find(b"\n")
            if idx < 0:
                break
            chunk = bytes(self._buf[:idx])
            del self._buf[: idx + 1]
            if chunk.endswith(b"\r"):
                chunk = chunk[:-1]
            out.append(self._make(chunk, partial=False))
        if self._buf:
            self._last_rx = self._clock()
        return out

    def tick(self) -> list[ParsedLine]:
        """Teilzeile abschließen, wenn sie länger als das Timeout nicht weiterkam."""
        if self._buf and self._clock() - self._last_rx > self._partial_timeout:
            return self.flush()
        return []

    def flush(self) -> list[ParsedLine]:
        """Angefangene Zeile sofort als Teilzeile abschließen (z. B. beim Schließen)."""
        if not self._buf:
            return []
        chunk = bytes(self._buf)
        self._buf.clear()
        if chunk.endswith(b"\r"):
            chunk = chunk[:-1]
        return [self._make(chunk, partial=True)]

    def _make(self, chunk: bytes, partial: bool) -> ParsedLine:
        raw = chunk.decode("utf-8", errors="replace")
        level, text, device_ms = parse_line(raw)
        session_start: str | None = None
        boot_reason: str | None = None

        if device_ms is None:
            if text.lstrip("\x00 \t").startswith("rst:0x"):
                session_start = REASON_ROM_RESET
        else:
            marker = _BOOT_MARKER_RE.match(text) if level == "info" else None
            if marker:
                boot_reason = marker.group("reason")
                # ROM-Meldung und Marker desselben Boots ergeben eine Sitzung
                if not (self._session_kind == REASON_ROM_RESET and not self._lib_seen):
                    session_start = REASON_BOOT_MARKER
            elif (
                self._last_device_ms is not None
                and self._last_device_ms - device_ms > MILLIS_JUMP_MS
            ):
                session_start = REASON_MILLIS_JUMP

        if session_start is not None:
            self._session_kind = session_start
            self._lib_seen = False
            self._last_device_ms = None
        if device_ms is not None:
            self._last_device_ms = device_ms
            self._lib_seen = True

        return ParsedLine(
            text=text,
            raw=raw,
            level=level,
            device_ms=device_ms,
            partial=partial,
            session_start=session_start,
            boot_reason=boot_reason,
        )


def levels_at_least(level: str) -> tuple[str, ...]:
    """Level-Filter nach spec_rest: Mindest-Level, ``raw`` liefert nur ``raw``."""
    if level == "raw":
        return ("raw",)
    if level not in LEVELS:
        raise ValueError(f"unbekanntes Level: {level}")
    return LEVELS[LEVELS.index(level):]
