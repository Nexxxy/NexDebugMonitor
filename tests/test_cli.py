"""CLI ``dbgmon`` gegen einen echten uvicorn-Daemon (Thread) mit Fake-Serial."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn

from conftest import FakeFactory, FakeMacReader, assign, wait_until
from dbgmon import __version__, cli, projectfile
from dbgmon import server as server_mod
from dbgmon.apiinfo import parse_version
from dbgmon.monitor import CLEARED_TEXT
from dbgmon.projects import ProjectManager
from dbgmon.server import create_app
from dbgmon.store import UNKNOWN_ID, LineFilter, Store

# ---------------------------------------------------------------- Hilfen


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(autouse=True)
def _no_project_env(monkeypatch, tmp_path) -> None:
    """DBGMON_PROJECT/DBGMON_URL der Nutzer-Umgebung und eine .dbgmon.json im Arbeits-
    verzeichnis dürfen die Tests nicht beeinflussen: Jeder Test läuft in einem leeren
    Verzeichnis unter ``tmp_path``."""
    monkeypatch.delenv("DBGMON_PROJECT", raising=False)
    monkeypatch.delenv("DBGMON_URL", raising=False)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)


@pytest.fixture
def daemon(store: Store, factory: FakeFactory, macs: FakeMacReader, manager: ProjectManager, monkeypatch):
    """Daemon mit den Projekten ``a`` (COM3) und ``b`` (COM4); ``DBGMON_PROJECT=a``.

    ``macs`` ist der MAC-Leser des Daemons (ohne Eintrag: kein ESP32, Identität ``failed``)."""
    a = manager.create("a", "COM3")
    b = manager.create("b", "COM4")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(manager), log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        wait_until(lambda: server.started, timeout=10)
        assign(manager, "COM3", a["id"])
        assign(manager, "COM4", b["id"])
        for name in ("a", "b"):
            wait_until(lambda name=name: manager.get(name).status()["session"] == 1)
        url = f"http://127.0.0.1:{port}"
        monkeypatch.setenv("DBGMON_URL", url)
        monkeypatch.setenv("DBGMON_PROJECT", "a")
        yield SimpleNamespace(
            url=url, manager=manager, store=store, factory=factory, macs=macs, a=a["id"], b=b["id"]
        )
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()


@pytest.fixture
def no_daemon(monkeypatch) -> str:
    url = f"http://127.0.0.1:{_free_port()}"
    monkeypatch.setenv("DBGMON_URL", url)
    return url


def _state(manager: ProjectManager, name: str) -> str:
    return manager.get(name).status()["state"]


def _ser(d, port: str = "COM3"):
    return d.factory.port(port)


def _inject(d, data: bytes, expect_text: str, port: str = "COM3", project: str = "a") -> None:
    _ser(d, port).inject(data)
    wait_until(lambda: any(x["text"] == expect_text for x in _all_lines(d, project)))


def _all_lines(d, project: str = "a") -> list[dict]:
    pid = d.manager.get(project).project_id
    return d.store.query_lines(LineFilter(project=pid), 10000)[0]


def _later(delay: float, fn) -> threading.Timer:
    t = threading.Timer(delay, fn)
    t.start()
    return t


def _json_lines(out: str) -> list[dict]:
    return [json.loads(x) for x in out.splitlines() if x.strip()]


def _run(capsys, *argv: str) -> tuple[int, str, str]:
    rc = cli.main(list(argv))
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


class _Tty(io.StringIO):
    """stdin-Ersatz, der ein Terminal vortäuscht (für die Rückfrage)."""

    def isatty(self) -> bool:
        return True


# ---------------------------------------------------------------- Parser, Exit 4


def test_serve_arguments() -> None:
    args = cli.build_parser().parse_args(
        ["serve", "--project", "x", "--port", "COM3", "--baud", "921600"]
        + ["--http-port", "4000", "--db", "x.db"]
    )
    assert (args.project, args.port, args.baud, args.http_port, args.db) == (
        "x",
        "COM3",
        921600,
        4000,
        Path("x.db"),
    )
    assert args.handler is cli.cmd_serve


def test_serve_defaults() -> None:
    args = cli.build_parser().parse_args(["serve"])
    assert (args.project, args.port, args.baud, args.http_port, args.db) == (None, None, None, 3333, None)


def test_command_required_exits_4(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == cli.EXIT_ERROR


@pytest.mark.parametrize(
    "argv",
    [
        ["wait", "WiFi", "--timeout", "abc"],
        ["wait"],
        ["wait", "x", "--timeout", "0"],
        ["lines", "--level", "fatal"],
        ["lines", "--source", "board"],
        ["lines", "--last", "0"],
        ["session", "abc"],
        ["config", "--baud", "9600"],  # entfallen
        ["project"],
        ["project", "add"],
        ["project", "add", "x", "--baud", "0"],
        ["project", "set", "x", "--baud", "-1"],
        ["project", "add", "x", "--id", "kaputt"],
        ["project", "set", "x", "--id", "6f1c0a528d3e4b7a9c215e0d4f7a1b33"],
        ["project", "set", "x", "--no-port", "--port", "COM5"],
        ["init", "--baud", "0"],
        ["init", "a", "b"],
        ["project", "rm"],
        ["release", "--timeout", "0"],
        ["flash", "--timeout", "4000", "--", "x"],
        ["nope"],
        ["status", "--unknown"],
    ],
)
def test_parameter_errors_exit_4(capsys, argv) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == cli.EXIT_ERROR
    assert "error:" in capsys.readouterr().err


def test_flash_without_command_exits_4(capsys) -> None:
    rc, _, err = _run(capsys, "flash", "--")
    assert rc == cli.EXIT_ERROR
    assert "COMMAND missing" in err


def test_json_flag_before_or_after_command() -> None:
    p = cli.build_parser()
    assert p.parse_args(["--json", "status"]).json is True
    assert p.parse_args(["status", "--json"]).json is True
    assert p.parse_args(["status"]).json is False


def test_project_flag_before_or_after_command() -> None:
    p = cli.build_parser()
    assert p.parse_args(["-p", "a", "lines"]).project == "a"
    assert p.parse_args(["lines", "--project", "a"]).project == "a"
    assert p.parse_args(["--project", "a", "send", "x", "-p", "b"]).project == "b"
    assert p.parse_args(["lines"]).project is None


def test_flash_remainder_keeps_command_options() -> None:
    args = cli.build_parser().parse_args(["flash", "--port", "COM3", "--", "pio", "run", "--port", "COM3"])
    assert args.port == "COM3"
    assert args.command[-4:] == ["pio", "run", "--port", "COM3"]


# ---------------------------------------------------------------- Format


LINE = {
    "id": 4711,
    "ts": "2026-11-13T14:02:11.482+01:00",
    "session": 12,
    "source": "device",
    "level": "warn",
    "device_ms": 53120,
    "text": "MQTT reconnect failed",
    "raw": "",
    "partial": False,
}

PROJECT = {
    "id": "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33",
    "name": "wetterstation",
    "state": "released",
    "state_since": "2026-11-13T14:01:58.003+01:00",
    "port": "COM3",
    "baud": 115200,
    "session": None,
    "last_id": 4711,
    "lease_remaining_s": 42.4,
    "last_error": None,
    "created": "2026-11-13T09:30:00.000+01:00",
}


def test_format_line_plain() -> None:
    assert cli.format_line(LINE) == "#4711 14:02:11.482 WARN  [53120] MQTT reconnect failed"


def test_format_line_host_and_color() -> None:
    host = {**LINE, "source": "host", "level": "info", "device_ms": None, "text": "flash start"}
    assert cli.format_line(host) == "#4711 14:02:11.482 INFO  <host> flash start"
    colored = cli.format_line({**LINE, "level": "error"}, color=True)
    assert "\x1b[1;31mERROR\x1b[0m" in colored


def test_no_color_when_not_a_terminal(capsys) -> None:
    out = cli.Output(as_json=False)
    out.line(LINE)
    assert "\x1b[" not in capsys.readouterr().out


def test_format_status_project() -> None:
    rows = cli.format_status(PROJECT)
    assert rows[0] == f"Project: wetterstation ({PROJECT['id']})"
    assert "Port:    COM3 @ 115200 baud" in rows
    assert "Session: (none)" in rows
    assert "Lease:   42 s left" in rows


def test_format_board_line() -> None:
    assert "board:" not in "\n".join(cli.format_status(PROJECT))  # ohne Feld board (älterer Daemon)
    devices = [{"mac": "aa:bb:cc:dd:ee:ff", "label": None, "port": "com3"}]
    own = {**PROJECT, "board": "own", "devices": devices}
    assert cli.format_status(own)[-1] == "board: own (aa:bb:cc:dd:ee:ff)"
    own["devices"][0]["port"] = None  # Gerät steckt nicht: keine MAC
    assert cli.format_board(own) == "board: own"
    other = {**PROJECT, "board": "other", "board_owner": {"id": "x", "name": "PV-EINK"}}
    assert cli.format_board(other) == "board: assigned to project PV-EINK"
    assert cli.format_board({**PROJECT, "board": "unknown"}) == "board: unknown"
    assert cli.format_board({**PROJECT, "board": None}) == "board: -"


def test_format_devices_and_connections() -> None:
    dev = {
        "mac": "aa:bb:cc:dd:ee:ff", "project": {"id": "x", "name": "wetter"}, "label": None,
        "chip": "ESP32-D0WD-V3", "port": "COM3", "first_seen": "2026-11-13T09:31:00.000+01:00",
        "last_seen": "2026-11-13T14:01:58.003+01:00",
    }
    other = {**dev, "mac": "11:22:33:44:55:66", "label": "Küche", "port": None, "chip": None}
    multi = {**other, "mac": "22:22:33:44:55:66", "projects": [
        {"id": "y", "name": "pv", "added": "x", "last_used": "x"},
        {"id": "x", "name": "wetter", "added": "x", "last_used": "x"},
    ]}
    rows = cli.format_devices([dev, other, multi])
    assert rows[0].split() == ["MAC", "LABEL", "PROJECTS", "PORT", "CHIP", "LAST", "SEEN"]
    assert rows[1].split() == [
        "aa:bb:cc:dd:ee:ff", "-", "wetter", "COM3", "ESP32-D0WD-V3", "2026-11-13", "14:01:58",
    ]
    assert rows[2].split()[:5] == ["11:22:33:44:55:66", "Küche", "wetter", "-", "-"]
    assert rows[3].split()[:3] == ["22:22:33:44:55:66", "Küche", "pv,wetter"]  # das letzte zuerst
    conn = {"port": "COM3", "state": "identifying", "identity": "identifying", "mac": None, "project": None}
    assert cli.format_connections([conn])[1].split() == ["COM3", "identifying", "identifying", "-"]


def test_format_projects_table() -> None:
    other = {**PROJECT, "name": "b", "id": "x", "port": None, "state": "connecting", "session": 3,
             "lease_remaining_s": None, "last_error": "kein Port konfiguriert"}
    rows = cli.format_projects([PROJECT, other])
    assert rows[0].split() == ["PROJECT", "STATE", "PORT", "BAUD", "SESSION", "NOTE"]
    assert rows[1].split()[:5] == ["wetterstation", "released", "COM3", "115200", "-"]
    assert rows[1].endswith("lease 42 s left")
    assert rows[2].split()[:5] == ["b", "connecting", "-", "115200", "3"]
    assert rows[2].endswith("kein Port konfiguriert")
    assert "ID" in cli.format_projects([PROJECT], with_id=True)[0].split()


# ---------------------------------------------------------------- Daemon nicht erreichbar


def test_unreachable_exits_3(capsys, no_daemon) -> None:
    rc, out, err = _run(capsys, "status")
    assert rc == cli.EXIT_UNREACHABLE
    assert out == ""
    assert "not reachable" in err and no_daemon in err


def test_url_off_exits_3(capsys, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_URL", "off")
    rc, _, err = _run(capsys, "-p", "a", "lines")
    assert rc == cli.EXIT_UNREACHABLE
    assert "off" in err


def test_missing_project_without_daemon_exits_4(capsys, no_daemon) -> None:
    rc, out, err = _run(capsys, "lines")
    assert rc == cli.EXIT_ERROR
    assert out == ""
    assert "-p/--project" in err and "DBGMON_PROJECT" in err
    assert "Existing projects" not in err


# ---------------------------------------------------------------- Projektangabe


@pytest.mark.parametrize(
    "argv",
    [
        ["lines"],
        ["tail"],
        ["tail", "-f"],
        ["wait", "x", "--timeout", "0.5"],
        ["sessions"],
        ["session", "current"],
        ["send", "x"],
        ["mark", "x"],
        ["release"],
        ["acquire"],
        ["reset"],
        ["clear", "--yes"],
        ["flash", "--", sys.executable, "-c", "import sys; sys.exit(0)"],
        ["identify"],
        ["assign"],
        ["device", "set", "24:0a:c4:12:34:56"],
    ],
)
def test_project_required(capsys, daemon, monkeypatch, argv) -> None:
    monkeypatch.delenv("DBGMON_PROJECT")
    before = len(_all_lines(daemon))
    rc, out, err = _run(capsys, *argv)
    assert rc == cli.EXIT_ERROR
    assert out == ""
    assert "-p/--project" in err and "DBGMON_PROJECT" in err
    assert "Existing projects" in err
    assert re.search(rf"^\s+a\s+{daemon.a}\s+connected\s+COM3", err, re.M)
    assert re.search(rf"^\s+b\s+{daemon.b}\s", err, re.M)
    if argv[0] in ("release", "flash", "identify"):
        assert "--port" in err
    assert len(_all_lines(daemon)) == before  # nichts passiert
    assert _state(daemon.manager, "a") == "connected"


def test_project_required_without_projects(capsys, daemon, monkeypatch) -> None:
    monkeypatch.delenv("DBGMON_PROJECT")
    for name in ("a", "b"):
        daemon.manager.delete(name)
    rc, _, err = _run(capsys, "lines")
    assert rc == cli.EXIT_ERROR
    assert "no projects yet" in err and "project add" in err


def test_project_option_overrides_env(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "-p", "b", "mark", "nach b", "--json")
    assert rc == 0
    assert _json_lines(out)[0]["line"]["text"] == "nach b"
    rc, out, _ = _run(capsys, "mark", "nach B", "--project", "B")  # Name ohne Schreibweise, nach dem Befehl
    assert rc == 0
    assert [x["text"] for x in _all_lines(daemon, "b") if x["source"] == "host"] == ["nach b", "nach B"]
    assert [x for x in _all_lines(daemon, "a") if x["source"] == "host"] == []


def test_project_by_uuid(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "-p", daemon.b, "mark", "per id", "--json")
    assert rc == 0
    assert "per id" in [x["text"] for x in _all_lines(daemon, "b")]


def test_unknown_project_exits_4(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "-p", "zzz", "lines")
    assert rc == cli.EXIT_ERROR
    assert "not_found" in err


# ---------------------------------------------------------------- status, ports, projects


def test_status_all_projects(capsys, daemon, monkeypatch) -> None:
    monkeypatch.delenv("DBGMON_PROJECT")
    rc, out, _ = _run(capsys, "status")
    assert rc == 0
    rows = out.splitlines()
    assert rows[0].split()[:2] == ["PROJECT", "STATE"]
    assert rows[1].split()[:3] == ["Unknown", "no_port", "-"]  # System-Projekt zuerst
    assert rows[2].split()[:4] == ["a", "connected", "COM3", "115200"]
    assert rows[3].split()[:4] == ["b", "connected", "COM4", "115200"]
    assert rows[-1] == f"dbgmon {__version__}"
    rc, out, _ = _run(capsys, "status", "--json")
    (st,) = _json_lines(out)
    assert set(st) == {"version", "projects", "connections"}
    assert [p["name"] for p in st["projects"]] == ["Unknown", "a", "b"]
    assert [c["port"] for c in st["connections"]] == ["COM3", "COM4"]


def test_status_one_project(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "status")  # DBGMON_PROJECT=a
    assert rc == 0
    assert f"a ({daemon.a})" in out and "connected" in out and "COM3 @ 115200" in out
    assert out.splitlines()[-1] == "board: own"  # zugeordnet per Auswahl, keine MAC bekannt
    rc, out, _ = _run(capsys, "-p", "b", "status", "--json")
    (st,) = _json_lines(out)
    assert st["id"] == daemon.b and st["port"] == "COM4" and "version" not in st


def test_status_connections_table_and_board_line(capsys, daemon, monkeypatch) -> None:
    daemon.store.upsert_device(MAC1, daemon.a)
    daemon.macs.macs["COM3"] = MAC1
    daemon.manager.identify("COM3")
    rc, out, _ = _run(capsys, "status")  # DBGMON_PROJECT=a
    assert rc == 0 and out.splitlines()[-1] == f"board: own ({MAC1})"
    daemon.manager.assign("COM4", "a")  # COM4 gehört jetzt a, b trägt ihn ein
    rc, out, _ = _run(capsys, "-p", "b", "status")
    assert out.splitlines()[-1] == "board: assigned to project a"
    assert "standby" in out

    monkeypatch.delenv("DBGMON_PROJECT")
    rc, out, _ = _run(capsys, "status")
    rows = out.splitlines()
    i = rows.index("") + 1  # Leerzeile, dann die Tabelle der Verbindungen
    assert rows[i].split() == ["PORT", "STATE", "MAC", "PROJECT"]
    assert rows[i + 1].split() == ["COM3", "connected", MAC1, "a"]
    assert rows[i + 2].split() == ["COM4", "connected", "unknown", "a"]
    assert rows[-1] == f"dbgmon {__version__}"
    assert not any(x.startswith("board:") for x in rows)


# ---------------------------------------------------------------- handshake, --version


def _known_versions() -> tuple[str, str, str]:
    """(gleich, nur PATCH verschieden, MAJOR verschieden) relativ zu ``__version__``."""
    major, minor, patch = parse_version(__version__)
    return __version__, f"{major}.{minor}.{patch + 1}", f"{major + 1}.{minor}.{patch}"


def test_handshake_text(capsys, daemon, monkeypatch) -> None:
    monkeypatch.delenv("DBGMON_PROJECT")  # daemonweit, kein Projekt nötig
    same, patch, major = _known_versions()
    entry = server_mod.docs_paths()["entry"]
    assert entry is not None

    rc, out, err = _run(capsys, "handshake")
    assert rc == 0 and err == ""
    assert out.splitlines() == [f"debugMonitor {__version__}", f"Docs: {entry}"]

    rc, out, _ = _run(capsys, "handshake", "--known", same)
    assert rc == 0
    assert out.splitlines() == [
        f"debugMonitor {__version__}",
        f"Version unchanged ({__version__})",
        f"Docs: {entry}",
    ]

    rc, out, _ = _run(capsys, "handshake", "--known", patch)
    assert rc == 0  # geänderte Version ist kein Fehler
    assert out.splitlines() == [
        f"debugMonitor {__version__}",
        f"Version changed: {patch} -> {__version__} (compatible)",
        "Review the spec before continuing.",
        f"Docs: {entry}",
    ]

    rc, out, _ = _run(capsys, "handshake", "--known", major)
    assert rc == 0
    assert out.splitlines()[1:] == [
        f"Version changed: {major} -> {__version__} (BREAKING)",
        "Review the spec before continuing.",
        f"Docs: {entry}",
    ]


def test_handshake_json(capsys, daemon, monkeypatch) -> None:
    _, patch, _ = _known_versions()
    rc, out, _ = _run(capsys, "handshake", "--known", patch, "--json")  # DBGMON_PROJECT=a
    assert rc == 0
    (resp,) = _json_lines(out)
    project = resp.pop("project")
    assert resp == {
        "service": "debugMonitor",
        "version": __version__,
        "client_version": patch,
        "spec_changed": True,
        "breaking": False,
        "docs": server_mod.docs_paths(),
    }
    assert project["id"] == daemon.a and project["board"] == "own"
    monkeypatch.delenv("DBGMON_PROJECT")
    rc, out, _ = _run(capsys, "--json", "handshake")
    (resp,) = _json_lines(out)
    assert resp["client_version"] is None and resp["spec_changed"] is None and resp["breaking"] is None
    assert resp["project"] is None


def test_handshake_board_line(capsys, daemon, monkeypatch, requests_log) -> None:
    """Mit Projekt aus der Projektauswahl: ``project`` geht mit, am Ende die ``board:``-Zeile."""
    entry = server_mod.docs_paths()["entry"]
    rc, out, err = _run(capsys, "handshake")  # DBGMON_PROJECT=a, COM3 ist a zugeordnet
    assert rc == 0 and err == ""
    assert out.splitlines() == [f"debugMonitor {__version__}", f"Docs: {entry}", "board: own"]
    assert requests_log[-1] == ("GET", "/api/handshake", {"version": None, "project": "a"})

    _board_of(daemon, daemon.b)  # COM3: Board von b — nach dem Identifizieren gehört die Verbindung b
    daemon.manager.identify("COM3")
    rc, out, _ = _run(capsys, "handshake")
    assert out.splitlines()[-1] == "board: assigned to project b"
    rc, out, _ = _run(capsys, "-p", "b", "handshake")  # b trägt COM4 ein, dort steckt keins von b
    assert out.splitlines()[-1] == "board: own"  # COM4 ist b zugeordnet (select)

    daemon.manager.create("ohne")
    rc, out, _ = _run(capsys, "-p", "ohne", "handshake")
    assert out.splitlines()[-1] == "board: -"

    monkeypatch.delenv("DBGMON_PROJECT")
    rc, out, _ = _run(capsys, "handshake")
    assert not any(x.startswith("board:") for x in out.splitlines())
    assert requests_log[-1][2].get("project") is None

    rc, _, err = _run(capsys, "-p", "zzz", "handshake")
    assert rc == cli.EXIT_ERROR and "not_found" in err


@pytest.mark.parametrize(
    "value", ["1", "1.0", "1.0.0.0", "v1.0.0", "x.y.z", "1.0.", ".1.0", "-1.0.0", "1.0.0-rc1"]
)
def test_handshake_invalid_known_exits_4(capsys, no_daemon, value) -> None:
    with pytest.raises(SystemExit) as exc:  # lokal geprüft, ohne Anfrage an den Daemon
        cli.main(["handshake", f"--known={value}"])
    assert exc.value.code == cli.EXIT_ERROR
    err = capsys.readouterr().err
    assert "error:" in err and "MAJOR.MINOR.PATCH" in err


def test_handshake_unreachable_exits_3(capsys, no_daemon) -> None:
    rc, out, err = _run(capsys, "handshake", "--known", __version__)
    assert rc == cli.EXIT_UNREACHABLE
    assert out == "" and "not reachable" in err


def test_version_option(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"dbgmon {__version__}"


def test_help_mentions_api_docs(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = capsys.readouterr().out
    assert "howto_api.md" in out and "handshake" in out


def test_ports(capsys, daemon, monkeypatch) -> None:
    fake = [SimpleNamespace(device="COM3", description="CP210x", hwid="USB VID:PID=10C4:EA60")]
    monkeypatch.setattr(server_mod.list_ports, "comports", lambda: fake)
    rc, out, _ = _run(capsys, "ports")
    assert rc == 0
    assert "COM3" in out and "CP210x" in out and "opened by project a" in out
    rc, out, _ = _run(capsys, "--json", "ports")
    assert _json_lines(out) == [
        {
            "port": "COM3",
            "description": "CP210x",
            "hwid": "USB VID:PID=10C4:EA60",
            "in_use": True,
            "used_by": "a",
            "mac": None,
            "auto": False,  # ohne Port-Wächter öffnet der Daemon nichts automatisch
        }
    ]


def test_ports_marks_auto_ports(capsys, daemon, monkeypatch) -> None:
    """``ports`` markiert Ports, die der Port-Wächter öffnet (``auto: true``)."""
    fake = [
        SimpleNamespace(
            device="COM5", description="CP2102", hwid="USB VID:PID=10C4:EA60", vid=0x10C4, pid=0xEA60
        ),
        SimpleNamespace(device="COM7", description="BT", hwid="BTHENUM"),
    ]
    monkeypatch.setattr(server_mod.list_ports, "comports", lambda: fake)
    monkeypatch.setattr(daemon.manager, "is_auto_port", lambda info: info.vid == 0x10C4)
    rc, out, _ = _run(capsys, "ports")
    assert rc == 0
    com5, com7 = out.splitlines()
    assert com5.endswith("USB VID:PID=10C4:EA60  (auto)") and "(auto)" not in com7


def test_projects(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "projects")
    assert rc == 0
    rows = out.splitlines()
    assert rows[0].split()[:3] == ["PROJECT", "ID", "STATE"]
    assert rows[1].split()[:3] == ["Unknown", UNKNOWN_ID, "no_port"]  # System-Projekt zuerst
    assert rows[2].split()[:3] == ["a", daemon.a, "connected"]
    assert rows[3].split()[:3] == ["b", daemon.b, "connected"]
    rc, out, _ = _run(capsys, "projects", "--json")
    assert [p["id"] for p in _json_lines(out)] == [UNKNOWN_ID, daemon.a, daemon.b]


def test_projects_only_system_project(capsys, daemon) -> None:
    for name in ("a", "b"):
        daemon.manager.delete(name)
    rc, out, _ = _run(capsys, "projects")
    assert rc == 0
    rows = out.splitlines()
    assert len(rows) == 2 and rows[1].split()[:2] == ["Unknown", UNKNOWN_ID]
    rc, out, _ = _run(capsys, "projects", "--json")
    assert rc == 0 and [p["id"] for p in _json_lines(out)] == [UNKNOWN_ID]


# ---------------------------------------------------------------- project add/set/rm


def test_project_add(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "project", "add", "neu", "--port", "COM9", "--baud", "9600", "--json")
    assert rc == 0
    st = _json_lines(out)[0]
    assert (st["name"], st["port"], st["baud"]) == ("neu", "COM9", 9600)
    wait_until(lambda: _state(daemon.manager, "neu") == "connected")
    rc, out, _ = _run(capsys, "project", "add", "ohne")
    assert rc == 0
    # ohne festen Port: der Port wird automatisch gefunden, noch steckt kein Board
    assert re.match(r"Project:\s+ohne \(", out) and "(auto) @ 115200 baud" in out


def test_project_add_errors(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "project", "add", "A")
    assert rc == cli.EXIT_ERROR and "name_taken" in err
    rc, _, err = _run(capsys, "project", "add", "x" * 41)
    assert rc == cli.EXIT_ERROR and "invalid_param" in err


def test_project_set(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "project", "set", "b", "--name", "neu b", "--json")
    assert rc == 0
    assert _json_lines(out)[0]["name"] == "neu b"
    rc, out, _ = _run(capsys, "project", "set", "neu b", "--port", "COM7", "--baud", "9600", "--json")
    assert rc == 0
    st = _json_lines(out)[0]
    assert (st["id"], st["port"], st["baud"]) == (daemon.b, "COM7", 9600)
    wait_until(lambda: _state(daemon.manager, "neu b") == "connected")
    assert daemon.factory.port("COM7").baudrate == 9600


def test_project_set_errors(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "project", "set", "b")
    assert rc == cli.EXIT_ERROR and "nothing to change" in err
    rc, _, err = _run(capsys, "project", "set", "zzz", "--baud", "9600")
    assert rc == cli.EXIT_ERROR and "not_found" in err


def test_project_set_no_port(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "project", "set", "b", "--no-port", "--baud", "9600", "--json")
    assert rc == 0
    st = _json_lines(out)[0]
    assert st["port"] is None and st["state"] == "no_port" and st["baud"] == 9600
    assert st["last_error"] is None and "taken_from" not in st
    assert not daemon.factory.port("COM4").is_open
    rc, out, _ = _run(capsys, "projects")
    row = next(x for x in out.splitlines() if x.startswith("b "))
    assert rc == 0 and "no_port" in row
    rc, out, _ = _run(capsys, "-p", "b", "sessions")
    assert rc == 0 and "(port_removed)" in out


def test_project_shares_port(capsys, daemon) -> None:
    """Mehrere Projekte am selben Port: ``add``/``set`` klappen ohne Rückfrage; ``--take-over``
    gibt es nicht mehr."""
    rc, out, err = _run(capsys, "project", "add", "c", "--port", "com3", "--json")
    assert rc == 0, err
    st = _json_lines(out)[0]
    assert st["port"] == "com3" and st["board"] == "other" and st["board_owner"]["name"] == "a"
    assert _state(daemon.manager, "a") == "connected"
    rc, out, err = _run(capsys, "project", "set", "b", "--port", "COM3")
    assert rc == 0, err
    assert daemon.manager.get("b").port == "COM3" and daemon.manager.get("a").port == "COM3"
    assert len(daemon.manager.connections()) == 1
    for argv in (("project", "add", "d", "--take-over"), ("project", "set", "b", "--take-over"),
                 ("init", "--take-over")):
        with pytest.raises(SystemExit):
            cli.main(list(argv))
        capsys.readouterr()


def test_project_rm_needs_confirmation_without_tty(capsys, daemon) -> None:
    rc, out, err = _run(capsys, "project", "rm", "b")
    assert rc == cli.EXIT_ERROR
    assert out == "" and "--yes" in err
    assert daemon.manager.exists(daemon.b)


def test_project_rm_yes(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "project", "rm", "b", "--yes")
    assert rc == 0 and out.strip() == "Project b deleted"
    assert not daemon.manager.exists(daemon.b)
    rc, out, _ = _run(capsys, "project", "rm", daemon.a, "--yes", "--json")
    assert _json_lines(out) == [{"deleted": True}]
    rc, _, err = _run(capsys, "project", "rm", "zzz", "--yes")
    assert rc == cli.EXIT_ERROR and "not_found" in err


def test_project_rm_prompt(capsys, daemon, monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdin", _Tty("n\n"))
    rc, _, err = _run(capsys, "project", "rm", "b")
    assert rc == cli.EXIT_ERROR
    assert "delete project b with all its lines and sessions? [y/N]" in err and "aborted" in err
    assert daemon.manager.exists(daemon.b)
    monkeypatch.setattr(sys, "stdin", _Tty("j\n"))  # nur englische Antworten zählen
    rc, _, err = _run(capsys, "project", "rm", "b")
    assert rc == cli.EXIT_ERROR and "aborted" in err
    assert daemon.manager.exists(daemon.b)
    monkeypatch.setattr(sys, "stdin", _Tty("y\n"))
    rc, out, _ = _run(capsys, "project", "rm", "b")
    assert rc == 0 and "deleted" in out
    assert not daemon.manager.exists(daemon.b)


ID_X = "6f1c0a52-8d3e-4b7a-9c21-5e0d4f7a1b33"


def test_project_add_with_id(capsys, daemon) -> None:
    rc, out, err = _run(capsys, "project", "add", "fw", "--id", ID_X.upper(), "--port", "COM9", "--json")
    assert rc == 0 and err == ""
    st = _json_lines(out)[0]
    assert (st["id"], st["name"], st["port"]) == (ID_X, "fw", "COM9")
    rc, out, err = _run(capsys, "project", "add", "anders", "--id", ID_X, "--port", "COM8")
    assert rc == 0
    assert "project already exists" in err and ID_X in err
    assert f"fw ({ID_X})" in out and "COM9" in out  # unverändert
    assert daemon.manager.get(ID_X).port == "COM9"


def test_project_add_with_new_id_name_taken(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "project", "add", "a", "--id", ID_X)
    assert rc == cli.EXIT_ERROR and "name_taken" in err
    assert f"dbgmon project set a --id {ID_X}" in err


def test_project_set_id(capsys, daemon) -> None:
    _inject(daemon, b"vorher\r\n", "vorher")
    rc, out, _ = _run(capsys, "project", "set", "a", "--id", ID_X, "--json")
    assert rc == 0 and _json_lines(out)[0]["id"] == ID_X
    rc, out, _ = _run(capsys, "-p", ID_X, "lines", "--json", "--source", "device")
    assert "vorher" in [x["text"] for x in _json_lines(out)]
    rc, _, err = _run(capsys, "-p", daemon.a, "lines")
    assert rc == cli.EXIT_ERROR and "not_found" in err
    rc, _, err = _run(capsys, "project", "set", "b", "--id", ID_X)
    assert rc == cli.EXIT_ERROR and "id_taken" in err


# ---------------------------------------------------------------- Projekt-Datei .dbgmon.json


def _write_file(directory: Path, project_id: str, name: str = "fw") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    return projectfile.write_project_file(directory / projectfile.PROJECT_FILE, project_id, name).path


def test_project_file_write_format(tmp_path) -> None:
    path = _write_file(tmp_path, ID_X.upper(), "Wetter ä")
    raw = path.read_bytes()
    assert raw.endswith(b"}\n") and b"\r\n" not in raw  # LF, Zeilenende am Schluss
    assert raw.decode("utf-8") == f'{{\n  "id": "{ID_X}",\n  "name": "Wetter ä"\n}}\n'
    pf = projectfile.read_project_file(path)
    assert (pf.id, pf.name, pf.path) == (ID_X, "Wetter ä", path)


def test_project_file_found_upwards(tmp_path) -> None:
    top = _write_file(tmp_path / "repo", ID_X)
    deep = tmp_path / "repo" / "src" / "lib"
    deep.mkdir(parents=True)
    assert projectfile.find_project_file(deep) == top
    nearer = _write_file(tmp_path / "repo" / "src", "0b5e7a9c-1d2f-4a6b-8c3d-9e0f1a2b3c4d")
    assert projectfile.find_project_file(deep) == nearer  # die erste gefundene gilt
    assert projectfile.find_project_file(tmp_path) is None
    (tmp_path / "leer" / projectfile.PROJECT_FILE).mkdir(parents=True)  # Verzeichnis zählt nicht
    assert projectfile.find_project_file(tmp_path / "leer") is None


@pytest.mark.parametrize(
    "content",
    [
        "{kaputt",
        "[]",
        '{"name": "fw"}',
        '{"id": "keine-uuid", "name": "fw"}',
        f'{{"id": "{ID_X}"}}',
        f'{{"id": "{ID_X}", "name": "  "}}',
        f'{{"id": "{ID_X}", "name": 5}}',
    ],
)
def test_project_file_invalid(tmp_path, content) -> None:
    path = tmp_path / projectfile.PROJECT_FILE
    path.write_text(content, encoding="utf-8")
    with pytest.raises(projectfile.ProjectFileError) as exc:
        projectfile.read_project_file(path)
    assert exc.value.path == path and str(path) in str(exc.value)


def test_project_from_file_resolution_order(capsys, daemon, monkeypatch) -> None:
    """-p > DBGMON_PROJECT > .dbgmon.json (gesucht ab dem aktuellen Verzeichnis aufwärts)."""
    repo = Path.cwd() / "firmware"
    _write_file(repo, daemon.b, "b")
    deep = repo / "src" / "app"
    deep.mkdir(parents=True)
    monkeypatch.chdir(deep)

    monkeypatch.delenv("DBGMON_PROJECT")
    assert _run(capsys, "mark", "aus Datei")[0] == 0
    monkeypatch.setenv("DBGMON_PROJECT", "a")
    assert _run(capsys, "mark", "aus Umgebung")[0] == 0
    monkeypatch.setenv("DBGMON_PROJECT", "b")
    assert _run(capsys, "-p", "a", "mark", "aus Option")[0] == 0
    assert _host_texts(daemon, "b") == ["aus Datei"]
    assert _host_texts(daemon) == ["aus Umgebung", "aus Option"]

    monkeypatch.delenv("DBGMON_PROJECT")
    rc, out, _ = _run(capsys, "status", "--json")
    assert rc == 0 and _json_lines(out)[0]["id"] == daemon.b  # status zeigt das Projekt der Datei


def test_broken_project_file_exits_4(capsys, daemon, monkeypatch) -> None:
    path = Path.cwd() / projectfile.PROJECT_FILE
    path.write_text('{"id": "kaputt", "name": "fw"}', encoding="utf-8")
    monkeypatch.delenv("DBGMON_PROJECT")
    rc, out, err = _run(capsys, "lines")
    assert rc == cli.EXIT_ERROR and out == ""
    assert str(path) in err and "invalid" in err
    # mit -p oder DBGMON_PROJECT wird die Datei gar nicht gelesen
    assert _run(capsys, "-p", "a", "lines")[0] == 0
    monkeypatch.setenv("DBGMON_PROJECT", "a")
    assert _run(capsys, "lines")[0] == 0
    # flash ohne --port: Exit 4, BEFEHL läuft nicht
    monkeypatch.delenv("DBGMON_PROJECT")
    rc, _, err = _run(capsys, "flash", "--", sys.executable, "-c", "import sys; sys.exit(9)")
    assert rc == cli.EXIT_ERROR and str(path) in err


def test_project_file_unknown_id_hints_init(capsys, daemon, monkeypatch) -> None:
    path = _write_file(Path.cwd(), ID_X)
    monkeypatch.delenv("DBGMON_PROJECT")
    rc, _, err = _run(capsys, "lines")
    assert rc == cli.EXIT_ERROR and "not_found" in err
    assert "dbgmon init" in err and str(path) in err
    # andere not_found-Fehler (z. B. Sitzung) bekommen keinen init-Hinweis
    rc, _, err = _run(capsys, "-p", "a", "session", "99")
    assert rc == cli.EXIT_ERROR and "dbgmon init" not in err


def test_missing_project_mentions_init(capsys, no_daemon) -> None:
    rc, _, err = _run(capsys, "lines")
    assert rc == cli.EXIT_ERROR and "dbgmon init" in err and ".dbgmon.json" in err


def test_flash_uses_project_file(capsys, daemon, monkeypatch) -> None:
    _write_file(Path.cwd(), daemon.b, "b")
    monkeypatch.delenv("DBGMON_PROJECT")
    rc, _, _ = _run(capsys, "flash", "--", sys.executable, "-c", _CHILD, "b")
    assert rc == 3  # Port von b war während des Laufs freigegeben
    assert _host_texts(daemon, "b") == ["flash start", "flash end rc=3"]


# ---------------------------------------------------------------- init


def _fw_dir(monkeypatch, name: str = "wetterstation") -> Path:
    d = Path.cwd() / name
    d.mkdir()
    monkeypatch.chdir(d)
    return d


def test_init_new_file_and_project(capsys, daemon, monkeypatch) -> None:
    d = _fw_dir(monkeypatch)
    monkeypatch.delenv("DBGMON_PROJECT")
    rc, out, err = _run(capsys, "init", "--port", "COM8", "--baud", "9600")
    assert rc == 0, err
    pf = projectfile.read_project_file(d / projectfile.PROJECT_FILE)
    assert pf.name == "wetterstation" and uuid.UUID(pf.id).version == 4
    assert "(created)" in out and "project created" in out and f"wetterstation ({pf.id})" in out
    mon = daemon.manager.get(pf.id)
    assert mon.name == "wetterstation" and mon.port == "COM8" and mon.status()["baud"] == 9600
    assert "port" not in json.loads((d / projectfile.PROJECT_FILE).read_text(encoding="utf-8"))
    # danach wählt die Datei das Projekt
    assert _run(capsys, "mark", "hallo")[0] == 0
    assert _host_texts(daemon, "wetterstation") == ["hallo"]


def test_init_existing_file_twice(capsys, daemon, monkeypatch) -> None:
    d = _fw_dir(monkeypatch)
    rc, out, _ = _run(capsys, "init", "Wetter", "--json")
    assert rc == 0
    first = _json_lines(out)[0]
    assert first["file_created"] is True and first["project_created"] is True
    assert first["file"] == str(d / projectfile.PROJECT_FILE) and first["project"]["name"] == "Wetter"
    content = (d / projectfile.PROJECT_FILE).read_bytes()

    sub = d / "src"
    sub.mkdir()
    monkeypatch.chdir(sub)  # die Datei wird aufwärts gefunden, nicht neu angelegt
    rc, out, _ = _run(capsys, "init", "--json")
    assert rc == 0
    second = _json_lines(out)[0]
    assert second["file_created"] is False and second["project_created"] is False
    assert second["project"]["id"] == first["project"]["id"]
    assert not (sub / projectfile.PROJECT_FILE).exists()
    assert (d / projectfile.PROJECT_FILE).read_bytes() == content
    rc, out, _ = _run(capsys, "init", "wetter")  # gleicher Name, andere Schreibweise: ok
    assert rc == 0 and "(found)" in out and "project already existed" in out
    assert [m.name for m in daemon.manager.monitors].count("Wetter") == 1


def test_init_name_differs_from_file(capsys, daemon, monkeypatch) -> None:
    d = _fw_dir(monkeypatch)
    path = _write_file(d, ID_X, "fw")
    rc, out, err = _run(capsys, "init", "anders")
    assert rc == cli.EXIT_ERROR and out == ""
    assert "anders" in err and "fw" in err and str(path) in err
    assert not daemon.manager.exists(ID_X)  # nichts beim Daemon angelegt
    assert projectfile.read_project_file(path).name == "fw"


def test_init_port_on_existing_project(capsys, daemon, monkeypatch) -> None:
    d = _fw_dir(monkeypatch)
    _write_file(d, ID_X, "fw")
    daemon.manager.create("fw", None, None, ID_X)  # auf diesem Rechner schon angelegt, ohne Port
    rc, out, _ = _run(capsys, "init", "--port", "COM8", "--json")
    assert rc == 0
    resp = _json_lines(out)[0]
    assert resp["project_created"] is False and resp["project"]["port"] == "COM8"
    wait_until(lambda: _state(daemon.manager, "fw") == "connected")
    assert daemon.factory.port("COM8").baudrate == 115200


def test_init_on_shared_port(capsys, daemon, monkeypatch) -> None:
    """``init`` mit einem Port, den schon ein anderes Projekt einträgt: kein Konflikt."""
    d = _fw_dir(monkeypatch)
    rc, out, err = _run(capsys, "init", "--port", "COM3", "--json")
    assert rc == 0, err
    resp = _json_lines(out)[0]
    pf = projectfile.read_project_file(d / projectfile.PROJECT_FILE)
    assert resp["project_created"] is True and resp["project"]["id"] == pf.id
    assert resp["project"]["port"] == "COM3" and resp["project"]["board"] == "other"
    assert daemon.manager.get("a").port == "COM3"
    # der Flash-Hook per Port findet das zugeordnete Projekt
    rc, out, _ = _run(capsys, "release", "--port", "COM3", "--json")
    assert rc == 0 and _json_lines(out)[0]["project"] == daemon.a


def test_init_existing_project_with_other_name_hints(capsys, daemon, monkeypatch) -> None:
    d = _fw_dir(monkeypatch)
    _write_file(d, daemon.b, "fw")
    rc, out, err = _run(capsys, "init")
    assert rc == 0 and "project already existed" in out
    assert "named b in the daemon" in err


def test_init_name_taken(capsys, daemon, monkeypatch) -> None:
    d = _fw_dir(monkeypatch, "a")  # Verzeichnisname = Name eines Projekts mit anderer id
    rc, _, err = _run(capsys, "init")
    assert rc == cli.EXIT_ERROR and "name_taken" in err
    pf = projectfile.read_project_file(d / projectfile.PROJECT_FILE)
    assert f"dbgmon project set a --id {pf.id}" in err
    # der Vorschlag funktioniert: danach findet init das Projekt
    assert _run(capsys, "project", "set", "a", "--id", pf.id)[0] == 0
    rc, out, _ = _run(capsys, "init", "--json")
    assert rc == 0 and _json_lines(out)[0]["project"]["id"] == pf.id


def test_init_without_daemon_writes_file(capsys, no_daemon, monkeypatch) -> None:
    d = _fw_dir(monkeypatch)
    rc, out, err = _run(capsys, "init")
    assert rc == cli.EXIT_UNREACHABLE and out == ""
    path = d / projectfile.PROJECT_FILE
    assert path.is_file() and str(path) in err and "not reachable" in err
    assert projectfile.read_project_file(path).name == "wetterstation"


def test_init_invalid_default_name(capsys, no_daemon, monkeypatch) -> None:
    d = _fw_dir(monkeypatch, "x" * 41)
    rc, _, err = _run(capsys, "init")
    assert rc == cli.EXIT_ERROR and "specify NAME" in err
    assert not (d / projectfile.PROJECT_FILE).exists()


def test_init_broken_file(capsys, no_daemon, monkeypatch) -> None:
    d = _fw_dir(monkeypatch)
    (d / projectfile.PROJECT_FILE).write_text("nicht json", encoding="utf-8")
    rc, _, err = _run(capsys, "init")
    assert rc == cli.EXIT_ERROR and str(d / projectfile.PROJECT_FILE) in err


# ---------------------------------------------------------------- clear


def test_clear_yes(capsys, daemon) -> None:
    _fill(daemon)
    _inject(daemon, b"in b\r\n", "in b", port="COM4", project="b")
    rc, out, _ = _run(capsys, "clear", "--yes", "--json")
    assert rc == 0
    resp = _json_lines(out)[0]
    assert resp["cleared"]["lines"] >= 3 and resp["cleared"]["sessions"] >= 1
    assert resp["project"]["id"] == daemon.a
    texts = [x["text"] for x in _all_lines(daemon)]
    assert "sensor dead" not in texts and CLEARED_TEXT in texts
    assert "in b" in [x["text"] for x in _all_lines(daemon, "b")]
    rc, out, _ = _run(capsys, "-p", "b", "clear", "--yes")
    assert rc == 0 and re.fullmatch(r"Project b cleared: \d+ lines, \d+ sessions deleted\n", out)


def test_clear_needs_confirmation(capsys, daemon, monkeypatch) -> None:
    _fill(daemon)
    rc, out, err = _run(capsys, "clear")
    assert rc == cli.EXIT_ERROR and out == "" and "--yes" in err
    monkeypatch.setattr(sys, "stdin", _Tty("\n"))  # Vorgabe: nein
    rc, _, err = _run(capsys, "clear")
    assert rc == cli.EXIT_ERROR and "all lines and sessions of a" in err
    assert "sensor dead" in [x["text"] for x in _all_lines(daemon)]
    monkeypatch.setattr(sys, "stdin", _Tty("yes\n"))
    rc, out, _ = _run(capsys, "clear")
    assert rc == 0 and "cleared" in out
    assert "sensor dead" not in [x["text"] for x in _all_lines(daemon)]


def test_clear_unknown_project(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "-p", "zzz", "clear", "--yes")
    assert rc == cli.EXIT_ERROR and "not_found" in err


# ---------------------------------------------------------------- lines, tail


def _fill(d) -> None:
    _inject(
        d,
        b"\x1b[0;32m100 ] booting\r\n"
        b"\x1b[0;34m53120 ] MQTT reconnect failed\r\n"
        b"\x1b[0;31m53200 ] sensor dead\r\n",
        "sensor dead",
    )


def test_lines_text(capsys, daemon) -> None:
    _fill(daemon)
    rc, out, _ = _run(capsys, "lines", "--level", "warn")
    assert rc == 0
    rows = out.splitlines()
    assert len(rows) == 2
    assert re.fullmatch(r"#\d+ \d\d:\d\d:\d\d\.\d{3} WARN  \[53120\] MQTT reconnect failed", rows[0])
    assert rows[1].endswith("ERROR [53200] sensor dead")


def test_lines_json_and_filters(capsys, daemon) -> None:
    _fill(daemon)
    rc, out, _ = _run(capsys, "lines", "--json", "--source", "device", "--grep", "(?i)MQTT|BOOT")
    assert rc == 0
    lines = _json_lines(out)
    assert [x["text"] for x in lines] == ["booting", "MQTT reconnect failed"]
    assert all(set(x) >= {"id", "ts", "session", "source", "level", "device_ms", "text"} for x in lines)
    rc, out, _ = _run(capsys, "lines", "--json", "--after", str(lines[0]["id"]), "--last", "1")
    assert [x["text"] for x in _json_lines(out)] == ["sensor dead"]


def test_lines_only_of_project(capsys, daemon) -> None:
    _fill(daemon)
    rc, out, _ = _run(capsys, "-p", "b", "lines", "--source", "device", "--json")
    assert rc == 0 and _json_lines(out) == []


def test_lines_truncated_hint(capsys, daemon) -> None:
    _fill(daemon)
    rc, out, err = _run(capsys, "lines", "--last", "1")
    assert rc == 0 and len(out.splitlines()) == 1
    assert "truncated" in err


def test_lines_api_errors_exit_4(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "lines", "--session", "999")
    assert rc == cli.EXIT_ERROR
    assert "not_found" in err
    rc, _, err = _run(capsys, "lines", "--grep", "(unclosed")
    assert rc == cli.EXIT_ERROR
    assert "invalid_param" in err


def test_tail(capsys, daemon) -> None:
    _fill(daemon)
    rc, out, _ = _run(capsys, "tail", "-n", "2")
    assert rc == 0
    assert [r.split()[-1] for r in out.splitlines()] == ["failed", "dead"]


def test_tail_follow_streams_until_ctrl_c(capsys, daemon, monkeypatch) -> None:
    _fill(daemon)
    seen: list[dict] = []
    original = cli.Output.line

    def line(self, obj):
        original(self, obj)
        seen.append(obj)
        if obj["text"] == "stop":
            raise KeyboardInterrupt  # simuliert Strg+C

    monkeypatch.setattr(cli.Output, "line", line)

    def board() -> None:
        _ser(daemon, "COM4").inject(b"\x1b[0;31m1 ] fremd\r\n")  # Projekt b: nicht im Strom
        _ser(daemon).inject(b"\x1b[0;31m1 ] live error\r\n\x1b[0;31m2 ] stop\r\n")

    _later(0.5, board)
    rc, out, _ = _run(capsys, "tail", "-f", "--json", "-n", "1", "--level", "error")
    assert rc == 0
    assert [x["text"] for x in _json_lines(out)] == ["sensor dead", "live error", "stop"]


def test_tail_follow_lost_connection_exits_3(capsys, daemon, monkeypatch) -> None:
    from websockets.exceptions import ConnectionClosedError

    class FakeWs:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def recv(self, timeout=None):
            raise ConnectionClosedError(None, None)

    import websockets.sync.client as ws_client

    monkeypatch.setattr(ws_client, "connect", lambda *a, **k: FakeWs())
    rc, _, err = _run(capsys, "tail", "-f")
    assert rc == cli.EXIT_UNREACHABLE
    assert "connection to the daemon lost" in err


def test_tail_follow_cleared_and_project_deleted(capsys, daemon, monkeypatch) -> None:
    printed: list[str] = []
    original = cli.Output.line

    def line(self, obj):
        original(self, obj)
        printed.append(obj["text"])

    monkeypatch.setattr(cli.Output, "line", line)

    def later() -> None:
        daemon.manager.clear("a")
        # erst löschen, wenn der Client die Zeile hat: delete entfernt auch noch nicht
        # gestreamte Zeilen des Projekts (finally: tail -f darf nie hängen bleiben)
        try:
            wait_until(lambda: CLEARED_TEXT in printed)
        finally:
            daemon.manager.delete("a")

    _later(0.5, later)
    rc, out, err = _run(capsys, "tail", "-f", "-n", "1")
    assert rc == cli.EXIT_ERROR
    assert "the project's history was cleared" in err and "project was deleted" in err
    assert CLEARED_TEXT in out


def test_tail_follow_unknown_reports_lines_moved(capsys, daemon) -> None:
    """``lines_moved`` (nur in ``Unknown``) gibt einen Hinweis auf stderr; ``tail -f`` liest weiter."""
    import urllib.request

    def later() -> None:
        m = daemon.manager
        m.create("c", "COM3")
        m.delete("a")  # COM3 ist danach nicht zugeordnet: Zeilen in Unknown
        _ser(daemon).inject(b"fremd\r\n")
        wait_until(lambda: "fremd" in [x["text"] for x in _all_lines(daemon, "Unknown")])
        m.assign("COM3", "c")
        time.sleep(0.3)
        req = urllib.request.Request(f"{daemon.url}/api/shutdown", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).close()

    _later(0.5, later)
    rc, out, err = _run(capsys, "-p", "Unknown", "tail", "-f", "-n", "1")
    assert rc == cli.EXIT_UNREACHABLE and "daemon was shut down" in err
    assert "fremd" in out  # schon gezeigte Zeilen bleiben stehen
    match = re.search(r"(\d+) lines moved to project c", err)
    assert match and int(match.group(1)) >= 2  # mindestens Sitzungszeile und „fremd“
    assert "fremd" in [x["text"] for x in _all_lines(daemon, "c")]


# ---------------------------------------------------------------- wait


def test_wait_match(capsys, daemon) -> None:
    _later(0.3, lambda: _ser(daemon).inject(b"\x1b[0;32m77 ] WiFi connected\r\n"))
    rc, out, _ = _run(capsys, "wait", "WiFi connected", "--timeout", "5")
    assert rc == 0
    assert out.strip().endswith("INFO  [77] WiFi connected")


def test_wait_match_json(capsys, daemon) -> None:
    _later(0.3, lambda: _ser(daemon).inject(b"ready\r\n"))
    rc, out, _ = _run(capsys, "wait", "ready", "--timeout", "5", "--json")
    assert rc == 0
    (resp,) = _json_lines(out)
    assert resp["result"] == "match" and resp["line"]["text"] == "ready"
    assert set(resp) == {"result", "line", "lines", "last_id", "waited_s"}


def test_wait_ignores_other_project(capsys, daemon) -> None:
    _later(0.2, lambda: _ser(daemon, "COM4").inject(b"ready\r\n"))
    rc, _, err = _run(capsys, "wait", "ready", "--timeout", "1")
    assert rc == cli.EXIT_WAIT_TIMEOUT and "timeout after" in err


def test_wait_fail_pattern(capsys, daemon) -> None:
    _later(0.3, lambda: _ser(daemon).inject(b"Guru Meditation Error\r\nWiFi connected\r\n"))
    rc, out, err = _run(capsys, "wait", "WiFi", "--fail", "Guru", "--timeout", "5")
    assert rc == cli.EXIT_WAIT_FAIL
    assert "Guru Meditation Error" in out and "failure" in err


def test_wait_fail_on_error(capsys, daemon) -> None:
    _later(0.3, lambda: _ser(daemon).inject(b"\x1b[0;31m9 ] sensor dead\r\n"))
    rc, _, _ = _run(capsys, "wait", "WiFi", "--fail-on-error", "--timeout", "5")
    assert rc == cli.EXIT_WAIT_FAIL


def test_wait_timeout(capsys, daemon) -> None:
    rc, out, err = _run(capsys, "wait", "never", "--timeout", "0.3")
    assert rc == cli.EXIT_WAIT_TIMEOUT
    assert out == "" and "timeout after" in err


def test_wait_after_uses_backlog(capsys, daemon) -> None:
    _inject(daemon, b"ready\r\n", "ready")
    rc, out, _ = _run(capsys, "wait", "ready", "--after", "0", "--timeout", "1", "--json")
    assert rc == 0
    assert _json_lines(out)[0]["line"]["text"] == "ready"


def test_wait_invalid_regex_exits_4(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "wait", "(unclosed")
    assert rc == cli.EXIT_ERROR
    assert "invalid_param" in err


# ---------------------------------------------------------------- sessions


def test_sessions_and_session(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "sessions", "--json")
    assert rc == 0
    sessions = _json_lines(out)
    assert sessions and sessions[0]["session"] == 1 and sessions[0]["reason"] == "connect"
    assert sessions[0]["port"] == "COM3"
    rc, out, _ = _run(capsys, "session", "current")
    assert rc == 0
    assert out.startswith("Session 1 ") and "running" in out and "COM3" in out
    rc, out, _ = _run(capsys, "-p", "b", "session", "1", "--json")
    s = _json_lines(out)[0]
    assert s["session"] == 1 and s["port"] == "COM4"
    rc, _, err = _run(capsys, "session", "99")
    assert rc == cli.EXIT_ERROR and "not_found" in err


# ---------------------------------------------------------------- send, mark, reset


def test_send(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "send", "status")
    assert rc == 0
    assert out.strip().endswith("INFO  <host> status")
    assert bytes(_ser(daemon).written).endswith(b"status\r\n")
    assert bytes(_ser(daemon, "COM4").written) == b""
    rc, out, _ = _run(capsys, "send", "x", "--no-eol", "--json")
    resp = _json_lines(out)[0]
    assert resp["sent_bytes"] == 1 and resp["line"]["text"] == "x"


def test_send_obfuscate(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "send", "hunter2", "--obfuscate")
    assert rc == 0
    assert out.strip().endswith("INFO  <host> ***")
    assert "hunter2" not in out
    assert bytes(_ser(daemon).written).endswith(b"hunter2\r\n")
    assert "hunter2" not in [x["text"] for x in _all_lines(daemon)]
    rc, out, _ = _run(capsys, "send", "pw", "--obfuscate", "--json")
    resp = _json_lines(out)[0]
    assert resp["sent_bytes"] == 4 and resp["line"]["text"] == "***"
    assert resp["line"]["raw"] == "***\r\n"


def test_send_not_connected_exits_4(capsys, daemon) -> None:
    daemon.manager.release("a", None, 60)
    rc, _, err = _run(capsys, "send", "status")
    assert rc == cli.EXIT_ERROR
    assert "port_not_connected" in err


def test_mark(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "mark", "Test X startet", "--json")
    assert rc == 0
    line = _json_lines(out)[0]["line"]
    assert line["text"] == "Test X startet" and line["source"] == "host"
    assert "Test X startet" in [x["text"] for x in _all_lines(daemon)]


def test_reset(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "-p", "b", "reset", "--json")
    assert rc == 0
    st = _json_lines(out)[0]
    assert st["state"] == "connected" and st["id"] == daemon.b
    assert ("rts", True) in _ser(daemon, "COM4").signal_log
    assert ("rts", True) not in _ser(daemon).signal_log


# ---------------------------------------------------------------- release, acquire


def test_release_by_port_and_acquire(capsys, daemon, monkeypatch, requests_log) -> None:
    monkeypatch.delenv("DBGMON_PROJECT")  # --port genügt; ohne Projekt nur der Port (kein Schutz)
    rc, out, _ = _run(capsys, "release", "--port", "com3", "--timeout", "60")
    assert rc == 0 and out.strip() == "Port COM3 of project a released (lease 60 s)"
    assert requests_log[0] == ("POST", "/api/port/release", {})
    assert daemon.macs.calls == []  # ohne Projekt kein Identifizieren
    assert _state(daemon.manager, "a") == "released"
    assert _state(daemon.manager, "b") == "connected"
    rc, out, _ = _run(capsys, "-p", "a", "status")
    assert "Lease:" in out
    rc, out, _ = _run(capsys, "-p", "a", "acquire", "--json")
    assert rc == 0 and _json_lines(out)[0]["state"] in ("connected", "connecting")
    wait_until(lambda: _state(daemon.manager, "a") == "connected")


def test_release_by_project(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "-p", "b", "release", "--json")
    assert rc == 0
    resp = _json_lines(out)[0]
    assert resp["released"] is True and resp["project"] == daemon.b
    assert _state(daemon.manager, "b") == "released"
    assert _state(daemon.manager, "a") == "connected"


def test_release_unknown_port_changes_nothing(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "release", "--port", "COM9")
    assert rc == 0 and "no connection on port COM9" in out
    rc, out, _ = _run(capsys, "release", "--port", "COM9", "--json")
    assert _json_lines(out)[0] == {
        "released": False, "project": None, "port": None, "mac": None, "forced": False, "status": None,
    }
    assert _state(daemon.manager, "a") == "connected"


def test_release_by_port_sends_known_project(capsys, daemon, monkeypatch, requests_log) -> None:
    """Mit ``--port`` und bekanntem Projekt gehen Projekt und Port mit (Flash-Schutz)."""
    monkeypatch.setenv("DBGMON_PROJECT", "b")
    rc, out, _ = _run(capsys, "release", "--port", "com3", "--timeout", "60")
    assert rc == 0 and out.strip() == "Port COM3 of project b released (lease 60 s)"
    assert requests_log[0] == ("POST", "/api/port/release", {"project": "b"})
    assert daemon.macs.calls == ["COM3"]  # vor der Freigabe identifiziert (hier: kein ESP32)
    conn = daemon.manager.connection("COM3")
    assert conn.assigned == daemon.b and conn.assigned_by == "flash" and conn.identity == "failed"
    assert conn.link.status().state == "released"


def test_release_unknown_project_falls_back_to_port(capsys, daemon, monkeypatch, requests_log) -> None:
    unknown = str(uuid.uuid4())
    monkeypatch.setenv("DBGMON_PROJECT", unknown)
    rc, out, err = _run(capsys, "release", "--port", "com3", "--timeout", "60")
    assert rc == 0 and out.strip() == "Port COM3 of project a released (lease 60 s)"
    assert (
        f"project {unknown} is unknown to the daemon — releasing by port without flash protection"
        " (run dbgmon init)"
    ) in err
    assert requests_log == [
        ("POST", "/api/port/release", {"project": unknown}),
        ("POST", "/api/port/release", {}),
    ]
    assert daemon.macs.calls == [] and _state(daemon.manager, "a") == "released"
    # ohne --port kein zweiter Versuch: das unbekannte Projekt ist ein Fehler (Exit 4)
    rc, _, err = _run(capsys, "release")
    assert rc == cli.EXIT_ERROR and "not_found" in err
    assert len(requests_log) == 3


MAC1 = "24:0a:c4:12:34:56"
MAC2 = "24:0a:c4:65:43:21"


def _board_of(daemon, owner: str) -> None:
    """Am Port COM3 steckt das Board MAC1; es gehört dem Projekt ``owner``."""
    daemon.store.upsert_device(MAC1, owner)
    daemon.macs.macs["COM3"] = MAC1


def test_release_device_owned_exits_5_and_force_flash(capsys, daemon) -> None:
    _board_of(daemon, daemon.b)
    rc, out, err = _run(capsys, "release")  # DBGMON_PROJECT=a, Port COM3
    assert rc == cli.EXIT_DEVICE_OWNED == 5
    assert out == ""
    assert f"board {MAC1} is registered for project b (device_owned)" in err
    assert "Ask the user before using --force-flash" in err
    conn = daemon.manager.connection("COM3")
    assert conn.link.status().state != "released" and conn.assigned == daemon.b
    assert daemon.store.get_device(MAC1)["project_id"] == daemon.b

    rc, out, _ = _run(capsys, "release", "--force-flash", "--json")
    assert rc == 0
    resp = _json_lines(out)[0]
    assert resp["released"] is True and resp["forced"] is True
    assert resp["project"] == daemon.a and resp["mac"] == MAC1 and resp["port"] == "COM3"
    dev = daemon.store.get_device(MAC1)
    assert dev["project_id"] == daemon.a  # zusätzlich eingetragen, b behält das Gerät
    assert [e["project_id"] for e in dev["projects"]] == [daemon.a, daemon.b]
    assert conn.assigned == daemon.a and conn.assigned_by == "device"
    assert daemon.macs.calls == ["COM3"]  # einmal identifiziert, danach bekannt


def test_release_force_flash_text(capsys, daemon) -> None:
    _board_of(daemon, daemon.b)
    rc, out, err = _run(capsys, "release", "--force-flash")
    assert rc == 0
    assert f"board {MAC1} also registered for project a (--force-flash)" in out + err


def test_send_in_standby_exits_4(capsys, daemon) -> None:
    """``send`` auf eine Verbindung, die einem anderen Projekt zugeordnet ist (Zustand
    ``standby``): 409 ``port_not_connected``, Exit 4."""
    daemon.manager.assign("COM4", "a")  # COM4 ist jetzt a zugeordnet, b trägt ihn ein
    rc, _, err = _run(capsys, "-p", "b", "send", "x")
    assert rc == cli.EXIT_ERROR
    assert "port_not_connected" in err and "standby" in err and "assigned to project a" in err
    rc, _, err = _run(capsys, "-p", "b", "reset")
    assert rc == cli.EXIT_ERROR and "port_not_connected" in err


# ---------------------------------------------------------------- devices, device, identify, assign


def test_device_set_devices_and_rm(capsys, daemon, monkeypatch) -> None:
    rc, out, _ = _run(capsys, "devices")  # DBGMON_PROJECT=a
    assert rc == 0 and out.strip() == "no devices"

    rc, out, _ = _run(capsys, "device", "set", "24-0A-C4-12-34-56", "--label", "Küche")
    assert rc == 0, out
    assert out.splitlines()[0] == f"Device {MAC1} added to project a"
    assert out.splitlines()[1].split()[:3] == ["MAC", "LABEL", "PROJECTS"]
    assert out.splitlines()[2].split()[:3] == [MAC1, "Küche", "a"]
    dev = daemon.store.get_device(MAC1)
    assert dev["project_id"] == daemon.a and dev["label"] == "Küche"

    rc, out, _ = _run(capsys, "device", "set", "240ac4123456", "--json")  # label unverändert
    assert rc == 0
    (resp,) = _json_lines(out)
    assert resp["mac"] == MAC1 and resp["label"] == "Küche" and resp["project"]["name"] == "a"
    rc, out, _ = _run(capsys, "device", "set", MAC1, "--label", "Flur")
    assert out.splitlines()[0] == f"Device {MAC1} updated"
    daemon.store.upsert_device(MAC2, daemon.b)

    rc, out, _ = _run(capsys, "devices")
    rows = out.splitlines()
    assert len(rows) == 2 and rows[1].split()[:4] == [MAC1, "Flur", "a", "-"]
    rc, out, _ = _run(capsys, "devices", "--json")
    (resp,) = _json_lines(out)
    assert [d["mac"] for d in resp["devices"]] == [MAC1]
    rc, out, _ = _run(capsys, "-p", "b", "devices", "--all")
    assert [r.split()[0] for r in out.splitlines()[1:]] == [MAC1, MAC2]
    monkeypatch.delenv("DBGMON_PROJECT")  # ohne Projekt: alle Geräte
    rc, out, _ = _run(capsys, "devices")
    assert rc == 0 and [r.split()[0] for r in out.splitlines()[1:]] == [MAC1, MAC2]
    rc, _, err = _run(capsys, "device", "set", MAC1)
    assert rc == cli.EXIT_ERROR and "-p/--project" in err
    rc, _, err = _run(capsys, "-p", "zzz", "devices")
    assert rc == cli.EXIT_ERROR and "not_found" in err

    # device rm braucht kein Projekt (DBGMON_PROJECT ist hier nicht gesetzt)
    rc, out, _ = _run(capsys, "device", "rm", "24:0A:C4:12:34:56")
    assert rc == 0 and out.strip() == f"Device {MAC1} released"
    assert daemon.store.get_device(MAC1) is None
    rc, _, err = _run(capsys, "device", "rm", MAC1)
    assert rc == cli.EXIT_ERROR and "not_found" in err
    rc, out, _ = _run(capsys, "device", "rm", MAC2, "--json")
    assert rc == 0 and _json_lines(out) == [{"deleted": True}]


def test_device_set_second_project_and_rm_with_project(capsys, daemon, monkeypatch, requests_log) -> None:
    daemon.store.upsert_device(MAC1, daemon.b)
    # schon für a eingetragen? nein, nur für b: --force trägt zusätzlich ein
    rc, out, _ = _run(capsys, "device", "set", MAC1, "--force")  # DBGMON_PROJECT=a
    assert rc == 0 and out.splitlines()[0] == f"Device {MAC1} added to project a"
    assert out.splitlines()[2].split()[:3] == [MAC1, "-", "a,b"]  # das letzte Projekt zuerst
    rc, out, _ = _run(capsys, "-p", "B", "device", "set", MAC1, "--label", "x")
    assert rc == 0 and out.splitlines()[0] == f"Device {MAC1} updated"

    # device rm nimmt DBGMON_PROJECT nicht: ohne -p das ganze Gerät — hier mit -p nur b
    path = f"/api/devices/{MAC1.replace(':', '%3A')}"
    requests_log.clear()
    rc, out, _ = _run(capsys, "device", "rm", MAC1, "-p", "b")
    assert rc == 0 and out.strip() == f"Device {MAC1} removed from project b"
    assert requests_log == [("DELETE", path, {"project": "b"})]
    dev = daemon.store.get_device(MAC1)
    assert dev is not None and [e["project_id"] for e in dev["projects"]] == [daemon.a]
    rc, _, err = _run(capsys, "device", "rm", MAC1, "-p", "b")
    assert rc == cli.EXIT_ERROR and "not_found" in err
    requests_log.clear()
    rc, out, _ = _run(capsys, "device", "rm", MAC1)  # DBGMON_PROJECT=a gilt hier nicht
    assert rc == 0 and out.strip() == f"Device {MAC1} released"
    assert requests_log == [("DELETE", path, {"project": None})]  # ohne project-Parameter
    assert daemon.store.get_device(MAC1) is None


def test_device_set_errors(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "device", "set", "kaputt")
    assert rc == cli.EXIT_ERROR and "invalid_param" in err
    rc, _, err = _run(capsys, "device", "set", MAC1, "--label", "x" * 41)
    assert rc == cli.EXIT_ERROR and "invalid_param" in err
    rc, _, err = _run(capsys, "-p", "Unknown", "device", "set", MAC1)
    assert rc == cli.EXIT_ERROR and "invalid_param" in err
    assert daemon.store.get_device(MAC1) is None


def test_device_set_owned_exits_5_and_force(capsys, daemon) -> None:
    daemon.store.upsert_device(MAC1, daemon.b)
    rc, out, err = _run(capsys, "device", "set", MAC1)  # DBGMON_PROJECT=a
    assert rc == cli.EXIT_DEVICE_OWNED and out == ""
    assert f"board {MAC1} is registered for project b (device_owned)" in err
    assert "Ask the user before using --force" in err
    assert daemon.store.get_device(MAC1)["project_id"] == daemon.b
    rc, out, _ = _run(capsys, "device", "set", MAC1, "--force")
    dev = daemon.store.get_device(MAC1)
    assert rc == 0 and dev["project_id"] == daemon.a
    assert [e["project_id"] for e in dev["projects"]] == [daemon.a, daemon.b]  # b behält es


def test_identify(capsys, daemon, requests_log) -> None:
    rc, out, err = _run(capsys, "identify")  # DBGMON_PROJECT=a, Port COM3, kein ESP32
    assert rc == cli.EXIT_NOT_IDENTIFIED == 1
    assert out.startswith("no ESP32 ID: ") and "No ESP chip found on COM3" in out
    assert requests_log.bodies[-1] == {"port": "COM3"}

    daemon.macs.macs["COM3"] = MAC1
    rc, out, _ = _run(capsys, "identify")
    assert rc == 0 and out.strip() == f"Board {MAC1} (ESP32-D0WD-V3) on COM3: unknown board"

    daemon.store.upsert_device(MAC1, daemon.b)
    rc, out, _ = _run(capsys, "identify", "--json")
    (resp,) = _json_lines(out)
    assert resp["identified"] is True and resp["connection"]["project"]["name"] == "b"
    rc, out, _ = _run(capsys, "identify")
    assert out.strip() == f"Board {MAC1} (ESP32-D0WD-V3) on COM3: project b"

    rc, out, _ = _run(capsys, "identify", "--port", "COM4", "--json")  # kein ESP32 an COM4
    assert rc == 1 and _json_lines(out)[0]["identified"] is False
    assert requests_log.bodies[-1] == {"port": "COM4"}


def test_identify_errors(capsys, daemon, monkeypatch) -> None:
    daemon.manager.create("ohne")
    rc, _, err = _run(capsys, "-p", "ohne", "identify")
    assert rc == cli.EXIT_ERROR and "has no fixed port" in err and "--port" in err
    rc, _, err = _run(capsys, "identify", "--port", "COM9")
    assert rc == cli.EXIT_ERROR and "not_found" in err
    monkeypatch.delenv("DBGMON_PROJECT")
    rc, _, err = _run(capsys, "identify")  # ohne --port und ohne Projekt: Exit 4
    assert rc == cli.EXIT_ERROR and "-p/--project" in err and "--port" in err


def test_identify_by_port_without_project(capsys, daemon, monkeypatch, requests_log) -> None:
    monkeypatch.delenv("DBGMON_PROJECT")
    daemon.macs.macs["COM4"] = MAC1
    rc, out, _ = _run(capsys, "identify", "--port", "com4")
    assert rc == 0 and out.strip() == f"Board {MAC1} (ESP32-D0WD-V3) on COM4: unknown board"
    assert requests_log == [("POST", "/api/connections/identify", {})]  # kein Projekt gelesen


def test_identify_and_assign_read_timeout(daemon, monkeypatch) -> None:
    """Lese-Timeout von identify mindestens 30 s (esptool), ebenso assign/device (Neu-Öffnen)."""
    timeouts: dict[str, float] = {}
    original = cli.Client.request_status

    def request_status(self, method, path, query=None, body=None, timeout=30.0):
        timeouts[path] = timeout
        return original(self, method, path, query=query, body=body, timeout=timeout)

    monkeypatch.setattr(cli.Client, "request_status", request_status)
    assert cli.main(["identify"]) == 1
    assert cli.main(["assign"]) == 0
    assert cli.main(["device", "set", MAC1]) == 0
    assert timeouts["/api/connections/identify"] >= 30
    assert timeouts["/api/connections/assign"] >= 30
    assert timeouts[f"/api/devices/{MAC1.replace(':', '%3A')}"] >= 30


def test_assign(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "-p", "b", "assign", "--port", "COM3")
    assert rc == 0 and out.strip() == "Port COM3 assigned to project b (select)"
    assert daemon.manager.connection("COM3").assigned == daemon.b
    assert daemon.manager.get("a").status()["board"] == "other"

    _board_of(daemon, daemon.b)
    daemon.manager.identify("COM3")
    rc, out, err = _run(capsys, "assign")  # DBGMON_PROJECT=a, Port COM3
    assert rc == cli.EXIT_DEVICE_OWNED and out == ""
    assert f"board {MAC1} is registered for project b (device_owned)" in err
    assert "Ask the user before using --force" in err
    assert daemon.manager.connection("COM3").assigned == daemon.b

    rc, out, _ = _run(capsys, "assign", "--force", "--json")
    assert rc == 0
    (conn,) = _json_lines(out)
    assert conn["project"]["name"] == "a" and conn["assigned_by"] == "device" and conn["mac"] == MAC1
    dev = daemon.store.get_device(MAC1)
    assert dev["project_id"] == daemon.a and len(dev["projects"]) == 2  # zusätzlich eingetragen
    rc, out, _ = _run(capsys, "assign")
    assert out.strip() == f"Port COM3 assigned to project a (device, board {MAC1})"

    rc, _, err = _run(capsys, "-p", "Unknown", "assign", "--port", "COM3")
    assert rc == cli.EXIT_ERROR and "invalid_param" in err


def test_init_shows_board_line(capsys, daemon, monkeypatch) -> None:
    _fw_dir(monkeypatch)
    rc, out, _ = _run(capsys, "init", "--port", "COM3")
    assert rc == 0 and out.splitlines()[-1] == "board: assigned to project a"


def test_acquire_without_port_exits_4(capsys, daemon) -> None:
    daemon.manager.create("ohne")
    rc, _, err = _run(capsys, "-p", "ohne", "acquire")
    assert rc == cli.EXIT_ERROR and "no_port_configured" in err


# ---------------------------------------------------------------- shutdown


def test_shutdown_text(capsys, daemon) -> None:
    ser = _ser(daemon)
    rc, out, _ = _run(capsys, "shutdown")
    assert rc == 0
    assert out.strip() == "Daemon is shutting down"
    for name in ("a", "b"):
        texts = [x["text"] for x in _all_lines(daemon, name) if x["source"] == "system"]
        assert texts[-1] == "Daemon shutting down (CLI)"
    wait_until(lambda: not ser.is_open)


def test_shutdown_json(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "shutdown", "--json")
    assert rc == 0
    assert _json_lines(out) == [{"shutting_down": True}]


def test_shutdown_unreachable_exits_3(capsys, no_daemon) -> None:
    rc, out, err = _run(capsys, "shutdown")
    assert rc == cli.EXIT_UNREACHABLE
    assert out == "" and "not reachable" in err


def test_tail_follow_ends_on_shutdown_message(capsys, daemon) -> None:
    _later(0.5, lambda: cli.Client().post("/api/shutdown", {"reason": "Test"}))
    rc, _, err = _run(capsys, "tail", "-f", "-n", "1")
    assert rc == cli.EXIT_UNREACHABLE
    assert "daemon was shut down" in err


def test_serve_process_exits_after_shutdown(capsys, tmp_path, monkeypatch) -> None:
    """Echter Prozess ``dbgmon serve`` mit loop://: nach ``dbgmon shutdown`` Exit 0."""
    port = _free_port()
    db = tmp_path / "serve.db"
    env = {k: v for k, v in os.environ.items() if k not in ("DBGMON_DB", "DBGMON_URL", "DBGMON_PROJECT")}
    env["PYTHONUNBUFFERED"] = "1"
    env["DBGMON_AUTO_PORTS"] = "off"  # nie die echten COM-Ports des Rechners öffnen
    log = (tmp_path / "serve.log").open("wb")
    cmd = [sys.executable, "-m", "dbgmon.cli", "serve", "--port", "loop://", "--db", str(db),
           "--http-port", str(port)]
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env)
    try:
        url = f"http://127.0.0.1:{port}"
        monkeypatch.setenv("DBGMON_URL", url)

        def up() -> bool:
            assert proc.poll() is None, (tmp_path / "serve.log").read_text(errors="replace")
            try:
                projects = cli.Client(url).get("/api/status")["projects"]
            except cli.ClientError:
                return False
            expected = [("Unknown", "no_port"), ("default", "connected")]
            return [(p["name"], p["state"]) for p in projects] == expected

        wait_until(up, timeout=30, interval=0.2)
        rc, out, _ = _run(capsys, "shutdown")
        assert rc == 0 and "Daemon is shutting down" in out
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
        log.close()
    rc, _, _ = _run(capsys, "status")
    assert rc == cli.EXIT_UNREACHABLE
    s = Store(db)
    try:
        texts = [x["text"] for x in s.query_lines(LineFilter(sources=("system",)), 100)[0]]
    finally:
        s.close()
    assert "Daemon shutting down (CLI)" in texts


