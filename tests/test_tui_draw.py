"""Unit tests for miniread.tui.draw using fake curses windows."""

from __future__ import annotations

import curses

import pytest

from miniread.tui.draw import (
    Frame,
    ListRow,
    ScrollableList,
    char_width,
    clip_text,
    create_centered_window,
    create_window,
    display_width,
    draw_frame,
    draw_header,
    draw_status,
    draw_text,
    fit_text,
    sanitize_text,
)
from miniread.tui.term import Size


class FakeWindow:
    def __init__(self, rows: int = 10, cols: int = 20, *, fail_addnstr: bool = False):
        self.rows = rows
        self.cols = cols
        self.calls: list[tuple[int, int, str, int, int]] = []
        self.fail_addnstr = fail_addnstr
        self.noutrefresh_count = 0
        self.delwin_count = 0

    def getmaxyx(self) -> tuple[int, int]:
        return (self.rows, self.cols)

    def addnstr(self, y: int, x: int, text: str, n: int, attr: int = 0) -> None:
        if self.fail_addnstr:
            raise curses.error("write failed")
        self.calls.append((y, x, text, n, attr))

    def noutrefresh(self) -> None:
        self.noutrefresh_count += 1

    def delwin(self) -> None:
        self.delwin_count += 1

    def row_calls(self, y: int) -> list[tuple[int, int, str, int, int]]:
        return [call for call in self.calls if call[0] == y]

    def row_text(self, y: int) -> str:
        cells = [" "] * self.cols
        for _, x, text, n, _ in self.row_calls(y):
            for offset, char in enumerate(text[:n]):
                if 0 <= x + offset < self.cols:
                    cells[x + offset] = char
        return "".join(cells)


def test_char_and_display_width() -> None:
    assert char_width("a") == 1
    assert char_width("é") == 1
    assert char_width("中") == 2
    assert char_width("\u0301") == 0
    assert char_width("\n") == 0
    assert display_width("abc") == 3
    assert display_width("a中b") == 4
    assert display_width("e\u0301") == 1


def test_clip_text_ascii_and_wide_characters() -> None:
    assert clip_text("hello", 10) == "hello"
    assert clip_text("hello", 3) == "hel"
    assert clip_text("hello", 0) == ""
    assert clip_text("hello", -1) == ""
    assert clip_text("a中b", 2) == "a"
    assert clip_text("a中b", 3) == "a中"
    assert clip_text("a中b", 4) == "a中b"
    assert clip_text("e\u0301x", 1) == "e\u0301"
    assert clip_text("a\nb", 3) == "a b"


def test_clip_text_ellipsis() -> None:
    assert clip_text("abcdef", 4, ellipsis="…") == "abc…"
    assert clip_text("abcdef", 1, ellipsis="...") == "a"
    assert clip_text("a中b", 3, ellipsis="…") == "a…"


def test_sanitize_and_fit_text() -> None:
    assert sanitize_text("a\nb\tc\x01d") == "a b c d"
    assert fit_text("abc", 5) == "abc  "
    assert fit_text("abc", 2) == "ab"
    assert fit_text("abc", 5, pad=False) == "abc"
    assert fit_text("abc", 5, fill="-") == "abc--"
    assert fit_text("abc", 0) == ""


def test_draw_text_clips_pads_and_returns_width() -> None:
    win = FakeWindow(5, 10)
    written = draw_text(win, 1, 2, "hello world", width=6, attr=7, pad=True)
    assert written == 6
    assert win.calls == [(1, 2, "hello ", 6, 7)]

    win2 = FakeWindow(5, 10)
    draw_text(win2, 0, 4, "hello world")
    assert win2.calls == [(0, 4, "hello ", 6, 0)]

    win3 = FakeWindow(5, 10)
    draw_text(win3, 0, 0, "abc", width=5, pad=False)
    assert win3.calls == [(0, 0, "abc", 3, 0)]


def test_draw_text_handles_out_of_bounds_tiny_and_errors() -> None:
    win = FakeWindow(5, 10)
    assert draw_text(win, -1, 0, "x") == 0
    assert draw_text(win, 0, -1, "x") == 0
    assert draw_text(win, 5, 0, "x") == 0
    assert draw_text(win, 0, 10, "x") == 0
    assert draw_text(win, 0, 0, "x", width=0) == 0
    assert win.calls == []

    tiny = FakeWindow(1, 1)
    assert draw_text(tiny, 0, 0, "abc") == 1
    assert tiny.calls == [(0, 0, "a", 1, 0)]

    failing = FakeWindow(2, 2, fail_addnstr=True)
    assert draw_text(failing, 0, 0, "x") == 1


