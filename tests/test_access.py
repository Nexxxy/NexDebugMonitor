"""Zugriffsschutz (spec_rest#Allgemeines): ``Host`` und ein vorhandener ``Origin`` müssen
``127.0.0.1``, ``localhost`` oder ``[::1]`` nennen, sonst 403 ``forbidden`` bzw. WebSocket
abgelehnt — für alle Pfade, auch Web-UI, ``/openapi.json`` und ``/docs``."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from starlette.websockets import WebSocketDisconnect

from conftest import LocalClient
from dbgmon import __version__
from dbgmon.projects import ProjectManager
from dbgmon.server import VERSION_HEADER, WS_CLOSE_POLICY, _access_denied, _local_hostname, create_app

ALLOWED_HOSTS = (
    "127.0.0.1",
    "127.0.0.1:3333",
    "localhost",
    "localhost:80",
    "LOCALHOST",
    "LocalHost:3333",
    "[::1]",
    "[::1]:3333",
)
DENIED_HOSTS = (
    "testserver",
    "evil.example",
    "evil.example:3333",
    "127.0.0.1.evil.example",
    "localhost.evil.example:3333",
    "evil.example:127.0.0.1",
    "user@127.0.0.1",
    "127.0.0.1@evil.example",
    "127.0.0.1/x",
    "127.0.0.2",
    "0.0.0.0:3333",
    "localhost.",
    "localhost:",
    "localhost:abc",
    "localhost:123456",
    "::1",
    "::1:3333",
    "[::1",
    "[::1]x",
    "[::1]:",
    "[::2]:3333",
    "[127.0.0.1]",
    "",
)
ALLOWED_ORIGINS = (
    "http://127.0.0.1:3333",
    "http://127.0.0.1",
    "https://localhost",
    "http://localhost:8080",
    "HTTP://LOCALHOST:3333",
    "http://[::1]:3333",
)
DENIED_ORIGINS = (
    "null",
    "http://evil.example",
    "http://evil.example:3333",
    "http://127.0.0.1.evil.example",
    "http://localhost.evil.example:3333",
    "ftp://127.0.0.1",
    "ws://127.0.0.1:3333",
    "file://",
    "127.0.0.1",
    "//127.0.0.1",
    "http://127.0.0.1:3333/path",
    "http://user@127.0.0.1",
    "http://::1",
    "",
)
PATHS = ("/", "/ui/app.js", "/openapi.json", "/docs", "/redoc", "/api/handshake", "/api/status")


@pytest.fixture
def client(manager: ProjectManager):
    manager.create("a")
    with LocalClient(create_app(manager)) as c:
        yield c


def _assert_forbidden(resp) -> None:
    assert resp.status_code == 403, resp.text
    assert resp.headers[VERSION_HEADER] == __version__
    assert resp.headers["content-type"].startswith("application/json")
    body = resp.json()
    assert list(body) == ["error"]
    assert set(body["error"]) == {"code", "message"}
    assert body["error"]["code"] == "forbidden" and body["error"]["message"]


# ---------------------------------------------------------------- Hostname-Prüfung


@pytest.mark.parametrize("host", ALLOWED_HOSTS)
def test_local_hostname_allowed(host: str) -> None:
    assert _local_hostname(host)


@pytest.mark.parametrize("host", DENIED_HOSTS)
def test_local_hostname_denied(host: str) -> None:
    assert not _local_hostname(host)


def test_missing_or_duplicate_host_is_denied() -> None:
    assert _access_denied({"headers": []}) is not None
    assert _access_denied({"headers": [(b"host", b"127.0.0.1"), (b"host", b"127.0.0.1")]}) is not None
    two_origins = [(b"host", b"127.0.0.1"), (b"origin", b"http://127.0.0.1"), (b"origin", b"http://127.0.0.1")]
    assert _access_denied({"headers": two_origins}) is not None
    assert _access_denied({"headers": [(b"host", b"127.0.0.1:3333")]}) is None


# ---------------------------------------------------------------- HTTP


def test_default_client_host_is_allowed(client) -> None:
    resp = client.get("/api/status")
    assert resp.status_code == 200 and resp.headers[VERSION_HEADER] == __version__


@pytest.mark.parametrize("host", ALLOWED_HOSTS)
def test_http_allowed_host(client, host: str) -> None:
    assert client.get("/api/status", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("host", [h for h in DENIED_HOSTS if h])
def test_http_denied_host(client, host: str) -> None:
    _assert_forbidden(client.get("/api/status", headers={"host": host}))


@pytest.mark.parametrize("origin", ALLOWED_ORIGINS)
def test_http_allowed_origin(client, origin: str) -> None:
    assert client.get("/api/status", headers={"origin": origin}).status_code == 200


@pytest.mark.parametrize("origin", DENIED_ORIGINS)
def test_http_denied_origin(client, origin: str) -> None:
    _assert_forbidden(client.get("/api/status", headers={"origin": origin}))


@pytest.mark.parametrize("path", PATHS)
def test_all_paths_are_protected(client, path: str) -> None:
    assert client.get(path).status_code == 200
    _assert_forbidden(client.get(path, headers={"host": "evil.example:3333"}))
    _assert_forbidden(client.get(path, headers={"origin": "http://evil.example"}))


def test_unknown_path_is_forbidden_before_not_found(client) -> None:
    _assert_forbidden(client.get("/nope", headers={"host": "evil.example"}))


def test_forbidden_request_has_no_effect(client) -> None:
    """Eine fremde Webseite kann den Daemon nicht beenden und kein Projekt anlegen."""
    _assert_forbidden(client.post("/api/shutdown", json={}, headers={"origin": "http://evil.example"}))
    _assert_forbidden(client.post("/api/projects", json={"name": "x"}, headers={"origin": "null"}))
    assert client.app.state.shutting_down is False
    names = [p["name"] for p in client.get("/api/projects").json()["projects"]]
    assert "x" not in names


def _raw_http(app: Any, headers: list[tuple[bytes, bytes]]) -> list[dict[str, Any]]:
    """Eine HTTP-Anfrage direkt per ASGI (ohne httpx, das immer einen Host-Header setzt)."""
    sent: list[dict[str, Any]] = []
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": "/api/status", "raw_path": b"/api/status", "root_path": "",
        "query_string": b"", "headers": headers, "server": ("127.0.0.1", 3333),
        "client": ("127.0.0.1", 50000),
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent


@pytest.mark.parametrize(
    "headers",
    [[], [(b"host", b"127.0.0.1"), (b"host", b"evil.example")]],
    ids=["missing", "duplicate"],
)
def test_http_missing_or_duplicate_host(manager: ProjectManager, headers) -> None:
    sent = _raw_http(create_app(manager), headers)
    start = sent[0]
    assert start["type"] == "http.response.start" and start["status"] == 403
    resp_headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
    assert resp_headers[VERSION_HEADER.lower()] == __version__
    assert b'"forbidden"' in b"".join(m.get("body", b"") for m in sent[1:])


# ---------------------------------------------------------------- WebSocket


def test_websocket_allowed(client) -> None:
    with client.websocket_connect("/api/stream?project=a", headers={"origin": "http://127.0.0.1:3333"}) as ws:
        assert ws.receive_json()["type"] == "status"
    with client.websocket_connect("ws://localhost:3333/api/stream?project=a") as ws:
        assert ws.receive_json()["type"] == "status"


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1.evil.example:3333", "testserver"])
def test_websocket_denied_host(client, host: str) -> None:
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(f"ws://{host}/api/stream?project=a"):
        pass
    assert exc.value.code == WS_CLOSE_POLICY


@pytest.mark.parametrize("origin", ["null", "http://evil.example", "http://localhost.evil.example:3333"])
def test_websocket_denied_origin(client, origin: str) -> None:
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(
        "/api/stream?project=a", headers={"origin": origin}
    ):
        pass
    assert exc.value.code == WS_CLOSE_POLICY
