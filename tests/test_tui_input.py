"""Unit tests for miniread.tui.input."""

from __future__ import annotations

import curses

import pytest

from miniread.tui.input import (
    Key,
    KeyReader,
    decode_key,
    key_name,
    normalize_key_name,
    read_key,
)


def test_decode_special_curses_keys() -> None:
    expected = {
        curses.KEY_UP: "UP",
        curses.KEY_DOWN: "DOWN",
        curses.KEY_LEFT: "LEFT",
        curses.KEY_RIGHT: "RIGHT",
        curses.KEY_PPAGE: "PGUP",
        curses.KEY_NPAGE: "PGDN",
        curses.KEY_HOME: "HOME",
        curses.KEY_END: "END",
        curses.KEY_BACKSPACE: "BACKSPACE",
        curses.KEY_DC: "DELETE",
        curses.KEY_IC: "INSERT",
        curses.KEY_ENTER: "ENTER",
        curses.KEY_BTAB: "BTAB",
        curses.KEY_RESIZE: "RESIZE",
    }
    for code, name in expected.items():
        key = decode_key(code)
        assert key.name == name
        assert key.char is None
        assert key.raw == code
        assert key == name
        assert str(key) == name


def test_decode_function_keys() -> None:
    for number in range(1, 13):
        code = getattr(curses, f"KEY_F{number}")
        key = decode_key(code)
        assert key.name == f"F{number}"
        assert key.text == ""
        assert key.is_printable is False


def test_decode_printable_ascii_and_utf8() -> None:
    for char in ("j", "J", ":", "?", "/", "1", "*"):
        key = decode_key(char)
        assert key.name == char
        assert key.char == char
        assert key.text == char
        assert key.is_printable is True
    for char in ("é", "中", "😀"):
        key = decode_key(char)
        assert key.name == char
        assert key.char == char


def test_decode_space_has_space_name_and_char() -> None:
    key = decode_key(" ")
    assert key.name == "SPACE"
    assert key.char == " "
    assert key.text == " "
    assert key.is_printable is True


def test_decode_control_keys() -> None:
    assert key_name("\x01") == "C-a"
    assert key_name("\x02") == "C-b"
    assert key_name("\x06") == "C-f"
    assert key_name("\x1a") == "C-z"
    assert key_name("\x00") == "C-@"
    assert key_name("\x1c") == "C-\\"
    assert key_name("\x1d") == "C-]"
    assert key_name("\x1e") == "C-^"
    assert key_name("\x1f") == "C-_"


def test_decode_named_control_characters() -> None:
    assert key_name("\x1b") == "ESC"
    assert key_name("\n") == "ENTER"
    assert key_name("\r") == "ENTER"
    assert key_name("\t") == "TAB"
    assert key_name("\x08") == "BACKSPACE"
    assert key_name("\x7f") == "BACKSPACE"


def test_decode_unknown_non_printable_and_unknown_special() -> None:
    assert key_name("\x85") == "U+0085"
    key = decode_key(9999)
    assert key.name == "KEY_9999"
    assert key.raw == 9999


def test_decode_getch_integer_ascii_and_controls() -> None:
    assert decode_key(ord("j")).name == "j"
    assert decode_key(ord("j")).char == "j"
    assert decode_key(2).name == "C-b"
    assert decode_key(ord(" ")).name == "SPACE"
    assert decode_key(0x7F).name == "BACKSPACE"


def test_decode_key_is_idempotent_and_validates_args() -> None:
    key = Key("j", "j")
    assert decode_key(key) is key
    assert decode_key(b"j") == key
    with pytest.raises(ValueError):
        decode_key("")
    with pytest.raises(ValueError):
        decode_key("jj")
    with pytest.raises(TypeError):
        decode_key(1.5)  # type: ignore[arg-type]


def test_key_equality_and_hashing() -> None:
    first = Key("j", "j", raw="j")
    second = Key("j", "j", raw=106)
    assert first == second
    assert first == "j"
    assert first != "k"
    assert first != 1
    assert repr(first) == "Key('j')"
    assert hash(first) == hash(second)


