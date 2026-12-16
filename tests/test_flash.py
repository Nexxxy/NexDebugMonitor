"""Daemon-Flash ohne Link/Server: Auftragsprüfung, --after-Modus, Fortschritt, Runner.

Ohne Hardware: Der Runner-Test startet statt ``dbgmon.flashrun`` ein kleines Python-Skript,
das JSON-Zeilen wie der echte Kindprozess ausgibt.
"""

from __future__ import annotations

import json
import os
import sys
import textwrap
import threading
import time
import types
from pathlib import Path
from typing import Any

import pytest

from dbgmon import flash
from dbgmon.flash import (
    FlashError,
    FlashImage,
    FlashRequest,
    ProgressAggregator,
    after_mode,
    job_payload,
    parse_request,
    run_flash_process,
)

# --- parse_request -------------------------------------------------------------------


def _bin(tmp_path: Path, name: str = "fw.bin", data: bytes = b"\xe9" + b"\x00" * 99) -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def _body(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"images": [{"offset": "0x10000", "file": _bin(tmp_path)}]}
    body.update(overrides)
    return body


def _invalid(body: Any, *fragments: str) -> FlashError:
    with pytest.raises(FlashError) as info:
        parse_request(body)
    assert info.value.code == "invalid_param"
    for fragment in fragments:
        assert fragment in info.value.message
    return info.value


def test_defaults(tmp_path: Path) -> None:
    request = parse_request(_body(tmp_path))
    assert request == FlashRequest(
        images=(FlashImage(offset=0x10000, file=_bin(tmp_path), size=100),),
        chip="auto",
        baud=460800,
        flash_mode="keep",
        flash_freq="keep",
        flash_size="keep",
        erase_all=False,
        force_flash=False,
        port=None,
    )
    assert request.total_bytes == 100
    with pytest.raises(AttributeError):
        request.baud = 115200  # type: ignore[misc]


def test_all_fields_and_normalization(tmp_path: Path) -> None:
    images = [
        {"offset": 4096, "file": _bin(tmp_path, "boot.BIN")},
        {"offset": " 0X8000 ", "file": _bin(tmp_path, "part.bin")},
        {"offset": "65536", "file": _bin(tmp_path, "app.bin")},
    ]
    request = parse_request(
        {
            "port": " COM7 ",
            "chip": "ESP32-S3",
            "baud": 921600,
            "flash_mode": "DIO",
            "flash_freq": "80M",
            "flash_size": "4mb-C1",
            "erase_all": True,
            "force_flash": True,
            "images": images,
        }
    )
    assert request.port == "COM7"
    assert request.chip == "esp32s3"
    assert request.baud == 921600
    assert (request.flash_mode, request.flash_freq, request.flash_size) == ("dio", "80m", "4MB-c1")
    assert request.erase_all is True and request.force_flash is True
    assert [i.offset for i in request.images] == [0x1000, 0x8000, 0x10000]


@pytest.mark.parametrize("chip", ["auto", "AUTO", "esp32", "esp32c3", "ESP32_C6", "esp8266"])
def test_chip_accepted(tmp_path: Path, chip: str) -> None:
    assert parse_request(_body(tmp_path, chip=chip)).chip in flash.chip_choices()


def test_chip_list_from_esptool() -> None:
    from esptool.targets import CHIP_LIST

    assert flash.chip_choices() == ("auto", *CHIP_LIST)


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"chip": "esp99"}, "chip: unsupported value"),
        ({"chip": 32}, "chip: expected a string"),
        ({"baud": 9600}, "baud: unsupported value 9600"),
        ({"baud": "460800"}, "baud: unsupported value"),
        ({"baud": True}, "baud: unsupported value"),
        ({"flash_mode": "fast"}, "flash_mode: unsupported value"),
        ({"flash_freq": "100m"}, "flash_freq: unsupported value"),
        ({"flash_size": "3MB"}, "flash_size: unsupported value"),
        ({"flash_size": 4}, "flash_size: expected a string"),
        ({"erase_all": "yes"}, "erase_all: expected true or false"),
        ({"erase_all": 1}, "erase_all: expected true or false"),
        ({"force_flash": 0}, "force_flash: expected true or false"),
        ({"port": ""}, "port: expected a non-empty string"),
        ({"port": 3}, "port: expected a non-empty string"),
        ({"command": "rm -rf /"}, "unknown field(s): command"),
        ({"extra_args": ["--trace"], "zzz": 1}, "unknown field(s): extra_args, zzz"),
    ],
)
def test_invalid_params(tmp_path: Path, overrides: dict[str, Any], fragment: str) -> None:
    _invalid(_body(tmp_path, **overrides), fragment)


