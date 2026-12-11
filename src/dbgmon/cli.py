"""Kommandozeile ``dbgmon`` (Vertrag: docs/spec/spec_cli.md).

Jeder Befehl außer ``serve`` ist ein dünner Client der REST-API (``client.py``).
Ein Befehl besteht aus einer ``_add_<name>``-Funktion für die Argumente und einem
Handler ``cmd_<name>``, der den Exit-Code liefert. Fehler des Clients werden in
``main`` auf die Exit-Codes abgebildet (3 = Daemon nicht erreichbar, 4 = sonstiger
Fehler); argparse-Fehler enden ebenfalls mit 4 (nicht mit argparse' 2, das bei
``wait`` „Fehlschlag“ bedeutet).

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

from . import __version__
from .client import (
    CONNECT_TIMEOUT_S,
    PROJECT_ENV,
    URL_ENV,
    ApiError,
    Client,
    ClientError,
    Unreachable,
    daemon_url,
    is_off,
    project_path,
)
from .parser import ALL_LEVELS as LEVELS
from .projectfile import (
    PROJECT_FILE,
    ProjectFile,
    ProjectFileError,
    canonical_uuid,
    find_project_file,
    read_project_file,
    write_project_file,
)
from .store import SOURCES

if TYPE_CHECKING:
    from .projects import ProjectManager

EXIT_OK = 0
EXIT_WAIT_TIMEOUT = 1
EXIT_WAIT_FAIL = 2
EXIT_UNREACHABLE = 3
EXIT_ERROR = 4

DEFAULT_BAUD = 115200
DEFAULT_HTTP_PORT = 3333
DEFAULT_TAIL = 20
DEFAULT_WAIT_TIMEOUT_S = 10.0
DEFAULT_LEASE_S = 120.0
LEASE_MIN_S, LEASE_MAX_S = 1.0, 3600.0
LEASE_HELP = "Lease in Sekunden, 1–3600 (Standard 120)"
JSON_HELP = "Ausgabe als JSON (eine Zeile je Datensatz)"
PROJECT_HELP = f"Projekt (Name oder UUID), Vorgabe aus {PROJECT_ENV}, sonst id aus {PROJECT_FILE}"
INIT_HINT = f"dbgmon init (legt {PROJECT_FILE} an und das Projekt im Daemon)"
YES_HELP = "ohne Rückfrage löschen"
YES_ANSWERS = ("j", "ja", "y", "yes")

# Flash-Hook (spec_rest): 0,5 s Verbindungs-Timeout; die Antwort auf release kommt
# erst nach dem Schließen des Ports, dafür reicht die Kommando-Frist des Daemons.
FLASH_CONNECT_TIMEOUT_S = 0.5
FLASH_READ_TIMEOUT_S = 15.0
WAIT_HTTP_MARGIN_S = 15.0
FLASH_GRACE_S = 5.0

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
        self.exit(EXIT_ERROR, f"{self.prog}: Fehler: {message}\n")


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
        ("Projekt", f"{st.get('name')} ({st.get('id')})"),
        ("Zustand", f"{st.get('state')} seit {_clock(st.get('state_since'))}"),
        ("Port", f"{st.get('port') or '(keiner)'} @ {st.get('baud')} Baud"),
        ("Sitzung", "(keine)" if st.get("session") is None else str(st["session"])),
        ("Letzte ID", str(st.get("last_id"))),
    ]
    if st.get("lease_remaining_s") is not None:
        rows.append(("Lease", f"noch {st['lease_remaining_s']:.0f} s"))
    if st.get("last_error"):
        rows.append(("Letzter Fehler", str(st["last_error"])))
    width = max(len(k) for k, _ in rows) + 1
    return [f"{k + ':':<{width}} {v}" for k, v in rows]


def _project_note(p: dict[str, Any]) -> str:
    if p.get("lease_remaining_s") is not None:
        return f"Lease noch {p['lease_remaining_s']:.0f} s"
    return str(p.get("last_error") or "")


def format_projects(projects: list[dict[str, Any]], with_id: bool = False) -> list[str]:
    """Projekte als Tabelle (Kopfzeile + eine Zeile je Projekt)."""
    header = ["PROJEKT", *(["ID"] if with_id else []), "ZUSTAND", "PORT", "BAUD", "SITZUNG", "HINWEIS"]
    rows = [header]
    for p in projects:
        session = "-" if p.get("session") is None else str(p["session"])
        rows.append(
            [
                str(p.get("name")),
                *([str(p.get("id"))] if with_id else []),
                str(p.get("state")),
                str(p.get("port") or "-"),
                str(p.get("baud")),
                session,
                _project_note(p),
            ]
        )
    widths = [max(len(r[i]) for r in rows) for i in range(len(header))]
    return ["  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip() for r in rows]


def format_session(s: dict[str, Any]) -> str:
    start = _datetime(s.get("start"))
    if s.get("end") is None:
        end = "laufend"
    else:
        same_day = (s.get("start") or "")[:10] == (s.get("end") or "")[:10]
        end = _clock(s["end"])[:8] if same_day else _datetime(s["end"])
    first, last = s.get("first_id"), s.get("last_id")
    ids = f"#{first}–#{last}" if first is not None else "keine Zeilen"
    counts = " ".join(f"{k}={v}" for k, v in (s.get("counts") or {}).items())
    return f"Sitzung {s.get('session')}  {start} – {end}  {s.get('reason')}  {s.get('port')}  {ids}  {counts}"


def _err(message: str) -> None:
    print(f"dbgmon: {message}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------- Argument-Typen


def _positive_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"keine Ganzzahl: {value!r}") from None
    if n <= 0:
        raise argparse.ArgumentTypeError(f"muss positiv sein: {value}")
    return n


def _seconds(value: str) -> float:
    try:
        s = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"keine Zahl: {value!r}") from None
    if not s > 0:
        raise argparse.ArgumentTypeError(f"muss positiv sein: {value}")
    return s


def _lease(value: str) -> float:
    s = _seconds(value)
    if not LEASE_MIN_S <= s <= LEASE_MAX_S:
        raise argparse.ArgumentTypeError(f"muss zwischen {LEASE_MIN_S:.0f} und {LEASE_MAX_S:.0f} liegen")
    return s


def _uuid_arg(value: str) -> str:
    pid = canonical_uuid(value)
    if pid is None:
        raise argparse.ArgumentTypeError(
            f"keine UUID in kanonischer Form (8-4-4-4-12 Hex-Ziffern): {value!r}"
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
        raise UsageError(f"Projekt-Datei {exc.path} ist ungültig: {exc.message}") from exc


def _file_hint(args: argparse.Namespace, exc: ClientError) -> str:
    """Hinweis auf ``dbgmon init``, wenn der Daemon die ``id`` aus der Projekt-Datei nicht kennt."""
    pf: ProjectFile | None = getattr(args, "project_file", None)
    if pf is None or not isinstance(exc, ApiError) or exc.code != "not_found" or pf.id not in exc.message:
        return ""
    return f" — Projekt aus {pf.path} ist dem Daemon unbekannt; anlegen mit {INIT_HINT}"


def _require_project(args: argparse.Namespace, alternative: str = "") -> str:
    """Projekt des Befehls; fehlt es, ``UsageError`` mit der Liste der Projekte."""
    project = _given_project(args)
    if project is None:
        raise UsageError(_missing_project_message(alternative))
    return project


def _missing_project_message(alternative: str) -> str:
    lines = [
        f"kein Projekt angegeben — -p/--project NAME|UUID oder Umgebungsvariable {PROJECT_ENV} setzen"
        + alternative
        + f", oder im Firmware-Projekt {INIT_HINT}"
    ]
    try:
        projects = Client().get("/api/projects")["projects"]
    except ClientError:
        return lines[0]  # Daemon nicht erreichbar: nur die Meldung
    if projects:
        lines.append("Vorhandene Projekte:")
        lines += [f"  {row}" for row in format_projects(projects, with_id=True)]
    else:
        lines.append("Es gibt noch keine Projekte (anlegen: dbgmon project add NAME).")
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
        _err("keine Bestätigung möglich (kein Terminal) — mit --yes ohne Rückfrage löschen")
        return False
    print(f"{question} [j/N] ", end="", file=sys.stderr, flush=True)
    answer = sys.stdin.readline().strip().casefold()
    if answer in YES_ANSWERS:
        return True
    _err("abgebrochen — nichts gelöscht")
    return False


# ---------------------------------------------------------------------- serve


def _add_serve(sub: SubParsers) -> None:
    p = _add(sub, "serve", "Daemon und Web-UI starten", cmd_serve, json_flag=False)
    p.add_argument(
        "--project",
        metavar="NAME",
        help="Projekt, für das --port/--baud gelten (wird angelegt, falls es fehlt)",
    )
    p.add_argument("--port", help="COM-Port, z. B. COM3 (sonst der gespeicherte des Projekts)")
    p.add_argument(
        "--baud", type=int, help=f"Baudrate (sonst die gespeicherte des Projekts, Standard {DEFAULT_BAUD})"
    )
    p.add_argument("--http-port", type=int, default=DEFAULT_HTTP_PORT, help="HTTP-Port auf 127.0.0.1")
    p.add_argument(
        "--db", type=Path, help="Pfad der History-Datenbank (sonst DBGMON_DB bzw. %%LOCALAPPDATA%%)"
    )


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn
    from uvicorn.main import STARTUP_FAILURE

    from .projects import ProjectError, ProjectManager
    from .server import create_app
    from .store import Store, default_db_path

    if args.baud is not None and args.baud <= 0:
        print("Fehler: --baud muss eine positive Ganzzahl sein", file=sys.stderr)
        return EXIT_ERROR

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    store = Store(args.db or default_db_path())
    try:
        manager = ProjectManager(store)
        try:
            _prepare_projects(manager, args.project, args.port, args.baud)
        except ProjectError as exc:
            print(f"Fehler: {exc.message}", file=sys.stderr)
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
            print(f"  Projekt {mon.name}: {mon.port or '(kein Port)'}", flush=True)
        with suppress(KeyboardInterrupt):  # Strg+C beendet den Daemon regulär
            server.run()
        if not server.started:  # z. B. HTTP-Port belegt (wie uvicorn.run)
            return STARTUP_FAILURE
    finally:
        store.close()
    return EXIT_OK


def _prepare_projects(
    manager: ProjectManager, project: str | None, port: str | None, baud: int | None
) -> None:
    """Projekte vor dem Start einrichten (spec_cli ``serve``).

    ``--project``: dieses Projekt (anlegen, falls es fehlt) bekommt ``--port``/``--baud``.
    Ohne ``--project``: gibt es kein Projekt, wird ``default`` angelegt; ``--port``/``--baud``
    gelten dann für das einzige Projekt — bei mehreren ist das ein Fehler mit der Liste.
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
        monitors = manager.monitors
        if not monitors:
            manager.create(DEFAULT_PROJECT, port, baud)
            return
        if port is None and baud is None:
            return
        if len(monitors) > 1:
            names = ", ".join(m.name for m in monitors)
            message = f"--port/--baud: mehrere Projekte vorhanden ({names}) — --project NAME angeben"
            raise ProjectError("invalid_param", message)
        mon = monitors[0]
    if port is not None or baud is not None:
        manager.update(mon.project_id, port=port, baud=baud)


