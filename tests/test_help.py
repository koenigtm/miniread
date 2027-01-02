"""Tests for the live keymap help overlay (M5)."""

from __future__ import annotations

from typing import Any

from miniread.app import App, Binding
from miniread.cache import Cache
from miniread.config import Config
from miniread.tui.input import Key
from miniread.ui.help import HelpScreen, build_help_lines


class FakeFrame:
    def __init__(self, cols: int = 100, rows: int = 24) -> None:
        self.cols = cols
        self.rows = rows
        self.header = ""
        self.status = ""
        self.status_attr = 0
        self.listed: Any = None
        self.refreshed = 0

    def draw_header(self, text: str, **kwargs: Any) -> None:
        self.header = str(text)

    def draw_status(self, text: str, *, attr: int = 0, **kwargs: Any) -> None:
        self.status = str(text)
        self.status_attr = attr

    def render_list(self, widget: Any, **kwargs: Any) -> None:
        self.listed = widget

    def refresh(self) -> None:
        self.refreshed += 1

    def resize(self) -> None:
        pass


class FakeColors:
    def attr(self, pair: Any) -> int:
        return int(pair)


class FakeTerminal:
    screen = object()
    colors = FakeColors()

    def handle_resize(self, key: Any) -> bool:
        return True


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def categories(self) -> list[dict[str, Any]]:
        return [{"id": 1, "title": "All"}]

    def feeds(self) -> list[dict[str, Any]]:
        return []

    def feed_counters(self) -> dict[str, Any]:
        return {"reads": {}, "unreads": {}}

    def refresh_all_feeds(self) -> None:
        self.calls.append("refresh_all")


def test_help_lists_global_and_feedlist_bindings_from_live_keymap() -> None:
    cache = Cache(":memory:")
    client = FakeClient()
    try:
        application = App(Config(), client, cache)
        application.open_feedlist()
        application.wait_for_background(2.0)
        application.handle_key(Key("?", "?"))
        help_screen = application.current
        assert isinstance(help_screen, HelpScreen)
        assert help_screen.parent is not None
        frame = FakeFrame(cols=140)
        application.frame = frame
        application.render()
        assert frame.header == "Help — Feed list"
        rows = [row.text for row in help_screen.list.items]
        joined = "\n".join(rows)
        assert "Global keys" in rows
        assert "Show help for this screen" in joined
        assert "Open the command prompt" in joined
        assert "Quit miniread" in joined
        assert "Feed list" in rows
        assert "Help" in rows
        for action_id in (
            "global.back",
            "feedlist.refresh",
            "feedlist.open",
            "help.down",
            "help.up",
        ):
            assert action_id in joined
        for fragment in (
            "Refresh all feeds (background)",
            "Refresh selected feed or category (background)",
            "Catch up selected feed or category",
            "Catch up all feeds",
            "Jump to the n-th category",
            "Jump to next feed with unread entries",
            "Jump to previous feed with unread entries",
            "Cycle feed sort order",
            "Reverse feed sort direction",
            "Reload feed list from server",
            "Search across all entries",
            "Add a feed (URL discovery + category)",
            "Create a new category",
            "Edit selected feed or rename selected category",
            "Delete selected feed or empty category",
            "Export all feeds as OPML to a file",
            "Import feeds from an OPML file",
            "Collapse or expand category (on a feed: its parent, moving cursor there)",
            "Toggle unread only / all categories and feeds",
            "Page up",
            "Page down",
        ):
            assert fragment in joined
        assert "(M8)" not in joined
        for key_label in (
            "1–9",
            "TAB",
            "R",
            "r",
            "c",
            "C",
            "/",
            "a",
            "A",
            "e",
            "D",
            "x",
            "i",
            "g",
            "G",
            "p",
            "o",
            "S",
            "F5",
            "L",
            "BACKSPACE",
            "SPACE",
            "PGUP",
            "PGDN",
        ):
            assert key_label in joined

        # q closes the overlay and returns to the parent screen.
        application.handle_key(Key("q", "q"))
        assert application.current is help_screen.parent
    finally:
        cache.close()


