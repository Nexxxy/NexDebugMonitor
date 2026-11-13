"""FastAPI-App: REST-Endpunkte, ``/api/wait`` (Long-Poll), ``WS /api/stream``, Web-UI.

Vertrag: docs/spec/spec_rest.md. Ereignisse aus dem Lese-Thread gelangen über
``loop.call_soon_threadsafe`` in die asyncio-Welt (``Hub``). Wartende (``wait``,
WebSocket) werden nur geweckt und lesen die neuen Zeilen dann aus dem Store — so ist
die Reihenfolge immer die der ``id`` und es geht nichts verloren.

Beenden (``POST /api/shutdown``): system-Zeile schreiben, antworten, danach als
Hintergrund-Aufgabe der Antwort ``Hub.close()`` (offene ``wait`` enden mit
``timeout``, WebSocket-Clients bekommen ``{"type": "shutdown"}`` und werden
geschlossen), kurz auf das Ende dieser Wartenden warten, Monitor stoppen (Port zu)
und zuletzt ``on_shutdown`` aufrufen — ``dbgmon serve`` beendet damit uvicorn; den
Store schließt ``serve`` nach dem Ende von uvicorn.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from serial.tools import list_ports
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .link import LinkError
from .monitor import Monitor
from .parser import ALL_LEVELS, levels_at_least
from .store import SOURCES, LineFilter, epoch_of

WEB_DIR = Path(__file__).parent / "web"
SCAN_BATCH = 1000
WAIT_LINES_MAX = 10000
WAIT_DEFAULT_SOURCES = ("device", "host")
SHUTDOWN_DEFAULT_REASON = "API"
SHUTDOWN_DRAIN_S = 3.0  # so lange auf das Ende offener wait-/WebSocket-Aufrufe warten
WS_CLOSE_GOING_AWAY = 1001

log = logging.getLogger(__name__)

ShutdownHook = Callable[[], None]

_LINK_ERROR_STATUS = {"port_not_connected": 409, "no_port_configured": 409, "internal": 500}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


# ---------------------------------------------------------------------- Hub


class Subscriber:
    def __init__(self) -> None:
        self.event = asyncio.Event()
        self.statuses: deque[dict[str, Any]] = deque(maxlen=100)


class Hub:
    """Brücke vom Lese-Thread in die Event-Loop."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: set[Subscriber] = set()
        self.closing = False  # Daemon wird beendet: Wartende sollen aufhören

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def detach(self) -> None:
        self._loop = None

    def close(self) -> None:
        """Alle Wartenden wecken; sie sehen ``closing`` und beenden sich (nur im Loop-Thread)."""
        self.closing = True
        for sub in self._subs:
            sub.event.set()

    async def drained(self, timeout: float) -> bool:
        """Wartet, bis keine Subscription mehr offen ist; ``False`` nach Ablauf von ``timeout``."""
        deadline = time.monotonic() + timeout
        while self._subs:
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.02)
        return True

    def publish_threadsafe(self, kind: str, payload: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None:
            return
        with suppress(RuntimeError):  # Loop bereits geschlossen
            loop.call_soon_threadsafe(self._dispatch, kind, payload)

    def _dispatch(self, kind: str, payload: dict[str, Any]) -> None:
        for sub in self._subs:
            if kind == "status":
                sub.statuses.append(payload)
            sub.event.set()

    @asynccontextmanager
    async def subscription(self) -> AsyncIterator[Subscriber]:
        sub = Subscriber()
        self._subs.add(sub)
        try:
            yield sub
        finally:
            self._subs.discard(sub)


# ---------------------------------------------------------------------- Request-Bodies


class ConfigBody(BaseModel):
    port: Annotated[str, Field(min_length=1)] | None = None
    baud: Annotated[int, Field(gt=0)] | None = None


class SendBody(BaseModel):
    text: str
    eol: str = "\r\n"


class MarkBody(BaseModel):
    text: str


class ReleaseBody(BaseModel):
    timeout_s: Annotated[float, Field(ge=1, le=3600)] = 120
    port: str | None = None


class ShutdownBody(BaseModel):
    reason: str = SHUTDOWN_DEFAULT_REASON


# ---------------------------------------------------------------------- Parameter-Hilfen


def _compile(name: str, value: str) -> re.Pattern[str]:
    try:
        return re.compile(value)
    except re.error as exc:
        raise ApiError(400, "invalid_param", f"ungültige Regex in {name}: {exc}") from exc


def _levels(level: str | None) -> tuple[str, ...] | None:
    if level is None:
        return None
    if level not in ALL_LEVELS:
        raise ApiError(400, "invalid_param", f"level muss einer von {', '.join(ALL_LEVELS)} sein")
    return levels_at_least(level)


def _sources(source: list[str] | None) -> tuple[str, ...] | None:
    if not source:
        return None
    for s in source:
        if s not in SOURCES:
            raise ApiError(400, "invalid_param", f"source muss einer von {', '.join(SOURCES)} sein")
    return tuple(dict.fromkeys(source))


def _epoch(name: str, value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return epoch_of(value)
    except ValueError as exc:
        raise ApiError(400, "invalid_param", f"{name} ist kein ISO-8601-Zeitpunkt: {value}") from exc


def _int_param(name: str, value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise ApiError(400, "invalid_param", f"{name} muss eine Ganzzahl sein") from exc


def _validation_message(exc: RequestValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", ()) if x not in ("query", "body", "path"))
        msg = err.get("msg", "ungültig")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts) or "ungültige Parameter"


# ---------------------------------------------------------------------- App


def create_app(
    monitor: Monitor, web_dir: Path = WEB_DIR, on_shutdown: ShutdownHook | None = None
) -> FastAPI:
    """App bauen; ``on_shutdown`` beendet nach ``POST /api/shutdown`` den HTTP-Server.

    ``on_shutdown`` wird im Event-Loop aufgerufen, nachdem die Antwort gesendet, alle
    Wartenden beendet und der Monitor gestoppt ist (``dbgmon serve``: uvicorn
    ``should_exit``). Ohne Hook bleibt der HTTP-Server stehen (Tests).
    """
    hub = Hub()
    store = monitor.store

    async def shutdown_daemon() -> None:
        hub.close()
        if not await hub.drained(SHUTDOWN_DRAIN_S):
            log.warning("Beenden: offene wait-/WebSocket-Aufrufe enden nicht rechtzeitig")
        await run_in_threadpool(monitor.stop)
        if on_shutdown is not None:
            on_shutdown()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        hub.attach(asyncio.get_running_loop())
        monitor.add_listener(hub.publish_threadsafe)
        await run_in_threadpool(monitor.start)
        try:
            yield
        finally:
            monitor.remove_listener(hub.publish_threadsafe)
            hub.detach()
            await run_in_threadpool(monitor.stop)

    app = FastAPI(title="debugMonitor", version=monitor.status()["version"], lifespan=lifespan)
    app.state.monitor = monitor
    app.state.hub = hub
    app.state.shutting_down = False

    # ------------------------------------------------------------------ Fehler

    @app.exception_handler(ApiError)
    async def _api_error(_req: Request, exc: ApiError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message)

    @app.exception_handler(LinkError)
    async def _link_error(_req: Request, exc: LinkError) -> JSONResponse:
        return _error(_LINK_ERROR_STATUS.get(exc.code, 500), exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_req: Request, exc: RequestValidationError) -> JSONResponse:
        return _error(400, "invalid_param", _validation_message(exc))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_req: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            code, msg = "not_found", "unbekannter Pfad"
        elif exc.status_code >= 500:
            code, msg = "internal", str(exc.detail)
        else:
            code, msg = "invalid_param", str(exc.detail)
        return _error(exc.status_code, code, msg)

    @app.exception_handler(Exception)
    async def _internal(_req: Request, exc: Exception) -> JSONResponse:
        return _error(500, "internal", f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ Hilfen

    def resolve_session(value: str | None) -> int | None:
        if value is None:
            return None
        if value == "current":
            nr = store.current_session
            if nr is None:
                raise ApiError(404, "not_found", "es gibt noch keine Sitzung")
            return nr
        nr = _int_param("session", value)
        if nr is None or store.get_session(nr) is None:
            raise ApiError(404, "not_found", f"Sitzung {value} gibt es nicht")
        return nr

    # ------------------------------------------------------------------ REST

    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        return monitor.status()

    @app.get("/api/ports")
    def get_ports() -> dict[str, Any]:
        open_port = monitor.open_port
        ports = []
        for p in sorted(list_ports.comports(), key=lambda p: p.device):
            ports.append(
                {
                    "port": p.device,
                    "description": p.description,
                    "hwid": p.hwid,
                    "in_use": open_port is not None and p.device.casefold() == open_port.casefold(),
                }
            )
        return {"ports": ports}

    @app.put("/api/config")
    def put_config(body: ConfigBody) -> dict[str, Any]:
        return monitor.configure(body.port, body.baud)

    @app.get("/api/lines")
    def get_lines(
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
            after=after,
            before=bound,
            since=_epoch("since", since),
            until=_epoch("until", until),
            session=resolve_session(session),
            levels=_levels(level),
            sources=_sources(source),
            grep=grep,
        )
        lines, truncated = store.query_lines(flt, last)
        return {"lines": lines, "last_id": last_id, "truncated": truncated}

    @app.get("/api/wait")
    async def get_wait(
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
        flt = LineFilter(levels=_levels(level), sources=_sources(source) or WAIT_DEFAULT_SOURCES)
        t0 = time.monotonic()
        deadline = t0 + timeout
        result = "timeout"
        hit: dict[str, Any] | None = None

        async with hub.subscription() as sub:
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
                if hit is not None or hub.closing:  # Daemon wird beendet: Antwort timeout
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                with suppress(TimeoutError):
                    await asyncio.wait_for(sub.event.wait(), remaining)

        end_id = hit["id"] if hit is not None else upto
        lines, _ = await run_in_threadpool(
            store.query_lines, LineFilter(after=start, before=end_id + 1), WAIT_LINES_MAX
        )
        return {
            "result": result,
            "line": hit,
            "lines": lines,
            "last_id": store.last_id,
            "waited_s": round(time.monotonic() - t0, 3),
        }

    @app.get("/api/sessions")
    def get_sessions(last: Annotated[int, Query(ge=1, le=1000)] = 20) -> dict[str, Any]:
        return {"sessions": store.list_sessions(last)}

    @app.get("/api/sessions/{nr}")
    def get_session(nr: str) -> dict[str, Any]:
        number = resolve_session(nr)
        assert number is not None
        sess = store.get_session(number)
        if sess is None:
            raise ApiError(404, "not_found", f"Sitzung {nr} gibt es nicht")
        return sess

    @app.post("/api/send")
    def post_send(body: SendBody) -> dict[str, Any]:
        n, line = monitor.send(body.text, body.eol)
        return {"sent_bytes": n, "line": line}

    @app.post("/api/mark")
    def post_mark(body: MarkBody) -> dict[str, Any]:
        return {"line": monitor.mark(body.text)}

    @app.post("/api/port/release")
    def post_release(body: ReleaseBody | None = None) -> dict[str, Any]:
        body = body or ReleaseBody()
        released = monitor.release(body.timeout_s, body.port)
        return {"released": released, "status": monitor.status()}

    @app.post("/api/port/acquire")
    def post_acquire() -> dict[str, Any]:
        return monitor.acquire()

    @app.post("/api/reset")
    def post_reset() -> dict[str, Any]:
        return monitor.reset()

    @app.post("/api/shutdown")
    async def post_shutdown(body: ShutdownBody | None = None) -> JSONResponse:
        reason = " ".join((body or ShutdownBody()).reason.split()) or SHUTDOWN_DEFAULT_REASON
        content = {"shutting_down": True}
        if app.state.shutting_down:  # läuft schon
            return JSONResponse(content)
        app.state.shutting_down = True
        await run_in_threadpool(monitor.announce_shutdown, reason)
        # die Hintergrund-Aufgabe läuft erst, nachdem die Antwort gesendet ist
        return JSONResponse(content, background=BackgroundTask(shutdown_daemon))

    # ------------------------------------------------------------------ WebSocket

    @app.websocket("/api/stream")
    async def stream(ws: WebSocket) -> None:
        await ws.accept()
        qp = ws.query_params
        try:
            after = _int_param("after", qp.get("after"))
            grep = qp.get("grep")
            if grep is not None:
                _compile("grep", grep)
            flt = LineFilter(
                levels=_levels(qp.get("level")), sources=_sources(qp.getlist("source")), grep=grep
            )
        except ApiError as exc:
            await ws.send_json({"type": "error", "error": {"code": exc.code, "message": exc.message}})
            await ws.close(code=1008)
            return

        async with hub.subscription() as sub:
            receiver: asyncio.Task[Any] = asyncio.create_task(ws.receive())
            try:
                await ws.send_json({"type": "status", "status": monitor.status()})
                cursor = store.last_id if after is None else after
                while True:
                    sub.event.clear()
                    upto = store.last_id
                    while cursor < upto:
                        batch = await run_in_threadpool(store.scan_lines, flt, cursor, upto, SCAN_BATCH)
                        for line in batch:
                            await ws.send_json({"type": "line", "line": line})
                        cursor = batch[-1]["id"] if len(batch) == SCAN_BATCH else upto
                    while sub.statuses:
                        await ws.send_json({"type": "status", "status": sub.statuses.popleft()})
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

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(web_dir / "index.html")

    app.mount("/ui", StaticFiles(directory=web_dir, check_dir=False), name="ui")

    return app
