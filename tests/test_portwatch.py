"""Port-Wächter: automatische Ports bekannter Board-Chips, wirksamer Port eines Projekts ohne
festen Port, Freigabe per Port an automatischen Verbindungen (spec_rest_geraete#Automatische
Ports (Port-Wächter), #Wirksamer Port eines Projekts) — mit Fake-Scanner, ohne Hardware."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from conftest import FakeFactory, FakeMacReader, LocalClient, connected, make_manager, wait_until
from dbgmon import cli
from dbgmon import server as server_mod
from dbgmon.errors import ProjectError
from dbgmon.identify import IdentifyError
from dbgmon.portwatch import (
    BOARD_VIDS,
    IgnoreList,
    PortInfo,
    auto_ports_enabled,
    is_board_port,
    port_info,
)
from dbgmon.server import create_app
from dbgmon.store import UNKNOWN_ID, LineFilter, Store

CP210X = (0x10C4, 0xEA60)
CH340 = (0x1A86, 0x7523)
ESP_NATIVE = (0x303A, 0x1001)
MAC1 = "24:0a:c4:12:34:56"


def _marker(project: str, ms: int = 21) -> bytes:
    """Boot-Marker der Lib NexLogMonitor mit ``project=``."""
    return f"\x1b[0;32m{ms} ] #NEXLOG BOOT reason=ESP_RST_POWERON project={project}\r\n".encode()


def _texts(store: Store, pid: str) -> list[str]:
    return [x["text"] for x in store.query_lines(LineFilter(project=pid), 10000)[0]]


class FakeScanner:
    """Port-Liste mit USB-Kennung: ``ports[name] = (vid, pid)`` bzw. ``None`` (kein USB)."""

    def __init__(self) -> None:
        self.ports: dict[str, tuple[int, int] | None] = {}
        self.calls = 0

    def __call__(self) -> list[PortInfo]:
        self.calls += 1
        return [PortInfo(name, *(ids or (None, None))) for name, ids in list(self.ports.items())]


class BlockingReader:
    """``MacReader``, der wartet, bis der Test ihn freigibt (Zustand ``identifying`` halten)."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.go = threading.Event()

    def __call__(self, port: str, timeout_s: float):
        self.started.set()
        self.go.wait(5)
        raise IdentifyError(f"No ESP chip found on {port}")


@pytest.fixture
def scanner() -> FakeScanner:
    return FakeScanner()


def _watched(store: Store, factory: FakeFactory, scanner: FakeScanner, **kw):
    # langer Takt: die Tests rufen poll_ports selbst (der Thread prüft nur einmal beim Start)
    kw.setdefault("watch_interval", 3600)
    return make_manager(store, factory, kw.pop("macs", None), port_scanner=scanner, **kw)


@pytest.fixture
def ctx(store: Store, factory: FakeFactory, scanner: FakeScanner):
    m = _watched(store, factory, scanner)
    m.start()
    yield SimpleNamespace(manager=m, store=store, factory=factory, scanner=scanner)
    m.stop()


def _plug(ctx, port: str, ids: tuple[int, int] | None = CP210X) -> None:
    ctx.factory.absent.discard(port)
    ctx.scanner.ports[port] = ids
    ctx.manager.poll_ports()


def _unplug(ctx, port: str, read_error: bool = True) -> None:
    """Board abziehen: aus Scanner und Port-Liste; mit ``read_error`` scheitert auch das Lesen."""
    ctx.scanner.ports.pop(port, None)
    ctx.factory.absent.add(port)
    if read_error:
        ctx.factory.port(port).unplug()


# ---------------------------------------------------------------- Bausteine


