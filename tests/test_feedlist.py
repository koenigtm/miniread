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
    format_subscription,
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
        self.discover_results: list[dict[str, Any]] = [
            {
                "title": "New Feed",
                "url": "https://example.com/new.xml",
                "type": "rss",
            }
        ]
        self.opml_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<opml version="2.0"><head><title>Miniflux</title></head>'
            '<body><outline text="All"/></body></opml>\n'
        )
        self.next_feed_id = 14
        self.next_category_id = 3
        self.fail_discover = False
        self.fail_create_feed = False
        self.fail_update_feed = False
        self.fail_delete_feed = False
        self.fail_create_category = False
        self.fail_update_category = False
        self.fail_delete_category = False
        self.fail_export = False
        self.created_feed_title = "New Feed"

    def _category_by_id(self, category_id: Any) -> dict[str, Any] | None:
        for category in self.categories_data:
            if int(category.get("id", 0)) == int(category_id):
                return category
        return None

    def _feed_by_id(self, feed_id: Any) -> dict[str, Any] | None:
        for feed in self.feeds_data:
            if int(feed.get("id", 0)) == int(feed_id):
                return feed
        return None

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

    def add_entry(
        self,
        entry_id: int,
        feed_id: int,
        *,
        status: str = "read",
        category_id: int | None = None,
    ) -> dict[str, Any]:
        if category_id is None:
            feed = self._feed_by_id(feed_id)
            if feed is not None:
                nested = feed.get("category")
                if isinstance(nested, dict):
                    category_id = nested.get("id")
                else:
                    category_id = feed.get("category_id")
        entry = {
            "id": entry_id,
            "feed_id": feed_id,
            "category_id": category_id,
            "status": status,
            "title": f"Entry {entry_id}",
        }
        self.entries[entry_id] = entry
        return entry

    def _entry_category_id(self, entry: dict[str, Any]) -> Any:
        if entry.get("category_id") is not None:
            return entry.get("category_id")
        feed = self._feed_by_id(entry.get("feed_id"))
        if feed is None:
            return None
        nested = feed.get("category")
        if isinstance(nested, dict):
            return nested.get("id")
        return feed.get("category_id")

    def _entries_page(
        self, entries: list[dict[str, Any]], kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        status = kwargs.get("status")
        if status is not None:
            if isinstance(status, (list, tuple, set)):
                wanted = {str(value) for value in status}
                entries = [
                    entry
                    for entry in entries
                    if str(entry.get("status")) in wanted
                ]
            else:
                entries = [
                    entry for entry in entries if entry.get("status") == status
                ]
        total = len(entries)
        offset = int(kwargs.get("offset") or 0)
        limit = kwargs.get("limit")
        if limit is not None:
            entries = entries[offset : offset + int(limit)]
        else:
            entries = entries[offset:]
        return {
            "entries": [dict(entry) for entry in entries],
            "total": total,
        }

    def category_entries(self, category_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("category_entries", (category_id, dict(kwargs))))
        matching = [
            entry
            for entry in self.entries.values()
            if self._entry_category_id(entry) == category_id
        ]
        return self._entries_page(matching, kwargs)

    def feed_entries(self, feed_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("feed_entries", (feed_id, dict(kwargs))))
        matching = [
            entry
            for entry in self.entries.values()
            if int(entry.get("feed_id", 0)) == int(feed_id)
        ]
        return self._entries_page(matching, kwargs)

    def set_entries_status(self, entry_ids: Any, status: str) -> None:
        ids = [int(entry_id) for entry_id in entry_ids]
        self.calls.append(("set_entries_status", (ids, status)))
        for entry_id in ids:
            entry = self.entries.get(entry_id)
            if entry is None:
                continue
            old = entry.get("status")
            entry["status"] = status
            if old == status:
                continue
            feed_id = entry.get("feed_id")
            if feed_id is None:
                continue
            key = str(feed_id)
            current = int(self.unreads.get(key, 0))
            if status == "unread" and old != "unread":
                current += 1
            elif old == "unread" and status != "unread":
                current -= 1
            self.unreads[key] = max(0, current)

    def refresh_all_feeds(self) -> None:
        self.calls.append(("refresh_all", None))
        self.refresh_all_started.set()
        if self.refresh_all_release is not None:
            self.refresh_all_release.wait(2.0)

    def refresh_feed(self, feed_id: int) -> None:
        self.calls.append(("refresh_feed", feed_id))

    def refresh_category(self, category_id: int) -> None:
        self.calls.append(("refresh_category", category_id))

    def import_opml(self, xml: str | bytes) -> dict[str, Any]:
        self.calls.append(("import_opml", xml))
        return {"message": "Feeds imported successfully"}

    def mark_feed_read(self, feed_id: int) -> None:
        self.calls.append(("mark_feed_read", feed_id))
        self.unreads[str(feed_id)] = 0

    def mark_category_read(self, category_id: int) -> None:
        self.calls.append(("mark_category_read", category_id))
        for feed in self.feeds_data:
            nested = feed.get("category")
            if isinstance(nested, dict):
                feed_category_id = nested.get("id")
            else:
                feed_category_id = feed.get("category_id")
            if feed_category_id == category_id:
                self.unreads[str(feed["id"])] = 0

    def me(self) -> dict[str, Any]:
        self.calls.append(("me", None))
        return dict(self.me_data)

    def mark_user_as_read(self, user_id: int) -> None:
        self.calls.append(("mark_user_as_read", user_id))
        for key in list(self.unreads):
            self.unreads[key] = 0

    def discover(self, url: str) -> list[dict[str, Any]]:
        self.calls.append(("discover", url))
        if self.fail_discover:
            raise NetworkError("discovery failed")
        return [dict(item) for item in self.discover_results]

    def create_feed(
        self,
        feed_url: str,
        *,
        category_id: int | None = None,
        **options: Any,
    ) -> dict[str, Any]:
        self.calls.append(("create_feed", (feed_url, category_id, options)))
        if self.fail_create_feed:
            raise NetworkError("feed rejected")
        if category_id is None:
            category = dict(self.categories_data[0])
        else:
            found = self._category_by_id(category_id)
            if found is None:
                raise NetworkError("category not found")
            category = dict(found)
        feed_id = self.next_feed_id
        self.next_feed_id += 1
        feed = {
            "id": feed_id,
            "title": self.created_feed_title,
            "feed_url": feed_url,
            "site_url": feed_url,
            "category": category,
            "checked_at": "2026-12-19T12:00:00Z",
            "parsing_error_count": 0,
            "parsing_error_message": "",
        }
        self.feeds_data.append(feed)
        self.unreads[str(feed_id)] = 0
        return {"feed_id": feed_id}

    def update_feed(self, feed_id: int, **changes: Any) -> dict[str, Any]:
        self.calls.append(("update_feed", (feed_id, dict(changes))))
        if self.fail_update_feed:
            raise NetworkError("update rejected")
        feed = self._feed_by_id(feed_id)
        if feed is None:
            raise NetworkError("feed not found")
        if "title" in changes:
            feed["title"] = changes["title"]
        if "category_id" in changes:
            category = self._category_by_id(changes["category_id"])
            if category is None:
                raise NetworkError("category not found")
            feed["category"] = dict(category)
        return dict(feed)

    def delete_feed(self, feed_id: int) -> None:
        self.calls.append(("delete_feed", feed_id))
        if self.fail_delete_feed:
            raise NetworkError("delete rejected")
        feed = self._feed_by_id(feed_id)
        if feed is None:
            raise NetworkError("feed not found")
        self.feeds_data.remove(feed)
        self.unreads.pop(str(feed_id), None)

    def create_category(
        self, title: str, *, hide_globally: bool = False
    ) -> dict[str, Any]:
        self.calls.append(("create_category", title))
        if self.fail_create_category:
            raise NetworkError("category rejected")
        category = {
            "id": self.next_category_id,
            "title": title,
            "hide_globally": hide_globally,
        }
        self.next_category_id += 1
        self.categories_data.append(category)
        return dict(category)

    def update_category(
        self,
        category_id: int,
        *,
        title: str | None = None,
        hide_globally: bool | None = None,
    ) -> dict[str, Any]:
        self.calls.append(("update_category", (category_id, title, hide_globally)))
        if self.fail_update_category:
            raise NetworkError("rename rejected")
        category = self._category_by_id(category_id)
        if category is None:
            raise NetworkError("category not found")
        if title is not None:
            category["title"] = title
            for feed in self.feeds_data:
                nested = feed.get("category")
                if isinstance(nested, dict) and int(nested.get("id", 0)) == int(category_id):
                    nested["title"] = title
        if hide_globally is not None:
            category["hide_globally"] = hide_globally
        return dict(category)

    def delete_category(self, category_id: int) -> None:
        self.calls.append(("delete_category", category_id))
        if self.fail_delete_category:
            raise NetworkError("category delete rejected")
        category = self._category_by_id(category_id)
        if category is None:
            raise NetworkError("category not found")
        self.categories_data.remove(category)

    def export_opml(self) -> str:
        self.calls.append(("export_opml", None))
        if self.fail_export:
            raise NetworkError("export failed")
        return self.opml_xml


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
    assert cat.text.startswith("▸ Tech")
    assert cat.text.endswith("7 unread")
    assert cat.attr & 0x20000 or cat.attr  # bold attr is non-zero
    expanded_cat = format_category_row(
        {"title": "Tech"}, 7, 30, expanded=True
    )
    assert expanded_cat.text.startswith("▾ Tech")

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
        # Categories start collapsed; only category rows are visible.
        assert [row.kind for row in screen.rows] == ["category", "category"]
        assert [row.title for row in screen.rows] == ["All", "Tech"]
        assert texts[0].startswith("▸ All") and texts[0].endswith("8 unread")
        assert texts[1].startswith("▸ Tech") and texts[1].endswith("0 unread")
        assert all("Alpha Feed" not in text for text in texts)
        assert all("Gamma Feed" not in text for text in texts)
        screen.list.ensure_visible(20)
        assert screen.status_text().startswith("All — 8 unread")

        # Expanding All reveals its feeds with the old indentation/counts.
        application.handle_key(Key("SPACE", " "))
        application.render()
        texts = [row.text for row in screen.list.items]
        assert [row.kind for row in screen.rows] == [
            "category",
            "feed",
            "feed",
            "category",
        ]
        assert [row.title for row in screen.rows] == [
            "All",
            "Alpha Feed",
            "Beta Feed",
            "Tech",
        ]
        # All category shows 5+3=8 unread; Tech 0; no double counting.
        assert "▾ All" in texts[0] and texts[0].endswith("8 unread")
        assert "    Alpha Feed" in texts[1] and "(5m)" in texts[1]
        assert "[feed error] Beta Feed" in texts[2]
        assert "(fetch error ×2)" in texts[2]
        assert "▸ Tech" in texts[3] and texts[3].endswith("0 unread")
    finally:
        cache.close()


def test_feedlist_categories_toggle_collapse_and_preserve_state() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        assert [row.title for row in screen.rows] == ["All", "Tech"]
        assert screen.expanded_categories == set()

        # SPACE expands the selected category and keeps the cursor on it.
        application.handle_key(Key("SPACE", " "))
        assert screen.expanded_categories == {1}
        assert [row.title for row in screen.rows] == [
            "All",
            "Alpha Feed",
            "Beta Feed",
            "Tech",
        ]
        assert screen.rows[screen.list.cursor].title == "All"
        assert screen.list.items[0].text.startswith("▾ All")

        # SPACE on a feed collapses its parent and selects the category row.
        application.handle_key(Key("DOWN"))
        assert screen.rows[screen.list.cursor].title == "Alpha Feed"
        application.handle_key(Key("SPACE", " "))
        assert screen.expanded_categories == set()
        assert [row.title for row in screen.rows] == ["All", "Tech"]
        assert screen.rows[screen.list.cursor].title == "All"
        assert screen.list.items[0].text.startswith("▸ All")
        # Hidden feeds are not selectable and category counts are retained.
        application.handle_key(Key("DOWN"))
        assert screen.rows[screen.list.cursor].title == "Tech"
        assert screen.list.items[0].text.endswith("8 unread")
        application.handle_key(Key("UP"))

        # Expanded state survives server reloads and snapshot reapplication.
        application.handle_key(Key("SPACE", " "))
        application.handle_key(Key("2", "2"))
        application.handle_key(Key("SPACE", " "))
        assert screen.expanded_categories == {1, 2}
        application.handle_key(Key("g", "g"))
        assert application.wait_for_background(2.0)
        assert screen.expanded_categories == {1, 2}
        assert [row.title for row in screen.rows] == [
            "All",
            "Alpha Feed",
            "Beta Feed",
            "Tech",
            "Gamma Feed",
        ]
    finally:
        cache.close()


def test_feedlist_unread_view_hides_read_categories_and_feeds() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        assert screen.view == "all"
        # Expand both categories so read feeds are visible in the all view.
        application.handle_key(Key("SPACE", " "))  # All
        application.handle_key(Key("2", "2"))  # Tech
        application.handle_key(Key("SPACE", " "))  # Tech
        assert [row.title for row in screen.rows] == [
            "All",
            "Alpha Feed",
            "Beta Feed",
            "Tech",
            "Gamma Feed",
        ]

        # TAB switches to unread only: Tech (0 unread) and Gamma Feed are
        # hidden while All and its unread feeds remain.
        application.handle_key(Key("1", "1"))
        application.handle_key(Key("TAB", "\t"))
        assert screen.view == "unread"
        assert [row.title for row in screen.rows] == [
            "All",
            "Alpha Feed",
            "Beta Feed",
        ]
        assert screen.rows[screen.list.cursor].title == "All"
        assert "unread only" in screen.header_text()

        # TAB again restores all categories and feeds, preserving expansion.
        application.handle_key(Key("TAB", "\t"))
        assert screen.view == "all"
        assert [row.title for row in screen.rows] == [
            "All",
            "Alpha Feed",
            "Beta Feed",
            "Tech",
            "Gamma Feed",
        ]
        assert screen.expanded_categories == {1, 2}

        # Filtering away the selected read category keeps a valid cursor.
        application.handle_key(Key("2", "2"))  # Tech category row
        assert screen.rows[screen.list.cursor].title == "Tech"
        application.handle_key(Key("TAB", "\t"))
        assert screen.rows
        assert screen.list.cursor < len(screen.rows)
        assert all(row.category["id"] == 1 for row in screen.rows)

        # With no unread feeds at all the unread view is empty but recoverable.
        client.unreads = {"11": 0, "12": 0, "13": 0}
        application.handle_key(Key("L", "L"))
        assert application.wait_for_background(2.0)
        assert screen.view == "unread"
        assert screen.rows == []
        assert "No unread feeds" in screen.status_text()
        assert "TAB" in screen.status_text()
        application.handle_key(Key("TAB", "\t"))
        assert screen.view == "all"
        assert [row.title for row in screen.rows] == [
            "All",
            "Alpha Feed",
            "Beta Feed",
            "Tech",
            "Gamma Feed",
        ]
    finally:
        cache.close()


def test_feedlist_page_scrolling_uses_viewport_height() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        screen.expanded_categories.update({1, 2})
        screen._refresh_visible_rows(selected_key=("category", 1))
        # Five visible rows with a two-row viewport.
        screen.list.ensure_visible(2)
        assert screen.list.cursor == 0

        application.handle_key(Key("PGDN"))
        assert screen.list.cursor == 2
        application.handle_key(Key("f", "f"))
        assert screen.list.cursor == 4
        application.handle_key(Key("PGUP"))
        assert screen.list.cursor == 2
        application.handle_key(Key("C-b"))
        assert screen.list.cursor == 0

        bindings = {b.action: b.keys for b in FeedListScreen.default_bindings}
        assert set(bindings["page_down"]) == {"PGDN", "f"}
        assert set(bindings["page_up"]) == {"PGUP", "C-b"}
        assert bindings["toggle_collapse"] == ("SPACE",)
    finally:
        cache.close()


def test_navigation_next_unread_enter_and_category_jump() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        application.wait_for_background(2.0)
        # Cursor starts on collapsed All; n expands it to reach the feed.
        application.handle_key(Key("n", "n"))
        assert 1 in screen.expanded_categories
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
        # Enter on a category opens that category's entry list.
        application.handle_key(Key("1", "1"))
        assert screen.rows[screen.list.cursor].title == "All"
        application.handle_key(Key("ENTER"))
        assert isinstance(application.current, EntryListScreen)
        category_screen = application.current
        assert category_screen.source.kind == "category"
        assert category_screen.source.title == "All"
        assert category_screen.source.category == {
            "id": 1,
            "title": "All",
        }
        assert application.wait_for_background(2.0)
        assert any(
            name == "category_entries" and args[0] == 1
            for name, args in client.calls
        )
        assert category_screen.header_text().startswith("All — unread —")
        application.handle_key(Key("q", "q"))
        assert application.current is screen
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


def test_refresh_selected_feed_category_and_reload() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        # Expand All, select Alpha Feed and refresh it.
        application.handle_key(Key("SPACE", " "))
        application.handle_key(Key("DOWN"))
        application.handle_key(Key("r", "r"))
        assert application.wait_for_background(2.0)
        assert ("refresh_feed", 11) in client.calls
        assert "Refreshed Alpha Feed" in application.status_line()[0]

        # Selecting a category with r refreshes the whole category.
        application.handle_key(Key("UP"))
        application.handle_key(Key("r", "r"))
        assert application.wait_for_background(2.0)
        assert ("refresh_category", 1) in client.calls
        assert "Refreshed All" in application.status_line()[0]

        # L (or F5) reloads from the server; g/G are top/bottom now.
        client.calls.clear()
        application.handle_key(Key("L", "L"))
        assert application.wait_for_background(2.0)
        assert {c[0] for c in client.calls} >= {
            "categories",
            "feeds",
            "feed_counters",
        }
        assert "Feed list reloaded" in application.status_line()[0]

        application.handle_key(Key("END"))
        assert screen.list.cursor == len(screen.rows) - 1
        application.handle_key(Key("g", "g"))
        assert screen.list.cursor == 0
        application.handle_key(Key("G", "G"))
        assert screen.list.cursor == len(screen.rows) - 1
        application.handle_key(Key("HOME"))
        assert screen.list.cursor == 0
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
        application.handle_key(Key("SPACE", " "))  # Expand All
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
        application.handle_key(Key("SPACE", " "))
        application.handle_key(Key("DOWN"))
        application.handle_key(Key("c", "c"))
        assert application.confirm_state is None
        assert application.wait_for_background(2.0)
        assert ("mark_feed_read", 11) in client.calls
    finally:
        cache.close()


def type_text(application: App, text: str) -> None:
    for char in text:
        if char == " ":
            application.handle_key(Key("SPACE", " "))
        else:
            application.handle_key(Key(char, char))


def make_loaded(
    client: FakeClient | None = None,
    config: Config | None = None,
) -> tuple[App, Cache, FeedListScreen]:
    application, cache = make_app(client, config)
    screen = FeedListScreen(application)
    application.push_screen(screen)
    assert application.wait_for_background(2.0)
    # Most feed-management tests operate on feed rows; expand every category
    # through the real SPACE binding and return to the first category row.
    for number in range(1, len(screen.categories) + 1):
        application.handle_key(Key(str(number), str(number)))
        application.handle_key(Key("SPACE", " "))
    application.handle_key(Key("1", "1"))
    return application, cache, screen


def test_add_feed_single_subscription_default_category_and_cache_sync() -> None:
    client = FakeClient()
    application, cache, screen = make_loaded(client)
    try:
        application.handle_key(Key("a", "a"))
        assert application.prompt is not None
        assert application.prompt.label == "Feed URL: "
        assert application.status_line()[0] == "Feed URL: "

        url = "https://example.com/site"
        type_text(application, url)
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)

        # A single discovered subscription proceeds straight to the
        # optional category prompt.
        assert application.prompt is not None
        assert application.prompt.label == "Category (empty = server default): "
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)

        assert application.status_message == "feed added: New Feed"
        assert ("discover", url) in client.calls
        assert (
            "create_feed",
            ("https://example.com/new.xml", None, {}),
        ) in client.calls
        assert len(screen.feeds) == 4
        assert any(feed["title"] == "New Feed" for feed in screen.feeds)
        assert any(feed["title"] == "New Feed" for feed in cache.feeds())
        assert cache.feed(14) is not None
        assert cache.feed(14)["category"]["title"] == "All"
        assert [category["title"] for category in cache.categories()] == [
            "All",
            "Tech",
        ]
        assert screen.header_text().startswith("miniread — 4 feeds")
    finally:
        cache.close()


