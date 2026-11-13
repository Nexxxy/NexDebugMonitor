from __future__ import annotations

import pytest

from dbgmon.parser import LineParser, levels_at_least, parse_line


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def parser(clock: FakeClock) -> LineParser:
    p = LineParser(clock=clock)
    p.reset()
    return p


# ---------------------------------------------------------------- Zeilen bilden / Level


def test_lib_line_warn(parser: LineParser) -> None:
    (line,) = parser.feed(b"\x1b[0;34m53120 ] MQTT reconnect failed\r\n")
    assert line.level == "warn"
    assert line.device_ms == 53120
    assert line.text == "MQTT reconnect failed"
    assert line.raw == "\x1b[0;34m53120 ] MQTT reconnect failed"
    assert line.partial is False
    assert line.session_start is None


@pytest.mark.parametrize(
    ("code", "level"), [("37", "debug"), ("32", "info"), ("34", "warn"), ("31", "error")]
)
def test_lib_colors(parser: LineParser, code: str, level: str) -> None:
    (line,) = parser.feed(f"\x1b[0;{code}m12 ] x\n".encode())
    assert line.level == level
    assert line.device_ms == 12


def test_line_without_color_is_raw(parser: LineParser) -> None:
    (line,) = parser.feed(b"Hello from Serial.print\r\n")
    assert line.level == "raw"
    assert line.device_ms is None
    assert line.text == "Hello from Serial.print"


def test_timestamp_without_color_is_raw() -> None:
    assert parse_line("123 ] plain") == ("raw", "123 ] plain", None)


def test_other_color_is_raw_and_stripped() -> None:
    level, text, ms = parse_line("\x1b[0;33m500 ] gelb")
    assert (level, ms) == ("raw", None)
    assert text == "500 ] gelb"


def test_last_color_before_timestamp_wins() -> None:
    assert parse_line("\x1b[0;31m\x1b[0;32m100 ] ok")[:2] == ("info", "ok")
    # andere Farbe als letzte Sequenz -> kein Level
    assert parse_line("\x1b[0;31m\x1b[0;35m100 ] ok")[0] == "raw"


def test_ansi_inside_text_is_removed(parser: LineParser) -> None:
    (line,) = parser.feed(b"\x1b[0;32m7 ] a\x1b[0;31mb\x1b[0m\n")
    assert line.text == "ab"
    assert line.raw == "\x1b[0;32m7 ] a\x1b[0;31mb\x1b[0m"


def test_invalid_utf8_is_replaced(parser: LineParser) -> None:
    (line,) = parser.feed(b"abc\xff\xfedef\n")
    assert line.text == "abc��def"


def test_utf8_split_across_chunks(parser: LineParser) -> None:
    data = "\x1b[0;32m5 ] Grüße\r\n".encode()
    cut = data.index("ü".encode()) + 1  # mitten im Mehrbyte-Zeichen
    assert parser.feed(data[:cut]) == []
    (line,) = parser.feed(data[cut:])
    assert line.text == "Grüße"


def test_line_split_into_single_bytes(parser: LineParser) -> None:
    out = []
    for b in b"\x1b[0;31m99 ] boom\r\n":
        out += parser.feed(bytes([b]))
    assert len(out) == 1
    assert (out[0].level, out[0].text, out[0].device_ms) == ("error", "boom", 99)


def test_several_lines_in_one_chunk(parser: LineParser) -> None:
    lines = parser.feed(b"one\r\ntwo\nthree")
    assert [x.text for x in lines] == ["one", "two"]
    assert parser.pending


def test_only_trailing_cr_is_removed(parser: LineParser) -> None:
    (line,) = parser.feed(b"a\rb\r\n")
    assert line.raw == "a\rb"


def test_empty_line(parser: LineParser) -> None:
    (line,) = parser.feed(b"\r\n")
    assert line.text == "" and line.level == "raw"


# ---------------------------------------------------------------- Teilzeilen


def test_partial_line_after_200ms(parser: LineParser, clock: FakeClock) -> None:
    assert parser.feed(b"prompt> ") == []
    clock.t += 0.1
    assert parser.tick() == []
    clock.t += 0.15
    (line,) = parser.tick()
    assert line.text == "prompt> "
    assert line.partial is True
    assert not parser.pending
    assert parser.tick() == []