def test_body_must_be_object() -> None:
    _invalid([], "request body must be a JSON object")
    _invalid(None, "request body must be a JSON object")


def test_images_structure(tmp_path: Path) -> None:
    good = {"offset": 0, "file": _bin(tmp_path)}
    _invalid({}, "images: missing")
    _invalid({"images": None}, "images: expected a list")
    _invalid({"images": {"offset": 0}}, "images: expected a list")
    _invalid({"images": []}, "images: expected 1 to 16 entries, got 0")
    many = [{"offset": i * 0x1000, "file": _bin(tmp_path)} for i in range(17)]
    _invalid({"images": many}, "expected 1 to 16 entries, got 17")
    _invalid({"images": [good, "x"]}, "images[1]: expected an object")
    _invalid({"images": [good, {"offset": 0x2000}]}, "images[1].file: missing")
    _invalid({"images": [{"file": _bin(tmp_path)}]}, "images[0].offset: missing")
    _invalid({"images": [{**good, "encrypt": True}]}, "images[0]: unknown field(s): encrypt")


def test_sixteen_images_ok(tmp_path: Path) -> None:
    images = [{"offset": i * 0x1000, "file": _bin(tmp_path)} for i in range(16)]
    assert len(parse_request({"images": images}).images) == 16


@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        (0, 0), ("0", 0), ("0x0", 0), ("0xE000", 0xE000), ("0xe000", 0xE000),
        (" 57344 ", 57344), (0x10000, 0x10000),
    ],  # fmt: skip
)
def test_offsets_ok(tmp_path: Path, offset: Any, expected: int) -> None:
    request = parse_request({"images": [{"offset": offset, "file": _bin(tmp_path)}]})
    assert request.images[0].offset == expected


@pytest.mark.parametrize(
    ("offset", "fragment"),
    [
        (-1, "must not be negative"),
        ("-0x10", "is not a hex"),
        ("0x", "is not a hex"),
        ("0xZZ", "is not a hex"),
        ("1_000", "is not a hex"),
        ("1e3", "is not a hex"),
        ("", "is not a hex"),
        (1.5, "expected an integer"),
        (True, "expected an integer"),
        (None, "expected an integer"),
        (0x1_0000_0000, "beyond the 32-bit"),
    ],
)
def test_offsets_invalid(tmp_path: Path, offset: Any, fragment: str) -> None:
    _invalid({"images": [{"offset": offset, "file": _bin(tmp_path)}]}, "images[0].offset", fragment)


def test_file_checks(tmp_path: Path) -> None:
    def file_error(value: Any, fragment: str) -> None:
        _invalid({"images": [{"offset": 0, "file": value}]}, "images[0].file", fragment)

    file_error("fw.bin", "path must be absolute")
    file_error("./build/fw.bin", "path must be absolute")
    file_error(None, "expected an absolute file path")
    file_error("  ", "expected an absolute file path")
    file_error(str(tmp_path / "missing.bin"), "file not found")
    file_error(_bin(tmp_path, "fw.hex", b":10000000"), "only .bin files")
    file_error(_bin(tmp_path, "fw.elf"), "only .bin files")
    file_error(_bin(tmp_path, "empty.bin", b""), "file is empty")
    file_error(_bin(tmp_path, "intel.bin", b":020000040000FA\n"), "Intel HEX")
    folder = tmp_path / "folder.bin"
    folder.mkdir()
    file_error(str(folder), "not a regular file")