def test_feed_discovery_runs_in_background_and_ui_stays_responsive() -> None:
    client = FakeClient()
    started = threading.Event()
    release = threading.Event()

    def discover(url: str) -> list[dict[str, Any]]:
        client.calls.append(("discover", url))
        started.set()
        release.wait(2.0)
        return [dict(client.discover_results[0])]

    client.discover = discover  # type: ignore[method-assign]
    application, cache, _screen = make_loaded(client)
    try:
        application.handle_key(Key("a", "a"))
        type_text(application, "https://example.com/slow")
        application.handle_key(Key("ENTER"))
        assert "feed_discover" in application.jobs
        assert started.wait(2.0)
        assert application.status_line()[0].endswith(
            "Discovering https://example.com/slow…"
        )
        # Help still opens while discovery is blocked in the worker thread.
        application.handle_key(Key("?", "?"))
        assert application.current is not None
        assert application.current.name == "help"
        application.handle_key(Key("q", "q"))
        release.set()
        assert application.wait_for_background(2.0)
        assert application.prompt is not None
        assert application.prompt.label == "Category (empty = server default): "
    finally:
        release.set()
        cache.close()


def test_add_feed_multiple_subscriptions_uses_app_choose_picker() -> None:
    client = FakeClient()
    client.discover_results = [
        {
            "title": "Feed One",
            "url": "https://example.com/one.xml",
            "type": "rss",
        },
        {
            "title": "Feed Two",
            "url": "https://example.com/two.xml",
            "type": "atom",
        },
    ]
    application, cache, screen = make_loaded(client)
    try:
        assert (
            format_subscription(client.discover_results[0])
            == "Feed One — https://example.com/one.xml [rss]"
        )
        application.handle_key(Key("a", "a"))
        type_text(application, "https://example.com/")
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert application.choose_state is not None
        assert application.prompt is None

        frame = FakeFrame()
        application.frame = frame
        application.render()
        assert frame.header == "Select subscription for https://example.com/"
        assert [row.text for row in frame.listed.items] == [
            "> " + format_subscription(client.discover_results[0]),
            "  " + format_subscription(client.discover_results[1]),
        ]
        application.handle_key(Key("j", "j"))
        application.render()
        assert frame.listed.items[1].text.startswith("> ")
        application.handle_key(Key("ENTER"))
        assert application.choose_state is None
        assert application.prompt is not None
        assert application.prompt.label == "Category (empty = server default): "

        type_text(application, "Tech")
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert application.status_message == "feed added: New Feed"
        assert (
            "create_feed",
            ("https://example.com/two.xml", 2, {}),
        ) in client.calls
        assert not any(name == "create_category" for name, _args in client.calls)
        assert cache.feed(14)["category"]["id"] == 2
        assert any(feed["id"] == 14 for feed in screen.feeds)
    finally:
        cache.close()


