"""Unit tests for the M5 feed list screen."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from miniread.app import App, ErrorChoiceScreen
from miniread.cache import Cache
from miniread.config import BehaviourConfig, Config
from miniread.http import NetworkError
from miniread.tui.input import Key
from miniread.ui.entrylist import EntryListScreen
from miniread.ui.feedlist import (
    FeedListScreen,
    align_left_right,
    format_age,
    format_category_row,
    format_feed_row,
    make_cache_snapshot,
    make_server_snapshot,
)


class FakeFrame:
    def __init__(self, cols: int = 80, rows: int = 24) -> None:
        self.cols = cols
        self.rows = rows
        self.header = ""
        self.status = ""
        self.status_attr = 0
        self.listed: Any = None
        self.refreshed = 0
        self.resized = 0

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
        self.resized += 1

    # Frame-like helpers used by ScrollableList expectations are not needed
    # because the fake frame simply records the widget.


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
        self.categories_data = [
            {"id": 1, "title": "All"},
            {"id": 2, "title": "Tech"},
        ]
        self.feeds_data = [
            {
                "id": 11,
                "title": "Alpha Feed",
                "category": {"id": 1, "title": "All"},
                "checked_at": "2026-12-19T11:55:00Z",
                "parsing_error_count": 0,
                "parsing_error_message": "",
            },
            {
                "id": 12,
                "title": "Beta Feed",
                "category": {"id": 1, "title": "All"},
                "checked_at": "2026-12-19T10:00:00Z",
                "parsing_error_count": 2,
                "parsing_error_message": "parse failed",
            },
            {
                "id": 13,
                "title": "Gamma Feed",
                "category": {"id": 2, "title": "Tech"},
                "checked_at": "2026-12-17T12:00:00Z",
                "parsing_error_count": 0,
                "parsing_error_message": "",
            },
        ]
        self.unreads = {"11": 5, "12": 3, "13": 0}
        self.calls: list[tuple[str, Any]] = []
        self.fail_load = False
        self.refresh_all_started = threading.Event()
        self.refresh_all_release: threading.Event | None = None
        self.me_data = {"id": 42, "username": "tester"}
        self.entries: dict[int, dict[str, Any]] = {}

    def categories(self) -> list[dict[str, Any]]:
        self.calls.append(("categories", None))
        if self.fail_load:
            raise NetworkError("connection refused")
        return [dict(c) for c in self.categories_data]

    def feeds(self) -> list[dict[str, Any]]:
        self.calls.append(("feeds", None))
        if self.fail_load:
            raise NetworkError("connection refused")
        return [dict(f) for f in self.feeds_data]

    def feed_counters(self) -> dict[str, Any]:
        self.calls.append(("feed_counters", None))
        if self.fail_load:
            raise NetworkError("connection refused")
        return {
            "reads": {},
            "unreads": {
                key: value for key, value in self.unreads.items() if value
            },
        }

    def refresh_all_feeds(self) -> None:
        self.calls.append(("refresh_all", None))
        self.refresh_all_started.set()
        if self.refresh_all_release is not None:
            self.refresh_all_release.wait(2.0)

    def refresh_feed(self, feed_id: int) -> None:
        self.calls.append(("refresh_feed", feed_id))

    def mark_feed_read(self, feed_id: int) -> None:
        self.calls.append(("mark_feed_read", feed_id))
        self.unreads[str(feed_id)] = 0

    def mark_category_read(self, category_id: int) -> None:
        self.calls.append(("mark_category_read", category_id))
        for feed in self.feeds_data:
            if feed["category"]["id"] == category_id:
                self.unreads[str(feed["id"])] = 0

    def me(self) -> dict[str, Any]:
        self.calls.append(("me", None))
        return dict(self.me_data)

    def mark_user_as_read(self, user_id: int) -> None:
        self.calls.append(("mark_user_as_read", user_id))
        for key in list(self.unreads):
            self.unreads[key] = 0


def make_app(client: FakeClient | None = None, config: Config | None = None) -> tuple[App, Cache]:
    cache = Cache(":memory:")
    client = client or FakeClient()
    application = App(
        config or Config(),
        client,
        cache,
        now=lambda: datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc),
    )
    return application, cache


def snapshot_cache(cache: Cache, categories: list[dict[str, Any]], feeds: list[dict[str, Any]], unreads: dict[str, int]) -> None:
    cache.store_categories(categories)
    cache.store_feeds(feeds)
    for feed_id, count in unreads.items():
        for i in range(count):
            entry_id = int(feed_id) * 100 + i
            cache.store_entry(
                {
                    "id": entry_id,
                    "feed_id": int(feed_id),
                    "status": "unread",
                    "title": f"Entry {entry_id}",
                    "published_at": "2026-12-18T12:00:00Z",
                }
            )


def test_format_age() -> None:
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    assert format_age("2026-12-19T11:59:30Z", now) == "now"
    assert format_age("2026-12-19T11:55:00Z", now) == "5m"
    assert format_age("2026-12-19T10:00:00Z", now) == "2h"
    assert format_age("2026-12-17T12:00:00Z", now) == "2d"
    assert format_age(None, now) == ""
    assert format_age("garbage", now) == ""


def test_align_left_right_and_row_formatting() -> None:
    assert align_left_right("left", "right", 20) == "left           right"
    assert len(align_left_right("A very long left side", "12", 20)) == 20
    cat = format_category_row({"title": "Tech"}, 7, 30)
    assert cat.text.startswith("  Tech")
    assert cat.text.endswith("7 unread")
    assert cat.attr & 0x20000 or cat.attr  # bold attr is non-zero

    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    feed = {
        "title": "Hackaday",
        "checked_at": "2026-12-19T11:55:00Z",
        "parsing_error_count": 0,
        "parsing_error_message": "",
    }
    row = format_feed_row(feed, 3, 50, now=now)
    assert row.text.startswith("    Hackaday")
    assert "3" in row.text and "(5m)" in row.text
    assert len(row.text) == 50

    error_feed = {
        "title": "Broken",
        "parsing_error_count": 4,
        "parsing_error_message": "bad xml",
    }
    error_row = format_feed_row(error_feed, 2, 60, now=now, error_attr=99)
    assert "[feed error] Broken" in error_row.text
    assert "2  (fetch error ×4)" in error_row.text
    import curses
    assert error_row.attr & curses.A_BOLD


def test_snapshots_and_no_double_counting() -> None:
    client = FakeClient()
    snap = make_server_snapshot(
        client.categories_data, client.feeds_data, client.feed_counters()
    )
    assert snap.source == "server"
    assert snap.feed_unread == {11: 5, 12: 3}
    assert snap.total_unread == 8

    cache = Cache(":memory:")
    try:
        cache.store_categories(client.categories_data)
        cache.store_feeds(client.feeds_data)
        cache.store_entry(
            {
                "id": 1,
                "feed_id": 11,
                "status": "unread",
                "title": "One",
                "published_at": "2026-12-18T12:00:00Z",
            }
        )
        cache.store_entry(
            {
                "id": 2,
                "feed_id": 11,
                "status": "read",
                "title": "Two",
                "published_at": "2026-12-18T12:00:00Z",
            }
        )
        cached = make_cache_snapshot(cache)
        assert cached.source == "cache"
        assert cached.feed_unread == {11: 1}
        assert cached.total_unread == 1
    finally:
        cache.close()


def test_feedlist_loads_cache_then_server_and_renders_counts_layout() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        snapshot_cache(
            cache,
            client.categories_data,
            client.feeds_data,
            {"11": 1, "12": 0, "13": 0},
        )
        frame = FakeFrame()
        application.frame = frame
        screen = FeedListScreen(application)
        application.push_screen(screen)
        # Cache was loaded synchronously before the server job finished.
        assert screen.source == "cache"
        assert screen.total_unread == 1
        assert application.wait_for_background(2.0)
        assert screen.source == "server"
        assert screen.total_unread == 8
        assert {call[0] for call in client.calls} >= {
            "categories",
            "feeds",
            "feed_counters",
        }
        # Cached categories and feeds were refreshed from server data.
        assert len(cache.feeds()) == 3
        application.render()
        assert frame.header == "miniread — 3 feeds, 8 unread"
        texts = [row.text for row in screen.list.items]
        # Categories sorted alphabetically (All, Tech), feeds under them.
        assert [row.kind for row in screen.rows] == [
            "category",
            "feed",
            "feed",
            "category",
            "feed",
        ]
        assert [row.title for row in screen.rows] == [
            "All",
            "Alpha Feed",
            "Beta Feed",
            "Tech",
            "Gamma Feed",
        ]
        # All category shows 5+3=8 unread; Tech 0; no double counting.
        assert "  All" in texts[0] and texts[0].endswith("8 unread")
        assert "    Alpha Feed" in texts[1] and "(5m)" in texts[1]
        assert "[feed error] Beta Feed" in texts[2]
        assert "(fetch error ×2)" in texts[2]
        assert texts[3].endswith("0 unread")
        # indented feed rows are four spaces vs two for categories
        assert screen.status_text().startswith("All — 8 unread")
    finally:
        cache.close()


def test_navigation_next_unread_enter_and_category_jump() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        application.wait_for_background(2.0)
        # cursor starts on category All; n jumps to next feed with unread.
        application.handle_key(Key("n", "n"))
        assert screen.rows[screen.list.cursor].title == "Alpha Feed"
        application.handle_key(Key("n", "n"))
        # Beta has 3 unread, Gamma has 0, wraps to Alpha.
        assert screen.rows[screen.list.cursor].title == "Beta Feed"
        application.handle_key(Key("n", "n"))
        assert screen.rows[screen.list.cursor].title == "Alpha Feed"
        application.handle_key(Key("DOWN"))
        assert screen.rows[screen.list.cursor].title == "Beta Feed"
        application.handle_key(Key("UP"))
        assert screen.rows[screen.list.cursor].title == "Alpha Feed"
        # Category jump 2 -> Tech.
        application.handle_key(Key("2", "2"))
        assert screen.rows[screen.list.cursor].title == "Tech"
        # Out-of-range jump shows error, keeps cursor.
        application.handle_key(Key("9", "9"))
        assert application.status_error is True
        assert screen.rows[screen.list.cursor].title == "Tech"
        # Enter on a feed opens minimal entry list; q returns.
        application.handle_key(Key("1", "1"))
        application.handle_key(Key("DOWN"))
        assert screen.rows[screen.list.cursor].title == "Alpha Feed"
        application.handle_key(Key("ENTER"))
        assert isinstance(application.current, EntryListScreen)
        application.wait_for_background(2.0)
        application.handle_key(Key("q", "q"))
        assert application.current is screen
        # Enter on a category gives a status instead of navigating.
        application.handle_key(Key("1", "1"))
        application.handle_key(Key("ENTER"))
        assert application.current is screen
        assert "Select a feed" in application.status_line()[0]
    finally:
        cache.close()


def test_background_refresh_all_shows_spinner_then_updates() -> None:
    client = FakeClient()
    client.refresh_all_release = threading.Event()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        application.wait_for_background(2.0)
        frame = FakeFrame()
        application.frame = frame
        application.render()

        assert application.handle_key(Key("R", "R")) is True
        assert "feedlist_refresh_all" in application.jobs
        application.render()
        status = application.status_line()[0]
        assert status.startswith("| Refreshing all feeds")
        assert frame.status.startswith("| ")
        assert client.refresh_all_started.wait(2.0)
        # Spinner frame advances on each tick while job is busy.
        application.tick()
        assert application.status_line()[0].startswith("/ ")
        client.refresh_all_release.set()
        assert application.wait_for_background(2.0)
        assert ("refresh_all", None) in client.calls
        application.render()
        assert frame.header == "miniread — 3 feeds, 8 unread"
        assert "Refresh triggered for all feeds" in frame.status
    finally:
        cache.close()


def test_refresh_selected_feed_and_g_reload() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        application.wait_for_background(2.0)
        # Select Alpha Feed and refresh it.
        application.handle_key(Key("DOWN"))
        application.handle_key(Key("r", "r"))
        assert application.wait_for_background(2.0)
        assert ("refresh_feed", 11) in client.calls
        assert "Refreshed Alpha Feed" in application.status_line()[0]

        # Selecting a category with r reports an error.
        application.handle_key(Key("UP"))
        application.handle_key(Key("r", "r"))
        assert application.status_error is True
        assert "Select a feed to refresh" in application.status_line()[0]

        # g reloads from the server.
        client.calls.clear()
        application.handle_key(Key("g", "g"))
        assert application.wait_for_background(2.0)
        assert {c[0] for c in client.calls} >= {
            "categories",
            "feeds",
            "feed_counters",
        }
        assert "Feed list reloaded" in application.status_line()[0]
    finally:
        cache.close()


def test_catchup_feed_category_all_with_confirmation() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        snapshot_cache(
            cache,
            client.categories_data,
            client.feeds_data,
            {"11": 2, "12": 3, "13": 0},
        )
        screen = FeedListScreen(application)
        application.push_screen(screen)
        application.wait_for_background(2.0)
        application.handle_key(Key("DOWN"))  # Alpha Feed (id 11)
        application.handle_key(Key("c", "c"))
        assert application.confirm_state is not None
        assert "Alpha Feed" in application.status_line()[0]
        assert application.status_line()[0].endswith("[y/N]")
        application.handle_key(Key("n", "n"))
        assert ("mark_feed_read", 11) not in client.calls
        assert application.status_line()[0] == "Cancelled"

        application.handle_key(Key("c", "c"))
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("mark_feed_read", 11) in client.calls
        assert screen.feed_unread.get(11, 0) == 0
        assert screen.total_unread == 3
        # Cached entries for the feed were marked read.
        assert cache.entries(feed_id=11, status="unread") == []
        assert "Caught up Alpha Feed" in application.status_line()[0]

        # Category catch-up on All (category row 0).
        application.handle_key(Key("1", "1"))
        application.handle_key(Key("c", "c"))
        assert "All" in application.status_line()[0]
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("mark_category_read", 1) in client.calls
        assert screen.total_unread == 0
        assert "Caught up All" in application.status_line()[0]

        # C catch-up all via user mark-all-as-read API.
        client.unreads["11"] = 4
        application.handle_key(Key("C", "C"))
        assert "all feeds" in application.status_line()[0]
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("me", None) in client.calls
        assert ("mark_user_as_read", 42) in client.calls
        assert application.status_message == "Caught up all feeds"
    finally:
        cache.close()


def test_catchup_confirm_catchup_false_skips_prompt() -> None:
    client = FakeClient()
    config = Config(behaviour=BehaviourConfig(confirm_catchup=False))
    application, cache = make_app(client, config)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        application.wait_for_background(2.0)
        application.handle_key(Key("DOWN"))
        application.handle_key(Key("c", "c"))
        assert application.confirm_state is None
        assert application.wait_for_background(2.0)
        assert ("mark_feed_read", 11) in client.calls
    finally:
        cache.close()


def test_placeholders_report_status() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        application.wait_for_background(2.0)
        application.handle_key(Key("/", "/"))
        assert application.prompt is not None
        assert application.prompt.label == "/"
        application.handle_key(Key("ESC"))
        assert application.prompt is None
        for key, fragment in (
            ("a", "M8"),
            ("A", "M8"),
            ("e", "M8"),
            ("D", "M8"),
            ("x", "M8"),
        ):
            application.handle_key(Key(key, key))
            assert fragment in application.status_line()[0]
    finally:
        cache.close()


def test_initial_connection_error_opens_choice_screen_and_cache_fallback() -> None:
    client = FakeClient()
    client.fail_load = True
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        assert isinstance(application.current, ErrorChoiceScreen)
        application.frame = FakeFrame()
        application.render()
        rendered = "\n".join(
            row.text for row in application.current._list.items
        )
        assert "Server unreachable" in rendered
        assert "connection refused" in rendered
        application.handle_key(Key("y", "y"))
        assert application.current is screen
        assert application.status_line()[0] == "Working from cache"

        # Later failures set an error status instead of another modal.
        application.handle_key(Key("g", "g"))
        assert application.wait_for_background(2.0)
        assert application.current is screen
        assert application.status_error is True
        assert "Reload failed" in application.status_line()[0]
    finally:
        cache.close()


def test_error_choice_n_quits_and_Q_quits() -> None:
    for key_name in ("n", "Q"):
        client = FakeClient()
        client.fail_load = True
        application, cache = make_app(client)
        try:
            application.push_screen(FeedListScreen(application))
            assert application.wait_for_background(2.0)
            assert isinstance(application.current, ErrorChoiceScreen)
            application.handle_key(Key(key_name, key_name))
            assert application.running is False
        finally:
            cache.close()


def test_commands_refresh_and_catchup_on_feedlist() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        application.wait_for_background(2.0)
        application.execute_command("refresh Alpha")
        assert application.wait_for_background(2.0)
        assert ("refresh_feed", 11) in client.calls
        application.execute_command("refresh")
        assert application.wait_for_background(2.0)
        assert ("refresh_all", None) in client.calls
        application.execute_command("refresh NoSuchFeed")
        assert application.status_error is True
        assert "feed not found" in application.status_line()[0]

        application.execute_command("catchup Alpha")
        assert application.confirm_state is not None
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("mark_feed_read", 11) in client.calls

        application.execute_command("catchup Tech")
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("mark_category_read", 2) in client.calls

        application.execute_command("catchup all")
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("mark_user_as_read", 42) in client.calls

        application.execute_command("catchup nope")
        assert application.status_error is True
        assert "not found" in application.status_line()[0]

        # Unknown refresh feed id can also be addressed numerically.
        application.execute_command("refresh 12")
        assert application.wait_for_background(2.0)
        assert ("refresh_feed", 12) in client.calls
    finally:
        cache.close()


def test_resize_rebuilds_rows_and_keeps_selection() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        application.wait_for_background(2.0)
        frame = FakeFrame(cols=80)
        application.frame = frame
        application.term = FakeTerminal()
        application.render()
        application.handle_key(Key("DOWN"))
        selected = screen.rows[screen.list.cursor].key
        frame.cols = 40
        application.handle_key(Key("RESIZE"))
        application.render()
        assert screen._last_width == 40
        assert all(len(row.text) <= 40 for row in screen.list.items)
        assert screen.rows[screen.list.cursor].key == selected
    finally:
        cache.close()


def test_refresh_errors_are_reported() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        application.wait_for_background(2.0)

        def boom() -> None:
            raise NetworkError("server gone")

        client.refresh_all_feeds = boom  # type: ignore[method-assign]
        application.handle_key(Key("R", "R"))
        assert application.wait_for_background(2.0)
        assert application.status_error is True
        assert "Refresh all failed" in application.status_line()[0]
        assert "server gone" in application.status_line()[0]
    finally:
        cache.close()
