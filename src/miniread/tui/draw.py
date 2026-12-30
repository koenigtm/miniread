"""Reusable curses widgets and drawing helpers.

Everything here draws through curses windows (``newwin``, ``addnstr``,
``noutrefresh``/``doupdate``); there is no custom double-buffer or ANSI
escape output.  Widgets accept any window-like object with ``getmaxyx()``
and ``addnstr()`` so they can be exercised with a small fake window in
unit tests.

Text is clipped and padded by *display* width using :mod:`unicodedata`
(wide East Asian characters count as 2 columns, combining marks as 0), so
UTF-8 rows line up and never split a wide character at the edge.
"""

from __future__ import annotations

import curses
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .term import Size, window_size

__all__ = [
    "Frame",
    "ListRow",
    "ScrollableList",
    "char_width",
    "clip_text",
    "create_centered_window",
    "create_window",
    "display_width",
    "draw_frame",
    "draw_header",
    "draw_status",
    "draw_text",
    "fit_text",
    "sanitize_text",
]


def char_width(char: str) -> int:
    """Return the terminal cell width of a single character (0, 1 or 2)."""

    if not char:
        return 0
    code = ord(char)
    if code < 32 or code == 127:
        return 0
    if code < 127:
        return 1
    category = unicodedata.category(char)
    if category in ("Cc", "Cf", "Mn", "Me"):
        return 0
    if unicodedata.combining(char):
        return 0
    if unicodedata.east_asian_width(char) in ("W", "F"):
        return 2
    return 1


def display_width(text: str) -> int:
    """Return the number of terminal cells *text* occupies."""

    if text.isascii() and text.isprintable():
        return len(text)
    return sum(char_width(char) for char in text)


def sanitize_text(text: object) -> str:
    """Replace control characters (newlines, tabs, ...) with spaces."""

    value = str(text)
    if value.isascii() and value.isprintable():
        return value
    return "".join(
        " " if (ord(char) < 32 or ord(char) == 127) else char for char in value
    )


def clip_text(text: str, width: int, *, ellipsis: str = "") -> str:
    """Clip *text* to at most *width* terminal cells.

    Wide characters are never split; a character that would cross the
    boundary stops the clip.  If *ellipsis* is given and fits, it is
    appended in place of the clipped tail.
    """

    if width <= 0:
        return ""
    text = sanitize_text(text)
    if display_width(text) <= width:
        return text

    suffix = ellipsis if ellipsis else ""
    suffix_width = display_width(suffix) if suffix else 0
    if suffix and suffix_width > width:
        suffix = ""
        suffix_width = 0
    limit = width - suffix_width
    out: list[str] = []
    used = 0
    for char in text:
        cell = char_width(char)
        if used + cell > limit:
            break
        out.append(char)
        used += cell
    return "".join(out) + suffix


def fit_text(
    text: str,
    width: int,
    *,
    pad: bool = True,
    ellipsis: str = "",
    fill: str = " ",
) -> str:
    """Clip *text* to *width* cells and optionally pad with *fill*."""

    if width <= 0:
        return ""
    clipped = clip_text(text, width, ellipsis=ellipsis)
    if pad:
        missing = width - display_width(clipped)
        if missing > 0:
            filler = (fill or " ")[0]
            clipped += filler * missing
    return clipped


def draw_text(
    win: Any,
    y: int,
    x: int,
    text: object,
    *,
    width: int | None = None,
    attr: int = 0,
    pad: bool = False,
    ellipsis: str = "",
    fill: str = " ",
    env: Any = None,
) -> int:
    """Draw one clipped line on *win* at ``(y, x)``.

    The field is clipped to the window bounds.  Returns the number of
    terminal cells written (0 when nothing was drawn).  Out-of-bounds or
    tiny windows are a no-op rather than an error.
    """

    size = window_size(win, env=env)
    if y < 0 or x < 0 or y >= size.rows or x >= size.cols:
        return 0
    available = size.cols - x
    field_width = available if width is None else min(max(0, int(width)), available)
    if field_width <= 0:
        return 0
    out = fit_text(str(text), field_width, pad=pad, ellipsis=ellipsis, fill=fill)
    if not out:
        return 0
    try:
        win.addnstr(y, x, out, len(out), attr)
    except curses.error:
        # Writing the bottom-right cell can fail on some terminals; the
        # characters before it were already placed.
        pass
    return display_width(out)


