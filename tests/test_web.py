"""Web-UI: ``GET /`` und die statischen Dateien unter ``/ui/…`` werden ausgeliefert.

Die UI ist statisches HTML/JS ohne Build-Schritt; geprüft werden Auslieferung, Struktur
von ``index.html`` und ``app.js`` (Projekt-Auswahl, Clear, Dialog, API-Pfade), die
JS-Syntax (``node --check``, falls node vorhanden) und dass die Aufrufe, die ``app.js``
macht, gegen den Daemon so funktionieren.
"""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from conftest import FakeFactory, wait_until
from dbgmon.projects import ProjectManager
from dbgmon.server import WEB_DIR, create_app

APP_JS = WEB_DIR / "app.js"

# projektbezogene Endpunkte: app.js ruft sie nur über pq(…) mit ?project=<id> auf
PROJECT_SCOPED = (
    "/api/lines",
    "/api/sessions",
    "/api/stream",
    "/api/send",
    "/api/mark",
    "/api/port/release",
    "/api/port/acquire",
    "/api/reset",
)


@pytest.fixture
def client(manager: ProjectManager):
    with TestClient(create_app(manager)) as c:
        yield c


@pytest.fixture
def two(manager: ProjectManager, factory: FakeFactory):
    """Zwei Projekte mit Fake-Serial, laufende App."""
    a = manager.create("a", "COM3")
    b = manager.create("b", "COM4")
    with TestClient(create_app(manager)) as c:
        wait_until(lambda: len(factory.opened) == 2)
        yield c, a["id"], b["id"], factory


def _assets(html: str) -> list[str]:
    return re.findall(r'(?:src|href)="(/ui/[^"]+)"', html)


def _app_js() -> str:
    return APP_JS.read_text(encoding="utf-8")


def _app_js_code() -> str:
    """app.js ohne Kommentare (Block- und Zeilenkommentare nach Leerraum)."""
    code = re.sub(r"/\*.*?\*/", "", _app_js(), flags=re.S)
    return re.sub(r"(?<=\s)//[^\n]*", "", code)


# ---------------------------------------------------------------- Auslieferung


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


@pytest.mark.parametrize("path", ["/", "/ui/app.js", "/ui/style.css"])
def test_ui_is_served_with_no_cache(client: TestClient, path: str) -> None:
    # sonst nutzt der Browser nach einem Update ein veraltetes app.js
    assert client.get(path).headers["cache-control"] == "no-cache"


def test_all_referenced_assets_exist(client: TestClient) -> None:
    for path in _assets(client.get("/").text):
        assert client.get(path).status_code == 200, path


def test_unknown_asset_is_404(client: TestClient) -> None:
    resp = client.get("/ui/gibt-es-nicht.js")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


# ---------------------------------------------------------------- Struktur index.html


def test_index_has_shutdown_controls(client: TestClient) -> None:
    html = client.get("/").text
    assert 'id="btn-shutdown"' in html and "Stop daemon" in html
    assert 'id="daemon-down"' in html and 'id="btn-reconnect"' in html
    assert "./run.sh" in html


def test_index_has_project_controls(client: TestClient) -> None:
    html = client.get("/").text
    ids = ("project-select", "project-dot", "btn-project-add", "btn-project-edit", "btn-project-delete")
    for elem_id in ids:
        assert f'id="{elem_id}"' in html, elem_id
    # Projekt-Auswahl steht vor dem Port-Feld
    assert html.index('id="project-select"') < html.index('id="port-select"')


def test_index_has_clear_button(client: TestClient) -> None:
    html = client.get("/").text
    m = re.search(r'<button id="btn-clear"[^>]*>', html)
    assert m and 'class="danger"' in m.group(0)
    assert ">Clear</button>" in html
    # in der Steuerleiste
    controls = html[html.index('class="bar controls"') : html.index('class="bar filters"')]
    assert 'id="btn-clear"' in controls


