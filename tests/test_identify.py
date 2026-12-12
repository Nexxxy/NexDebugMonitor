"""Board-Identität per esptool: MAC-Format, Ausgabe-Parser, Kindprozess (ohne Hardware)."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest

from dbgmon import identify
from dbgmon.identify import IdentifyError, IdentifyResult, normalize_mac, parse_esptool_output, read_mac

# esptool v5 (Format laut esptool 5.7.0: __init__.py druckt die Chip-Infos samt MAC beim
# Verbinden, cmds.read_mac druckt die MAC noch einmal; Spaltenbreite 20 = f"{label:<20}")
V5_OUTPUT = """\
esptool v5.7.0
Serial port COM3:
Connecting....
Connected to ESP32 on COM3:
Chip type:          ESP32-D0WD-V3 (revision v3.1)
Features:           Wi-Fi, BT, Dual Core + LP Core, 240MHz, Vref calibration in eFuse, Coding Scheme None
Crystal frequency:  40MHz
MAC:                24:0a:c4:12:34:56

Stub flasher running.

MAC:                24:0a:c4:12:34:56

Hard resetting via RTS pin...
"""

# esptool v5 mit EUI64-Chip: "MAC" ist die 8-Byte-EUI64, die Basis-MAC steht unter "BASE MAC"
V5_EUI64_OUTPUT = """\
esptool v5.7.0
Serial port COM7:
Connecting...
Connected to ESP32-C6 on COM7:
Chip type:          ESP32-C6FH4 (QFN32) (revision v0.1)
Features:           Wi-Fi 6, BT 5 (LE), IEEE802.15.4, Single Core + LP Core, 160MHz
Crystal frequency:  40MHz
USB mode:           USB-Serial/JTAG
MAC:                60:55:f9:ff:fe:f7:2c:a2
BASE MAC:           60:55:f9:F7:2C:A2
MAC_EXT:            ff:fe

Stub flasher running.

MAC:                60:55:f9:ff:fe:f7:2c:a2
BASE MAC:           60:55:f9:f7:2c:a2
MAC_EXT:            ff:fe

Hard resetting via RTS pin...
"""

V4_OUTPUT = """\
esptool.py v4.8.1
Serial port COM3
Connecting....
Detecting chip type... ESP32
Chip is ESP32-D0WD-V3 (revision v3.1)
Features: WiFi, BT, Dual Core, 240MHz, VRef calibration in efuse, Coding Scheme None
Crystal is 40MHz
MAC: 24:0A:C4:12:34:56
Uploading stub...
Running stub...
Stub running...
MAC: 24:0a:c4:12:34:56
Hard resetting via RTS pin...
"""

V5_FAILED_TO_CONNECT = """\
esptool v5.7.0
Serial port COM3:
Connecting......................................

ERROR: A fatal error occurred: Failed to connect to Espressif device: No serial data received.
For troubleshooting steps visit: https://docs.espressif.com/projects/esptool/en/latest/troubleshooting.html
"""

V5_PORT_MISSING = """\
esptool v5.7.0
Serial port COM99:

ERROR: A fatal error occurred: Could not open COM99, the port is busy or doesn't exist.
(could not open port 'COM99': FileNotFoundError(2, 'The system cannot find the file specified.', None, 2))

Hint: Check if the port is correct and ESP connected
"""

V5_PORT_BUSY = """\
esptool v5.7.0
Serial port COM3:

ERROR: A fatal error occurred: Could not open COM3, the port is busy or doesn't exist.
(could not open port 'COM3': PermissionError(13, 'Zugriff verweigert', None, 5))