def test_help_scrolls_with_j_k_arrows_pgup_pgdn_and_clamps() -> None:
    cache = Cache(":memory:")
    try:
        application = App(Config(), FakeClient(), cache)
        application.open_feedlist()
        application.wait_for_background(2.0)
        application.handle_key(Key("?", "?"))
        help_screen = application.current
        assert isinstance(help_screen, HelpScreen)
        application.frame = FakeFrame(rows=10)
        application.render()
        # Slightly larger than a tiny screen to force scrolling.
        rows = build_help_lines(application, help_screen.parent, 80)
        # Build enough pseudo rows to test movement semantics on the widget.
        from miniread.tui.draw import ListRow

        help_screen.list.set_items([ListRow(f"row {i}") for i in range(30)])
        application.handle_key(Key("DOWN"))
        application.handle_key(Key("j", "j"))
        assert help_screen.list.cursor == 2
        application.handle_key(Key("UP"))
        assert help_screen.list.cursor == 1
        help_screen.list.ensure_visible(5)
        application.handle_key(Key("PGDN"))
        assert help_screen.list.cursor == 6
        application.handle_key(Key("SPACE"))
        assert help_screen.list.cursor == 11
        application.handle_key(Key("PGUP"))
        assert help_screen.list.cursor == 6
        application.handle_key(Key("C-b"))
        assert help_screen.list.cursor == 1
        application.handle_key(Key("f", "f"))
        assert help_screen.list.cursor == 6
        application.handle_key(Key("G", "G"))
        assert help_screen.list.cursor == 29
        application.handle_key(Key("g", "g"))
        assert help_screen.list.cursor == 0
        # Rendering rebuilds real help rows again.
        application.render()
        assert any("Global keys" in row.text for row in help_screen.list.items)
    finally:
        cache.close()


def test_help_reflects_config_overrides_at_render_time_and_narrow_resize() -> None:
    cache = Cache(":memory:")
    try:
        config = Config(keybindings={"feedlist.refresh": ["z"]})
        application = App(config, FakeClient(), cache)
        application.open_feedlist()
        application.wait_for_background(2.0)
        application.handle_key(Key("?", "?"))
        help_screen = application.current
        application.frame = FakeFrame(cols=80)
        application.render()
        joined = "\n".join(row.text for row in help_screen.list.items)
        assert "z" in joined
        assert "Refresh all feeds (background)" in joined
        assert not any(
            row.text.strip().startswith("R")
            and "Refresh all feeds" in row.text
            for row in help_screen.list.items
        )

        # A live change to the keymap is reflected on the next render.
        application._config_keybindings["feedlist"]["refresh"] = ("w",)
        application.frame = FakeFrame(cols=30)
        application.render()
        joined = "\n".join(row.text for row in help_screen.list.items)
        assert "w" in joined
        assert "feedlist.refresh" in joined
        assert all(len(row.text) <= 30 for row in help_screen.list.items)
    finally:
        cache.close()


def test_help_lists_macros_section_with_trigger_and_expansion() -> None:
    cache = Cache(":memory:")
    try:
        config = Config(macros={"gN": ["ENTER", "m"], "q": ["?", "x"]})
        application = App(config, FakeClient(), cache)
        application.open_feedlist()
        application.wait_for_background(2.0)
        application.handle_key(Key("?", "?"))
        help_screen = application.current
        assert isinstance(help_screen, HelpScreen)
        application.frame = FakeFrame(cols=80)
        application.render()
        rows = [row.text for row in help_screen.list.items]
        joined = "\n".join(rows)
        assert "Macros" in rows
        assert "gN" in joined
        assert "Expands to ENTER, m" in joined
        assert "q" in joined
        assert "Expands to ?, x" in joined
    finally:
        cache.close()


