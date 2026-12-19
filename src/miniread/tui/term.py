"""Terminal setup, teardown, colours and sizing built on stdlib curses.

The TUI does not implement its own raw-mode or ANSI escape layer: it uses
the standard-library :mod:`curses` module (ncurses) for terminal
initialisation, input decoding, resizing and screen output.

:class:`Terminal` is a context manager wrapping ``initscr``/``endwin``.  It
always calls ``endwin`` on exit -- including when setup or the body raises --
so the terminal is restored on every exit path.  All curses objects come
from an injectable ``curses_module`` so the module can be tested with a
small test double instead of a real terminal.
"""

from __future__ import annotations

import curses
import locale
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, TypeVar

__all__ = [
    "ESCDELAY_MS",
    "FALLBACK_COLS",
    "FALLBACK_ROWS",
    "ColorPair",
    "Colors",
    "Size",
    "Terminal",
    "window_size",
    "is_resize_key",
    "no_color_requested",
    "setup_colors",
    "run_in_terminal",
]

FALLBACK_ROWS = 24
FALLBACK_COLS = 80
#: Short ESC delay so a lone Escape is delivered promptly by ncurses.
ESCDELAY_MS = 25

T = TypeVar("T")


class ColorPair(IntEnum):
    """Colour pair numbers used by the TUI widgets."""

    DEFAULT = 0
    HEADER = 1
    STATUS = 2
    ERROR = 3
    STARRED = 4
    UNREAD = 5
    SELECTED = 6
    DIM = 7


# Foreground/background curses colour attribute names.  A ``None``
# background means "terminal default" when use_default_colors() succeeds,
# falling back to black otherwise.
DEFAULT_COLOR_SPECS: dict[ColorPair, tuple[str, str | None]] = {
    ColorPair.HEADER: ("COLOR_BLACK", "COLOR_WHITE"),
    ColorPair.STATUS: ("COLOR_WHITE", "COLOR_BLUE"),
    ColorPair.ERROR: ("COLOR_RED", None),
    ColorPair.STARRED: ("COLOR_YELLOW", None),
    ColorPair.UNREAD: ("COLOR_CYAN", None),
    ColorPair.SELECTED: ("COLOR_BLACK", "COLOR_CYAN"),
    ColorPair.DIM: ("COLOR_BLUE", None),
}


@dataclass(frozen=True)
class Size:
    """A terminal/window size in character cells."""

    rows: int
    cols: int

    @property
    def height(self) -> int:
        """Alias for :attr:`rows`."""
        return self.rows

    @property
    def width(self) -> int:
        """Alias for :attr:`cols`."""
        return self.cols


@dataclass
class Colors:
    """Resolved curses colour attributes.

    ``attr(ColorPair.HEADER)`` returns the curses attribute for the pair,
    or ``0`` (``A_NORMAL``) when colours are disabled (for example because
    ``NO_COLOR`` is set or the terminal has no colour support).
    """

    enabled: bool = False
    default_colors: bool = False
    attributes: dict[int, int] = field(default_factory=dict)

    def attr(self, pair: int | ColorPair = ColorPair.DEFAULT) -> int:
        if not self.enabled:
            return 0
        try:
            return self.attributes.get(int(pair), 0)
        except (TypeError, ValueError):
            return 0


def no_color_requested(env: Mapping[str, str] | None = None) -> bool:
    """Return True when the environment requests no colour.

    Follows https://no-color.org/: setting ``NO_COLOR`` to a non-empty
    value disables colour output.
    """

    source = os.environ if env is None else env
    return bool(source.get("NO_COLOR"))


def _color_constant(curses_module: Any, name: str) -> int:
    value = getattr(curses_module, name, None)
    if value is None:
        value = getattr(curses, name)
    return int(value)


def setup_colors(
    curses_module: Any = curses,
    *,
    env: Mapping[str, str] | None = None,
) -> Colors:
    """Initialise curses colour pairs, honouring ``NO_COLOR``.

    Never raises for terminals without colour support: it simply returns a
    disabled :class:`Colors` object.
    """

    if no_color_requested(env):
        return Colors()

    try:
        if not curses_module.has_colors():
            return Colors()
    except Exception:
        return Colors()

    try:
        curses_module.start_color()
    except Exception:
        return Colors()

    default_colors = False
    use_default_colors = getattr(curses_module, "use_default_colors", None)
    if callable(use_default_colors):
        try:
            use_default_colors()
            default_colors = True
        except Exception:
            default_colors = False

    attributes: dict[int, int] = {}
    for pair, (fg_name, bg_name) in DEFAULT_COLOR_SPECS.items():
        fg = _color_constant(curses_module, fg_name)
        if bg_name is None:
            bg = -1 if default_colors else _color_constant(curses_module, "COLOR_BLACK")
        else:
            bg = _color_constant(curses_module, bg_name)
        try:
            curses_module.init_pair(int(pair), fg, bg)
            attributes[int(pair)] = int(curses_module.color_pair(int(pair)))
        except Exception:
            continue

    return Colors(
        enabled=True,
        default_colors=default_colors,
        attributes=attributes,
    )


