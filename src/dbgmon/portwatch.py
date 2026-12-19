"""Port-Wächter: welche Ports der Daemon automatisch öffnet (spec_rest_geraete).

Automatisch ist ein Port, dessen USB-VID zu einem bekannten Board-Chip gehört
(``BOARD_VIDS``) und der nicht in der Ignorier-Liste steht (``IgnoreList``, aus
``DBGMON_IGNORE_PORTS``). Die Port-Liste samt USB-Kennung liefert ein austauschbarer
``PortScanner`` (Standard ``system_port_infos``: ``serial.tools.list_ports.comports()``);
Tests übergeben einen Fake. Den Thread, der die Liste jede Sekunde liest und die
Verbindungen anpasst, führt der ``ProjectManager`` (``dbgmon-portwatch``).

Ohne übergebenen Scanner läuft im ``ProjectManager`` **kein** Wächter — nur
``dbgmon serve`` übergibt ``system_port_infos`` (außer bei ``DBGMON_AUTO_PORTS=off``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

WATCH_INTERVAL_S = 1.0

AUTO_PORTS_ENV = "DBGMON_AUTO_PORTS"
IGNORE_PORTS_ENV = "DBGMON_IGNORE_PORTS"
_OFF_VALUES = frozenset({"off", "0", "false", "no"})

# USB-VIDs bekannter USB-Seriell-Chips von Boards
BOARD_VIDS: dict[int, str] = {
    0x10C4: "Silicon Labs CP210x",
    0x1A86: "WCH CH340/CH9102",
    0x0403: "FTDI",
    0x303A: "Espressif (native USB)",
    0x2341: "Arduino",
    0x2A03: "Arduino",
    0x067B: "Prolific PL2303",
}

_VID_PID_RE = re.compile(r"([0-9A-Fa-f]{1,4}):([0-9A-Fa-f]{1,4})")


@dataclass(frozen=True)
class PortInfo:
    """Ein Port der Port-Liste: Gerätename und USB-Kennung (``None`` ohne USB)."""

    device: str
    vid: int | None = None
    pid: int | None = None


PortScanner = Callable[[], Iterable[PortInfo]]
"""Liefert die Ports, die das System gerade kennt, mit USB-Kennung."""


def system_port_infos() -> list[PortInfo]:
    """Ports laut ``serial.tools.list_ports.comports()`` (``device``, ``vid``, ``pid``)."""
    from serial.tools import list_ports

    return [port_info(p) for p in list_ports.comports()]


def port_info(p: object) -> PortInfo:
    """``PortInfo`` aus einem Eintrag von ``comports()`` (fehlende Felder: ``None``)."""
    vid = getattr(p, "vid", None)
    pid = getattr(p, "pid", None)
    return PortInfo(
        str(getattr(p, "device", "")),
        vid if isinstance(vid, int) else None,
        pid if isinstance(pid, int) else None,
    )


@dataclass(frozen=True)
class IgnoreList:
    """Ports, die nie automatisch geöffnet werden: Namen (casefold) und ``(VID, PID)``."""

    names: frozenset[str] = field(default_factory=frozenset)
    ids: frozenset[tuple[int, int]] = field(default_factory=frozenset)
    text: str = ""  # die Liste, wie sie angegeben wurde (Anzeige)

    @classmethod
    def parse(cls, value: str | None) -> IgnoreList:
        """Komma-Liste aus Portnamen (``COM7``) und ``VID:PID`` in Hex (``1A86:7523``).

        Ein Eintrag, der wie ``VID:PID`` aussieht, gilt als USB-Kennung, alles andere als
        Portname (ohne Beachtung der Schreibweise); leere Einträge entfallen.
        """
        names: set[str] = set()
        ids: set[tuple[int, int]] = set()
        entries = [e.strip() for e in (value or "").split(",")]
        entries = [e for e in entries if e]
        for entry in entries:
            m = _VID_PID_RE.fullmatch(entry)
            if m:
                ids.add((int(m.group(1), 16), int(m.group(2), 16)))
            else:
                names.add(entry.casefold())
        return cls(frozenset(names), frozenset(ids), ", ".join(entries))

    def __bool__(self) -> bool:
        return bool(self.names or self.ids)

    def ignores(self, info: PortInfo) -> bool:
        if info.device.casefold() in self.names:
            return True
        return info.vid is not None and info.pid is not None and (info.vid, info.pid) in self.ids


def is_board_port(info: PortInfo, ignore: IgnoreList | None = None) -> bool:
    """Öffnet der Wächter diesen Port? Bekannter Board-Chip, kein URL-Port, nicht ignoriert."""
    if not info.device or "://" in info.device or info.vid not in BOARD_VIDS:
        return False
    return ignore is None or not ignore.ignores(info)


def auto_ports_enabled(env: Mapping[str, str]) -> bool:
    """``DBGMON_AUTO_PORTS``: ``off`` (auch ``0``, ``false``, ``no``) schaltet den Wächter ab."""
    return env.get(AUTO_PORTS_ENV, "").strip().casefold() not in _OFF_VALUES


__all__ = [
    "AUTO_PORTS_ENV",
    "BOARD_VIDS",
    "IGNORE_PORTS_ENV",
    "IgnoreList",
    "PortInfo",
    "PortScanner",
    "WATCH_INTERVAL_S",
    "auto_ports_enabled",
    "is_board_port",
    "port_info",
    "system_port_infos",
]
