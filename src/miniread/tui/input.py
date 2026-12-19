"""Keyboard input handling built on curses ``get_wch``/``getch``.

Curses already decodes terminal escape sequences for special keys when
``keypad(True)`` is enabled; this module contains no hand-written CSI/SS3
escape parser and no select/read timeout.  Instead, raw results from
``window.get_wch()`` (preferred, Unicode-aware) or ``window.getch()`` are
normalised to a :class:`Key` with a canonical name.

Canonical key names
-------------------

* Printable UTF-8 characters are their own single-character name (``"j"``,
  ``"é"``, ``"中"``); :attr:`Key.char` carries the character for text input.
* Space has the canonical name ``"SPACE"`` and ``char == " "``.
* Named keys are uppercase: ``UP``, ``DOWN``, ``LEFT``, ``RIGHT``, ``PGUP``,
  ``PGDN``, ``HOME``, ``END``, ``BACKSPACE``, ``DELETE``, ``INSERT``,
  ``ENTER``, ``ESC``, ``TAB``, ``BTAB``, ``RESIZE``, ``MOUSE`` and
  ``F1``–``F12``.
* Control keys are ``C-a``…``C-z`` (lowercase letter), e.g. ``C-b`` for
  ``\\x02``.  ``\\x08`` and ``\\x7f`` both normalise to ``BACKSPACE``;
  ``\\t`` to ``TAB``; ``\\r``/``\\n`` to ``ENTER``; and ``\\x1b`` to ``ESC``.
* The canonical name for the Return/Enter key is ``ENTER``; configuration
  and help code can use :func:`normalize_key_name`, which accepts both
  ``RET`` and ``ENTER`` (MANUAL.md uses both spellings) and maps them to
  ``ENTER``.
"""

from __future__ import annotations

import curses
from dataclasses import dataclass
from typing import Any

__all__ = [
    "Key",
    "KeyReader",
    "decode_key",
    "key_name",
    "normalize_key_name",
    "read_key",
]


@dataclass(frozen=True, eq=False)
class Key:
    """A decoded keypress.

    ``name`` is the canonical key name.  ``char`` is the printable text for
    text-entry widgets (``None`` for named/control keys) and ``raw`` is the
    value returned by curses.  Comparing a ``Key`` to a string compares its
    canonical name, so ``Key("j", "j") == "j"`` and ``str(key) == "j"``.
    """

    name: str
    char: str | None = None
    raw: object = None

    @property
    def text(self) -> str:
        """Printable character for this key, or ``""`` for named keys."""

        return self.char or ""

    @property
    def is_printable(self) -> bool:
        return self.char is not None

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"Key({self.name!r})"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            return self.name == other
        if isinstance(other, Key):
            return self.name == other.name and self.char == other.char
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.name, self.char))


_NAMED_ALIASES: dict[str, str] = {
    "UP": "UP",
    "DOWN": "DOWN",
    "LEFT": "LEFT",
    "RIGHT": "RIGHT",
    "PGUP": "PGUP",
    "PAGEUP": "PGUP",
    "PAGE_UP": "PGUP",
    "PG_UP": "PGUP",
    "PG-UP": "PGUP",
    "PRIOR": "PGUP",
    "PGDN": "PGDN",
    "PAGEDOWN": "PGDN",
    "PAGE_DOWN": "PGDN",
    "PGDOWN": "PGDN",
    "PG_DN": "PGDN",
    "PG-DN": "PGDN",
    "NEXT": "PGDN",
    "HOME": "HOME",
    "END": "END",
    "BACKSPACE": "BACKSPACE",
    "BS": "BACKSPACE",
    "BSPACE": "BACKSPACE",
    "BKSP": "BACKSPACE",
    "DELETE": "DELETE",
    "DEL": "DELETE",
    "DC": "DELETE",
    "INSERT": "INSERT",
    "INS": "INSERT",
    "IC": "INSERT",
    "ENTER": "ENTER",
    "RET": "ENTER",
    "RETURN": "ENTER",
    "ESC": "ESC",
    "ESCAPE": "ESC",
    "SPACE": "SPACE",
    "SPACEBAR": "SPACE",
    "TAB": "TAB",
    "BTAB": "BTAB",
    "BACKTAB": "BTAB",
    "SHIFT-TAB": "BTAB",
    "SHIFT_TAB": "BTAB",
    "RESIZE": "RESIZE",
    "MOUSE": "MOUSE",
}
for _number in range(1, 13):
    _NAMED_ALIASES[f"F{_number}"] = f"F{_number}"