# ---------------------------------------------------------------- flash

# Kindprozess fragt den Daemon nach dem Zustand des Projekts argv[1] und meldet ihn
# über den Exit-Code (3: freigegeben, 5: nicht freigegeben)
_CHILD = (
    "import json, os, sys, urllib.request as u\n"
    "o = u.build_opener(u.ProxyHandler({}))\n"
    "st = json.load(o.open(os.environ['DBGMON_URL'] + '/api/projects/' + sys.argv[1]))\n"
    "sys.exit(3 if st['state'] == 'released' else 5)\n"
)


def _host_texts(d, project: str = "a") -> list[str]:
    return [x["text"] for x in _all_lines(d, project) if x["source"] == "host"]


class _RequestLog(list):
    """(Methode, Pfad, Query) je Anfrage; ``bodies`` parallel dazu die JSON-Bodies."""

    def __init__(self) -> None:
        super().__init__()
        self.bodies: list[dict | None] = []


@pytest.fixture
def requests_log(monkeypatch) -> _RequestLog:
    """Protokolliert alle Anfragen des CLI-Clients als (Methode, Pfad, Query) und ihre Bodies."""
    log = _RequestLog()
    original = cli.Client.request

    def request(self, method, path, query=None, body=None, timeout=30.0):
        log.append((method, path, dict(query or {})))
        log.bodies.append(body)
        return original(self, method, path, query=query, body=body, timeout=timeout)

    monkeypatch.setattr(cli.Client, "request", request)
    return log