def draw_header(
    win: Any,
    text: object,
    *,
    row: int = 0,
    attr: int = curses.A_REVERSE,
    pad: bool = True,
) -> int:
    """Draw a full-width header line (reversed by default)."""

    size = window_size(win)
    if row < 0 or row >= size.rows:
        return 0
    return draw_text(
        win,
        row,
        0,
        text,
        width=size.cols,
        attr=attr,
        pad=pad,
    )


def draw_status(
    win: Any,
    text: object,
    *,
    row: int | None = None,
    attr: int = 0,
    pad: bool = True,
) -> int:
    """Draw a full-width status line (bottom row by default)."""

    size = window_size(win)
    target = size.rows - 1 if row is None else row
    if target < 0 or target >= size.rows:
        return 0
    return draw_text(
        win,
        target,
        0,
        text,
        width=size.cols,
        attr=attr,
        pad=pad,
    )


def draw_frame(win: Any, *, title: str = "", attr: int = 0) -> None:
    """Draw a simple Unicode box border around *win* with an optional title."""

    size = window_size(win)
    rows, cols = size.rows, size.cols
    if rows <= 0 or cols <= 0:
        return
    if rows < 2 or cols < 2:
        draw_text(win, 0, 0, title or "─" * cols, width=cols, attr=attr, pad=True)
        return

    inner = cols - 2
    if title and inner >= 3:
        label = clip_text(" " + sanitize_text(title) + " ", inner)
        used = display_width(label)
        padding = max(0, inner - used)
        left = padding // 2
        right = padding - left
        top = "┌" + ("─" * left) + label + ("─" * right) + "┐"
    else:
        top = "┌" + ("─" * inner) + "┐"
    bottom = "└" + ("─" * inner) + "┘"

    draw_text(win, 0, 0, top, width=cols, attr=attr)
    for row in range(1, rows - 1):
        draw_text(win, row, 0, "│", width=1, attr=attr)
        draw_text(win, row, cols - 1, "│", width=1, attr=attr)
    draw_text(win, rows - 1, 0, bottom, width=cols, attr=attr)


@dataclass(frozen=True)
class ListRow:
    """A list item: text plus optional curses attribute."""

    text: str
    attr: int = 0


def _coerce_row(item: object) -> ListRow:
    if isinstance(item, ListRow):
        return item
    if isinstance(item, str):
        return ListRow(item, 0)
    if isinstance(item, tuple) and len(item) == 2:
        return ListRow(str(item[0]), int(item[1]))
    return ListRow(str(item), 0)