def test_add_feed_validation_discovery_errors_and_no_results() -> None:
    client = FakeClient()
    application, cache, _screen = make_loaded(client)
    try:
        application.handle_key(Key("a", "a"))
        application.handle_key(Key("ENTER"))  # blank URL
        assert application.status_error is True
        assert "Feed URL required" in application.status_line()[0]
        assert not any(name == "discover" for name, _args in client.calls)

        client.fail_discover = True
        application.handle_key(Key("a", "a"))
        type_text(application, "https://example.com/bad")
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert application.status_error is True
        assert "Discover failed" in application.status_line()[0]
        assert "discovery failed" in application.status_line()[0]

        client.fail_discover = False
        client.discover_results = []
        application.handle_key(Key("a", "a"))
        type_text(application, "https://example.com/none")
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert application.status_error is True
        assert "No subscriptions discovered" in application.status_line()[0]
        assert application.choose_state is None
    finally:
        cache.close()


def test_add_feed_creates_missing_category_and_rolls_back_on_failure() -> None:
    client = FakeClient()
    application, cache, screen = make_loaded(client)
    try:
        application.handle_key(Key("a", "a"))
        type_text(application, "https://example.com/new.xml")
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        type_text(application, "Fresh")
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)

        assert ("create_category", "Fresh") in client.calls
        assert (
            "create_feed",
            ("https://example.com/new.xml", 3, {}),
        ) in client.calls
        assert application.status_message == "feed added: New Feed"
        fresh = next(c for c in cache.categories() if c["title"] == "Fresh")
        assert fresh["id"] == 3
        assert cache.feed(14)["category"]["id"] == 3
        assert any(row.title == "Fresh" for row in screen.rows)
    finally:
        cache.close()

    failing = FakeClient()
    failing.fail_create_feed = True
    application2, cache2, screen2 = make_loaded(failing)
    try:
        application2.handle_key(Key("a", "a"))
        type_text(application2, "https://example.com/new.xml")
        application2.handle_key(Key("ENTER"))
        assert application2.wait_for_background(2.0)
        type_text(application2, "Rollback Me")
        application2.handle_key(Key("ENTER"))
        assert application2.wait_for_background(2.0)

        assert application2.status_error is True
        assert "Add feed failed" in application2.status_line()[0]
        assert "feed rejected" in application2.status_line()[0]
        assert ("create_category", "Rollback Me") in failing.calls
        assert ("delete_category", 3) in failing.calls
        assert all(c["title"] != "Rollback Me" for c in cache2.categories())
        assert len(cache2.feeds()) == 3
        assert len(screen2.feeds) == 3
        assert all(row.title != "Rollback Me" for row in screen2.rows)
    finally:
        cache2.close()


