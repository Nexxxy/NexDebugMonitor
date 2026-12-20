"""Web-UI: ``GET /`` und die statischen Dateien unter ``/ui/…`` werden ausgeliefert.

Die UI ist statisches HTML/JS ohne Build-Schritt; geprüft werden Auslieferung, Struktur
von ``index.html`` und ``app.js`` (Projekt-Auswahl, Clear, Dialog, API-Pfade), die
JS-Syntax (``node --check``, falls node vorhanden) und dass die Aufrufe, die ``app.js``
macht, gegen den Daemon so funktionieren.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from conftest import FakeFactory, FakeMacReader, LocalClient, assign, connected, make_manager, wait_until
from dbgmon.projects import ProjectManager
from dbgmon.server import WEB_DIR, create_app
from dbgmon.store import UNKNOWN_ID, Store

APP_JS = WEB_DIR / "app.js"
MAC = "24:0a:c4:12:34:56"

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
    "/api/flash",
)


@pytest.fixture
def client(manager: ProjectManager):
    with LocalClient(create_app(manager)) as c:
        yield c


@pytest.fixture
def two(manager: ProjectManager, factory: FakeFactory):
    """Zwei Projekte mit Fake-Serial, laufende App."""
    a = manager.create("a", "COM3")
    b = manager.create("b", "COM4")
    with LocalClient(create_app(manager)) as c:
        assign(manager, "COM3", a["id"])
        assign(manager, "COM4", b["id"])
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
    # die 3-s-Abfrage holt /api/status (Projekte und Verbindungen für das Popup)
    code = _app_js_code()
    poll = code[code.index("async function refreshProjects(") :]
    poll = poll[: poll.index("\n  }\n")]
    assert "api('GET', '/api/status')" in poll and "applyConnections(data.connections)" in poll
    # PUT /api/config gibt es nicht mehr; PUT nur noch für Geräte-Labels
    assert "/api/config" not in code
    assert code.count("'PUT'") == 1 and "api('PUT', devicePath(d.mac), body)" in code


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


def _function(code: str, head: str) -> str:
    """Rumpf einer Funktion in app.js (ohne Kommentare): von ``head`` bis zum Ende auf Ebene 2."""
    start = code.index(head)
    return code[start : code.index("\n  }\n", start)]


def test_app_js_no_port_and_states(client: TestClient) -> None:
    source = _app_js()
    # port_released: eigene Meldung
    assert "e.code === 'port_released'" in source
    # „no fixed port“ im Ändern-Dialog schickt "port": null; Zustand no_port wird angezeigt
    assert "if (dom.pdNoPort.checked && cur.port_pinned) body.port = null;" in source
    assert "no_port: 'no port'" in source and "no_port: '–'" in source
    # neuer Zustand identifying (esptool liest die MAC)
    assert "identifying: 'identifying …'" in source
    html = client.get("/").text
    assert 'id="pd-no-port-row"' in html and 'id="pd-no-port" type="checkbox"' in html
    css = client.get("/ui/style.css").text
    for rule in (
        ".badge.state-no_port", ".dot.state-no_port", "#project-select option.state-no_port",
        ".badge.state-identifying", ".dot.state-identifying", ".badge.state-system",
        ".badge.state-standby", ".dot.state-standby", "#project-select option.state-standby",
    ):
        assert rule in css, rule
    # standby: eigener Zustand mit Text und Symbol (nicht grün wie connected)
    assert "standby: 'standby'" in source and "standby: '◎'" in source
    assert "--dot-standby" in css


def test_app_js_auto_port(client: TestClient) -> None:
    """Port optional: Dialog und Port-Auswahl zeigen nur den festen Port, Kopfzeile und
    Projektliste den wirksamen mit „auto“; /api/ports ``auto`` erscheint in der Portliste."""
    source = _app_js_code()
    html = client.get("/").text
    assert "Port (optional, otherwise automatic)" in html
    assert "no fixed port (find the board automatically)" in html
    # nur der feste Port steht im Dialog bzw. in der Auswahl (sonst legte „Save“/„Apply“ ihn fest)
    assert "return p && p.port_pinned && p.port ? p.port : '';" in source
    assert "dom.pdPort.value = pinned;" in source and "dom.pdNoPortRow.hidden = !pinned;" in source
    assert "else if (port && port !== pinnedPort(cur)) body.port = port;" in source
    assert "dom.portSel.value = pinned;" in source
    assert "pinnedPort(S.status)" in source
    # Kopfzeile: wirksamer Port, ohne Festlegung mit „auto“
    assert "`${p.port} (auto)`" in source and "'auto – no board connected'" in source
    header = "dom.portInfo.textContent = st.port ? `${portLabel(st)} @ ${st.baud} baud` : portLabel(st);"
    assert header in source
    assert "if (p.auto) parts.push('auto');" in source


def _auto_port_text_fn() -> str:
    """Quelltext von ``autoPortText`` aus app.js (bis zur schließenden Klammer der Funktion)."""
    m = re.search(r"\n  function autoPortText\(st\) \{\n.*?\n  \}\n", _app_js_code(), flags=re.S)
    assert m, "autoPortText fehlt"
    return m.group(0)


def test_app_js_port_select_shows_auto_port() -> None:
    """Ohne Festlegung nennt der Leer-Eintrag der Port-Auswahl den automatisch gefundenen Port –
    nur als Text: der Wert bleibt '', Apply legt nichts fest. Der Text folgt jedem Status
    (syncConfigInputs, auch bei configDirty) und entsteht auch ohne geladene Portliste."""
    source = _app_js_code()
    fn = _auto_port_text_fn()
    assert "st.port_pinned !== false" in fn and "st.system" in fn
    assert "`– auto: ${st.port} –`" in fn and "'– auto: no board connected –'" in fn
    assert "'– select port –'" in fn
    # Leer-Eintrag: Wert '' – beim Neuaufbau und beim Auffrischen (fehlt er, wird er angelegt)
    assert "dom.portSel.replaceChildren(option('', autoPortText(S.status)));" in source
    assert "option('', '– select port –')" not in source
    sync = re.search(r"function syncEmptyPortOption\(\) \{.*?\n  \}\n", source, flags=re.S)
    assert sync, "syncEmptyPortOption fehlt"
    body = sync.group(0)
    assert "x.value === ''" in body and "option('', '')" in body and "dom.portSel.prepend(o);" in body
    assert "o.textContent = autoPortText(S.status);" in body
    assert "dom.portSel.value" not in body  # nie die Auswahl ändern
    # vor der configDirty-Sperre: der Text folgt dem Status auch bei ungespeicherter Auswahl
    cfg = re.search(r"function syncConfigInputs\(\) \{.*?\n  \}\n", source, flags=re.S)
    assert cfg
    cfg_body = cfg.group(0)
    assert cfg_body.index("syncEmptyPortOption();") < cfg_body.index("if (!st || S.configDirty) return;")
    # Apply und der feste Port bleiben unverändert
    assert "if (dom.portSel.value) body.port = dom.portSel.value;" in source


@pytest.mark.skipif(shutil.which("node") is None, reason="node nicht installiert")
def test_app_js_auto_port_text_runs() -> None:
    """``autoPortText`` real ausgeführt (node): auto mit/ohne Board, fest, System, Altdaemon."""
    node = shutil.which("node")
    assert node is not None
    script = _auto_port_text_fn() + """
