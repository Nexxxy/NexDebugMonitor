"""Start-/Stopp-Skripte für Windows (run.bat/run.ps1, kill.bat/kill.ps1) ohne echten Daemon.

Geprüft werden nur Pfade, die keinen Daemon starten: Argumentprüfung, kill ohne Daemon und
kill bei einem fremden Prozess auf dem Port (darf nicht beendet werden).
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell.exe") is None,
    reason="Windows-Skripte brauchen Windows PowerShell",
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _env(tmp_path: Path, port: int | str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        DBGMON_HTTP_PORT=str(port),
        DBGMON_DB=str(tmp_path / "history.db"),
        DBGMON_NO_BROWSER="1",
    )
    env.pop("DBGMON_PROJECT", None)
    return env


def _run(script: str, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(ROOT / script), *args],
        env=env,
        cwd=env.get("TEMP") or None,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


@pytest.mark.parametrize("name", ["run.ps1", "kill.ps1"])
def test_ps1_has_utf8_bom(name: str) -> None:
    # Windows PowerShell 5.1 liest Skripte ohne BOM in der ANSI-Codepage (Umlaute kaputt)
    assert (ROOT / name).read_bytes().startswith(b"\xef\xbb\xbf")


def test_run_bat_rejects_too_many_args(tmp_path: Path) -> None:
    r = _run("run.bat", "COM3", "115200", "x", env=_env(tmp_path, _free_port()))
    assert r.returncode == 2
    assert "Aufruf: run.bat" in r.stderr


def test_run_bat_rejects_bad_baud(tmp_path: Path) -> None:
    r = _run("run.bat", "loop://", "schnell", env=_env(tmp_path, _free_port()))
    assert r.returncode == 2
    assert "Baudrate ist keine positive Zahl: schnell" in r.stderr


def test_run_bat_rejects_bad_http_port(tmp_path: Path) -> None:
    r = _run("run.bat", env=_env(tmp_path, "70000"))
    assert r.returncode == 2
    assert "kein gültiger Port: 70000" in r.stderr


def test_kill_bat_rejects_bad_http_port(tmp_path: Path) -> None:
    r = _run("kill.bat", env=_env(tmp_path, "0815"))
    assert r.returncode == 2
    assert "kein gültiger Port: 0815" in r.stderr


def test_kill_bat_without_daemon(tmp_path: Path) -> None:
    port = _free_port()
    r = _run("kill.bat", env=_env(tmp_path, port))
    assert r.returncode == 0, r.stderr
    assert f"Kein Daemon auf Port {port} — nichts zu tun." in r.stdout


def test_kill_bat_leaves_foreign_listener_alone(tmp_path: Path) -> None:
    port = _free_port()
    # Fremder Prozess (powershell.exe, kein python/dbgmon) lauscht auf dem Port
    listener = subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f"$l = New-Object Net.Sockets.TcpListener ([Net.IPAddress]::Loopback), {port}; $l.Start(); "
            "[Console]::Out.WriteLine('ready'); [Console]::Out.Flush(); Start-Sleep -Seconds 120",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        assert listener.stdout is not None
        assert listener.stdout.readline().strip() == "ready"
        r = _run("kill.bat", env=_env(tmp_path, port))
        assert r.returncode == 1
        assert "kein dbgmon-Daemon, nicht beendet" in r.stderr
        assert f"Port {port} ist weiterhin belegt" in r.stderr
        assert listener.poll() is None
    finally:
        listener.kill()
        listener.wait(timeout=10)