def test_edit_feed_prompts_are_prefilled_and_cancel_or_noop() -> None:
    client = FakeClient()
    application, cache, screen = make_loaded(client)
    try:
        application.handle_key(Key("DOWN"))  # Alpha Feed
        application.handle_key(Key("e", "e"))
        assert application.prompt is not None
        assert application.prompt.label == "Feed title: "
        assert application.status_line()[0] == "Feed title: Alpha Feed"

        # Editing in place keeps the pre-filled text when appending.
        type_text(application, " Updated")
        assert application.status_line()[0] == "Feed title: Alpha Feed Updated"
        application.handle_key(Key("ESC"))
        assert application.prompt is None
        assert not any(name.startswith("update") for name, _args in client.calls)

        # Cancelling at the pre-filled category prompt also aborts.
        application.handle_key(Key("e", "e"))
        application.handle_key(Key("ENTER"))
        assert application.prompt is not None
        assert application.prompt.label == "Category: "
        assert application.status_line()[0] == "Category: All"
        application.handle_key(Key("ESC"))
        assert application.prompt is None
        assert not any(name.startswith("update") for name, _args in client.calls)

        # Submitting both prompts unchanged avoids a pointless PUT.
        application.handle_key(Key("e", "e"))
        application.handle_key(Key("ENTER"))
        application.handle_key(Key("ENTER"))
        assert application.status_line()[0] == "No changes"
        assert not any(name.startswith("update") for name, _args in client.calls)

        # Empty titles are rejected on the status line.
        application.handle_key(Key("e", "e"))
        application.handle_key(Key("C-u"))
        application.handle_key(Key("ENTER"))
        assert application.status_error is True
        assert "Feed title cannot be empty" in application.status_line()[0]
        assert application.prompt is None
        assert screen.rows[screen.list.cursor].title == "Alpha Feed"
    finally:
        cache.close()


