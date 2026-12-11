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
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn

from conftest import FakeFactory, wait_until
from dbgmon import cli
from dbgmon import server as server_mod
from dbgmon.projects import ProjectManager
from dbgmon.server import create_app
from dbgmon.store import LineFilter, Store

# ---------------------------------------------------------------- Hilfen


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(autouse=True)
def _no_project_env(monkeypatch) -> None:
    """Ein DBGMON_PROJECT/DBGMON_URL der Nutzer-Umgebung darf die Tests nicht beeinflussen."""
    monkeypatch.delenv("DBGMON_PROJECT", raising=False)
    monkeypatch.delenv("DBGMON_URL", raising=False)


@pytest.fixture
def daemon(store: Store, factory: FakeFactory, manager: ProjectManager, monkeypatch):
    """Daemon mit den Projekten ``a`` (COM3) und ``b`` (COM4); ``DBGMON_PROJECT=a``."""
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
        for name in ("a", "b"):
            wait_until(lambda name=name: _state(manager, name) == "connected")
        url = f"http://127.0.0.1:{port}"
        monkeypatch.setenv("DBGMON_URL", url)
        monkeypatch.setenv("DBGMON_PROJECT", "a")
        yield SimpleNamespace(
            url=url, manager=manager, store=store, factory=factory, a=a["id"], b=b["id"]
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
    assert "Fehler" in capsys.readouterr().err


def test_flash_without_command_exits_4(capsys) -> None:
    rc, _, err = _run(capsys, "flash", "--")
    assert rc == cli.EXIT_ERROR
    assert "BEFEHL fehlt" in err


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
    assert rows[0] == f"Projekt:   wetterstation ({PROJECT['id']})"
    assert "Port:      COM3 @ 115200 Baud" in rows
    assert "Sitzung:   (keine)" in rows
    assert "Lease:     noch 42 s" in rows


def test_format_projects_table() -> None:
    other = {**PROJECT, "name": "b", "id": "x", "port": None, "state": "connecting", "session": 3,
             "lease_remaining_s": None, "last_error": "kein Port konfiguriert"}
    rows = cli.format_projects([PROJECT, other])
    assert rows[0].split() == ["PROJEKT", "ZUSTAND", "PORT", "BAUD", "SITZUNG", "HINWEIS"]
    assert rows[1].split()[:5] == ["wetterstation", "released", "COM3", "115200", "-"]
    assert rows[1].endswith("Lease noch 42 s")
    assert rows[2].split()[:5] == ["b", "connecting", "-", "115200", "3"]
    assert rows[2].endswith("kein Port konfiguriert")
    assert "ID" in cli.format_projects([PROJECT], with_id=True)[0].split()


# ---------------------------------------------------------------- Daemon nicht erreichbar


def test_unreachable_exits_3(capsys, no_daemon) -> None:
    rc, out, err = _run(capsys, "status")
    assert rc == cli.EXIT_UNREACHABLE
    assert out == ""
    assert "nicht erreichbar" in err and no_daemon in err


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
    assert "Vorhandene Projekte" not in err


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
    ],
)
def test_project_required(capsys, daemon, monkeypatch, argv) -> None:
    monkeypatch.delenv("DBGMON_PROJECT")
    before = len(_all_lines(daemon))
    rc, out, err = _run(capsys, *argv)
    assert rc == cli.EXIT_ERROR
    assert out == ""
    assert "-p/--project" in err and "DBGMON_PROJECT" in err
    assert "Vorhandene Projekte" in err
    assert re.search(rf"^\s+a\s+{daemon.a}\s+connected\s+COM3", err, re.M)
    assert re.search(rf"^\s+b\s+{daemon.b}\s", err, re.M)
    if argv[0] in ("release", "flash"):
        assert "--port" in err
    assert len(_all_lines(daemon)) == before  # nichts passiert
    assert _state(daemon.manager, "a") == "connected"


def test_project_required_without_projects(capsys, daemon, monkeypatch) -> None:
    monkeypatch.delenv("DBGMON_PROJECT")
    for name in ("a", "b"):
        daemon.manager.delete(name)
    rc, _, err = _run(capsys, "lines")
    assert rc == cli.EXIT_ERROR
    assert "noch keine Projekte" in err and "project add" in err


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
    assert rows[0].split()[:2] == ["PROJEKT", "ZUSTAND"]
    assert rows[1].split()[:4] == ["a", "connected", "COM3", "115200"]
    assert rows[2].split()[:4] == ["b", "connected", "COM4", "115200"]
    assert rows[-1].startswith("dbgmon ")
    rc, out, _ = _run(capsys, "status", "--json")
    (st,) = _json_lines(out)
    assert set(st) == {"version", "projects"}
    assert [p["name"] for p in st["projects"]] == ["a", "b"]


