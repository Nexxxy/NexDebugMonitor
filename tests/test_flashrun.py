"""Kindprozess des Daemon-Flashs (``dbgmon.flashrun``): argv, JSON-Logger, esptool-Vertrag.

Ohne Hardware: Der Vertragstest läuft über den echten CLI-Pfad ``esptool.main(argv,
esp=FakeEsp())`` — so fällt auf, wenn ein esptool-Update die Logger-Aufrufe ändert.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import types
import zlib
from pathlib import Path
from typing import Any

import esptool
import esptool.cmds as esptool_cmds
import pytest
import serial
from esp_pylib.logger import EspLog

from dbgmon import flashrun
from dbgmon.flashrun import JsonLineLogger, build_argv


def _job(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    job: dict[str, Any] = {
        "chip": "esp32",
        "port": "FAKE0",
        "baud": 460800,
        "after": "no-reset",
        "flash_mode": "dio",
        "flash_freq": "40m",
        "flash_size": "keep",
        "erase_all": False,
        "images": [],
    }
    job.update(overrides)
    return job


def _events(out: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]


@pytest.fixture
def restore_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    """``run`` setzt den globalen esptool-Logger; nach dem Test wieder den alten."""
    monkeypatch.setattr(EspLog, "instance", EspLog.instance)


# --- build_argv ----------------------------------------------------------------------


def test_build_argv_order_and_hyphen_forms(tmp_path: Path) -> None:
    job = _job(
        tmp_path,
        chip="esp32s3",
        port="COM7",
        baud=921600,
        after="hard-reset",
        images=[{"offset": 0x1000, "file": "D:/b/bootloader.bin"}, {"offset": 65536, "file": "D:/b/fw.bin"}],
    )
    assert build_argv(job) == [
        "--chip", "esp32s3", "--port", "COM7", "--baud", "921600",
        "--before", "default-reset", "--after", "hard-reset",
        "write-flash", "-z",
        "--flash-mode", "dio", "--flash-freq", "40m", "--flash-size", "keep",
        "0x1000", "D:/b/bootloader.bin", "0x10000", "D:/b/fw.bin",
    ]  # fmt: skip


def test_build_argv_erase_all_follows_z(tmp_path: Path) -> None:
    argv = build_argv(_job(tmp_path, erase_all=True, images=[{"offset": 0, "file": "x.bin"}]))
    i = argv.index("write-flash")
    assert argv[i : i + 3] == ["write-flash", "-z", "--erase-all"]
    assert argv[-2:] == ["0x0", "x.bin"]


# --- JsonLineLogger ------------------------------------------------------------------


def _logger() -> tuple[JsonLineLogger, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []
    return JsonLineLogger(events.append), events


def test_logger_messages_levels_and_empty_lines() -> None:
    logger, events = _logger()
    logger.print("Serial port", "COM3:")
    logger.print("")
    logger.print("   ")
    logger.note("Using stub")
    logger.warning("Careful")
    logger.error("Broken")
    logger.stage()
    logger.stage(finish=True)
    logger.set_verbosity("auto")
    assert events == [
        {"t": "msg", "level": "info", "text": "Serial port COM3:"},
        {"t": "msg", "level": "note", "text": "Using stub"},
        {"t": "msg", "level": "warning", "text": "Careful"},
        {"t": "msg", "level": "error", "text": "Broken"},
    ]


def test_logger_joins_end_fragments() -> None:
    logger, events = _logger()
    logger.print("Connecting...", end="")
    logger.print(".", end="")
    logger.print(".", end="")
    logger.print("")
    logger.print("Detecting chip type...", end="")
    logger.print(" ESP32")
    logger.print(".", end="")
    logger.error("Failed to connect")
    assert [e["text"] for e in events] == [
        "Connecting.....",
        "Detecting chip type... ESP32",
        ".",
        "Failed to connect",
    ]


def test_logger_writes_json_lines_to_stream() -> None:
    out = io.StringIO()
    logger = JsonLineLogger(out)
    logger.print("hello ä")
    logger.progress_bar(1, 2)
    lines = out.getvalue().splitlines()
    assert [json.loads(x)["t"] for x in lines] == ["msg", "progress"]
    assert all(x.isascii() for x in lines)


def test_logger_progress_file_index_and_retry() -> None:
    logger, events = _logger()
    for cur, total in [(10, 30), (30, 30), (5, 20), (10, 20), (4, 20), (20, 20), (7, 7)]:
        logger.progress_bar(cur, total, prefix="Writing", suffix="")
    assert [(e["file"], e["cur"], e["total"]) for e in events] == [
        (0, 10, 30),
        (0, 30, 30),
        (1, 5, 20),
        (1, 10, 20),
        (1, 4, 20),  # Neuversuch: neuer Balken, dieselbe Datei
        (1, 20, 20),
        (2, 7, 7),
    ]


# --- Vertragstest gegen esptool.main -------------------------------------------------


class FakeEsp:
    """Gerät ohne Port: nimmt Blöcke an, rechnet die MD5 wie der Chip (Spike F1)."""

    CHIP_NAME = "ESP32"
    IS_STUB = True
    secure_download_mode = False
    FLASH_WRITE_SIZE = 0x4000
    FLASH_SECTOR_SIZE = 0x1000
    FLASH_ENCRYPTED_WRITE_ALIGN = 32
    BOOTLOADER_FLASH_OFFSET = 0x1000
    ESP_IMAGE_MAGIC = 0xE9
    WRITE_FLASH_ATTEMPTS = 2
    _port = types.SimpleNamespace(port="FAKE0", close=lambda: None, open=lambda: None)

    def __init__(self) -> None:
        self.written: dict[int, bytes] = {}
        self.cur: list[Any] | None = None
        self.erased = False
        self.resets: list[str] = []

    def __getattr__(self, name: str) -> Any:  # get_*_enabled() u. a. → False
        return lambda *a, **k: False

    def get_chip_description(self) -> str:
        return "ESP32-D0WD (fake)"

    def get_chip_features(self) -> list[str]:
        return ["WiFi"]

    def get_crystal_freq(self) -> int:
        return 40

    def get_usb_mode(self) -> None:
        return None

    def read_mac(self, mac_type: str = "BASE_MAC") -> bytes:
        return b"\x24\x0a\xc4\x00\x00\x01"

    def run_stub(self, stub: Any = None) -> FakeEsp:
        return self

    def change_baud(self, baud: int) -> None:
        pass

    def flash_id(self, cache: bool = True) -> int:
        return 0x164020

    def flash_set_parameters(self, size: int) -> None:
        pass

    def flash_spi_attach(self, value: int) -> None:
        pass

    def hard_reset(self, uses_usb: bool = False) -> None:
        self.resets.append("hard")

    def soft_reset(self, stay_in_bootloader: bool) -> None:
        self.resets.append(f"soft(stay={stay_in_bootloader})")

    def erase_flash(self) -> None:
        self.erased = True

    def flash_begin(
        self, size: int, offset: int, encrypted_write: bool = False, logging: bool = True
    ) -> None:
        self.cur = [offset, bytearray(), None]

    def flash_block(self, data: bytes, seq: int, timeout: Any = None, encrypted: bool = False) -> None:
        assert self.cur is not None
        self.cur[1] += data

    def flash_defl_begin(self, size: int, compsize: int, offset: int, encrypted_write: bool = False) -> None:
        self.cur = [offset, bytearray(), zlib.decompressobj()]

    def flash_defl_block(self, data: bytes, seq: int, timeout: Any = None) -> None:
        assert self.cur is not None
        self.cur[1] += self.cur[2].decompress(data)

    def flash_finish(self, reboot: bool = False, timeout: Any = None) -> None:
        pass

    def flash_defl_finish(self, reboot: bool = False, timeout: Any = None) -> None:
        pass

    def flash_md5sum(self, addr: int, size: int) -> str:
        assert self.cur is not None
        self.written[self.cur[0]] = bytes(self.cur[1][:size])
        return hashlib.md5(bytes(self.cur[1][:size])).hexdigest()


class FailingEsp(FakeEsp):
    def flash_defl_begin(self, size: int, compsize: int, offset: int, encrypted_write: bool = False) -> None:
        raise esptool.FatalError("Flash write failed (simulated)")


class SerialDropEsp(FakeEsp):
    def flash_defl_block(self, data: bytes, seq: int, timeout: Any = None) -> None:
        raise serial.SerialException("device disconnected (simulated)")


class SilentStopEsp(FakeEsp):
    def flash_defl_begin(self, size: int, compsize: int, offset: int, encrypted_write: bool = False) -> None:
        raise StopIteration


@pytest.fixture
def fake_esptool(monkeypatch: pytest.MonkeyPatch, restore_logger: None) -> None:
    monkeypatch.setattr(esptool, "run_stub", lambda esp, plugins=None: esp)
    monkeypatch.setattr(esptool_cmds, "detect_flash_size", lambda esp: "4MB")


def _images(tmp_path: Path) -> list[dict[str, Any]]:
    a = tmp_path / "app.bin"
    a.write_bytes(b"\x00" * 100_000 + os.urandom(1000))
    b = tmp_path / "data.bin"
    b.write_bytes(os.urandom(20_000))
    return [{"offset": 0x10000, "file": str(a)}, {"offset": 0x200000, "file": str(b)}]


@pytest.mark.usefixtures("fake_esptool")
def test_contract_write_flash_progress_per_file_and_done(tmp_path: Path) -> None:
    images = _images(tmp_path)
    esp = FakeEsp()
    out = io.StringIO()
    rc = flashrun.run(_job(tmp_path, images=images, flash_size="detect"), out, esp=esp)
    events = _events(out)
    assert rc == 0
    assert events[-1] == {"t": "done", "rc": 0, "error": None}
    progress = [e for e in events if e["t"] == "progress"]
    assert {e["file"] for e in progress} == {0, 1}
    for index in (0, 1):
        bars = [e for e in progress if e["file"] == index]
        assert bars[-1]["cur"] == bars[-1]["total"] > 0
        assert all(e["cur"] <= e["total"] for e in bars)
    assert [e["file"] for e in progress] == sorted(e["file"] for e in progress)
    assert all(e["t"] in ("msg", "progress", "done") for e in events)
    assert any(e["t"] == "msg" for e in events)
    # Daten kamen an; ``--after no-reset`` verlässt nur den Stub und bleibt im Bootloader
    assert esp.written[0x10000] == Path(images[0]["file"]).read_bytes()
    assert esp.written[0x200000] == Path(images[1]["file"]).read_bytes()
    assert esp.resets == ["soft(stay=True)"]


class FlakyEsp(FakeEsp):
    """Bricht im zweiten Block der ersten Datei einmal ab; esptool versucht es erneut."""

    def __init__(self) -> None:
        super().__init__()
        self.failed = False

    def _maybe_drop(self, seq: int) -> None:
        if seq == 1 and not self.failed:
            self.failed = True
            raise serial.SerialException("simulated drop")

    def flash_defl_block(self, data: bytes, seq: int, timeout: Any = None) -> None:
        self._maybe_drop(seq)
        super().flash_defl_block(data, seq, timeout=timeout)

    def flash_block(self, data: bytes, seq: int, timeout: Any = None, encrypted: bool = False) -> None:
        # Zufallsdaten lassen sich nicht komprimieren → esptool schreibt sie unkomprimiert
        self._maybe_drop(seq)
        super().flash_block(data, seq, timeout=timeout, encrypted=encrypted)


@pytest.mark.usefixtures("fake_esptool")
def test_contract_retry_stays_on_same_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(esptool_cmds.time, "sleep", lambda s: None)
    images = _images(tmp_path)
    Path(images[0]["file"]).write_bytes(os.urandom(40_000))  # mehrere Blöcke trotz -z
    esp = FlakyEsp()
    out = io.StringIO()
    rc = flashrun.run(_job(tmp_path, images=images), out, esp=esp)
    events = _events(out)
    assert esp.failed
    assert rc == 0, events[-1]
    progress = [(e["file"], e["cur"], e["total"]) for e in events if e["t"] == "progress"]
    first = [p for p in progress if p[0] == 0]
    # der Balken der ersten Datei beginnt nach dem Abbruch neu (cur steigt nicht), bleibt aber Datei 0
    assert any(b[1] <= a[1] for a, b in zip(first, first[1:], strict=False))
    assert first[-1][1] == first[-1][2]
    assert {p[0] for p in progress} == {0, 1}
    assert esp.written[0x10000] == Path(images[0]["file"]).read_bytes()


@pytest.mark.usefixtures("fake_esptool")
def test_contract_erase_all(tmp_path: Path) -> None:
    esp = FakeEsp()
    out = io.StringIO()
    rc = flashrun.run(_job(tmp_path, images=_images(tmp_path)[:1], erase_all=True), out, esp=esp)
    assert rc == 0
    assert esp.erased


@pytest.mark.parametrize(
    ("esp_cls", "rc", "fragment"),
    [
        (FailingEsp, 2, "Flash write failed (simulated)"),
        (SerialDropEsp, 1, "device disconnected (simulated)"),
        (SilentStopEsp, 2, "stopped responding"),
    ],
)
@pytest.mark.usefixtures("fake_esptool")
def test_errors_map_to_rc(tmp_path: Path, esp_cls: type[FakeEsp], rc: int, fragment: str) -> None:
    out = io.StringIO()
    assert flashrun.run(_job(tmp_path, images=_images(tmp_path)[:1]), out, esp=esp_cls()) == rc
    done = _events(out)[-1]
    assert done["t"] == "done"
    assert done["rc"] == rc
    assert fragment in done["error"]


@pytest.mark.usefixtures("restore_logger")
def test_usage_error_is_rc_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = io.StringIO()
    job = _job(tmp_path, flash_mode="bogus", images=[{"offset": 0, "file": str(tmp_path / "x.bin")}])
    assert flashrun.run(job, out, esp=FakeEsp()) == 2
    assert _events(out)[-1] == {"t": "done", "rc": 2, "error": None}


@pytest.mark.parametrize(
    ("exc", "rc", "error"),
    [
        (SystemExit(None), 0, None),
        (SystemExit(0), 0, None),
        (SystemExit(3), 3, None),
        (KeyboardInterrupt(), 2, "Run cancelled."),
        (RuntimeError("boom"), 1, "RuntimeError: boom"),
    ],
)
@pytest.mark.usefixtures("restore_logger")
def test_main_exceptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: BaseException, rc: int, error: str | None
) -> None:
    def fake_main(argv: list[str], esp: Any = None) -> None:
        raise exc

    monkeypatch.setattr(esptool, "main", fake_main)
    out = io.StringIO()
    assert flashrun.run(_job(tmp_path, images=[]), out) == rc
    assert _events(out)[-1] == {"t": "done", "rc": rc, "error": error}


def test_invalid_job_is_rc_1() -> None:
    out = io.StringIO()
    assert flashrun.run({"chip": "esp32"}, out) == 1
    done = _events(out)[-1]
    assert done["rc"] == 1
    assert "invalid flash job" in done["error"]


# --- als Kindprozess -----------------------------------------------------------------


def _run_module(stdin: str) -> subprocess.CompletedProcess[str]:
    # wie der Daemon (flash._child_env/Popen): Kind schreibt UTF-8, wir lesen UTF-8 —
    # sonst hängt das Ergebnis von PYTHONIOENCODING und der Codepage der Umgebung ab
    env = {**os.environ, "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-m", "dbgmon.flashrun"],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def test_module_rejects_non_json_stdin() -> None:
    proc = _run_module("not json")
    assert proc.returncode == 1
    lines = proc.stdout.splitlines()
    assert len(lines) == 1
    done = json.loads(lines[0])
    assert done["t"] == "done" and done["rc"] == 1
    assert "invalid flash job" in done["error"]


def test_module_usage_error_goes_to_stderr(tmp_path: Path) -> None:
    job = _job(tmp_path, port="NO-SUCH-PORT", flash_freq="1m", images=[{"offset": 0, "file": "x.bin"}])
    proc = _run_module(json.dumps(job))
    assert proc.returncode == 2
    events = [json.loads(x) for x in proc.stdout.splitlines()]  # nur JSON-Zeilen auf stdout
    assert events[-1] == {"t": "done", "rc": 2, "error": None}
    assert all(e["t"] == "msg" for e in events[:-1])
    assert "--flash-freq" in proc.stderr