def test_board_vids_and_filter() -> None:
    assert set(BOARD_VIDS) == {0x10C4, 0x1A86, 0x0403, 0x303A, 0x2341, 0x2A03, 0x067B}
    assert is_board_port(PortInfo("COM5", *CP210X))
    assert is_board_port(PortInfo("COM6", *ESP_NATIVE))
    assert not is_board_port(PortInfo("COM7", 0x1234, 0x0001))  # unbekannter Chip
    assert not is_board_port(PortInfo("COM8"))  # Bluetooth/virtuell: kein USB
    assert not is_board_port(PortInfo("loop://", *CP210X))  # URL-Ports nie
    ignore = IgnoreList.parse(" com7 , 1a86:7523,, ")
    assert ignore.names == {"com7"} and ignore.ids == {CH340} and ignore.text == "com7, 1a86:7523"
    assert not is_board_port(PortInfo("COM7", *CP210X), ignore)  # Name, ohne Schreibweise
    assert not is_board_port(PortInfo("COM9", *CH340), ignore)  # VID:PID
    assert is_board_port(PortInfo("COM9", *CP210X), ignore)
    assert not IgnoreList.parse(None) and not IgnoreList.parse("")


def test_auto_ports_env() -> None:
    assert auto_ports_enabled({})
    assert auto_ports_enabled({"DBGMON_AUTO_PORTS": "on"})
    for off in ("off", "OFF", " 0 ", "false", "no"):
        assert not auto_ports_enabled({"DBGMON_AUTO_PORTS": off})


def test_port_info_from_comports_entry() -> None:
    assert port_info(SimpleNamespace(device="COM3", vid=0x10C4, pid=0xEA60)) == PortInfo("COM3", *CP210X)
    assert port_info(SimpleNamespace(device="COM1")) == PortInfo("COM1")


def test_no_scanner_no_watcher(manager, factory) -> None:
    """Ohne Scanner (Standard) läuft kein Wächter; ``auto`` ist immer falsch."""
    manager.start()
    assert not manager.auto_ports and manager._watch_thread is None
    assert not manager.is_auto_port(PortInfo("COM5", *CP210X))
    manager.poll_ports()  # ohne Scanner: nichts
    assert manager.connections() == []


# ---------------------------------------------------------------- Auftauchen


def test_new_board_port_opens(ctx) -> None:
    m = ctx.manager
    ctx.scanner.ports.update({"COM5": CP210X, "COM6": (0x1234, 0x0001), "COM8": None})
    m.poll_ports()
    conn = connected(m, "COM5")
    st = conn.status()
    assert st["pinned"] is False and st["projects"] == [] and st["baud"] == 115200
    assert m.connection("COM6") is None and m.connection("COM8") is None  # nur bekannte Chips
    assert not any(on for _sig, on in ctx.factory.port("COM5").signal_log)  # kein Reset-Puls
    # dasselbe Board an einer anderen Buchse: weiterer Port, eigene Verbindung
    _plug(ctx, "COM11", ESP_NATIVE)
    connected(m, "COM11")
    assert [c.port for c in m.connections()] == ["COM11", "COM5"]


def test_watcher_thread_scans_on_start(store, factory, scanner) -> None:
    scanner.ports["COM5"] = CP210X
    m = _watched(store, factory, scanner, watch_interval=0.05)
    try:
        m.start()
        connected(m, "COM5")
        calls = scanner.calls
        wait_until(lambda: scanner.calls > calls)  # liest weiter im Takt
    finally:
        m.stop()
    assert m._watch_thread is None and m.connections() == []


def test_ignore_list(store, factory, scanner) -> None:
    m = _watched(store, factory, scanner, ignore_ports=IgnoreList.parse("COM7,1A86:7523"))
    try:
        m.start()
        scanner.ports.update({"COM7": CP210X, "COM9": CH340, "COM5": CP210X})
        m.poll_ports()
        connected(m, "COM5")
        assert m.connection("COM7") is None and m.connection("COM9") is None
        assert m.is_auto_port(PortInfo("COM5", *CP210X)) and not m.is_auto_port(PortInfo("COM7", *CP210X))
        # festgelegt wird ein ignorierter Port trotzdem geöffnet
        m.create("fest", "COM7")
        connected(m, "COM7")
    finally:
        m.stop()