def test_second_image_error_names_entry(tmp_path: Path) -> None:
    images = [{"offset": 0, "file": _bin(tmp_path)}, {"offset": 0x8000, "file": "rel.bin"}]
    _invalid({"images": images}, "images[1].file: path must be absolute")


def test_overlap_rounded_to_sectors(tmp_path: Path) -> None:
    small = _bin(tmp_path, "small.bin", b"\x01" * 16)
    big = _bin(tmp_path, "big.bin", b"\x01" * 0x1001)  # zwei Sektoren
    # gleicher Sektor, Bytes überlappen nicht → trotzdem abgelehnt
    _invalid(
        {"images": [{"offset": 0x1000, "file": small}, {"offset": 0x1800, "file": small}]},
        "images[1]: range 0x1000-0x2000 overlaps images[0]",
    )
    # zweiter Sektor der großen Datei
    _invalid(
        {"images": [{"offset": 0x8000, "file": small}, {"offset": 0x7000, "file": big}]},
        "images[1]",
        "overlaps images[0]",
    )
    # direkt angrenzend ist erlaubt
    ok = parse_request({"images": [{"offset": 0x1000, "file": big}, {"offset": 0x3000, "file": small}]})
    assert len(ok.images) == 2


def test_esptool_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flash, "_chip_list_cache", None)
    monkeypatch.setitem(sys.modules, "esptool.targets", None)
    with pytest.raises(FlashError) as info:
        parse_request(_body(tmp_path))
    assert info.value.code == "esptool_missing"
    with pytest.raises(FlashError):
        parse_request({"unknown": 1})  # esptool_missing vor Parameterfehlern


# --- after_mode ----------------------------------------------------------------------


def _port(device: str, vid: int | None, pid: int | None) -> Any:
    return types.SimpleNamespace(device=device, vid=vid, pid=pid)


def test_after_mode() -> None:
    ports = [
        _port("COM3", 0x10C4, 0xEA60),  # CP2102
        _port("COM4", 0x303A, 0x1001),  # USB-Serial-JTAG
        _port("COM5", 0x303A, 0x0002),  # natives USB-OTG (TinyUSB-CDC)
        _port("COM6", None, None),
    ]
    assert after_mode("COM3", ports) == "no-reset"
    assert after_mode("COM4", ports) == "no-reset"
    assert after_mode("COM5", ports) == "hard-reset"
    assert after_mode("COM6", ports) == "no-reset"
    assert after_mode("COM9", ports) == "no-reset"
    assert after_mode("loop://", ports) == "no-reset"
    assert after_mode("socket://localhost:1234", [_port("socket://localhost:1234", 0x303A, 2)]) == "no-reset"
    assert after_mode("COM9", []) == "no-reset"


@pytest.mark.skipif(sys.platform != "win32", reason="Groß/klein bei Portnamen nur unter Windows egal")
def test_after_mode_port_name_case_insensitive_on_windows() -> None:
    assert after_mode("com5", [_port("COM5", 0x303A, 0x0002)]) == "hard-reset"


def test_after_mode_default_port_list() -> None:
    assert after_mode("DBGMON-NO-SUCH-PORT") == "no-reset"


# --- ProgressAggregator --------------------------------------------------------------


def _progress(file: int, cur: int, total: int) -> dict[str, Any]:
    return {"t": "progress", "file": file, "cur": cur, "total": total}