def test_status_one_project(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "status")  # DBGMON_PROJECT=a
    assert rc == 0
    assert f"a ({daemon.a})" in out and "connected" in out and "COM3 @ 115200" in out
    rc, out, _ = _run(capsys, "-p", "b", "status", "--json")
    (st,) = _json_lines(out)
    assert st["id"] == daemon.b and st["port"] == "COM4" and "version" not in st


def test_ports(capsys, daemon, monkeypatch) -> None:
    fake = [SimpleNamespace(device="COM3", description="CP210x", hwid="USB VID:PID=10C4:EA60")]
    monkeypatch.setattr(server_mod.list_ports, "comports", lambda: fake)
    rc, out, _ = _run(capsys, "ports")
    assert rc == 0
    assert "COM3" in out and "CP210x" in out and "geöffnet von Projekt a" in out
    rc, out, _ = _run(capsys, "--json", "ports")
    assert _json_lines(out) == [
        {
            "port": "COM3",
            "description": "CP210x",
            "hwid": "USB VID:PID=10C4:EA60",
            "in_use": True,
            "used_by": "a",
        }
    ]


def test_projects(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "projects")
    assert rc == 0
    rows = out.splitlines()
    assert rows[0].split()[:3] == ["PROJEKT", "ID", "ZUSTAND"]
    assert rows[1].split()[:3] == ["a", daemon.a, "connected"]
    assert rows[2].split()[:3] == ["b", daemon.b, "connected"]
    rc, out, _ = _run(capsys, "projects", "--json")
    assert [p["id"] for p in _json_lines(out)] == [daemon.a, daemon.b]


def test_projects_empty(capsys, daemon) -> None:
    for name in ("a", "b"):
        daemon.manager.delete(name)
    rc, out, _ = _run(capsys, "projects")
    assert rc == 0 and "keine Projekte" in out
    rc, out, _ = _run(capsys, "projects", "--json")
    assert rc == 0 and out == ""


# ---------------------------------------------------------------- project add/set/rm


def test_project_add(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "project", "add", "neu", "--port", "COM9", "--baud", "9600", "--json")
    assert rc == 0
    st = _json_lines(out)[0]
    assert (st["name"], st["port"], st["baud"]) == ("neu", "COM9", 9600)
    wait_until(lambda: _state(daemon.manager, "neu") == "connected")
    rc, out, _ = _run(capsys, "project", "add", "ohne")
    assert rc == 0
    assert re.match(r"Projekt:\s+ohne \(", out) and "(keiner) @ 115200 Baud" in out


def test_project_add_errors(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "project", "add", "A")
    assert rc == cli.EXIT_ERROR and "name_taken" in err
    rc, _, err = _run(capsys, "project", "add", "c", "--port", "com3")
    assert rc == cli.EXIT_ERROR and "port_in_use" in err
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
    assert rc == cli.EXIT_ERROR and "nichts zu ändern" in err
    rc, _, err = _run(capsys, "project", "set", "zzz", "--baud", "9600")
    assert rc == cli.EXIT_ERROR and "not_found" in err
    rc, _, err = _run(capsys, "project", "set", "b", "--port", "COM3")
    assert rc == cli.EXIT_ERROR and "port_in_use" in err


def test_project_rm_needs_confirmation_without_tty(capsys, daemon) -> None:
    rc, out, err = _run(capsys, "project", "rm", "b")
    assert rc == cli.EXIT_ERROR
    assert out == "" and "--yes" in err
    assert daemon.manager.exists(daemon.b)


def test_project_rm_yes(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "project", "rm", "b", "--yes")
    assert rc == 0 and out.strip() == "Projekt b gelöscht"
    assert not daemon.manager.exists(daemon.b)
    rc, out, _ = _run(capsys, "project", "rm", daemon.a, "--yes", "--json")
    assert _json_lines(out) == [{"deleted": True}]
    rc, _, err = _run(capsys, "project", "rm", "zzz", "--yes")
    assert rc == cli.EXIT_ERROR and "not_found" in err