def _start_exit_watchdog(seconds: float) -> None:
    """Notbremse: endet der Prozess nach dem Beenden nicht binnen ``seconds``, hart beenden."""

    def guard() -> None:
        time.sleep(seconds)
        logging.getLogger(__name__).error(
            "Daemon endet nach %.0f s nicht von selbst — Prozess wird hart beendet", seconds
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
        out.text("keine Projekte (anlegen: dbgmon project add NAME)")
        return
    for row in format_projects(projects, with_id):
        out.text(row)


def _add_status(sub: SubParsers) -> None:
    _add(sub, "status", "Zustand aller Projekte bzw. des Projekts (-p)", cmd_status, project_flag=True)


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
    out.text(f"dbgmon {st.get('version')}")
    return EXIT_OK


def _add_ports(sub: SubParsers) -> None:
    _add(sub, "ports", "verfügbare serielle Ports", cmd_ports)


def cmd_ports(args: argparse.Namespace) -> int:
    out = _output(args)
    ports = Client().get("/api/ports")["ports"]
    for p in ports:
        if out.as_json:
            out.json(p)
        else:
            mark = f"  (geöffnet von Projekt {p.get('used_by')})" if p.get("in_use") else ""
            out.text(f"{p.get('port')}  {p.get('description')}  {p.get('hwid')}{mark}")
    if not ports and not out.as_json:
        _err("keine seriellen Ports gefunden")
    return EXIT_OK


# ---------------------------------------------------------------------- projects, project, clear


def _add_projects(sub: SubParsers) -> None:
    _add(sub, "projects", "Projekte auflisten", cmd_projects)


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
    p = sub.add_parser("project", help="Projekt anlegen, ändern, löschen", description="Projektverwaltung")
    psub = p.add_subparsers(dest="project_command", metavar="AKTION", required=True)

    add = _add(psub, "add", "Projekt anlegen (die Verbindung startet sofort)", cmd_project_add)
    add.add_argument("name", metavar="NAME", help="Projektname (1–40 Zeichen)")
    add.add_argument(
        "--id", type=_uuid_arg, metavar="UUID", help="Projekt-id vorgeben (gibt es sie schon: unverändert)"
    )
    add.add_argument("--port", help="COM-Port, z. B. COM3")
    add.add_argument("--baud", type=_positive_int, help=f"Baudrate (Standard {DEFAULT_BAUD})")

    upd = _add(psub, "set", "Name, Port, Baudrate oder id eines Projekts ändern", cmd_project_set)
    upd.add_argument("ref", metavar="PROJEKT", help="Name oder UUID des Projekts")
    upd.add_argument(
        "--id", type=_uuid_arg, metavar="UUID", help="neue Projekt-id (Projekt samt History umschlüsseln)"
    )
    upd.add_argument("--name", help="neuer Name")
    upd.add_argument("--port", help="neuer COM-Port, z. B. COM5")
    upd.add_argument("--baud", type=_positive_int, help="neue Baudrate")

    rm = _add(psub, "rm", "Projekt samt Zeilen und Sitzungen löschen", cmd_project_rm)
    rm.add_argument("ref", metavar="PROJEKT", help="Name oder UUID des Projekts")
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
                f"Ein Projekt namens {body['name']} gibt es im Daemon schon mit einer anderen id"
                f" — auf die id {body['id']} umstellen (samt History): {hint}"
            )
            raise ApiError(exc.status, exc.code, message) from exc
        raise
    return project, status == 201


