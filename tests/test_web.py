"""Web-UI: ``GET /`` und die statischen Dateien unter ``/ui/…`` werden ausgeliefert."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from conftest import FakeFactory
from dbgmon.monitor import Monitor
from dbgmon.server import WEB_DIR, create_app
from dbgmon.store import Store


@pytest.fixture
def client(store: Store, factory: FakeFactory):
    monitor = Monitor(store, port=None, serial_factory=factory, retry_interval=0.05)
    with TestClient(create_app(monitor)) as c:
        yield c


def _assets(html: str) -> list[str]:
    return re.findall(r'(?:src|href)="(/ui/[^"]+)"', html)


def test_index_is_html(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "<title>debugMonitor</title>" in resp.text


def test_index_references_local_assets_only(client: TestClient) -> None:
    html = client.get("/").text
    assets = _assets(html)
    assert "/ui/app.js" in assets and "/ui/style.css" in assets
    # offline lauffähig: keine externen Ressourcen
    assert not re.search(r'(?:src|href)="(?:https?:)?//', html)


@pytest.mark.parametrize(
    ("path", "mime"),
    [
        ("/ui/app.js", "javascript"),
        ("/ui/style.css", "text/css"),
        ("/ui/index.html", "text/html"),
    ],
)
def test_static_files(client: TestClient, path: str, mime: str) -> None:
    resp = client.get(path)
    assert resp.status_code == 200
    assert mime in resp.headers["content-type"]
    assert resp.content


def test_all_referenced_assets_exist(client: TestClient) -> None:
    for path in _assets(client.get("/").text):
        assert client.get(path).status_code == 200, path


def test_unknown_asset_is_404(client: TestClient) -> None:
    resp = client.get("/ui/gibt-es-nicht.js")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


def test_index_has_shutdown_controls(client: TestClient) -> None:
    html = client.get("/").text
    assert 'id="btn-shutdown"' in html and "Daemon beenden" in html
    assert 'id="daemon-down"' in html and 'id="btn-reconnect"' in html
    assert "./run.sh" in html


def test_app_js_handles_shutdown() -> None:
    source = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "'/api/shutdown'" in source and "reason: 'Web-UI'" in source
    assert "msg.type === 'shutdown'" in source  # WebSocket-Nachricht beendet die Live-Ansicht
    assert "window.confirm(SHUTDOWN_CONFIRM)" in source
    assert "Neustart mit ./run.sh" in source
    assert "'/api/status'" in source  # „Erneut verbinden“ prüft den Status


def test_app_js_uses_no_inner_html() -> None:
    # Log-Text kann beliebige Zeichen enthalten – nur textContent verwenden.
    source = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source
    assert "insertAdjacentHTML" not in source