Hint: Check if the port is not used by another task
"""


# ---------------------------------------------------------------- normalize_mac


@pytest.mark.parametrize(
    "value",
    ["24:0a:c4:12:34:56", "24:0A:C4:12:34:56", "24-0a-c4-12-34-56", "240ac4123456", "240AC4123456",
     "  24:0a:c4:12:34:56 "],
)
def test_normalize_mac_valid(value: str) -> None:
    assert normalize_mac(value) == "24:0a:c4:12:34:56"


@pytest.mark.parametrize(
    "value",
    ["", "24:0a:c4:12:34", "24:0a:c4:12:34:56:78", "24:0a-c4:12:34:56", "240ac412345", "240ac41234567",
     "24:0a:c4:12:34:5g", "24.0a.c4.12.34.56", "240a:c412:3456", "24 0a c4 12 34 56"],
)
def test_normalize_mac_invalid(value: str) -> None:
    with pytest.raises(ValueError, match="invalid MAC address"):
        normalize_mac(value)


# ---------------------------------------------------------------- Parser


def test_parse_v5() -> None:
    assert parse_esptool_output(V5_OUTPUT) == IdentifyResult("24:0a:c4:12:34:56", "ESP32-D0WD-V3")


def test_parse_v5_prefers_base_mac_over_eui64() -> None:
    # nur die Revision fällt weg, die Bauform "(QFN32)" gehört zum Chip-Namen
    assert parse_esptool_output(V5_EUI64_OUTPUT) == IdentifyResult("60:55:f9:f7:2c:a2", "ESP32-C6FH4 (QFN32)")


def test_parse_v4() -> None:
    assert parse_esptool_output(V4_OUTPUT) == IdentifyResult("24:0a:c4:12:34:56", "ESP32-D0WD-V3")


def test_parse_crlf_and_ansi() -> None:
    text = (
        "\x1b[1mChip type:\x1b[0m          ESP32-S3 (revision v0.2)\r\n"
        "MAC:                F4:12:FA:00:11:22\r\n"
    )
    assert parse_esptool_output(text) == IdentifyResult("f4:12:fa:00:11:22", "ESP32-S3")


def test_parse_chip_missing() -> None:
    assert parse_esptool_output("MAC:                24:0a:c4:12:34:56\n") == IdentifyResult(
        "24:0a:c4:12:34:56", None
    )


def test_parse_secure_download_mode_suffix() -> None:
    text = "Chip type:          ESP32-S2 in Secure Download Mode\nMAC: 7c:df:a1:00:00:01\n"
    assert parse_esptool_output(text).chip == "ESP32-S2"


@pytest.mark.parametrize(
    "text",
    # zuletzt: nur EUI64, keine Basis-MAC
    ["", V5_FAILED_TO_CONNECT, "Chip type: ESP32\nMAC: 60:55:f9:ff:fe:f7:2c:a2\n"],
)
def test_parse_mac_missing(text: str) -> None:
    with pytest.raises(IdentifyError, match="no MAC"):
        parse_esptool_output(text)


# ---------------------------------------------------------------- read_mac (Kindprozess)


class FakeRun:
    """Ersatz für ``subprocess.run``: merkt sich den Aufruf, liefert Ergebnis oder Ausnahme."""

    def __init__(self, returncode: int = 0, stdout: str = "", exc: BaseException | None = None):
        self.returncode = returncode
        self.stdout = stdout
        self.exc = exc
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((args, kwargs))
        if self.exc is not None:
            raise self.exc
        return subprocess.CompletedProcess(args, self.returncode, stdout=self.stdout, stderr=None)


@pytest.fixture
def esptool_v5(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(identify.metadata, "version", lambda name: "5.7.0")


def _install(monkeypatch: pytest.MonkeyPatch, fake: FakeRun) -> FakeRun:
    monkeypatch.setattr(identify.subprocess, "run", fake)
    return fake


@pytest.mark.usefixtures("esptool_v5")
def test_read_mac_success(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, FakeRun(stdout=V5_OUTPUT))
    assert read_mac("COM3", 12.5) == IdentifyResult("24:0a:c4:12:34:56", "ESP32-D0WD-V3")
    args, kwargs = fake.calls[0]
    assert args == [sys.executable, "-m", "esptool", "--port", "COM3", "read-mac"]
    assert not any(a.startswith(("--after", "--before")) for a in args)  # Standard: Reset danach
    assert kwargs["timeout"] == 12.5
    assert kwargs.get("shell", False) is False
    assert kwargs["stderr"] == subprocess.STDOUT
    assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_read_mac_uses_v4_command_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(identify.metadata, "version", lambda name: "4.8.1")
    fake = _install(monkeypatch, FakeRun(stdout=V4_OUTPUT))
    assert read_mac("COM3").mac == "24:0a:c4:12:34:56"
    args, kwargs = fake.calls[0]
    assert args[-1] == "read_mac"
    assert kwargs["timeout"] == identify.DEFAULT_TIMEOUT_S == 20.0


def test_read_mac_installed_esptool_uses_read_mac_dash(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, FakeRun(stdout=V5_OUTPUT))  # echte installierte Version (>= 5)
    read_mac("COM3")
    assert fake.calls[0][0][-1] == "read-mac"


@pytest.mark.usefixtures("esptool_v5")
@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (V5_FAILED_TO_CONNECT, "No ESP32 answered on COM3"),
        (V5_PORT_MISSING, "Port COM3 does not exist"),
        (V5_PORT_BUSY, "Port COM3 is busy"),
        ("/usr/bin/python: No module named esptool\n", "esptool is not installed"),
        ("ERROR: A fatal error occurred: Something odd.\n", r"exit code 2\): Something odd\."),
        ("", r"exit code 2\)$"),
    ],
)
def test_read_mac_exit_code_not_zero(monkeypatch: pytest.MonkeyPatch, output: str, expected: str) -> None:
    _install(monkeypatch, FakeRun(returncode=2, stdout=output))
    with pytest.raises(IdentifyError, match=expected):
        read_mac("COM3")


@pytest.mark.usefixtures("esptool_v5")
def test_read_mac_exit_zero_without_mac(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, FakeRun(stdout="esptool v5.7.0\nHard resetting via RTS pin...\n"))
    with pytest.raises(IdentifyError, match="no MAC"):
        read_mac("COM3")


@pytest.mark.usefixtures("esptool_v5")
def test_read_mac_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, FakeRun(exc=subprocess.TimeoutExpired(cmd="esptool", timeout=3)))
    with pytest.raises(IdentifyError, match="did not finish within 3 s on COM3"):
        read_mac("COM3", 3)


@pytest.mark.usefixtures("esptool_v5")
def test_read_mac_interpreter_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, FakeRun(exc=FileNotFoundError(2, "not found")))
    with pytest.raises(IdentifyError, match="interpreter for esptool not found"):
        read_mac("COM3")


def test_read_mac_esptool_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> str:
        raise identify.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(identify.metadata, "version", missing)
    fake = _install(monkeypatch, FakeRun(stdout=V5_OUTPUT))
    with pytest.raises(IdentifyError, match="esptool is not installed"):
        read_mac("COM3")
    assert fake.calls == []  # gar nicht erst gestartet


def test_default_reader_is_read_mac() -> None:
    reader: identify.MacReader = identify.DEFAULT_READER
    assert reader is read_mac
