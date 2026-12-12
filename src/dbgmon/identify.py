"""Board-Identität per ``esptool``: die Basis-MAC eines ESP32 am Port lesen.

``read_mac`` startet ``python -m esptool --port <port> read-mac`` als Kindprozess (ohne
Shell, unter Windows ohne Konsolenfenster). ``esptool`` versetzt das Board per DTR/RTS in
den Download-Modus, liest die MAC aus dem eFuse und startet das Board danach neu
(Hard-Reset, Standard von ``--before``/``--after``). Der Port muss dafür frei sein — das
Freigeben und Zurückholen ist Sache des Aufrufers.

Ausgabe von ``esptool`` (v5; v4 in Klammern)::

    Chip type:          ESP32-D0WD-V3 (revision v3.1)     (Chip is ESP32-D0WD-V3 (revision v3.1))
    MAC:                24:0a:c4:12:34:56                 (MAC: 24:0a:c4:12:34:56)

Chips mit EUI64 (z. B. ESP32-C6, -H2) geben unter ``MAC:`` die 8 Byte lange EUI64 aus und
die Basis-MAC unter ``BASE MAC:`` — dann gilt ``BASE MAC``. Fehler meldet ``IdentifyError``
mit einer englischen Meldung für Menschen (in der API als ``message`` durchgereicht).

Für Tests und spätere Aufrufer ist der Leser austauschbar (``MacReader``).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from importlib import metadata

DEFAULT_TIMEOUT_S = 20.0

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_HEX = "[0-9a-fA-F]{2}"
_MAC_INPUT_RE = re.compile(rf"{_HEX}(?::{_HEX}){{5}}|{_HEX}(?:-{_HEX}){{5}}|[0-9a-fA-F]{{12}}")
# "MAC:" bzw. "BASE MAC:" am Zeilenanfang, Wert mit Doppelpunkten (6 oder 8 Byte)
_MAC_LINE_RE = re.compile(rf"^\s*(BASE MAC|MAC):\s*({_HEX}(?::{_HEX})+)\s*$")
# v5 "Chip type:          …", v4 "Chip is …" (nicht "Detecting chip type... ESP32")
_CHIP_LINE_RE = re.compile(r"^\s*Chip (?:type:|is)\s+(\S.*?)\s*$")
_CHIP_SUFFIX_RE = re.compile(r"\s*(?:\(revision [^)]*\)|in Secure Download Mode)\s*$")
_FATAL_RE = re.compile(r"A (?:fatal|serial exception) error occurred:\s*(.+)")


class IdentifyError(Exception):
    """Die MAC ließ sich nicht ermitteln; die Meldung ist englisch und für Menschen gedacht."""


@dataclass(frozen=True)
class IdentifyResult:
    mac: str  # normalisiert: klein, mit Doppelpunkten
    chip: str | None  # z. B. "ESP32-D0WD-V3", ohne Revision; None, wenn esptool keinen nennt


MacReader = Callable[[str, float], IdentifyResult]
"""Liest die MAC am Port (``port``, ``timeout_s``); Fehler als ``IdentifyError``."""


def normalize_mac(value: str) -> str:
    """MAC in die Ausgabeform ``aa:bb:cc:dd:ee:ff`` bringen.

    Angenommen werden ``aa:bb:…``, ``aa-bb-…`` und 12 Hex-Ziffern ohne Trennzeichen,
    Groß- und Kleinschreibung egal. Sonst ``ValueError``.
    """
    text = value.strip() if isinstance(value, str) else ""
    if not _MAC_INPUT_RE.fullmatch(text):
        raise ValueError(f"invalid MAC address: {value!r} (expected aa:bb:cc:dd:ee:ff)")
    digits = re.sub("[:-]", "", text).lower()
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


def parse_esptool_output(text: str) -> IdentifyResult:
    """MAC (``BASE MAC`` vor ``MAC``, jeweils der erste Treffer) und Chip-Typ aus der Ausgabe."""
    macs: dict[str, str] = {}
    chip: str | None = None
    for raw_line in _ANSI_RE.sub("", text).splitlines():
        line = raw_line.rstrip("\r")
        m = _MAC_LINE_RE.match(line)
        if m:
            macs.setdefault(m.group(1), m.group(2))
            continue
        m = _CHIP_LINE_RE.match(line)
        if m and chip is None:
            chip = _CHIP_SUFFIX_RE.sub("", m.group(1)).strip() or None
    for key in ("BASE MAC", "MAC"):
        value = macs.get(key)
        if value is None:
            continue
        try:
            return IdentifyResult(mac=normalize_mac(value), chip=chip)
        except ValueError:
            continue  # z. B. EUI64 (8 Byte) unter "MAC:"
    raise IdentifyError("esptool output contains no MAC address")


def _command_name() -> str:
    """``read-mac`` ab esptool v5, ``read_mac`` davor; ``IdentifyError`` ohne esptool."""
    try:
        version = metadata.version("esptool")
    except metadata.PackageNotFoundError:
        raise IdentifyError("esptool is not installed") from None
    major = version.split(".", 1)[0]
    return "read_mac" if major.isdigit() and int(major) < 5 else "read-mac"


def _failure_message(port: str, returncode: int, output: str) -> str:
    """Verständliche Meldung zu einem gescheiterten esptool-Lauf."""
    text = _ANSI_RE.sub("", output)
    if "No module named esptool" in text:
        return "esptool is not installed"
    if "Could not open" in text or "could not open port" in text:
        if "FileNotFoundError" in text:
            return f"Port {port} does not exist (is the board plugged in?)"
        if "PermissionError" in text or "Access is denied" in text:
            return f"Port {port} is busy (opened by another program?)"
        return f"Could not open port {port} (busy or missing)"
    if "Failed to connect" in text:
        return f"No ESP32 answered on {port} (could not enter download mode)"
    if "Secure Download Mode" in text:
        return f"The chip on {port} is in Secure Download Mode; esptool cannot read its MAC"
    if "chip stopped responding" in text:
        return f"The chip on {port} stopped responding"
    m = _FATAL_RE.search(text)
    detail = m.group(1).strip() if m else ""
    if not detail:
        lines = [x.strip() for x in text.splitlines() if x.strip()]
        detail = lines[-1] if lines else ""
    suffix = f": {detail}" if detail else ""
    return f"esptool failed on {port} (exit code {returncode}){suffix}"


def read_mac(port: str, timeout_s: float = DEFAULT_TIMEOUT_S) -> IdentifyResult:
    """MAC des Boards an ``port`` per ``esptool`` lesen; das Board startet dabei neu.

    Der Port muss frei sein. Nach ``timeout_s`` wird esptool beendet. Fehler (Zeitlimit,
    Port fehlt/belegt, kein ESP, esptool fehlt) als ``IdentifyError``.
    """
    command = [sys.executable, "-m", "esptool", "--port", port, _command_name()]
    env = dict(os.environ)
    # keine Farben, keine Zeilenumbrüche nach Konsolenbreite, Ausgabe als UTF-8
    env.update({"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "250", "PYTHONIOENCODING": "utf-8"})
    try:
        proc = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:  # run() hat den Prozess bereits beendet
        raise IdentifyError(f"esptool did not finish within {timeout_s:g} s on {port}") from None
    except FileNotFoundError:
        raise IdentifyError(f"Python interpreter for esptool not found: {sys.executable}") from None
    except OSError as e:
        raise IdentifyError(f"Could not start esptool: {e}") from None
    output = proc.stdout or ""
    if proc.returncode != 0:
        raise IdentifyError(_failure_message(port, proc.returncode, output))
    return parse_esptool_output(output)


DEFAULT_READER: MacReader = read_mac
