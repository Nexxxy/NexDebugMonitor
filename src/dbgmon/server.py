"""FastAPI-App: REST-Endpunkte, ``/api/wait`` (Long-Poll), ``WS /api/stream``, Web-UI.

Vertrag: docs/spec/spec_rest.md. Der Daemon verwaltet mehrere Projekte
(``ProjectManager``); projektbezogene Endpunkte verlangen den Query-Parameter
``project`` (``id`` oder ``name``). ``GET /api/handshake`` meldet die Version (die
App-Version ist zugleich die Vertragsversion) und vergleicht sie mit der des Clients
(``apiinfo.py``); jede HTTP-Antwort trägt sie als Header ``X-Dbgmon-Version``
(``_VersionHeaders``). Zugriffsschutz (``_LocalOnly``): ``Host`` und ein vorhandener
``Origin`` müssen einen lokalen Hostnamen nennen, sonst 403 ``forbidden`` (alle Pfade,
auch WebSocket und Web-UI).

Ereignisse der Monitore gelangen über den ``Hub`` in die asyncio-Welt: Er verteilt je
Projekt an die Subscriber dieses Projekts. Wartende (``wait``, WebSocket) werden nur
geweckt und lesen neue Zeilen dann aus dem Store — so ist die Reihenfolge immer die der
``id`` und es geht nichts verloren (auch Zeilen, die aus ``Unknown`` ins Projekt wandern,
bekommen neue, höhere ``id``s). Nicht-Zeilen-Ereignisse (``status``, ``cleared``,
``lines_moved``, ``project_deleted``, ``flash``) legt der Hub im veröffentlichenden Thread zusammen
mit der damaligen ``last_id`` ab; der WebSocket sendet erst die Zeilen bis zu dieser
Grenze, dann das Ereignis. Damit kommt ``cleared`` vor allen Zeilen der neuen Sitzung.

Ports: eine Verbindung je Port (``Connection``, spec_rest_geraete); ``GET /api/status``
nennt sie unter ``connections``. ``GET /api/ports`` meldet je Port ``auto`` (öffnet der
Port-Wächter ihn, ``ProjectManager.is_auto_port``). ``take_over`` gibt es nicht mehr (400).
``/api/connections*`` (Liste, ``identify``, ``assign``, ``dismiss``) und ``/api/devices*``
(Liste, ``PUT``/``DELETE`` je MAC, ``DELETE`` optional mit ``project``) sind daemonweit und
rufen nur den ``ProjectManager``.
``GET /api/handshake`` mit ``project`` liefert zusätzlich dessen ``Project``-Objekt.
Daemon-Flash (spec_rest_flash): ``POST /api/flash`` nimmt den Body roh an und prüft ihn mit
``flash.parse_request``; ``GET /api/flash/{job}`` und ``GET /api/flash?project=`` lesen die
Job-Registry des Managers.

Beenden (``POST /api/shutdown``): je Projekt eine system-Zeile schreiben, antworten,
danach als Hintergrund-Aufgabe der Antwort ``Hub.close()`` (offene ``wait`` enden mit
``timeout``, WebSocket-Clients bekommen ``{"type": "shutdown"}`` und werden
geschlossen), kurz auf das Ende dieser Wartenden warten, alle Monitore stoppen (Ports
zu) und zuletzt ``on_shutdown`` aufrufen — ``dbgmon serve`` beendet damit uvicorn; den
Store schließt ``serve`` nach dem Ende von uvicorn.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from serial.tools import list_ports
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import __version__
from . import flash as flash_mod
from .apiinfo import docs_paths, handshake, parse_version
from .errors import ProjectError
from .link import LinkError
from .monitor import Monitor
from .parser import ALL_LEVELS, levels_at_least
from .portwatch import port_info
from .projects import ProjectManager
from .store import KEEP, SOURCES, LineFilter, epoch_of

WEB_DIR = Path(__file__).parent / "web"
SCAN_BATCH = 1000
WAIT_LINES_MAX = 10000
WAIT_DEFAULT_SOURCES = ("device", "host")
SHUTDOWN_DEFAULT_REASON = "API"
SHUTDOWN_DRAIN_S = 3.0  # so lange auf das Ende offener wait-/WebSocket-Aufrufe warten
WS_CLOSE_NORMAL = 1000
WS_CLOSE_GOING_AWAY = 1001
WS_CLOSE_POLICY = 1008
PENDING_EVENTS_MAX = 100  # je Subscriber; darüber fallen die ältesten status-Ereignisse weg

log = logging.getLogger(__name__)

ShutdownHook = Callable[[], None]

_ERROR_STATUS = {
    "invalid_param": 400,
    "not_found": 404,
    "port_not_connected": 409,
    "no_port_configured": 409,
    "name_taken": 409,
    "id_taken": 409,
    "port_released": 409,
    "device_owned": 409,
    "system_project": 409,
    "port_flashing": 409,
    "flash_running": 409,
    "internal": 500,
    "esptool_missing": 503,
}

MISSING_PROJECT = "Parameter project is missing (project id or name)"


_NO_CACHE = {"Cache-Control": "no-cache"}


class _NoCacheStaticFiles(StaticFiles):
    """Statische Dateien der Web-UI mit ``Cache-Control: no-cache`` (Revalidierung per ETag)."""

    def file_response(self, *args: Any, **kwargs: Any) -> Any:
        response = super().file_response(*args, **kwargs)
        response.headers.update(_NO_CACHE)
        return response


VERSION_HEADER = "X-Dbgmon-Version"

APP_DESCRIPTION = (
    "Entry point for other projects: docs/howto/howto_api.md in the debugMonitor repository. "
    "Start with GET /api/handshake?version=<known version> (MAJOR.MINOR.PATCH; the app version "
    "is the contract version) to learn whether the version changed; if it did, review the spec "
    "before continuing. The binding contract is docs/spec/spec_rest.md; this OpenAPI description "
    "is generated automatically and only complements it."
)


class _VersionHeaders:
    """Reine ASGI-Middleware: jede HTTP-Antwort bekommt den Versions-Header.

    Sie ergänzt nur die Header von ``http.response.start`` und reicht alles andere
    durch — Long-Poll (``/api/wait``), Hintergrund-Aufgaben (Shutdown) und WebSocket
    bleiben unberührt. Als äußerste Schicht (``_App``) erfasst sie auch die 500-Antworten
    der ``ServerErrorMiddleware``.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers[VERSION_HEADER] = __version__
            await send(message)

        await self.app(scope, receive, send_with_headers)