const cases = [
  null,
  { port: 'COM4', port_pinned: false },
  { port: null, port_pinned: false },
  { port: 'COM4', port_pinned: true },
  { port: 'COM4' },
  { port: null, port_pinned: false, system: true },
];
console.log(JSON.stringify(cases.map(autoPortText)));
"""
    result = subprocess.run(
        [node, "-e", script], capture_output=True, text=True, timeout=30, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        "– select port –",
        "– auto: COM4 –",
        "– auto: no board connected –",
        "– select port –",
        "– select port –",
        "– select port –",
    ]


def test_ui_auto_port_fields_against_daemon(two) -> None:
    """Felder, die die UI für den automatischen Port liest: ``port_pinned`` am Projekt,
    ``auto`` je Port; ein Projekt ohne festen Port zeigt ``port: null``."""
    c, a, _b, _factory = two
    st = c.get(f"/api/projects/{a}").json()
    assert st["port"] == "COM3" and st["port_pinned"] is True
    st = c.post("/api/projects", json={"name": "frei"}).json()
    assert st["port"] is None and st["port_pinned"] is False and st["state"] == "no_port"
    assert all("auto" in p for p in c.get("/api/ports").json()["ports"])


def test_take_over_code_is_gone(client: TestClient) -> None:
    """take_over/port_in_use/port_taken gibt es nicht mehr – auch kein Dialog dafür."""
    code = _app_js_code()
    for gone in (
        "take_over", "takeOver", "TakeOver", "port_in_use", "port_taken", "portTaken", "PortTaken",
        "taken_from", "ptDialog", "Take over?", "No for this session",
    ):
        assert gone not in code, gone
    html = client.get("/").text
    assert "port-taken-dialog" not in html and 'id="pt-' not in html
    css = client.get("/ui/style.css").text
    assert "#pt-" not in css


def test_index_has_detect_dialog(client: TestClient) -> None:
    html = client.get("/").text
    m = re.search(r'<dialog id="detect-dialog".*?</dialog>', html, flags=re.S)
    assert m, "Dialog detect-dialog fehlt"
    dialog = m.group(0)
    assert ">Running ESP32 detected</h2>" in dialog
    for elem_id in ("dd-title", "dd-text", "dd-ident", "dd-project", "dd-wait", "dd-error"):
        assert f'id="{elem_id}"' in dialog, elem_id
    assert '<select id="dd-project">' in dialog
    # drei Knöpfe, „Select“ zuletzt (primär, rechts)
    buttons = re.findall(r'<button id="(dd-[\w-]+)"[^>]*>([^<]+)</button>', dialog)
    assert buttons == [
        ("dd-abort", "Abort"), ("dd-autodetect", "Autodetect (ESP32 reset)"), ("dd-select", "Select"),
    ]
    css = client.get("/ui/style.css").text
    assert "#dd-select" in css and ".dialog-wait" in css and ".dialog-text" in css


def test_app_js_detect_popup() -> None:
    source = _app_js()
    code = _app_js_code()
    # Auslöser: needs_assignment aus /api/status; eines zur Zeit, nicht während einer Anfrage
    check = _function(code, "function checkDetect(")
    assert "if (d.busy) return;" in check and "conn.needs_assignment" in check
    assert "S.connections.find((c) => c.needs_assignment)" in check
    assert "if (dom.dialog.open) return;" in check  # nicht über den Projekt-Dialog
    assert "if (!dom.ddDialog.open) dom.ddDialog.showModal();" in code
    # Dropdown: alle Projekte außer Unknown; vorgewählt ein Projekt mit diesem Port
    fill = _function(code, "function fillDetectProjects(")
    assert "S.projects.filter((p) => !p.system)" in fill and "conn.projects" in fill
    # Select / Autodetect / Abort
    assert "api('POST', '/api/connections/assign', body)" in code
    identify = "api('POST', '/api/connections/identify', { port: d.port }, undefined, IDENTIFY_TIMEOUT_MS)"
    assert identify in code
    assert "api('POST', '/api/connections/dismiss', { port: d.port })" in code
    timeout = int(re.search(r"IDENTIFY_TIMEOUT_MS = (\d+);", code).group(1))
    assert timeout >= 30000  # identify dauert bis etwa 20 s
    assert "new AbortController()" in code and "ctrl.abort()" in code
    # Autodetect: zugeordnet → Projekt laden; O2 unbekannte MAC; O1 keine ESP32-ID
    auto = _function(code, "async function detectAutodetect(")
    assert "if (r.identified && conn.project)" in auto and "showAssigned(conn.project)" in auto
    assert "d.phase = r.identified ? 'unknown_mac' : 'no_id';" in auto
    assert "No ESP32 ID" in source and "this board is not in any project yet" in source
    assert "dom.ddAutodetect.hidden = d.phase !== 'ask';" in code  # O1/O2: nur Select und Abort
    # Select lädt das Projekt; abgelehntes Umhängen lässt das Popup offen
    select = _function(code, "async function detectSelect(")
    assert "if (conn === null) return;" in select and "showAssigned(conn.project || p)" in select
    # alte Abfragen (vor dem Ende der Anfrage gestartet) öffnen das Popup nicht erneut
    finish = _function(code, "function finishDetect(")
    order = [finish.index(s) for s in ("S.listEpoch += 1", "closeDetect()", "refreshProjects()")]
    assert order == sorted(order)
    assert "S.listEpoch += 1" in auto and "S.listEpoch += 1" in select
    # Escape schließt nicht (sonst käme das Popup beim nächsten Abfragen wieder)
    assert "dom.ddDialog.addEventListener('cancel'" in code and "ev.preventDefault()" in code
    for wiring in (
        "dom.ddSelect.addEventListener('click', detectSelect)",
        "dom.ddAutodetect.addEventListener('click', detectAutodetect)",
        "dom.ddAbort.addEventListener('click', detectAbort)",
    ):
        assert wiring in code, wiring


def test_app_js_device_owned_needs_confirmation() -> None:
    source = _app_js()
    code = _app_js_code()
    # Rückfrage mit MAC, allen Projekten des Boards und Ziel; erst danach erneut mit force
    confirm = _function(code, "async function withRegisterConfirm(")
    assert "e.code !== 'device_owned'" in confirm
    assert "is registered for ${owners} — also register it for project ${targetName}?" in confirm
    assert "it stays registered for its other projects" in confirm  # force fügt hinzu
    assert confirm.index("window.confirm(question)") < confirm.index("send(true)")
    assert code.count("send(true)") == 1
    assert "withMoveConfirm" not in code and "move it to project" not in code
    # force wird nur im Rückruf von withRegisterConfirm gesetzt, nie als Literal geschickt
    assert code.count("if (force) body.force = true;") == 2  # assign, PUT /api/devices
    assert code.count("if (force) body.force_flash = true;") == 1  # release
    assert "force: true" not in code and "force_flash: true" not in code
    for name in ("detectSelect", "editDeviceLabel", "release"):
        head = f"async function {name}("
        body = _function(code, head)
        assert "withRegisterConfirm(" in body, head
    # 409 device_owned ohne Rückfrage: Meldung mit allen Projekten (projects, sonst held_by)
    owned = _function(code, "function ownedBy(")
    assert "d.projects" in owned and "d.held_by" in owned and "d.mac" in owned
    assert "e.code === 'device_owned'" in source and "is registered for ${owners} (device_owned)" in source


def test_app_js_release_and_acquire_port() -> None:
    code = _app_js_code()
    rel = _function(code, "async function release(")
    assert "api('POST', pq('/api/port/release', pid), body, undefined, RELEASE_TIMEOUT_MS)" in rel
    assert "S.released = { pid, port: r.port }" in rel
    assert int(re.search(r"RELEASE_TIMEOUT_MS = (\d+);", code).group(1)) >= 45000
    acq = _function(code, "async function acquire(")
    assert "api('POST', pq('/api/port/acquire', pid), rel ? { port: rel.port } : undefined)" in acq


def test_app_js_lines_moved() -> None:
    source = _app_js()
    code = _app_js_code()
    assert "msg.type === 'lines_moved'" in code and "onLinesMoved(pid, msg)" in code
    moved = _function(code, "function onLinesMoved(")
    assert "line.id >= first && line.id <= last" in moved
    assert "hits !== count" in moved and "scheduleMovedReload()" in moved  # sonst neu laden
    assert "moved to project ${to}" in source
    # unbekannte Typen werden ignoriert: kein else-Zweig, der Fehler meldet
    handler = code[code.index("ws.onmessage = (ev) => {") : code.index("ws.onclose = () => {")]
    assert "else {" not in handler


def test_index_has_device_bar(client: TestClient) -> None:
    html = client.get("/").text
    ids = ("device-bar", "board-info", "device-list", "project-devices", "system-info", "system-tag")
    for elem_id in ids:
        assert f'id="{elem_id}"' in html, elem_id
    # Geräteleiste im Kopf, nach der Steuerleiste
    order = [html.index(s) for s in ('class="bar controls"', 'id="device-bar"', 'class="bar filters"')]
    assert order == sorted(order)
    css = client.get("/ui/style.css").text
    for rule in (".board-own", ".board-other", ".board-unknown", ".device", ".system-tag"):
        assert rule in css, rule


def test_app_js_devices() -> None:
    source = _app_js()
    code = _app_js_code()
    # Board-Stand aus board/board_owner, MAC aus Verbindung bzw. Geräteliste
    board = _function(code, "function boardView(")
    for case in ("case 'own':", "case 'other':", "case 'unknown':", "default:"):
        assert case in board, case
    assert "st.board_owner" in board and "connectionOf(st.port)" in board
    # Geräteliste mit Chip aus GET /api/devices?project=…
    assert "api('GET', pq('/api/devices', pid))" in code
    assert "`/api/devices/${encodeURIComponent(mac)}`" in code
    # Label ändern (leer löscht, höchstens 40 Zeichen); Freigeben nur nach Rückfrage
    edit = _function(code, "async function editDeviceLabel(")
    assert "window.prompt(" in edit and "label: label || null" in edit and "LABEL_MAX" in edit
    # Entfernen trägt nur aus diesem Projekt aus (DELETE ?project=), nur nach Rückfrage
    remove = _function(code, "async function removeDevice(")
    assert remove.index("window.confirm(") < remove.index("api('DELETE', pq(devicePath(d.mac), pid))")
    assert "Remove board ${d.mac} from project ${name}?" in source
    assert "api('DELETE', devicePath(" not in code  # nie das ganze Gerät
    # weitere Projekte des Boards: „also in: …“
    assert "also in: ${others.join(', ')}" in source
    # board other: Board eines anderen Projekts, Projekt im standby
    assert "is assigned to project ${owner}" in board and "standby" in board


def test_app_js_system_project() -> None:
    code = _app_js_code()
    # Unknown: markiert, ohne Ändern/Löschen/Port-Aktionen; Start mit einem eigenen Projekt
    assert "firstUserProject()" in _function(code, "function pickProject(")
    assert "const next = firstUserProject();" in _function(code, "function projectGone(")
    controls = _function(code, "function applyControls(")
    assert "const sys = isSystemSelected();" in controls and "c.disabled = off || sys;" in controls
    for ctl in ("dom.portSel", "dom.baud", "dom.configApply", "dom.btnProjectEdit", "dom.btnProjectDelete",
                "dom.btnSend"):
        assert ctl in controls, ctl
    assert "dom.btnRelease.disabled = off || sys" in controls
    assert "if (mode === 'edit' && (!cur || cur.system)) return;" in code
    assert "if (!pid || isSystemSelected()) return;" in _function(code, "async function deleteProject(")
    select = _function(code, "function renderProjectSelect(")
    assert "if (p.system)" in select and "(system)" in select and "dom.systemTag.hidden = !sys;" in select


def test_obfuscate_send(client: TestClient) -> None:
    html = client.get("/").text
    assert 'id="obfuscate-check" type="checkbox"' in html and "Obfuscate log data" in html
    code = _app_js_code()
    send = _function(code, "async function send(")
    assert "obfuscate: true" in send and "if (!obfuscate) pushHistory(text);" in send
    # nur der Verlauf wird verschleiert, das Eingabefeld bleibt lesbar (kein Passwortfeld)
    assert "password" not in code and "sendInput.type" not in code
    assert 'id="send-input" type="text"' in html
    # Marker gesperrt (Knopf und Funktion), kein ↑/↓-Blättern bei aktiver Checkbox
    controls = _function(code, "function applyControls(")
    assert "if (dom.obfuscate.checked) dom.btnMark.disabled = true;" in controls
    assert "dom.obfuscate]" in controls  # Checkbox nur bei beendetem Daemon / ohne Projekt gesperrt
    assert "if (!S.projectId || dom.obfuscate.checked) return;" in _function(code, "async function mark(")
    assert "dom.obfuscate.checked) return;" in _function(code, "function onSendKey(")
    # Zustand in den prefs
    assert "dom.obfuscate.checked = prefs.obfuscate === true;" in _function(code, "function restorePrefs(")
    assert "prefs.obfuscate = dom.obfuscate.checked;" in code


def test_app_js_flash_progress_inline() -> None:
    """Daemon-Flash: Fortschritt nur als Balken in der Zeile „Flash started …“ (start_line_id)."""
    code = _app_js_code()
    # WS-Nachricht flash → onFlash; der Job wird nach start_line_id gemerkt
    handler = code[code.index("ws.onmessage = (ev) => {") : code.index("ws.onclose = () => {")]
    assert "msg.type === 'flash'" in handler and "onFlash(msg.flash)" in handler
    on_flash = _function(code, "function onFlash(")
    assert "job.start_line_id" in on_flash and "S.flashJobs.set(key, job)" in on_flash
    assert "staleFlash(" in on_flash  # ein älterer Stand überschreibt keinen neueren
    assert "FLASH_JOBS_MAX" in on_flash  # gekappt
    # nur diese eine Zeile wird aktualisiert, kein Neuaufbau des Logs
    assert "renderFlashBar(" in on_flash
    for rebuild in ("renderView(", "resetLive(", "selectProject("):
        assert rebuild not in on_flash, rebuild
    # zentrale Render-Funktion einer Zeile hängt den Balken an (auch nach Filter-/Sitzungs-/
    # Projektwechsel und vor der Zeile eingetroffenen Ereignissen)
    row = _function(code, "function makeRow(")
    assert "S.flashJobs.get(line.id)" in row and "renderFlashBar(text, job)" in row
    # Map bleibt über Projektwechsel erhalten (Zeilen-ids sind global)
    assert "flashJobs" not in _function(code, "function resetProjectView(")
    # Balken: Füllung = percent, dahinter Prozent und Phase; done voll, failed behält den Stand
    view = _function(code, "function flashView(")
    for text in ("'100 %'", "% · failed", "connecting …", "verifying …", "file ${i}/${n}", "cls: 'busy'"):
        assert text in view, text
    bar = _function(code, "function renderFlashBar(")
    assert "'progressbar'" in bar and ".style.width" in bar and "aria-valuenow" in bar
    # Wiederherstellung: Project.flash und GET /api/flash (Fehler, z. B. 404, still ignoriert)
    assert "if (st.flash) onFlash(st.flash);" in _function(code, "function setStatus(")
    load = _function(code, "async function initialLoad(")
    assert "api('GET', pq('/api/flash', pid)).catch(() => null)" in load
    assert load.index("onFlash(flashData.job)") < load.index("resetLive(data.lines)")
    assert "api('GET', pq('/api/flash', pid))" in _function(code, "async function loadFlashJob(")
    # kein Flash-Dialog, kein zusätzliches Element: kein POST /api/flash aus der UI
    assert "'POST', pq('/api/flash'" not in code


def test_app_js_flashing_state_locks_controls(client: TestClient) -> None:
    source = _app_js()
    code = _app_js_code()
    assert "flashing: 'flashing …'" in source and "flashing: '↯'" in source
    controls = _function(code, "function applyControls(")
    block = controls[controls.index("st.state === 'flashing'") :]
    for ctl in ("dom.btnSend", "dom.btnReset", "dom.btnRelease", "dom.btnAcquire", "dom.portSel", "dom.baud",
                "dom.configApply"):
        assert ctl in block, ctl
    # bestehende Sperrgründe bleiben
    assert "c.disabled = off || sys;" in controls and "st.state === 'standby'" in controls
    assert "S.status.state === 'flashing'" in _function(code, "async function send(")
    # Identify/Zuordnen im Popup gesperrt, solange die Verbindung flasht
    detect = _function(code, "function renderDetect(")
    assert "conn.state === 'flashing'" in detect
    assert "dom.ddAutodetect.disabled = d.busy || flashing;" in detect
    assert "dom.ddSelect.disabled = d.busy || flashing" in detect
    # Fehlertexte
    failure = _function(code, "function failureText(")
    assert "'port_flashing'" in failure and "'flash_running'" in failure
    css = client.get("/ui/style.css").text
    for rule in (".badge.state-flashing", ".dot.state-flashing", "#project-select option.state-flashing"):
        assert rule in css, rule


def test_css_flash_bar(client: TestClient) -> None:
    css = client.get("/ui/style.css").text
    track = re.search(r"\.flash-track \{(.*?)\}", css, flags=re.S)
    assert track and "width: 15cm;" in track.group(1) and "max-width:" in track.group(1)
    for rule in (".flash-bar {", ".flash-fill {", ".flash-label {", ".flash-done .flash-fill",
                 ".flash-failed .flash-fill", ".flash-busy .flash-fill", "@keyframes flash-slide"):
        assert rule in css, rule
    # helles und dunkles Theme
    dark = css[css.index("@media (prefers-color-scheme: dark)") :]
    for var in ("--flash-bg:", "--flash-fill:", "--flash-done:", "--flash-failed:", "--state-flashing:"):
        assert var in css[: css.index("@media (prefers-color-scheme: dark)")], var
        assert var in dark, var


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
    assert st["version"] and [p["name"] for p in st["projects"]] == ["Unknown", "a", "b"]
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
    err = c.post("/api/projects", json={"name": "c", "port": "COM4", "take_over": True})
    assert err.status_code == 400 and err.json()["error"]["code"] == "invalid_param"

    # Löschen: Stream bekommt project_deleted, Liste enthält das Projekt nicht mehr
    with c.websocket_connect(f"/api/stream?project={a}") as ws:
        assert ws.receive_json()["type"] == "status"
        assert c.delete(f"/api/projects/{a}").json() == {"deleted": True}
        kinds = []
        while "project_deleted" not in kinds:
            kinds.append(ws.receive_json()["type"])
    assert [p["id"] for p in c.get("/api/projects").json()["projects"]] == [UNKNOWN_ID, b]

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


@pytest.fixture
def boards(store: Store, factory: FakeFactory, macs: FakeMacReader):
    """Projekte ``a`` (COM3) und ``b`` (COM4) ohne Zuordnung, kurzer RAM-Puffer."""
    m = make_manager(store, factory, macs, buffer_seconds=0.2, buffer_lines=50)
    a = m.create("a", "COM3")["id"]
    b = m.create("b", "COM4")["id"]
    with LocalClient(create_app(m)) as c:
        connected(m, "COM3")
        connected(m, "COM4")
        yield c, a, b, factory, macs


def _connection(c: TestClient, port: str) -> dict:
    return next(x for x in c.get("/api/status").json()["connections"] if x["port"] == port)


def _receive_until(ws, kind: str) -> dict:
    msg = ws.receive_json()
    while msg["type"] != kind:
        msg = ws.receive_json()
    return msg


def test_ui_detect_popup_calls_against_daemon(boards) -> None:
    """Popup „Running ESP32 detected“: Select mit lines_moved im Strom von Unknown, Autodetect
    (O1 keine ESP32-ID, O2 unbekannte MAC), Abort."""
    c, a, b, factory, macs = boards
    unknown = next(p for p in c.get("/api/status").json()["projects"] if p["system"])
    assert unknown["id"] == UNKNOWN_ID and unknown["name"] == "Unknown" and unknown["board"] is None

    # Ausgaben ohne Zuordnung: needs_assignment in /api/status, die Zeilen landen in Unknown
    factory.port("COM3").inject(b"verwaist\r\n")
    wait_until(lambda: _connection(c, "COM3")["needs_assignment"])
    conn = _connection(c, "COM3")
    assert conn["project"] is None and [p["id"] for p in conn["projects"]] == [a]  # Vorauswahl
    def unknown_texts() -> list[str]:
        return [x["text"] for x in c.get(f"/api/lines?project={UNKNOWN_ID}").json()["lines"]]

    wait_until(lambda: "verwaist" in unknown_texts())
    assert c.get(f"/api/projects/{a}").json()["board"] == "unknown"

    # Select: Strom von Unknown meldet lines_moved, das Projekt zeigt die Zeilen
    with c.websocket_connect(f"/api/stream?project={UNKNOWN_ID}&after=0") as ws:
        assert ws.receive_json()["type"] == "status"
        resp = c.post("/api/connections/assign", json={"port": "COM3", "project": a})
        assert resp.status_code == 200 and resp.json()["project"]["id"] == a
        moved = _receive_until(ws, "lines_moved")
    assert moved["port"] == "COM3" and moved["to"] == {"id": a, "name": "a"}
    assert moved["count"] >= 1 and moved["first_id"] <= moved["last_id"]
    assert not _connection(c, "COM3")["needs_assignment"]
    assert c.get(f"/api/projects/{a}").json()["board"] == "own"
    assert "verwaist" in [x["text"] for x in c.get(f"/api/lines?project={a}").json()["lines"]]

    # Autodetect ohne ESP32 (O1): identified false mit message, das Popup bleibt
    factory.port("COM4").inject(b"kein esp\r\n")
    wait_until(lambda: _connection(c, "COM4")["needs_assignment"])
    r = c.post("/api/connections/identify", json={"port": "COM4"}).json()
    assert r["identified"] is False and r["message"] and r["connection"]["identity"] == "failed"
    assert _connection(c, "COM4")["needs_assignment"]

    # Abort: needs_assignment bleibt false (bis zum Umstecken)
    assert c.post("/api/connections/dismiss", json={"port": "COM4"}).json()["needs_assignment"] is False
    assert not _connection(c, "COM4")["needs_assignment"]

    # Autodetect mit unbekannter MAC (O2; ein ausdrückliches identify versucht failed erneut):
    # nicht zugeordnet; Select trägt die MAC beim gewählten Projekt ein
    macs.macs["COM4"] = MAC
    r = c.post("/api/connections/identify", json={"port": "COM4"}).json()
    assert r["identified"] is True and r["connection"]["mac"] == MAC and r["connection"]["project"] is None
    assert r["connection"]["chip"]
    conn = c.post("/api/connections/assign", json={"port": "COM4", "project": b}).json()
    assert conn["assigned_by"] == "device" and conn["mac"] == MAC
    project = c.get(f"/api/projects/{b}").json()
    assert project["board"] == "own" and [d["mac"] for d in project["devices"]] == [MAC]


def test_ui_device_owned_and_devices_against_daemon(boards) -> None:
    """409 device_owned bei assign, PUT und release; Geräteliste, Label, Freigeben, acquire mit Port."""
    c, a, b, _factory, macs = boards
    macs.macs["COM3"] = MAC
    c.put(f"/api/devices/{MAC}", json={"project": a})
    c.post("/api/connections/identify", json={"port": "COM3"})
    assert _connection(c, "COM3")["project"]["id"] == a  # Autodetect: bekanntes Board

    # assign an ein anderes Projekt: 409 mit projects/held_by und mac; erst mit force eintragen
    resp = c.post("/api/connections/assign", json={"port": "COM3", "project": b})
    assert resp.status_code == 409
    err = resp.json()["error"]
    assert err["code"] == "device_owned" and err["held_by"]["name"] == "a" and err["mac"] == MAC
    assert [p["name"] for p in err["projects"]] == ["a"]
    resp = c.post("/api/connections/assign", json={"port": "COM3", "project": b, "force": True})
    assert resp.status_code == 200 and resp.json()["project"]["id"] == b
    pa = c.get(f"/api/projects/{a}").json()
    assert pa["board"] == "other" and pa["board_owner"]["name"] == "b" and pa["state"] == "standby"
    # standby: send/reset sind 409 port_not_connected (die UI sperrt die Knöpfe)
    resp = c.post(f"/api/send?project={a}", json={"text": "x"})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "port_not_connected"

    # release von a: das Board ist (weiterhin) für a eingetragen → ohne Rückfrage, forced false
    rel = c.post(f"/api/port/release?project={a}", json={"timeout_s": 30}).json()
    assert rel["released"] and not rel["forced"] and rel["port"] == "COM3" and rel["mac"] == MAC
    st = c.post(f"/api/port/acquire?project={a}", json={"port": rel["port"]}).json()
    assert st["id"] == a and st["state"] in ("connected", "connecting")

    # Geräteliste des Projekts (mit Chip und allen Projekten), Label ändern und löschen
    devices = c.get("/api/devices", params={"project": a}).json()["devices"]
    assert [d["mac"] for d in devices] == [MAC] and devices[0]["chip"] and devices[0]["port"] == "COM3"
    assert [p["name"] for p in devices[0]["projects"]] == ["a", "b"]  # „also in: b“
    assert c.put(f"/api/devices/{MAC}", json={"project": a, "label": "desk"}).json()["label"] == "desk"
    assert c.put(f"/api/devices/{MAC}", json={"project": a, "label": None}).json()["label"] is None
    # PUT für ein drittes Projekt: device_owned mit allen Projekten
    cid = c.post("/api/projects", json={"name": "c"}).json()["id"]
    resp = c.put(f"/api/devices/{MAC}", json={"project": cid, "label": "x"})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "device_owned"
    assert [p["name"] for p in resp.json()["error"]["projects"]] == ["a", "b"]
    # Entfernen in der UI: nur aus diesem Projekt
    assert c.delete(f"/api/devices/{MAC}", params={"project": b}).json() == {"deleted": True}
    assert c.get("/api/devices", params={"project": b}).json()["devices"] == []
    assert [d["mac"] for d in c.get("/api/devices", params={"project": a}).json()["devices"]] == [MAC]
    assert c.delete(f"/api/devices/{MAC}").json() == {"deleted": True}
    assert c.get("/api/devices", params={"project": a}).json()["devices"] == []

    # /api/ports: MAC und Projekt für die Portliste
    assert all({"mac", "used_by", "in_use"} <= set(p) for p in c.get("/api/ports").json()["ports"])


def test_status_without_projects(client: TestClient) -> None:
    """Leerzustand: /api/status liefert nur das System-Projekt Unknown."""
    st = client.get("/api/status").json()
    assert [p["name"] for p in st["projects"]] == ["Unknown"] and st["version"]