def test_aggregator_weighted_by_size() -> None:
    agg = ProgressAggregator([1000, 3000])
    assert agg.snapshot() == {
        "percent": 0, "phase": "preparing", "file_index": 0, "file_count": 2,
        "bytes_done": 0, "bytes_total": 4000,
    }  # fmt: skip
    agg.update({"t": "msg", "level": "info", "text": "Connecting...."})
    assert agg.phase == "preparing"
    agg.update(_progress(0, 50, 100))  # komprimierte Bytes, halbe Datei
    assert (agg.phase, agg.file_index, agg.bytes_done, agg.percent) == ("writing", 1, 500, 12)
    agg.update(_progress(0, 100, 100))
    assert (agg.bytes_done, agg.percent, agg.phase) == (1000, 25, "writing")
    agg.update(_progress(1, 400, 1200))
    assert (agg.file_index, agg.bytes_done, agg.percent) == (2, 2000, 50)
    agg.update(_progress(1, 1200, 1200))
    assert (agg.phase, agg.bytes_done, agg.percent) == ("verifying", 4000, 99)
    agg.update({"t": "done", "rc": 0, "error": None})
    assert (agg.phase, agg.percent, agg.rc, agg.error) == ("finished", 100, 0, None)


def test_aggregator_retry_never_goes_back() -> None:
    agg = ProgressAggregator([1000, 1000])
    agg.update(_progress(0, 60, 100))
    assert agg.percent == 30
    agg.update(_progress(0, 10, 100))  # Neuversuch derselben Datei
    assert (agg.percent, agg.bytes_done, agg.file_index) == (30, 600, 1)
    agg.update(_progress(0, 80, 100))
    assert agg.percent == 40
    agg.update(_progress(0, 100, 100))
    agg.update(_progress(1, 10, 100))
    assert (agg.file_index, agg.percent) == (2, 55)


def test_aggregator_erase_all_stays_preparing() -> None:
    agg = ProgressAggregator([1000])
    for text in ("Erasing flash (this may take a while)...", "Chip erase completed successfully."):
        agg.update({"t": "msg", "level": "info", "text": text})
    assert (agg.phase, agg.percent, agg.file_index) == ("preparing", 0, 0)
    agg.update(_progress(0, 1, 2))
    assert agg.phase == "writing"


def test_aggregator_verify_between_files_stays_writing() -> None:
    agg = ProgressAggregator([10, 10, 10])
    agg.update(_progress(0, 5, 5))
    assert agg.phase == "writing"
    agg.update(_progress(1, 5, 5))
    assert agg.phase == "writing"
    agg.update(_progress(2, 5, 5))
    assert agg.phase == "verifying"


def test_aggregator_failure_keeps_percent() -> None:
    agg = ProgressAggregator([1000, 1000])
    agg.update(_progress(0, 100, 100))
    agg.update({"t": "msg", "level": "error", "text": "Lost connection"})
    agg.update({"t": "done", "rc": 2, "error": "No ESP32 answered on COM3"})
    assert (agg.phase, agg.percent, agg.bytes_done) == ("finished", 50, 1000)
    assert (agg.rc, agg.error, agg.last_error_message) == (2, "No ESP32 answered on COM3", "Lost connection")
    agg.update(_progress(1, 100, 100))  # nach dem Ende ohne Wirkung
    assert agg.percent == 50


def test_aggregator_robust_against_odd_events() -> None:
    agg = ProgressAggregator([100])
    agg.update(_progress(5, 50, 100))  # Index außerhalb → letzte Datei
    assert (agg.file_index, agg.percent) == (1, 50)
    agg.update({"t": "progress", "file": "x"})
    agg.update({"t": "progress", "file": 0, "cur": 1, "total": 0})  # total 0 → fertig
    assert agg.percent == 99
    agg.update({"t": "unknown"})
    agg.update({"t": "done", "rc": "bad"})
    assert (agg.rc, agg.percent) == (1, 99)