# ---------------------------------------------------------------- wirksamer Port, Verschwinden


def test_project_without_port_gets_board_by_boot_marker(ctx) -> None:
    m, store = ctx.manager, ctx.store
    pid = m.create("frei")["id"]
    mon = m.get("frei")
    assert mon.status()["state"] == "no_port" and mon.status()["port"] is None
    _plug(ctx, "COM5")
    connected(m, "COM5")
    ctx.factory.port("COM5").inject(_marker(pid) + b"\x1b[0;32m22 ] hello\r\n")
    wait_until(lambda: mon.status()["state"] == "connected")
    st = mon.status()
    assert st["port"] == "COM5" and st["port_pinned"] is False and st["board"] == "own"
    wait_until(lambda: "hello" in _texts(store, pid))
    # send/reset gehen an die Verbindung des wirksamen Ports
    n, _line = mon.send("ping")
    assert n == 6 and ctx.factory.port("COM5").written.endswith(b"ping\r\n")

    # abgesteckt: genau eine „unplugged“-Zeile, die Verbindung schließt, Projekt wieder no_port
    _unplug(ctx, "COM5")
    m.poll_ports()
    assert m.connection("COM5") is None
    st = mon.status()
    assert st["state"] == "no_port" and st["port"] is None and st["board"] is None
    unplugged = [t for t in _texts(store, pid) if "unplugged" in t]
    assert unplugged == ["Board unknown on COM5 unplugged — no longer assigned"]

    # an einer anderen Buchse: das Board meldet sich wieder, das Projekt folgt
    _plug(ctx, "COM7")
    ctx.factory.port("COM7").inject(_marker(pid))
    wait_until(lambda: mon.status()["port"] == "COM7")
    assert mon.status()["state"] == "connected"


def test_vanish_reported_once_when_watcher_comes_first(ctx) -> None:
    """Der Port fehlt in der Liste, bevor der Link einen Lesefehler sieht: der Wächter meldet
    das Verschwinden (einmal), dann schließt er."""
    m, store = ctx.manager, ctx.store
    pid = m.create("frei")["id"]
    _plug(ctx, "COM5")
    connected(m, "COM5")
    m.assign("COM5", "frei")
    ser = ctx.factory.port("COM5")
    _unplug(ctx, "COM5", read_error=False)
    m.poll_ports()
    assert m.connection("COM5") is None and not ser.is_open
    assert [t for t in _texts(store, pid) if "unplugged" in t] == [
        "Board unknown on COM5 unplugged — no longer assigned"
    ]


def test_events_on_effective_port_change(ctx) -> None:
    m = ctx.manager
    pid = m.create("frei")["id"]
    events: list[dict] = []
    m.add_listener(lambda p, kind, payload: events.append(payload) if p == pid and kind == "status" else None)
    _plug(ctx, "COM5")
    connected(m, "COM5")
    m.assign("COM5", "frei")
    wait_until(lambda: any(e["port"] == "COM5" for e in events))
    _unplug(ctx, "COM5")
    m.poll_ports()
    wait_until(lambda: events[-1]["port"] is None and events[-1]["state"] == "no_port")


def test_latest_assignment_is_effective_port(ctx) -> None:
    m = ctx.manager
    m.create("frei")
    _plug(ctx, "COM5")
    _plug(ctx, "COM6")
    connected(m, "COM5")
    connected(m, "COM6")
    m.assign("COM5", "frei")
    m.assign("COM6", "frei")
    assert m.get("frei").status()["port"] == "COM6"
    m.assign("COM5", "frei")  # schon zugeordnet: ändert die Reihenfolge nicht
    assert m.get("frei").status()["port"] == "COM6"