def test_index_has_project_dialog_and_empty_state(client: TestClient) -> None:
    html = client.get("/").text
    assert '<dialog id="project-dialog"' in html and '<form id="project-form" method="dialog">' in html
    ids = ("pd-title", "pd-name", "pd-port", "pd-port-list", "pd-baud", "pd-id", "pd-id-copy",
           "pd-error", "pd-cancel", "pd-submit")
    for elem_id in ids:
        assert f'id="{elem_id}"' in html, elem_id
    assert 'list="pd-port-list"' in html  # Port: Auswahl aus /api/ports plus freie Eingabe
    assert "ID (optional, UUID)" in html
    assert 'id="no-project"' in html and 'id="btn-create-first"' in html and "Create project" in html


def test_index_ids_used_by_app_js_exist(client: TestClient) -> None:
    html = client.get("/").text
    ids = set(re.findall(r"\$\('([\w-]+)'\)", _app_js()))
    assert ids
    missing = sorted(i for i in ids if f'id="{i}"' not in html)
    assert not missing


# ---------------------------------------------------------------- Struktur app.js


def test_app_js_handles_shutdown() -> None:
    source = _app_js()
    assert "'/api/shutdown'" in source and "reason: 'web UI'" in source
    assert "msg.type === 'shutdown'" in source  # WebSocket-Nachricht beendet die Live-Ansicht
    assert "window.confirm(SHUTDOWN_CONFIRM)" in source
    assert "Restart with ./run.sh" in source
    assert "'/api/status'" in source  # „Erneut verbinden“ prüft den Status


def test_app_js_uses_no_inner_html() -> None:
    # Log-Text kann beliebige Zeichen enthalten – nur textContent verwenden.
    source = _app_js()
    assert "innerHTML" not in source
    assert "insertAdjacentHTML" not in source


@pytest.mark.parametrize("path", PROJECT_SCOPED)
def test_app_js_project_scoped_calls_use_pq(path: str) -> None:
    source = _app_js_code()
    hits = [m.start() for m in re.finditer(re.escape(path) + r"(?![\w/-])", source)]
    assert hits, f"{path} wird nicht aufgerufen"
    for pos in hits:
        before = source[max(0, pos - 4) : pos]
        assert before in ("pq('", "pq(`"), f"{path} ohne pq(…) an Position {pos}: {before!r}"
    # pq hängt project=<id> an
    assert "project=${encodeURIComponent(pid)}" in source


def test_app_js_uses_project_management_api() -> None:
    source = _app_js()
    assert "'/api/projects'" in source  # Liste (alle 3 s) und Anlegen
    assert "api('POST', '/api/projects', body, meta)" in source  # meta.status: 200 = gab es schon
    assert "api('PATCH', projectPath(" in source  # Ändern und „Übernehmen“
    assert "api('DELETE', projectPath(pid))" in source
    assert "projectPath(pid, '/clear')" in source
    assert "`/api/projects/${encodeURIComponent(pid)}${suffix}`" in source
    assert "PROJECTS_POLL_MS = 3000" in source
    # PUT /api/config gibt es nicht mehr
    code = _app_js_code()
    assert "/api/config" not in code and "'PUT'" not in code


def test_app_js_handles_project_stream_messages() -> None:
    source = _app_js()
    assert "msg.type === 'cleared'" in source and "onCleared()" in source
    assert "msg.type === 'project_deleted'" in source
    assert "err.code === 'not_found'" in source


def test_app_js_project_id_handling() -> None:
    source = _app_js()
    # Anlegen: optionale id (geprüft, kleingeschrieben); 200 heißt „gab es schon“
    assert "UUID_RE.test(idText)" in source and "body.id = idText.toLowerCase()" in source
    assert "meta.status === 200" in source
    # Ändern: id schreibgeschützt, kopierbar, kein Umschlüsseln über die UI
    assert "dom.pdId.readOnly = Boolean(cur)" in source
    assert "navigator.clipboard.writeText(id)" in source
    code = _app_js_code()
    assert "body.id = " in code and code.count("body.id = ") == 1  # nur im Anlege-Zweig
    # project_deleted mit moved_to: auf dasselbe Projekt unter der neuen id wechseln
    assert "if (msg.moved_to) projectMoved(pid, msg.moved_to)" in source
    assert "function followMove(p)" in source and "selectProject(p.id, true)" in source