def test_should_publish_throttles() -> None:
    agg = ProgressAggregator([1000, 1000], interval_s=0.2)
    assert agg.should_publish(0.0)  # erster Stand immer
    assert not agg.should_publish(0.01)  # unverändert
    agg.update(_progress(0, 10, 100))  # Phase + Datei wechseln → sofort
    assert agg.should_publish(0.02)
    agg.update(_progress(0, 20, 100))
    assert not agg.should_publish(0.05)  # nur Prozent, zu früh
    assert not agg.should_publish(0.21)  # noch keine 0,2 s seit dem letzten Senden
    assert agg.should_publish(0.23)
    assert not agg.should_publish(0.30)  # unverändert
    agg.update(_progress(0, 30, 100))
    agg.update(_progress(0, 100, 100))
    agg.update(_progress(1, 1, 100))  # Dateiwechsel → sofort
    assert agg.should_publish(0.31)
    agg.update(_progress(1, 100, 100))  # Phase verifying → sofort
    assert agg.should_publish(0.32)
    agg.update({"t": "done", "rc": 0})  # Ende → sofort
    assert agg.should_publish(0.33)
    assert not agg.should_publish(5.0)


def test_should_publish_rate_over_many_events() -> None:
    agg = ProgressAggregator([100_000])
    published = 0
    for i in range(1, 451):  # 45 Aufrufe/s über 10 s
        agg.update(_progress(0, i, 450))
        published += agg.should_publish(i / 45)
    assert 45 <= published <= 55


# --- Runner --------------------------------------------------------------------------

FAKE_CHILD = textwrap.dedent(
    """
    import json, os, sys, time
    mode = sys.argv[1]
    job = json.loads(sys.stdin.read())
    def emit(**ev):
        sys.stdout.write(json.dumps(ev) + "\\n")
        sys.stdout.flush()
    if mode == "ok":
        emit(t="msg", level="info", text="Connecting....")
        print("not json at all", flush=True)
        print("", flush=True)
        print('{"t": "weird"}', flush=True)
        emit(t="progress", file=0, cur=5, total=10)
        emit(t="progress", file=0, cur=10, total=10)
        emit(t="done", rc=0, error=None)
        sys.exit(0)
    if mode == "env":
        keys = sorted(k for k in os.environ if k.upper().startswith("ESPTOOL_"))
        emit(t="msg", level="info", text=json.dumps({
            "job": job, "esptool_env": keys, "cwd": os.getcwd(), "files": os.listdir("."),
            "no_color": os.environ.get("NO_COLOR"), "enc": os.environ.get("PYTHONIOENCODING"),
            "unbuf": os.environ.get("PYTHONUNBUFFERED")}))
        sys.exit(0)
    if mode == "connect_fail":
        emit(t="msg", level="info", text="Connecting......")
        emit(t="done", rc=2, error="Failed to connect to ESP32: No serial data received.")
        sys.exit(2)
    if mode == "busy":
        emit(t="done", rc=2, error="Could not open COM3, the port is busy or doesn't exist.\\n"
             "(could not open port 'COM3': PermissionError(13, 'Access is denied.', None, 5))")
        sys.exit(2)
    if mode == "fatal":
        emit(t="msg", level="error", text="Something odd")
        emit(t="done", rc=2, error="Invalid head of packet (0x41)\\nsecond line")
        sys.exit(2)
    if mode == "crash":
        sys.stderr.write("Traceback (most recent call last):\\n  boom\\nRuntimeError: kaputt\\n")
        sys.exit(3)
    if mode == "hang":
        emit(t="progress", file=0, cur=1, total=10)
        time.sleep(60)
    """
)


@pytest.fixture
def fake_child(tmp_path: Path) -> Any:
    script = tmp_path / "fake_flashrun.py"
    script.write_text(FAKE_CHILD, encoding="utf-8")

    def run(mode: str, timeout_s: float = 30.0, request: FlashRequest | None = None) -> tuple[Any, list[Any]]:
        events: list[dict[str, Any]] = []
        req = request or FlashRequest(images=(FlashImage(offset=0x10000, file=str(script), size=10),))
        result = run_flash_process(
            req, "COM3", "no-reset", events.append, timeout_s, command=[sys.executable, str(script), mode]
        )
        return result, events

    return run