def test_draw_header_is_full_width_reversed() -> None:
    win = FakeWindow(3, 8)
    draw_header(win, "Title")
    assert len(win.calls) == 1
    y, x, text, n, attr = win.calls[0]
    assert (y, x) == (0, 0)
    assert text == "Title   "
    assert n == 8
    assert attr == curses.A_REVERSE

    win2 = FakeWindow(3, 8)
    draw_header(win2, "Title", attr=5)
    assert win2.calls[0][4] == 5
    win3 = FakeWindow(3, 8)
    assert draw_header(win3, "x", row=3) == 0
    assert draw_header(win3, "x", row=-1) == 0


def test_draw_status_uses_bottom_row_or_explicit_row() -> None:
    win = FakeWindow(4, 10)
    draw_status(win, "ready", attr=3)
    assert win.calls == [(3, 0, "ready     ", 10, 3)]

    win2 = FakeWindow(4, 10)
    draw_status(win2, "top", row=1)
    assert win2.calls[0][0] == 1
    assert draw_status(win2, "bad", row=4) == 0

    tiny = FakeWindow(1, 5)
    draw_status(tiny, "hi")
    assert tiny.calls[0][:3] == (0, 0, "hi   ")


def test_draw_frame_draws_box_and_title() -> None:
    win = FakeWindow(4, 12)
    draw_frame(win, title="Hello", attr=2)
    rows = [win.row_text(index) for index in range(4)]
    assert rows[0].startswith("┌")
    assert rows[0].endswith("┐")
    assert "Hello" in rows[0]
    assert rows[1].startswith("│") and rows[1].endswith("│")
    assert rows[2].startswith("│") and rows[2].endswith("│")
    assert rows[3].startswith("└") and rows[3].endswith("┘")
    assert all(call[4] == 2 for call in win.calls)

    tiny = FakeWindow(1, 5)
    draw_frame(tiny, title="abc")
    assert tiny.row_text(0) == "abc  "
    narrow = FakeWindow(2, 1)
    draw_frame(narrow)
    assert narrow.row_text(0) == "─"


def test_scrollable_list_basic_movement_and_clamping() -> None:
    widget = ScrollableList([f"Row {index}" for index in range(10)])
    assert len(widget) == 10
    assert widget.cursor == 0
    assert widget.move(1) == 1
    assert widget.move(-5) == 0
    assert widget.move(100) == 9
    assert widget.home() == 0
    assert widget.end() == 9
    assert widget.move_down(2) == 9
    assert widget.move_up(2) == 7


def test_scrollable_list_wrap() -> None:
    widget = ScrollableList(["a", "b", "c"], wrap=True)
    assert widget.move(-1) == 2
    assert widget.move(1) == 0
    assert widget.move(5) == 2
    widget2 = ScrollableList(["a", "b", "c"])
    assert widget2.move(-1) == 0
    assert widget2.move(1, wrap=True) == 1
    assert widget2.move(0, wrap=True) == 1


def test_scrollable_list_empty_and_set_items() -> None:
    empty = ScrollableList()
    assert len(empty) == 0
    assert not empty
    assert empty.cursor == 0
    assert empty.move(5) == 0
    assert empty.end() == 0
    assert empty.visible(5) == []

    widget = ScrollableList(["a", "b", "c", "d", "e"])
    widget.end()
    assert widget.cursor == 4
    assert widget.set_items(["x", "y"]) == 1
    assert widget.cursor == 1
    assert widget.offset == 0
    assert widget.set_items(["only"], cursor=99) == 0
    assert widget.set_items([]) == 0
    assert widget.offset == 0


def test_scrollable_list_scrolling_offsets() -> None:
    widget = ScrollableList([f"row {i}" for i in range(10)])
    widget.ensure_visible(3)
    assert widget.offset == 0
    widget.move(2)
    assert widget.offset == 0
    widget.move(1)
    assert widget.cursor == 3
    assert widget.offset == 1
    widget.end()
    assert widget.cursor == 9
    assert widget.offset == 7
    widget.move(-1)
    assert widget.cursor == 8 and widget.offset == 7
    widget.move(-2)
    assert widget.cursor == 6 and widget.offset == 6
    widget.home()
    assert widget.cursor == 0 and widget.offset == 0
    visible = widget.visible(3)
    assert [index for index, _, _ in visible] == [0, 1, 2]
    assert visible[0][2] is True
    assert [row.text for _, row, _ in visible] == ["row 0", "row 1", "row 2"]