def test_app_js_confirms_destructive_actions() -> None:
    source = _app_js()
    assert "window.confirm(`Delete all lines and sessions of ${name}?`)" in source
    assert "window.confirm(`Permanently delete project ${name} with all its lines and sessions?`)" in source


def test_app_js_remembers_selection() -> None:
    source = _app_js()
    assert "'dbgmon.ui.prefs'" in source  # bestehender localStorage-Schlüssel
    assert "prefs.project = p.id" in source
    assert "#project=${encodeURIComponent(name)}" in source
    assert "'hashchange'" in source


def test_app_js_port_take_over_and_no_port(client: TestClient) -> None:
    source = _app_js()
    # port_in_use: Rückfrage mit dem haltenden Projekt, bei Ja erneut mit take_over
    assert "e.code !== 'port_in_use'" in source and "e.details.held_by" in source
    assert "belongs to ${held.name || 'another project'}. Take over?" in source
    assert source.count("if (takeOver) body.take_over = true;") == 3  # Anlegen, Ändern, Übernehmen
    assert "withTakeOver(port, request, target)" in source and "withTakeOver(\n        body.port," in source
    assert "taken_from: takenFrom" in source and "taken over from project ${takenFrom.name}" in source
    # port_released: eigene Meldung
    assert "e.code === 'port_released'" in source
    # „no port“ im Ändern-Dialog schickt "port": null; Zustand no_port wird angezeigt
    assert "if (dom.pdNoPort.checked && cur.port) body.port = null;" in source
    assert "no_port: 'no port'" in source and "no_port: '–'" in source
    html = client.get("/").text
    assert 'id="pd-no-port-row"' in html and 'id="pd-no-port" type="checkbox"' in html
    css = client.get("/ui/style.css").text
    for rule in (".badge.state-no_port", ".dot.state-no_port", "#project-select option.state-no_port"):
        assert rule in css, rule


def test_index_has_port_taken_dialog(client: TestClient) -> None:
    html = client.get("/").text
    m = re.search(r'<dialog id="port-taken-dialog".*?</dialog>', html, flags=re.S)
    assert m, "Dialog port-taken-dialog fehlt"
    dialog = m.group(0)
    for elem_id in ("pt-title", "pt-text", "pt-yes", "pt-no", "pt-no-session"):
        assert f'id="{elem_id}"' in dialog, elem_id
    # drei Knöpfe, „Yes“ zuletzt (primär, rechts)
    buttons = re.findall(r'<button id="(pt-[\w-]+)"[^>]*>([^<]+)</button>', dialog)
    assert buttons == [("pt-no-session", "No for this session"), ("pt-no", "No"), ("pt-yes", "Yes")]
    css = client.get("/ui/style.css").text
    assert "#pt-yes" in css and ".dialog-text" in css


