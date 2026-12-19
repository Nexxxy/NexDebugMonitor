"""Kommandozeile ``dbgmon`` (Vertrag: docs/spec/spec_cli.md).

Jeder Befehl außer ``serve`` und ``lib check`` (rein lokal, ``libcore.py``) ist ein dünner
Client der REST-API (``client.py``).
Ein Befehl besteht aus einer ``_add_<name>``-Funktion für die Argumente und einem
Handler ``cmd_<name>``, der den Exit-Code liefert. Fehler des Clients werden in
``main`` auf die Exit-Codes abgebildet (3 = Daemon nicht erreichbar, 4 = sonstiger
Fehler, 5 = Board nur für andere Projekte eingetragen, ``device_owned``; ``esp-flash``
behandelt seine Fehler selbst und endet bei Strg+C mit 130);
argparse-Fehler enden ebenfalls mit 4 (nicht mit argparse' 2, das bei ``wait``
„Fehlschlag“ bedeutet).

Projektbezogene Befehle brauchen ein Projekt: ``-p/--project`` (vor oder nach dem
Befehl), sonst ``DBGMON_PROJECT``, sonst die ``id`` aus der Projekt-Datei
``.dbgmon.json`` (gesucht ab dem aktuellen Verzeichnis aufwärts, ``projectfile.py``).
Es geht als Query-Parameter ``project`` an die API; fehlt es, endet der Befehl mit
Exit 4 und listet die vorhandenen Projekte. ``dbgmon init`` legt die Projekt-Datei an
und stellt das Projekt im Daemon sicher.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, TextIO

from . import __version__, libcore
from . import flash as flash_mod
from .apiinfo import DOC_FILES, REPO_ROOT, parse_version
from .client import (
    CONNECT_TIMEOUT_S,
    PROJECT_ENV,
    URL_ENV,
    ApiError,
    Client,
    ClientError,
    Unreachable,
    daemon_url,
    device_path,
    flash_job_path,
    is_off,
    project_path,
)
from .identify import normalize_mac
from .parser import ALL_LEVELS as LEVELS
from .portwatch import AUTO_PORTS_ENV, IGNORE_PORTS_ENV, IgnoreList, auto_ports_enabled, system_port_infos
from .projectfile import (
    PROJECT_FILE,
    ProjectFile,
    ProjectFileError,
    canonical_uuid,
    find_project_file,
    read_project_file,
    write_project_file,
)
from .store import SOURCES, UNKNOWN_ID

if TYPE_CHECKING:
    from .projects import ProjectManager

EXIT_OK = 0
EXIT_WAIT_TIMEOUT = 1
EXIT_WAIT_FAIL = 2
EXIT_UNREACHABLE = 3
EXIT_ERROR = 4
EXIT_DEVICE_OWNED = 5  # 409 device_owned: Board nur für andere Projekte eingetragen
EXIT_INTERRUPTED = 130  # nur esp-flash: Strg+C beendet das Mitlesen, der Flash läuft weiter

DEFAULT_BAUD = 115200
DEFAULT_HTTP_PORT = 3333
DEFAULT_TAIL = 20
DEFAULT_WAIT_TIMEOUT_S = 10.0
DEFAULT_LEASE_S = 120.0
LEASE_MIN_S, LEASE_MAX_S = 1.0, 3600.0
LEASE_HELP = "lease in seconds, 1–3600 (default 120)"
JSON_HELP = "output as JSON (one line per record)"
PROJECT_HELP = f"project (name or UUID); default from {PROJECT_ENV}, else the id in {PROJECT_FILE}"
INIT_HINT = f"dbgmon init (creates {PROJECT_FILE} and the project in the daemon)"
YES_HELP = "delete without asking"
YES_ANSWERS = ("y", "yes")

# Flash-Hook (spec_rest_port): 0,5 s Verbindungs-Timeout. Die Antwort auf release kommt
# erst nach dem Schließen des Ports, davor ermittelt der Daemon ggf. die Identität des
# Boards (esptool, bis etwa 20 s) — Lese-Timeout daher mindestens 30 s.
FLASH_CONNECT_TIMEOUT_S = 0.5
FLASH_READ_TIMEOUT_S = 15.0
RELEASE_READ_TIMEOUT_S = 45.0
FORCE_FLASH_HINT = "Ask the user before using --force-flash."
FORCE_FLASH_HELP = (
    "release even if the board is registered only for other projects: also register it for this"
    " project (it stays in its other projects) — only after asking the user, never by default"
)
WAIT_HTTP_MARGIN_S = 15.0
FLASH_GRACE_S = 5.0

# Geräte und Verbindungen (spec_rest_geraete): identify dauert bis etwa 20 s (esptool),
# assign und device set öffnen den Port ggf. mit anderer Baudrate neu — Lese-Timeout ≥ 30 s.
CONNECTION_READ_TIMEOUT_S = 45.0
EXIT_NOT_IDENTIFIED = 1
FORCE_HINT = "Ask the user before using --force."
FORCE_HELP = (
    "also register the board for this project (it stays in its other projects); ask the user first"
    " — never by default"
)

# Beenden über POST /api/shutdown: uvicorn bricht noch laufende Anfragen nach
# SHUTDOWN_GRACE_S ab; hängt der Prozess danach trotzdem, beendet ihn die Notbremse.
SHUTDOWN_GRACE_S = 5
SHUTDOWN_WATCHDOG_S = 15.0

Handler = Callable[[argparse.Namespace], int]
SubParsers = argparse._SubParsersAction  # type: ignore[type-arg]


class CliParser(argparse.ArgumentParser):
    """ArgumentParser, der bei Parameterfehlern mit Exit 4 statt 2 endet."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(EXIT_ERROR, f"{self.prog}: error: {message}\n")


class UsageError(Exception):
    """Aufruferfehler, den argparse nicht erkennt (z. B. fehlendes Projekt) — Exit 4."""


# ---------------------------------------------------------------------- Ausgabe


_COLORS = {"debug": "90", "info": "", "warn": "33", "error": "1;31", "raw": "35"}


class Output:
    """Schreibt Datensätze als Text (Level farbig nur am Terminal) oder als JSON-Zeilen."""

    def __init__(self, as_json: bool, stream: TextIO | None = None):
        self.as_json = as_json
        self.stream = stream if stream is not None else sys.stdout
        self.color = not as_json and _use_color(self.stream)

    def json(self, obj: Any) -> None:
        print(json.dumps(obj), file=self.stream, flush=True)

    def text(self, text: str = "") -> None:
        print(text, file=self.stream, flush=True)

    def line(self, line: dict[str, Any]) -> None:
        if self.as_json:
            self.json(line)
        else:
            self.text(format_line(line, self.color))


def _use_color(stream: TextIO) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    try:
        if not stream.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    return _enable_vt_mode()


def _enable_vt_mode() -> bool:
    """Schaltet unter Windows die ANSI-Verarbeitung der Konsole ein."""
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))  # VIRTUAL_TERMINAL_PROCESSING
    except (AttributeError, OSError):
        return False