_CTRL_SYMBOLS: dict[str, str] = {
    "@": "C-@",
    "[": "C-[",
    "\\": "C-\\",
    "]": "C-]",
    "^": "C-^",
    "_": "C-_",
    "?": "C-?",
    " ": "C-SPACE",
}


def normalize_key_name(name: str) -> str:
    """Return the canonical key name for a configuration/help key token.

    Single printable characters keep their case (``"j"`` != ``"J"``).
    Multi-character names are case-insensitive aliases (``"ret"``,
    ``"ENTER"`` -> ``"ENTER"``; ``"PgUp"`` -> ``"PGUP"``).  Control keys
    accept ``C-b``, ``Ctrl-b``, ``Control-b`` and ``^b`` spellings.
    """

    if not isinstance(name, str):
        raise TypeError("key name must be a string")
    if name == " ":
        return "SPACE"
    if len(name) == 1:
        return name
    token = name.strip()
    if not token:
        raise ValueError("empty key name")

    lowered = token.lower()
    suffix: str | None = None
    for prefix in ("ctrl-", "control-", "c-"):
        if lowered.startswith(prefix):
            suffix = token[len(prefix) :]
            break
    if suffix is None and token.startswith("^"):
        suffix = token[1:]
    if suffix is not None:
        if suffix.lower() == "space":
            return "C-SPACE"
        if len(suffix) != 1:
            raise ValueError(f"unknown key name: {name!r}")
        symbol = suffix.upper()
        if symbol in _CTRL_SYMBOLS:
            return _CTRL_SYMBOLS[symbol]
        if symbol.isalpha() and symbol.isascii():
            return f"C-{symbol.lower()}"
        raise ValueError(f"unknown key name: {name!r}")

    upper = token.upper()
    if upper in _NAMED_ALIASES:
        return _NAMED_ALIASES[upper]
    raise ValueError(f"unknown key name: {name!r}")


def _special_key_map(curses_module: Any) -> dict[int, str]:
    mapping: dict[int, str] = {}
    pairs = [
        ("KEY_UP", "UP"),
        ("KEY_DOWN", "DOWN"),
        ("KEY_LEFT", "LEFT"),
        ("KEY_RIGHT", "RIGHT"),
        ("KEY_PPAGE", "PGUP"),
        ("KEY_NPAGE", "PGDN"),
        ("KEY_HOME", "HOME"),
        ("KEY_END", "END"),
        ("KEY_BACKSPACE", "BACKSPACE"),
        ("KEY_DC", "DELETE"),
        ("KEY_IC", "INSERT"),
        ("KEY_ENTER", "ENTER"),
        ("KEY_TAB", "TAB"),
        ("KEY_BTAB", "BTAB"),
        ("KEY_RESIZE", "RESIZE"),
        ("KEY_MOUSE", "MOUSE"),
    ]
    for number in range(1, 13):
        pairs.append((f"KEY_F{number}", f"F{number}"))
    for attribute, name in pairs:
        code = getattr(curses_module, attribute, None)
        if code is None:
            continue
        try:
            code_int = int(code)
        except (TypeError, ValueError):
            continue
        mapping.setdefault(code_int, name)
    return mapping