def test_app_js_handles_port_taken() -> None:
    source = _app_js()
    code = _app_js_code()
    # WS-Nachricht port_taken → Dialog (kein window.confirm: drei Knöpfe)
    assert "msg.type === 'port_taken'" in source and "onPortTaken(pid, msg)" in source
    assert "dom.ptDialog.showModal()" in code and "if (!dom.ptDialog.open)" in code  # nicht stapeln
    assert "was taken over by project ${name}. Switch to ${name}?" in source
    body = code[code.index("function onPortTaken(") : code.index("function closePortTaken(")]
    assert "window.confirm" not in body
    # Yes: Liste ggf. neu laden, dann wechseln wie im Dropdown; sonst Toast
    yes = code[code.index("async function portTakenYes(") : code.index("function portTakenNoForSession(")]
    assert "await refreshProjects()" in yes and "selectProject(p.id)" in yes and "toast(" in yes
    # No for this session: sessionStorage (nur dieser Tab), danach nur Toast
    assert "'dbgmon.ui.portTakenQuiet'" in source
    assert "sessionStorage.setItem(PORT_TAKEN_QUIET_KEY, '1')" in code
    assert "sessionStorage.getItem(PORT_TAKEN_QUIET_KEY)" in code
    assert "toast(`Port ${port} was taken over by project ${name}`, 'info')" in code
    # Escape/Schließen = No; Knöpfe verdrahtet
    assert "dom.ptDialog.addEventListener('close'" in code
    for wiring in (
        "dom.ptYes.addEventListener('click', portTakenYes)",
        "dom.ptNo.addEventListener('click', closePortTaken)",
        "dom.ptNoSession.addEventListener('click', portTakenNoForSession)",
    ):
        assert wiring in code, wiring
    # eigene take_over-Anfragen öffnen keinen Dialog (vor dem erneuten Senden gemerkt)
    with_take_over = code[code.index("async function withTakeOver(") : code.index("function lower(")]
    assert with_take_over.index("rememberOwnTakeOver(port, target)") < with_take_over.index("send(true)")
    assert "if (isOwnTakeOver(port, by)) return;" in code
    assert "OWN_TAKE_OVER_MS = 5000" in code
    # Projektwechsel durch den Nutzer schließt den Dialog
    assert "if (S.portTaken && S.portTaken.pid !== p.id) closePortTaken();" in code