def cmd_project_add(args: argparse.Namespace) -> int:
    body = {"name": args.name, **_fields(args, ("id", "port", "baud"))}
    project, created = _post_project(Client(), body)
    if not created:
        _err(f"Projekt gibt es schon (id {project.get('id')}) — unverändert")
    _print_status(_output(args), project)
    return EXIT_OK


def cmd_project_set(args: argparse.Namespace) -> int:
    body = _fields(args, ("id", "name", "port", "baud"))
    if not body:
        raise UsageError("project set: nichts zu ändern — --id, --name, --port oder --baud angeben")
    _print_status(_output(args), Client().patch(project_path(args.ref), body))
    return EXIT_OK


# ---------------------------------------------------------------------- init


def _add_init(sub: SubParsers) -> None:
    p = _add(
        sub,
        "init",
        f"Firmware-Projekt einrichten: {PROJECT_FILE} lesen bzw. anlegen, Projekt im Daemon sicherstellen",
        cmd_init,
    )
    p.add_argument(
        "name",
        nargs="?",
        metavar="NAME",
        help=f"Projektname für eine neue {PROJECT_FILE} (Standard: Name des aktuellen Verzeichnisses)",
    )
    p.add_argument("--port", help="COM-Port, z. B. COM3 (nur im Daemon, nicht in der Datei)")
    p.add_argument("--baud", type=_positive_int, help=f"Baudrate (Standard {DEFAULT_BAUD})")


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
                f"NAME {name!r} weicht vom name {pf.name!r} in {pf.path} ab"
                " — NAME weglassen oder die Datei anpassen"
            )
        return pf, False
    wanted = name if name is not None else here.absolute().name
    try:
        wanted = validate_name(wanted)
    except ProjectError as exc:
        raise UsageError(f"kein gültiger Projektname {wanted!r}: {exc.message} — NAME angeben") from exc
    return write_project_file(here / PROJECT_FILE, str(uuid.uuid4()), wanted), True


