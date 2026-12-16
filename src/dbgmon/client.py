"""HTTP-Client der CLI für die REST-API des Daemons (Vertrag: docs/spec/spec_rest.md).

Nur Standardbibliothek (``urllib.request``). Verbindungs- und Lese-Timeout sind
getrennt: Der Flash-Hook verlangt 0,5 s Verbindungs-Timeout, die Antwort auf
``release`` kann aber länger dauern (der Daemon antwortet erst nach dem Schließen).
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
from functools import partial
from typing import Any

DEFAULT_URL = "http://127.0.0.1:3333"
URL_ENV = "DBGMON_URL"
URL_OFF = "off"
PROJECT_ENV = "DBGMON_PROJECT"

CONNECT_TIMEOUT_S = 5.0
READ_TIMEOUT_S = 30.0


def daemon_url() -> str:
    """Adresse aus ``DBGMON_URL``, sonst die Standardadresse (ohne abschließenden ``/``)."""
    url = os.environ.get(URL_ENV, "").strip() or DEFAULT_URL
    return url.rstrip("/")


def is_off(url: str) -> bool:
    return url.casefold() == URL_OFF


class ClientError(Exception):
    """Basis aller Client-Fehler."""


class Unreachable(ClientError):
    """Daemon nicht erreichbar (keine Verbindung, Timeout, ``DBGMON_URL=off``)."""


class ApiError(ClientError):
    """HTTP-Fehler mit dem Fehlerformat ``{"error": {"code", "message"}}``.

    ``details`` sind die übrigen Felder des Fehlerobjekts (z. B. ``held_by``).
    """

    def __init__(self, status: int, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


class _Connection(http.client.HTTPConnection):
    """HTTPConnection mit eigenem Verbindungs-Timeout; ``timeout`` gilt danach fürs Lesen."""

    def __init__(self, *args: Any, connect_timeout: float, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._connect_timeout = connect_timeout

    def connect(self) -> None:
        self.sock = socket.create_connection(
            (self.host, self.port), self._connect_timeout, self.source_address
        )
        self.sock.settimeout(self.timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


class _Handler(urllib.request.HTTPHandler):
    def __init__(self, connect_timeout: float):
        super().__init__()
        self._connect_timeout = connect_timeout

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(partial(_Connection, connect_timeout=self._connect_timeout), req)


class Client:
    """Dünner JSON-Client; jede Methode liefert den dekodierten Response-Body."""

    def __init__(self, base_url: str | None = None, connect_timeout: float = CONNECT_TIMEOUT_S):
        self.base_url = (base_url or daemon_url()).rstrip("/")
        self.connect_timeout = connect_timeout
        # ProxyHandler({}): der Daemon lauscht lokal, System-Proxys dürfen nicht dazwischen
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Handler(connect_timeout))

    # ------------------------------------------------------------------ Transport

    def request(
        self,
        method: str,
        path: str,
        query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        timeout: float = READ_TIMEOUT_S,
    ) -> Any:
        return self.request_status(method, path, query, body, timeout)[1]

    def request_status(
        self,
        method: str,
        path: str,
        query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        timeout: float = READ_TIMEOUT_S,
    ) -> tuple[int, Any]:
        """Wie ``request``, liefert aber ``(HTTP-Status, Body)`` (z. B. 200 vs. 201)."""
        if is_off(self.base_url):
            raise Unreachable(f"{URL_ENV}={URL_OFF} — daemon disabled")
        url = self.base_url + path
        qs = _query_string(query or {})
        if qs:
            url += "?" + qs
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                return resp.status, _decode(resp.read())
        except urllib.error.HTTPError as exc:
            raise _api_error(exc) from exc
        except urllib.error.URLError as exc:
            raise Unreachable(f"daemon at {self.base_url} not reachable ({exc.reason})") from exc
        except (TimeoutError, ConnectionError, http.client.HTTPException, OSError) as exc:
            raise Unreachable(f"daemon at {self.base_url} not reachable ({exc})") from exc

    def get(self, path: str, query: dict[str, Any] | None = None, timeout: float = READ_TIMEOUT_S) -> Any:
        return self.request("GET", path, query=query, timeout=timeout)

    def post(
        self,
        path: str,
        body: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        timeout: float = READ_TIMEOUT_S,
    ) -> Any:
        return self.request("POST", path, query=query, body=body, timeout=timeout)

    def patch(self, path: str, body: dict[str, Any], timeout: float = READ_TIMEOUT_S) -> Any:
        return self.request("PATCH", path, body=body, timeout=timeout)

    def put(self, path: str, body: dict[str, Any], timeout: float = READ_TIMEOUT_S) -> tuple[int, Any]:
        """``PUT``; liefert ``(HTTP-Status, Body)`` — 201 angelegt, 200 geändert."""
        return self.request_status("PUT", path, body=body, timeout=timeout)

    def delete(
        self, path: str, query: dict[str, Any] | None = None, timeout: float = READ_TIMEOUT_S
    ) -> Any:
        return self.request("DELETE", path, query=query, timeout=timeout)

    # ------------------------------------------------------------------ WebSocket

    def stream_url(self, query: dict[str, Any]) -> str:
        parts = urllib.parse.urlsplit(self.base_url)
        scheme = "wss" if parts.scheme == "https" else "ws"
        return urllib.parse.urlunsplit(
            (scheme, parts.netloc, parts.path + "/api/stream", _query_string(query), "")
        )


def project_path(ref: str, suffix: str = "") -> str:
    """``/api/projects/{p}`` mit URL-kodierter Projektangabe (Name oder ``id``)."""
    return f"/api/projects/{urllib.parse.quote(ref, safe='')}{suffix}"


def device_path(mac: str) -> str:
    """``/api/devices/{mac}`` mit URL-kodierter MAC (jedes Eingabeformat; prüft der Daemon)."""
    return f"/api/devices/{urllib.parse.quote(mac, safe='')}"


def flash_job_path(job: str) -> str:
    """``/api/flash/{job}`` mit URL-kodierter Job-Kennung."""
    return f"/api/flash/{urllib.parse.quote(job, safe='')}"


def _query_string(query: dict[str, Any]) -> str:
    """Query-String; ``None`` entfällt, Listen werden zu wiederholten Parametern."""
    pairs: list[tuple[str, str]] = []
    for key, value in query.items():
        for item in value if isinstance(value, list | tuple) else [value]:
            if item is None:
                continue
            pairs.append((key, ("true" if item else "false") if isinstance(item, bool) else str(item)))
    return urllib.parse.urlencode(pairs)


def _decode(raw: bytes) -> Any:
    if not raw:
        return None
    return json.loads(raw.decode("utf-8"))


def _api_error(exc: urllib.error.HTTPError) -> ApiError:
    try:
        body = json.loads(exc.read().decode("utf-8"))
        err = body["error"]
        details = {k: v for k, v in err.items() if k not in ("code", "message")}
        return ApiError(exc.code, str(err["code"]), str(err["message"]), details)
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        return ApiError(exc.code, "http_error", f"HTTP {exc.code} {exc.reason}")