ACQUIRE = ("POST", "/api/port/acquire", {})  # Schritt 4 per Port im Body, ohne project


def test_flash_by_port_releases_runs_and_acquires_by_id(capsys, daemon, monkeypatch, requests_log) -> None:
    monkeypatch.delenv("DBGMON_PROJECT")  # ohne bekanntes Projekt: nur der Port, kein Schutz
    rc, _, _ = _run(
        capsys, "flash", "--port", "COM3", "--timeout", "60", "--", sys.executable, "-c", _CHILD, "a"
    )
    assert rc == 3  # Exit-Code des Befehls; während des Laufs war der Port freigegeben
    assert _host_texts(daemon) == ["flash start", "flash end rc=3"]  # Marker ins Projekt der Antwort
    assert _host_texts(daemon, "b") == []
    wait_until(lambda: _state(daemon.manager, "a") == "connected")
    assert requests_log[0] == ("POST", "/api/port/release", {})
    assert requests_log[-1] == ACQUIRE and requests_log.bodies[-1] == {"port": "COM3"}
    assert daemon.macs.calls == []


def test_flash_port_differs_from_project_port(capsys, daemon, monkeypatch, requests_log) -> None:
    """``flash --port COM3`` für Projekt b (eingetragen: COM4): ``acquire`` holt COM3 zurück."""
    monkeypatch.setenv("DBGMON_PROJECT", "b")
    rc, _, _ = _run(capsys, "flash", "--port", "com3", "--", sys.executable, "-c", _CHILD, "a")
    assert rc == 3  # COM3 war während des Laufs freigegeben
    assert requests_log[0] == ("POST", "/api/port/release", {"project": "b"})
    assert _host_texts(daemon, "b") == ["flash start", "flash end rc=3"]
    assert requests_log[-1] == ACQUIRE and requests_log.bodies[-1] == {"port": "COM3"}
    assert daemon.manager.connection("COM3").link.status().state != "released"
    assert daemon.manager.connection("COM4").link.status().state == "connected"


