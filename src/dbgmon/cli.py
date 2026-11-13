"""Kommandozeile ``dbgmon`` (Vertrag: docs/spec/spec_cli.md).

Jeder Befehl außer ``serve`` ist ein dünner Client der REST-API (``client.py``).
Ein Befehl besteht aus einer ``_add_<name>``-Funktion für die Argumente und einem
Handler ``cmd_<name>``, der den Exit-Code liefert. Fehler des Clients werden in
``main`` auf die Exit-Codes abgebildet (3 = Daemon nicht erreichbar, 4 = sonstiger
Fehler); argparse-Fehler enden ebenfalls mit 4 (nicht mit argparse' 2, das bei
``wait`` „Fehlschlag“ bedeutet).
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
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any, NoReturn, TextIO

from . import __version__
from .client import (
    CONNECT_TIMEOUT_S,
    URL_ENV,
    ApiError,
    Client,
    ClientError,
    Unreachable,
    daemon_url,
    is_off,
)
from .parser import ALL_LEVELS as LEVELS
from .store import SOURCES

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
    rows = [
        ("Zustand", f"{st.get('state')} seit {_clock(st.get('state_since'))}"),
        ("Port", f"{st.get('port') or '(keiner)'} @ {st.get('baud')} Baud"),
        ("Sitzung", "(keine)" if st.get("session") is None else str(st["session"])),
        ("Letzte ID", str(st.get("last_id"))),
    ]
    if st.get("lease_remaining_s") is not None:
        rows.append(("Lease", f"noch {st['lease_remaining_s']:.0f} s"))
    if st.get("last_error"):
        rows.append(("Letzter Fehler", str(st["last_error"])))
    rows.append(("Version", str(st.get("version"))))
    width = max(len(k) for k, _ in rows) + 1
    return [f"{k + ':':<{width}} {v}" for k, v in rows]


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


def _session_ref(value: str) -> str:
    if value == "current":
        return value
    _positive_int(value)
    return value


def _json_flag(p: argparse.ArgumentParser) -> None:
    # SUPPRESS: ein --json vor dem Befehl (Hauptparser) wird nicht überschrieben
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=JSON_HELP)


def _add(sub: SubParsers, name: str, help_text: str, handler: Handler, json_flag: bool = True) -> Any:
    p = sub.add_parser(name, help=help_text, description=help_text)
    if json_flag:
        _json_flag(p)
    p.set_defaults(handler=handler)
    return p


def _output(args: argparse.Namespace) -> Output:
    return Output(bool(getattr(args, "json", False)))


# ---------------------------------------------------------------------- serve


def _add_serve(sub: SubParsers) -> None:
    p = _add(sub, "serve", "Daemon und Web-UI starten", cmd_serve, json_flag=False)
    p.add_argument("--port", help="COM-Port, z. B. COM3 (sonst der zuletzt genutzte)")
    p.add_argument(
        "--baud", type=int, help=f"Baudrate (sonst die zuletzt genutzte, Standard {DEFAULT_BAUD})"
    )
    p.add_argument("--http-port", type=int, default=DEFAULT_HTTP_PORT, help="HTTP-Port auf 127.0.0.1")
    p.add_argument(
        "--db", type=Path, help="Pfad der History-Datenbank (sonst DBGMON_DB bzw. %%LOCALAPPDATA%%)"
    )


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn
    from uvicorn.main import STARTUP_FAILURE

    from .monitor import Monitor
    from .server import create_app
    from .store import Store, default_db_path

    if args.baud is not None and args.baud <= 0:
        print("Fehler: --baud muss eine positive Ganzzahl sein", file=sys.stderr)
        return EXIT_ERROR

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    store = Store(args.db or default_db_path())
    try:
        if args.port:
            store.set_config("port", args.port)
        if args.baud:
            store.set_config("baud", str(args.baud))
        port = store.get_config("port")
        baud = int(store.get_config("baud") or DEFAULT_BAUD)

        monitor = Monitor(store, port=port, baud=baud)
        server: uvicorn.Server | None = None

        def stop_server() -> None:
            # POST /api/shutdown: Wartende sind beendet, der Monitor ist gestoppt
            if server is not None:
                server.should_exit = True
            _start_exit_watchdog(SHUTDOWN_WATCHDOG_S)

        app = create_app(monitor, on_shutdown=stop_server)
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
        with suppress(KeyboardInterrupt):  # Strg+C beendet den Daemon regulär
            server.run()
        if not server.started:  # z. B. HTTP-Port belegt (wie uvicorn.run)
            return STARTUP_FAILURE
    finally:
        store.close()
    return EXIT_OK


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


# ---------------------------------------------------------------------- status, ports, config


def _print_status(out: Output, st: dict[str, Any]) -> None:
    if out.as_json:
        out.json(st)
    else:
        for row in format_status(st):
            out.text(row)


def _add_status(sub: SubParsers) -> None:
    _add(sub, "status", "Zustand des Daemons", cmd_status)


def cmd_status(args: argparse.Namespace) -> int:
    _print_status(_output(args), Client().get("/api/status"))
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
            mark = "  (vom Daemon geöffnet)" if p.get("in_use") else ""
            out.text(f"{p.get('port')}  {p.get('description')}  {p.get('hwid')}{mark}")
    if not ports and not out.as_json:
        _err("keine seriellen Ports gefunden")
    return EXIT_OK


def _add_config(sub: SubParsers) -> None:
    p = _add(sub, "config", "Port und Baudrate setzen", cmd_config)
    p.add_argument("--port", help="COM-Port, z. B. COM5")
    p.add_argument("--baud", type=_positive_int, help="Baudrate")


def cmd_config(args: argparse.Namespace) -> int:
    body = {k: v for k, v in (("port", args.port), ("baud", args.baud)) if v is not None}
    _print_status(_output(args), Client().put("/api/config", body))
    return EXIT_OK


# ---------------------------------------------------------------------- lines, tail


def _add_lines(sub: SubParsers) -> None:
    p = _add(sub, "lines", "Zeilen aus der History", cmd_lines)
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
    p = _add(sub, "tail", "neueste Zeilen, mit -f live", cmd_tail)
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
    client = Client()
    data = client.get("/api/lines", {"last": args.last, "level": args.level, "grep": args.grep})
    for line in data["lines"]:
        out.line(line)
    if not args.follow:
        return EXIT_OK
    url = client.stream_url({"after": data["last_id"], "level": args.level, "grep": args.grep})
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


# ---------------------------------------------------------------------- wait


def _add_wait(sub: SubParsers) -> None:
    p = _add(sub, "wait", "auf eine Ausgabe warten (Exit 0 Treffer, 1 Timeout, 2 Fehlschlag)", cmd_wait)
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
    p = _add(sub, "sessions", "Sitzungen auflisten (neueste zuerst)", cmd_sessions)
    p.add_argument("--last", type=_positive_int, help="höchstens N Sitzungen (Standard 20)")


def cmd_sessions(args: argparse.Namespace) -> int:
    out = _output(args)
    for s in Client().get("/api/sessions", {"last": args.last})["sessions"]:
        if out.as_json:
            out.json(s)
        else:
            out.text(format_session(s))
    return EXIT_OK


def _add_session(sub: SubParsers) -> None:
    p = _add(sub, "session", "eine Sitzung anzeigen", cmd_session)
    p.add_argument("nr", type=_session_ref, metavar="NR|current", help="Sitzungsnummer oder current")


def cmd_session(args: argparse.Namespace) -> int:
    out = _output(args)
    s = Client().get(f"/api/sessions/{args.nr}")
    if out.as_json:
        out.json(s)
    else:
        out.text(format_session(s))
    return EXIT_OK


# ---------------------------------------------------------------------- send, mark


def _add_send(sub: SubParsers) -> None:
    p = _add(sub, "send", "Text ans Board senden", cmd_send)
    p.add_argument("text", metavar="TEXT")
    p.add_argument("--no-eol", action="store_true", help="ohne Zeilenende (Standard: \\r\\n)")


def cmd_send(args: argparse.Namespace) -> int:
    out = _output(args)
    body: dict[str, Any] = {"text": args.text}
    if args.no_eol:
        body["eol"] = ""
    resp = Client().post("/api/send", body)
    if out.as_json:
        out.json(resp)
    else:
        out.line(resp["line"])
    return EXIT_OK


def _add_mark(sub: SubParsers) -> None:
    p = _add(sub, "mark", "Marker in die History schreiben", cmd_mark)
    p.add_argument("text", metavar="TEXT")


def cmd_mark(args: argparse.Namespace) -> int:
    out = _output(args)
    resp = Client().post("/api/mark", {"text": args.text})
    if out.as_json:
        out.json(resp)
    else:
        out.line(resp["line"])
    return EXIT_OK


# ---------------------------------------------------------------------- release, acquire, reset


def _release_body(timeout_s: float, port: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {"timeout_s": timeout_s}
    if port:
        body["port"] = port
    return body


def _add_release(sub: SubParsers) -> None:
    p = _add(sub, "release", "Port freigeben (Lease)", cmd_release)
    p.add_argument("--timeout", type=_lease, default=DEFAULT_LEASE_S, metavar="S", help=LEASE_HELP)
    p.add_argument("--port", metavar="COMn", help="nur freigeben, wenn der Daemon genau diesen Port hat")


def cmd_release(args: argparse.Namespace) -> int:
    out = _output(args)
    resp = Client().post("/api/port/release", _release_body(args.timeout, args.port))
    if out.as_json:
        out.json(resp)
    elif resp.get("released"):
        st = resp.get("status") or {}
        out.text(f"Port {st.get('port')} freigegeben (Lease {args.timeout:g} s)")
    else:
        configured = (resp.get("status") or {}).get("port") or "keinen Port"
        out.text(f"nicht freigegeben: der Daemon hat {configured} konfiguriert, nicht {args.port}")
    return EXIT_OK


def _add_acquire(sub: SubParsers) -> None:
    _add(sub, "acquire", "Port zurückholen", cmd_acquire)


def cmd_acquire(args: argparse.Namespace) -> int:
    _print_status(_output(args), Client().post("/api/port/acquire"))
    return EXIT_OK


def _add_reset(sub: SubParsers) -> None:
    _add(sub, "reset", "Board zurücksetzen (RTS-Puls)", cmd_reset)


def cmd_reset(args: argparse.Namespace) -> int:
    _print_status(_output(args), Client().post("/api/reset"))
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
    )
    p.add_argument("--timeout", type=_lease, default=DEFAULT_LEASE_S, metavar="S", help=LEASE_HELP)
    p.add_argument("--port", metavar="COMn", help="Flash-Port; nur freigeben, wenn der Daemon ihn hat")
    p.add_argument("command", nargs=argparse.REMAINDER, metavar="-- BEFEHL …", help="auszuführender Befehl")


def _hint(message: str) -> None:
    print(f"dbgmon flash: {message}", file=sys.stderr, flush=True)


def cmd_flash(args: argparse.Namespace) -> int:
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        _err("flash: BEFEHL fehlt (dbgmon flash [--timeout S] [--port COMn] -- BEFEHL …)")
        return EXIT_ERROR

    url = daemon_url()
    client: Client | None = None
    released = False
    if is_off(url):
        _hint("DBGMON_URL=off — ohne Monitor")
    else:
        candidate = Client(url, connect_timeout=FLASH_CONNECT_TIMEOUT_S)
        try:
            resp = candidate.post(
                "/api/port/release", _release_body(args.timeout, args.port), timeout=FLASH_READ_TIMEOUT_S
            )
        except ClientError as exc:
            _hint(f"kein Monitor ({exc}) — weiter ohne")
        else:
            client = candidate
            released = resp.get("released") is True
            if not released:
                port = (resp.get("status") or {}).get("port")
                _hint(f"Port nicht freigegeben (Daemon hat {port or 'keinen Port'} konfiguriert)")

    rc: int | None = None
    try:
        if client is not None:
            _try_mark(client, "flash start")
        rc = _run(command)
    finally:
        try:
            if client is not None:
                _try_mark(client, f"flash end rc={'?' if rc is None else rc}")
        finally:
            if released and client is not None:
                try:
                    client.post("/api/port/acquire", timeout=FLASH_READ_TIMEOUT_S)
                except ClientError as exc:
                    _hint(f"Port zurückholen fehlgeschlagen ({exc}); der Lease läuft ab")
    return EXIT_ERROR if rc is None else rc


def _try_mark(client: Client, text: str) -> None:
    try:
        client.post("/api/mark", {"text": text}, timeout=FLASH_READ_TIMEOUT_S)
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
    sub = parser.add_subparsers(dest="command_name", metavar="BEFEHL", required=True)
    for add in (
        _add_serve,
        _add_status,
        _add_ports,
        _add_config,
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
        _err(f"Fehler: {exc.message} ({exc.code})")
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