def test_normalize_key_name_aliases() -> None:
    assert normalize_key_name("j") == "j"
    assert normalize_key_name("J") == "J"
    assert normalize_key_name("RET") == "ENTER"
    assert normalize_key_name("ret") == "ENTER"
    assert normalize_key_name("return") == "ENTER"
    assert normalize_key_name("ENTER") == "ENTER"
    assert normalize_key_name("PgUp") == "PGUP"
    assert normalize_key_name("page_down") == "PGDN"
    assert normalize_key_name("Esc") == "ESC"
    assert normalize_key_name("space") == "SPACE"
    assert normalize_key_name(" ") == "SPACE"
    assert normalize_key_name("Backspace") == "BACKSPACE"
    assert normalize_key_name("Del") == "DELETE"
    assert normalize_key_name("Ins") == "INSERT"
    assert normalize_key_name("f12") == "F12"
    assert normalize_key_name("C-b") == "C-b"
    assert normalize_key_name("c-B") == "C-b"
    assert normalize_key_name("Ctrl-b") == "C-b"
    assert normalize_key_name("Control-Z") == "C-z"
    assert normalize_key_name("^b") == "C-b"
    assert normalize_key_name("C-space") == "C-SPACE"


def test_normalize_key_name_rejects_unknown() -> None:
    with pytest.raises(ValueError):
        normalize_key_name("NOPE")
    with pytest.raises(ValueError):
        normalize_key_name("C-")
    with pytest.raises(ValueError):
        normalize_key_name("C-12")
    with pytest.raises(ValueError):
        normalize_key_name("")
    with pytest.raises(TypeError):
        normalize_key_name(3)  # type: ignore[arg-type]


class WideInputWindow:
    def __init__(self, values: list[object]) -> None:
        self.values = list(values)
        self.wch_calls = 0
        self.ch_calls = 0

    def get_wch(self) -> object:
        self.wch_calls += 1
        return self.values.pop(0)

    def getch(self) -> int:
        self.ch_calls += 1
        return self.values.pop(0)  # type: ignore[return-value]


class NarrowInputWindow:
    def __init__(self, values: list[int]) -> None:
        self.values = list(values)
        self.ch_calls = 0

    def getch(self) -> int:
        self.ch_calls += 1
        return self.values.pop(0)


def test_key_reader_prefers_get_wch_and_decodes_utf8() -> None:
    window = WideInputWindow(["j", curses.KEY_UP, "中", "\x02", " "])
    reader = KeyReader(window)
    assert reader.read().name == "j"
    assert reader.read().name == "UP"
    assert reader.read().name == "中"
    assert reader.read().name == "C-b"
    assert reader.read().name == "SPACE"
    assert window.wch_calls == 5
    assert window.ch_calls == 0


def test_key_reader_falls_back_to_getch() -> None:
    window = NarrowInputWindow([ord("k"), curses.KEY_NPAGE, 2])
    reader = KeyReader(window)
    assert reader.read() == "k"
    assert reader.read() == "PGDN"
    assert reader.read() == "C-b"
    assert window.ch_calls == 3


def test_read_key_uses_stdscr_by_default() -> None:
    class FakeCurses:
        KEY_RESIZE = curses.KEY_RESIZE
        stdscr = WideInputWindow(["q"])

    assert read_key(curses_module=FakeCurses).name == "q"


def test_key_reader_without_window_raises() -> None:
    class FakeCurses:
        stdscr = None

    reader = KeyReader(curses_module=FakeCurses)
    with pytest.raises(RuntimeError):
        reader.read()

class PollWindow:
    def __init__(self, results: list[object]) -> None:
        self.results = list(results)
        self.timeouts: list[int] = []
        self.wch_calls = 0

    def timeout(self, milliseconds: int) -> None:
        self.timeouts.append(int(milliseconds))

    def get_wch(self) -> object:
        self.wch_calls += 1
        value = self.results.pop(0)
        if isinstance(value, BaseException):
            raise value
        return value


def test_key_reader_poll_timeout_and_decode_restores_blocking_mode() -> None:
    window = PollWindow([curses.error("timeout"), "j", -1, curses.KEY_DOWN])
    reader = KeyReader(window)
    assert reader.poll(50) is None
    assert window.timeouts == [50, -1]
    assert reader.poll(100).name == "j"
    assert window.timeouts == [50, -1, 100, -1]
    assert reader.poll(0) is None
    assert window.timeouts == [50, -1, 100, -1, 0, -1]
    assert reader.poll(25).name == "DOWN"
    assert window.timeouts[-2:] == [25, -1]