def test_pinned_port_stays_when_vanished(ctx) -> None:
    m = ctx.manager
    m.create("fest", "COM5")
    _plug(ctx, "COM5")
    conn = connected(m, "COM5")
    assert conn.status()["pinned"] is True
    _unplug(ctx, "COM5")
    m.poll_ports()
    assert m.connection("COM5") is conn  # bleibt und versucht es weiter (connecting)
    wait_until(lambda: conn.link.status().state == "connecting")
    st = m.get("fest").status()
    assert st["port"] == "COM5" and st["port_pinned"] is True


def test_removing_pin_keeps_auto_connection(ctx) -> None:
    m = ctx.manager
    m.create("fest", "COM5")
    _plug(ctx, "COM5")
    conn = connected(m, "COM5")
    m.update("fest", clear_port=True)
    assert m.connection("COM5") is conn and conn.status()["pinned"] is False
    # ein Port, der kein automatischer ist, schließt wie bisher
    m.create("x", "COM9")
    connected(m, "COM9")
    m.update("x", clear_port=True)
    assert m.connection("COM9") is None


# ---------------------------------------------------------------- Pause


def test_pause_while_released(ctx) -> None:
    m = ctx.manager
    _plug(ctx, "COM5")
    connected(m, "COM5")
    resp = m.release(None, "COM5", 60)
    assert resp["released"] is True and resp["project"] == UNKNOWN_ID  # Freigabe per Port
    _plug(ctx, "COM6")  # z. B. Download-Modus: neuer Port erscheint
    assert m.connection("COM6") is None
    # verschwindet der freigegebene Port, bleibt die Verbindung (das Werkzeug hat ihn)
    _unplug(ctx, "COM5", read_error=False)
    m.poll_ports()
    assert m.connection("COM5") is not None
    st = m.acquire(None, "COM5")
    assert st["id"] == UNKNOWN_ID
    wait_until(lambda: m.connection("COM5").link.status().state == "connecting")
    m.poll_ports()  # nachholen: COM6 öffnet, das verschwundene COM5 schließt
    connected(m, "COM6")
    assert m.connection("COM5") is None


def test_pause_while_identifying(store, factory, scanner) -> None:
    reader = BlockingReader()
    m = _watched(store, factory, scanner, macs=reader)
    try:
        m.start()
        scanner.ports["COM5"] = CP210X
        m.poll_ports()
        connected(m, "COM5")
        t = threading.Thread(target=lambda: m.identify("COM5"), daemon=True)
        t.start()
        assert reader.started.wait(3)
        scanner.ports["COM6"] = ESP_NATIVE
        m.poll_ports()
        assert m.connection("COM6") is None
        reader.go.set()
        t.join(5)
        connected(m, "COM5")
        m.poll_ports()
        connected(m, "COM6")
    finally:
        reader.go.set()
        m.stop()


def test_pause_while_daemon_flash_reserved(ctx) -> None:
    m = ctx.manager
    job = object()
    m._flash.reserve("COM9", job)  # type: ignore[arg-type]  # ein Daemon-Flash belegt einen Port
    try:
        _plug(ctx, "COM5")
        assert m.connection("COM5") is None
    finally:
        m._flash.unreserve("COM9", job)  # type: ignore[arg-type]
    m.poll_ports()
    connected(m, "COM5")


# ---------------------------------------------------------------- Freigabe per Projekt


def test_release_and_acquire_by_project_without_port(ctx) -> None:
    m = ctx.manager
    macs: FakeMacReader = m._mac_reader  # type: ignore[assignment]
    macs.macs["COM5"] = MAC1
    pid = m.create("frei")["id"]
    with pytest.raises(ProjectError) as exc:
        m.release("frei", None, 60)
    assert exc.value.code == "no_port_configured"
    _plug(ctx, "COM5")
    connected(m, "COM5")
    m.assign("COM5", "frei")
    resp = m.release("frei", None, 60)
    assert resp["released"] is True and resp["port"] == "COM5" and resp["project"] == pid
    assert resp["status"]["state"] == "released" and resp["status"]["port"] == "COM5"
    # natives USB meldet sich neu an: die Zuordnung endet, die Freigabe bleibt dem Projekt
    m.connection("COM5").link_port_vanished()
    st = m.get("frei").status()
    assert st["state"] == "released" and st["port"] == "COM5"
    st = m.acquire("frei", None)
    assert st["id"] == pid
    wait_until(lambda: m.connection("COM5").link.status().state == "connected")