def _decode_char(char: str, raw: object) -> Key:
    code = ord(char)
    if char == "\x1b":
        return Key("ESC", None, raw)
    if char in ("\n", "\r"):
        return Key("ENTER", None, raw)
    if char == "\t":
        return Key("TAB", None, raw)
    if char in ("\x08", "\x7f"):
        return Key("BACKSPACE", None, raw)
    if code == 0:
        return Key("C-@", None, raw)
    if 1 <= code <= 26:
        return Key(f"C-{chr(ord('a') + code - 1)}", None, raw)
    if code in (28, 29, 30, 31):
        symbol = {28: "\\", 29: "]", 30: "^", 31: "_"}[code]
        return Key(f"C-{symbol}", None, raw)
    if 32 <= code < 127:
        if char == " ":
            return Key("SPACE", " ", raw)
        return Key(char, char, raw)
    if char.isprintable():
        return Key(char, char, raw)
    return Key(f"U+{code:04X}", None, raw)


def decode_key(value: object, *, curses_module: Any = curses) -> Key:
    """Normalise a value from ``get_wch``/``getch`` into a :class:`Key`."""

    if isinstance(value, Key):
        return value
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
        if len(text) == 1:
            return _decode_char(text, value)
        return Key("UNKNOWN", None, value)
    if isinstance(value, int):
        special = _special_key_map(curses_module).get(value)
        if special is not None:
            return Key(special, None, value)
        if 0 <= value < 256:
            return _decode_char(chr(value), value)
        return Key(f"KEY_{value}", None, value)
    if isinstance(value, str):
        if len(value) != 1:
            raise ValueError(f"expected a single character, got {value!r}")
        return _decode_char(value, value)
    raise TypeError(f"unsupported key value: {value!r}")


def key_name(value: object, *, curses_module: Any = curses) -> str:
    """Return only the canonical name for *value*."""

    return decode_key(value, curses_module=curses_module).name


class KeyReader:
    """Read and decode keys from a curses window.

    ``get_wch`` is preferred so UTF-8 input arrives as Python strings; if a
    window (or test double) provides only ``getch`` it is used as a fallback.
    """

    def __init__(self, window: Any = None, *, curses_module: Any = curses) -> None:
        self._window = window
        self._curses = curses_module

    @property
    def window(self) -> Any:
        if self._window is not None:
            return self._window
        window = getattr(self._curses, "stdscr", None)
        if window is None:
            raise RuntimeError("no curses window available for input")
        return window

    def read(self) -> Key:
        window = self.window
        get_wch = getattr(window, "get_wch", None)
        if callable(get_wch):
            raw = get_wch()
        else:
            raw = window.getch()
        return decode_key(raw, curses_module=self._curses)

    def poll(self, timeout_ms: int = 100) -> Key | None:
        """Wait up to *timeout_ms* for a key; return None on timeout.

        Uses curses' own window timeout (``window.timeout(ms)``) rather than
        an external selector or escape-sequence parser.  After the call the
        window is restored to blocking mode (``timeout(-1)``).
        """
        window = self.window
        timeout = getattr(window, "timeout", None)
        configured = False
        if callable(timeout):
            try:
                timeout(int(timeout_ms))
                configured = True
            except Exception:
                configured = False
        if not configured:
            curses_timeout = getattr(self._curses, "timeout", None)
            if callable(curses_timeout):
                try:
                    curses_timeout(int(timeout_ms))
                except Exception:
                    pass
        try:
            get_wch = getattr(window, "get_wch", None)
            if callable(get_wch):
                raw = get_wch()
            else:
                raw = window.getch()
        except curses.error:
            return None
        except (EOFError, StopIteration):
            raise
        finally:
            if callable(timeout):
                try:
                    timeout(-1)
                except Exception:
                    pass
            curses_timeout = getattr(self._curses, "timeout", None)
            if callable(curses_timeout):
                try:
                    curses_timeout(-1)
                except Exception:
                    pass
        if raw is None or raw == -1:
            return None
        return decode_key(raw, curses_module=self._curses)


def read_key(window: Any = None, *, curses_module: Any = curses) -> Key:
    """Read one key from *window* (default: ``curses.stdscr``)."""

    return KeyReader(window, curses_module=curses_module).read()