def cmd_init(args: argparse.Namespace) -> int:
    out = _output(args)
    pf, file_created = init_project_file(args.name)
    settings = _fields(args, ("port", "baud"))
    client = Client()
    try:
        project, created = _post_project(client, {"id": pf.id, "name": pf.name, **settings})
        if not created and settings:  # gab es schon: Port/Baud dieses Rechners nachtragen
            project = client.patch(project_path(pf.id), settings)
    except Unreachable:
        state = "angelegt" if file_created else "vorhanden"
        _err(f"Projekt-Datei {pf.path} {state} — Projekt im Daemon nicht angelegt (später: dbgmon init)")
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
        out.text(f"Projekt-Datei: {pf.path} ({'neu angelegt' if file_created else 'vorhanden'})")
        out.text(f"Daemon:        {'Projekt angelegt' if created else 'Projekt gab es schon'}")
        for row in format_status(project):
            out.text(row)
    daemon_name = str(project.get("name"))
    if daemon_name.casefold() != pf.name.casefold():
        _err(f"Hinweis: das Projekt heißt im Daemon {daemon_name}, in {pf.path} {pf.name}")
    return EXIT_OK


def cmd_project_rm(args: argparse.Namespace) -> int:
    out = _output(args)
    client = Client()
    project = client.get(project_path(args.ref))
    question = f"Projekt {project['name']} samt allen Zeilen und Sitzungen endgültig löschen?"
    if not _confirm(question, args.yes):
        return EXIT_ERROR
    resp = client.delete(project_path(project["id"]))
    if out.as_json:
        out.json(resp)
    else:
        out.text(f"Projekt {project['name']} gelöscht")
    return EXIT_OK


