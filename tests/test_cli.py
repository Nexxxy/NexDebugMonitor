"""CLI ``dbgmon`` gegen einen echten uvicorn-Daemon (Thread) mit Fake-Serial."""

from __future__ import annotations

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
from dbgmon.monitor import Monitor
from dbgmon.server import create_app
from dbgmon.store import LineFilter, Store

# ---------------------------------------------------------------- Hilfen


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def daemon(store: Store, factory: FakeFactory, monkeypatch):
    monitor = Monitor(store, port="COM3", baud=115200, serial_factory=factory, retry_interval=0.05)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(monitor), log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        wait_until(lambda: server.started, timeout=10)
        wait_until(lambda: monitor.status()["state"] == "connected")
        url = f"http://127.0.0.1:{port}"
        monkeypatch.setenv("DBGMON_URL", url)
        yield SimpleNamespace(url=url, monitor=monitor, store=store, factory=factory)
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()


@pytest.fixture
def no_daemon(monkeypatch) -> str:
    url = f"http://127.0.0.1:{_free_port()}"
    monkeypatch.setenv("DBGMON_URL", url)
    return url


def _inject(d, data: bytes, expect_text: str) -> None:
    d.factory.current.inject(data)
    wait_until(lambda: any(x["text"] == expect_text for x in _all_lines(d)))


def _all_lines(d) -> list[dict]:
    from dbgmon.store import LineFilter

    return d.store.query_lines(LineFilter(), 10000)[0]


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


# ---------------------------------------------------------------- Parser, Exit 4


def test_serve_arguments() -> None:
    args = cli.build_parser().parse_args(
        ["serve", "--port", "COM3", "--baud", "921600", "--http-port", "4000", "--db", "x.db"]
    )
    assert (args.port, args.baud, args.http_port, args.db) == ("COM3", 921600, 4000, Path("x.db"))
    assert args.handler is cli.cmd_serve


def test_serve_defaults() -> None:
    args = cli.build_parser().parse_args(["serve"])
    assert (args.port, args.baud, args.http_port, args.db) == (None, None, 3333, None)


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
        ["config", "--baud", "-1"],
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


# ---------------------------------------------------------------- Daemon nicht erreichbar


def test_unreachable_exits_3(capsys, no_daemon) -> None:
    rc, out, err = _run(capsys, "status")
    assert rc == cli.EXIT_UNREACHABLE
    assert out == ""
    assert "nicht erreichbar" in err and no_daemon in err