def test_flash_unknown_project_falls_back_to_port(capsys, daemon, monkeypatch, requests_log) -> None:
    unknown = str(uuid.uuid4())
    monkeypatch.setenv("DBGMON_PROJECT", unknown)
    rc, _, err = _run(capsys, "flash", "--port", "COM3", "--", sys.executable, "-c", _CHILD, "a")
    assert rc == 3  # trotzdem freigegeben, nur per Port
    assert (
        f"project {unknown} is unknown to the daemon — releasing by port without flash protection"
        " (run dbgmon init)"
    ) in err
    assert requests_log[:2] == [
        ("POST", "/api/port/release", {"project": unknown}),
        ("POST", "/api/port/release", {}),
    ]
    assert _host_texts(daemon) == ["flash start", "flash end rc=3"]
    assert requests_log[-1] == ACQUIRE and requests_log.bodies[-1] == {"port": "COM3"}
    assert daemon.macs.calls == []  # ohne Projekt kein Identifizieren
    wait_until(lambda: _state(daemon.manager, "a") == "connected")


def test_flash_by_port_sends_known_project(capsys, daemon, monkeypatch, requests_log) -> None:
    monkeypatch.setenv("DBGMON_PROJECT", "b")  # --port und bekanntes Projekt: beides geht mit
    rc, _, _ = _run(
        capsys, "flash", "--port", "com4", "--timeout", "60", "--", sys.executable, "-c", _CHILD, "b"
    )
    assert rc == 3
    assert _host_texts(daemon, "b") == ["flash start", "flash end rc=3"]
    assert _host_texts(daemon) == []
    assert requests_log[0] == ("POST", "/api/port/release", {"project": "b"})
    assert requests_log.bodies[0] == {"timeout_s": 60.0, "port": "com4"}
    assert requests_log[-1] == ACQUIRE and requests_log.bodies[-1] == {"port": "COM4"}
    assert daemon.macs.calls == ["COM4"]  # vor dem Flashen identifiziert
    wait_until(lambda: _state(daemon.manager, "b") == "connected")