def _add_clear(sub: SubParsers) -> None:
    p = _add(sub, "clear", "alle Zeilen und Sitzungen des Projekts löschen", cmd_clear, project_flag=True)
    p.add_argument("--yes", action="store_true", help=YES_HELP)


def cmd_clear(args: argparse.Namespace) -> int:
    out = _output(args)
    client = Client()
    project = client.get(project_path(_require_project(args)))
    question = f"Alle Zeilen und Sitzungen von {project['name']} endgültig löschen?"
    if not _confirm(question, args.yes):
        return EXIT_ERROR
    resp = client.post(project_path(project["id"], "/clear"))
    if out.as_json:
        out.json(resp)
    else:
        cleared = resp.get("cleared") or {}
        out.text(
            f"Projekt {project['name']} geleert: {cleared.get('lines')} Zeilen, "
            f"{cleared.get('sessions')} Sitzungen gelöscht"
        )
    return EXIT_OK


# ---------------------------------------------------------------------- lines, tail


def _add_lines(sub: SubParsers) -> None:
    p = _add(sub, "lines", "Zeilen aus der History", cmd_lines, project_flag=True)
    p.add_argument("--last", type=_positive_int, help="höchstens N neueste Treffer (Standard 100)")
    p.add_argument("--after", type=int, metavar="ID", help="nur Zeilen mit id > ID")
    p.add_argument("--before", type=int, metavar="ID", help="nur Zeilen mit id < ID")
    p.add_argument("--since", metavar="T", help="nur Zeilen ab Zeitpunkt T (ISO 8601)")
    p.add_argument("--until", metavar="T", help="nur Zeilen vor Zeitpunkt T (ISO 8601)")
    p.add_argument("--session", type=_session_ref, metavar="S", help="Sitzungsnummer oder current")
    p.add_argument("--level", choices=LEVELS, help="Mindest-Level (raw: nur raw-Zeilen)")
    p.add_argument("--source", choices=SOURCES, action="append", help="Quelle, mehrfach angebbar")
    p.add_argument("--grep", metavar="RE", help="Regex auf den Text")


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
        _err("Ausgabe gekürzt — ältere Treffer fehlen (--last erhöhen)")
    return EXIT_OK


def _add_tail(sub: SubParsers) -> None:
    p = _add(sub, "tail", "neueste Zeilen, mit -f live", cmd_tail, project_flag=True)
    p.add_argument("-f", "--follow", action="store_true", help="danach live weiterlesen (Strg+C beendet)")
    p.add_argument(
        "-n",
        "--last",
        type=_positive_int,
        default=DEFAULT_TAIL,
        help=f"Anzahl Zeilen (Standard {DEFAULT_TAIL})",
    )
    p.add_argument("--level", choices=LEVELS, help="Mindest-Level (raw: nur raw-Zeilen)")
    p.add_argument("--grep", metavar="RE", help="Regex auf den Text")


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


