"""Unit tests for miniread.tui.term using a fake curses module."""

from __future__ import annotations

import curses

import pytest

from miniread.tui import term as term_mod
from miniread.tui.term import (
    ColorPair,
    Colors,
    Size,
    Terminal,
    is_resize_key,
    no_color_requested,
    run_in_terminal,
    setup_colors,
    window_size,
)


class FakeScreen:
    def __init__(self, rows: int = 24, cols: int = 80) -> None:
        self.rows = rows
        self.cols = cols
        self.keypad_values: list[bool] = []
        self.clear_count = 0
        self.max_error: Exception | None = None

    def getmaxyx(self) -> tuple[int, int]:
        if self.max_error is not None:
            raise self.max_error
        return (self.rows, self.cols)

    def keypad(self, flag: bool) -> None:
        self.keypad_values.append(flag)

    def clear(self) -> None:
        self.clear_count += 1


class FakeCurses:
    error = curses.error
    KEY_RESIZE = curses.KEY_RESIZE

    def __init__(self, rows: int = 24, cols: int = 80) -> None:
        self.screen = FakeScreen(rows, cols)
        self.stdscr = self.screen
        self.calls: list[tuple[object, ...]] = []
        self.has_colors_result = True
        self.initscr_error: Exception | None = None
        self.cbreak_error: Exception | None = None
        self.noecho_error: Exception | None = None
        self.initscr_returns_none = False
        self.curs_set_error: Exception | None = None
        self.start_color_error: Exception | None = None
        self.use_default_colors_error: Exception | None = None
        self.init_pair_error: Exception | None = None

    def initscr(self):
        self.calls.append(("initscr",))
        if self.initscr_error is not None:
            raise self.initscr_error
        if self.initscr_returns_none:
            return None
        return self.screen

    def endwin(self) -> None:
        self.calls.append(("endwin",))

    def noecho(self) -> None:
        self.calls.append(("noecho",))
        if self.noecho_error is not None:
            raise self.noecho_error

    def cbreak(self) -> None:
        self.calls.append(("cbreak",))
        if self.cbreak_error is not None:
            raise self.cbreak_error

    def curs_set(self, visibility: int) -> None:
        self.calls.append(("curs_set", visibility))
        if self.curs_set_error is not None:
            raise self.curs_set_error

    def set_escdelay(self, ms: int) -> None:
        self.calls.append(("set_escdelay", ms))

    def has_colors(self) -> bool:
        return self.has_colors_result

    def start_color(self) -> None:
        self.calls.append(("start_color",))
        if self.start_color_error is not None:
            raise self.start_color_error

    def use_default_colors(self) -> None:
        self.calls.append(("use_default_colors",))
        if self.use_default_colors_error is not None:
            raise self.use_default_colors_error

    def init_pair(self, pair: int, fg: int, bg: int) -> None:
        self.calls.append(("init_pair", pair, fg, bg))
        if self.init_pair_error is not None:
            raise self.init_pair_error

    def color_pair(self, pair: int) -> int:
        return pair * 256

    def update_lines_cols(self) -> None:
        self.calls.append(("update_lines_cols",))

    def doupdate(self) -> None:
        self.calls.append(("doupdate",))


def call_names(fake: FakeCurses) -> list[str]:
    return [str(call[0]) for call in fake.calls]


def test_terminal_enter_configure_and_exit_restores() -> None:
    fake = FakeCurses()
    term = Terminal(fake, env={}, set_locale=False)
    with term as entered:
        assert entered is term
        assert term.active
        assert term.screen is fake.screen
        assert fake.screen.keypad_values == [True]
        names = call_names(fake)
        assert names[:5] == ["initscr", "noecho", "cbreak", "curs_set", "set_escdelay"]
        assert ("curs_set", 0) in fake.calls
        assert ("set_escdelay", term_mod.ESCDELAY_MS) in fake.calls
        assert "endwin" not in names

    assert not term.active
    assert term.screen is None
    assert call_names(fake).count("endwin") == 1


def test_terminal_restores_on_body_exception_and_propagates() -> None:
    fake = FakeCurses()
    with pytest.raises(ValueError, match="boom"):
        with Terminal(fake, env={}, set_locale=False):
            raise ValueError("boom")
    assert call_names(fake).count("endwin") == 1


