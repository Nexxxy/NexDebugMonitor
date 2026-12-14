"""Loopback-Test der Firmware-Lib: echter Lib-Kern → Parser bzw. ganze debugMonitor-Kette.

Der Lib-Kern (``lib/NexLogMonitor``: ``Log.cpp``, ``LogOutInterface.cpp``) und der
ESP32-Adapter (``LogOut_ESP32.cpp``) werden **unverändert** mit g++ als Host-Programm
gebaut; die Arduino-/ESP-IDF-API liefern Ersatz-Header unter ``tests/lib_host/stubs``.
Das Testprogramm ``tests/lib_host/main.cpp`` schreibt eine feste Folge von Log-Zeilen als
Roh-Bytes auf stdout. Diese Bytes gehen

- direkt in den ``LineParser`` (schnell, lokalisiert Fehler im Zeilenformat) und
- über einen echten ``loop://``-Port in einen ``ProjectManager``; geprüft wird über die
  REST-API (Level, ``device_ms``, Text, Sitzung mit Boot-Grund).

Ein zweiter Build mit ``-DNEXLOG_PROJECT_ID="<uuid>"`` prüft das Feld ``project=`` im
Boot-Marker.

Compiler-Suche: ``DBGMON_CXX`` (Pfad oder Programmname), ``g++`` im ``PATH``,
``C:\\msys64\\ucrt64\\bin\\g++.exe``, ``G:\\programmierung\\msys2\\ucrt64\\bin\\g++.exe``. Ohne
Compiler werden die Tests übersprungen. Das Compiler-Verzeichnis kommt beim Bauen und
Ausführen vorn in ``PATH`` (DLLs von cc1plus bzw. libstdc++). Gebaut wird einmal pro
Testlauf in ein temporäres Verzeichnis, nichts landet im Repository.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import FakeMacReader, assign, wait_until
from dbgmon.apiinfo import REPO_ROOT
from dbgmon.link import open_serial
from dbgmon.parser import LineParser
from dbgmon.projects import ProjectManager
from dbgmon.server import create_app
from dbgmon.store import Store

LIB = REPO_ROOT / "lib" / "NexLogMonitor"
HOST = Path(__file__).resolve().parent / "lib_host"
LIB_SOURCES = ["Log.cpp", "LogOutInterface.cpp", "LogOut_ESP32.cpp"]
CXX_ENV = "DBGMON_CXX"
CXX_CANDIDATES = [
    Path(r"C:\msys64\ucrt64\bin\g++.exe"),
    Path(r"G:\programmierung\msys2\ucrt64\bin\g++.exe"),
]
CXX_FLAGS = ["-std=gnu++17", "-Wall", "-Wextra", "-D__ESP32__", "-D__LOG_LEVEL_DEBUG"]

ESP_RST_PANIC = 4  # esp_reset_reason_t (Reihenfolge wie in stubs/esp_system.h)
PROJECT_ID = "9724747f-bb3f-462e-9ddf-e3cb56604ef1"  # Wert für -DNEXLOG_PROJECT_ID


def _macro_line() -> int:
    """Zeilennummer des ``LOG_ERROR``-Aufrufs in main.cpp (``__LINE__`` im Makro-Text)."""
    lines = (HOST / "main.cpp").read_text(encoding="utf-8").splitlines()
    return next(no for no, text in enumerate(lines, 1) if 'LOG_ERROR("macro failed")' in text)


# (level, device_ms, text) der Gerätezeilen in der Reihenfolge von main.cpp
EXPECTED: list[tuple[str, int | None, str]] = [
    ("info", 5, "#NEXLOG BOOT reason=ESP_RST_POWERON"),
    ("debug", 100, "debug line"),
    ("info", 200, "info line"),
    ("warn", 300, "warn line"),
    ("error", 400, "error line"),
    ("info", 500, "Initializing ... done"),  # Fragmente: Zeitstempel des ersten
    ("info", 600, "connecting"),  # von warn unterbrochen ...
    ("warn", 610, "interrupt"),
    ("info", 620, "resumed"),  # ... setzt mit neuem Zeitstempel fort, nicht zusammengesetzt
    ("error", 700, f"macro failed in func: runSequence in main.cpp:{_macro_line()}"),
    ("debug", 800, "numbers 42 -7 123456 4000000000 -9000000000 18000000000000000000 3.14 -2.50 7 255 1"),
    ("warn", 900, ""),  # leere Log-Zeile
    ("info", 1000, "after nullptr"),
    ("raw", None, "plain Serial.println"),
    ("info", 1200, "String object"),
    ("error", 4294967295, "max millis"),
]

COLORS = {"debug": "\x1b[0;37m", "info": "\x1b[0;32m", "warn": "\x1b[0;34m", "error": "\x1b[0;31m"}


# ---------------------------------------------------------------- Bauen und Ausführen


def find_compiler() -> Path | None:
    """g++ nach der Suchreihenfolge; ``DBGMON_CXX`` muss, wenn gesetzt, gültig sein."""
    given = os.environ.get(CXX_ENV)
    if given:
        found = shutil.which(given)
        if found is None:
            pytest.fail(f"{CXX_ENV}={given!r}: compiler not found")
        return Path(found)
    found = shutil.which("g++")
    if found is not None:
        return Path(found)
    return next((p for p in CXX_CANDIDATES if p.is_file()), None)


def _env(cxx: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = str(cxx.parent) + os.pathsep + env.get("PATH", "")
    return env


def build_command(cxx: Path, exe: Path, *extra_flags: str) -> list[str]:
    """Kommando für den Host-Build; läuft in ``tests/lib_host`` (``__FILE__`` = ``main.cpp``)."""
    sources = [str(LIB / name) for name in LIB_SOURCES]
    return [
        str(cxx), *CXX_FLAGS, *extra_flags, "-I", str(LIB), "-I", str(HOST / "stubs"),
        "main.cpp", *sources, "-o", str(exe),
    ]


class HostProgram:
    def __init__(self, cxx: Path, exe: Path):
        self.cxx = cxx
        self.exe = exe

    def run(self, *args: str) -> bytes:
        proc = subprocess.run(
            [str(self.exe), *args], capture_output=True, env=_env(self.cxx), timeout=30, check=False
        )
        assert proc.returncode == 0, f"host program failed ({proc.returncode}): {proc.stderr!r}"
        return proc.stdout  # Roh-Bytes, keine Zeilenende-Umwandlung


def build_host_program(tmp_path_factory, *extra_flags: str) -> HostProgram:
    cxx = find_compiler()
    if cxx is None:
        pytest.skip(
            f"no C++ compiler for the lib loopback test: set {CXX_ENV}, put g++ in PATH or install "
            f"MSYS2 ucrt64 g++ ({', '.join(str(p) for p in CXX_CANDIDATES)})"
        )
    exe = tmp_path_factory.mktemp("lib_host") / ("nexlog_host.exe" if os.name == "nt" else "nexlog_host")
    proc = subprocess.run(
        build_command(cxx, exe, *extra_flags), cwd=HOST, capture_output=True, text=True, env=_env(cxx),
        timeout=300, check=False,
    )
    assert proc.returncode == 0, f"host build of the lib failed with {cxx}:\n{proc.stdout}\n{proc.stderr}"
    return HostProgram(cxx, exe)


@pytest.fixture(scope="session")
def host_program(tmp_path_factory) -> HostProgram:
    return build_host_program(tmp_path_factory)


@pytest.fixture(scope="session")
def host_program_project(tmp_path_factory) -> HostProgram:
    """Wie ``host_program``, gebaut mit ``NEXLOG_PROJECT_ID`` (String-Literal, Großbuchstaben)."""
    return build_host_program(tmp_path_factory, f'-DNEXLOG_PROJECT_ID="{PROJECT_ID.upper()}"')


@pytest.fixture(scope="session")
def lib_output(host_program: HostProgram) -> bytes:
    return host_program.run()


# ---------------------------------------------------------------- Roh-Bytes


def test_raw_bytes(lib_output: bytes) -> None:
    """Zeilen enden mit ``\\r\\n`` (Arduino ``println``), Lib-Zeilen mit Farbe + ``<millis> ] ``.

    Vorweg steht der Umbruch vor dem Boot-Marker (eine leere Zeile, die der Parser verwirft).
    """
    assert lib_output.endswith(b"\r\n") and b"\r\r\n" not in lib_output
    assert lib_output.count(b"\n") == lib_output.count(b"\r\n") == len(EXPECTED) + 1
    first, *lines = lib_output.decode("ascii").split("\r\n")[:-1]
    assert first == ""
    for line, (level, ms, text) in zip(lines, EXPECTED, strict=True):
        if level == "raw":
            assert line == text
        else:
            assert line == f"{COLORS[level]}{ms} ] {text}"
    assert b"lost before" not in lib_output  # ohne Ausgabegerät keine Ausgabe
    assert lib_output.count(b"#NEXLOG BOOT") == 1  # nur der erste setGlobalOutputDev-Aufruf


def test_boot_marker_reason(host_program: HostProgram) -> None:
    out = host_program.run(str(ESP_RST_PANIC))
    assert out.startswith(b"\r\n\x1b[0;32m5 ] #NEXLOG BOOT reason=ESP_RST_PANIC\r\n")


def test_line_break_before_boot_marker(lib_output: bytes) -> None:
    """Vor dem Marker genau ein ``\\r\\n`` (ohne Farbe/Zeitstempel), Umbruch + Marker nur einmal."""
    marker = b"\x1b[0;32m5 ] #NEXLOG BOOT reason="
    assert lib_output.count(marker) == 1
    assert lib_output.count(b"\r\n" + marker) == 1
    assert lib_output.startswith(b"\r\n" + marker)  # zweiter setGlobalOutputDev-Aufruf: nichts
    assert not lib_output.startswith(b"\r\n\r\n")
    assert b"project=" not in lib_output  # ohne NEXLOG_PROJECT_ID kein Feld project


def test_boot_marker_with_project_id(host_program_project: HostProgram, lib_output: bytes) -> None:
    """Mit ``-DNEXLOG_PROJECT_ID`` hängt der Kern `` project=<id>`` an; sonst bleibt alles gleich."""
    out = host_program_project.run(str(ESP_RST_PANIC))
    marker = f"\r\n\x1b[0;32m5 ] #NEXLOG BOOT reason=ESP_RST_PANIC project={PROJECT_ID.upper()}\r\n".encode()
    assert out.startswith(marker)
    assert out.count(b"#NEXLOG BOOT") == 1

    out = host_program_project.run()
    plain = b"\r\n\x1b[0;32m5 ] #NEXLOG BOOT reason=ESP_RST_POWERON\r\n"
    assert out.split(b"\r\n", 2)[2] == lib_output.removeprefix(plain)  # alle weiteren Zeilen gleich

    lines = LineParser().feed(out)
    assert [(x.level, x.device_ms, x.text) for x in lines[1:]] == EXPECTED[1:]
    marker_line = lines[0]
    assert marker_line.text == f"#NEXLOG BOOT reason=ESP_RST_POWERON project={PROJECT_ID.upper()}"
    assert marker_line.session_start == "boot_marker"
    assert marker_line.boot_reason == "ESP_RST_POWERON"
    assert marker_line.project_id == PROJECT_ID  # kleingeschrieben
    assert all(x.project_id is None for x in lines[1:])


# ---------------------------------------------------------------- Parser direkt


def test_parser(lib_output: bytes) -> None:
    parser = LineParser()
    parser.reset()  # wie nach dem Öffnen des Ports (Sitzung "connect")
    lines = parser.feed(lib_output)
    assert parser.flush() == []
    assert [(x.level, x.device_ms, x.text) for x in lines] == EXPECTED
    assert not any(x.partial for x in lines)
    marker = lines[0]
    assert marker.session_start == "boot_marker" and marker.boot_reason == "ESP_RST_POWERON"
    assert marker.project_id is None
    assert all(x.session_start is None and x.boot_reason is None for x in lines[1:])
    assert marker.raw == "\x1b[0;32m5 ] #NEXLOG BOOT reason=ESP_RST_POWERON"


def test_parser_byte_by_byte(lib_output: bytes) -> None:
    """Ankunft in beliebigen Stücken (wie am seriellen Port) ändert nichts."""
    parser = LineParser()
    lines = [x for i in range(len(lib_output)) for x in parser.feed(lib_output[i : i + 1])]
    assert [(x.level, x.device_ms, x.text) for x in lines] == EXPECTED


# ---------------------------------------------------------------- ganze Kette über loop://


def test_loopback_through_daemon(lib_output: bytes, tmp_path: Path) -> None:
    opened = []

    def factory(port: str, baud: int):
        ser = open_serial(port, baud)
        opened.append(ser)
        return ser

    store = Store(tmp_path / "loopback.db")
    manager = ProjectManager(
        store, serial_factory=factory, retry_interval=0.05, port_lister=lambda: [], mac_reader=FakeMacReader()
    )
    try:
        manager.create("lib", "loop://")
        with TestClient(create_app(manager)) as c:
            assign(manager, "loop://", "lib")  # sonst landen die Zeilen in Unknown

            def device_lines() -> list[dict]:
                return c.get("/api/lines?project=lib&source=device&last=1000").json()["lines"]

            assert opened[-1].write(lib_output) == len(lib_output)  # Board sendet über loop://
            wait_until(lambda: len(device_lines()) >= len(EXPECTED), timeout=10)
            lines = device_lines()

            assert [(x["level"], x["device_ms"], x["text"]) for x in lines] == EXPECTED
            assert not any(x["partial"] for x in lines)
            assert lines[0]["raw"] == "\x1b[0;32m5 ] #NEXLOG BOOT reason=ESP_RST_POWERON"
            assert lines[-1]["raw"] == "\x1b[0;31m4294967295 ] max millis"

            # Boot-Marker: neue Sitzung mit Grund; alle Gerätezeilen gehören zu ihr
            sess = c.get("/api/sessions/current?project=lib").json()
            assert sess["session"] == 2
            assert sess["reason"] == "boot_marker" and sess["boot_reason"] == "ESP_RST_POWERON"
            assert {x["session"] for x in lines} == {2}
            assert sess["counts"] == {"debug": 2, "info": 7, "warn": 3, "error": 3, "raw": 1}
            system = c.get("/api/lines?project=lib&source=system&last=1000").json()["lines"]
            assert "Session 2 started (boot_marker, reason=ESP_RST_POWERON)" in [x["text"] for x in system]

            # Level-Filter der API auf den Lib-Zeilen
            errors = c.get("/api/lines?project=lib&source=device&level=error").json()["lines"]
            assert [x["device_ms"] for x in errors] == [400, 700, 4294967295]
            macro = errors[1]["text"]
            assert re.fullmatch(r"macro failed in func: runSequence in main\.cpp:\d+", macro)
    finally:
        manager.stop()
        store.close()