def test_edit_feed_renames_moves_category_and_syncs_cache() -> None:
    client = FakeClient()
    application, cache, screen = make_loaded(client)
    try:
        application.handle_key(Key("DOWN"))  # Alpha Feed
        application.handle_key(Key("e", "e"))
        type_text(application, " Renamed")
        application.handle_key(Key("ENTER"))
        assert application.prompt is not None
        assert application.prompt.label == "Category: "
        assert application.status_line()[0] == "Category: All"
        # Replace the pre-filled category with an existing one.
        application.handle_key(Key("C-u"))
        type_text(application, "Tech")
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)

        assert (
            "update_feed",
            (11, {"title": "Alpha Feed Renamed", "category_id": 2}),
        ) in client.calls
        assert application.status_message == "feed updated: Alpha Feed Renamed"
        cached = cache.feed(11)
        assert cached is not None
        assert cached["title"] == "Alpha Feed Renamed"
        assert cached["category"]["id"] == 2
        assert cached["category"]["title"] == "Tech"
        row = screen.rows[screen.list.cursor]
        assert row.kind == "feed" and row.title == "Alpha Feed Renamed"
        assert row.category["id"] == 2
        assert any(
            feed["title"] == "Alpha Feed Renamed"
            and feed["category"]["id"] == 2
            for feed in screen.feeds
        )
    finally:
        cache.close()


def test_edit_feed_creates_new_category_and_rolls_back_on_update_failure() -> None:
    client = FakeClient()
    client.fail_update_feed = True
    application, cache, _screen = make_loaded(client)
    try:
        application.handle_key(Key("DOWN"))
        application.handle_key(Key("e", "e"))
        type_text(application, " Changed")
        application.handle_key(Key("ENTER"))
        application.handle_key(Key("C-u"))
        type_text(application, "Brand New")
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)

        assert application.status_error is True
        assert "Update feed failed" in application.status_line()[0]
        assert "update rejected" in application.status_line()[0]
        assert ("create_category", "Brand New") in client.calls
        assert ("delete_category", 3) in client.calls
        assert all(c["title"] != "Brand New" for c in cache.categories())
        assert cache.feed(11)["title"] == "Alpha Feed"
    finally:
        cache.close()


def test_edit_feed_validation_and_update_error() -> None:
    client = FakeClient()
    application, cache, _screen = make_loaded(client)
    try:
        application.handle_key(Key("DOWN"))
        client.fail_update_feed = True
        application.handle_key(Key("e", "e"))
        type_text(application, " X")
        application.handle_key(Key("ENTER"))
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert application.status_error is True
        assert "Update feed failed" in application.status_line()[0]
        assert cache.feed(11)["title"] == "Alpha Feed"
    finally:
        cache.close()


def test_rename_category_via_e_prefilled_validation_and_error() -> None:
    client = FakeClient()
    application, cache, screen = make_loaded(client)
    try:
        application.handle_key(Key("2", "2"))  # Tech category row
        assert screen.rows[screen.list.cursor].title == "Tech"
        application.handle_key(Key("e", "e"))
        assert application.prompt is not None
        assert application.prompt.label == "Category name: "
        assert application.status_line()[0] == "Category name: Tech"
        application.handle_key(Key("ESC"))
        assert application.prompt is None
        assert not any(name == "update_category" for name, _args in client.calls)

        application.handle_key(Key("e", "e"))
        application.handle_key(Key("ENTER"))
        assert application.status_line()[0] == "No changes"

        application.handle_key(Key("e", "e"))
        application.handle_key(Key("C-u"))
        application.handle_key(Key("ENTER"))
        assert application.status_error is True
        assert "Category name cannot be empty" in application.status_line()[0]

        application.handle_key(Key("e", "e"))
        type_text(application, " Renamed")
        assert application.status_line()[0] == "Category name: Tech Renamed"
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert (
            "update_category",
            (2, "Tech Renamed", None),
        ) in client.calls
        assert application.status_message == "category renamed: Tech Renamed"
        assert cache.categories()[1]["title"] == "Tech Renamed"
        assert cache.feeds()[2]["category"]["title"] == "Tech Renamed"
        assert screen.rows[3].title == "Tech Renamed"
    finally:
        cache.close()

    failing = FakeClient()
    failing.fail_update_category = True
    application2, cache2, _screen2 = make_loaded(failing)
    try:
        application2.handle_key(Key("2", "2"))
        application2.handle_key(Key("e", "e"))
        type_text(application2, " Renamed")
        application2.handle_key(Key("ENTER"))
        assert application2.wait_for_background(2.0)
        assert application2.status_error is True
        assert "Rename category failed" in application2.status_line()[0]
        assert cache2.categories()[1]["title"] == "Tech"
    finally:
        cache2.close()


def test_delete_feed_confirmation_cache_forget_and_failure_keeps_cache() -> None:
    client = FakeClient()
    config = Config(behaviour=BehaviourConfig(confirm_catchup=False))
    application, cache, screen = make_loaded(client, config)
    try:
        cache.store_entry(
            {
                "id": 1101,
                "feed_id": 11,
                "category_id": 1,
                "status": "unread",
                "title": "Entry for deletion",
            }
        )
        cache.pending_add(1101, "status", "read")

        application.handle_key(Key("DOWN"))  # Alpha Feed
        application.handle_key(Key("D", "D"))
        # Deletion always asks for confirmation, regardless of
        # confirm_catchup=false.
        assert application.confirm_state is not None
        assert "Delete feed 'Alpha Feed'?" in application.status_line()[0]
        assert application.status_line()[0].endswith("[y/N]")
        application.handle_key(Key("n", "n"))
        assert application.confirm_state is None
        assert application.status_message == "Cancelled"
        assert not any(name == "delete_feed" for name, _args in client.calls)

        application.handle_key(Key("D", "D"))
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("delete_feed", 11) in client.calls
        assert application.status_message == "feed deleted: Alpha Feed"
        assert all(feed["id"] != 11 for feed in screen.feeds)
        assert cache.feed(11) is None
        assert cache.entries(feed_id=11) == []
        assert cache.pending_count() == 0
        assert cache.feed(12) is not None
        assert screen.header_text().startswith("miniread — 2 feeds")
    finally:
        cache.close()

    failing = FakeClient()
    failing.fail_delete_feed = True
    application2, cache2, screen2 = make_loaded(failing)
    try:
        cache2.store_entry(
            {
                "id": 1102,
                "feed_id": 11,
                "category_id": 1,
                "status": "unread",
                "title": "Entry kept on failure",
            }
        )
        application2.handle_key(Key("DOWN"))
        application2.handle_key(Key("D", "D"))
        application2.handle_key(Key("y", "y"))
        assert application2.wait_for_background(2.0)
        assert application2.status_error is True
        assert "Delete feed failed" in application2.status_line()[0]
        assert "delete rejected" in application2.status_line()[0]
        assert cache2.feed(11) is not None
        assert [entry["id"] for entry in cache2.entries(feed_id=11)] == [1102]
        assert any(feed["id"] == 11 for feed in screen2.feeds)
    finally:
        cache2.close()