def test_terminal_restores_when_setup_fails() -> None:
    fake = FakeCurses()
    fake.cbreak_error = RuntimeError("cbreak failed")
    term = Terminal(fake, env={}, set_locale=False)
    with pytest.raises(RuntimeError, match="cbreak failed"):
        with term:
            pass
    assert not term.active
    assert call_names(fake).count("endwin") == 1


def test_terminal_initscr_failure_does_not_call_endwin() -> None:
    fake = FakeCurses()
    fake.initscr_error = RuntimeError("no terminal")
    with pytest.raises(RuntimeError, match="no terminal"):
        with Terminal(fake, env={}, set_locale=False):
            pass
    assert "endwin" not in call_names(fake)


def test_terminal_curs_set_unsupported_is_ignored() -> None:
    fake = FakeCurses()
    fake.curs_set_error = curses.error("curs_set unsupported")
    with Terminal(fake, env={}, set_locale=False) as term:
        assert term.active
    assert "endwin" in call_names(fake)


def test_terminal_uses_stdscr_when_initscr_returns_none() -> None:
    fake = FakeCurses()
    fake.initscr_returns_none = True
    with Terminal(fake, env={}, set_locale=False) as term:
        assert term.screen is fake.screen
    assert "endwin" in call_names(fake)


def test_terminal_without_any_screen_raises_and_restores() -> None:
    fake = FakeCurses()
    fake.initscr_returns_none = True
    fake.stdscr = None  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="no screen"):
        with Terminal(fake, env={}, set_locale=False):
            pass
    assert call_names(fake).count("endwin") == 1


def test_terminal_close_is_idempotent() -> None:
    fake = FakeCurses()
    term = Terminal(fake, env={}, set_locale=False)
    with term:
        pass
    term.close()
    assert call_names(fake).count("endwin") == 1


def test_terminal_double_enter_rejected() -> None:
    fake = FakeCurses()
    with Terminal(fake, env={}, set_locale=False) as term:
        with pytest.raises(RuntimeError):
            with term:
                pass
    assert call_names(fake).count("endwin") == 1


def test_no_color_requested_semantics() -> None:
    assert no_color_requested({}) is False
    assert no_color_requested({"NO_COLOR": ""}) is False
    assert no_color_requested({"NO_COLOR": "1"}) is True
    assert no_color_requested({"NO_COLOR": "anything"}) is True


def test_setup_colors_disabled_by_no_color() -> None:
    fake = FakeCurses()
    colors = setup_colors(fake, env={"NO_COLOR": "1"})
    assert colors == Colors()
    assert not colors.enabled
    assert colors.attr(ColorPair.HEADER) == 0
    assert "start_color" not in call_names(fake)


def test_setup_colors_disabled_without_terminal_colors() -> None:
    fake = FakeCurses()
    fake.has_colors_result = False
    colors = setup_colors(fake, env={})
    assert not colors.enabled
    assert "start_color" not in call_names(fake)


def test_setup_colors_disabled_when_start_color_fails() -> None:
    fake = FakeCurses()
    fake.start_color_error = curses.error("no colours")
    colors = setup_colors(fake, env={})
    assert not colors.enabled


def test_setup_colors_initialises_pairs_with_default_background() -> None:
    fake = FakeCurses()
    colors = setup_colors(fake, env={})
    assert colors.enabled
    assert colors.default_colors
    assert colors.attr(ColorPair.DEFAULT) == 0
    assert colors.attr(ColorPair.HEADER) == int(ColorPair.HEADER) * 256
    assert colors.attr(ColorPair.STATUS) == int(ColorPair.STATUS) * 256
    assert "start_color" in call_names(fake)
    assert "use_default_colors" in call_names(fake)
    pair_calls = [call for call in fake.calls if call[0] == "init_pair"]
    assert len(pair_calls) == len(term_mod.DEFAULT_COLOR_SPECS)
    # ERROR uses the terminal default background (-1).
    error_pair = next(call for call in pair_calls if call[1] == int(ColorPair.ERROR))
    assert error_pair[3] == -1


def test_setup_colors_falls_back_when_default_colors_unsupported() -> None:
    fake = FakeCurses()
    fake.use_default_colors_error = curses.error("not supported")
    colors = setup_colors(fake, env={})
    assert colors.enabled
    assert not colors.default_colors
    pair_calls = [call for call in fake.calls if call[0] == "init_pair"]
    error_pair = next(call for call in pair_calls if call[1] == int(ColorPair.ERROR))
    assert error_pair[3] == curses.COLOR_BLACK


