"""Unit tests for the minimal M5 entry list screen."""

from __future__ import annotations

from typing import Any

import pytest

from miniread.app import App
from miniread.cache import Cache
from miniread.config import Config
from miniread.http import NetworkError
from miniread.tui.input import Key
from miniread.ui.entrylist import (
    EntryListScreen,
    EntrySource,
    entry_flag,
    format_entry_row,
)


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


def make_entry(entry_id: int, *, status: str = "unread", starred: bool = False, feed_id: int = 11, title: str | None = None) -> dict[str, Any]:
    return {
        "id": entry_id,
        "feed_id": feed_id,
        "status": status,
        "starred": starred,
        "title": title or f"Entry {entry_id}",
        "url": f"https://example.com/{entry_id}",
        "published_at": "2026-12-18T12:00:00Z",
        "created_at": "2026-12-18T12:00:00Z",
        "feed": {
            "id": feed_id,
            "title": f"Feed {feed_id}",
            "category": {"id": 1, "title": "All"},
        },
    }


class FakeClient:
    def __init__(self, entries: list[dict[str, Any]] | None = None, total: int | None = None) -> None:
        self.entries_data = list(entries) if entries is not None else [make_entry(1), make_entry(2)]
        self.total = len(self.entries_data) if total is None else total
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail = False
        self.raise_value_error = False

    def _respond(self) -> dict[str, Any]:
        if self.fail:
            raise NetworkError("offline")
        if self.raise_value_error:
            raise ValueError("bad payload")
        return {"total": self.total, "entries": [dict(e) for e in self.entries_data]}

    def feed_entries(self, feed_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("feed_entries", {"feed_id": feed_id, **kwargs}))
        return self._respond()

    def category_entries(self, category_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("category_entries", {"category_id": category_id, **kwargs}))
        return self._respond()

    def entries(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("entries", dict(kwargs)))
        return self._respond()


def make_app(client: FakeClient | None = None, config: Config | None = None) -> tuple[App, Cache]:
    cache = Cache(":memory:")
    application = App(config or Config(), client or FakeClient(), cache)
    return application, cache


def test_entry_flag_precedence_and_row_formatting() -> None:
    assert entry_flag({"status": "unread"}) == "N"
    assert entry_flag({"status": "read"}) == "-"
    assert entry_flag({"status": "read", "starred": True}) == "*"
    assert entry_flag({"status": "unread", "starred": True}) == "*"

    row = format_entry_row(make_entry(7, starred=True, title="A starred article"), 100)
    assert row.text.startswith("*  Feed 11")
    assert len(row.text) <= 100
    assert "A starred article" in row.text
    row_read = format_entry_row(make_entry(8, status="read", title="Read"), 80)
    assert row_read.text.startswith("-  Feed 11")
    row_unread = format_entry_row(make_entry(9, title="Unread"), 80)
    assert row_unread.text.startswith("N  Feed 11")


def test_entry_source_helpers() -> None:
    feed = {"id": 11, "title": "Alpha"}
    category = {"id": 2, "title": "Tech"}
    assert EntrySource.feed_source(feed, category).kind == "feed"
    assert EntrySource.feed_source(feed, category).title == "Alpha"
    assert EntrySource.category_source(category).title == "Tech"
    assert EntrySource.all_source().kind == "all"
    assert EntrySource.search_source("foo").search == "foo"
    assert EntrySource.search_source("foo").title == "Search: foo"