def test_delete_category_refuses_non_empty_and_deletes_empty_only() -> None:
    client = FakeClient()
    client.categories_data.append(
        {"id": 3, "title": "Empty", "hide_globally": False}
    )
    config = Config(behaviour=BehaviourConfig(confirm_catchup=False))
    application, cache, screen = make_loaded(client, config)
    try:
        assert screen.rows[screen.list.cursor].title == "All"
        application.handle_key(Key("D", "D"))
        assert application.status_error is True
        assert (
            "Category 'All' still has 2 feed(s) — move or delete them first"
            in application.status_line()[0]
        )
        assert application.confirm_state is None
        assert not any(
            name == "delete_category" for name, _args in client.calls
        )
        assert len(client.feeds_data) == 3
        assert len(cache.feeds()) == 3

        application.handle_key(Key("2", "2"))  # Empty (alphabetical order)
        assert screen.rows[screen.list.cursor].title == "Empty"
        application.handle_key(Key("D", "D"))
        assert application.confirm_state is not None
        assert "Delete category 'Empty'?" in application.status_line()[0]
        assert application.status_line()[0].endswith("[y/N]")
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("delete_category", 3) in client.calls
        assert application.status_message == "category deleted: Empty"
        assert all(category["title"] != "Empty" for category in cache.categories())
        assert all(row.title != "Empty" for row in screen.rows)
        assert len(cache.feeds()) == 3
    finally:
        cache.close()

    failing = FakeClient()
    failing.fail_delete_category = True
    failing.categories_data.append(
        {"id": 3, "title": "Empty", "hide_globally": False}
    )
    application2, cache2, _screen2 = make_loaded(failing)
    try:
        application2.handle_key(Key("2", "2"))
        application2.handle_key(Key("D", "D"))
        application2.handle_key(Key("y", "y"))
        assert application2.wait_for_background(2.0)
        assert application2.status_error is True
        assert "Delete category failed" in application2.status_line()[0]
        assert any(c["title"] == "Empty" for c in cache2.categories())
    finally:
        cache2.close()


def test_create_category_validation_sync_and_failure() -> None:
    client = FakeClient()
    application, cache, screen = make_loaded(client)
    try:
        application.handle_key(Key("A", "A"))
        assert application.prompt is not None
        assert application.prompt.label == "Category name: "
        application.handle_key(Key("ENTER"))
        assert application.status_error is True
        assert "Category name cannot be empty" in application.status_line()[0]
        assert not any(name == "create_category" for name, _args in client.calls)

        application.handle_key(Key("A", "A"))
        type_text(application, "M8 Test Category")
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert ("create_category", "M8 Test Category") in client.calls
        assert application.status_message == "category created: M8 Test Category"
        assert any(
            category["title"] == "M8 Test Category"
            for category in cache.categories()
        )
        assert any(row.title == "M8 Test Category" for row in screen.rows)
        application.handle_key(Key("2", "2"))
        assert screen.rows[screen.list.cursor].title == "M8 Test Category"
    finally:
        cache.close()

    failing = FakeClient()
    failing.fail_create_category = True
    application2, cache2, screen2 = make_loaded(failing)
    try:
        application2.handle_key(Key("A", "A"))
        type_text(application2, "Broken Category")
        application2.handle_key(Key("ENTER"))
        assert application2.wait_for_background(2.0)
        assert application2.status_error is True
        assert "Create category failed" in application2.status_line()[0]
        assert all(
            c["title"] != "Broken Category" for c in cache2.categories()
        )
        assert all(row.title != "Broken Category" for row in screen2.rows)
    finally:
        cache2.close()


def test_export_opml_default_custom_path_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    client = FakeClient()
    application, cache, _screen = make_loaded(client)
    try:
        application.handle_key(Key("x", "x"))
        assert application.prompt is not None
        assert application.prompt.label == "Export OPML to: "
        assert application.status_line()[0] == "Export OPML to: ~/miniread.opml"
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        default_path = home / "miniread.opml"
        assert default_path.exists()
        assert default_path.read_text(encoding="utf-8") == client.opml_xml
        assert ("export_opml", None) in client.calls
        assert application.status_error is False
        assert "OPML exported to" in application.status_line()[0]
        assert str(default_path) in application.status_line()[0]

        custom = tmp_path / "nested" / "feeds.opml"
        application.handle_key(Key("x", "x"))
        application.handle_key(Key("C-u"))
        type_text(application, str(custom))
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert custom.read_text(encoding="utf-8") == client.opml_xml
        assert str(custom) in application.status_line()[0]

        # Empty path cancels without writing or calling the server.
        before_calls = len(client.calls)
        application.handle_key(Key("x", "x"))
        application.handle_key(Key("C-u"))
        application.handle_key(Key("ENTER"))
        assert application.status_line()[0] == "Export cancelled"
        assert len(client.calls) == before_calls

        # Server/export failure is reported and leaves prior files intact.
        client.fail_export = True
        original = default_path.read_text(encoding="utf-8")
        application.handle_key(Key("x", "x"))
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert application.status_error is True
        assert "OPML export failed" in application.status_line()[0]
        assert "export failed" in application.status_line()[0]
        assert default_path.read_text(encoding="utf-8") == original

        # Filesystem errors are reported on the status line too.
        client.fail_export = False
        application.handle_key(Key("x", "x"))
        application.handle_key(Key("C-u"))
        type_text(application, str(tmp_path))  # a directory, not a file
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert application.status_error is True
        assert "OPML export failed" in application.status_line()[0]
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
        application.handle_key(Key("L", "L"))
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


def test_feedlist_prev_unread_top_bottom_and_sorting() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        application.handle_key(Key("SPACE", " "))  # Expand All
        # n moves to the next unread feed, p moves back to the previous one.
        application.handle_key(Key("n", "n"))
        assert screen.rows[screen.list.cursor].title == "Alpha Feed"
        application.handle_key(Key("n", "n"))
        assert screen.rows[screen.list.cursor].title == "Beta Feed"
        application.handle_key(Key("p", "p"))
        assert screen.rows[screen.list.cursor].title == "Alpha Feed"
        application.handle_key(Key("p", "p"))
        assert screen.rows[screen.list.cursor].title == "Beta Feed"

        # o cycles title -> unread -> checked_at; S reverses direction.
        assert screen.order == "title"
        application.handle_key(Key("o", "o"))
        assert screen.order == "unread"
        assert screen.direction == "desc"
        # In the All category Alpha (5 unread) sorts before Beta (3 unread).
        titles = [
            row.title
            for row in screen.rows
            if row.kind == "feed" and row.category["id"] == 1
        ]
        assert titles == ["Alpha Feed", "Beta Feed"]
        application.handle_key(Key("S", "S"))
        assert screen.direction == "asc"
        titles = [
            row.title
            for row in screen.rows
            if row.kind == "feed" and row.category["id"] == 1
        ]
        assert titles == ["Beta Feed", "Alpha Feed"]
        application.handle_key(Key("o", "o"))
        assert screen.order == "checked_at"
        assert screen.direction == "desc"
        titles = [
            row.title
            for row in screen.rows
            if row.kind == "feed" and row.category["id"] == 1
        ]
        assert titles == ["Alpha Feed", "Beta Feed"]
        # :sort changes the order explicitly.
        application.execute_command("sort title asc")
        assert screen.order == "title"
        assert screen.direction == "asc"
    finally:
        cache.close()