def test_help_command_refresh_delegates_to_parent_screen() -> None:
    cache = Cache(":memory:")
    client = FakeClient()
    try:
        application = App(Config(), client, cache)
        application.open_feedlist()
        application.wait_for_background(2.0)
        application.handle_key(Key("?", "?"))
        assert isinstance(application.current, HelpScreen)
        application.handle_key(Key(":", ":"))
        for ch in "refresh":
            application.handle_key(Key(ch, ch))
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert "refresh_all" in client.calls
        # Still on help after executing a parent command.
        assert isinstance(application.current, HelpScreen)
    finally:
        cache.close()


def test_help_on_help_does_not_stack_and_Q_still_quits() -> None:
    cache = Cache(":memory:")
    try:
        application = App(Config(), FakeClient(), cache)
        application.open_feedlist()
        application.wait_for_background(2.0)
        application.handle_key(Key("?", "?"))
        parent = application.current.parent
        # ? while help is open does nothing (no recursive help screens).
        application.handle_key(Key("?", "?"))
        assert len(application.screens) == 2
        assert isinstance(application.current, HelpScreen)
        application.handle_key(Key("Q", "Q"))
        assert application.running is False
    finally:
        cache.close()


def test_build_help_lines_handles_empty_bindings() -> None:
    class EmptyApp:
        def binding_sections(
            self, screen: Any, *, extra_screens: Any = ()
        ) -> list[tuple[str, list[tuple[str, str, str]]]]:
            return [("Global keys", [])]

    lines = build_help_lines(EmptyApp(), None, 40)
    assert lines[0].text == "Global keys"


def test_build_help_lines_renders_keys_action_and_description_columns() -> None:
    class FakeApp:
        def binding_sections(
            self, screen: Any, *, extra_screens: Any = ()
        ) -> list[tuple[str, list[tuple[str, str, str]]]]:
            return [
                (
                    "Global keys",
                    [("q", "back", "Leave this screen")],
                )
            ]

    lines = build_help_lines(FakeApp(), None, 80)
    assert lines[0].text == "Global keys"
    assert "q" in lines[1].text
    assert "back" in lines[1].text
    assert "Leave this screen" in lines[1].text
    narrow = build_help_lines(FakeApp(), None, 12)
    assert all(len(row.text) <= 12 for row in narrow)


def test_help_shows_help_overrides_live_and_stays_clipped() -> None:
    cache = Cache(":memory:")
    try:
        config = Config(keybindings={"help.down": ["x"]})
        application = App(config, FakeClient(), cache)
        application.open_feedlist()
        application.wait_for_background(2.0)
        application.handle_key(Key("?", "?"))
        help_screen = application.current
        assert isinstance(help_screen, HelpScreen)
        application.frame = FakeFrame(cols=80)
        application.render()
        rows = [row.text for row in help_screen.list.items]
        joined = "\n".join(rows)
        assert "help.down" in joined
        down_line = next(row for row in rows if "help.down" in row)
        key_column = down_line.split("help.down")[0]
        assert "x" in key_column
        assert "j" not in key_column
        assert "Scroll down" in down_line

        # Live config mutation is reflected on the next render.
        application._config_keybindings["help"]["down"] = ("w",)
        application.frame = FakeFrame(cols=30)
        application.render()
        rows = [row.text for row in help_screen.list.items]
        assert all(len(row) <= 30 for row in rows)
        down_line = next(row for row in rows if "help.down" in row)
        key_column = down_line.split("help.down")[0]
        assert "w" in key_column
        assert "x" not in key_column

        narrow = build_help_lines(
            application,
            help_screen.parent,
            18,
            extra_screens=(help_screen,),
        )
        assert all(len(row.text) <= 18 for row in narrow)
    finally:
        cache.close()


def test_binding_keys_text_uses_label_for_grouped_keys() -> None:
    binding = Binding("jump", ("1", "2", "3"), "Jump", label="1–3")
    assert binding.keys_text() == "1–3"
    assert Binding("x", ("x",), "Do x").keys_text() == "x"