def test_loads_cache_then_server_and_unwraps_entry_page() -> None:
    client = FakeClient([make_entry(1, title="Fresh"), make_entry(2, title="Fresh 2")], total=12)
    application, cache = make_app(client)
    try:
        cache.store_entry(make_entry(99, title="Cached"))
        screen = EntryListScreen(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        frame = FakeFrame()
        application.frame = frame
        application.push_screen(screen)
        # Cache was loaded synchronously.
        assert [e["id"] for e in screen.entries] == [99]
        assert screen.offline is True
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [1, 2]
        assert screen.total == 12
        assert screen.offline is False
        call_name, kwargs = client.calls[0]
        assert call_name == "feed_entries"
        assert kwargs["feed_id"] == 11
        assert kwargs["status"] == "unread"
        assert kwargs["limit"] == application.config.reading.entry_page_size
        assert kwargs["order"] == "published_at"
        assert kwargs["direction"] == "desc"
        # Server page stored into the cache.
        assert cache.entry(1) is not None
        application.render()
        assert frame.header.startswith("Alpha — unread — 1/12 — published_at desc")
        assert "(cached)" not in frame.header
        texts = [row.text for row in screen.list.items]
        assert any("Fresh" in text and text.startswith("N") for text in texts)
        assert "Loaded 2 entries from Alpha" in frame.status
    finally:
        cache.close()


def test_header_marks_cached_and_no_entries_message() -> None:
    client = FakeClient([])
    application, cache = make_app(client)
    try:
        cache.store_entry(make_entry(99, title="Cached"))
        screen = EntryListScreen(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        frame = FakeFrame()
        application.frame = frame
        application.push_screen(screen)
        application.render()
        assert "(cached)" in frame.header
        application.wait_for_background(2.0)
        application.clear_status()
        application.render()
        assert "0/0" in frame.header
        assert "(cached)" not in frame.header
        assert "No entries" in frame.status
    finally:
        cache.close()


def test_navigation_page_refresh_open_stub_and_back() -> None:
    entries = [make_entry(i, title=f"Item {i}") for i in range(1, 21)]
    client = FakeClient(entries, total=20)
    application, cache = make_app(client)
    try:
        feed_screen = EntryListScreen(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        application.push_screen(feed_screen)
        screen = EntryListScreen(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        # Cursor movement is clamped and preserve selection.
        application.handle_key(Key("UP"))
        assert screen.list.cursor == 0
        application.handle_key(Key("DOWN"))
        application.handle_key(Key("j", "j"))
        assert screen.list.cursor == 2
        application.handle_key(Key("k", "k"))
        assert screen.list.cursor == 1
        screen.list.ensure_visible(5)
        application.handle_key(Key("PGDN"))
        assert screen.list.cursor == 6
        application.handle_key(Key("PGUP"))
        assert screen.list.cursor == 1
        application.handle_key(Key("END"))
        assert screen.list.cursor == 19
        application.handle_key(Key("HOME"))
        assert screen.list.cursor == 0

        # R reloads from server.
        client.entries_data = [make_entry(5, title="Updated")]
        client.total = 1
        application.handle_key(Key("R", "R"))
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [5]

        # ENTER is a documented M7 stub.
        application.handle_key(Key("ENTER"))
        assert "M7" in application.status_line()[0]

        # :refresh works; :catchup documents M6.
        application.execute_command("refresh")
        assert application.wait_for_background(2.0)
        application.execute_command("catchup")
        assert "M6" in application.status_line()[0]
        assert application.status_error is True

        # q returns to the previous screen (the feed list stand-in here).
        application.handle_key(Key("q", "q"))
        assert application.current is feed_screen
    finally:
        cache.close()


def test_server_failure_keeps_cache_and_sets_error_status() -> None:
    client = FakeClient()
    client.fail = True
    application, cache = make_app(client)
    try:
        cache.store_entry(make_entry(99, title="Cached"))
        screen = EntryListScreen(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [99]
        assert screen.offline is True
        assert application.status_error is True
        assert "Working from cache" in application.status_line()[0]
    finally:
        cache.close()


def test_server_failure_without_cache_sets_error_status() -> None:
    client = FakeClient()
    client.fail = True
    application, cache = make_app(client)
    try:
        screen = EntryListScreen(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        assert screen.entries == []
        assert "Could not load entries" in application.status_line()[0]
        assert application.status_error is True
    finally:
        cache.close()


def test_malformed_server_page_is_reported() -> None:
    client = FakeClient()
    client.raise_value_error = True
    application, cache = make_app(client)
    try:
        screen = EntryListScreen(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        assert application.status_error is True
        assert "bad payload" in application.status_line()[0]
    finally:
        cache.close()


def test_category_all_and_search_sources_use_expected_api() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        category = EntryListScreen(application, EntrySource.category_source({"id": 2, "title": "Tech"}))
        application.push_screen(category)
        application.wait_for_background(2.0)
        assert client.calls[-1][0] == "category_entries"
        assert client.calls[-1][1]["category_id"] == 2

        all_entries = EntryListScreen(application, EntrySource.all_source())
        application.push_screen(all_entries)
        application.wait_for_background(2.0)
        assert client.calls[-1][0] == "entries"

        search = EntryListScreen(application, EntrySource.search_source("python"))
        application.push_screen(search)
        application.wait_for_background(2.0)
        name, kwargs = client.calls[-1]
        assert name == "entries"
        assert kwargs["search"] == "python"
    finally:
        cache.close()


def test_entrylist_with_dict_source_and_resize() -> None:
    client = FakeClient()
    application, cache = make_app(client)
    try:
        screen = EntryListScreen(application, {"id": 11, "title": "Alpha"})
        assert screen.source.kind == "feed"
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        frame = FakeFrame(cols=60)
        application.frame = frame
        application.term = FakeTerminal()
        application.render()
        frame.cols = 40
        application.handle_key(Key("RESIZE"))
        application.render()
        assert all(len(row.text) <= 40 for row in screen.list.items)
    finally:
        cache.close()