def test_feedlist_categories_follow_sort_order_and_jump_numbering() -> None:
    client = FakeClient()
    client.categories_data = [
        {"id": 1, "title": "Zeta"},
        {"id": 2, "title": "Alpha"},
    ]
    for feed in client.feeds_data:
        category = client._category_by_id(feed["category"]["id"])
        if category is not None:
            feed["category"] = {"id": category["id"], "title": category["title"]}
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        # Default title asc: Alpha (empty) before Zeta (8 unread).
        assert [row.title for row in screen.rows] == ["Alpha", "Zeta"]

        # unread desc orders by aggregate category unread counts even
        # while every category is collapsed: Zeta (8), Alpha (0).
        application.execute_command("sort unread desc")
        assert [row.title for row in screen.rows] == ["Zeta", "Alpha"]
        application.handle_key(Key("1", "1"))
        assert screen.rows[screen.list.cursor].title == "Zeta"
        application.handle_key(Key("2", "2"))
        assert screen.rows[screen.list.cursor].title == "Alpha"

        # Reversing direction reverses category rows and jump numbering.
        application.handle_key(Key("S", "S"))
        assert screen.direction == "asc"
        assert [row.title for row in screen.rows] == ["Alpha", "Zeta"]
        application.handle_key(Key("1", "1"))
        assert screen.rows[screen.list.cursor].title == "Alpha"

        # checked_at uses each category's latest feed check time.
        application.execute_command("sort checked_at desc")
        assert [row.title for row in screen.rows] == ["Zeta", "Alpha"]
        application.handle_key(Key("1", "1"))
        application.handle_key(Key("SPACE", " "))
        assert [
            row.title
            for row in screen.rows
            if row.kind == "feed" and row.category["id"] == 1
        ] == ["Alpha Feed", "Beta Feed"]
    finally:
        cache.close()


def test_import_opml_via_key_and_command(tmp_path: Path) -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        opml = tmp_path / "feeds.opml"
        opml.write_text(client.opml_xml, encoding="utf-8")
        application.handle_key(Key("i", "i"))
        assert application.prompt is not None
        assert application.prompt.label == "Import OPML from: "
        application.handle_key(Key("C-u"))
        type_text(application, str(opml))
        application.handle_key(Key("ENTER"))
        assert application.wait_for_background(2.0)
        assert any(
            name == "import_opml" and value == client.opml_xml
            for name, value in client.calls
        )
        assert "OPML imported from" in application.status_line()[0]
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


def test_feedlist_bindings_mark_unread_and_collapse_wording() -> None:
    bindings = {b.action: b for b in FeedListScreen.default_bindings}
    assert bindings["mark_unread"].keys == ("U",)
    assert "selected feed or category" in bindings["mark_unread"].description
    assert "on a feed" in bindings["toggle_collapse"].description
    assert "parent" in bindings["toggle_collapse"].description
    assert "cursor" in bindings["toggle_collapse"].description


def test_catchup_keyword_validates_selected_row_kind_and_named_agreement() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        application.handle_key(Key("SPACE", " "))  # Expand All
        application.handle_key(Key("DOWN"))
        assert screen.rows[screen.list.cursor].title == "Alpha Feed"
        client.calls.clear()

        # `:catchup category` on a feed row is rejected without an API call.
        application.execute_command("catchup category")
        assert application.status_error is True
        assert "catchup: select a category" in application.status_line()[0]
        assert application.confirm_state is None
        assert not any(
            name in ("mark_feed_read", "mark_category_read")
            for name, _args in client.calls
        )

        # `:catchup feed` on a feed row selects the whole feed.
        application.execute_command("catchup feed")
        assert application.confirm_state is not None
        assert "Catch up feed 'Alpha Feed'" in application.status_line()[0]
        application.handle_key(Key("n", "n"))

        # Arrow up to the All category row; `:catchup feed` is rejected.
        application.handle_key(Key("UP"))
        assert screen.rows[screen.list.cursor].title == "All"
        application.execute_command("catchup feed")
        assert application.status_error is True
        assert "catchup: select a feed" in application.status_line()[0]
        assert application.confirm_state is None
        assert not any(
            name in ("mark_feed_read", "mark_category_read")
            for name, _args in client.calls
        )

        # `:catchup category` on a category row selects the whole category.
        application.execute_command("catchup category")
        assert application.confirm_state is not None
        assert "Catch up category 'All'" in application.status_line()[0]
        application.handle_key(Key("n", "n"))

        # Named feed and category commands agree with keyword commands.
        client.calls.clear()
        application.execute_command("catchup 11")
        assert application.confirm_state is not None
        assert "Catch up feed 'Alpha Feed'" in application.status_line()[0]
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("mark_feed_read", 11) in client.calls
        assert ("mark_category_read", 11) not in client.calls

        client.calls.clear()
        application.execute_command("catchup Tech")
        assert application.confirm_state is not None
        assert "Catch up category 'Tech'" in application.status_line()[0]
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("mark_category_read", 2) in client.calls
        assert not any(name == "mark_feed_read" for name, _args in client.calls)
    finally:
        cache.close()


def test_feedlist_sort_aliases_and_omitted_direction_defaults() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        client.calls.clear()

        application.execute_command("sort unread")
        assert screen.order == "unread"
        assert screen.direction == "desc"
        application.handle_key(Key("S", "S"))
        assert screen.direction == "asc"
        # An omitted direction resets to the order's default, not the old one.
        application.execute_command("sort unread")
        assert screen.order == "unread"
        assert screen.direction == "desc"

        for alias in ("checked", "age", "updated_at", "updated"):
            application.execute_command(f"sort {alias} asc")
            assert screen.order == "checked_at"
            assert screen.direction == "asc"
        application.execute_command("sort checked_at")
        assert screen.order == "checked_at"
        assert screen.direction == "desc"

        for alias in ("title", "name", "feed"):
            application.execute_command(f"sort {alias}")
            assert screen.order == "title"
            assert screen.direction == "asc"

        application.execute_command("sort")
        assert application.status_error is True
        assert "sort: expected ORDER [asc|desc]" in application.status_line()[0]
        application.execute_command("sort nope")
        assert application.status_error is True
        assert "sort: invalid order 'nope'" in application.status_line()[0]
        application.execute_command("sort title sideways")
        assert application.status_error is True
        assert "sort: invalid direction 'sideways'" in application.status_line()[0]
    finally:
        cache.close()