class ScrollableList:
    """Cursor/scroll state for a vertical list of :class:`ListRow` items.

    The widget keeps its own ``cursor`` (selected index) and ``offset``
    (top visible index).  Rendering into a curses window ensures the
    cursor stays visible, clips each row to the window width, pads short
    rows and clears unused rows so stale text does not linger.
    """

    def __init__(
        self,
        items: Iterable[object] = (),
        *,
        cursor: int = 0,
        wrap: bool = False,
    ) -> None:
        self.wrap = wrap
        self.items: list[ListRow] = [_coerce_row(item) for item in items]
        self.cursor = 0
        self.offset = 0
        self._viewport_height = 0
        if self.items:
            self.cursor = max(0, min(cursor, len(self.items) - 1))

    def __len__(self) -> int:
        return len(self.items)

    def __bool__(self) -> bool:
        return bool(self.items)

    def set_items(self, items: Iterable[object], *, cursor: int | None = None) -> int:
        """Replace the rows, clamping cursor/offset; returns the cursor."""

        self.items = [_coerce_row(item) for item in items]
        if cursor is not None:
            self.cursor = int(cursor)
        if self.items:
            self.cursor = max(0, min(self.cursor, len(self.items) - 1))
            self.offset = max(0, min(self.offset, max(0, len(self.items) - 1)))
            if self.cursor < self.offset:
                self.offset = self.cursor
            if self._viewport_height > 0:
                self.ensure_visible(self._viewport_height)
        else:
            self.cursor = 0
            self.offset = 0
        return self.cursor

    def move(self, delta: int, *, wrap: bool | None = None) -> int:
        """Move the cursor by *delta* rows; clamps unless wrapping."""

        if not self.items:
            self.cursor = 0
            self.offset = 0
            return 0
        use_wrap = self.wrap if wrap is None else wrap
        count = len(self.items)
        position = self.cursor + int(delta)
        if use_wrap:
            position %= count
        else:
            position = max(0, min(count - 1, position))
        self.cursor = position
        if self._viewport_height > 0:
            self.ensure_visible(self._viewport_height)
        return self.cursor

    def move_down(self, step: int = 1) -> int:
        return self.move(step)

    def move_up(self, step: int = 1) -> int:
        return self.move(-step)

    def page(self, pages: int, page_size: int | None = None) -> int:
        """Move by *pages* viewport heights (clamped, no wrap)."""

        size = int(page_size) if page_size is not None else self._viewport_height
        if size <= 0:
            size = 1
        return self.move(int(pages) * size, wrap=False)

    def home(self) -> int:
        self.cursor = 0
        self.offset = 0
        return self.cursor

    def end(self) -> int:
        if not self.items:
            self.cursor = 0
            self.offset = 0
            return 0
        self.cursor = len(self.items) - 1
        if self._viewport_height > 0:
            self.ensure_visible(self._viewport_height)
        return self.cursor

    def ensure_visible(self, height: int) -> None:
        """Adjust ``offset`` so ``cursor`` is inside a *height*-row view."""

        height = max(0, int(height))
        self._viewport_height = height
        if not self.items:
            self.cursor = 0
            self.offset = 0
            return
        count = len(self.items)
        self.cursor = max(0, min(self.cursor, count - 1))
        if height <= 0:
            self.offset = max(0, min(self.offset, count - 1))
            return
        if self.cursor < self.offset:
            self.offset = self.cursor
        elif self.cursor >= self.offset + height:
            self.offset = self.cursor - height + 1
        max_offset = max(0, count - height)
        self.offset = max(0, min(self.offset, max_offset))

    def visible(self, height: int) -> list[tuple[int, ListRow, bool]]:
        """Return ``(index, row, selected)`` for the visible rows."""

        height = max(0, int(height))
        if height <= 0 or not self.items:
            return []
        self.ensure_visible(height)
        end = min(len(self.items), self.offset + height)
        return [
            (index, self.items[index], index == self.cursor)
            for index in range(self.offset, end)
        ]

    def render(
        self,
        win: Any,
        *,
        y: int = 0,
        x: int = 0,
        height: int | None = None,
        width: int | None = None,
        normal_attr: int = 0,
        selected_attr: int = curses.A_REVERSE,
        pad: bool = True,
        ellipsis: str = "",
        env: Any = None,
    ) -> int:
        """Render the visible rows into *win*; returns rows with items."""

        size = window_size(win, env=env)
        if y < 0 or x < 0 or y >= size.rows or x >= size.cols:
            return 0
        max_height = size.rows - y
        max_width = size.cols - x
        view_height = (
            max_height
            if height is None
            else min(max(0, int(height)), max_height)
        )
        view_width = (
            max_width
            if width is None
            else min(max(0, int(width)), max_width)
        )
        visible = self.visible(view_height)
        if x > 0:
            # Clear the left margin too; otherwise text from a full-width
            # screen (for example an entry-list flag) remains visible beside
            # the indented rows.
            for row_offset in range(view_height):
                draw_text(
                    win,
                    y + row_offset,
                    0,
                    "",
                    width=x,
                    attr=normal_attr,
                    pad=True,
                )
        rendered = 0
        for row_offset in range(view_height):
            if row_offset < len(visible):
                index, item, selected = visible[row_offset]
                attr = normal_attr | item.attr
                if selected:
                    attr |= selected_attr
                text = item.text
                rendered += 1
            else:
                attr = normal_attr
                text = ""
            draw_text(
                win,
                y + row_offset,
                x,
                text,
                width=view_width,
                attr=attr,
                pad=pad,
                ellipsis=ellipsis,
            )
        return rendered