def test_flash_device_owned_does_not_run_command(capsys, daemon, tmp_path) -> None:
    _board_of(daemon, daemon.b)
    marker = tmp_path / "lief"
    code = f"open({str(marker)!r}, 'w').close()"
    rc, out, err = _run(capsys, "flash", "--", sys.executable, "-c", code)  # DBGMON_PROJECT=a
    assert rc == cli.EXIT_DEVICE_OWNED
    assert not marker.exists()  # COMMAND lief nicht
    assert out == ""
    assert f"board {MAC1} is registered for project b (device_owned)" in err
    assert "Ask the user before using --force-flash" in err
    assert _host_texts(daemon) == [] and _host_texts(daemon, "b") == []  # keine Marker
    assert daemon.manager.connection("COM3").link.status().state != "released"

    # nur nach Rückfrage beim Nutzer: --force-flash trägt das Board zusätzlich ein und flasht
    rc, _, err = _run(capsys, "flash", "--force-flash", "--", sys.executable, "-c", _CHILD, "a")
    assert rc == 3
    assert f"board {MAC1} also registered for project a (--force-flash)" in err
    assert _host_texts(daemon) == ["flash start", "flash end rc=3"]
    dev = daemon.store.get_device(MAC1)
    assert dev["project_id"] == daemon.a
    assert [e["project_id"] for e in dev["projects"]] == [daemon.a, daemon.b]
    wait_until(lambda: _state(daemon.manager, "a") == "connected")


