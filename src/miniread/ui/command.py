"""Line-editing prompt used for the command line and modal text prompts.

The editor is curses-free: it consumes :class:`miniread.tui.input.Key`
objects and exposes a text/cursor state that the application draws on the
bottom status line.  History browsing (UP/DOWN) and tab completion via an
injected completion callback are supported.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ..tui.input import Key

__all__ = ["InputPrompt", "LineEditor"]


@dataclass
class LineEditor:
    """Mutable single-line text editor with history and completion."""

    text: str = ""
    cursor: int = 0
    history: list[str] = field(default_factory=list)
    completer: Callable[[str], list[str]] | None = None
    _history_pos: int | None = None
    _draft: str = ""

    def __post_init__(self) -> None:
        self.text = str(self.text)
        self.cursor = max(0, min(int(self.cursor), len(self.text)))

    # -- editing operations -------------------------------------------
    def _edited(self) -> None:
        self._history_pos = None
        self._draft = self.text

    def insert(self, text: str) -> None:
        if not text:
            return
        self.text = self.text[: self.cursor] + text + self.text[self.cursor :]
        self.cursor += len(text)
        self._edited()

    def backspace(self) -> None:
        if self.cursor > 0:
            self.text = self.text[: self.cursor - 1] + self.text[self.cursor :]
            self.cursor -= 1
            self._edited()

    def delete(self) -> None:
        if self.cursor < len(self.text):
            self.text = self.text[: self.cursor] + self.text[self.cursor + 1 :]
            self._edited()

    def clear(self) -> None:
        self.text = ""
        self.cursor = 0
        self._edited()

    def move_left(self) -> None:
        self.cursor = max(0, self.cursor - 1)

    def move_right(self) -> None:
        self.cursor = min(len(self.text), self.cursor + 1)

    def home(self) -> None:
        self.cursor = 0

    def end(self) -> None:
        self.cursor = len(self.text)

    def history_up(self) -> None:
        if not self.history:
            return
        if self._history_pos is None:
            self._draft = self.text
            self._history_pos = len(self.history) - 1
        elif self._history_pos > 0:
            self._history_pos -= 1
        else:
            return
        self.text = self.history[self._history_pos]
        self.cursor = len(self.text)

    def history_down(self) -> None:
        if self._history_pos is None:
            return
        if self._history_pos < len(self.history) - 1:
            self._history_pos += 1
            self.text = self.history[self._history_pos]
        else:
            self._history_pos = None
            self.text = self._draft
        self.cursor = len(self.text)

    def complete(self) -> None:
        """Complete the first word using :attr:`completer`."""
        if self.completer is None:
            return
        if self.cursor != len(self.text):
            return
        if " " in self.text:
            return
        prefix = self.text
        matches = [m for m in self.completer(prefix) if m]
        if not matches:
            return
        if len(matches) == 1:
            self.text = matches[0] + " "
            self.cursor = len(self.text)
            self._history_pos = None
            return
        common = matches[0]
        for item in matches[1:]:
            while common and not item.startswith(common):
                common = common[:-1]
            if not common:
                break
        if common and len(common) > len(prefix):
            self.text = common
            self.cursor = len(common)
            self._history_pos = None

    # -- key dispatch --------------------------------------------------
    def handle_key(self, key: Key) -> str | None:
        """Process one key.

        Returns ``"submit"`` on ENTER, ``"cancel"`` on ESC, otherwise
        ``None``.
        """
        name = key.name
        if name == "ENTER":
            return "submit"
        if name == "ESC":
            return "cancel"
        if name == "BACKSPACE":
            self.backspace()
            return None
        if name == "DELETE":
            self.delete()
            return None
        if name == "LEFT":
            self.move_left()
            return None
        if name == "RIGHT":
            self.move_right()
            return None
        if name == "HOME":
            self.home()
            return None
        if name == "END":
            self.end()
            return None
        if name == "UP":
            self.history_up()
            return None
        if name == "DOWN":
            self.history_down()
            return None
        if name == "TAB":
            self.complete()
            return None
        if name == "C-u":
            self.clear()
            return None
        if name == "SPACE":
            self.insert(" ")
            return None
        char = key.char
        if char is None and len(name) == 1 and name.isprintable():
            char = name
        if char:
            self.insert(char)
        return None


@dataclass
class InputPrompt:
    """An active bottom-line prompt."""

    label: str
    editor: LineEditor
    on_submit: Callable[[str], None] | None = None
    on_cancel: Callable[[], None] | None = None
    record_history: bool = False

    def display_text(self) -> str:
        return f"{self.label}{self.editor.text}"