def create_window(
    rows: int,
    cols: int,
    y: int = 0,
    x: int = 0,
    *,
    curses_module: Any = curses,
) -> Any:
    """Create a curses window with ``newwin``; returns None for empty/invalid."""

    if rows <= 0 or cols <= 0:
        return None
    try:
        return curses_module.newwin(int(rows), int(cols), int(y), int(x))
    except curses.error:
        return None


class Frame:
    """Three-part screen layout: header, body, status windows.

    The windows are created with ``newwin`` and redrawn together via
    ``noutrefresh``/``doupdate``.  For tiny terminals the layout degrades
    safely: 1 row gives only a header, 2 rows give header + status, and 3+
    rows also give a body window (rows - 2).  Any missing part renders as
    a no-op.
    """

    def __init__(
        self,
        screen: Any,
        *,
        curses_module: Any = curses,
        env: Any = None,
    ) -> None:
        self.screen = screen
        self._curses = curses_module
        self._env = env
        self.rows = 0
        self.cols = 0
        self.header: Any = None
        self.body: Any = None
        self.status: Any = None
        self.resize()

    def _close_windows(self) -> None:
        for win in (self.header, self.body, self.status):
            if win is None:
                continue
            delwin = getattr(win, "delwin", None)
            if callable(delwin):
                try:
                    delwin()
                except Exception:
                    pass
        self.header = None
        self.body = None
        self.status = None

    def resize(self) -> Size:
        """Recompute the layout and recreate child windows."""

        self._close_windows()
        size = window_size(self.screen, env=self._env, curses_module=self._curses)
        self.rows, self.cols = size.rows, size.cols
        if size.rows >= 1:
            self.header = create_window(
                1, size.cols, 0, 0, curses_module=self._curses
            )
        if size.rows >= 2:
            self.status = create_window(
                1, size.cols, size.rows - 1, 0, curses_module=self._curses
            )
        if size.rows >= 3:
            self.body = create_window(
                size.rows - 2, size.cols, 1, 0, curses_module=self._curses
            )
        return size

    def draw_header(
        self,
        text: object,
        *,
        attr: int = curses.A_REVERSE,
    ) -> int:
        if self.header is None:
            return 0
        return draw_header(self.header, text, attr=attr)

    def draw_status(self, text: object, *, attr: int = 0) -> int:
        if self.status is None:
            return 0
        return draw_status(self.status, text, attr=attr)

    def render_list(self, widget: ScrollableList, **kwargs: Any) -> int:
        """Render a :class:`ScrollableList` into the body window."""

        if self.body is None:
            return 0
        return widget.render(self.body, **kwargs)

    def refresh(self) -> None:
        """Mark all child windows changed and flush with ``doupdate``."""

        for win in (self.header, self.body, self.status):
            if win is None:
                continue
            noutrefresh = getattr(win, "noutrefresh", None)
            if callable(noutrefresh):
                try:
                    noutrefresh()
                except curses.error:
                    pass
        doupdate = getattr(self._curses, "doupdate", None)
        if callable(doupdate):
            doupdate()

    def close(self) -> None:
        """Release child windows (best effort)."""

        self._close_windows()


def create_centered_window(
    screen_or_size: Any,
    height: int,
    width: int,
    *,
    curses_module: Any = curses,
    env: Any = None,
) -> Any:
    """Create a centered overlay window clamped to the screen size.

    Returns None if the requested or available size is empty, or if
    ``newwin`` fails.  Useful for help overlays and message boxes.
    """

    if isinstance(screen_or_size, Size):
        total = screen_or_size
    else:
        total = window_size(
            screen_or_size, env=env, curses_module=curses_module
        )
    if total.rows <= 0 or total.cols <= 0:
        return None
    if int(height) <= 0 or int(width) <= 0:
        return None
    rows = min(max(1, int(height)), total.rows)
    cols = min(max(1, int(width)), total.cols)
    y = (total.rows - rows) // 2
    x = (total.cols - cols) // 2
    return create_window(rows, cols, y, x, curses_module=curses_module)