def test_job_payload() -> None:
    request = FlashRequest(
        images=(FlashImage(0x1000, "D:/b/boot.bin", 10), FlashImage(0x10000, "D:/b/fw.bin", 20)),
        chip="esp32",
        baud=921600,
        flash_mode="dio",
        erase_all=True,
        force_flash=True,
        port="COM9",
    )
    assert job_payload(request, "COM3", "hard-reset") == {
        "chip": "esp32",
        "port": "COM3",
        "baud": 921600,
        "after": "hard-reset",
        "flash_mode": "dio",
        "flash_freq": "keep",
        "flash_size": "keep",
        "erase_all": True,
        "images": [{"offset": 0x1000, "file": "D:/b/boot.bin"}, {"offset": 0x10000, "file": "D:/b/fw.bin"}],
    }


def test_runner_success_forwards_events(fake_child: Any) -> None:
    (rc, error), events = fake_child("ok")
    assert (rc, error) == (0, None)
    assert events == [
        {"t": "msg", "level": "info", "text": "Connecting...."},
        {"t": "msg", "level": "info", "text": "not json at all"},
        {"t": "msg", "level": "info", "text": '{"t": "weird"}'},
        {"t": "progress", "file": 0, "cur": 5, "total": 10},
        {"t": "progress", "file": 0, "cur": 10, "total": 10},
        {"t": "done", "rc": 0, "error": None},
    ]