def test_project_rm_prompt(capsys, daemon, monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdin", _Tty("n\n"))
    rc, _, err = _run(capsys, "project", "rm", "b")
    assert rc == cli.EXIT_ERROR
    assert "Projekt b samt allen Zeilen und Sitzungen" in err and "abgebrochen" in err
    assert daemon.manager.exists(daemon.b)
    monkeypatch.setattr(sys, "stdin", _Tty("j\n"))
    rc, out, _ = _run(capsys, "project", "rm", "b")
    assert rc == 0 and "gelöscht" in out
    assert not daemon.manager.exists(daemon.b)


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
    assert "sensor dead" not in texts and "Verlauf gelöscht" in texts
    assert "in b" in [x["text"] for x in _all_lines(daemon, "b")]
    rc, out, _ = _run(capsys, "-p", "b", "clear", "--yes")
    assert rc == 0 and re.fullmatch(r"Projekt b geleert: \d+ Zeilen, \d+ Sitzungen gelöscht\n", out)


def test_clear_needs_confirmation(capsys, daemon, monkeypatch) -> None:
    _fill(daemon)
    rc, out, err = _run(capsys, "clear")
    assert rc == cli.EXIT_ERROR and out == "" and "--yes" in err
    monkeypatch.setattr(sys, "stdin", _Tty("\n"))  # Vorgabe: nein
    rc, _, err = _run(capsys, "clear")
    assert rc == cli.EXIT_ERROR and "Alle Zeilen und Sitzungen von a" in err
    assert "sensor dead" in [x["text"] for x in _all_lines(daemon)]
    monkeypatch.setattr(sys, "stdin", _Tty("ja\n"))
    rc, out, _ = _run(capsys, "clear")
    assert rc == 0 and "geleert" in out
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
    assert "gekürzt" in err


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
    assert "getrennt" in err


def test_tail_follow_cleared_and_project_deleted(capsys, daemon) -> None:
    def later() -> None:
        daemon.manager.clear("a")
        wait_until(lambda: "Verlauf gelöscht" in [x["text"] for x in _all_lines(daemon)])
        daemon.manager.delete("a")

    _later(0.5, later)
    rc, out, err = _run(capsys, "tail", "-f", "-n", "1")
    assert rc == cli.EXIT_ERROR
    assert "Verlauf des Projekts wurde gelöscht" in err and "Projekt wurde gelöscht" in err
    assert "Verlauf gelöscht" in out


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
    assert rc == cli.EXIT_WAIT_TIMEOUT and "Timeout" in err


def test_wait_fail_pattern(capsys, daemon) -> None:
    _later(0.3, lambda: _ser(daemon).inject(b"Guru Meditation Error\r\nWiFi connected\r\n"))
    rc, out, err = _run(capsys, "wait", "WiFi", "--fail", "Guru", "--timeout", "5")
    assert rc == cli.EXIT_WAIT_FAIL
    assert "Guru Meditation Error" in out and "Fehlschlag" in err


def test_wait_fail_on_error(capsys, daemon) -> None:
    _later(0.3, lambda: _ser(daemon).inject(b"\x1b[0;31m9 ] sensor dead\r\n"))
    rc, _, _ = _run(capsys, "wait", "WiFi", "--fail-on-error", "--timeout", "5")
    assert rc == cli.EXIT_WAIT_FAIL


def test_wait_timeout(capsys, daemon) -> None:
    rc, out, err = _run(capsys, "wait", "never", "--timeout", "0.3")
    assert rc == cli.EXIT_WAIT_TIMEOUT
    assert out == "" and "Timeout" in err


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
    assert out.startswith("Sitzung 1 ") and "laufend" in out and "COM3" in out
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


def test_send_not_connected_exits_4(capsys, daemon) -> None:
    daemon.manager.get("a").release(60)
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


def test_release_by_port_and_acquire(capsys, daemon, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_PROJECT", "b")  # --port genügt; das Projekt aus der Umgebung zählt nicht
    rc, out, _ = _run(capsys, "release", "--port", "com3", "--timeout", "60")
    assert rc == 0 and out.strip() == "Port COM3 von Projekt a freigegeben (Lease 60 s)"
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
    assert rc == 0 and "kein Projekt hat Port COM9" in out
    rc, out, _ = _run(capsys, "release", "--port", "COM9", "--json")
    assert _json_lines(out)[0] == {"released": False, "project": None, "status": None}
    assert _state(daemon.manager, "a") == "connected"


def test_acquire_without_port_exits_4(capsys, daemon) -> None:
    daemon.manager.create("ohne")
    rc, _, err = _run(capsys, "-p", "ohne", "acquire")
    assert rc == cli.EXIT_ERROR and "no_port_configured" in err


# ---------------------------------------------------------------- shutdown


def test_shutdown_text(capsys, daemon) -> None:
    ser = _ser(daemon)
    rc, out, _ = _run(capsys, "shutdown")
    assert rc == 0
    assert out.strip() == "Daemon wird beendet"
    for name in ("a", "b"):
        texts = [x["text"] for x in _all_lines(daemon, name) if x["source"] == "system"]
        assert texts[-1] == "Daemon wird beendet (CLI)"
    wait_until(lambda: not ser.is_open)


def test_shutdown_json(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "shutdown", "--json")
    assert rc == 0
    assert _json_lines(out) == [{"shutting_down": True}]


def test_shutdown_unreachable_exits_3(capsys, no_daemon) -> None:
    rc, out, err = _run(capsys, "shutdown")
    assert rc == cli.EXIT_UNREACHABLE
    assert out == "" and "nicht erreichbar" in err


def test_tail_follow_ends_on_shutdown_message(capsys, daemon) -> None:
    _later(0.5, lambda: cli.Client().post("/api/shutdown", {"reason": "Test"}))
    rc, _, err = _run(capsys, "tail", "-f", "-n", "1")
    assert rc == cli.EXIT_UNREACHABLE
    assert "beendet" in err


def test_serve_process_exits_after_shutdown(capsys, tmp_path, monkeypatch) -> None:
    """Echter Prozess ``dbgmon serve`` mit loop://: nach ``dbgmon shutdown`` Exit 0."""
    port = _free_port()
    db = tmp_path / "serve.db"
    env = {k: v for k, v in os.environ.items() if k not in ("DBGMON_DB", "DBGMON_URL", "DBGMON_PROJECT")}
    env["PYTHONUNBUFFERED"] = "1"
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
            return [(p["name"], p["state"]) for p in projects] == [("default", "connected")]

        wait_until(up, timeout=30, interval=0.2)
        rc, out, _ = _run(capsys, "shutdown")
        assert rc == 0 and "Daemon wird beendet" in out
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
    assert "Daemon wird beendet (CLI)" in texts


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


@pytest.fixture
def requests_log(monkeypatch) -> list[tuple[str, str, dict]]:
    """Protokolliert alle Anfragen des CLI-Clients als (Methode, Pfad, Query)."""
    log: list[tuple[str, str, dict]] = []
    original = cli.Client.request

    def request(self, method, path, query=None, body=None, timeout=30.0):
        log.append((method, path, dict(query or {})))
        return original(self, method, path, query=query, body=body, timeout=timeout)

    monkeypatch.setattr(cli.Client, "request", request)
    return log


def test_flash_by_port_releases_runs_and_acquires_by_id(capsys, daemon, monkeypatch, requests_log) -> None:
    monkeypatch.setenv("DBGMON_PROJECT", "b")  # --port gewinnt
    rc, _, _ = _run(
        capsys, "flash", "--port", "COM3", "--timeout", "60", "--", sys.executable, "-c", _CHILD, "a"
    )
    assert rc == 3  # Exit-Code des Befehls; während des Laufs war der Port freigegeben
    assert _host_texts(daemon) == ["flash start", "flash end rc=3"]
    assert _host_texts(daemon, "b") == []
    wait_until(lambda: _state(daemon.manager, "a") == "connected")
    assert requests_log[0] == ("POST", "/api/port/release", {})
    assert ("POST", "/api/port/acquire", {"project": daemon.a}) == requests_log[-1]


def test_flash_by_project_uses_its_port(capsys, daemon, requests_log) -> None:
    rc, _, _ = _run(capsys, "-p", "b", "flash", "--", sys.executable, "-c", _CHILD, "b")
    assert rc == 3
    assert _host_texts(daemon, "b") == ["flash start", "flash end rc=3"]
    assert _host_texts(daemon) == []
    wait_until(lambda: _state(daemon.manager, "b") == "connected")
    assert _state(daemon.manager, "a") == "connected"
    assert ("GET", "/api/projects/b", {}) in requests_log
    assert ("POST", "/api/port/acquire", {"project": daemon.b}) == requests_log[-1]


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
    assert "nicht freigegeben" in err
    assert _host_texts(daemon) == [] and _host_texts(daemon, "b") == []  # ohne Freigabe keine Marker
    assert _state(daemon.manager, "a") == "connected"


def test_flash_project_without_port(capsys, daemon) -> None:
    daemon.manager.create("ohne")
    rc, _, err = _run(capsys, "-p", "ohne", "flash", "--", sys.executable, "-c", "import sys; sys.exit(6)")
    assert rc == 6
    assert "hat keinen Port" in err
    assert _host_texts(daemon, "ohne") == []


def test_flash_unknown_project_runs_command(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "-p", "zzz", "flash", "--", sys.executable, "-c", "import sys; sys.exit(8)")
    assert rc == 8
    assert "kein Monitor" in err


def test_flash_without_daemon_runs_command(capsys, no_daemon) -> None:
    exit7 = (sys.executable, "-c", "import sys; sys.exit(7)")
    rc, _, err = _run(capsys, "flash", "--port", "COM3", "--", *exit7)
    assert rc == 7
    assert "kein Monitor" in err
    rc, _, err = _run(capsys, "-p", "a", "flash", "--", *exit7)
    assert rc == 7
    assert "kein Monitor" in err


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
    assert "nicht gefunden" in err


@pytest.mark.skipif(shutil.which("powershell") is None, reason="nur mit Windows PowerShell")
def test_flash_powershell_command(capsys, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_URL", "off")
    ps = ("powershell", "-NoProfile", "-c", "Write-Output 'a b'; exit 9")
    rc, _, _ = _run(capsys, "flash", "--port", "COM3", "--", *ps)
    assert rc == 9
