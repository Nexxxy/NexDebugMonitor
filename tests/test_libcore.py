"""Lib-Kern der Firmware-Lib NexLogMonitor: Manifest der Referenz und ``dbgmon lib check``.

Vertrag: docs/spec/spec_lib.md, docs/spec/spec_cli.md (Lib-Kern prüfen).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from dbgmon import cli, libcore
from dbgmon.apiinfo import REPO_ROOT

REFERENCE = REPO_ROOT / "lib" / "NexLogMonitor"
CORE_FILES = ["Log/Log.h", "Log/LogTypes.h", "Log/LogOutInterface.h", "LogOutInterface.cpp", "Log.cpp"]
REGENERATE = (
    "regenerate with `uv run python -m dbgmon.libcore --update` "
    "(or: cd lib/NexLogMonitor && sha256sum -b " + " ".join(CORE_FILES) + " > CORE.sha256)"
)


def _run(capsys, *argv: str) -> tuple[int, str, str]:
    rc = cli.main(list(argv))
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    """Byte-genaue Kopie der Referenz (wie ein Firmware-Projekt sie führt)."""
    target = tmp_path / "libs" / "NexLogMonitor"
    shutil.copytree(REFERENCE, target)
    return target


# ---------------------------------------------------------------- Manifest der Referenz


def test_reference_manifest_matches_files() -> None:
    """``CORE.sha256`` passt zu den Referenz-Dateien — eine Kern-Änderung braucht neue Prüfsummen."""
    entries = libcore.read_manifest(REFERENCE)
    assert [e.file for e in entries] == CORE_FILES, f"core file list changed; {REGENERATE}"
    for e in entries:
        path = REFERENCE / e.file
        assert path.is_file(), f"core file {e.file} listed in CORE.sha256 is missing; {REGENERATE}"
        actual = libcore.file_sha256(path)
        assert actual == e.sha256, (
            f"CORE.sha256 is out of date for {e.file} (listed {e.sha256}, actual {actual}); {REGENERATE}"
        )


def test_reference_manifest_format() -> None:
    """sha256sum-Binärmodus mit LF, so wie ``--update`` es schreibt."""
    raw = (REFERENCE / libcore.MANIFEST_NAME).read_bytes()
    assert raw.decode("utf-8") == libcore.format_manifest(REFERENCE, CORE_FILES), REGENERATE


def test_reference_files_have_no_crlf() -> None:
    """Die Referenz ist LF (``.gitattributes``: ``-text``); CRLF würde die Prüfsummen ändern."""
    files = [p for p in REFERENCE.rglob("*") if p.is_file()]
    assert len(files) >= len(CORE_FILES) + 1
    bad = [p.relative_to(REFERENCE).as_posix() for p in files if b"\r\n" in p.read_bytes()]
    assert bad == [], f"CRLF line endings in the lib reference: {bad}"


def test_update_manifest(copy: Path) -> None:
    (copy / "Log.cpp").write_bytes((copy / "Log.cpp").read_bytes() + b"// x\n")
    before = libcore.read_manifest(copy)
    assert libcore.check(copy, reference=copy).files[-1] == ("Log.cpp", "differs")
    assert libcore.main(["--update", "--lib", str(copy)]) == 0
    after = libcore.read_manifest(copy)
    assert [e.file for e in after] == [e.file for e in before]
    assert after[-1].sha256 != before[-1].sha256 and after[:-1] == before[:-1]
    assert libcore.check(copy, reference=copy).identical
    # neue Liste der Kern-Dateien
    assert libcore.main(["--update", "--lib", str(copy), "Log.cpp", "Log/Log.h"]) == 0
    assert [e.file for e in libcore.read_manifest(copy)] == ["Log.cpp", "Log/Log.h"]
    assert libcore.main(["--update", "--lib", str(copy), "nope.cpp"]) == 1


# ---------------------------------------------------------------- Manifest parsen


def test_parse_manifest() -> None:
    h = "a" * 64
    text = f"{h} *Log/Log.h\n\n{h.upper()}  Log.cpp\r\n"
    assert libcore.parse_manifest(text) == [
        libcore.CoreEntry("Log/Log.h", h),
        libcore.CoreEntry("Log.cpp", h),
    ]


@pytest.mark.parametrize(
    "text",
    ["", "\n", "abc *Log.cpp\n", f"{'a' * 64} */abs.cpp\n", f"{'a' * 64} *../x.cpp\n", f"{'a' * 64} *C:x\n"],
)
def test_parse_manifest_rejects(text: str) -> None:
    with pytest.raises(libcore.LibCheckError):
        libcore.parse_manifest(text)


# ---------------------------------------------------------------- check()


def test_check_identical(copy: Path) -> None:
    result = libcore.check(copy)
    assert result.identical
    assert result.files == [(f, "ok") for f in CORE_FILES]
    assert result.path == copy.resolve() and result.reference == REFERENCE.resolve()


def test_check_ignores_non_core_files(copy: Path) -> None:
    """Adapter, ReadMe und eigene Dateien dürfen abweichen oder fehlen."""
    (copy / "LogOut_ESP32.cpp").write_bytes(b"// eigener Adapter\n")
    (copy / "ReadMe.md").unlink()
    (copy / "Extra.cpp").write_bytes(b"int x;\n")
    assert libcore.check(copy).identical


def test_check_differs_and_missing(copy: Path) -> None:
    (copy / "Log.cpp").write_bytes((copy / "Log.cpp").read_bytes().replace(b"\n", b"\r\n"))
    (copy / "Log" / "LogTypes.h").unlink()
    result = libcore.check(copy)
    assert not result.identical
    assert dict(result.files) == {
        "Log/Log.h": "ok",
        "Log/LogTypes.h": "missing",
        "Log/LogOutInterface.h": "ok",
        "LogOutInterface.cpp": "ok",
        "Log.cpp": "differs",
    }


def test_check_errors(tmp_path: Path, copy: Path) -> None:
    with pytest.raises(libcore.LibCheckError, match="does not exist"):
        libcore.check(tmp_path / "nope")
    with pytest.raises(libcore.LibCheckError, match="not a directory"):
        libcore.check(copy / "Log.cpp")
    with pytest.raises(libcore.LibCheckError, match="manifest not found"):
        libcore.check(copy, reference=tmp_path)


# ---------------------------------------------------------------- dbgmon lib check


def test_cli_identical(capsys, copy: Path, monkeypatch) -> None:
    monkeypatch.setenv("DBGMON_URL", "http://127.0.0.1:1")  # kein Daemon nötig
    rc, out, err = _run(capsys, "lib", "check", str(copy))
    assert rc == 0 and err == ""
    lines = out.splitlines()
    assert lines[:-1] == [f"OK       {f}" for f in CORE_FILES]
    assert lines[-1] == "Core identical with the reference (5 files)."


def test_cli_differs(capsys, copy: Path) -> None:
    (copy / "Log" / "Log.h").write_bytes(b"// geaendert\n" + (copy / "Log" / "Log.h").read_bytes())
    rc, out, err = _run(capsys, "lib", "check", str(copy))
    assert rc == 1 and err == ""
    lines = out.splitlines()
    assert lines[0] == "DIFFERS  Log/Log.h"
    assert lines[1:5] == [f"OK       {f}" for f in CORE_FILES[1:]]
    assert lines[5] == "Core differs from the reference: 1 differ, 0 missing (5 files)."
    assert lines[6] == f"Copy the core files byte-exact from the reference: {REFERENCE.resolve()}"


def test_cli_missing(capsys, copy: Path) -> None:
    (copy / "LogOutInterface.cpp").unlink()
    rc, out, _ = _run(capsys, "lib", "check", str(copy))
    assert rc == 1
    assert "MISSING  LogOutInterface.cpp" in out.splitlines()
    assert "0 differ, 1 missing" in out


def test_cli_non_core_change_is_ok(capsys, copy: Path) -> None:
    (copy / "LogOut_ESP32.cpp").write_bytes(b"// projektspezifisch\n")
    (copy / "Log" / "LogOut_ESP32.h").unlink()
    rc, _, _ = _run(capsys, "lib", "check", str(copy))
    assert rc == 0


def test_cli_json(capsys, copy: Path) -> None:
    (copy / "Log.cpp").unlink()
    rc, out, _ = _run(capsys, "lib", "check", str(copy), "--json")
    assert rc == 1
    (line,) = out.splitlines()
    assert json.loads(line) == {
        "reference": str(REFERENCE.resolve()),
        "path": str(copy.resolve()),
        "files": [{"file": f, "status": "missing" if f == "Log.cpp" else "ok"} for f in CORE_FILES],
        "identical": False,
    }
    # --json vor dem Befehl, identische Kopie
    (copy / "Log.cpp").write_bytes((REFERENCE / "Log.cpp").read_bytes())
    rc, out, _ = _run(capsys, "--json", "lib", "check", str(copy))
    assert rc == 0 and json.loads(out)["identical"] is True


def test_cli_relative_path(capsys, copy: Path, monkeypatch) -> None:
    monkeypatch.chdir(copy.parent)
    rc, out, _ = _run(capsys, "lib", "check", "NexLogMonitor", "--json")
    assert rc == 0 and json.loads(out)["path"] == str(copy.resolve())


def test_cli_path_errors_exit_4(capsys, tmp_path: Path, copy: Path) -> None:
    rc, out, err = _run(capsys, "lib", "check", str(tmp_path / "nope"))
    assert rc == 4 and out == "" and "does not exist" in err
    rc, out, err = _run(capsys, "lib", "check", str(copy / "Log.cpp"), "--json")
    assert rc == 4 and out == "" and "not a directory" in err


def test_cli_reference_missing_exit_4(capsys, copy: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(libcore, "REFERENCE_DIR", tmp_path / "no-reference")
    rc, out, err = _run(capsys, "lib", "check", str(copy))
    assert rc == 4 and out == "" and "manifest not found" in err


def test_cli_lib_without_action_exits_4(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["lib"])
    assert exc.value.code == 4
    with pytest.raises(SystemExit) as exc:
        cli.main(["lib", "check"])
    assert exc.value.code == 4
    capsys.readouterr()
