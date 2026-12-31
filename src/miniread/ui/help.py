"""Keybinding help overlay generated from the live application keymap."""

from __future__ import annotations

import curses
from typing import Any

from ..app import Binding, Screen
from ..tui.draw import ListRow, ScrollableList, clip_text
from ..tui.input import Key

__all__ = ["HelpScreen", "build_help_lines"]


def build_help_lines(
    app: Any,
    screen: Screen | None,
    width: int = 80,
) -> list[ListRow]:
    """Build help rows from ``app.binding_sections(screen)``."""
    rows: list[ListRow] = []
    sections = app.binding_sections(screen)
    for section_index, (title, entries) in enumerate(sections):
        if section_index:
            rows.append(ListRow(""))
        rows.append(ListRow(title, curses.A_BOLD))
        key_width = max((len(keys) for keys, _ in entries), default=0)
        for keys, description in entries:
            line = f"  {keys.ljust(key_width)}  {description}"
            rows.append(ListRow(clip_text(line, max(1, int(width)))))
    if not rows:
        rows.append(ListRow("  (no keybindings)"))
    return rows


class HelpScreen(Screen):
    name = "help"
    title = "Help"
    default_bindings = (
        Binding("up", ("k", "UP"), "Scroll up"),
        Binding("down", ("j", "DOWN"), "Scroll down"),
        Binding("page_up", ("PGUP", "C-b"), "Page up"),
        Binding("page_down", ("PGDN", "SPACE", "f"), "Page down"),
        Binding("top", ("g", "HOME"), "Top of help"),
        Binding("bottom", ("G", "END"), "Bottom of help"),
    )

    def __init__(self, app: Any, parent: Screen | None = None) -> None:
        super().__init__(app)
        self.parent = parent
        self.list = ScrollableList([])
        self._last_width = -1
        self._parent_title = (
            parent.title if parent is not None else "No screen"
        )

    def status_text(self) -> str:
        return "j/k scroll — q close help"

    def handle_action(self, action: str, key: Key) -> bool:
        if action == "up":
            self.list.move(-1)
        elif action == "down":
            self.list.move(1)
        elif action == "page_up":
            self.list.page(-1)
        elif action == "page_down":
            self.list.page(1)
        elif action == "top":
            self.list.home()
        elif action == "bottom":
            self.list.end()
        else:
            return False
        return True

    def command(self, name: str, args: str) -> bool:
        if self.parent is not None:
            return self.parent.command(name, args)
        return False

    def command_names(self) -> tuple[str, ...]:
        if self.parent is not None:
            return self.parent.command_names()
        return ()

    def _rebuild(self, width: int) -> None:
        width = max(1, int(width))
        self._last_width = width
        cursor = self.list.cursor
        self.list.set_items(build_help_lines(self.app, self.parent, width))
        if self.list.items:
            self.list.set_items(
                self.list.items,
                cursor=max(0, min(cursor, len(self.list.items) - 1)),
            )

    def render(self, frame: Any) -> None:
        frame.draw_header(f"Help — {self._parent_title}")
        width = int(getattr(frame, "cols", 80) or 80)
        # Always refresh from the live keymap so config/source changes show.
        self._rebuild(width)
        frame.render_list(self.list)