def test_scrollable_list_page_and_wrapping_cursor_visibility() -> None:
    widget = ScrollableList([f"row {i}" for i in range(10)])
    widget.visible(3)
    assert widget.page(1) == 3
    assert widget.page(1) == 6
    assert widget.page(1) == 9
    assert widget.page(-1) == 6
    assert widget.page(2, page_size=2) == 9

    wrapped = ScrollableList(["a", "b", "c", "d"], wrap=True)
    wrapped.visible(2)
    wrapped.home()
    wrapped.move(-1)
    assert wrapped.cursor == 3
    assert wrapped.offset == 2
    wrapped.move(1)
    assert wrapped.cursor == 0
    assert wrapped.offset == 0


def test_scrollable_list_visible_handles_zero_height_and_offset_clamp() -> None:
    widget = ScrollableList(["a", "b", "c"])
    widget.cursor = 2
    widget.offset = 2
    widget.ensure_visible(0)
    assert widget.cursor == 2
    assert widget.offset == 2
    assert widget.visible(0) == []
    widget.ensure_visible(10)
    assert widget.offset == 0


def test_scrollable_list_render_clips_pads_selects_and_clears() -> None:
    win = FakeWindow(4, 8)
    widget = ScrollableList(
        [
            ListRow("short", 1),
            "a very long row",
            ("third", 2),
            "fourth",
        ]
    )
    widget.visible(2)  # set viewport height before moving
    widget.move(1)
    rendered = widget.render(win, normal_attr=4, selected_attr=curses.A_REVERSE)
    assert rendered == 4
    assert widget.offset == 0
    assert win.row_text(0) == "short   "
    assert win.row_text(1) == "a very l"
    assert win.row_text(2) == "third   "
    assert win.row_text(3) == "fourth  "
    assert win.row_calls(0)[0][4] == 1 | 4
    assert win.row_calls(1)[0][4] == 4 | curses.A_REVERSE
    assert win.row_calls(2)[0][4] == 2 | 4

    # Scroll down: old rows are replaced and unused rows cleared.
    widget.end()
    win.calls.clear()
    rendered = widget.render(win, normal_attr=4)
    assert rendered == 4
    assert widget.offset == 0
    assert win.row_text(3) == "fourth  "
    assert win.row_calls(3)[0][4] == 4 | curses.A_REVERSE

    small = ScrollableList(["a", "b", "c"])
    win2 = FakeWindow(4, 6)
    rendered = small.render(win2, y=1, height=2, width=4, pad=False)
    assert rendered == 2
    assert win2.row_text(1).startswith("a ")
    assert win2.row_text(2).startswith("b ")
    assert win2.row_calls(3) == []

    # Unused rows are cleared with padding so stale text disappears.
    win3 = FakeWindow(4, 6)
    short = ScrollableList(["a", "b"])
    assert short.render(win3) == 2
    assert win3.row_calls(2)[0][2] == "      "
    assert win3.row_calls(3)[0][2] == "      "


def test_scrollable_list_render_with_x_offset_clears_left_margin() -> None:
    win = FakeWindow(2, 8)
    win.addnstr(0, 0, "- old   ", 8)
    win.addnstr(1, 0, "* old   ", 8)

    widget = ScrollableList(["alpha", "beta"])
    assert widget.render(win, x=2) == 2

    assert win.row_text(0) == "  alpha "
    assert win.row_text(1) == "  beta  "
    assert win.row_calls(0)[1] == (0, 0, "  ", 2, 0)


def test_scrollable_list_render_tiny_and_bounds() -> None:
    widget = ScrollableList(["a", "b"])
    tiny = FakeWindow(1, 1)
    assert widget.render(tiny) == 1
    assert tiny.calls == [(0, 0, "a", 1, curses.A_REVERSE)]

    win = FakeWindow(3, 5)
    assert widget.render(win, y=3) == 0
    assert widget.render(win, x=5) == 0
    assert widget.render(win, height=0) == 0
    assert win.calls == []


class FakeCurses:
    error = curses.error

    def __init__(self) -> None:
        self.windows: list[FakeWindow] = []
        self.newwin_calls: list[tuple[int, int, int, int]] = []
        self.doupdate_count = 0
        self.newwin_error: Exception | None = None

    def newwin(self, rows: int, cols: int, y: int, x: int) -> FakeWindow:
        self.newwin_calls.append((rows, cols, y, x))
        if self.newwin_error is not None:
            raise self.newwin_error
        win = FakeWindow(rows, cols)
        self.windows.append(win)
        return win

    def doupdate(self) -> None:
        self.doupdate_count += 1


class FakeScreen:
    def __init__(self, rows: int = 10, cols: int = 20) -> None:
        self.rows = rows
        self.cols = cols

    def getmaxyx(self) -> tuple[int, int]:
        return (self.rows, self.cols)