def test_url_off_exits_3(capsys, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_URL", "off")
    rc, _, err = _run(capsys, "lines")
    assert rc == cli.EXIT_UNREACHABLE
    assert "off" in err


# ---------------------------------------------------------------- status, ports, config


def test_status_text_and_json(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "status")
    assert rc == 0
    assert "connected" in out and "COM3 @ 115200" in out
    rc, out, _ = _run(capsys, "status", "--json")
    assert rc == 0
    (st,) = _json_lines(out)
    assert st["state"] == "connected" and st["port"] == "COM3"


def test_ports(capsys, daemon, monkeypatch) -> None:
    fake = [SimpleNamespace(device="COM3", description="CP210x", hwid="USB VID:PID=10C4:EA60")]
    monkeypatch.setattr(server_mod.list_ports, "comports", lambda: fake)
    rc, out, _ = _run(capsys, "ports")
    assert rc == 0
    assert "COM3" in out and "CP210x" in out and "geöffnet" in out
    rc, out, _ = _run(capsys, "--json", "ports")
    assert _json_lines(out) == [
        {"port": "COM3", "description": "CP210x", "hwid": "USB VID:PID=10C4:EA60", "in_use": True}
    ]


def test_config(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "config", "--baud", "9600", "--json")
    assert rc == 0
    assert _json_lines(out)[0]["baud"] == 9600
    assert daemon.store.get_config("baud") == "9600"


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
    _later(0.5, lambda: daemon.factory.current.inject(b"\x1b[0;31m1 ] live error\r\n\x1b[0;31m2 ] stop\r\n"))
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


# ---------------------------------------------------------------- wait


def test_wait_match(capsys, daemon) -> None:
    _later(0.3, lambda: daemon.factory.current.inject(b"\x1b[0;32m77 ] WiFi connected\r\n"))
    rc, out, _ = _run(capsys, "wait", "WiFi connected", "--timeout", "5")
    assert rc == 0
    assert out.strip().endswith("INFO  [77] WiFi connected")


def test_wait_match_json(capsys, daemon) -> None:
    _later(0.3, lambda: daemon.factory.current.inject(b"ready\r\n"))
    rc, out, _ = _run(capsys, "wait", "ready", "--timeout", "5", "--json")
    assert rc == 0
    (resp,) = _json_lines(out)
    assert resp["result"] == "match" and resp["line"]["text"] == "ready"
    assert set(resp) == {"result", "line", "lines", "last_id", "waited_s"}


def test_wait_fail_pattern(capsys, daemon) -> None:
    _later(0.3, lambda: daemon.factory.current.inject(b"Guru Meditation Error\r\nWiFi connected\r\n"))
    rc, out, err = _run(capsys, "wait", "WiFi", "--fail", "Guru", "--timeout", "5")
    assert rc == cli.EXIT_WAIT_FAIL
    assert "Guru Meditation Error" in out and "Fehlschlag" in err


def test_wait_fail_on_error(capsys, daemon) -> None:
    _later(0.3, lambda: daemon.factory.current.inject(b"\x1b[0;31m9 ] sensor dead\r\n"))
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
    rc, out, _ = _run(capsys, "session", "current")
    assert rc == 0
    assert out.startswith("Sitzung 1 ") and "laufend" in out and "COM3" in out
    rc, out, _ = _run(capsys, "session", "1", "--json")
    assert _json_lines(out)[0]["session"] == 1
    rc, _, err = _run(capsys, "session", "99")
    assert rc == cli.EXIT_ERROR and "not_found" in err


# ---------------------------------------------------------------- send, mark, reset


def test_send(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "send", "status")
    assert rc == 0
    assert out.strip().endswith("INFO  <host> status")
    assert bytes(daemon.factory.current.written).endswith(b"status\r\n")
    rc, out, _ = _run(capsys, "send", "x", "--no-eol", "--json")
    resp = _json_lines(out)[0]
    assert resp["sent_bytes"] == 1 and resp["line"]["text"] == "x"


def test_send_not_connected_exits_4(capsys, daemon) -> None:
    daemon.monitor.release(60)
    rc, _, err = _run(capsys, "send", "status")
    assert rc == cli.EXIT_ERROR
    assert "port_not_connected" in err


def test_mark(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "mark", "Test X startet", "--json")
    assert rc == 0
    line = _json_lines(out)[0]["line"]
    assert line["text"] == "Test X startet" and line["source"] == "host"


def test_reset(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "reset", "--json")
    assert rc == 0
    assert _json_lines(out)[0]["state"] == "connected"
    assert ("rts", True) in daemon.factory.current.signal_log


# ---------------------------------------------------------------- release, acquire


def test_release_and_acquire(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "release", "--port", "com3", "--timeout", "60")
    assert rc == 0 and "freigegeben" in out
    assert daemon.monitor.status()["state"] == "released"
    rc, out, _ = _run(capsys, "status")
    assert "Lease:" in out
    rc, out, _ = _run(capsys, "acquire", "--json")
    assert rc == 0 and _json_lines(out)[0]["state"] in ("connected", "connecting")
    wait_until(lambda: daemon.monitor.status()["state"] == "connected")


def test_release_other_port_changes_nothing(capsys, daemon) -> None:
    rc, out, _ = _run(capsys, "release", "--port", "COM9", "--json")
    assert rc == 0
    resp = _json_lines(out)[0]
    assert resp["released"] is False and resp["status"]["state"] == "connected"


def test_acquire_without_port_exits_4(capsys, store, factory, monkeypatch) -> None:
    monitor = Monitor(store, port=None, baud=115200, serial_factory=factory)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(create_app(monitor), log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        wait_until(lambda: server.started, timeout=10)
        monkeypatch.setenv("DBGMON_URL", f"http://127.0.0.1:{sock.getsockname()[1]}")
        rc, _, err = _run(capsys, "acquire")
        assert rc == cli.EXIT_ERROR and "no_port_configured" in err
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()


# ---------------------------------------------------------------- shutdown


def test_shutdown_text(capsys, daemon) -> None:
    ser = daemon.factory.current
    rc, out, _ = _run(capsys, "shutdown")
    assert rc == 0
    assert out.strip() == "Daemon wird beendet"
    texts = [x["text"] for x in _all_lines(daemon) if x["source"] == "system"]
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
    env = {k: v for k, v in os.environ.items() if k not in ("DBGMON_DB", "DBGMON_URL")}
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
                return cli.Client(url).get("/api/status")["state"] == "connected"
            except cli.ClientError:
                return False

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

# Kindprozess fragt den Daemon nach dem Zustand und meldet ihn über den Exit-Code
_CHILD = (
    "import json, os, sys, urllib.request as u\n"
    "o = u.build_opener(u.ProxyHandler({}))\n"
    "st = json.load(o.open(os.environ['DBGMON_URL'] + '/api/status'))\n"
    "sys.exit(3 if st['state'] == 'released' else 5)\n"
)


def _host_texts(d) -> list[str]:
    return [x["text"] for x in _all_lines(d) if x["source"] == "host"]


def test_flash_releases_runs_and_acquires(capsys, daemon) -> None:
    rc, _, _ = _run(capsys, "flash", "--port", "COM3", "--timeout", "60", "--", sys.executable, "-c", _CHILD)
    assert rc == 3  # Exit-Code des Befehls; während des Laufs war der Port freigegeben
    assert _host_texts(daemon) == ["flash start", "flash end rc=3"]
    wait_until(lambda: daemon.monitor.status()["state"] == "connected")


def test_flash_acquires_after_failing_command(capsys, daemon) -> None:
    rc, _, _ = _run(capsys, "flash", "--", sys.executable, "-c", "import sys; sys.exit(42)")
    assert rc == 42
    assert _host_texts(daemon) == ["flash start", "flash end rc=42"]
    wait_until(lambda: daemon.monitor.status()["state"] == "connected")


def test_flash_acquires_after_ctrl_c(capsys, daemon, monkeypatch) -> None:
    def interrupted(_command):
        assert daemon.monitor.status()["state"] == "released"
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_run", interrupted)
    rc, _, _ = _run(capsys, "flash", "--", "esptool")
    assert rc == cli.EXIT_ERROR
    assert _host_texts(daemon) == ["flash start", "flash end rc=?"]
    wait_until(lambda: daemon.monitor.status()["state"] == "connected")


def test_flash_other_port_not_released(capsys, daemon) -> None:
    rc, _, err = _run(capsys, "flash", "--port", "COM9", "--", sys.executable, "-c", _CHILD)
    assert rc == 5  # Daemon hat COM3 behalten
    assert "nicht freigegeben" in err
    assert _host_texts(daemon) == ["flash start", "flash end rc=5"]
    assert daemon.monitor.status()["state"] == "connected"


def test_flash_without_daemon_runs_command(capsys, no_daemon) -> None:
    rc, _, err = _run(capsys, "flash", "--", sys.executable, "-c", "import sys; sys.exit(7)")
    assert rc == 7
    assert "kein Monitor" in err


def test_flash_url_off_runs_command_without_requests(capsys, daemon, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_URL", "off")
    rc, _, err = _run(capsys, "flash", "--", sys.executable, "-c", "import sys; sys.exit(0)")
    assert rc == 0
    assert "DBGMON_URL=off" in err
    assert _host_texts(daemon) == []
    assert daemon.monitor.status()["state"] == "connected"


def test_flash_command_not_found(capsys, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_URL", "off")
    rc, _, err = _run(capsys, "flash", "--", "dbgmon-gibt-es-nicht-xyz")
    assert rc == 127
    assert "nicht gefunden" in err


@pytest.mark.skipif(shutil.which("powershell") is None, reason="nur mit Windows PowerShell")
def test_flash_powershell_command(capsys, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_URL", "off")
    rc, _, _ = _run(capsys, "flash", "--", "powershell", "-NoProfile", "-c", "Write-Output 'a b'; exit 9")
    assert rc == 9