def test_runner_environment_and_job(fake_child: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ESPTOOL_PORT", "COM99")
    monkeypatch.setenv("ESPTOOL_CFGFILE", "x.cfg")
    monkeypatch.setenv("NO_COLOR", "")
    (rc, _), events = fake_child("env")
    assert rc == 0
    info = json.loads(events[0]["text"])
    assert info["esptool_env"] == []
    assert (info["no_color"], info["enc"], info["unbuf"]) == ("1", "utf-8", "1")
    assert info["files"] == []  # leeres Arbeitsverzeichnis
    assert os.path.basename(info["cwd"]).startswith("dbgmon-flash-")
    assert not os.path.exists(info["cwd"])  # nach dem Lauf aufgeräumt
    assert info["job"]["port"] == "COM3"
    assert info["job"]["after"] == "no-reset"
    assert info["job"]["images"][0]["offset"] == 0x10000


@pytest.mark.parametrize(
    ("mode", "rc", "error"),
    [
        ("connect_fail", 2, "No ESP32 answered on COM3 (could not enter download mode)"),
        ("busy", 2, "Port COM3 is busy (opened by another program?)"),
        ("fatal", 2, "esptool failed on COM3 (exit code 2): Invalid head of packet (0x41)"),
        ("crash", 3, "esptool failed on COM3 (exit code 3): RuntimeError: kaputt"),
    ],
)
def test_runner_failures(fake_child: Any, mode: str, rc: int, error: str) -> None:
    result, events = fake_child(mode)
    assert result == (rc, error)
    assert events[-1] == {"t": "done", "rc": rc, "error": error}
    assert [e for e in events if e["t"] == "done"] == [events[-1]]


def test_runner_timeout_kills_child(fake_child: Any) -> None:
    start = time.monotonic()
    (rc, error), events = fake_child("hang", timeout_s=1.5)
    assert time.monotonic() - start < 15
    assert rc != 0
    assert error == "esptool did not finish within 1.5 s on COM3"
    assert events[0] == {"t": "progress", "file": 0, "cur": 1, "total": 10}
    assert events[-1] == {"t": "done", "rc": rc, "error": error}


def test_runner_cancel_kills_child(tmp_path: Path) -> None:
    """``cancel`` (Daemon-Stopp) beendet den Kindprozess; rc ≠ 0, genau ein ``done``."""
    script = tmp_path / "fake_flashrun.py"
    script.write_text(FAKE_CHILD, encoding="utf-8")
    request = FlashRequest(images=(FlashImage(0, str(script), 10),))
    cancel = threading.Event()
    events: list[dict[str, Any]] = []

    def on_event(event: dict[str, Any]) -> None:
        events.append(event)
        if event["t"] == "progress":
            cancel.set()  # sobald das Kind läuft

    start = time.monotonic()
    rc, error = run_flash_process(
        request, "COM3", "no-reset", on_event, 60.0, cancel=cancel,
        command=[sys.executable, str(script), "hang"],
    )
    assert time.monotonic() - start < 15
    assert rc != 0
    assert error == "flashing COM3 was cancelled"
    assert events[-1] == {"t": "done", "rc": rc, "error": error}
    assert [e for e in events if e["t"] == "done"] == [events[-1]]


def test_runner_cancel_unset_does_not_interfere(fake_child: Any, tmp_path: Path) -> None:
    script = tmp_path / "fake_flashrun.py"
    request = FlashRequest(images=(FlashImage(0, str(script), 10),))
    events: list[dict[str, Any]] = []
    result = run_flash_process(
        request, "COM3", "no-reset", events.append, 30.0, cancel=threading.Event(),
        command=[sys.executable, str(script), "ok"],
    )
    assert result == (0, None)
    assert events[-1] == {"t": "done", "rc": 0, "error": None}


def test_flash_job_to_dict_and_update() -> None:
    job = flash.FlashJob("abc123def456", {"id": "x", "name": "n"}, "COM3", "auto", 2, 300, "T0")
    d = job.to_dict()
    assert d == {
        "id": "abc123def456", "project": {"id": "x", "name": "n"}, "port": "COM3", "chip": "auto",
        "forced": False, "state": "running", "phase": "preparing", "percent": 0, "file_index": 0,
        "file_count": 2, "bytes_done": 0, "bytes_total": 300, "started": "T0", "ended": None,
        "start_line_id": None, "rc": None, "error": None,
    }
    assert job.running
    job.update(state="done", percent=100, rc=0)
    assert not job.running and job.to_dict()["percent"] == 100
    with pytest.raises(AttributeError):
        job.update(nonsense=1)


def test_runner_start_failure(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    request = FlashRequest(images=(FlashImage(0, "x.bin", 1),))
    rc, error = run_flash_process(
        request, "COM3", "no-reset", events.append, 5.0, command=[str(tmp_path / "no-such-python.exe")]
    )
    assert rc == 1
    assert error is not None and error.startswith("Could not start esptool:")
    assert events == [{"t": "done", "rc": 1, "error": error}]


def test_runner_callback_error_stops_child(fake_child: Any, tmp_path: Path) -> None:
    script = tmp_path / "fake_flashrun.py"
    request = FlashRequest(images=(FlashImage(0, str(script), 1),))

    def explode(event: dict[str, Any]) -> None:
        raise RuntimeError("consumer broke")

    start = time.monotonic()
    with pytest.raises(RuntimeError, match="consumer broke"):
        run_flash_process(
            request, "COM3", "no-reset", explode, 30.0, command=[sys.executable, str(script), "hang"]
        )
    assert time.monotonic() - start < 15


def test_default_runner_runs_flashrun_module(tmp_path: Path) -> None:
    """Echter Kindprozess ``dbgmon.flashrun`` bis zum Usage-Fehler von esptool (kein Port)."""
    request = FlashRequest(
        images=(FlashImage(0x10000, _bin(tmp_path), 100),), flash_freq="1m"  # von esptool abgelehnt
    )
    events: list[dict[str, Any]] = []
    rc, error = flash.DEFAULT_RUNNER(request, "DBGMON-NO-SUCH-PORT", "no-reset", events.append, 60.0)
    assert rc == 2
    assert error is not None
    assert error.startswith(
        "esptool failed on DBGMON-NO-SUCH-PORT (exit code 2): Invalid value for '--flash-freq'"
    )
    assert "'12m'." in error  # ganzer Rahmen-Text, ohne Rahmenzeichen
    assert not any("─" <= ch <= "╿" for ch in error)
    assert events[-1] == {"t": "done", "rc": 2, "error": error}