def test_release_read_timeout_covers_identify(daemon, monkeypatch) -> None:
    """Lese-Timeout von release/flash mindestens 30 s (das Identifizieren dauert)."""
    timeouts: list[float] = []
    original = cli.Client.request

    def request(self, method, path, query=None, body=None, timeout=30.0):
        if path == "/api/port/release":
            timeouts.append(timeout)
        return original(self, method, path, query=query, body=body, timeout=timeout)

    monkeypatch.setattr(cli.Client, "request", request)
    assert cli.main(["release"]) == 0
    assert cli.main(["flash", "--", sys.executable, "-c", "pass"]) == 0
    assert len(timeouts) == 2 and min(timeouts) >= 30


def test_flash_by_project_uses_its_port(capsys, daemon, requests_log) -> None:
    rc, _, _ = _run(capsys, "-p", "b", "flash", "--", sys.executable, "-c", _CHILD, "b")
    assert rc == 3
    assert _host_texts(daemon, "b") == ["flash start", "flash end rc=3"]
    assert _host_texts(daemon) == []
    wait_until(lambda: _state(daemon.manager, "b") == "connected")
    assert _state(daemon.manager, "a") == "connected"
    assert ("GET", "/api/projects/b", {}) in requests_log
    assert requests_log[-1] == ACQUIRE and requests_log.bodies[-1] == {"port": "COM4"}


