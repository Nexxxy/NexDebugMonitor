"""Zerlegt den Byte-Strom des Boards in Zeilen (Vertrag: docs/spec/spec_protokoll.md).

Der Parser ist inkrementell: ``feed()`` nimmt beliebige Byte-Stücke an und liefert die
fertigen Zeilen. Angefangene Zeilen, die länger als ``partial_timeout`` Sekunden nicht
weiterkommen, schließt ``tick()`` als Teilzeile ab. Die Uhr ist injizierbar, damit sich
das ohne ``sleep`` testen lässt.

Leere Zeilen (nach Entfernen von ``\\r`` nichts übrig) werden verworfen; sie ändern
keinen Zustand. Eine leere Lib-Zeile (Farbe + ``<millis> ] ``) ist nicht leer.

Steht vor einer Lib-Zeile Fremdtext ohne Zeilenende (z. B. ROM-Ausgabe mit 74880 Baud,
die bei 115200 Baud als Müll ankommt), wird die Zeile an der ersten Lib-Sequenz
(Farbe + ``<millis> ] ``) geteilt: der Fremdtext wird eine eigene ``raw``-Zeile, der
Rest normal ausgewertet. So geht z. B. der Boot-Marker dahinter nicht verloren.

Der Parser erkennt außerdem den Beginn neuer Sitzungen (ROM-Reset, Zeitsprung,
Boot-Marker); das Anlegen der Sitzung selbst übernimmt der Aufrufer.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from .projectfile import canonical_uuid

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
# Boot-Marker: nach dem Präfix Felder "key=value", durch Leerraum getrennt
_BOOT_MARKER_PREFIX = "#NEXLOG BOOT "
# exakte Lib-Sequenz (Lib-Farbe + "<millis> ] ") irgendwo in einer Zeile, auf Byte-Ebene
_LIB_SEQ_RE = re.compile(rb"\x1b\[(?:0;)?3[1247]m\d+ \] ")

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
    ``project_id`` ist die Projekt-``id`` aus dem Feld ``project=`` des Boot-Markers
    (kanonische UUID, kleingeschrieben); ``None`` ohne Marker, ohne das Feld oder bei
    ungültigem Wert.
    """

    text: str
    raw: str
    level: str
    device_ms: int | None
    partial: bool = False
    session_start: str | None = None
    boot_reason: str | None = None
    project_id: str | None = None


def strip_ansi(s: str) -> str:
    return _ANSI_RE.sub("", s)


def parse_boot_marker(text: str) -> tuple[str, str | None] | None:
    """Boot-Marker im ``text`` einer ``info``-Lib-Zeile → ``(reason, project_id)``.

    ``None``, wenn ``text`` kein Marker ist (anderes Präfix, ``reason`` fehlt oder ist
    leer). ``project_id`` ist ``None`` ohne gültiges Feld ``project``. Unbekannte Felder
    und Teile ohne ``=`` zählen nicht; bei doppelten Feldern gilt das erste.
    """
    if not text.startswith(_BOOT_MARKER_PREFIX):
        return None
    fields: dict[str, str] = {}
    for part in text[len(_BOOT_MARKER_PREFIX):].split():
        key, sep, value = part.partition("=")
        if sep and key not in fields:
            fields[key] = value
    reason = fields.get("reason")
    if not reason:
        return None
    return reason, canonical_uuid(fields.get("project"))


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
            out.extend(self._make(chunk, partial=False))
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
        return self._make(chunk, partial=True)

    def _make(self, chunk: bytes, partial: bool) -> list[ParsedLine]:
        """Eine Zeile (ohne ``\\n``) auswerten; liefert 0, 1 oder 2 Zeilen.

        Leere Zeilen entfallen. Eine Nicht-Lib-Zeile mit Lib-Sequenz an Position > 0 wird
        einmal geteilt: Fremdtext davor (``partial=False``), dann der Rest.
        """
        if not chunk.replace(b"\r", b""):
            return []
        if chunk.endswith(b"\r"):
            chunk = chunk[:-1]
        if parse_line(chunk.decode("utf-8", errors="replace"))[2] is None:
            m = _LIB_SEQ_RE.search(chunk)
            if m and m.start() > 0:
                # der Vorteil enthält keine Lib-Sequenz (erster Treffer), wird also nicht
                # erneut geteilt; leer -> entfällt, wie jede Zeile
                head = self._make(chunk[: m.start()], partial=False)
                return [*head, self._make_one(chunk[m.start():], partial)]
        return [self._make_one(chunk, partial)]

    def _make_one(self, chunk: bytes, partial: bool) -> ParsedLine:
        raw = chunk.decode("utf-8", errors="replace")
        level, text, device_ms = parse_line(raw)
        session_start: str | None = None
        boot_reason: str | None = None
        project_id: str | None = None

        if device_ms is None:
            if text.lstrip("\x00 \t").startswith("rst:0x"):
                session_start = REASON_ROM_RESET
        else:
            marker = parse_boot_marker(text) if level == "info" else None
            if marker:
                boot_reason, project_id = marker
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
            project_id=project_id,
        )


def levels_at_least(level: str) -> tuple[str, ...]:
    """Level-Filter nach spec_rest: Mindest-Level, ``raw`` liefert nur ``raw``."""
    if level == "raw":
        return ("raw",)
    if level not in LEVELS:
        raise ValueError(f"unknown level: {level}")
    return LEVELS[LEVELS.index(level):]