def _parse_ts(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


def _clock(ts: str | None) -> str:
    """``HH:MM:SS.mmm`` aus einem ISO-Zeitstempel."""
    dt = _parse_ts(ts)
    if dt is None:
        return str(ts)
    return dt.strftime("%H:%M:%S.") + f"{dt.microsecond // 1000:03d}"


def _datetime(ts: str | None) -> str:
    dt = _parse_ts(ts)
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt is not None else str(ts)


def format_line(line: dict[str, Any], color: bool = False) -> str:
    """``#4711 14:02:11.482 WARN  [53120] MQTT reconnect failed`` (host/system mit ``<quelle>``)."""
    level = str(line.get("level", ""))
    tag = f"{level.upper():<5}"
    code = _COLORS.get(level, "")
    if color and code:
        tag = f"\x1b[{code}m{tag}\x1b[0m"
    parts = [f"#{line.get('id')}", _clock(line.get("ts")), tag]
    source = line.get("source")
    if source and source != "device":
        parts.append(f"<{source}>")
    if line.get("device_ms") is not None:
        parts.append(f"[{line['device_ms']}]")
    parts.append(str(line.get("text", "")))
    return " ".join(parts)


def format_status(st: dict[str, Any]) -> list[str]:
    """Ein ``Project``-Objekt als ``Feld: Wert``-Zeilen."""
    rows = [
        ("Project", f"{st.get('name')} ({st.get('id')})"),
        ("State", f"{st.get('state')} since {_clock(st.get('state_since'))}"),
        ("Port", f"{_port_text(st, '(none)')} @ {st.get('baud')} baud"),
        ("Session", "(none)" if st.get("session") is None else str(st["session"])),
        ("Last ID", str(st.get("last_id"))),
    ]
    if st.get("lease_remaining_s") is not None:
        rows.append(("Lease", f"{st['lease_remaining_s']:.0f} s left"))
    if st.get("last_error"):
        rows.append(("Last error", str(st["last_error"])))
    width = max(len(k) for k, _ in rows) + 1
    lines = [f"{k + ':':<{width}} {v}" for k, v in rows]
    if "board" in st:
        lines.append(format_board(st))
    return lines


def _port_text(st: dict[str, Any], none: str) -> str:
    """Wirksamer Port eines ``Project``: ohne festen Port mit „(auto)“ (bzw. nur „(auto)“, solange
    kein Board verbunden ist); System-Projekt bzw. ohne ``port_pinned`` (älterer Daemon): ``none``."""
    port = st.get("port")
    auto = st.get("port_pinned") is False and not st.get("system")
    if port:
        return f"{port} (auto)" if auto else str(port)
    return "(auto)" if auto else none


def format_board(st: dict[str, Any]) -> str:
    """Die Zeile ``board:`` eines ``Project``-Objekts (``board``/``board_owner``, spec_cli ``status``)."""
    board = st.get("board")
    if board == "own":
        mac = _board_mac(st)
        return f"board: own ({mac})" if mac else "board: own"
    if board == "other":
        owner = st.get("board_owner") or {}
        return f"board: assigned to project {owner.get('name') or owner.get('id') or '?'}"
    if board == "unknown":
        return "board: unknown"
    return "board: -"


def _board_mac(st: dict[str, Any]) -> str | None:
    """MAC des eigenen Geräts, das gerade am eingetragenen Port identifiziert steckt."""
    port = str(st.get("port") or "").casefold()
    for dev in st.get("devices") or []:
        if port and str(dev.get("port") or "").casefold() == port:
            return dev.get("mac")
    return None


def _table(rows: list[list[str]]) -> list[str]:
    """Kopfzeile + Zeilen als Tabelle mit zwei Leerzeichen zwischen den Spalten."""
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return ["  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip() for r in rows]


def _project_note(p: dict[str, Any]) -> str:
    if p.get("lease_remaining_s") is not None:
        return f"lease {p['lease_remaining_s']:.0f} s left"
    return str(p.get("last_error") or "")


def format_projects(projects: list[dict[str, Any]], with_id: bool = False) -> list[str]:
    """Projekte als Tabelle (Kopfzeile + eine Zeile je Projekt)."""
    header = ["PROJECT", *(["ID"] if with_id else []), "STATE", "PORT", "BAUD", "SESSION", "NOTE"]
    rows = [header]
    for p in projects:
        session = "-" if p.get("session") is None else str(p["session"])
        rows.append(
            [
                str(p.get("name")),
                *([str(p.get("id"))] if with_id else []),
                str(p.get("state")),
                _port_text(p, "-"),
                str(p.get("baud")),
                session,
                _project_note(p),
            ]
        )
    return _table(rows)


def _ref_name(ref: Any) -> str:
    """Name aus ``{ "id", "name" }``, sonst ``-``."""
    return str(ref.get("name") or ref.get("id")) if isinstance(ref, dict) else "-"


def format_connections(conns: list[dict[str, Any]]) -> list[str]:
    """Verbindungen als Tabelle: Port, Zustand, MAC (sonst die Identität), Projekt."""
    rows = [["PORT", "STATE", "MAC", "PROJECT"]]
    for c in conns:
        rows.append(
            [
                str(c.get("port")),
                str(c.get("state")),
                str(c.get("mac") or c.get("identity") or "-"),
                _ref_name(c.get("project")),
            ]
        )
    return _table(rows)


def _device_projects(d: dict[str, Any]) -> str:
    """Namen aller Projekte eines Geräts, kommagetrennt, das letzte zuerst (sonst ``project``)."""
    projects = d.get("projects")
    if isinstance(projects, list) and projects:
        return ",".join(_ref_name(p) for p in projects)
    return _ref_name(d.get("project"))


def format_devices(devices: list[dict[str, Any]]) -> list[str]:
    """Geräte als Tabelle: MAC, Label, Projekte, Port, Chip, ``last_seen``."""
    rows = [["MAC", "LABEL", "PROJECTS", "PORT", "CHIP", "LAST SEEN"]]
    for d in devices:
        rows.append(
            [
                str(d.get("mac")),
                str(d.get("label") or "-"),
                _device_projects(d),
                str(d.get("port") or "-"),
                str(d.get("chip") or "-"),
                _datetime(d.get("last_seen")) if d.get("last_seen") else "-",
            ]
        )
    return _table(rows)


def format_session(s: dict[str, Any]) -> str:
    start = _datetime(s.get("start"))
    if s.get("end") is None:
        end = "running"
    else:
        same_day = (s.get("start") or "")[:10] == (s.get("end") or "")[:10]
        end = _clock(s["end"])[:8] if same_day else _datetime(s["end"])
        if s.get("end_reason"):
            end += f" ({s['end_reason']})"
    first, last = s.get("first_id"), s.get("last_id")
    ids = f"#{first}–#{last}" if first is not None else "no lines"
    counts = " ".join(f"{k}={v}" for k, v in (s.get("counts") or {}).items())
    return f"Session {s.get('session')}  {start} – {end}  {s.get('reason')}  {s.get('port')}  {ids}  {counts}"


def _err(message: str) -> None:
    print(f"dbgmon: {message}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------- Argument-Typen


def _positive_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from None
    if n <= 0:
        raise argparse.ArgumentTypeError(f"must be positive: {value}")
    return n


def _seconds(value: str) -> float:
    try:
        s = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from None
    if not s > 0:
        raise argparse.ArgumentTypeError(f"must be positive: {value}")
    return s


def _lease(value: str) -> float:
    s = _seconds(value)
    if not LEASE_MIN_S <= s <= LEASE_MAX_S:
        raise argparse.ArgumentTypeError(f"must be between {LEASE_MIN_S:.0f} and {LEASE_MAX_S:.0f}")
    return s


def _uuid_arg(value: str) -> str:
    pid = canonical_uuid(value)
    if pid is None:
        raise argparse.ArgumentTypeError(
            f"not a UUID in canonical form (8-4-4-4-12 hex digits): {value!r}"
        )
    return pid


def _session_ref(value: str) -> str:
    if value == "current":
        return value
    _positive_int(value)
    return value


def _json_flag(p: argparse.ArgumentParser) -> None:
    # SUPPRESS: ein --json vor dem Befehl (Hauptparser) wird nicht überschrieben
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=JSON_HELP)


def _project_flag(p: argparse.ArgumentParser) -> None:
    # SUPPRESS: ein -p vor dem Befehl (Hauptparser) wird nicht überschrieben
    p.add_argument("-p", "--project", metavar="NAME|UUID", default=argparse.SUPPRESS, help=PROJECT_HELP)


def _add(
    sub: SubParsers,
    name: str,
    help_text: str,
    handler: Handler,
    json_flag: bool = True,
    project_flag: bool = False,
) -> Any:
    p = sub.add_parser(name, help=help_text, description=help_text)
    if json_flag:
        _json_flag(p)
    if project_flag:
        _project_flag(p)
    p.set_defaults(handler=handler)
    return p


def _output(args: argparse.Namespace) -> Output:
    return Output(bool(getattr(args, "json", False)))


# ---------------------------------------------------------------------- Projektangabe


def _given_project(args: argparse.Namespace) -> str | None:
    """Projekt aus ``-p/--project``, sonst ``DBGMON_PROJECT``, sonst ``id`` der Projekt-Datei.

    ``None``, wenn keine Quelle etwas liefert. Stammt das Projekt aus der Datei, steht sie
    danach in ``args.project_file`` (für den ``dbgmon init``-Hinweis bei 404). Eine kaputte
    Datei ist ein ``UsageError`` (Exit 4).
    """
    for value in (getattr(args, "project", None), os.environ.get(PROJECT_ENV)):
        if value is not None and value.strip():
            return value.strip()
    pf = _project_from_file()
    if pf is None:
        return None
    args.project_file = pf
    return pf.id


def _project_from_file(start: Path | None = None) -> ProjectFile | None:
    """Projekt-Datei ab ``start`` (Standard: aktuelles Verzeichnis) aufwärts lesen."""
    path = find_project_file(start)
    if path is None:
        return None
    try:
        return read_project_file(path)
    except ProjectFileError as exc:
        raise UsageError(f"project file {exc.path} is invalid: {exc.message}") from exc


def _file_hint(args: argparse.Namespace, exc: ClientError) -> str:
    """Hinweis auf ``dbgmon init``, wenn der Daemon die ``id`` aus der Projekt-Datei nicht kennt."""
    pf: ProjectFile | None = getattr(args, "project_file", None)
    if pf is None or not isinstance(exc, ApiError) or exc.code != "not_found" or pf.id not in exc.message:
        return ""
    return f" — the project from {pf.path} is unknown to the daemon; create it with {INIT_HINT}"


def _require_project(args: argparse.Namespace, alternative: str = "") -> str:
    """Projekt des Befehls; fehlt es, ``UsageError`` mit der Liste der Projekte."""
    project = _given_project(args)
    if project is None:
        raise UsageError(_missing_project_message(alternative))
    return project


def _missing_project_message(alternative: str) -> str:
    lines = [
        f"no project given — set -p/--project NAME|UUID or the environment variable {PROJECT_ENV}"
        + alternative
        + f", or run {INIT_HINT} in the firmware project"
    ]
    try:
        projects = Client().get("/api/projects")["projects"]
    except ClientError:
        return lines[0]  # Daemon nicht erreichbar: nur die Meldung
    if any(p.get("id") != UNKNOWN_ID for p in projects):  # das System-Projekt zählt nicht
        lines.append("Existing projects:")
        lines += [f"  {row}" for row in format_projects(projects, with_id=True)]
    else:
        lines.append("There are no projects yet (create one: dbgmon project add NAME).")
    return "\n".join(lines)


def _pq(project: str) -> dict[str, Any]:
    """Query-Parameter ``project`` für projektbezogene Endpunkte."""
    return {"project": project}


def _confirm(question: str, assume_yes: bool) -> bool:
    """Rückfrage auf stderr; ohne Terminal und ohne ``--yes`` gibt es keine Bestätigung."""
    if assume_yes:
        return True
    try:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        interactive = False
    if not interactive:
        _err("cannot ask for confirmation (no terminal) — use --yes to delete without asking")
        return False
    print(f"{question} [y/N] ", end="", file=sys.stderr, flush=True)
    answer = sys.stdin.readline().strip().casefold()
    if answer in YES_ANSWERS:
        return True
    _err("aborted — nothing deleted")
    return False


# ---------------------------------------------------------------------- serve


def _add_serve(sub: SubParsers) -> None:
    p = _add(sub, "serve", "start the daemon and web UI", cmd_serve, json_flag=False)
    p.add_argument(
        "--project",
        metavar="NAME",
        help="project that --port/--baud apply to (created if missing)",
    )
    p.add_argument(
        "--port",
        help="fixed COM port of the project (optional), e.g. COM3; otherwise the stored setting —"
        f" boards on known USB serial chips are found on any port (off: {AUTO_PORTS_ENV}=off)",
    )
    p.add_argument(
        "--baud", type=int, help=f"baud rate (otherwise the project's stored rate, default {DEFAULT_BAUD})"
    )
    p.add_argument("--http-port", type=int, default=DEFAULT_HTTP_PORT, help="HTTP port on 127.0.0.1")
    p.add_argument(
        "--db", type=Path, help="path of the history database (otherwise DBGMON_DB or %%LOCALAPPDATA%%)"
    )


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn
    from uvicorn.main import STARTUP_FAILURE

    from .projects import ProjectError, ProjectManager
    from .server import create_app
    from .store import Store, default_db_path

    if args.baud is not None and args.baud <= 0:
        print("Error: --baud must be a positive integer", file=sys.stderr)
        return EXIT_ERROR

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Port-Wächter (spec_rest_geraete#Automatische Ports): nur serve greift auf echte Ports zu
    scanner = system_port_infos if auto_ports_enabled(os.environ) else None
    ignore = IgnoreList.parse(os.environ.get(IGNORE_PORTS_ENV))
    store = Store(args.db or default_db_path())
    try:
        manager = ProjectManager(store, port_scanner=scanner, ignore_ports=ignore)
        try:
            _prepare_projects(manager, args.project, args.port, args.baud)
        except ProjectError as exc:
            print(f"Error: {exc.message}", file=sys.stderr)
            return EXIT_ERROR
        server: uvicorn.Server | None = None

        def stop_server() -> None:
            # POST /api/shutdown: Wartende sind beendet, alle Monitore sind gestoppt
            if server is not None:
                server.should_exit = True
            _start_exit_watchdog(SHUTDOWN_WATCHDOG_S)

        app = create_app(manager, on_shutdown=stop_server)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=args.http_port,
                log_level="info",
                timeout_graceful_shutdown=SHUTDOWN_GRACE_S,
            )
        )
        print(f"dbgmon {__version__}: http://127.0.0.1:{args.http_port}  DB: {store.path}", flush=True)
        for mon in manager.monitors:
            if not mon.system:
                print(f"  Project {mon.name}: {mon.port or '(no fixed port)'}", flush=True)
        print(f"  {_auto_ports_text(manager.auto_ports, ignore)}", flush=True)
        with suppress(KeyboardInterrupt):  # Strg+C beendet den Daemon regulär
            server.run()
        if not server.started:  # z. B. HTTP-Port belegt (wie uvicorn.run)
            return STARTUP_FAILURE
    finally:
        store.close()
    return EXIT_OK


def _auto_ports_text(enabled: bool, ignore: IgnoreList) -> str:
    """Startzeile von ``serve`` zum Port-Wächter (spec_cli_daemon)."""
    if not enabled:
        return f"Auto ports: off ({AUTO_PORTS_ENV})"
    return f"Auto ports: on, ignoring {ignore.text}" if ignore else "Auto ports: on"


def _prepare_projects(
    manager: ProjectManager, project: str | None, port: str | None, baud: int | None
) -> None:
    """Projekte vor dem Start einrichten (spec_cli ``serve``).

    ``--project``: dieses Projekt (anlegen, falls es fehlt) bekommt ``--port``/``--baud``.
    Ohne ``--project``: gibt es kein Projekt, wird ``default`` angelegt; ``--port``/``--baud``
    gelten dann für das einzige Projekt — bei mehreren ist das ein Fehler mit der Liste. Das
    System-Projekt ``Unknown`` zählt dabei nicht mit.
    Ohne ``--port``/``--baud`` übernimmt jedes Projekt seine gespeicherte Konfiguration.
    """
    from .projects import ProjectError
    from .store import DEFAULT_PROJECT

    if project is not None:
        try:
            mon = manager.get(project)
        except ProjectError as exc:
            if exc.code != "not_found":
                raise
            manager.create(project, port, baud)
            return
    else:
        monitors = [m for m in manager.monitors if m.project_id != UNKNOWN_ID]  # ohne System-Projekt
        if not monitors:
            manager.create(DEFAULT_PROJECT, port, baud)
            return
        if port is None and baud is None:
            return
        if len(monitors) > 1:
            names = ", ".join(m.name for m in monitors)
            message = f"--port/--baud: several projects exist ({names}) — specify --project NAME"
            raise ProjectError("invalid_param", message)
        mon = monitors[0]
    if port is not None or baud is not None:
        manager.update(mon.project_id, port=port, baud=baud)


def _start_exit_watchdog(seconds: float) -> None:
    """Notbremse: endet der Prozess nach dem Beenden nicht binnen ``seconds``, hart beenden."""

    def guard() -> None:
        time.sleep(seconds)
        logging.getLogger(__name__).error(
            "daemon did not exit on its own within %.0f s — killing the process", seconds
        )
        logging.shutdown()
        os._exit(EXIT_ERROR)

    threading.Thread(target=guard, name="dbgmon-exit-watchdog", daemon=True).start()


# ---------------------------------------------------------------------- status, ports


def _print_status(out: Output, st: dict[str, Any]) -> None:
    if out.as_json:
        out.json(st)
    else:
        for row in format_status(st):
            out.text(row)


def _print_projects(out: Output, projects: list[dict[str, Any]], with_id: bool) -> None:
    if not projects:
        out.text("no projects (create one: dbgmon project add NAME)")
        return
    for row in format_projects(projects, with_id):
        out.text(row)


def _add_status(sub: SubParsers) -> None:
    _add(sub, "status", "state of all projects, or of the project (-p)", cmd_status, project_flag=True)


def cmd_status(args: argparse.Namespace) -> int:
    out = _output(args)
    project = _given_project(args)
    if project is not None:
        _print_status(out, Client().get(project_path(project)))
        return EXIT_OK
    st = Client().get("/api/status")
    if out.as_json:
        out.json(st)
        return EXIT_OK
    _print_projects(out, st.get("projects") or [], with_id=False)
    conns = st.get("connections") or []
    if conns:
        out.text()
        for row in format_connections(conns):
            out.text(row)
    out.text(f"dbgmon {st.get('version')}")
    return EXIT_OK


# ---------------------------------------------------------------------- handshake


def _version_arg(value: str) -> str:
    try:
        parse_version(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    return value


def _add_handshake(sub: SubParsers) -> None:
    p = _add(sub, "handshake", "daemon version; has it changed since X.Y.Z?", cmd_handshake)
    p.add_argument(
        "--known",
        type=_version_arg,
        metavar="X.Y.Z",
        help="version known to the caller (MAJOR.MINOR.PATCH); reports whether it changed",
    )


def cmd_handshake(args: argparse.Namespace) -> int:
    out = _output(args)
    # daemonweit; liefert die Projektauswahl ein Projekt, kommt sein Board-Stand mit
    project = _given_project(args)
    resp = Client().get("/api/handshake", {"version": args.known, "project": project})
    if out.as_json:
        out.json(resp)
        return EXIT_OK
    server = resp.get("version")
    out.text(f"{resp.get('service') or 'debugMonitor'} {server}")
    known = resp.get("client_version")
    if known is not None:
        if not resp.get("spec_changed"):
            out.text(f"Version unchanged ({server})")
        else:
            kind = "BREAKING" if resp.get("breaking") else "compatible"
            out.text(f"Version changed: {known} -> {server} ({kind})")
            out.text("Review the spec before continuing.")
    entry = (resp.get("docs") or {}).get("entry")
    if entry is not None:
        out.text(f"Docs: {entry}")
    if isinstance(resp.get("project"), dict):
        out.text(format_board(resp["project"]))
    return EXIT_OK


def _add_ports(sub: SubParsers) -> None:
    _add(sub, "ports", "available serial ports", cmd_ports)


def cmd_ports(args: argparse.Namespace) -> int:
    out = _output(args)
    ports = Client().get("/api/ports")["ports"]
    for p in ports:
        if out.as_json:
            out.json(p)
        else:
            auto = "  (auto)" if p.get("auto") else ""
            mark = f"  (opened by project {p.get('used_by')})" if p.get("in_use") else ""
            out.text(f"{p.get('port')}  {p.get('description')}  {p.get('hwid')}{auto}{mark}")
    if not ports and not out.as_json:
        _err("no serial ports found")
    return EXIT_OK


# ---------------------------------------------------------------------- projects, project, clear


def _add_projects(sub: SubParsers) -> None:
    _add(sub, "projects", "list projects", cmd_projects)


def cmd_projects(args: argparse.Namespace) -> int:
    out = _output(args)
    projects = Client().get("/api/projects")["projects"]
    if out.as_json:
        for p in projects:
            out.json(p)
    else:
        _print_projects(out, projects, with_id=True)
    return EXIT_OK


def _add_project(sub: SubParsers) -> None:
    p = sub.add_parser("project", help="create, change, delete projects", description="project management")
    psub = p.add_subparsers(dest="project_command", metavar="ACTION", required=True)

    add = _add(psub, "add", "create a project (the connection starts immediately)", cmd_project_add)
    add.add_argument("name", metavar="NAME", help="project name (1–40 characters)")
    add.add_argument(
        "--id", type=_uuid_arg, metavar="UUID", help="use this project id (if it already exists: unchanged)"
    )
    add.add_argument(
        "--port", help="fixed COM port (optional), e.g. COM3; without it the board is found on any port"
    )
    add.add_argument("--baud", type=_positive_int, help=f"baud rate (default {DEFAULT_BAUD})")

    upd = _add(psub, "set", "change name, port, baud rate or id of a project", cmd_project_set)
    upd.add_argument("ref", metavar="PROJECT", help="name or UUID of the project")
    upd.add_argument(
        "--id",
        type=_uuid_arg,
        metavar="UUID",
        help="new project id (re-keys the project including its history)",
    )
    upd.add_argument("--name", help="new name")
    port_group = upd.add_mutually_exclusive_group()
    port_group.add_argument("--port", help="set a fixed COM port (optional), e.g. COM5")
    port_group.add_argument(
        "--no-port",
        action="store_true",
        help="remove the fixed port (the board is then found on any port)",
    )
    upd.add_argument("--baud", type=_positive_int, help="new baud rate")

    rm = _add(psub, "rm", "delete a project with all its lines and sessions", cmd_project_rm)
    rm.add_argument("ref", metavar="PROJECT", help="name or UUID of the project")
    rm.add_argument("--yes", action="store_true", help=YES_HELP)


def _fields(args: argparse.Namespace, names: Sequence[str]) -> dict[str, Any]:
    return {k: getattr(args, k) for k in names if getattr(args, k) is not None}


def _shell_arg(value: str) -> str:
    """Wert für einen Befehlsvorschlag (in Anführungszeichen, wenn nötig)."""
    return f'"{value}"' if not value or any(c.isspace() or c in "\"'" for c in value) else value


def _rekey_hint(name: str, project_id: str) -> str:
    return f"dbgmon project set {_shell_arg(name)} --id {project_id}"


def _post_project(client: Client, body: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """``POST /api/projects``: ``(Project, angelegt)``; ``name_taken`` bei neuer id mit Abhilfe."""
    try:
        status, project = client.request_status("POST", "/api/projects", body=body)
    except ApiError as exc:
        if exc.code == "name_taken" and "id" in body:
            hint = _rekey_hint(body["name"], body["id"])
            message = (
                f"A project named {body['name']} already exists in the daemon with a different id"
                f" — switch it to id {body['id']} (including its history): {hint}"
            )
            raise ApiError(exc.status, exc.code, message) from exc
        raise
    return project, status == 201


def cmd_project_add(args: argparse.Namespace) -> int:
    body = {"name": args.name, **_fields(args, ("id", "port", "baud"))}
    project, created = _post_project(Client(), body)
    if not created:
        _err(f"project already exists (id {project.get('id')}) — unchanged")
    _print_status(_output(args), project)
    return EXIT_OK


def cmd_project_set(args: argparse.Namespace) -> int:
    body: dict[str, Any] = _fields(args, ("id", "name", "port", "baud"))
    if args.no_port:
        body["port"] = None  # Port entfernen (JSON-Merge-Patch)
    if not body:
        raise UsageError(
            "project set: nothing to change — specify --id, --name, --port, --no-port or --baud"
        )
    project = Client().patch(project_path(args.ref), body)
    _print_status(_output(args), project)
    return EXIT_OK


# ---------------------------------------------------------------------- init


def _add_init(sub: SubParsers) -> None:
    p = _add(
        sub,
        "init",
        f"set up a firmware project: read or create {PROJECT_FILE}, ensure the project exists in the daemon",
        cmd_init,
    )
    p.add_argument(
        "name",
        nargs="?",
        metavar="NAME",
        help=f"project name for a new {PROJECT_FILE} (default: name of the current directory)",
    )
    p.add_argument(
        "--port",
        help="fixed COM port (optional), e.g. COM3 — daemon only, not stored in the file;"
        " without it the board is found on any port",
    )
    p.add_argument("--baud", type=_positive_int, help=f"baud rate (default {DEFAULT_BAUD})")


def init_project_file(name: str | None, cwd: Path | None = None) -> tuple[ProjectFile, bool]:
    """Projekt-Datei für ``dbgmon init``: ``(Datei, neu angelegt)``.

    Sucht ab ``cwd`` aufwärts; gefunden → lesen (``NAME`` darf nicht abweichen). Sonst
    ``.dbgmon.json`` in ``cwd`` mit neuer UUID4 und ``NAME`` (Standard: Verzeichnisname)
    schreiben. Fehler (kaputte Datei, abweichender oder ungültiger Name) → ``UsageError``.
    """
    from .projects import ProjectError, validate_name

    here = cwd if cwd is not None else Path.cwd()
    pf = _project_from_file(here)
    if pf is not None:
        if name is not None and name.strip().casefold() != pf.name.casefold():
            raise UsageError(
                f"NAME {name!r} differs from the name {pf.name!r} in {pf.path}"
                " — omit NAME or edit the file"
            )
        return pf, False
    wanted = name if name is not None else here.absolute().name
    try:
        wanted = validate_name(wanted)
    except ProjectError as exc:
        raise UsageError(f"not a valid project name {wanted!r}: {exc.message} — specify NAME") from exc
    return write_project_file(here / PROJECT_FILE, str(uuid.uuid4()), wanted), True


def cmd_init(args: argparse.Namespace) -> int:
    out = _output(args)
    pf, file_created = init_project_file(args.name)
    settings = _fields(args, ("port", "baud"))
    client = Client()
    try:
        body = {"id": pf.id, "name": pf.name, **settings}
        project, created = _post_project(client, body)
        if not created and settings:  # gab es schon: Port/Baud dieses Rechners nachtragen
            project = client.patch(project_path(pf.id), settings)
    except Unreachable:
        state = "created" if file_created else "found"
        _err(f"project file {pf.path} {state} — project not created in the daemon (later: dbgmon init)")
        raise
    if out.as_json:
        out.json(
            {
                "file": str(pf.path),
                "file_created": file_created,
                "project_created": created,
                "project": project,
            }
        )
    else:
        out.text(f"Project file: {pf.path} ({'created' if file_created else 'found'})")
        out.text(f"Daemon:       {'project created' if created else 'project already existed'}")
        for row in format_status(project):
            out.text(row)
    daemon_name = str(project.get("name"))
    if daemon_name.casefold() != pf.name.casefold():
        _err(f"note: the project is named {daemon_name} in the daemon, {pf.name} in {pf.path}")
    return EXIT_OK


def cmd_project_rm(args: argparse.Namespace) -> int:
    out = _output(args)
    client = Client()
    project = client.get(project_path(args.ref))
    question = f"Permanently delete project {project['name']} with all its lines and sessions?"
    if not _confirm(question, args.yes):
        return EXIT_ERROR
    resp = client.delete(project_path(project["id"]))
    if out.as_json:
        out.json(resp)
    else:
        out.text(f"Project {project['name']} deleted")
    return EXIT_OK


def _add_clear(sub: SubParsers) -> None:
    p = _add(sub, "clear", "delete all lines and sessions of the project", cmd_clear, project_flag=True)
    p.add_argument("--yes", action="store_true", help=YES_HELP)


def cmd_clear(args: argparse.Namespace) -> int:
    out = _output(args)
    client = Client()
    project = client.get(project_path(_require_project(args)))
    question = f"Permanently delete all lines and sessions of {project['name']}?"
    if not _confirm(question, args.yes):
        return EXIT_ERROR
    resp = client.post(project_path(project["id"], "/clear"))
    if out.as_json:
        out.json(resp)
    else:
        cleared = resp.get("cleared") or {}
        out.text(
            f"Project {project['name']} cleared: {cleared.get('lines')} lines, "
            f"{cleared.get('sessions')} sessions deleted"
        )
    return EXIT_OK


# ---------------------------------------------------------------------- lines, tail


def _add_lines(sub: SubParsers) -> None:
    p = _add(sub, "lines", "lines from the history", cmd_lines, project_flag=True)
    p.add_argument("--last", type=_positive_int, help="at most N newest matches (default 100)")
    p.add_argument("--after", type=int, metavar="ID", help="only lines with id > ID")
    p.add_argument("--before", type=int, metavar="ID", help="only lines with id < ID")
    p.add_argument("--since", metavar="T", help="only lines from time T on (ISO 8601)")
    p.add_argument("--until", metavar="T", help="only lines before time T (ISO 8601)")
    p.add_argument("--session", type=_session_ref, metavar="S", help="session number or current")
    p.add_argument("--level", choices=LEVELS, help="minimum level (raw: only raw lines)")
    p.add_argument("--source", choices=SOURCES, action="append", help="source, can be given multiple times")
    p.add_argument("--grep", metavar="RE", help="regex on the text")


def cmd_lines(args: argparse.Namespace) -> int:
    out = _output(args)
    query = {
        **_pq(_require_project(args)),
        "last": args.last,
        "after": args.after,
        "before": args.before,
        "since": args.since,
        "until": args.until,
        "session": args.session,
        "level": args.level,
        "source": args.source,
        "grep": args.grep,
    }
    data = Client().get("/api/lines", query)
    for line in data["lines"]:
        out.line(line)
    if data.get("truncated") and not out.as_json:
        _err("output truncated — older matches are missing (increase --last)")
    return EXIT_OK


def _add_tail(sub: SubParsers) -> None:
    p = _add(sub, "tail", "newest lines, live with -f", cmd_tail, project_flag=True)
    p.add_argument("-f", "--follow", action="store_true", help="then keep reading live (Ctrl+C stops)")
    p.add_argument(
        "-n",
        "--last",
        type=_positive_int,
        default=DEFAULT_TAIL,
        help=f"number of lines (default {DEFAULT_TAIL})",
    )
    p.add_argument("--level", choices=LEVELS, help="minimum level (raw: only raw lines)")
    p.add_argument("--grep", metavar="RE", help="regex on the text")


def cmd_tail(args: argparse.Namespace) -> int:
    out = _output(args)
    pq = _pq(_require_project(args))
    client = Client()
    data = client.get("/api/lines", {**pq, "last": args.last, "level": args.level, "grep": args.grep})
    for line in data["lines"]:
        out.line(line)
    if not args.follow:
        return EXIT_OK
    url = client.stream_url({**pq, "after": data["last_id"], "level": args.level, "grep": args.grep})
    try:
        return _follow(url, out)
    except KeyboardInterrupt:
        return EXIT_OK


def _moved_text(msg: dict[str, Any]) -> str:
    """Hinweis zu ``lines_moved``: „N lines moved to project X“."""
    to = msg.get("to") or {}
    name = to.get("name") if isinstance(to, dict) else None
    return f"{msg.get('count')} lines moved to project {name or '?'}"


def _follow(url: str, out: Output) -> int:
    from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI
    from websockets.sync.client import connect

    try:
        ws = connect(url, proxy=None, open_timeout=CONNECT_TIMEOUT_S, close_timeout=1)
    except (OSError, TimeoutError, InvalidHandshake, InvalidURI) as exc:
        raise Unreachable(f"live stream {url} not reachable ({exc})") from exc
    with ws:
        while True:
            try:
                # kurzer recv-Timeout, damit Strg+C auch unter Windows sofort greift
                frame = ws.recv(timeout=0.5)
            except TimeoutError:
                continue
            except ConnectionClosed as exc:
                raise Unreachable(f"connection to the daemon lost ({exc})") from exc
            msg = json.loads(frame)
            # status und unbekannte Typen werden ignoriert
            kind = msg.get("type")
            if kind == "line":
                out.line(msg["line"])
            elif kind == "error":
                err = msg.get("error") or {}
                raise ApiError(400, str(err.get("code")), str(err.get("message")))
            elif kind == "shutdown":
                raise Unreachable("daemon was shut down")
            elif kind == "cleared":
                _err("the project's history was cleared")
            elif kind == "lines_moved":  # nur im Projekt Unknown; gezeigte Zeilen bleiben stehen
                _err(_moved_text(msg))
            elif kind == "project_deleted":
                raise ApiError(404, "not_found", "project was deleted")


# ---------------------------------------------------------------------- wait


def _add_wait(sub: SubParsers) -> None:
    p = _add(
        sub,
        "wait",
        "wait for output (exit 0 match, 1 timeout, 2 failure)",
        cmd_wait,
        project_flag=True,
    )
    p.add_argument("pattern", metavar="PATTERN", help="regex on the text")
    p.add_argument(
        "--timeout",
        type=_seconds,
        default=DEFAULT_WAIT_TIMEOUT_S,
        metavar="S",
        help=f"seconds, 0.1–600 (default {DEFAULT_WAIT_TIMEOUT_S:.0f})",
    )
    p.add_argument("--fail", metavar="RE", help="regex whose match counts as failure")
    p.add_argument("--fail-on-error", action="store_true", help="any error line is a failure")
    p.add_argument(
        "--after", type=int, metavar="ID", help="start searching after this id (otherwise from now)"
    )


def cmd_wait(args: argparse.Namespace) -> int:
    out = _output(args)
    query = {
        **_pq(_require_project(args)),
        "pattern": args.pattern,
        "timeout": args.timeout,
        "fail": args.fail,
        "fail_on_error": True if args.fail_on_error else None,
        "after": args.after,
    }
    resp = Client().get("/api/wait", query, timeout=args.timeout + WAIT_HTTP_MARGIN_S)
    result = resp.get("result")
    if out.as_json:
        out.json(resp)
    elif resp.get("line") is not None:
        out.line(resp["line"])
    if result == "match":
        return EXIT_OK
    if result == "fail":
        if not out.as_json:
            _err("failure")
        return EXIT_WAIT_FAIL
    if result == "timeout":
        if not out.as_json:
            _err(f"timeout after {resp.get('waited_s')} s")
        return EXIT_WAIT_TIMEOUT
    _err(f"unexpected result from the daemon: {result!r}")
    return EXIT_ERROR


# ---------------------------------------------------------------------- sessions


def _add_sessions(sub: SubParsers) -> None:
    p = _add(sub, "sessions", "list sessions (newest first)", cmd_sessions, project_flag=True)
    p.add_argument("--last", type=_positive_int, help="at most N sessions (default 20)")


def cmd_sessions(args: argparse.Namespace) -> int:
    out = _output(args)
    query = {**_pq(_require_project(args)), "last": args.last}
    for s in Client().get("/api/sessions", query)["sessions"]:
        if out.as_json:
            out.json(s)
        else:
            out.text(format_session(s))
    return EXIT_OK


def _add_session(sub: SubParsers) -> None:
    p = _add(sub, "session", "show one session", cmd_session, project_flag=True)
    p.add_argument("nr", type=_session_ref, metavar="NR|current", help="session number or current")


def cmd_session(args: argparse.Namespace) -> int:
    out = _output(args)
    s = Client().get(f"/api/sessions/{args.nr}", _pq(_require_project(args)))
    if out.as_json:
        out.json(s)
    else:
        out.text(format_session(s))
    return EXIT_OK


# ---------------------------------------------------------------------- send, mark


def _add_send(sub: SubParsers) -> None:
    p = _add(sub, "send", "send text to the board", cmd_send, project_flag=True)
    p.add_argument("text", metavar="TEXT")
    p.add_argument("--no-eol", action="store_true", help="no line ending (default: \\r\\n)")
    p.add_argument(
        "--obfuscate", action="store_true", help="log '***' instead of the text (for secrets)"
    )


def cmd_send(args: argparse.Namespace) -> int:
    out = _output(args)
    pq = _pq(_require_project(args))
    body: dict[str, Any] = {"text": args.text}
    if args.no_eol:
        body["eol"] = ""
    if args.obfuscate:
        body["obfuscate"] = True
    resp = Client().post("/api/send", body, pq)
    if out.as_json:
        out.json(resp)
    else:
        out.line(resp["line"])
    return EXIT_OK


def _add_mark(sub: SubParsers) -> None:
    p = _add(sub, "mark", "write a marker into the history", cmd_mark, project_flag=True)
    p.add_argument("text", metavar="TEXT")


def cmd_mark(args: argparse.Namespace) -> int:
    out = _output(args)
    resp = Client().post("/api/mark", {"text": args.text}, _pq(_require_project(args)))
    if out.as_json:
        out.json(resp)
    else:
        out.line(resp["line"])
    return EXIT_OK


# ---------------------------------------------------------------------- release, acquire, reset


PORT_ALTERNATIVE = " (or --port COMn)"


def _release_request(
    timeout_s: float, port: str | None, project: str | None, force_flash: bool = False
) -> tuple[dict, dict | None]:
    """Body und Query für ``POST /api/port/release``: per Projekt (Query) und/oder per Port (Body).

    Mit Projekt greift der Flash-Schutz des Daemons; ``force_flash`` geht nur mit Projekt mit.
    """
    body: dict[str, Any] = {"timeout_s": timeout_s}
    if port:
        body["port"] = port
    if force_flash and project:
        body["force_flash"] = True
    return body, (_pq(project) if project else None)


def _release_project(args: argparse.Namespace) -> str | None:
    """Projekt für ``release``/``flash``: Pflicht ohne ``--port``; mit ``--port`` das Projekt
    der Projektauswahl, wenn sie eins liefert (dann greift der Flash-Schutz), sonst ``None``."""
    if args.port:
        return _given_project(args)
    return _require_project(args, PORT_ALTERNATIVE)


def _device_owned_text(exc: ApiError) -> str:
    """Meldung zu 409 ``device_owned``: alle Projekte des Boards (sonst ``held_by``) und MAC."""
    refs = exc.details.get("projects")
    if not isinstance(refs, list) or not refs:
        held = exc.details.get("held_by")
        refs = [held] if isinstance(held, dict) else []
    names = [_ref_name(r) for r in refs] or ["?"]
    noun = "project" if len(names) == 1 else "projects"
    mac = exc.details.get("mac")
    what = f"board {mac}" if mac else "the board on this port"
    return f"{what} is registered for {noun} {', '.join(names)} (device_owned)"


def _post_release(
    client: Client,
    timeout_s: float,
    port: str | None,
    project: str | None,
    force_flash: bool,
    note: Callable[[str], None],
) -> dict[str, Any]:
    """``POST /api/port/release`` (Lese-Timeout ≥ 30 s, der Daemon identifiziert ggf. zuerst).

    Kennt der Daemon das Projekt nicht (404 ``not_found``) und ist der Port bekannt, folgt
    genau ein zweiter Versuch nur mit dem Port — ohne Flash-Schutz, mit Hinweis über ``note``.
    """
    body, query = _release_request(timeout_s, port, project, force_flash)
    try:
        return client.post("/api/port/release", body, query, timeout=RELEASE_READ_TIMEOUT_S)
    except ApiError as exc:
        if not (project and port and exc.status == 404 and exc.code == "not_found"):
            raise
    note(
        f"project {project} is unknown to the daemon — releasing by port without flash protection"
        " (run dbgmon init)"
    )
    body, query = _release_request(timeout_s, port, None)
    return client.post("/api/port/release", body, query, timeout=RELEASE_READ_TIMEOUT_S)


def _forced_text(resp: dict[str, Any]) -> str:
    st = resp.get("status") or {}
    return _forced_line(resp.get("mac") or "?", st.get("name"))


def _forced_line(mac: str | None, project_name: Any) -> str:
    """Hinweis auf eine per ``--force-flash`` zusätzlich eingetragene Zuordnung (release, flash,
    esp-flash); ohne bekannte MAC (``FlashJob`` trägt keine) nur ``board``."""
    board = f"board {mac}" if mac else "board"
    return f"{board} also registered for project {project_name} (--force-flash)"


def _add_release(sub: SubParsers) -> None:
    p = _add(sub, "release", "release a project's port (lease)", cmd_release, project_flag=True)
    p.add_argument("--timeout", type=_lease, default=DEFAULT_LEASE_S, metavar="S", help=LEASE_HELP)
    p.add_argument(
        "--port",
        metavar="COMn",
        help="port to release; a project from -p, DBGMON_PROJECT or .dbgmon.json is sent along"
        " (flash protection), without one only the port",
    )
    p.add_argument("--force-flash", action="store_true", help=FORCE_FLASH_HELP)


def cmd_release(args: argparse.Namespace) -> int:
    out = _output(args)
    # --port genügt; liefert die Projektauswahl ein Projekt, geht es mit (Flash-Schutz)
    project = _release_project(args)
    try:
        resp = _post_release(Client(), args.timeout, args.port, project, args.force_flash, _err)
    except ApiError as exc:
        if exc.code != "device_owned":
            raise
        _err(f"error: {_device_owned_text(exc)} — port not released. {FORCE_FLASH_HINT}")
        return EXIT_DEVICE_OWNED
    if out.as_json:
        out.json(resp)
    elif resp.get("released"):
        st = resp.get("status") or {}
        port = resp.get("port") or st.get("port")
        out.text(f"Port {port} of project {st.get('name')} released (lease {args.timeout:g} s)")
        if resp.get("forced"):
            out.text(_forced_text(resp))
    else:
        out.text(f"not released: there is no connection on port {args.port}")
    return EXIT_OK


def _add_acquire(sub: SubParsers) -> None:
    _add(sub, "acquire", "reacquire the project's port", cmd_acquire, project_flag=True)


def cmd_acquire(args: argparse.Namespace) -> int:
    resp = Client().post("/api/port/acquire", query=_pq(_require_project(args)))
    _print_status(_output(args), resp)
    return EXIT_OK


def _add_reset(sub: SubParsers) -> None:
    _add(sub, "reset", "reset the project's board (RTS pulse)", cmd_reset, project_flag=True)


def cmd_reset(args: argparse.Namespace) -> int:
    _print_status(_output(args), Client().post("/api/reset", query=_pq(_require_project(args))))
    return EXIT_OK


# ---------------------------------------------------------------------- devices, device, identify, assign


def _add_devices(sub: SubParsers) -> None:
    p = _add(
        sub,
        "devices",
        "list devices (boards by MAC) of the project, or all",
        cmd_devices,
        project_flag=True,
    )
    p.add_argument("--all", action="store_true", help="devices of all projects")


def cmd_devices(args: argparse.Namespace) -> int:
    out = _output(args)
    # ohne --all die Geräte des Projekts aus der Projektauswahl; ohne Projekt alle
    project = None if args.all else _given_project(args)
    resp = Client().get("/api/devices", {"project": project})
    if out.as_json:
        out.json(resp)
        return EXIT_OK
    devices = resp.get("devices") or []
    if not devices:
        out.text("no devices")
        return EXIT_OK
    for row in format_devices(devices):
        out.text(row)
    return EXIT_OK


def _add_device(sub: SubParsers) -> None:
    p = sub.add_parser(
        "device", help="register, change or release a device", description="devices (boards by MAC)"
    )
    dsub = p.add_subparsers(dest="device_command", metavar="ACTION", required=True)
    put = _add(
        dsub,
        "set",
        "register the device with the project, or change its label",
        cmd_device_set,
        project_flag=True,
    )
    put.add_argument("mac", metavar="MAC", help="MAC address, e.g. 24:0a:c4:12:34:56")
    put.add_argument("--label", metavar="L", help="free text, 0–40 characters (omitted: unchanged)")
    put.add_argument("--force", action="store_true", help=FORCE_HELP)
    rm = _add(
        dsub,
        "rm",
        "remove the device from the project given with -p, or release it completely (without -p)",
        cmd_device_rm,
        project_flag=True,
    )
    rm.add_argument("mac", metavar="MAC", help="MAC address, e.g. 24:0a:c4:12:34:56")


def _owned_exit(exc: ApiError, what: str) -> int:
    """409 ``device_owned`` bei ``assign``/``device set``: Meldung mit Hinweis, Exit 5."""
    if exc.code != "device_owned":
        raise exc
    _err(f"error: {_device_owned_text(exc)} — {what}. {FORCE_HINT}")
    return EXIT_DEVICE_OWNED


def _registered_for(client: Client, mac: str, project: str) -> bool:
    """Ist das Gerät schon für das Projekt eingetragen? (für den Text von ``device set``)"""
    try:
        wanted = normalize_mac(mac)
    except ValueError:
        return False  # ungültige MAC: der PUT meldet den Fehler
    devices = client.get("/api/devices", {"project": project}).get("devices") or []
    return any(d.get("mac") == wanted for d in devices)


def cmd_device_set(args: argparse.Namespace) -> int:
    out = _output(args)
    project = _require_project(args)
    body: dict[str, Any] = {"project": project}
    if args.label is not None:
        body["label"] = args.label
    if args.force:
        body["force"] = True
    client = Client()
    known = _registered_for(client, args.mac, project)
    try:
        _status, device = client.put(device_path(args.mac), body, timeout=CONNECTION_READ_TIMEOUT_S)
    except ApiError as exc:
        return _owned_exit(exc, "device not changed")
    if out.as_json:
        out.json(device)
        return EXIT_OK
    if known:
        out.text(f"Device {device.get('mac')} updated")
    else:
        key = project.casefold()
        name = next(
            (
                str(p.get("name"))
                for p in device.get("projects") or []
                if key in (str(p.get("id")).casefold(), str(p.get("name")).casefold())
            ),
            project,
        )
        out.text(f"Device {device.get('mac')} added to project {name}")
    for row in format_devices([device]):
        out.text(row)
    return EXIT_OK


def cmd_device_rm(args: argparse.Namespace) -> int:
    out = _output(args)
    # daemonweit: braucht kein Projekt; nur ein ausdrückliches -p trägt aus einem Projekt aus
    # (nie DBGMON_PROJECT oder die Projekt-Datei)
    given = getattr(args, "project", None)
    project = given.strip() if isinstance(given, str) and given.strip() else None
    resp = Client().delete(
        device_path(args.mac), {"project": project}, timeout=CONNECTION_READ_TIMEOUT_S
    )
    if out.as_json:
        out.json(resp)
    elif project is not None:
        out.text(f"Device {normalize_mac(args.mac)} removed from project {project}")
    else:
        out.text(f"Device {normalize_mac(args.mac)} released")  # der Daemon hat die MAC geprüft
    return EXIT_OK


def _connection_port(client: Client, args: argparse.Namespace, project: str | None) -> str:
    """Port für ``identify``/``assign``: ``--port``, sonst der wirksame Port des Projekts."""
    if args.port:
        return str(args.port)
    assert project is not None
    port = client.get(project_path(project)).get("port")
    if not port:
        raise UsageError(
            f"project {project} has no fixed port and no board connected — specify --port COMn"
        )
    return str(port)


def _add_identify(sub: SubParsers) -> None:
    p = _add(
        sub,
        "identify",
        "read the MAC of the board on the port (esptool; the board restarts)",
        cmd_identify,
        project_flag=True,
    )
    p.add_argument("--port", metavar="COMn", help="port (default: the project's port)")


def cmd_identify(args: argparse.Namespace) -> int:
    out = _output(args)
    # mit --port kein Projekt nötig; ohne --port der eingetragene Port des Projekts
    project = None if args.port else _require_project(args, PORT_ALTERNATIVE)
    client = Client()
    port = _connection_port(client, args, project)
    resp = client.post("/api/connections/identify", {"port": port}, timeout=CONNECTION_READ_TIMEOUT_S)
    identified = resp.get("identified") is True
    if out.as_json:
        out.json(resp)
    elif identified:
        conn = resp.get("connection") or {}
        chip = f" ({conn['chip']})" if conn.get("chip") else ""
        owner = conn.get("project") if conn.get("assigned_by") in ("device", "firmware", "flash") else None
        who = f"project {_ref_name(owner)}" if owner else "unknown board"
        out.text(f"Board {conn.get('mac')}{chip} on {conn.get('port')}: {who}")
    else:
        out.text(f"no ESP32 ID: {resp.get('message')}")
    return EXIT_OK if identified else EXIT_NOT_IDENTIFIED


def _add_assign(sub: SubParsers) -> None:
    p = _add(
        sub,
        "assign",
        "assign the connection of the port to the project (its lines go there)",
        cmd_assign,
        project_flag=True,
    )
    p.add_argument("--port", metavar="COMn", help="port (default: the project's port)")
    p.add_argument("--force", action="store_true", help=FORCE_HELP)


def cmd_assign(args: argparse.Namespace) -> int:
    out = _output(args)
    project = _require_project(args)
    client = Client()
    body: dict[str, Any] = {"port": _connection_port(client, args, project), "project": project}
    if args.force:
        body["force"] = True
    try:
        conn = client.post("/api/connections/assign", body, timeout=CONNECTION_READ_TIMEOUT_S)
    except ApiError as exc:
        return _owned_exit(exc, "not assigned")
    if out.as_json:
        out.json(conn)
        return EXIT_OK
    board = f", board {conn['mac']}" if conn.get("mac") else ""
    out.text(
        f"Port {conn.get('port')} assigned to project {_ref_name(conn.get('project'))}"
        f" ({conn.get('assigned_by')}{board})"
    )
    return EXIT_OK


# ---------------------------------------------------------------------- shutdown


def _add_shutdown(sub: SubParsers) -> None:
    _add(sub, "shutdown", "shut down the daemon (releases the COM ports)", cmd_shutdown)


def cmd_shutdown(args: argparse.Namespace) -> int:
    out = _output(args)
    resp = Client().post("/api/shutdown", {"reason": "CLI"})
    if out.as_json:
        out.json(resp)
    else:
        out.text("Daemon is shutting down")
    return EXIT_OK


# ---------------------------------------------------------------------- flash


def _add_flash(sub: SubParsers) -> None:
    p = _add(
        sub,
        "flash",
        "run COMMAND while the daemon releases the port (flash hook)",
        cmd_flash,
        json_flag=False,
        project_flag=True,
    )
    p.add_argument("--timeout", type=_lease, default=DEFAULT_LEASE_S, metavar="S", help=LEASE_HELP)
    p.add_argument(
        "--port",
        metavar="COMn",
        help="flash port (default: the project's port); a project from -p, DBGMON_PROJECT or"
        " .dbgmon.json is sent along (flash protection), without one only the port",
    )
    p.add_argument("--force-flash", action="store_true", help=FORCE_FLASH_HELP)
    p.add_argument("command", nargs=argparse.REMAINDER, metavar="-- COMMAND …", help="command to run")


def _hint(message: str) -> None:
    print(f"dbgmon flash: {message}", file=sys.stderr, flush=True)


def cmd_flash(args: argparse.Namespace) -> int:
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        _err("flash: COMMAND missing (dbgmon flash [--timeout S] [--port COMn | -p PROJECT] -- COMMAND …)")
        return EXIT_ERROR
    # Flash-Port: --port, sonst der Port des Projekts; das Projekt der Projektauswahl geht
    # in beiden Fällen mit, wenn es eins gibt (Flash-Schutz)
    project = _release_project(args)

    url = daemon_url()
    client: Client | None = None
    released: tuple[str, str] | None = None  # (id des Projekts, Port) aus der release-Antwort
    if is_off(url):
        _hint("DBGMON_URL=off — without monitor")
    else:
        client = Client(url, connect_timeout=FLASH_CONNECT_TIMEOUT_S)
        try:
            released = _flash_release(client, args.timeout, args.port, project, args, args.force_flash)
        except ApiError as exc:  # nur device_owned: COMMAND läuft nicht
            _err(f"error: {_device_owned_text(exc)} — not flashing. {FORCE_FLASH_HINT}")
            return EXIT_DEVICE_OWNED

    rc: int | None = None
    try:
        if client is not None and released is not None:
            _try_mark(client, released[0], "flash start")
        rc = _run(command)
    finally:
        if client is not None and released is not None:
            try:
                _try_mark(client, released[0], f"flash end rc={'?' if rc is None else rc}")
            finally:
                _flash_acquire(client, released[1])
    return EXIT_ERROR if rc is None else rc


def _flash_acquire(client: Client, port: str) -> None:
    """Flash-Hook Schritt 4: den Port aus der release-Antwort zurückholen (per Port, nicht per
    Projekt — der geflashte Port muss nicht der eingetragene Port des Projekts sein)."""
    try:
        client.post("/api/port/acquire", {"port": port}, timeout=FLASH_READ_TIMEOUT_S)
    except ClientError as exc:
        _hint(f"reacquiring the port failed ({exc}); the lease will expire")


def _flash_release(
    client: Client,
    timeout_s: float,
    port: str | None,
    project: str | None,
    args: argparse.Namespace | None = None,
    force_flash: bool = False,
) -> tuple[str, str] | None:
    """Flash-Hook Schritt 2: Port freigeben; liefert ``(id des Projekts, Port)`` aus der
    release-Antwort (Marker ins Projekt, ``acquire`` per Port).

    Mit bekanntem Projekt gehen Projekt und Port mit (Flash-Schutz); kennt der Daemon das
    Projekt nicht, folgt ein Versuch nur mit dem Port (``_post_release``). 409
    ``device_owned`` wird als ``ApiError`` weitergereicht (nicht flashen); jeder andere
    Fehler heißt „kein Monitor“ (Hinweis, ``None``) — geflasht wird trotzdem.
    """
    port_given = port is not None
    try:
        if port is None:
            assert project is not None
            port = client.get(project_path(project), timeout=FLASH_READ_TIMEOUT_S).get("port")
            if not port:
                _hint(f"project {project} has no port — continuing without monitor")
                return None
        resp = _post_release(client, timeout_s, port, project, force_flash, _hint)
    except ApiError as exc:
        if exc.code == "device_owned":
            raise
        hint = _file_hint(args, exc) if args is not None else ""
        _hint(f"no monitor ({exc}){hint} — continuing without")
        return None
    except ClientError as exc:
        _hint(f"no monitor ({exc}) — continuing without")
        return None
    if resp.get("released") is not True or not resp.get("project"):
        if port_given:
            _hint(f"port not released (no project has {port} configured)")
        else:
            _hint(f"port not released (project {project} no longer has {port} configured)")
        return None
    if resp.get("forced"):
        _hint(_forced_text(resp))
    return str(resp["project"]), str(resp.get("port") or port)


def _try_mark(client: Client, project: str, text: str) -> None:
    try:
        client.post("/api/mark", {"text": text}, _pq(project), timeout=FLASH_READ_TIMEOUT_S)
    except ClientError as exc:
        _hint(f"marker {text!r} not written ({exc})")


def _run(command: list[str]) -> int:
    """Startet BEFEHL ohne Shell und liefert dessen Exit-Code (127/126, wenn er nicht startet)."""
    exe = shutil.which(command[0])  # findet unter Windows auch .cmd/.bat über PATHEXT
    if exe is not None:
        command = [exe, *command[1:]]
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        proc = subprocess.Popen(command)
    except FileNotFoundError:
        _hint(f"command not found: {command[0]}")
        return 127
    except OSError as exc:
        _hint(f"command cannot be started: {command[0]} ({exc})")
        return 126
    while True:
        try:
            return _exit_code(proc.wait(timeout=0.2))
        except subprocess.TimeoutExpired:
            continue
        except KeyboardInterrupt:
            # Strg+C erreicht auch BEFEHL; ihm Zeit geben, sich selbst zu beenden
            _hint("interrupted — waiting for COMMAND")
            try:
                return _exit_code(proc.wait(timeout=FLASH_GRACE_S))
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                proc.kill()
                return _exit_code(proc.wait())


def _exit_code(rc: int) -> int:
    return 128 - rc if rc < 0 else rc  # POSIX: durch Signal beendet


# ---------------------------------------------------------------------- esp-flash

# Daemon-Flash (spec_rest_flash, spec_cli_geraete „esp-flash“): Start per POST /api/flash
# mit dem Lese-Timeout von release (der Flash-Schutz identifiziert ggf. zuerst), danach den
# Job etwa zweimal je Sekunde abfragen. Bricht die Verbindung beim Mitlesen ab, versucht die
# CLI es noch ESP_FLASH_LOST_S lang, dann Exit 3 (Stand des Flashs unbekannt).
ESP_FLASH_POLL_S = 0.5
ESP_FLASH_POLL_TIMEOUT_S = 10.0
ESP_FLASH_LOST_S = 3.0
ESP_FLASH_STEP = 10  # ohne Terminal eine Fortschrittszeile je 10 %
ESP_FLASH_BAR_WIDTH = 30
ESP_FLASH_FALLBACK = (
    "esp-flash only works through the daemon — use your own tool with `dbgmon flash -- COMMAND`"
    " or run esptool directly"
)
ESP_FORCE_FLASH_HELP = (
    "flash even if the board is registered only for other projects: also register it for this"
    " project (it stays in its other projects) — only after asking the user, never by default"
)


def _choices_help(text: str, values: Sequence[Any], default: Any) -> str:
    return f"{text}: {', '.join(str(v) for v in values)} (default {default})"


def _add_esp_flash(sub: SubParsers) -> None:
    p = _add(
        sub,
        "esp-flash",
        "let the daemon flash an ESP board (esptool) and show the progress",
        cmd_esp_flash,
        project_flag=True,
    )
    p.add_argument(
        "--port",
        metavar="COMn",
        help="flash port (default: the project's port); a project from -p, DBGMON_PROJECT or"
        " .dbgmon.json is sent along (flash protection), without one only the port",
    )
    p.add_argument(
        "--chip",
        metavar="C",
        help="chip of the installed esptool, e.g. esp32, esp32s3, esp32c3"
        f" (default {flash_mod.DEFAULT_CHIP})",
    )
    p.add_argument(
        "--baud",
        type=int,
        choices=flash_mod.BAUD_RATES,
        metavar="N",
        help=_choices_help("baud rate", flash_mod.BAUD_RATES, flash_mod.DEFAULT_BAUD),
    )
    p.add_argument(
        "--flash-mode",
        choices=flash_mod.FLASH_MODES,
        metavar="M",
        help=_choices_help("flash mode", flash_mod.FLASH_MODES, "keep"),
    )
    p.add_argument(
        "--flash-freq",
        choices=flash_mod.FLASH_FREQS,
        metavar="F",
        help=_choices_help("flash frequency", flash_mod.FLASH_FREQS, "keep"),
    )
    p.add_argument(
        "--flash-size",
        choices=flash_mod.FLASH_SIZES,
        metavar="S",
        help=_choices_help("flash size", flash_mod.FLASH_SIZES, "keep"),
    )
    p.add_argument("--erase-all", action="store_true", help="erase the whole flash before writing")
    p.add_argument("--force-flash", action="store_true", help=ESP_FORCE_FLASH_HELP)
    p.add_argument(
        "images",
        nargs="+",
        metavar="OFFSET FILE",
        help=f"offset (decimal or 0x…) and .bin file, 1–{flash_mod.MAX_IMAGES} pairs",
    )


def _esp_flash_images(values: Sequence[str]) -> list[dict[str, str]]:
    """``OFFSET FILE``-Paare als ``images``; ``FILE`` absolut, ``OFFSET`` prüft der Daemon."""
    if len(values) % 2:
        raise UsageError(f"esp-flash: OFFSET FILE come in pairs — {values[-1]!r} has no partner")
    pairs = len(values) // 2
    if not 1 <= pairs <= flash_mod.MAX_IMAGES:
        raise UsageError(f"esp-flash: 1 to {flash_mod.MAX_IMAGES} OFFSET FILE pairs allowed, got {pairs}")
    return [
        {"offset": offset, "file": os.path.abspath(file)}
        for offset, file in zip(values[::2], values[1::2], strict=True)
    ]


def _esp_flash_body(
    args: argparse.Namespace, images: list[dict[str, str]], project: str | None
) -> dict[str, Any]:
    """Body von ``POST /api/flash``; nicht angegebene Optionen fehlen (Standard des Daemons)."""
    body: dict[str, Any] = {"images": images}
    for key in ("port", "chip", "baud", "flash_mode", "flash_freq", "flash_size"):
        value = getattr(args, key)
        if value is not None:
            body[key] = value
    if args.erase_all:
        body["erase_all"] = True
    if args.force_flash and project:  # nur mit Projekt wirksam
        body["force_flash"] = True
    return body


class FlashProgress:
    """Fortschritt eines ``FlashJob`` auf stderr: am Terminal eine überschriebene Zeile mit
    Balken, sonst eine Zeile je 10 % (und je Phasenwechsel) eines laufenden Jobs."""

    def __init__(self, stream: TextIO, tty: bool | None = None):
        self.stream = stream
        self.tty = _isatty(stream) if tty is None else tty
        self._width = 0  # Länge der zuletzt geschriebenen Terminalzeile
        self._step = -1
        self._phase: str | None = None

    def update(self, job: dict[str, Any]) -> None:
        if self.tty:
            self._overwrite(self._bar_text(job))
            return
        if job.get("state") != flash_mod.JOB_RUNNING:
            return  # das Ergebnis schreibt der Befehl
        step = _percent(job) // ESP_FLASH_STEP
        phase = job.get("phase")
        if step > self._step or phase != self._phase:
            self._step, self._phase = max(step, self._step), phase
            print(self._plain_text(job), file=self.stream, flush=True)

    def close(self) -> None:
        """Am Terminal die Fortschrittszeile abschließen (sie bleibt stehen)."""
        if self.tty and self._width:
            self.stream.write("\n")
            self.stream.flush()
            self._width = 0

    def _overwrite(self, text: str) -> None:
        pad = " " * max(0, self._width - len(text))
        self.stream.write(f"\r{text}{pad}")
        self.stream.flush()
        self._width = len(text) + len(pad)  # so viel steht jetzt in der Zeile

    @staticmethod
    def _files(job: dict[str, Any]) -> str:
        return f"file {job.get('file_index', 0)}/{job.get('file_count', '?')}"

    def _bar_text(self, job: dict[str, Any]) -> str:
        pct = _percent(job)
        filled = pct * ESP_FLASH_BAR_WIDTH // 100
        bar = "#" * filled + "." * (ESP_FLASH_BAR_WIDTH - filled)
        return f"Flashing {job.get('port')} [{bar}] {pct:3d} %  {self._files(job)}  {job.get('phase')}"

    def _plain_text(self, job: dict[str, Any]) -> str:
        return f"Flashing {job.get('port')}: {_percent(job)} %, {self._files(job)}, {job.get('phase')}"


def _isatty(stream: TextIO) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def _percent(job: dict[str, Any]) -> int:
    try:
        return max(0, min(100, int(job.get("percent") or 0)))
    except (TypeError, ValueError):
        return 0


def _flash_seconds(job: dict[str, Any]) -> str:
    start, end = _parse_ts(job.get("started")), _parse_ts(job.get("ended"))
    if start is None or end is None:
        return "?"
    return f"{(end - start).total_seconds():.1f}"


def _poll_flash_job(client: Client, job_id: str) -> dict[str, Any]:
    """``GET /api/flash/{job}``; ist der Daemon kurz nicht erreichbar, erneut bis ``ESP_FLASH_LOST_S``."""
    deadline = time.monotonic() + ESP_FLASH_LOST_S
    while True:
        try:
            return client.get(flash_job_path(job_id), timeout=ESP_FLASH_POLL_TIMEOUT_S)
        except Unreachable:
            if time.monotonic() >= deadline:
                raise
            time.sleep(ESP_FLASH_POLL_S)


def _follow_flash(client: Client, job: dict[str, Any], progress: FlashProgress) -> dict[str, Any]:
    """Den Job etwa zweimal je Sekunde abfragen, bis er nicht mehr läuft; liefert den letzten Stand."""
    job_id = str(job["id"])
    progress.update(job)
    while job.get("state") == flash_mod.JOB_RUNNING:
        time.sleep(ESP_FLASH_POLL_S)
        job = _poll_flash_job(client, job_id)
        progress.update(job)
    return job


def cmd_esp_flash(args: argparse.Namespace) -> int:
    out = _output(args)
    images = _esp_flash_images(args.images)
    # Projektwahl wie flash: --port genügt; liefert die Projektauswahl ein Projekt, geht es mit
    project = _release_project(args)
    body = _esp_flash_body(args, images, project)
    client = Client()
    try:
        resp = client.post(
            "/api/flash", body, _pq(project) if project else None, timeout=RELEASE_READ_TIMEOUT_S
        )
    except Unreachable as exc:
        _err(f"{exc} — is `dbgmon serve` running? (address via {URL_ENV}); {ESP_FLASH_FALLBACK}")
        return EXIT_UNREACHABLE
    except ApiError as exc:
        if exc.code != "device_owned":
            raise  # main: Exit 4
        _err(f"error: {_device_owned_text(exc)} — not flashing. {FORCE_FLASH_HINT}")
        return EXIT_DEVICE_OWNED
    except KeyboardInterrupt:
        _err("interrupted — the flash may have started in the daemon anyway (check: dbgmon status)")
        return EXIT_INTERRUPTED

    job: dict[str, Any] = resp["job"]
    job_id = str(job.get("id"))
    if job.get("forced"):
        _err(_forced_line(None, (job.get("project") or {}).get("name")))
    unknown = f"the state of the flash (job {job_id}) is unknown"
    progress = FlashProgress(sys.stderr)
    try:
        job = _follow_flash(client, job, progress)
    except KeyboardInterrupt:
        progress.close()
        _err(f"interrupted — stopped following; the flash keeps running in the daemon (job {job_id})")
        return EXIT_INTERRUPTED
    except Unreachable as exc:
        progress.close()
        _err(f"{exc} — lost the daemon while flashing; {unknown}")
        return EXIT_UNREACHABLE
    except ApiError as exc:
        progress.close()
        _err(f"error: {exc.message} ({exc.code}) — {unknown}")
        return EXIT_ERROR
    progress.close()

    done = job.get("state") == flash_mod.JOB_DONE
    if out.as_json:
        out.json(job)
    elif done:
        out.text(f"Flash finished in {_flash_seconds(job)} s")
    else:
        print(f"Flash failed: {job.get('error')} (exit code {job.get('rc')})", file=sys.stderr, flush=True)
    return EXIT_OK if done else EXIT_ERROR


# ---------------------------------------------------------------------- lib


EXIT_LIB_DIFFERS = 1


def _add_lib(sub: SubParsers) -> None:
    p = sub.add_parser(
        "lib", help="firmware lib NexLogMonitor (no daemon needed)", description="firmware lib NexLogMonitor"
    )
    lsub = p.add_subparsers(dest="lib_command", metavar="ACTION", required=True)
    chk = _add(lsub, "check", "compare the lib core under PATH with the reference (read-only)", cmd_lib_check)
    chk.add_argument(
        "path", metavar="PATH", help="root directory of the lib copy (contains Log.cpp and Log/)"
    )


def cmd_lib_check(args: argparse.Namespace) -> int:
    out = _output(args)
    try:
        result = libcore.check(Path(args.path))
    except libcore.LibCheckError as exc:
        _err(f"error: {exc}")
        return EXIT_ERROR
    if out.as_json:
        out.json(result.to_json())
    else:
        for file, status in result.files:
            out.text(f"{status.upper():<8} {file}")
        total = len(result.files)
        if result.identical:
            out.text(f"Core identical with the reference ({total} files).")
        else:
            n_diff = sum(s == libcore.DIFFERS for _, s in result.files)
            n_miss = sum(s == libcore.MISSING for _, s in result.files)
            out.text(f"Core differs from the reference: {n_diff} differ, {n_miss} missing ({total} files).")
            out.text(f"Copy the core files byte-exact from the reference: {result.reference}")
    return EXIT_OK if result.identical else EXIT_LIB_DIFFERS


# ---------------------------------------------------------------------- main


def _docs_epilog() -> str:
    """Hinweis auf die Doku für fremde Projekte (absoluter Pfad, wenn der Checkout sie hat)."""
    entry = REPO_ROOT.joinpath(*DOC_FILES["entry"])
    if entry.is_file():
        where = str(entry)
    else:
        where = "/".join(DOC_FILES["entry"]) + " in the debugMonitor repository"
    return f"Documentation for other projects using debugMonitor: {where}"


def build_parser() -> argparse.ArgumentParser:
    parser = CliParser(
        prog="dbgmon", description="debugMonitor — serial monitor for ESP32/Arduino", epilog=_docs_epilog()
    )
    parser.add_argument("--version", action="version", version=f"dbgmon {__version__}")
    parser.add_argument("--json", action="store_true", help=JSON_HELP)
    parser.add_argument("-p", "--project", metavar="NAME|UUID", help=PROJECT_HELP)
    sub = parser.add_subparsers(dest="command_name", metavar="COMMAND", required=True)
    for add in (
        _add_serve,
        _add_status,
        _add_handshake,
        _add_ports,
        _add_projects,
        _add_project,
        _add_init,
        _add_devices,
        _add_device,
        _add_identify,
        _add_assign,
        _add_clear,
        _add_lines,
        _add_tail,
        _add_wait,
        _add_sessions,
        _add_session,
        _add_send,
        _add_mark,
        _add_release,
        _add_acquire,
        _add_reset,
        _add_shutdown,
        _add_flash,
        _add_esp_flash,
        _add_lib,
    ):
        add(sub)
    return parser


def _setup_streams() -> None:
    # Zeichen, die die Konsolen-Codepage nicht kennt, sollen die Ausgabe nicht abbrechen
    for stream in (sys.stdout, sys.stderr):
        with suppress(AttributeError, ValueError):
            stream.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]


def main(argv: Sequence[str] | None = None) -> int:
    _setup_streams()
    args = build_parser().parse_args(argv)
    handler: Handler = args.handler
    try:
        return handler(args)
    except Unreachable as exc:
        _err(f"{exc} — is `dbgmon serve` running? (address via {URL_ENV})")
        return EXIT_UNREACHABLE
    except ApiError as exc:
        if exc.code == "device_owned":
            _err(f"error: {_device_owned_text(exc)}")
            return EXIT_DEVICE_OWNED
        _err(f"error: {exc.message} ({exc.code}){_file_hint(args, exc)}")
        return EXIT_ERROR
    except UsageError as exc:
        _err(f"error: {exc}")
        return EXIT_ERROR
    except KeyboardInterrupt:
        _err("aborted")
        return EXIT_ERROR
    except BrokenPipeError:
        _silence_stdout()
        return EXIT_OK


def _silence_stdout() -> None:
    """Nach abgebrochener Pipe (``dbgmon lines | head``) keine Folgefehler beim Beenden."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    except (OSError, ValueError, AttributeError):
        pass


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