def test_flash_project_from_env(capsys, daemon) -> None:
    rc, _, _ = _run(capsys, "flash", "--", sys.executable, "-c", _CHILD, "a")  # DBGMON_PROJECT=a
    assert rc == 3
    assert _host_texts(daemon) == ["flash start", "flash end rc=3"]


def test_flash_acquires_after_failing_command(capsys, daemon) -> None:
    rc, _, _ = _run(capsys, "flash", "--", sys.executable, "-c", "import sys; sys.exit(42)")
    assert rc == 42
    assert _host_texts(daemon) == ["flash start", "flash end rc=42"]
    wait_until(lambda: _state(daemon.manager, "a") == "connected")


def test_flash_acquires_after_ctrl_c(capsys, daemon, monkeypatch) -> None:
    def interrupted(_command):
        assert _state(daemon.manager, "a") == "released"
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_run", interrupted)
    rc, _, _ = _run(capsys, "flash", "--port", "COM3", "--", "esptool")
    assert rc == cli.EXIT_ERROR
    assert _host_texts(daemon) == ["flash start", "flash end rc=?"]
    wait_until(lambda: _state(daemon.manager, "a") == "connected")


def test_flash_unknown_port_not_released(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "flash", "--port", "COM9", "--", sys.executable, "-c", _CHILD, "a")
    assert rc == 5  # Daemon hat COM3 behalten
    assert "port not released" in err
    assert _host_texts(daemon) == [] and _host_texts(daemon, "b") == []  # ohne Freigabe keine Marker
    assert _state(daemon.manager, "a") == "connected"