LOCAL_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
ORIGIN_SCHEMES = ("http", "https")
_PORT_RE = re.compile(r"[0-9]{1,5}")


def _local_hostname(value: str) -> bool:
    """``Host``-Wert (``host[:port]``, IPv6 in Klammern) nennt einen lokalen Hostnamen.

    Port beliebig, Hostname ohne Beachtung der Schreibweise; alles andere (Userinfo,
    Pfad, ``::1`` ohne Klammern, leerer Wert) ist nicht lokal.
    """
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            return False
        host, rest = value[1:end], value[end + 1:]
        if host != "::1":  # in Klammern nur IPv6
            return False
    else:
        host, sep, port = value.partition(":")
        rest = sep + port
    if rest and not (rest[0] == ":" and _PORT_RE.fullmatch(rest[1:])):
        return False
    return host.lower() in LOCAL_HOSTNAMES


def _local_origin(value: str) -> bool:
    """``Origin``-Wert (``scheme://host[:port]``) mit Schema http(s) und lokalem Hostnamen."""
    scheme, sep, rest = value.partition("://")
    return bool(sep) and scheme.lower() in ORIGIN_SCHEMES and _local_hostname(rest)


def _access_denied(scope: Scope) -> str | None:
    """Grund der Ablehnung, wenn ``Host`` oder ``Origin`` keinen lokalen Hostnamen nennt."""
    hosts: list[str] = []
    origins: list[str] = []
    for name, raw in scope.get("headers", ()):
        if name == b"host":
            hosts.append(raw.decode("latin-1"))
        elif name == b"origin":
            origins.append(raw.decode("latin-1"))
    if len(hosts) != 1:
        return "Host header is missing" if not hosts else "more than one Host header"
    if not _local_hostname(hosts[0].strip()):
        return f"Host {hosts[0]!r} is not a local host name (127.0.0.1, localhost, [::1])"
    if len(origins) > 1:
        return "more than one Origin header"
    if origins and not _local_origin(origins[0].strip()):
        return f"Origin {origins[0]!r} is not a local host name (127.0.0.1, localhost, [::1])"
    return None