def _follow(url: str, out: Output) -> int:
    from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI
    from websockets.sync.client import connect

    try:
        ws = connect(url, proxy=None, open_timeout=CONNECT_TIMEOUT_S, close_timeout=1)
    except (OSError, TimeoutError, InvalidHandshake, InvalidURI) as exc:
        raise Unreachable(f"Live-Strom {url} nicht erreichbar ({exc})") from exc
    with ws:
        while True:
            try:
                # kurzer recv-Timeout, damit Strg+C auch unter Windows sofort greift
                frame = ws.recv(timeout=0.5)
            except TimeoutError:
                continue
            except ConnectionClosed as exc:
                raise Unreachable(f"Verbindung zum Daemon getrennt ({exc})") from exc
            msg = json.loads(frame)
            kind = msg.get("type")
            if kind == "line":
                out.line(msg["line"])
            elif kind == "error":
                err = msg.get("error") or {}
                raise ApiError(400, str(err.get("code")), str(err.get("message")))
            elif kind == "shutdown":
                raise Unreachable("Daemon wurde beendet")
            elif kind == "cleared":
                _err("Verlauf des Projekts wurde gelöscht")
            elif kind == "project_deleted":
                raise ApiError(404, "not_found", "Projekt wurde gelöscht")


# ---------------------------------------------------------------------- wait


def _add_wait(sub: SubParsers) -> None:
    p = _add(
        sub,
        "wait",
        "auf eine Ausgabe warten (Exit 0 Treffer, 1 Timeout, 2 Fehlschlag)",
        cmd_wait,
        project_flag=True,
    )
    p.add_argument("pattern", metavar="PATTERN", help="Regex auf den Text")
    p.add_argument(
        "--timeout",
        type=_seconds,
        default=DEFAULT_WAIT_TIMEOUT_S,
        metavar="S",
        help=f"Sekunden, 0,1–600 (Standard {DEFAULT_WAIT_TIMEOUT_S:.0f})",
    )
    p.add_argument("--fail", metavar="RE", help="Regex, deren Treffer als Fehlschlag gilt")
    p.add_argument("--fail-on-error", action="store_true", help="jede error-Zeile ist ein Fehlschlag")
    p.add_argument("--after", type=int, metavar="ID", help="Suche nach dieser id beginnen (sonst ab jetzt)")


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
            _err("Fehlschlag")
        return EXIT_WAIT_FAIL
    if result == "timeout":
        if not out.as_json:
            _err(f"Timeout nach {resp.get('waited_s')} s")
        return EXIT_WAIT_TIMEOUT
    _err(f"unerwartetes Ergebnis vom Daemon: {result!r}")
    return EXIT_ERROR


# ---------------------------------------------------------------------- sessions


def _add_sessions(sub: SubParsers) -> None:
    p = _add(sub, "sessions", "Sitzungen auflisten (neueste zuerst)", cmd_sessions, project_flag=True)
    p.add_argument("--last", type=_positive_int, help="höchstens N Sitzungen (Standard 20)")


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
    p = _add(sub, "session", "eine Sitzung anzeigen", cmd_session, project_flag=True)
    p.add_argument("nr", type=_session_ref, metavar="NR|current", help="Sitzungsnummer oder current")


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
    p = _add(sub, "send", "Text ans Board senden", cmd_send, project_flag=True)
    p.add_argument("text", metavar="TEXT")
    p.add_argument("--no-eol", action="store_true", help="ohne Zeilenende (Standard: \\r\\n)")


def cmd_send(args: argparse.Namespace) -> int:
    out = _output(args)
    pq = _pq(_require_project(args))
    body: dict[str, Any] = {"text": args.text}
    if args.no_eol:
        body["eol"] = ""
    resp = Client().post("/api/send", body, pq)
    if out.as_json:
        out.json(resp)
    else:
        out.line(resp["line"])
    return EXIT_OK


def _add_mark(sub: SubParsers) -> None:
    p = _add(sub, "mark", "Marker in die History schreiben", cmd_mark, project_flag=True)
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


PORT_ALTERNATIVE = " (oder --port COMn)"


def _release_request(timeout_s: float, port: str | None, project: str | None) -> tuple[dict, dict | None]:
    """Body und Query für ``POST /api/port/release``: per Projekt (Query) und/oder per Port (Body)."""
    body: dict[str, Any] = {"timeout_s": timeout_s}
    if port:
        body["port"] = port
    return body, (_pq(project) if project else None)


