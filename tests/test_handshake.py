"""Handshake (``GET /api/handshake``), Versionsvergleich und Versions-Header.

Die App-Version (``__version__``) ist zugleich die Vertragsversion; der Client gibt die
Version an, die er kennt (``MAJOR.MINOR.PATCH``), und erfährt, ob sie sich geändert hat.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import FakeFactory, LocalClient, make_manager
from dbgmon import __version__
from dbgmon.apiinfo import REPO_ROOT, compare, docs_paths, handshake, parse_version
from dbgmon.server import VERSION_HEADER, create_app
from dbgmon.store import Store

ROOT = Path(__file__).resolve().parents[1]
ARABIC_DIGITS = "١.٠.٠"  # Unicode-Ziffern: nur ASCII-Ziffern gelten


@pytest.fixture
def client(store: Store, factory: FakeFactory):
    manager = make_manager(store, factory)
    with LocalClient(create_app(manager), raise_server_exceptions=False) as c:
        yield c


def _assert_headers(resp) -> None:
    assert resp.headers[VERSION_HEADER] == __version__
    assert "X-Dbgmon-Api-Version" not in resp.headers


def _known_versions() -> tuple[str, str, str]:
    """(gleich, nur PATCH verschieden, MAJOR verschieden) relativ zu ``__version__``."""
    major, minor, patch = parse_version(__version__)
    return __version__, f"{major}.{minor}.{patch + 1}", f"{major + 1}.{minor}.{patch}"


# ---------------------------------------------------------------- Format, Vergleich


def test_app_version_format() -> None:
    assert parse_version(__version__)


def test_parse_version() -> None:
    assert parse_version("0.2.0") == (0, 2, 0)
    assert parse_version("10.02.300") == (10, 2, 300)


@pytest.mark.parametrize(
    "value",
    [
        "1", "1.0", "1.0.0.0", "v1.0.0", "1.0.0\n", "", " 1.0.0", "1.0.0 ",
        "1.a.0", "1.0.0-rc1", "1,0,0", ARABIC_DIGITS,
    ],
)
def test_parse_version_rejects(value: str) -> None:
    with pytest.raises(ValueError, match="MAJOR.MINOR.PATCH"):
        parse_version(value)


@pytest.mark.parametrize(
    ("server", "client", "changed", "breaking"),
    [
        ("0.2.0", "0.2.0", False, False),
        ("0.2.0", "0.02.00", False, False),  # Vergleich als Zahlentripel
        ("0.2.1", "0.2.0", True, False),  # nur PATCH
        ("0.2.0", "0.2.1", True, False),
        ("0.3.0", "0.2.0", True, True),  # vor 1.0: MINOR ist inkompatibel
        ("0.2.0", "0.3.0", True, True),
        ("1.3.0", "1.2.0", True, False),  # ab 1.0: MINOR ist kompatibel
        ("1.2.0", "1.2.5", True, False),
        ("2.0.0", "1.9.9", True, True),  # MAJOR verschieden
        ("1.0.0", "0.9.0", True, True),
        ("0.9.0", "1.0.0", True, True),
    ],
)
def test_compare(server: str, client: str, changed: bool, breaking: bool) -> None:
    assert compare(server, client) == (changed, breaking)


def test_compare_without_client() -> None:
    assert compare("0.2.0", None) == (None, None)


def test_compare_tolerates_odd_server_version() -> None:
    """Server-Version wird auf ihren ersten drei Zahlen verglichen; ohne sie: geändert, inkompatibel."""
    assert compare("0.2.0.dev1", "0.2.0") == (False, False)
    assert compare("0.2.0rc1", "0.2.1") == (True, False)
    assert compare("unknown", "0.2.0") == (True, True)
    assert compare("1.0", "1.0.0") == (True, True)


def test_handshake_function() -> None:
    docs = {"root": None}
    assert handshake(None, docs, "0.2.0") == {
        "service": "debugMonitor",
        "version": "0.2.0",
        "client_version": None,
        "spec_changed": None,
        "breaking": None,
        "project": None,
        "docs": docs,
    }
    body = handshake("0.1.0", docs, "0.2.0")
    assert body["client_version"] == "0.1.0" and body["spec_changed"] is True and body["breaking"] is True
    assert handshake(None, docs, "0.2.0", {"id": "x"})["project"] == {"id": "x"}


# ---------------------------------------------------------------- GET /api/handshake


def test_handshake_without_parameter(client: TestClient) -> None:
    resp = client.get("/api/handshake")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "service": "debugMonitor",
        "version": __version__,
        "client_version": None,
        "spec_changed": None,
        "breaking": None,
        "project": None,
        "docs": body["docs"],
    }
    _assert_headers(resp)


def test_handshake_with_project(store: Store, factory: FakeFactory) -> None:
    """``project`` liefert das ``Project``-Objekt mit ``board``/``board_owner``/``devices``."""
    manager = make_manager(store, factory)
    manager.create("fw", "COM3")
    manager.create("other")
    with LocalClient(create_app(manager)) as c:
        body = c.get("/api/handshake", params={"project": "FW", "version": __version__}).json()
        assert list(body) == [
            "service", "version", "client_version", "spec_changed", "breaking", "project", "docs",
        ]
        assert body["spec_changed"] is False
        project = body["project"]
        assert project["name"] == "fw" and project["board"] == "unknown" and project["board_owner"] is None
        assert project["devices"] == []
        assert c.get("/api/handshake", params={"project": "other"}).json()["project"]["board"] is None
        resp = c.get("/api/handshake", params={"project": "nope"})
        assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"
        # Version wird zuerst geprüft
        resp = c.get("/api/handshake", params={"project": "nope", "version": "1"})
        assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_param"


@pytest.mark.parametrize(
    ("which", "changed", "breaking"), [(0, False, False), (1, True, False), (2, True, True)]
)
def test_handshake_with_version(client: TestClient, which: int, changed: bool, breaking: bool) -> None:
    given = _known_versions()[which]
    resp = client.get("/api/handshake", params={"version": given})
    assert resp.status_code == 200
    body = resp.json()
    assert body["version"] == __version__
    assert body["client_version"] == given
    assert body["spec_changed"] is changed
    assert body["breaking"] is breaking


@pytest.mark.parametrize(
    "value", ["1.0", "1", "1.0.0.0", "v1.0.0", "a.b.c", "", "1.0.0 ", "1.0.0-rc1", ARABIC_DIGITS]
)
def test_handshake_invalid_version(client: TestClient, value: str) -> None:
    resp = client.get("/api/handshake", params={"version": value})
    assert resp.status_code == 400, resp.text
    assert set(resp.json()) == {"error"}
    assert resp.json()["error"]["code"] == "invalid_param"
    assert "MAJOR.MINOR.PATCH" in resp.json()["error"]["message"]
    _assert_headers(resp)


def test_handshake_old_parameter_is_ignored(client: TestClient) -> None:
    """``api_version`` gibt es nicht mehr; unbekannte Query-Parameter ändern nichts."""
    body = client.get("/api/handshake", params={"api_version": "1.0"}).json()
    assert body["client_version"] is None and body["spec_changed"] is None


def test_handshake_docs_paths(client: TestClient) -> None:
    docs = client.get("/api/handshake").json()["docs"]
    assert list(docs) == ["root", "entry", "rest", "cli", "protocol", "lib", "lib_spec", "openapi"]
    assert docs["openapi"] == "/openapi.json"
    assert REPO_ROOT == ROOT
    assert Path(docs["root"]) == ROOT and Path(docs["root"]).is_absolute()
    expected = {
        "rest": ("spec", "spec_rest.md"),
        "cli": ("spec", "spec_cli.md"),
        "protocol": ("spec", "spec_protokoll.md"),
    }
    for key, parts in expected.items():
        assert Path(docs[key]) == ROOT / "docs" / Path(*parts) and Path(docs[key]).is_file()
    # Einstieg für fremde Projekte: Pfad, falls vorhanden
    entry = ROOT / "docs" / "howto" / "howto_api.md"
    assert docs["entry"] == (str(entry) if entry.is_file() else None)
    # Lib-Referenz (Verzeichnis) und ihre Spec
    assert Path(docs["lib"]) == ROOT / "lib" / "NexLogMonitor" and Path(docs["lib"]).is_dir()
    assert Path(docs["lib"]).is_absolute() and (Path(docs["lib"]) / "CORE.sha256").is_file()
    lib_spec = Path(docs["lib_spec"])
    assert lib_spec == ROOT / "docs" / "spec" / "spec_lib.md" and lib_spec.is_file()


def test_docs_paths_without_docs(tmp_path: Path) -> None:
    assert docs_paths(tmp_path) == {
        "root": None, "entry": None, "rest": None, "cli": None, "protocol": None,
        "lib": None, "lib_spec": None, "openapi": "/openapi.json",
    }
    (tmp_path / "docs" / "spec").mkdir(parents=True)
    (tmp_path / "docs" / "spec" / "spec_rest.md").write_text("x", encoding="utf-8")
    docs = docs_paths(tmp_path)
    assert docs["root"] == str(tmp_path) and docs["rest"] == str(tmp_path / "docs" / "spec" / "spec_rest.md")
    assert docs["entry"] is None and docs["cli"] is None and docs["protocol"] is None
    assert docs["lib"] is None and docs["lib_spec"] is None


def test_docs_paths_lib(tmp_path: Path) -> None:
    """``lib`` hängt nur am Verzeichnis ``lib/NexLogMonitor`` (auch ohne ``docs/``),
    ``lib_spec`` an der Note."""
    (tmp_path / "lib" / "NexLogMonitor").mkdir(parents=True)
    docs = docs_paths(tmp_path)
    assert docs["root"] is None and docs["lib"] == str(tmp_path / "lib" / "NexLogMonitor")
    assert docs["lib_spec"] is None
    (tmp_path / "docs" / "spec").mkdir(parents=True)
    (tmp_path / "docs" / "spec" / "spec_lib.md").write_text("x", encoding="utf-8")
    assert docs_paths(tmp_path)["lib_spec"] == str(tmp_path / "docs" / "spec" / "spec_lib.md")
    # eine Datei statt des Verzeichnisses zählt nicht
    other = tmp_path / "other"
    (other / "lib").mkdir(parents=True)
    (other / "lib" / "NexLogMonitor").write_text("x", encoding="utf-8")
    assert docs_paths(other)["lib"] is None


# ---------------------------------------------------------------- Header, Status


def test_headers_on_normal_response(client: TestClient) -> None:
    resp = client.get("/api/projects")
    assert resp.status_code == 200
    _assert_headers(resp)
    resp = client.get("/")  # Web-UI
    assert resp.status_code == 200
    _assert_headers(resp)


def test_headers_on_error_responses(client: TestClient) -> None:
    resp = client.get("/api/nope")
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"
    _assert_headers(resp)
    resp = client.get("/api/lines")  # project fehlt
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_param"
    _assert_headers(resp)
    resp = client.get("/api/projects/nope")
    assert resp.status_code == 404
    _assert_headers(resp)
    resp = client.delete("/api/status")  # 405
    assert resp.status_code == 405
    _assert_headers(resp)


def test_headers_on_internal_error(client: TestClient, monkeypatch) -> None:
    """500 aus dem Exception-Handler (``ServerErrorMiddleware``) trägt den Header ebenfalls."""
    manager = client.app.state.manager

    def boom() -> list:
        raise RuntimeError("kaputt")

    monkeypatch.setattr(manager, "projects", boom)
    resp = client.get("/api/projects")
    assert resp.status_code == 500 and resp.json()["error"]["code"] == "internal"
    _assert_headers(resp)


def test_headers_on_openapi_and_docs(client: TestClient) -> None:
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    _assert_headers(resp)
    info = resp.json()["info"]
    assert info["version"] == __version__
    assert "howto_api.md" in info["description"] and "/api/handshake?version=" in info["description"]
    assert "spec_rest.md" in info["description"]
    params = resp.json()["paths"]["/api/handshake"]["get"]["parameters"]
    assert [p["name"] for p in params] == ["version", "project"]
    _assert_headers(client.get("/docs"))


def test_status_has_no_api_version(client: TestClient) -> None:
    body = client.get("/api/status").json()
    assert set(body) == {"version", "projects", "connections"} and body["version"] == __version__
    assert [p["name"] for p in body["projects"]] == ["Unknown"]  # nur das System-Projekt