class _LocalOnly:
    """Reine ASGI-Middleware: Zugriffsschutz gegen DNS-Rebinding und fremde Webseiten.

    ``Host`` (Pflicht) und ein vorhandener ``Origin`` müssen ``127.0.0.1``, ``localhost``
    oder ``[::1]`` nennen (Port beliebig). Sonst HTTP 403 ``forbidden`` bzw. beim
    WebSocket Schließen vor dem ``accept`` (uvicorn antwortet dann mit 403). Liegt
    innerhalb von ``_VersionHeaders``, damit auch die 403-Antwort den Versions-Header trägt.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            reason = _access_denied(scope)
            if reason is not None:
                if scope["type"] == "http":
                    await _error(403, "forbidden", reason)(scope, receive, send)
                else:
                    await send({"type": "websocket.close", "code": WS_CLOSE_POLICY, "reason": "forbidden"})
                return
        await self.app(scope, receive, send)


class _App(FastAPI):
    """FastAPI mit ``_VersionHeaders`` und ``_LocalOnly`` außerhalb des ganzen Middleware-Stapels."""

    def build_middleware_stack(self) -> ASGIApp:
        return _VersionHeaders(_LocalOnly(super().build_middleware_stack()))


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _error(status: int, code: str, message: str, details: dict[str, Any] | None = None) -> JSONResponse:
    """Fehlerformat; ``details`` sind zusätzliche Felder des Fehlerobjekts (z. B. ``held_by``)."""
    error = {"code": code, "message": message, **(details or {})}
    return JSONResponse(status_code=status, content={"error": error})


# ---------------------------------------------------------------------- Hub

Event = tuple[int, str, dict[str, Any]]  # (last_id beim Veröffentlichen, kind, payload)


class Subscriber:
    """Ein Wartender auf die Ereignisse eines Projekts."""

    def __init__(self, project_id: str, keep_events: bool) -> None:
        self.project_id = project_id
        self.keep_events = keep_events
        self.event = asyncio.Event()
        self.deleted = False  # Projekt wurde gelöscht
        self._events: deque[Event] = deque()
        self._lock = threading.Lock()

    def push(self, boundary: int, kind: str, payload: dict[str, Any]) -> None:
        """Ereignis ablegen (beliebiger Thread).

        Über ``PENDING_EVENTS_MAX`` fällt nur das älteste ``status`` bzw. ``flash`` derselben
        Art weg (ein neueres folgt); ``cleared``, ``lines_moved`` und ``project_deleted`` gehen
        nie verloren.
        """
        if kind == "project_deleted":
            self.deleted = True
        if not self.keep_events:
            return
        with self._lock:
            if kind in ("status", "flash") and len(self._events) >= PENDING_EVENTS_MAX:
                for i, (_, old_kind, _) in enumerate(self._events):
                    if old_kind == kind:
                        del self._events[i]
                        break
            self._events.append((boundary, kind, payload))

    def take(self) -> list[Event]:
        with self._lock:
            events = list(self._events)
            self._events.clear()
        return events


class Hub:
    """Brücke von den Lese-/API-Threads in die Event-Loop, je Projekt verteilt."""

    def __init__(self, last_id: Callable[[], int]) -> None:
        self._last_id = last_id
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: set[Subscriber] = set()
        self._lock = threading.Lock()
        self.closing = False  # Daemon wird beendet: Wartende sollen aufhören

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def detach(self) -> None:
        self._loop = None

    def close(self) -> None:
        """Alle Wartenden wecken; sie sehen ``closing`` und beenden sich (nur im Loop-Thread)."""
        self.closing = True
        with self._lock:
            subs = list(self._subs)
        for sub in subs:
            sub.event.set()

    async def drained(self, timeout: float) -> bool:
        """Wartet, bis keine Subscription mehr offen ist; ``False`` nach Ablauf von ``timeout``."""
        deadline = time.monotonic() + timeout
        while self._subs:
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.02)
        return True

    def publish(self, project_id: str, kind: str, payload: dict[str, Any]) -> None:
        """Listener des ``ProjectManager`` (beliebiger Thread)."""
        with self._lock:
            subs = [s for s in self._subs if s.project_id == project_id]
        if not subs:
            return
        if kind != "line":
            boundary = self._last_id()
            for sub in subs:
                sub.push(boundary, kind, payload)
        loop = self._loop
        if loop is None:
            return
        with suppress(RuntimeError):  # Loop bereits geschlossen
            loop.call_soon_threadsafe(self._wake, subs)

    @staticmethod
    def _wake(subs: list[Subscriber]) -> None:
        for sub in subs:
            sub.event.set()

    @asynccontextmanager
    async def subscription(self, project_id: str, keep_events: bool = False) -> AsyncIterator[Subscriber]:
        sub = Subscriber(project_id, keep_events)
        with self._lock:
            self._subs.add(sub)
        try:
            yield sub
        finally:
            with self._lock:
                self._subs.discard(sub)


# ---------------------------------------------------------------------- Request-Bodies


TAKE_OVER_GONE = "take_over is no longer supported — several projects may enter the same port"


class _NoTakeOver(BaseModel):
    take_over: Any = None  # gibt es nicht mehr: jeder Request mit dem Feld ist 400

    def check_take_over(self) -> None:
        if "take_over" in self.model_fields_set:
            raise ApiError(400, "invalid_param", TAKE_OVER_GONE)


class ProjectCreateBody(_NoTakeOver):
    name: str
    port: Annotated[str, Field(min_length=1)] | None = None
    baud: Annotated[int, Field(gt=0)] | None = None
    id: str | None = None  # kanonische UUID; prüft ProjectManager


class ProjectPatchBody(_NoTakeOver):
    """JSON-Merge-Patch: ein fehlendes Feld bleibt; ``"port": null`` entfernt den Port."""

    name: str | None = None
    port: Annotated[str, Field(min_length=1)] | None = None
    baud: Annotated[int, Field(gt=0)] | None = None
    id: str | None = None

    @property
    def clear_port(self) -> bool:
        """``port`` ausdrücklich auf ``null`` gesetzt (nicht bloß weggelassen)."""
        return "port" in self.model_fields_set and self.port is None


class SendBody(BaseModel):
    text: str
    eol: str = "\r\n"
    obfuscate: bool = False  # Text ans Board, in den Verlauf nur "***" (Geheimnisse)


class MarkBody(BaseModel):
    text: str


class ReleaseBody(BaseModel):
    timeout_s: Annotated[float, Field(ge=1, le=3600)] = 120
    port: str | None = None
    force_flash: bool = False  # nur mit project: Board zusätzlich eintragen (nur nach Rückfrage)


class AcquireBody(BaseModel):
    port: str | None = None


class PortBody(BaseModel):
    """Body von ``identify`` und ``dismiss``: ``port`` ist Pflicht (prüft der Manager)."""

    port: str | None = None


class AssignBody(BaseModel):
    port: str | None = None
    project: str | None = None
    force: bool = False  # Gerät zusätzlich für dieses Projekt eintragen (nur nach Rückfrage)


class DeviceBody(BaseModel):
    """Body von ``PUT /api/devices/{mac}``: ``label`` weglassen heißt unverändert, ``null`` löscht."""

    project: str | None = None
    label: str | None = None
    force: bool = False  # Gerät zusätzlich für dieses Projekt eintragen (nur nach Rückfrage)

    @property
    def label_value(self) -> Any:
        return self.label if "label" in self.model_fields_set else KEEP


class ShutdownBody(BaseModel):
    reason: str = SHUTDOWN_DEFAULT_REASON


# Body von POST /api/flash: geprüft wird roh mit flash.parse_request (Meldungen nennen das
# Feld); das Schema hier dient nur der OpenAPI-Beschreibung.
_FLASH_BODY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["images"],
    "additionalProperties": False,
    "properties": {
        "images": {
            "type": "array",
            "minItems": 1,
            "maxItems": flash_mod.MAX_IMAGES,
            "description": "Offset (integer or '0x…' string) and absolute path of a .bin file",
            "items": {
                "type": "object",
                "required": ["offset", "file"],
                "additionalProperties": False,
                "properties": {
                    "offset": {"anyOf": [{"type": "integer", "minimum": 0}, {"type": "string"}]},
                    "file": {"type": "string"},
                },
            },
        },
        "port": {"type": "string", "description": "port to flash; with project: default is its port"},
        "chip": {
            "type": "string", "default": flash_mod.DEFAULT_CHIP, "description": "auto or an esptool chip",
        },
        "baud": {"type": "integer", "enum": list(flash_mod.BAUD_RATES), "default": flash_mod.DEFAULT_BAUD},
        "flash_mode": {"type": "string", "enum": list(flash_mod.FLASH_MODES), "default": "keep"},
        "flash_freq": {"type": "string", "enum": list(flash_mod.FLASH_FREQS), "default": "keep"},
        "flash_size": {"type": "string", "enum": list(flash_mod.FLASH_SIZES), "default": "keep"},
        "erase_all": {"type": "boolean", "default": False},
        "force_flash": {
            "type": "boolean",
            "default": False,
            "description": "only with project: also register the board for it (ask the user first)",
        },
    },
}


# ---------------------------------------------------------------------- Parameter-Hilfen


def _compile(name: str, value: str) -> re.Pattern[str]:
    try:
        return re.compile(value)
    except re.error as exc:
        raise ApiError(400, "invalid_param", f"invalid regex in {name}: {exc}") from exc


def _levels(level: str | None) -> tuple[str, ...] | None:
    if level is None:
        return None
    if level not in ALL_LEVELS:
        raise ApiError(400, "invalid_param", f"level must be one of {', '.join(ALL_LEVELS)}")
    return levels_at_least(level)


def _sources(source: list[str] | None) -> tuple[str, ...] | None:
    if not source:
        return None
    for s in source:
        if s not in SOURCES:
            raise ApiError(400, "invalid_param", f"source must be one of {', '.join(SOURCES)}")
    return tuple(dict.fromkeys(source))


def _epoch(name: str, value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return epoch_of(value)
    except ValueError as exc:
        raise ApiError(400, "invalid_param", f"{name} is not an ISO 8601 timestamp: {value}") from exc


def _int_param(name: str, value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise ApiError(400, "invalid_param", f"{name} must be an integer") from exc


def _resolve_project(manager: ProjectManager, ref: str | None) -> Monitor:
    if not ref:
        raise ApiError(400, "invalid_param", MISSING_PROJECT)
    return manager.get(ref)


def _project_param(request: Request, project: str | None = None) -> Monitor:
    """Pflichtparameter ``project`` (Query) → Monitor des Projekts."""
    return _resolve_project(request.app.state.manager, project)


ProjectDep = Annotated[Monitor, Depends(_project_param)]


def _validation_message(exc: RequestValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", ()) if x not in ("query", "body", "path"))
        msg = err.get("msg", "invalid")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts) or "invalid parameters"


# ---------------------------------------------------------------------- App


def create_app(
    manager: ProjectManager, web_dir: Path = WEB_DIR, on_shutdown: ShutdownHook | None = None
) -> FastAPI:
    """App bauen; ``on_shutdown`` beendet nach ``POST /api/shutdown`` den HTTP-Server.

    ``on_shutdown`` wird im Event-Loop aufgerufen, nachdem die Antwort gesendet, alle
    Wartenden beendet und alle Monitore gestoppt sind (``dbgmon serve``: uvicorn
    ``should_exit``). Ohne Hook bleibt der HTTP-Server stehen (Tests).
    """
    store = manager.store
    hub = Hub(lambda: store.last_id)

    async def shutdown_daemon() -> None:
        hub.close()
        if not await hub.drained(SHUTDOWN_DRAIN_S):
            log.warning("Shutdown: open wait/WebSocket calls did not finish in time")
        await run_in_threadpool(manager.stop)
        if on_shutdown is not None:
            on_shutdown()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        hub.attach(asyncio.get_running_loop())
        manager.add_listener(hub.publish)
        await run_in_threadpool(manager.start)
        try:
            yield
        finally:
            manager.remove_listener(hub.publish)
            hub.detach()
            await run_in_threadpool(manager.stop)

    app = _App(title="debugMonitor", version=__version__, description=APP_DESCRIPTION, lifespan=lifespan)
    docs = docs_paths()  # einmal beim App-Bau
    app.state.manager = manager
    app.state.hub = hub
    app.state.shutting_down = False

    # ------------------------------------------------------------------ Fehler

    @app.exception_handler(ApiError)
    async def _api_error(_req: Request, exc: ApiError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message)

    @app.exception_handler(ProjectError)
    async def _project_error(_req: Request, exc: ProjectError) -> JSONResponse:
        return _error(_ERROR_STATUS.get(exc.code, 500), exc.code, exc.message, exc.details)

    @app.exception_handler(LinkError)
    async def _link_error(_req: Request, exc: LinkError) -> JSONResponse:
        return _error(_ERROR_STATUS.get(exc.code, 500), exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_req: Request, exc: RequestValidationError) -> JSONResponse:
        return _error(400, "invalid_param", _validation_message(exc))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_req: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            code, msg = "not_found", "unknown path"
        elif exc.status_code >= 500:
            code, msg = "internal", str(exc.detail)
        else:
            code, msg = "invalid_param", str(exc.detail)
        return _error(exc.status_code, code, msg)

    @app.exception_handler(Exception)
    async def _internal(_req: Request, exc: Exception) -> JSONResponse:
        return _error(500, "internal", f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ Hilfen

    def resolve_session(mon: Monitor, value: str | None) -> int | None:
        if value is None:
            return None
        if value == "current":
            nr = store.current_session(mon.project_id)
            if nr is None:
                raise ApiError(404, "not_found", "there is no session yet")
            return nr
        nr = _int_param("session", value)
        if nr is None or store.get_session(mon.project_id, nr) is None:
            raise ApiError(404, "not_found", f"session {value} does not exist")
        return nr

    # ------------------------------------------------------------------ daemonweit

    @app.get("/api/handshake")
    def get_handshake(version: str | None = None, project: str | None = None) -> dict[str, Any]:
        if version is not None:
            try:
                parse_version(version)
            except ValueError as exc:
                raise ApiError(400, "invalid_param", str(exc)) from exc
        status = manager.get(project).status() if project else None  # unbekannt: 404
        return handshake(version, docs, __version__, status)

    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        return {
            "version": __version__,
            "projects": manager.projects(),
            "connections": [conn.status() for conn in manager.connections()],
        }

    @app.get("/api/ports")
    def get_ports() -> dict[str, Any]:
        ports = []
        for p in sorted(list_ports.comports(), key=lambda p: p.device):
            conn = manager.connection(p.device)
            info = conn.info() if conn is not None else {}
            owner = manager.project_ref(info.get("assigned"))
            ports.append(
                {
                    "port": p.device,
                    "description": p.description,
                    "hwid": p.hwid,
                    "in_use": conn is not None and conn.link.status().open_port is not None,
                    "used_by": owner["name"] if owner is not None else None,
                    "mac": info.get("mac") if info.get("identity") == "known" else None,
                    "auto": manager.is_auto_port(port_info(p)),
                }
            )
        return {"ports": ports}

    # ------------------------------------------------------------------ Verbindungen, Geräte

    @app.get("/api/connections")
    def get_connections() -> dict[str, Any]:
        return {"connections": [conn.status() for conn in manager.connections()]}

    @app.post("/api/connections/identify")
    def post_identify(body: PortBody | None = None) -> dict[str, Any]:
        # dauert bis etwa 20 s (esptool); läuft im Threadpool
        return manager.identify((body or PortBody()).port)

    @app.post("/api/connections/assign")
    def post_assign(body: AssignBody | None = None) -> dict[str, Any]:
        body = body or AssignBody()
        return manager.assign(body.port, body.project, force=body.force)

    @app.post("/api/connections/dismiss")
    def post_dismiss(body: PortBody | None = None) -> dict[str, Any]:
        return manager.dismiss((body or PortBody()).port)

    @app.get("/api/devices")
    def get_devices(project: str | None = None) -> dict[str, Any]:
        return {"devices": manager.devices(project or None)}

    @app.put("/api/devices/{mac}")
    def put_device(mac: str, response: Response, body: DeviceBody | None = None) -> dict[str, Any]:
        body = body or DeviceBody()
        device, created = manager.put_device(mac, body.project, body.label_value, force=body.force)
        response.status_code = 201 if created else 200
        return device

    @app.delete("/api/devices/{mac}")
    def delete_device(mac: str, project: str | None = None) -> dict[str, Any]:
        # mit project nur diese Kombination austragen, sonst das Gerät ganz
        manager.delete_device(mac, project or None)
        return {"deleted": True}

    # ------------------------------------------------------------------ Projektverwaltung

    @app.get("/api/projects")
    def get_projects() -> dict[str, Any]:
        return {"projects": manager.projects()}

    @app.post("/api/projects", status_code=201)
    def post_project(body: ProjectCreateBody, response: Response) -> dict[str, Any]:
        body.check_take_over()
        if body.id is None:
            return manager.create(body.name, body.port, body.baud)
        project, created = manager.ensure(body.id, body.name, body.port, body.baud)
        if not created:  # mit id: das Projekt gab es schon, unverändert
            response.status_code = 200
        return project

    @app.get("/api/projects/{p}")
    def get_project(p: str) -> dict[str, Any]:
        return manager.get(p).status()

    @app.patch("/api/projects/{p}")
    def patch_project(p: str, body: ProjectPatchBody) -> dict[str, Any]:
        body.check_take_over()
        return manager.update(p, body.name, body.port, body.baud, body.id, clear_port=body.clear_port)

    @app.delete("/api/projects/{p}")
    def delete_project(p: str) -> dict[str, Any]:
        manager.delete(p)
        return {"deleted": True}

    @app.post("/api/projects/{p}/clear")
    def post_clear(p: str) -> dict[str, Any]:
        return manager.clear(p)

    # ------------------------------------------------------------------ Zeilen, Sitzungen

    @app.get("/api/lines")
    def get_lines(
        mon: ProjectDep,
        last: Annotated[int, Query(ge=1, le=10000)] = 100,
        after: int | None = None,
        before: int | None = None,
        since: str | None = None,
        until: str | None = None,
        session: str | None = None,
        level: str | None = None,
        source: Annotated[list[str] | None, Query()] = None,
        grep: str | None = None,
    ) -> dict[str, Any]:
        if grep is not None:
            _compile("grep", grep)
        last_id = store.last_id
        bound = last_id + 1 if before is None else min(before, last_id + 1)
        flt = LineFilter(
            project=mon.project_id,
            after=after,
            before=bound,
            since=_epoch("since", since),
            until=_epoch("until", until),
            session=resolve_session(mon, session),
            levels=_levels(level),
            sources=_sources(source),
            grep=grep,
        )
        lines, truncated = store.query_lines(flt, last)
        return {"lines": lines, "last_id": last_id, "truncated": truncated}

    @app.get("/api/wait")
    async def get_wait(
        mon: ProjectDep,
        pattern: str,
        timeout: Annotated[float, Query(ge=0.1, le=600)] = 10,
        fail: str | None = None,
        fail_on_error: bool = False,
        after: int | None = None,
        level: str | None = None,
        source: Annotated[list[str] | None, Query()] = None,
    ) -> dict[str, Any]:
        pat = _compile("pattern", pattern)
        fail_re = _compile("fail", fail) if fail is not None else None
        pid = mon.project_id
        flt = LineFilter(project=pid, levels=_levels(level), sources=_sources(source) or WAIT_DEFAULT_SOURCES)
        t0 = time.monotonic()
        deadline = t0 + timeout
        result = "timeout"
        hit: dict[str, Any] | None = None

        async with hub.subscription(pid) as sub:
            if not manager.exists(pid):  # zwischen Auflösen und Abonnieren gelöscht
                sub.deleted = True
            start = store.last_id if after is None else after
            cursor = start
            upto = start
            while True:
                sub.event.clear()
                upto = store.last_id
                while cursor < upto and hit is None:
                    batch = await run_in_threadpool(store.scan_lines, flt, cursor, upto, SCAN_BATCH)
                    for line in batch:
                        text = line["text"]
                        if (fail_re is not None and fail_re.search(text)) or (
                            fail_on_error and line["level"] == "error"
                        ):
                            result, hit = "fail", line
                            break
                        if pat.search(text):
                            result, hit = "match", line
                            break
                    cursor = batch[-1]["id"] if len(batch) == SCAN_BATCH else upto
                # Daemon wird beendet bzw. Projekt gelöscht: Antwort timeout
                if hit is not None or hub.closing or sub.deleted:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                with suppress(TimeoutError):
                    await asyncio.wait_for(sub.event.wait(), remaining)

        end_id = hit["id"] if hit is not None else upto
        lines, _ = await run_in_threadpool(
            store.query_lines, LineFilter(project=pid, after=start, before=end_id + 1), WAIT_LINES_MAX
        )
        return {
            "result": result,
            "line": hit,
            "lines": lines,
            "last_id": store.last_id,
            "waited_s": round(time.monotonic() - t0, 3),
        }

    @app.get("/api/sessions")
    def get_sessions(mon: ProjectDep, last: Annotated[int, Query(ge=1, le=1000)] = 20) -> dict[str, Any]:
        return {"sessions": store.list_sessions(mon.project_id, last)}

    @app.get("/api/sessions/{nr}")
    def get_session(mon: ProjectDep, nr: str) -> dict[str, Any]:
        number = resolve_session(mon, nr)
        assert number is not None
        sess = store.get_session(mon.project_id, number)
        if sess is None:
            raise ApiError(404, "not_found", f"session {nr} does not exist")
        return sess

    # ------------------------------------------------------------------ Port, Board

    @app.post("/api/send")
    def post_send(mon: ProjectDep, body: SendBody) -> dict[str, Any]:
        n, line = mon.send(body.text, body.eol, obfuscate=body.obfuscate)
        return {"sent_bytes": n, "line": line}

    @app.post("/api/mark")
    def post_mark(mon: ProjectDep, body: MarkBody) -> dict[str, Any]:
        return {"line": mon.mark(body.text)}

    @app.post("/api/port/release")
    def post_release(project: str | None = None, body: ReleaseBody | None = None) -> dict[str, Any]:
        body = body or ReleaseBody()
        if not project and not body.port:
            raise ApiError(400, "invalid_param", "project (query) or port (body) is missing")
        return manager.release(project or None, body.port or None, body.timeout_s, body.force_flash)

    @app.post("/api/port/acquire")
    def post_acquire(project: str | None = None, body: AcquireBody | None = None) -> dict[str, Any]:
        port = body.port if body is not None else None
        if not project and not port:
            raise ApiError(400, "invalid_param", "project (query) or port (body) is missing")
        return manager.acquire(project or None, port or None)

    @app.post("/api/reset")
    def post_reset(mon: ProjectDep) -> dict[str, Any]:
        return mon.reset()

    # ------------------------------------------------------------------ Daemon-Flash

    @app.post(
        "/api/flash",
        status_code=202,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": _FLASH_BODY_SCHEMA}},
            }
        },
    )
    async def post_flash(request: Request, project: str | None = None) -> dict[str, Any]:
        """Flash an ESP board through the daemon (esptool as a child process); answers at once.

        Query project and/or body port as for POST /api/port/release (flash protection with
        project). Progress: GET /api/flash/{job} or stream messages of type flash.
        """
        raw = await request.body()
        try:
            body = json.loads(raw) if raw.strip() else None
        except ValueError as exc:
            raise ApiError(400, "invalid_param", f"request body is not valid JSON: {exc}") from exc
        # Flash-Schutz kann identifizieren (bis etwa 20 s): im Threadpool
        job = await run_in_threadpool(manager.flash, project or None, body)
        return {"job": job}

    @app.get("/api/flash")
    def get_flash(mon: ProjectDep) -> dict[str, Any]:
        """The project's running flash job, else its last one (null if none)."""
        return {"job": manager.flash_job_of(mon.project_id)}

    @app.get("/api/flash/{job}")
    def get_flash_job(job: str) -> dict[str, Any]:
        """State of a flash job (the daemon keeps the last 20, in memory only)."""
        return manager.flash_job(job)

    @app.post("/api/shutdown")
    async def post_shutdown(body: ShutdownBody | None = None) -> JSONResponse:
        reason = " ".join((body or ShutdownBody()).reason.split()) or SHUTDOWN_DEFAULT_REASON
        content = {"shutting_down": True}
        if app.state.shutting_down:  # läuft schon
            return JSONResponse(content)
        app.state.shutting_down = True
        await run_in_threadpool(manager.announce_shutdown, reason)
        # die Hintergrund-Aufgabe läuft erst, nachdem die Antwort gesendet ist
        return JSONResponse(content, background=BackgroundTask(shutdown_daemon))

    # ------------------------------------------------------------------ WebSocket

    @app.websocket("/api/stream")
    async def stream(ws: WebSocket) -> None:
        await ws.accept()
        qp = ws.query_params
        try:
            mon = _resolve_project(manager, qp.get("project"))
            after = _int_param("after", qp.get("after"))
            grep = qp.get("grep")
            if grep is not None:
                _compile("grep", grep)
            flt = LineFilter(
                project=mon.project_id,
                levels=_levels(qp.get("level")),
                sources=_sources(qp.getlist("source")),
                grep=grep,
            )
        except (ApiError, ProjectError) as exc:
            await ws.send_json({"type": "error", "error": {"code": exc.code, "message": exc.message}})
            await ws.close(code=WS_CLOSE_POLICY)
            return

        pid = mon.project_id

        async def send_lines(cursor: int, upto: int) -> int:
            while cursor < upto:
                batch = await run_in_threadpool(store.scan_lines, flt, cursor, upto, SCAN_BATCH)
                for line in batch:
                    await ws.send_json({"type": "line", "line": line})
                cursor = batch[-1]["id"] if len(batch) == SCAN_BATCH else upto
            return cursor

        async with hub.subscription(pid, keep_events=True) as sub:
            receiver: asyncio.Task[Any] = asyncio.create_task(ws.receive())
            try:
                if not manager.exists(pid):  # zwischen Auflösen und Abonnieren gelöscht
                    sub.push(store.last_id, "project_deleted", {})
                await ws.send_json({"type": "status", "status": mon.status()})
                cursor = store.last_id if after is None else after
                while True:
                    sub.event.clear()
                    # erst die Grenze lesen, dann die Ereignisse holen: jede Zeile bis
                    # ``upto``, die nach einem Ereignis entstand, findet es in ``events``
                    upto = store.last_id
                    for boundary, kind, payload in sub.take():
                        cursor = await send_lines(cursor, boundary)
                        if kind == "status":
                            await ws.send_json({"type": "status", "status": payload})
                        elif kind == "cleared":
                            await ws.send_json({"type": "cleared"})
                        elif kind == "lines_moved":  # nur in Unknown: Zeilen ins Projekt gewandert
                            await ws.send_json({"type": "lines_moved", **payload})
                        elif kind == "flash":  # Daemon-Flash: Start, Fortschritt (gedrosselt), Ende
                            await ws.send_json({"type": "flash", "flash": payload})
                        elif kind == "project_deleted":  # beim Umschlüsseln mit moved_to
                            await ws.send_json({"type": "project_deleted", **payload})
                            await ws.close(code=WS_CLOSE_NORMAL)
                            return
                    cursor = await send_lines(cursor, upto)
                    if hub.closing:  # Daemon wird beendet: Bescheid geben, Verbindung schließen
                        await ws.send_json({"type": "shutdown"})
                        await ws.close(code=WS_CLOSE_GOING_AWAY)
                        break
                    waiter = asyncio.create_task(sub.event.wait())
                    done, _ = await asyncio.wait({waiter, receiver}, return_when=asyncio.FIRST_COMPLETED)
                    if receiver in done:
                        waiter.cancel()
                        msg = receiver.result()
                        if msg.get("type") == "websocket.disconnect":
                            break
                        receiver = asyncio.create_task(ws.receive())  # Client sendet nichts; ignorieren
            except (WebSocketDisconnect, RuntimeError, OSError):  # Client ist weg
                pass
            finally:
                receiver.cancel()

    # ------------------------------------------------------------------ Web-UI

    # no-cache: der Browser fragt bei jedem Laden per ETag nach (kein veraltetes app.js nach Updates)
    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(web_dir / "index.html", headers=_NO_CACHE)

    app.mount("/ui", _NoCacheStaticFiles(directory=web_dir, check_dir=False), name="ui")

    return app