def _add_release(sub: SubParsers) -> None:
    p = _add(sub, "release", "Port eines Projekts freigeben (Lease)", cmd_release, project_flag=True)
    p.add_argument("--timeout", type=_lease, default=DEFAULT_LEASE_S, metavar="S", help=LEASE_HELP)
    p.add_argument(
        "--port", metavar="COMn", help="das Projekt mit genau diesem Port freigeben (statt -p)"
    )


def cmd_release(args: argparse.Namespace) -> int:
    out = _output(args)
    # --port genügt: der Daemon sucht das Projekt mit diesem Port (ein -p bzw.
    # DBGMON_PROJECT wird dann nicht mitgeschickt)
    project = None if args.port else _require_project(args, PORT_ALTERNATIVE)
    body, query = _release_request(args.timeout, args.port, project)
    resp = Client().post("/api/port/release", body, query)
    if out.as_json:
        out.json(resp)
    elif resp.get("released"):
        st = resp.get("status") or {}
        out.text(f"Port {st.get('port')} von Projekt {st.get('name')} freigegeben (Lease {args.timeout:g} s)")
    else:
        out.text(f"nicht freigegeben: kein Projekt hat Port {args.port} konfiguriert")
    return EXIT_OK


def _add_acquire(sub: SubParsers) -> None:
    _add(sub, "acquire", "Port des Projekts zurückholen", cmd_acquire, project_flag=True)


def cmd_acquire(args: argparse.Namespace) -> int:
    resp = Client().post("/api/port/acquire", query=_pq(_require_project(args)))
    _print_status(_output(args), resp)
    return EXIT_OK


def _add_reset(sub: SubParsers) -> None:
    _add(sub, "reset", "Board des Projekts zurücksetzen (RTS-Puls)", cmd_reset, project_flag=True)


def cmd_reset(args: argparse.Namespace) -> int:
    _print_status(_output(args), Client().post("/api/reset", query=_pq(_require_project(args))))
    return EXIT_OK


# ---------------------------------------------------------------------- shutdown


def _add_shutdown(sub: SubParsers) -> None:
    _add(sub, "shutdown", "Daemon beenden (gibt den COM-Port frei)", cmd_shutdown)


def cmd_shutdown(args: argparse.Namespace) -> int:
    out = _output(args)
    resp = Client().post("/api/shutdown", {"reason": "CLI"})
    if out.as_json:
        out.json(resp)
    else:
        out.text("Daemon wird beendet")
    return EXIT_OK


# ---------------------------------------------------------------------- flash


def _add_flash(sub: SubParsers) -> None:
    p = _add(
        sub,
        "flash",
        "BEFEHL ausführen, während der Daemon den Port freigibt (Flash-Hook)",
        cmd_flash,
        json_flag=False,
        project_flag=True,
    )
    p.add_argument("--timeout", type=_lease, default=DEFAULT_LEASE_S, metavar="S", help=LEASE_HELP)
    p.add_argument(
        "--port", metavar="COMn", help="Flash-Port; gibt das Projekt mit diesem Port frei (statt -p)"
    )
    p.add_argument("command", nargs=argparse.REMAINDER, metavar="-- BEFEHL …", help="auszuführender Befehl")


def _hint(message: str) -> None:
    print(f"dbgmon flash: {message}", file=sys.stderr, flush=True)


def cmd_flash(args: argparse.Namespace) -> int:
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        _err("flash: BEFEHL fehlt (dbgmon flash [--timeout S] [--port COMn | -p PROJEKT] -- BEFEHL …)")
        return EXIT_ERROR
    # Flash-Port: --port, sonst der Port des Projekts (-p bzw. DBGMON_PROJECT)
    project = None if args.port else _require_project(args, PORT_ALTERNATIVE)

    url = daemon_url()
    client: Client | None = None
    released_project: str | None = None  # id des freigegebenen Projekts
    if is_off(url):
        _hint("DBGMON_URL=off — ohne Monitor")
    else:
        client = Client(url, connect_timeout=FLASH_CONNECT_TIMEOUT_S)
        released_project = _flash_release(client, args.timeout, args.port, project, args)

    rc: int | None = None
    try:
        if client is not None and released_project is not None:
            _try_mark(client, released_project, "flash start")
        rc = _run(command)
    finally:
        if client is not None and released_project is not None:
            try:
                _try_mark(client, released_project, f"flash end rc={'?' if rc is None else rc}")
            finally:
                _flash_acquire(client, released_project)
    return EXIT_ERROR if rc is None else rc