@pytest.mark.skipif(shutil.which("node") is None, reason="node nicht installiert")
def test_app_js_syntax() -> None:
    node = shutil.which("node")
    assert node is not None
    result = subprocess.run([node, "--check", str(APP_JS)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------- Aufrufe der UI gegen den Daemon


def test_ui_calls_against_daemon(two) -> None:
    """Die Abfolge, die app.js beim Laden, Wechseln, Clear und Löschen nutzt."""
    c, a, b, factory = two
    factory.port("COM3").inject(b"hallo a\r\n")
    factory.port("COM4").inject(b"hallo b\r\n")

    def texts(pid: str) -> list[str]:
        return [x["text"] for x in c.get(f"/api/lines?last=500&project={pid}").json()["lines"]]

    wait_until(lambda: "hallo a" in texts(a) and "hallo b" in texts(b))

    # Start: /api/status mit version und projects (id, name, state …)
    st = c.get("/api/status").json()
    assert st["version"] and [p["name"] for p in st["projects"]] == ["a", "b"]
    used_fields = {"id", "name", "state", "port", "baud", "session", "last_id", "lease_remaining_s"}
    assert used_fields <= set(st["projects"][0])
    assert c.get("/api/projects").json()["projects"] == st["projects"]

    # Sitzungen und Zeilen je Projekt getrennt
    assert c.get(f"/api/sessions?last=100&project={a}").json()["sessions"]
    data = c.get(f"/api/lines?last=500&project={a}").json()
    assert "hallo b" not in [x["text"] for x in data["lines"]]

    # Live-Strom des Projekts: status trägt das Projekt-Objekt; cleared nach Clear
    with c.websocket_connect(f"/api/stream?project={a}&after={data['last_id']}") as ws:
        first = ws.receive_json()
        assert first["type"] == "status" and first["status"]["id"] == a and first["status"]["name"] == "a"
        r = c.post(f"/api/projects/{a}/clear").json()
        assert r["cleared"]["lines"] >= 1 and r["project"]["id"] == a
        kinds = []
        while "cleared" not in kinds:
            kinds.append(ws.receive_json()["type"])
    assert "hallo a" not in texts(a) and "hallo b" in texts(b)

    # Port-Aktionen mit ?project=
    assert c.post(f"/api/mark?project={a}", json={"text": "m"}).status_code == 200
    rel = c.post(f"/api/port/release?project={a}", json={"timeout_s": 5}).json()
    assert rel["released"] and rel["status"]["state"] == "released"
    assert c.post(f"/api/port/acquire?project={a}").json()["id"] == a

    # „Übernehmen“ / Dialog „ändern“: PATCH; Fehler kommen im Fehlerformat (Toast)
    assert c.patch(f"/api/projects/{a}", json={"baud": 9600}).json()["baud"] == 9600
    err = c.patch(f"/api/projects/{a}", json={"name": "b"})
    assert err.status_code == 409 and err.json()["error"]["code"] == "name_taken"
    err = c.post("/api/projects", json={"name": "c", "port": "COM4"})
    assert err.status_code == 409 and err.json()["error"]["code"] == "port_in_use"

    # Löschen: Stream bekommt project_deleted, Liste enthält das Projekt nicht mehr
    with c.websocket_connect(f"/api/stream?project={a}") as ws:
        assert ws.receive_json()["type"] == "status"
        assert c.delete(f"/api/projects/{a}").json() == {"deleted": True}
        kinds = []
        while "project_deleted" not in kinds:
            kinds.append(ws.receive_json()["type"])
    assert [p["id"] for p in c.get("/api/projects").json()["projects"]] == [b]

    # Stream für ein unbekanntes Projekt: error not_found (UI wechselt dann das Projekt)
    with c.websocket_connect(f"/api/stream?project={a}") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "error" and msg["error"]["code"] == "not_found"


def test_ui_project_id_calls_against_daemon(two) -> None:
    """Dialog „anlegen“ mit ID (201/200) und der WS-Ablauf beim Umschlüsseln (moved_to)."""
    c, a, _b, _factory = two
    pid = "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33"
    r = c.post("/api/projects", json={"name": "fw", "id": pid})
    assert r.status_code == 201 and r.json()["id"] == pid
    r = c.post("/api/projects", json={"name": "fw", "id": pid})
    assert r.status_code == 200 and r.json()["id"] == pid
    err = c.post("/api/projects", json={"name": "x", "id": "kaputt"})
    assert err.status_code == 400 and err.json()["error"]["code"] == "invalid_param"

    # Umschlüsseln (z. B. per CLI): der Strom der alten id meldet moved_to, die Liste kennt die neue id
    new = "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d"
    with c.websocket_connect(f"/api/stream?project={a}") as ws:
        assert ws.receive_json()["type"] == "status"
        assert c.patch(f"/api/projects/{a}", json={"id": new}).json()["id"] == new
        msg = ws.receive_json()
        while msg["type"] != "project_deleted":
            msg = ws.receive_json()
        assert msg == {"type": "project_deleted", "moved_to": new}
    projects = c.get("/api/projects").json()["projects"]
    assert [p["name"] for p in projects if p["id"] == new] == ["a"]


def test_ui_port_taken_against_daemon(two) -> None:
    """port_taken im Strom des gezeigten Projekts; ``by.id`` steht danach in der Projektliste."""
    c, a, _b, _factory = two
    with c.websocket_connect(f"/api/stream?project={a}") as ws:
        assert ws.receive_json()["type"] == "status"
        new = c.post("/api/projects", json={"name": "neu", "port": "COM3", "take_over": True}).json()
        msg = ws.receive_json()
        while msg["type"] != "port_taken":
            msg = ws.receive_json()
    assert msg["port"] == "COM3" and msg["by"] == {"id": new["id"], "name": "neu"}
    assert new["id"] in [p["id"] for p in c.get("/api/projects").json()["projects"]]


def test_status_without_projects(client: TestClient) -> None:
    """Leerzustand: /api/status liefert eine leere Projektliste."""
    st = client.get("/api/status").json()
    assert st["projects"] == [] and st["version"]