def test_mark_unread_feed_confirmation_batches_and_cache() -> None:
    client = FakeClient()
    client.unreads["11"] = 0
    for index in range(1005):
        client.add_entry(11000 + index, 11, status="read")
    application, cache = make_app(client)
    try:
        for index in range(1005):
            cache.store_entry(
                {
                    "id": 11000 + index,
                    "feed_id": 11,
                    "category_id": 1,
                    "status": "read",
                    "title": f"Read entry {index}",
                }
            )
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        application.handle_key(Key("SPACE", " "))  # Expand All
        application.handle_key(Key("DOWN"))
        assert screen.rows[screen.list.cursor].title == "Alpha Feed"
        client.calls.clear()

        application.handle_key(Key("U", "U"))
        assert application.confirm_state is not None
        assert (
            "Mark all entries in feed 'Alpha Feed' unread?"
            in application.status_line()[0]
        )
        assert application.status_line()[0].endswith("[y/N]")
        assert not any(
            name in ("feed_entries", "set_entries_status")
            for name, _args in client.calls
        )
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)

        page_calls = [
            args for name, args in client.calls if name == "feed_entries"
        ]
        assert page_calls == [
            (11, {"status": "read", "limit": 1000, "offset": 0}),
            (11, {"status": "read", "limit": 1000, "offset": 1000}),
        ]
        status_calls = [
            args
            for name, args in client.calls
            if name == "set_entries_status"
        ]
        assert [len(ids) for ids, _status in status_calls] == [1000, 5]
        assert all(status == "unread" for _ids, status in status_calls)
        assert all(
            entry["status"] == "unread" for entry in client.entries.values()
        )
        assert cache.entries(feed_id=11, status="read") == []
        assert len(cache.entries(feed_id=11, status="unread")) == 1005
        assert screen.feed_unread.get(11) == 1005
        assert (
            application.status_message
            == "Marked 1005 entries unread in Alpha Feed"
        )
    finally:
        cache.close()


def test_mark_unread_category_confirmation_and_empty_case() -> None:
    client = FakeClient()
    client.unreads["13"] = 0
    for index in range(3):
        client.add_entry(13000 + index, 13, status="read")
    application, cache = make_app(client)
    try:
        for index in range(3):
            cache.store_entry(
                {
                    "id": 13000 + index,
                    "feed_id": 13,
                    "category_id": 2,
                    "status": "read",
                    "title": f"Tech read {index}",
                }
            )
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        application.handle_key(Key("2", "2"))  # Tech category row
        assert screen.rows[screen.list.cursor].title == "Tech"
        client.calls.clear()

        application.handle_key(Key("U", "U"))
        assert application.confirm_state is not None
        assert (
            "Mark all entries in category 'Tech' unread?"
            in application.status_line()[0]
        )
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)

        page_calls = [
            args for name, args in client.calls if name == "category_entries"
        ]
        assert page_calls == [(2, {"status": "read", "limit": 1000, "offset": 0})]
        status_calls = [
            args
            for name, args in client.calls
            if name == "set_entries_status"
        ]
        assert len(status_calls) == 1
        ids, status = status_calls[0]
        assert sorted(ids) == [13000, 13001, 13002]
        assert status == "unread"
        assert all(
            cache.entry(entry_id)["status"] == "unread"
            for entry_id in (13000, 13001, 13002)
        )
        assert screen.feed_unread.get(13) == 3
        assert application.status_message == "Marked 3 entries unread in Tech"

        # Feed with no read entries reports a no-op and skips batch updates.
        application.handle_key(Key("1", "1"))
        application.handle_key(Key("SPACE", " "))
        application.handle_key(Key("DOWN"))
        assert screen.rows[screen.list.cursor].title == "Alpha Feed"
        client.calls.clear()
        application.handle_key(Key("U", "U"))
        assert application.confirm_state is not None
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert not any(
            name == "set_entries_status" for name, _args in client.calls
        )
        assert application.status_message == "No read entries in Alpha Feed"
    finally:
        cache.close()


def test_mark_unread_respects_confirm_catchup_false() -> None:
    client = FakeClient()
    client.unreads["11"] = 0
    client.add_entry(1100, 11, status="read")
    config = Config(behaviour=BehaviourConfig(confirm_catchup=False))
    application, cache = make_app(client, config)
    try:
        cache.store_entry(
            {
                "id": 1100,
                "feed_id": 11,
                "category_id": 1,
                "status": "read",
                "title": "Read one",
            }
        )
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        application.handle_key(Key("SPACE", " "))
        application.handle_key(Key("DOWN"))
        application.handle_key(Key("U", "U"))
        assert application.confirm_state is None
        assert application.wait_for_background(2.0)
        assert any(
            name == "set_entries_status" for name, _args in client.calls
        )
        assert screen.feed_unread.get(11) == 1
        assert application.status_message == "Marked 1 entries unread in Alpha Feed"
    finally:
        cache.close()


def test_uncategorized_placeholder_guards_catchup_rename_and_mark_unread() -> None:
    client = FakeClient()
    client.categories_data = [{"id": 1, "title": "All"}]
    client.feeds_data = [
        {
            "id": 21,
            "title": "Orphan Feed",
            "category_id": None,
            "checked_at": "2026-12-19T11:00:00Z",
            "parsing_error_count": 0,
            "parsing_error_message": "",
        }
    ]
    client.unreads = {"21": 2}
    application, cache = make_app(client)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        assert [row.title for row in screen.rows] == ["All", "Uncategorized"]
        application.handle_key(Key("DOWN"))
        selected = screen.rows[screen.list.cursor]
        assert selected.kind == "category"
        assert selected.category.get("id") is None
        client.calls.clear()

        application.handle_key(Key("c", "c"))
        assert application.status_error is True
        assert (
            "Cannot catch up an uncategorized placeholder"
            in application.status_line()[0]
        )
        assert application.confirm_state is None

        application.execute_command("catchup category")
        assert application.status_error is True
        assert (
            "Cannot catch up an uncategorized placeholder"
            in application.status_line()[0]
        )
        assert application.confirm_state is None

        application.execute_command("catchup Uncategorized")
        assert application.status_error is True
        assert (
            "Cannot catch up an uncategorized placeholder"
            in application.status_line()[0]
        )
        assert application.confirm_state is None

        application.handle_key(Key("e", "e"))
        assert application.status_error is True
        assert (
            "Cannot rename an uncategorized placeholder"
            in application.status_line()[0]
        )
        assert application.prompt is None

        application.handle_key(Key("U", "U"))
        assert application.status_error is True
        assert (
            "Cannot mark an uncategorized placeholder unread"
            in application.status_line()[0]
        )
        assert application.confirm_state is None

        forbidden = {
            "mark_feed_read",
            "mark_category_read",
            "mark_user_as_read",
            "update_category",
            "update_feed",
            "set_entries_status",
            "feed_entries",
            "category_entries",
        }
        assert [
            call for call in client.calls if call[0] in forbidden
        ] == []
    finally:
        cache.close()


def test_jump_category_respects_non_digit_keybinding_overrides() -> None:
    client = FakeClient()
    config = Config(keybindings={"feedlist.jump_category": ["z", "Z"]})
    application, cache = make_app(client, config)
    try:
        screen = FeedListScreen(application)
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        assert screen.rows[screen.list.cursor].title == "All"
        application.handle_key(Key("Z", "Z"))
        assert screen.rows[screen.list.cursor].title == "Tech"
        application.handle_key(Key("z", "z"))
        assert screen.rows[screen.list.cursor].title == "All"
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