def test_create_window_and_centered_window() -> None:
    fake = FakeCurses()
    assert create_window(0, 5, curses_module=fake) is None
    assert create_window(5, 0, curses_module=fake) is None
    win = create_window(3, 4, 1, 2, curses_module=fake)
    assert isinstance(win, FakeWindow)
    assert fake.newwin_calls[-1] == (3, 4, 1, 2)

    fake.newwin_error = curses.error("too small")
    assert create_window(1, 1, curses_module=fake) is None


def test_create_centered_window_centers_and_clamps() -> None:
    fake = FakeCurses()
    win = create_centered_window(Size(10, 20), 4, 8, curses_module=fake)
    assert isinstance(win, FakeWindow)
    assert fake.newwin_calls[-1] == (4, 8, 3, 6)

    create_centered_window(FakeScreen(5, 10), 100, 100, curses_module=fake)
    assert fake.newwin_calls[-1] == (5, 10, 0, 0)

    create_centered_window(Size(10, 20), 0, 5, curses_module=fake)
    assert fake.newwin_calls[-1] == (5, 10, 0, 0)
    create_centered_window(Size(10, 20), 5, 0, curses_module=fake)
    assert len(fake.newwin_calls) == 2


def test_frame_layout_and_refresh() -> None:
    fake = FakeCurses()
    screen = FakeScreen(10, 20)
    frame = Frame(screen, curses_module=fake)
    assert frame.rows == 10 and frame.cols == 20
    assert fake.newwin_calls == [
        (1, 20, 0, 0),
        (1, 20, 9, 0),
        (8, 20, 1, 0),
    ]
    assert frame.header is not None
    assert frame.body is not None
    assert frame.status is not None

    frame.draw_header("Header")
    assert frame.header.row_text(0) == "Header              "
    frame.draw_status("Status")
    assert frame.status.row_text(0) == "Status              "

    widget = ScrollableList(["one", "two"])
    assert frame.render_list(widget) == 2
    assert frame.body.row_text(0) == "one                 "
    assert frame.body.row_text(1) == "two                 "

    frame.refresh()
    assert frame.header.noutrefresh_count == 1
    assert frame.body.noutrefresh_count == 1
    assert frame.status.noutrefresh_count == 1
    assert fake.doupdate_count == 1


def test_frame_resize_replaces_windows() -> None:
    fake = FakeCurses()
    screen = FakeScreen(10, 20)
    frame = Frame(screen, curses_module=fake)
    old_header, old_body, old_status = frame.header, frame.body, frame.status
    screen.rows, screen.cols = 5, 12
    size = frame.resize()
    assert size == Size(5, 12)
    assert (old_header.delwin_count, old_body.delwin_count, old_status.delwin_count) == (
        1,
        1,
        1,
    )
    assert fake.newwin_calls[-3:] == [
        (1, 12, 0, 0),
        (1, 12, 4, 0),
        (3, 12, 1, 0),
    ]


def test_frame_tiny_terminal_fallbacks() -> None:
    fake = FakeCurses()
    screen = FakeScreen(1, 8)
    frame = Frame(screen, curses_module=fake)
    assert frame.header is not None
    assert frame.body is None
    assert frame.status is None
    frame.draw_header("Hi")
    assert frame.header.row_text(0) == "Hi      "
    assert frame.draw_status("hidden") == 0
    assert frame.render_list(ScrollableList(["a"])) == 0
    frame.refresh()
    assert frame.header.noutrefresh_count == 1
    assert fake.doupdate_count == 1

    screen.rows, screen.cols = 2, 8
    frame.resize()
    assert frame.header is not None
    assert frame.body is None
    assert frame.status is not None
    assert frame.draw_status("ok") == 8

    screen.rows, screen.cols = 3, 8
    frame.resize()
    assert frame.header is not None
    assert frame.body is not None
    assert frame.status is not None
    assert frame.body.rows == 1


def test_frame_newwin_failure_degrades_to_none() -> None:
    fake = FakeCurses()
    fake.newwin_error = curses.error("cannot create window")
    frame = Frame(FakeScreen(10, 20), curses_module=fake)
    assert frame.header is None
    assert frame.body is None
    assert frame.status is None
    assert frame.draw_header("x") == 0
    assert frame.draw_status("x") == 0
    assert frame.render_list(ScrollableList(["x"])) == 0
    frame.refresh()
    assert fake.doupdate_count == 1
    frame.close()


def test_frame_close_delwins_children() -> None:
    fake = FakeCurses()
    frame = Frame(FakeScreen(10, 20), curses_module=fake)
    header, body, status = frame.header, frame.body, frame.status
    frame.close()
    assert (header.delwin_count, body.delwin_count, status.delwin_count) == (1, 1, 1)
    assert frame.header is None and frame.body is None and frame.status is None
    frame.close()
    assert header.delwin_count == 1
