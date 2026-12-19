#!/usr/bin/env python3
"""Live curses demo for the miniread terminal foundation (M4).

Run from the repository root::

    PYTHONPATH=src python3 examples/demo_tui.py

Draws a scrolling list under a reversed header with a status line showing
the cursor position.  Keys: ``j``/``k`` (or arrows/PageUp/PageDown/Home/
End) move the cursor, ``q`` quits and restores the terminal.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from miniread.tui.draw import Frame, ListRow, ScrollableList  # noqa: E402
from miniread.tui.input import Key, read_key  # noqa: E402
from miniread.tui.term import Terminal  # noqa: E402

DEMO_ITEMS = [
    ListRow(f"Entry {number:02d} — sample feed item") for number in range(1, 61)
]


class DemoState:
    """Headless state for the demo (tested without a terminal)."""

    def __init__(self, items: list[object] | None = None) -> None:
        self.items = list(DEMO_ITEMS if items is None else items)
        self.list = ScrollableList(self.items)
        self.running = True

    @property
    def cursor(self) -> int:
        return self.list.cursor

    def handle_key(self, key: object) -> bool:
        name = key.name if isinstance(key, Key) else str(key)
        if name in ("j", "DOWN"):
            self.list.move(1)
        elif name in ("k", "UP"):
            self.list.move(-1)
        elif name in ("PGDN", "SPACE"):
            self.list.page(1)
        elif name == "PGUP":
            self.list.page(-1)
        elif name == "HOME":
            self.list.home()
        elif name == "END":
            self.list.end()
        elif name in ("q", "Q", "ESC"):
            self.running = False
            return False
        return True

    def status(self) -> str:
        total = len(self.list.items)
        if total == 0:
            return "Cursor 0/0  (j/k move, q quit)"
        return f"Cursor {self.list.cursor + 1}/{total}  (j/k move, q quit)"

    def render(self, frame: Frame) -> None:
        frame.draw_header("miniread M4 curses demo — j/k move, q quit")
        frame.render_list(self.list)
        frame.draw_status(self.status())
        frame.refresh()


def run(term: Terminal) -> int:
    state = DemoState()
    frame = Frame(term.screen)
    state.render(frame)
    while state.running:
        key = read_key(term.screen)
        if term.handle_resize(key):
            frame.resize()
            state.render(frame)
            continue
        if not state.handle_key(key):
            break
        state.render(frame)
    frame.close()
    return 0


def main() -> int:
    try:
        with Terminal() as term:
            return run(term)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # terminal is already restored by Terminal
        print(f"miniread demo: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
