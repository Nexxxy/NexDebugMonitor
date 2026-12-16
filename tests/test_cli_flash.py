"""CLI ``dbgmon esp-flash`` (spec_cli_geraete „Flashen über den Daemon“) gegen einen echten
uvicorn-Daemon (Thread) mit Fake-Serial und Fake-Runner — kein esptool, keine Hardware."""

from __future__ import annotations

import io
import json
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn

from conftest import FakeFactory, FakeMacReader, assign, make_manager, wait_until
from dbgmon import cli, projectfile
from dbgmon import flash as flash_mod
from dbgmon.client import Unreachable
from dbgmon.server import create_app
from dbgmon.store import Store

MAC1 = "24:0a:c4:12:34:56"


class FakeRunner:
    """``FlashRunner`` ohne esptool: Fortschritt je Datei in ``steps`` Schritten; mit ``hold``
    wartet er nach dem ersten Fortschritt auf ``go``; ``rc``/``error`` bestimmen das Ergebnis."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, str]] = []
        self.hold = threading.Event()
        self.go = threading.Event()
        self.waiting = threading.Event()
        self.rc = 0
        self.error: str | None = None
        self.steps = 4
        self.pause = 0.01

    def __call__(
        self, request, port, after, on_event, timeout_s=600.0, *, cancel: threading.Event | None = None
    ) -> tuple[int, str | None]:
        self.calls.append((request, port))
        for i, image in enumerate(request.images):
            for k in range(1, self.steps + 1):
                cur = k * image.size // self.steps
                on_event({"t": "progress", "file": i, "cur": cur, "total": image.size})
                time.sleep(self.pause)
                if self.hold.is_set():
                    self.waiting.set()
                    while not self.go.wait(0.01):
                        if cancel is not None and cancel.is_set():
                            on_event({"t": "done", "rc": 1, "error": "cancelled"})
                            return 1, "cancelled"
        on_event({"t": "done", "rc": self.rc, "error": self.error})
        return self.rc, self.error


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path) -> Path:
    """Leeres Arbeitsverzeichnis, keine Projekt-/URL-Variablen des Nutzers, schnelles Abfragen."""
    monkeypatch.delenv("DBGMON_PROJECT", raising=False)
    monkeypatch.delenv("DBGMON_URL", raising=False)
    monkeypatch.setattr(cli, "ESP_FLASH_POLL_S", 0.05)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return work


def _bin(directory: Path, name: str, size: int) -> Path:
    path = directory / name
    path.write_bytes(b"\xe9" + b"\x00" * (size - 1))
    return path


@pytest.fixture
def daemon(store: Store, factory: FakeFactory, macs: FakeMacReader, monkeypatch, _env: Path):
    """Daemon mit Fake-Runner und den Projekten ``a`` (COM3) und ``b`` (COM4);
    ``DBGMON_PROJECT=a``; ``boot.bin`` und ``fw.bin`` im Arbeitsverzeichnis."""
    runner = FakeRunner()
    manager = make_manager(store, factory, macs, flash_runner=runner, flash_after=lambda port: "no-reset")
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
        url = f"http://127.0.0.1:{port}"
        monkeypatch.setenv("DBGMON_URL", url)
        monkeypatch.setenv("DBGMON_PROJECT", "a")
        _bin(_env, "boot.bin", 1000)
        _bin(_env, "fw.bin", 3000)
        yield SimpleNamespace(
            url=url, manager=manager, store=store, macs=macs, runner=runner, a=a["id"], b=b["id"], work=_env
        )
    finally:
        runner.go.set()
        server.should_exit = True
        thread.join(10)
        sock.close()
        manager.stop()


@pytest.fixture
def no_daemon(monkeypatch) -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    url = f"http://127.0.0.1:{free}"
    monkeypatch.setenv("DBGMON_URL", url)
    return url


def _run(capsys, *argv: str) -> tuple[int, str, str]:
    rc = cli.main(list(argv))
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def _settled(d, port: str = "COM3") -> None:
    """Wartet, bis der Daemon den Port nach dem Flash wieder geöffnet hat."""
    wait_until(lambda: not d.manager.is_flashing(port), timeout=5)


FLASH_ARGS = ("esp-flash", "0x1000", "boot.bin", "0x10000", "fw.bin")


# ---------------------------------------------------------------- Erfolg, Fehlschlag


def test_success_text(capsys, daemon) -> None:
    rc, out, err = _run(capsys, *FLASH_ARGS)
    assert rc == cli.EXIT_OK, err
    assert out.startswith("Flash finished in ") and out.endswith(" s\n")
    assert len(out.splitlines()) == 1
    progress = err.splitlines()
    assert progress and all(x.startswith("Flashing COM3: ") for x in progress)
    assert "\r" not in err  # ohne Terminal keine überschriebene Zeile
    # Pfade gehen absolut an den Daemon, Offsets als geprüfte Zahlen
    [(request, port)] = daemon.runner.calls
    assert port == "COM3"
    assert [i.file for i in request.images] == [str(daemon.work / "boot.bin"), str(daemon.work / "fw.bin")]
    assert [i.offset for i in request.images] == [0x1000, 0x10000]
    assert (request.chip, request.baud, request.erase_all) == ("auto", flash_mod.DEFAULT_BAUD, False)
    _settled(daemon)


def test_success_json_and_options(capsys, daemon) -> None:
    rc, out, err = _run(
        capsys, "--json", *FLASH_ARGS, "--chip", "esp32", "--baud", "921600", "--flash-mode", "dio",
        "--flash-freq", "40m", "--flash-size", "4MB", "--erase-all",
    )  # fmt: skip
    assert rc == cli.EXIT_OK, err
    [job] = [json.loads(x) for x in out.splitlines()]
    assert job["state"] == "done" and job["percent"] == 100 and job["rc"] == 0
    assert job["project"] == {"id": daemon.a, "name": "a"}
    assert job["port"] == "COM3" and job["chip"] == "esp32"
    assert "Flash finished" not in out + err  # das Ergebnis steht im JSON
    request = daemon.runner.calls[0][0]
    assert (request.chip, request.baud, request.flash_mode, request.flash_freq, request.flash_size) == (
        "esp32", 921600, "dio", "40m", "4MB",
    )  # fmt: skip
    assert request.erase_all is True
    _settled(daemon)


def test_failed_flash_exits_4(capsys, daemon) -> None:
    daemon.runner.rc, daemon.runner.error = 2, "A fatal error occurred: boom"
    rc, out, err = _run(capsys, *FLASH_ARGS)
    assert rc == cli.EXIT_ERROR
    assert out == ""
    assert "Flash failed: A fatal error occurred: boom (exit code 2)" in err
    _settled(daemon)

    rc, out, _err = _run(capsys, "--json", *FLASH_ARGS)  # auch bei Fehlschlag eine JSON-Zeile
    assert rc == cli.EXIT_ERROR
    [job] = [json.loads(x) for x in out.splitlines()]
    assert job["state"] == "failed" and job["rc"] == 2
    _settled(daemon)


# ---------------------------------------------------------------- Flash-Schutz


def test_device_owned_exits_5(capsys, daemon) -> None:
    daemon.store.upsert_device(MAC1, daemon.b)
    daemon.macs.macs["COM3"] = MAC1
    rc, out, err = _run(capsys, *FLASH_ARGS)
    assert rc == cli.EXIT_DEVICE_OWNED
    assert out == ""
    assert MAC1 in err and "project b" in err and "not flashing" in err
    assert cli.FORCE_FLASH_HINT in err
    assert daemon.runner.calls == []
    assert not daemon.manager.is_flashing("COM3")


def test_port_only_has_no_flash_protection(capsys, daemon, monkeypatch) -> None:
    daemon.store.upsert_device(MAC1, daemon.b)
    daemon.macs.macs["COM3"] = MAC1
    rc, _out, err = _run(capsys, "esp-flash", "--port", "COM3", "0x0", "fw.bin")
    assert rc == cli.EXIT_DEVICE_OWNED, err  # DBGMON_PROJECT=a geht mit: Schutz greift
    monkeypatch.delenv("DBGMON_PROJECT")
    rc, out, err = _run(capsys, "--json", "esp-flash", "--port", "COM3", "--force-flash", "0x0", "fw.bin")
    assert rc == cli.EXIT_OK, err  # nur der Port: ohne Schutz
    job = json.loads(out)
    # das Projekt der Verbindung: nach dem Identifizieren die des Boards (b)
    assert job["project"] == {"id": daemon.b, "name": "b"}
    assert daemon.runner.calls[0][0].force_flash is False  # ohne Projekt geht force_flash nicht mit
    assert [e["project_id"] for e in daemon.store.get_device(MAC1)["projects"]] == [daemon.b]
    _settled(daemon)


def test_force_flash_registers_board(capsys, daemon) -> None:
    daemon.store.upsert_device(MAC1, daemon.b)
    daemon.macs.macs["COM3"] = MAC1
    rc, out, err = _run(capsys, *FLASH_ARGS, "--force-flash")
    assert rc == cli.EXIT_OK, err
    assert "board also registered for project a (--force-flash)" in err  # Hinweis wie dbgmon flash
    assert "also registered" not in out
    assert daemon.runner.calls[0][0].force_flash is True
    assert {e["project_id"] for e in daemon.store.get_device(MAC1)["projects"]} == {daemon.a, daemon.b}
    _settled(daemon)

    # die Kombination ist jetzt bekannt: kein Hinweis mehr; im JSON steht forced
    rc, out, err = _run(capsys, "--json", *FLASH_ARGS, "--force-flash")
    assert rc == cli.EXIT_OK, err
    assert "also registered" not in err
    assert json.loads(out)["forced"] is False
    _settled(daemon)


# ---------------------------------------------------------------- Projektauswahl


def test_project_option_and_port(capsys, daemon) -> None:
    rc, out, err = _run(capsys, "--json", "-p", "b", "esp-flash", "0x0", "fw.bin")
    assert rc == cli.EXIT_OK, err
    job = json.loads(out)
    assert job["port"] == "COM4" and job["project"] == {"id": daemon.b, "name": "b"}
    _settled(daemon, "COM4")


def test_project_file(capsys, daemon, monkeypatch) -> None:
    monkeypatch.delenv("DBGMON_PROJECT")
    projectfile.write_project_file(daemon.work / projectfile.PROJECT_FILE, daemon.b, "b")
    rc, out, err = _run(capsys, "--json", "esp-flash", "0x0", "fw.bin")
    assert rc == cli.EXIT_OK, err
    assert json.loads(out)["project"] == {"id": daemon.b, "name": "b"}
    _settled(daemon, "COM4")


def test_project_or_port_required(capsys, daemon, monkeypatch) -> None:
    monkeypatch.delenv("DBGMON_PROJECT")
    rc, out, err = _run(capsys, "esp-flash", "0x0", "fw.bin")
    assert rc == cli.EXIT_ERROR and out == ""
    assert "no project given" in err and "--port COMn" in err
    assert daemon.runner.calls == []


def test_unknown_project_exits_4(capsys, daemon) -> None:
    rc, _out, err = _run(capsys, "-p", "nope", "esp-flash", "0x0", "fw.bin")
    assert rc == cli.EXIT_ERROR
    assert "(not_found)" in err
    assert daemon.runner.calls == []


# ---------------------------------------------------------------- Parameter- und API-Fehler


@pytest.mark.parametrize(
    "argv",
    [
        ["esp-flash"],  # kein Paar
        ["esp-flash", "0x0"],  # FILE fehlt
        ["esp-flash", "0x0", "fw.bin", "0x1000"],  # ungerade
        ["esp-flash", *["0x0", "fw.bin"] * (flash_mod.MAX_IMAGES + 1)],  # zu viele Paare
        ["esp-flash", "--baud", "12345", "0x0", "fw.bin"],
        ["esp-flash", "--flash-mode", "fast", "0x0", "fw.bin"],
        ["esp-flash", "--flash-size", "3MB", "0x0", "fw.bin"],
    ],
)
def test_parameter_errors_exit_4(capsys, daemon, argv) -> None:
    try:
        rc = cli.main(argv)  # eigene Prüfung der Paare
    except SystemExit as exc:  # argparse
        rc = exc.code
    cap = capsys.readouterr()
    assert rc == cli.EXIT_ERROR and cap.out == ""
    assert "error:" in cap.err
    assert daemon.runner.calls == []


def test_pairs_message(capsys, daemon) -> None:
    rc, _out, err = _run(capsys, "esp-flash", "0x0", "fw.bin", "0x1000")
    assert rc == cli.EXIT_ERROR and "come in pairs" in err


@pytest.mark.parametrize(
    ("argv", "needle"),
    [
        (["esp-flash", "0x0", "missing.bin"], "missing.bin"),  # Datei fehlt (absolut gemeldet)
        (["esp-flash", "-5", "fw.bin"], "offset"),  # negativer Offset
        (["esp-flash", "0x0", "fw.bin", "0x0", "boot.bin"], "overlap"),
        (["esp-flash", "--chip", "esp99", "0x0", "fw.bin"], "chip"),
    ],
)
def test_daemon_validation_exits_4(capsys, daemon, argv, needle) -> None:
    rc, out, err = _run(capsys, *argv)
    assert rc == cli.EXIT_ERROR and out == ""
    assert "(invalid_param)" in err and needle in err.lower()
    assert daemon.runner.calls == []


def test_flash_running_exits_4(capsys, daemon) -> None:
    daemon.runner.hold.set()
    first = daemon.manager.flash("a", {"images": [{"offset": 0, "file": str(daemon.work / "fw.bin")}]})
    assert daemon.runner.waiting.wait(5)
    rc, _out, err = _run(capsys, *FLASH_ARGS)
    assert rc == cli.EXIT_ERROR
    assert "(flash_running)" in err and first["id"] in err
    daemon.runner.go.set()
    _settled(daemon)


def test_esptool_missing_exits_4(capsys, daemon, monkeypatch) -> None:
    monkeypatch.setattr(flash_mod, "_chip_list_cache", None)
    monkeypatch.setitem(sys.modules, "esptool.targets", None)
    rc, _out, err = _run(capsys, *FLASH_ARGS)
    assert rc == cli.EXIT_ERROR and "(esptool_missing)" in err


# ---------------------------------------------------------------- Daemon weg, Strg+C


def test_unreachable_exits_3_with_hint(capsys, no_daemon) -> None:
    rc, out, err = _run(capsys, "esp-flash", "--port", "COM3", "0x0", "fw.bin")
    assert rc == cli.EXIT_UNREACHABLE and out == ""
    assert "not reachable" in err
    assert "dbgmon flash -- COMMAND" in err and "esptool directly" in err


def test_url_off_exits_3(capsys, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_URL", "off")
    rc, _out, err = _run(capsys, "esp-flash", "--port", "COM3", "0x0", "fw.bin")
    assert rc == cli.EXIT_UNREACHABLE and "dbgmon flash -- COMMAND" in err


def test_daemon_lost_while_following_exits_3(capsys, daemon, monkeypatch) -> None:
    daemon.runner.hold.set()

    def lost(self, path, query=None, timeout=0.0):
        raise Unreachable("daemon at x not reachable (gone)")

    monkeypatch.setattr(cli.Client, "get", lost)
    monkeypatch.setattr(cli, "ESP_FLASH_LOST_S", 0.1)
    rc, out, err = _run(capsys, *FLASH_ARGS)
    assert rc == cli.EXIT_UNREACHABLE and out == ""
    assert "lost the daemon while flashing" in err and "is unknown" in err
    daemon.runner.go.set()
    _settled(daemon)


def test_poll_survives_short_outage(daemon, monkeypatch) -> None:
    real_get = cli.Client.get
    fails = {"n": 2}

    def flaky(self, path, query=None, timeout=0.0):
        if fails["n"]:
            fails["n"] -= 1
            raise Unreachable("blip")
        return real_get(self, path, query, timeout)

    monkeypatch.setattr(cli.Client, "get", flaky)
    job = daemon.manager.flash("a", {"images": [{"offset": 0, "file": str(daemon.work / "fw.bin")}]})
    got = cli._poll_flash_job(cli.Client(), job["id"])
    assert got["id"] == job["id"] and fails["n"] == 0
    _settled(daemon)


def test_ctrl_c_while_following_exits_130(capsys, daemon, monkeypatch) -> None:
    daemon.runner.hold.set()

    def interrupt(client, job_id):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_poll_flash_job", interrupt)
    rc, out, err = _run(capsys, *FLASH_ARGS)
    assert rc == cli.EXIT_INTERRUPTED and out == ""
    assert "keeps running in the daemon" in err
    assert daemon.manager.is_flashing("COM3")  # der Flash läuft weiter
    daemon.runner.go.set()
    _settled(daemon)


# ---------------------------------------------------------------- Fortschrittsausgabe


def _job(percent: int, phase: str, file_index: int = 1, state: str = "running") -> dict[str, Any]:
    return {
        "id": "j1", "port": "COM3", "state": state, "phase": phase, "percent": percent,
        "file_index": file_index, "file_count": 2,
    }  # fmt: skip


def test_progress_without_terminal_every_10_percent() -> None:
    stream = io.StringIO()
    progress = cli.FlashProgress(stream)
    assert progress.tty is False
    for job in [
        _job(0, "preparing", 0),
        _job(0, "preparing", 0),
        _job(0, "writing"),
        _job(4, "writing"),
        _job(12, "writing"),
        _job(18, "writing"),
        _job(47, "writing", 2),
        _job(52, "writing", 2),
        _job(100, "verifying", 2),
        _job(100, "finished", 2, state="done"),
    ]:
        progress.update(job)
    progress.close()
    assert stream.getvalue().splitlines() == [
        "Flashing COM3: 0 %, file 0/2, preparing",
        "Flashing COM3: 0 %, file 1/2, writing",
        "Flashing COM3: 12 %, file 1/2, writing",
        "Flashing COM3: 47 %, file 2/2, writing",
        "Flashing COM3: 52 %, file 2/2, writing",
        "Flashing COM3: 100 %, file 2/2, verifying",
    ]


def test_progress_on_terminal_overwrites_one_line() -> None:
    stream = io.StringIO()
    progress = cli.FlashProgress(stream, tty=True)
    progress.update(_job(0, "preparing", 0))
    progress.update(_job(50, "writing"))
    progress.update(_job(100, "finished", 2, state="done"))
    progress.close()
    text = stream.getvalue()
    assert text.count("\n") == 1 and text.endswith("\n")
    frames = text.rstrip("\n").split("\r")[1:]
    assert len(frames) == 3
    bar = cli.ESP_FLASH_BAR_WIDTH
    assert frames[0].startswith(f"Flashing COM3 [{'.' * bar}]   0 %  file 0/2  preparing")
    expected = f"Flashing COM3 [{'#' * (bar // 2)}{'.' * (bar - bar // 2)}]  50 %  file 1/2  writing"
    # die kürzere Zeile überschreibt den Rest der längeren mit Leerzeichen
    assert frames[1] == expected + " " * (len(frames[0]) - len(expected))
    assert frames[2].rstrip() == f"Flashing COM3 [{'#' * bar}] 100 %  file 2/2  finished"
    assert len(frames[2]) >= len(frames[1])


def test_progress_close_without_output_writes_nothing() -> None:
    stream = io.StringIO()
    cli.FlashProgress(stream, tty=True).close()
    assert stream.getvalue() == ""


def test_body_only_given_options() -> None:
    args = cli.build_parser().parse_args(["esp-flash", "--force-flash", "0x1000", "a.bin"])
    images = cli._esp_flash_images(args.images)
    assert images == [{"offset": "0x1000", "file": str(Path("a.bin").absolute())}]
    assert cli._esp_flash_body(args, images, None) == {"images": images}  # force_flash nur mit Projekt
    assert cli._esp_flash_body(args, images, "a") == {"images": images, "force_flash": True}


def test_flash_hook_command_unchanged() -> None:
    """``dbgmon flash -- COMMAND`` behält seine Argumente (der alte Weg bleibt)."""
    args = cli.build_parser().parse_args(["flash", "--port", "COM3", "--", "esptool", "--chip", "esp32"])
    assert args.handler is cli.cmd_flash and args.command == ["--", "esptool", "--chip", "esp32"]