# ---------------------------------------------------------------- API und CLI


def test_api_ports_auto_and_connection_pinned(ctx, monkeypatch) -> None:
    fake = [
        SimpleNamespace(
            device="COM5", description="CP2102", hwid="USB VID:PID=10C4:EA60", vid=0x10C4, pid=0xEA60
        ),
        SimpleNamespace(device="COM1", description="Communications Port", hwid="ACPI\\PNP0501"),
    ]
    monkeypatch.setattr(server_mod.list_ports, "comports", lambda: fake)
    _plug(ctx, "COM5")
    with LocalClient(create_app(ctx.manager)) as c:
        ports = {p["port"]: p for p in c.get("/api/ports").json()["ports"]}
        assert ports["COM5"]["auto"] is True and ports["COM1"]["auto"] is False
        wait_until(lambda: c.get("/api/ports").json()["ports"][1]["in_use"])
        [conn] = c.get("/api/connections").json()["connections"]
        assert conn["port"] == "COM5" and conn["pinned"] is False and conn["projects"] == []
        resp = c.post("/api/port/release", json={"port": "COM5", "timeout_s": 30}).json()
        assert resp["released"] is True and resp["project"] == UNKNOWN_ID
        st = c.post("/api/port/acquire", json={"port": "COM5"}).json()
        assert st["id"] == UNKNOWN_ID
        st = c.post("/api/projects", json={"name": "frei"}).json()
        assert st["port"] is None and st["port_pinned"] is False and st["state"] == "no_port"
        resp = c.post("/api/port/release?project=frei", json={})
        assert resp.status_code == 409 and resp.json()["error"]["code"] == "no_port_configured"


def test_cli_port_display() -> None:
    base = {"baud": 115200}
    projects = [
        {**base, "name": "Unknown", "state": "no_port", "port": None, "port_pinned": False, "system": True},
        {**base, "name": "fest", "state": "connected", "port": "COM3", "port_pinned": True},
        {**base, "name": "frei", "state": "connected", "port": "COM5", "port_pinned": False},
        {**base, "name": "weg", "state": "no_port", "port": None, "port_pinned": False},
        {**base, "name": "alt", "state": "no_port", "port": None},  # älterer Daemon ohne port_pinned
    ]
    rows = cli.format_projects(projects)
    cells = {r.split()[0]: r.split()[2] for r in rows[1:]}
    assert cells == {"Unknown": "-", "fest": "COM3", "frei": "COM5", "weg": "(auto)", "alt": "-"}
    assert "COM5 (auto)" in rows[3]
    assert "Port:    COM5 (auto) @ 115200 baud" in cli.format_status({**projects[2], "id": "x"})
    assert "Port:    (auto) @ 115200 baud" in cli.format_status({**projects[3], "id": "x"})
    assert "Port:    (none) @ 115200 baud" in cli.format_status({**projects[0], "id": "x"})
    assert cli._auto_ports_text(True, IgnoreList()) == "Auto ports: on"
    assert cli._auto_ports_text(True, IgnoreList.parse("COM7")) == "Auto ports: on, ignoring COM7"
    assert cli._auto_ports_text(False, IgnoreList()).startswith("Auto ports: off")


def test_cli_help_texts_say_fixed_port(capsys) -> None:
    for argv in (["project", "add", "--help"], ["project", "set", "--help"], ["init", "--help"]):
        with pytest.raises(SystemExit):
            cli.main(argv)
        out = " ".join(capsys.readouterr().out.split())
        assert "fixed COM port (optional)" in out or "fixed port" in out, argv