def test_partial_timer_restarts_on_new_bytes(parser: LineParser, clock: FakeClock) -> None:
    parser.feed(b"abc")
    clock.t += 0.15
    parser.feed(b"def")
    clock.t += 0.15
    assert parser.tick() == []  # seit dem letzten Byte erst 150 ms
    clock.t += 0.1
    (line,) = parser.tick()
    assert line.text == "abcdef"


def test_partial_lib_line_keeps_level(parser: LineParser, clock: FakeClock) -> None:
    parser.feed(b"\x1b[0;37m42 ] waiting")
    clock.t += 0.3
    (line,) = parser.tick()
    assert (line.level, line.device_ms, line.text, line.partial) == ("debug", 42, "waiting", True)


def test_flush_closes_pending_line(parser: LineParser) -> None:
    parser.feed(b"rest\r")
    (line,) = parser.flush()
    assert line.text == "rest" and line.partial
    assert parser.flush() == []


# ---------------------------------------------------------------- Boot-Erkennung


def test_rom_reset_starts_session(parser: LineParser) -> None:
    (line,) = parser.feed(b"rst:0x1 (POWERON_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)\r\n")
    assert line.session_start == "rom_reset"
    assert line.level == "raw"


def test_ets_line_is_no_reset(parser: LineParser) -> None:
    (line,) = parser.feed(b"ets Jun  8 2016 00:22:57\r\n")
    assert line.session_start is None


def test_millis_jump(parser: LineParser) -> None:
    lines = parser.feed(b"\x1b[0;32m50000 ] a\n\x1b[0;32m49500 ] b\n\x1b[0;32m48500 ] c\n\x1b[0;32m100 ] d\n")
    # 49500 (-500) und 48500 (-1000, nicht mehr als 1000) sind kein Sprung
    assert [x.session_start for x in lines] == [None, None, None, "millis_jump"]


def test_no_millis_jump_after_rom_reset(parser: LineParser) -> None:
    lines = parser.feed(b"\x1b[0;32m90000 ] alt\nrst:0xc (SW_CPU_RESET)\n\x1b[0;32m20 ] neu\n")
    assert [x.session_start for x in lines] == [None, "rom_reset", None]


def test_no_millis_jump_after_reconnect(parser: LineParser) -> None:
    parser.feed(b"\x1b[0;32m90000 ] alt\n")
    parser.reset()
    (line,) = parser.feed(b"\x1b[0;32m20 ] neu\n")
    assert line.session_start is None


def test_boot_marker_starts_session_with_reason(parser: LineParser) -> None:
    lines = parser.feed(b"\x1b[0;32m5000 ] vorher\n\x1b[0;32m30 ] #NEXLOG BOOT reason=ESP_RST_PANIC\r\n")
    marker = lines[1]
    assert marker.session_start == "boot_marker"  # nicht millis_jump
    assert marker.boot_reason == "ESP_RST_PANIC"
    assert marker.level == "info"


def test_boot_marker_after_rom_reset_joins_that_session(parser: LineParser) -> None:
    lines = parser.feed(
        b"rst:0x1 (POWERON_RESET)\r\nload:0x3fff0030\r\n\x1b[0;32m25 ] #NEXLOG BOOT reason=1\r\n"
    )
    assert [x.session_start for x in lines] == ["rom_reset", None, None]
    assert lines[2].boot_reason == "1"


def test_boot_marker_after_lib_line_is_new_session(parser: LineParser) -> None:
    lines = parser.feed(
        b"rst:0x1 (POWERON_RESET)\r\n\x1b[0;32m10 ] hallo\n\x1b[0;32m25 ] #NEXLOG BOOT reason=3\n"
    )
    assert [x.session_start for x in lines] == ["rom_reset", None, "boot_marker"]


def test_boot_marker_needs_info_level(parser: LineParser) -> None:
    (line,) = parser.feed(b"\x1b[0;31m25 ] #NEXLOG BOOT reason=3\n")
    assert line.session_start is None and line.boot_reason is None


def test_levels_at_least() -> None:
    assert levels_at_least("warn") == ("warn", "error")
    assert levels_at_least("debug") == ("debug", "info", "warn", "error")
    assert levels_at_least("raw") == ("raw",)
    with pytest.raises(ValueError):
        levels_at_least("fatal")