def _env_dimension(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _fallback_size(env: Mapping[str, str]) -> Size:
    return Size(
        rows=_env_dimension(env, "LINES", FALLBACK_ROWS),
        cols=_env_dimension(env, "COLUMNS", FALLBACK_COLS),
    )


def window_size(
    screen: Any = None,
    *,
    env: Mapping[str, str] | None = None,
    curses_module: Any = curses,
) -> Size:
    """Return the size of *screen* using ``getmaxyx`` with sane fallbacks.

    Missing/zero dimensions fall back to ``LINES``/``COLUMNS`` from the
    environment and then to 24x80.  The result is always at least 1x1 so
    callers can safely compute layout rectangles for tiny terminals.
    """

    source = os.environ if env is None else env
    fallback = _fallback_size(source)

    target = screen
    if target is None:
        target = getattr(curses_module, "stdscr", None)
    if target is None:
        return fallback

    try:
        raw_rows, raw_cols = target.getmaxyx()
    except Exception:
        return fallback
    try:
        rows = int(raw_rows)
        cols = int(raw_cols)
    except (TypeError, ValueError):
        return fallback
    if rows <= 0:
        rows = _env_dimension(source, "LINES", fallback.rows)
    if cols <= 0:
        cols = _env_dimension(source, "COLUMNS", fallback.cols)
    return Size(max(1, rows), max(1, cols))


def is_resize_key(key: object, *, curses_module: Any = curses) -> bool:
    """Return True if *key* represents a curses ``KEY_RESIZE`` event."""

    name = getattr(key, "name", key)
    resize = getattr(curses_module, "KEY_RESIZE", None)
    if isinstance(name, int):
        return resize is not None and name == int(resize)
    return name == "RESIZE"


class Terminal:
    """A managed curses terminal context.

    Example::

        with Terminal() as term:
            term.screen.addstr(0, 0, "hello")

    Entering initialises curses (noecho, cbreak, keypad, cursor hiding,
    colours) and leaving always calls ``endwin``.  If any setup step or the
    body raises, teardown still runs and the exception propagates.
    """

    def __init__(
        self,
        curses_module: Any = curses,
        *,
        env: Mapping[str, str] | None = None,
        hide_cursor: bool = True,
        use_colors: bool = True,
        set_locale: bool = True,
    ) -> None:
        self._curses = curses_module
        self._env = os.environ if env is None else env
        self._hide_cursor = hide_cursor
        self._use_colors = use_colors
        self._set_locale = set_locale
        self.screen: Any | None = None
        self.colors = Colors()
        self._active = False

    @property
    def active(self) -> bool:
        return self._active

    def __enter__(self) -> "Terminal":
        if self._active:
            raise RuntimeError("Terminal is already active")
        if self._set_locale:
            # ncurses needs the locale to decode/display UTF-8 correctly.
            try:
                locale.setlocale(locale.LC_ALL, "")
            except locale.Error:
                pass

        try:
            screen = self._curses.initscr()
        except BaseException:
            self._active = False
            raise

        self._active = True
        self.screen = screen if screen is not None else getattr(self._curses, "stdscr", None)

        try:
            self._curses.noecho()
            self._curses.cbreak()
            if self.screen is not None:
                self.screen.keypad(True)
            if self._hide_cursor:
                try:
                    self._curses.curs_set(0)
                except Exception:
                    # Some terminals/dumb terms cannot hide the cursor.
                    pass
            set_escdelay = getattr(self._curses, "set_escdelay", None)
            if callable(set_escdelay):
                try:
                    set_escdelay(ESCDELAY_MS)
                except Exception:
                    pass
            if self._use_colors:
                self.colors = setup_colors(self._curses, env=self._env)
            if self.screen is None:
                raise RuntimeError("curses.initscr() returned no screen")
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        self.close()
        return False

    def close(self) -> None:
        """Restore the terminal; safe to call more than once."""

        if not self._active:
            return
        self._active = False
        try:
            self._curses.endwin()
        except Exception:
            # Never mask an exception from the body with a teardown error.
            pass
        finally:
            self.screen = None

    def size(self) -> Size:
        """Current screen size from ``getmaxyx`` with fallbacks."""

        return window_size(self.screen, env=self._env, curses_module=self._curses)

    def resize(self) -> Size:
        """Refresh curses' idea of the size after ``KEY_RESIZE``."""

        update_lines_cols = getattr(self._curses, "update_lines_cols", None)
        if callable(update_lines_cols):
            try:
                update_lines_cols()
            except Exception:
                pass
        if self.screen is not None:
            clear = getattr(self.screen, "clear", None)
            if callable(clear):
                try:
                    clear()
                except Exception:
                    pass
        return self.size()

    def handle_resize(self, key: object) -> bool:
        """Handle a key, returning True when it was a resize event."""

        if is_resize_key(key, curses_module=self._curses):
            self.resize()
            return True
        return False

    def refresh(self) -> None:
        """Flush pending curses updates (``doupdate``)."""

        curses_module = self._curses
        doupdate = getattr(curses_module, "doupdate", None)
        if callable(doupdate):
            doupdate()


def run_in_terminal(
    func: Callable[[Terminal], T],
    *,
    curses_module: Any = curses,
    env: Mapping[str, str] | None = None,
    hide_cursor: bool = True,
    use_colors: bool = True,
    set_locale: bool = True,
) -> T:
    """Run ``func(term)`` inside a :class:`Terminal` context and return its result."""

    with Terminal(
        curses_module,
        env=env,
        hide_cursor=hide_cursor,
        use_colors=use_colors,
        set_locale=set_locale,
    ) as term:
        return func(term)