def test_setup_colors_skips_failed_pair() -> None:
    fake = FakeCurses()
    fake.init_pair_error = curses.error("pair failed")
    colors = setup_colors(fake, env={})
    assert colors.enabled
    assert colors.attr(ColorPair.HEADER) == 0


def test_terminal_colors_respect_no_color() -> None:
    fake = FakeCurses()
    with Terminal(fake, env={"NO_COLOR": "1"}, set_locale=False) as term:
        assert not term.colors.enabled
    assert "start_color" not in call_names(fake)


def test_window_size_normal_and_tiny() -> None:
    assert window_size(FakeScreen(24, 80), env={}) == Size(rows=24, cols=80)
    tiny = window_size(FakeScreen(2, 5), env={})
    assert (tiny.rows, tiny.cols) == (2, 5)
    assert tiny.height == 2 and tiny.width == 5
    one = window_size(FakeScreen(1, 1), env={})
    assert (one.rows, one.cols) == (1, 1)


def test_window_size_zero_dimensions_use_env_then_fallback() -> None:
    assert window_size(FakeScreen(0, 0), env={"LINES": "30", "COLUMNS": "100"}) == Size(
        30, 100
    )
    assert window_size(FakeScreen(0, 0), env={}) == Size(
        term_mod.FALLBACK_ROWS, term_mod.FALLBACK_COLS
    )
    partial = window_size(FakeScreen(0, 40), env={"LINES": "bad", "COLUMNS": "200"})
    assert (partial.rows, partial.cols) == (term_mod.FALLBACK_ROWS, 40)
    negative = window_size(FakeScreen(-3, -4), env={})
    assert (negative.rows, negative.cols) == (
        term_mod.FALLBACK_ROWS,
        term_mod.FALLBACK_COLS,
    )


def test_window_size_falls_back_when_getmaxyx_fails() -> None:
    screen = FakeScreen()
    screen.max_error = curses.error("no size")
    assert window_size(screen, env={"LINES": "10", "COLUMNS": "20"}) == Size(10, 20)
    assert window_size(screen, env={}) == Size(24, 80)
    assert window_size(None, env={}, curses_module=FakeCurses()) == Size(24, 80)


def test_is_resize_key() -> None:
    assert is_resize_key(curses.KEY_RESIZE) is True
    assert is_resize_key("RESIZE") is True
    assert is_resize_key("j") is False
    assert is_resize_key(curses.KEY_UP) is False
    fake = FakeCurses()
    assert is_resize_key(fake.KEY_RESIZE, curses_module=fake) is True
    assert is_resize_key(curses.KEY_RESIZE + 1, curses_module=fake) is False


def test_terminal_resize_and_handle_resize() -> None:
    fake = FakeCurses(rows=24, cols=80)
    with Terminal(fake, env={}, set_locale=False) as term:
        assert term.size() == Size(24, 80)
        fake.screen.rows, fake.screen.cols = 40, 120
        assert term.handle_resize("j") is False
        assert fake.screen.clear_count == 0
        assert term.handle_resize(curses.KEY_RESIZE) is True
        assert fake.screen.clear_count == 1
        assert ("update_lines_cols",) in fake.calls
        assert term.size() == Size(40, 120)
        fake.screen.rows, fake.screen.cols = 10, 20
        assert term.handle_resize(object()) is False
        assert term.resize() == Size(10, 20)
        assert fake.screen.clear_count == 2
        term.refresh()
        assert ("doupdate",) in fake.calls


def test_run_in_terminal_returns_value_and_closes() -> None:
    fake = FakeCurses()

    def body(term: Terminal) -> int:
        assert term.active
        return 42

    assert run_in_terminal(body, curses_module=fake, env={}, set_locale=False) == 42
    assert call_names(fake).count("endwin") == 1


def test_run_in_terminal_closes_on_exception() -> None:
    fake = FakeCurses()

    def body(term: Terminal) -> None:
        raise RuntimeError("fail")

    with pytest.raises(RuntimeError, match="fail"):
        run_in_terminal(body, curses_module=fake, env={}, set_locale=False)
    assert call_names(fake).count("endwin") == 1