def _flash_acquire(client: Client, project_id: str) -> None:
    """Flash-Hook Schritt 4: Port per Projekt-``id`` aus der release-Antwort zurückholen."""
    try:
        client.post("/api/port/acquire", query=_pq(project_id), timeout=FLASH_READ_TIMEOUT_S)
    except ClientError as exc:
        _hint(f"Port zurückholen fehlgeschlagen ({exc}); der Lease läuft ab")


def _flash_release(
    client: Client,
    timeout_s: float,
    port: str | None,
    project: str | None,
    args: argparse.Namespace | None = None,
) -> str | None:
    """Flash-Hook Schritt 2: Port freigeben; liefert die ``id`` des freigegebenen Projekts.

    Jeder Fehler heißt „kein Monitor“ (Hinweis, ``None``) — geflasht wird trotzdem.
    """
    try:
        if port is None:
            assert project is not None
            port = client.get(project_path(project), timeout=FLASH_READ_TIMEOUT_S).get("port")
            if not port:
                _hint(f"Projekt {project} hat keinen Port — weiter ohne Monitor")
                return None
        body, query = _release_request(timeout_s, port, project)
        resp = client.post("/api/port/release", body, query, timeout=FLASH_READ_TIMEOUT_S)
    except ClientError as exc:
        hint = _file_hint(args, exc) if args is not None else ""
        _hint(f"kein Monitor ({exc}){hint} — weiter ohne")
        return None
    if resp.get("released") is not True or not resp.get("project"):
        if project is None:
            _hint(f"Port nicht freigegeben (kein Projekt hat {port} konfiguriert)")
        else:
            _hint(f"Port nicht freigegeben (Projekt {project} hat nicht mehr {port} konfiguriert)")
        return None
    return str(resp["project"])


def _try_mark(client: Client, project: str, text: str) -> None:
    try:
        client.post("/api/mark", {"text": text}, _pq(project), timeout=FLASH_READ_TIMEOUT_S)
    except ClientError as exc:
        _hint(f"Marker {text!r} nicht geschrieben ({exc})")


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
        _hint(f"Befehl nicht gefunden: {command[0]}")
        return 127
    except OSError as exc:
        _hint(f"Befehl nicht startbar: {command[0]} ({exc})")
        return 126
    while True:
        try:
            return _exit_code(proc.wait(timeout=0.2))
        except subprocess.TimeoutExpired:
            continue
        except KeyboardInterrupt:
            # Strg+C erreicht auch BEFEHL; ihm Zeit geben, sich selbst zu beenden
            _hint("abgebrochen — warte auf BEFEHL")
            try:
                return _exit_code(proc.wait(timeout=FLASH_GRACE_S))
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                proc.kill()
                return _exit_code(proc.wait())


def _exit_code(rc: int) -> int:
    return 128 - rc if rc < 0 else rc  # POSIX: durch Signal beendet


# ---------------------------------------------------------------------- main


def build_parser() -> argparse.ArgumentParser:
    parser = CliParser(prog="dbgmon", description="debugMonitor — serieller Monitor für ESP32/Arduino")
    parser.add_argument("--version", action="version", version=f"dbgmon {__version__}")
    parser.add_argument("--json", action="store_true", help=JSON_HELP)
    parser.add_argument("-p", "--project", metavar="NAME|UUID", help=PROJECT_HELP)
    sub = parser.add_subparsers(dest="command_name", metavar="BEFEHL", required=True)
    for add in (
        _add_serve,
        _add_status,
        _add_ports,
        _add_projects,
        _add_project,
        _add_init,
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
        _err(f"{exc} — läuft `dbgmon serve`? (Adresse über {URL_ENV})")
        return EXIT_UNREACHABLE
    except ApiError as exc:
        _err(f"Fehler: {exc.message} ({exc.code}){_file_hint(args, exc)}")
        return EXIT_ERROR
    except UsageError as exc:
        _err(f"Fehler: {exc}")
        return EXIT_ERROR
    except KeyboardInterrupt:
        _err("abgebrochen")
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