def test_flash_project_without_port(capsys, daemon) -> None:
    daemon.manager.create("ohne")
    rc, _, err = _run(capsys, "-p", "ohne", "flash", "--", sys.executable, "-c", "import sys; sys.exit(6)")
    assert rc == 6
    assert "has no port" in err
    assert _host_texts(daemon, "ohne") == []


def test_flash_unknown_project_runs_command(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "-p", "zzz", "flash", "--", sys.executable, "-c", "import sys; sys.exit(8)")
    assert rc == 8
    assert "no monitor" in err


def test_flash_without_daemon_runs_command(capsys, no_daemon) -> None:
    exit7 = (sys.executable, "-c", "import sys; sys.exit(7)")
    rc, _, err = _run(capsys, "flash", "--port", "COM3", "--", *exit7)
    assert rc == 7
    assert "no monitor" in err
    rc, _, err = _run(capsys, "-p", "a", "flash", "--", *exit7)
    assert rc == 7
    assert "no monitor" in err


def test_flash_url_off_runs_command_without_requests(capsys, daemon, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_URL", "off")
    rc, _, err = _run(capsys, "flash", "--port", "COM3", "--", sys.executable, "-c", "pass")
    assert rc == 0
    assert "DBGMON_URL=off" in err
    assert _host_texts(daemon) == []
    assert _state(daemon.manager, "a") == "connected"


def test_flash_without_port_and_project_exits_4(capsys, tmp_path, no_daemon) -> None:
    marker = tmp_path / "lief"
    code = f"open({str(marker)!r}, 'w').close()"
    rc, _, err = _run(capsys, "flash", "--", sys.executable, "-c", code)
    assert rc == cli.EXIT_ERROR
    assert "--port" in err and "DBGMON_PROJECT" in err
    assert not marker.exists()  # BEFEHL lief nicht


def test_flash_command_not_found(capsys, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_URL", "off")
    rc, _, err = _run(capsys, "flash", "--port", "COM3", "--", "dbgmon-gibt-es-nicht-xyz")
    assert rc == 127
    assert "command not found" in err


@pytest.mark.skipif(shutil.which("powershell") is None, reason="nur mit Windows PowerShell")
def test_flash_powershell_command(capsys, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_URL", "off")
    ps = ("powershell", "-NoProfile", "-c", "Write-Output 'a b'; exit 9")
    rc, _, _ = _run(capsys, "flash", "--port", "COM3", "--", *ps)
    assert rc == 9
