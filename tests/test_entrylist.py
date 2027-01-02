"""Unit tests for the M6 entry list screen (views, sorting, marks, offline)."""

from __future__ import annotations

import shlex
import subprocess
from typing import Any

import pytest

from miniread.app import App
from miniread.cache import Cache
from miniread.config import Config, ReadingConfig
from miniread.http import ApiError, NetworkError
from miniread.tui.draw import display_width
from miniread.tui.input import Key
from miniread.ui import entrylist as entrylist_module
from miniread.ui.entrylist import (
    EntryListScreen,
    EntrySource,
    build_browser_command,
    entry_flag,
    format_entry_row,
    spawn_browser,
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


def make_feed(feed_id: int = 11, title: str | None = None, category_id: int = 1, category_title: str = "All") -> dict[str, Any]:
    return {
        "id": feed_id,
        "title": title or f"Feed {feed_id}",
        "category": {"id": category_id, "title": category_title},
    }


def make_entry(
    entry_id: int,
    *,
    status: str = "unread",
    starred: bool = False,
    feed_id: int = 11,
    title: str | None = None,
    url: str | None = None,
    published_at: str | None = None,
    feed_title: str | None = None,
    category_id: int = 1,
    category_title: str = "All",
) -> dict[str, Any]:
    feed = make_feed(feed_id, feed_title, category_id, category_title)
    return {
        "id": entry_id,
        "feed_id": feed_id,
        "category_id": category_id,
        "status": status,
        "starred": starred,
        "title": title or f"Entry {entry_id}",
        "url": url or f"https://example.com/{entry_id}",
        "published_at": published_at or f"2026-12-{28 - (entry_id % 18):02d}T12:00:00Z",
        "created_at": published_at or f"2026-12-{28 - (entry_id % 18):02d}T12:00:00Z",
        "changed_at": published_at or f"2026-12-{28 - (entry_id % 18):02d}T12:00:00Z",
        "content": f"<p>Content {entry_id}</p>",
        "reading_time": 1,
        "feed": feed,
    }


class FakeClient:
    def __init__(self, entries: list[dict[str, Any]] | None = None, total: int | None = None) -> None:
        self.entries_data = list(entries) if entries is not None else [make_entry(1), make_entry(2)]
        self.total_override = total
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_load = False
        self.fail_writes: BaseException | None = None
        self.fetch_result: dict[str, Any] = {"content": "<p>Full scraped content</p>", "reading_time": 3}
        self.saved: list[int] = []
        self.refreshed: list[tuple[str, int | None]] = []

    # -- helpers --------------------------------------------------------
    @staticmethod
    def _entry_category(entry: dict[str, Any]) -> int | None:
        feed = entry.get("feed")
        if isinstance(feed, dict):
            category = feed.get("category")
            if isinstance(category, dict) and category.get("id") is not None:
                return int(category["id"])
        if entry.get("category_id") is not None:
            return int(entry["category_id"])
        return None

    @staticmethod
    def _entry_feed(entry: dict[str, Any]) -> int | None:
        if entry.get("feed_id") is not None:
            return int(entry["feed_id"])
        feed = entry.get("feed")
        if isinstance(feed, dict) and feed.get("id") is not None:
            return int(feed["id"])
        return None

    def _filter(self, **kwargs: Any) -> dict[str, Any]:
        if self.fail_load:
            raise NetworkError("offline")
        entries = [dict(entry) for entry in self.entries_data]
        feed_id = kwargs.get("feed_id")
        category_id = kwargs.get("category_id")
        status = kwargs.get("status")
        starred = kwargs.get("starred")
        search = kwargs.get("search")
        order = str(kwargs.get("order") or "published_at")
        direction = str(kwargs.get("direction") or "desc")
        limit = kwargs.get("limit")
        offset = int(kwargs.get("offset") or 0)
        if feed_id is not None:
            entries = [e for e in entries if self._entry_feed(e) == int(feed_id)]
        if category_id is not None:
            entries = [e for e in entries if self._entry_category(e) == int(category_id)]
        if status is not None:
            statuses = [status] if isinstance(status, str) else list(status)
            entries = [e for e in entries if e.get("status") in statuses]
        if starred is not None:
            entries = [e for e in entries if bool(e.get("starred")) == bool(starred)]
        if search:
            needle = str(search).casefold()
            entries = [
                e
                for e in entries
                if needle in str(e.get("title") or "").casefold()
                or needle in str(e.get("url") or "").casefold()
            ]

        def sort_key(entry: dict[str, Any]) -> Any:
            if order == "title":
                return str(entry.get("title") or "").casefold()
            if order == "changed_at":
                return str(entry.get("changed_at") or entry.get("published_at") or "")
            if order == "id":
                return int(entry.get("id") or 0)
            return str(entry.get("published_at") or "")

        entries.sort(key=sort_key, reverse=(direction == "desc"))
        total = self.total_override if self.total_override is not None else len(entries)
        if limit is not None:
            entries = entries[offset : offset + int(limit)]
        elif offset:
            entries = entries[offset:]
        return {"total": total, "entries": entries}

    def _entry_ref(self, entry_id: int) -> dict[str, Any]:
        for entry in self.entries_data:
            if int(entry["id"]) == int(entry_id):
                return entry
        raise ApiError(f"entry {entry_id} not found", status=404)

    # -- reads ----------------------------------------------------------
    def feed_entries(self, feed_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("feed_entries", {"feed_id": feed_id, **kwargs}))
        if self.fail_load:
            raise NetworkError("offline")
        return self._filter(feed_id=feed_id, **kwargs)

    def category_entries(self, category_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("category_entries", {"category_id": category_id, **kwargs}))
        if self.fail_load:
            raise NetworkError("offline")
        return self._filter(category_id=category_id, **kwargs)

    def entries(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("entries", dict(kwargs)))
        if self.fail_load:
            raise NetworkError("offline")
        return self._filter(**kwargs)

    def entry(self, entry_id: int) -> dict[str, Any]:
        self.calls.append(("entry", {"entry_id": entry_id}))
        if self.fail_writes is not None:
            raise self.fail_writes
        return dict(self._entry_ref(entry_id))

    # -- writes ---------------------------------------------------------
    def _check_write(self) -> None:
        if self.fail_writes is not None:
            raise self.fail_writes

    def set_entries_status(self, entry_ids: list[int], status: str) -> None:
        self.calls.append(("set_entries_status", {"entry_ids": list(entry_ids), "status": status}))
        self._check_write()
        wanted = {int(entry_id) for entry_id in entry_ids}
        for entry in self.entries_data:
            if int(entry["id"]) in wanted:
                entry["status"] = status

    def toggle_bookmark(self, entry_id: int) -> None:
        self.calls.append(("toggle_bookmark", {"entry_id": entry_id}))
        self._check_write()
        entry = self._entry_ref(entry_id)
        entry["starred"] = not bool(entry.get("starred"))

    def fetch_content(self, entry_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("fetch_content", {"entry_id": entry_id, **kwargs}))
        self._check_write()
        return dict(self.fetch_result)

    def save_entry(self, entry_id: int) -> None:
        self.calls.append(("save_entry", {"entry_id": entry_id}))
        self._check_write()
        self.saved.append(int(entry_id))

    def refresh_feed(self, feed_id: int) -> None:
        self.calls.append(("refresh_feed", {"feed_id": feed_id}))
        self.refreshed.append(("feed", feed_id))
        self._check_write()

    def mark_feed_read(self, feed_id: int) -> None:
        self.calls.append(("mark_feed_read", {"feed_id": feed_id}))
        self._check_write()
        for entry in self.entries_data:
            if self._entry_feed(entry) == int(feed_id):
                entry["status"] = "read"

    def mark_category_read(self, category_id: int) -> None:
        self.calls.append(("mark_category_read", {"category_id": category_id}))
        self._check_write()
        for entry in self.entries_data:
            if self._entry_category(entry) == int(category_id):
                entry["status"] = "read"

    def mark_user_as_read(self, user_id: int) -> None:
        self.calls.append(("mark_user_as_read", {"user_id": user_id}))
        self._check_write()
        for entry in self.entries_data:
            entry["status"] = "read"

    def me(self) -> dict[str, Any]:
        self.calls.append(("me", {}))
        return {"id": 42}

    def refresh_category(self, category_id: int) -> None:
        self.calls.append(("refresh_category", {"category_id": category_id}))
        self.refreshed.append(("category", category_id))
        self._check_write()

    def refresh_all_feeds(self) -> None:
        self.calls.append(("refresh_all_feeds", {}))
        self.refreshed.append(("all", None))
        self._check_write()


def make_app(
    client: FakeClient | None = None,
    config: Config | None = None,
) -> tuple[App, Cache]:
    cache = Cache(":memory:")
    application = App(config or Config(), client or FakeClient(), cache)
    return application, cache


def push_entrylist(
    application: App,
    source: EntrySource,
) -> EntryListScreen:
    screen = EntryListScreen(application, source)
    application.push_screen(screen)
    return screen


# ---------------------------------------------------------------------------
# Rendering / sources


def test_entry_flag_precedence_and_row_formatting_utf8() -> None:
    assert entry_flag({"status": "unread"}) == "N"
    assert entry_flag({"status": "read"}) == "-"
    assert entry_flag({"status": "read", "session_marked": True}) == "-"
    assert entry_flag({"status": "read"}, session_marked=True) == "d"
    assert entry_flag({"status": "read", "starred": True}) == "*"
    assert entry_flag({"status": "unread", "starred": True}) == "*"
    assert entry_flag({"status": "read", "starred": True}, session_marked=True) == "*"
    assert entry_flag({"status": "unread"}, session_marked=True) == "N"

    row = format_entry_row(
        make_entry(7, starred=True, title="A starred article", feed_title="LWN.net"),
        100,
    )
    assert row.text.startswith("*  LWN.net")
    assert "12-21 12:00" in row.text
    assert "A starred article" in row.text
    assert display_width(row.text) <= 100
    assert row.attr != 0
    row_read = format_entry_row(make_entry(8, status="read", title="Read", feed_title="Go Blog"), 80)
    assert row_read.text.startswith("-  Go Blog")
    row_unread = format_entry_row(make_entry(9, title="Unread", feed_title="Ars Technica"), 80)
    assert row_unread.text.startswith("N  Ars Technica")
    row_d = format_entry_row(
        make_entry(10, status="read", title="Marked", feed_title="Feed"),
        80,
        session_marked=True,
    )
    assert row_d.text.startswith("d  Feed")

    # UTF-8 aware clipping never splits a wide character and stays in width.
    wide = make_entry(11, title="한국어 제목이 아주 길게 이어집니다", feed_title="피드 이름도 길다")
    for width in (5, 20, 31, 45):
        text = format_entry_row(wide, width).text
        assert display_width(text) <= width
        assert len(text) <= width  # no surrogate splitting/overrun
    clipped = format_entry_row(wide, 31).text
    assert "한국어" in clipped or display_width(clipped) >= 20
    # Fallback to feed_id when no nested feed title is present.
    bare = {"id": 1, "feed_id": 42, "status": "unread", "title": "Bare"}
    assert format_entry_row(bare, 80).text.startswith("N  42")


def test_entry_source_helpers() -> None:
    feed = {"id": 11, "title": "Alpha"}
    category = {"id": 2, "title": "Tech"}
    assert EntrySource.feed_source(feed, category).kind == "feed"
    assert EntrySource.feed_source(feed, category).title == "Alpha"
    assert EntrySource.feed_source(feed, category).category == category
    assert EntrySource.category_source(category).title == "Tech"
    assert EntrySource.all_source().kind == "all"
    assert EntrySource.search_source("foo").search == "foo"
    assert EntrySource.search_source("foo").title == "Search: foo"


def test_loads_cache_then_server_unwraps_page_and_headers() -> None:
    client = FakeClient([make_entry(1, title="Fresh"), make_entry(2, title="Fresh 2")], total=12)
    application, cache = make_app(client)
    try:
        cache.store_entry(make_entry(99, title="Cached"))
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        frame = FakeFrame()
        application.frame = frame
        # Cache is rendered synchronously first.
        assert [e["id"] for e in screen.entries] == [99]
        assert screen.offline is True
        application.render()
        assert "(cached)" in frame.header
        assert screen.header_text().startswith("Alpha — unread — 1/1 — published_at desc")
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [1, 2]
        assert screen.total == 12
        assert screen.offline is False
        call_name, kwargs = client.calls[0]
        assert call_name == "feed_entries"
        assert kwargs["feed_id"] == 11
        assert kwargs["status"] == "unread"
        assert kwargs["limit"] == application.config.reading.entry_page_size
        assert kwargs["offset"] == 0
        assert kwargs["order"] == "published_at"
        assert kwargs["direction"] == "desc"
        assert cache.entry(1) is not None
        application.render()
        assert frame.header.startswith("Alpha — unread — 1/12 — published_at desc")
        assert "(cached)" not in frame.header
        texts = [row.text for row in screen.list.items]
        assert any("Fresh" in text and text.startswith("N") for text in texts)
        assert "Loaded 2 entries from Alpha" in frame.status
    finally:
        cache.close()


def test_header_cached_empty_and_resize_utf8_clipping() -> None:
    client = FakeClient([])
    application, cache = make_app(client)
    try:
        cache.store_entry(make_entry(99, title="Cached"))
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        frame = FakeFrame()
        application.frame = frame
        application.render()
        assert "(cached)" in frame.header
        assert application.wait_for_background(2.0)
        application.clear_status()
        application.render()
        assert "0/0" in frame.header
        assert "(cached)" not in frame.header
        assert "No entries" in frame.status
    finally:
        cache.close()

    # Resize recomputes UTF-8-aware row widths.
    client = FakeClient([make_entry(1, title="한국어 제목 테스트 " * 3)])
    application, cache = make_app(client)
    try:
        screen = EntryListScreen(application, {"id": 11, "title": "Alpha"})
        assert screen.source.kind == "feed"
        application.push_screen(screen)
        assert application.wait_for_background(2.0)
        frame = FakeFrame(cols=80)
        application.frame = frame
        application.term = FakeTerminal()
        application.render()
        frame.cols = 36
        application.handle_key(Key("RESIZE"))
        application.render()
        assert all(display_width(row.text) <= 36 for row in screen.list.items)
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Views and search


def test_views_tab_starred_search_and_server_params() -> None:
    entries = [
        make_entry(1, status="unread", title="Python news"),
        make_entry(2, status="read", title="Old Python story"),
        make_entry(3, status="unread", starred=True, title="Starred Python"),
        make_entry(4, status="read", starred=True, title="Starred read"),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)
        assert screen.view == "unread"
        assert [e["id"] for e in screen.entries] == [1, 3]
        assert client.calls[-1][1]["status"] == "unread"
        assert screen.header_text().startswith("Alpha — unread —")

        # TAB: unread -> all.
        application.handle_key(Key("TAB", "\t"))
        assert screen.view == "all"
        assert application.wait_for_background(2.0)
        assert client.calls[-1][1]["status"] is None
        assert sorted(e["id"] for e in screen.entries) == [1, 2, 3, 4]
        assert "— all —" in screen.header_text()

        # s: all -> starred only.
        application.handle_key(Key("s", "s"))
        assert screen.view == "starred"
        assert application.wait_for_background(2.0)
        kwargs = client.calls[-1][1]
        assert kwargs["starred"] is True
        assert kwargs["status"] is None
        assert sorted(e["id"] for e in screen.entries) == [3, 4]
        assert "— starred —" in screen.header_text()

        # TAB from starred returns to unread and clears search.
        application.handle_key(Key("TAB", "\t"))
        assert screen.view == "unread"
        assert application.wait_for_background(2.0)
        assert client.calls[-1][1]["status"] == "unread"

        # `/` opens a prompt; searching from unread preserves the filter.
        application.handle_key(Key("/", "/"))
        assert application.prompt is not None
        for char in "python":
            application.handle_key(Key(char, char))
        application.handle_key(Key("ENTER"))
        assert application.prompt is None
        assert screen.view == "search"
        assert screen.search == "python"
        assert screen._search_base_view == "unread"
        assert application.wait_for_background(2.0)
        kwargs = client.calls[-1][1]
        assert kwargs["search"] == "python"
        assert kwargs["status"] == "unread"
        assert "— search: python —" in screen.header_text()
        assert sorted(e["id"] for e in screen.entries) == [1, 3]

        # `:search` while already searching preserves the base view too.
        application.execute_command("search Starred")
        assert screen.view == "search"
        assert screen.search == "Starred"
        assert screen._search_base_view == "unread"
        assert application.wait_for_background(2.0)
        kwargs = client.calls[-1][1]
        assert kwargs["search"] == "Starred"
        assert kwargs["status"] == "unread"
        assert [e["id"] for e in screen.entries] == [3]

        # Empty search cancels without changing the view.
        application.execute_command("search")
        assert application.prompt is not None
        application.handle_key(Key("ENTER"))
        assert application.prompt is None
        assert screen.search == "Starred"
        assert "cancelled" in application.status_line()[0]

        # TAB clears the search and switches back to the unread view.
        application.handle_key(Key("TAB", "\t"))
        assert screen.view == "unread"
        assert screen.search == ""
        assert application.wait_for_background(2.0)
        assert client.calls[-1][1]["status"] == "unread"
        assert client.calls[-1][1]["search"] is None
    finally:
        cache.close()


def test_search_preserves_starred_and_all_view_filters() -> None:
    entries = [
        make_entry(1, status="unread", title="Python one"),
        make_entry(2, status="unread", starred=True, title="Python star"),
        make_entry(3, status="read", starred=True, title="Python read star"),
        make_entry(4, status="read", title="Python read"),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(
            application, EntrySource.feed_source({"id": 11, "title": "Alpha"})
        )
        assert application.wait_for_background(2.0)

        # Search from unread keeps status=unread.
        application.execute_command("search Python")
        assert application.wait_for_background(2.0)
        kwargs = client.calls[-1][1]
        assert kwargs["search"] == "Python"
        assert kwargs["status"] == "unread"
        assert kwargs["starred"] is None
        assert sorted(e["id"] for e in screen.entries) == [1, 2]

        # Switch to starred (clears search), then search keeps starred.
        application.handle_key(Key("s", "s"))
        assert screen.view == "starred"
        assert screen.search == ""
        assert application.wait_for_background(2.0)
        application.execute_command("search Python")
        assert screen.view == "search"
        assert screen._search_base_view == "starred"
        assert application.wait_for_background(2.0)
        kwargs = client.calls[-1][1]
        assert kwargs["search"] == "Python"
        assert kwargs["status"] is None
        assert kwargs["starred"] is True
        assert sorted(e["id"] for e in screen.entries) == [2, 3]

        # TAB clears search (search -> unread), second TAB -> all; search
        # from all keeps no status/starred filter.
        application.handle_key(Key("TAB", "\t"))
        assert screen.view == "unread"
        assert screen.search == ""
        application.handle_key(Key("TAB", "\t"))
        assert screen.view == "all"
        assert application.wait_for_background(2.0)
        application.execute_command("search Python")
        assert screen._search_base_view == "all"
        assert application.wait_for_background(2.0)
        kwargs = client.calls[-1][1]
        assert kwargs["search"] == "Python"
        assert kwargs["status"] is None
        assert kwargs["starred"] is None
        assert sorted(e["id"] for e in screen.entries) == [1, 2, 3, 4]
    finally:
        cache.close()


def test_search_source_all_entries_and_local_cache_search() -> None:
    entries = [
        make_entry(1, title="Alpha item"),
        make_entry(2, title="Beta item"),
        make_entry(3, status="read", title="Gamma alpha"),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.search_source("alpha"))
        assert application.wait_for_background(2.0)
        assert screen.view == "search"
        assert screen.search == "alpha"
        kwargs = client.calls[-1][1]
        assert client.calls[-1][0] == "entries"
        assert kwargs["search"] == "alpha"
        assert kwargs["status"] is None
        assert sorted(e["id"] for e in screen.entries) == [1, 3]
        assert screen.header_text().startswith("Search: alpha — search —")

        # Search view is backed by the cache when offline (local LIKE).
        offline_client = FakeClient()
        offline_client.fail_load = True
        app2, cache2 = make_app(offline_client)
        try:
            cache2.store_entries(entries)
            cached = push_entrylist(app2, EntrySource.search_source("alpha"))
            assert app2.wait_for_background(2.0)
            assert sorted(e["id"] for e in cached.entries) == [1, 3]
            assert cached.offline is True
            assert "(cached)" in cached.header_text()
            # URL matches too, and search is case-insensitive in SQLite LIKE.
            cache2.store_entry(make_entry(4, title="Unrelated", url="https://example.com/ALPHA"))
            refreshed = push_entrylist(app2, EntrySource.search_source("alpha"))
            assert app2.wait_for_background(2.0)
            assert sorted(e["id"] for e in refreshed.entries) == [1, 3, 4]
        finally:
            cache2.close()
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Sorting


def test_sort_cycle_direction_and_local_unread_order() -> None:
    entries = [
        make_entry(1, status="read", title="Delta", published_at="2026-12-19T10:00:00Z"),
        make_entry(2, status="unread", title="Charlie", published_at="2026-12-19T09:00:00Z"),
        make_entry(3, status="unread", title="Bravo", published_at="2026-12-19T08:00:00Z"),
        make_entry(4, status="read", title="Alpha", published_at="2026-12-19T07:00:00Z"),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.all_source())
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [1, 2, 3, 4]
        assert screen.order == "published_at"
        assert screen.direction == "desc"

        # o: published_at -> updated_at (server column changed_at).
        application.handle_key(Key("o", "o"))
        assert screen.order == "updated_at"
        assert screen.direction == "desc"
        assert application.wait_for_background(2.0)
        assert client.calls[-1][1]["order"] == "changed_at"
        assert application.sort_order == "updated_at"
        assert application.sort_direction == "desc"
        assert "updated_at desc" in screen.header_text()

        # o -> title resets direction to title's natural default (asc).
        application.handle_key(Key("o", "o"))
        assert screen.order == "title"
        assert screen.direction == "asc"
        assert application.sort_direction == "asc"
        assert application.wait_for_background(2.0)
        kwargs = client.calls[-1][1]
        assert kwargs["order"] == "title"
        assert kwargs["direction"] == "asc"
        assert [e["title"] for e in screen.entries] == [
            "Alpha",
            "Bravo",
            "Charlie",
            "Delta",
        ]

        # o -> local-only unread order (fetched by published_at, sorted
        # locally, default direction desc).
        application.handle_key(Key("o", "o"))
        assert screen.order == "unread"
        assert screen.direction == "desc"
        assert application.wait_for_background(2.0)
        kwargs = client.calls[-1][1]
        assert kwargs["order"] == "published_at"
        assert kwargs["direction"] == "desc"
        statuses = [e["status"] for e in screen.entries]
        assert statuses == ["unread", "unread", "read", "read"]
        # Within each group the server's published_at desc order is preserved.
        assert [e["id"] for e in screen.entries] == [2, 3, 1, 4]

        # o wraps back to published_at with its default desc direction.
        application.handle_key(Key("o", "o"))
        assert screen.order == "published_at"
        assert screen.direction == "desc"
        assert application.wait_for_background(2.0)

        # S reverses direction and refetches.
        application.handle_key(Key("S", "S"))
        assert screen.direction == "asc"
        assert application.wait_for_background(2.0)
        assert client.calls[-1][1]["direction"] == "asc"
        assert "published_at asc" in screen.header_text()
        assert application.sort_direction == "asc"

        # :sort command accepts aliases, uses order defaults when direction
        # is omitted, and validates both fields.
        application.execute_command("sort updated_at desc")
        assert screen.order == "updated_at"
        assert screen.direction == "desc"
        assert application.wait_for_background(2.0)
        assert "updated_at desc" in screen.header_text()

        for args, expected_order, expected_direction, server_order in (
            ("title", "title", "asc", "title"),
            ("name", "title", "asc", "title"),
            ("feed", "title", "asc", "title"),
            ("changed_at", "updated_at", "desc", "changed_at"),
            ("changed", "updated_at", "desc", "changed_at"),
            ("updated", "updated_at", "desc", "changed_at"),
            ("published", "published_at", "desc", "published_at"),
            ("unread", "unread", "desc", "published_at"),
        ):
            application.execute_command(f"sort {args}")
            assert application.wait_for_background(2.0)
            assert screen.order == expected_order
            assert screen.direction == expected_direction
            assert application.sort_order == expected_order
            assert application.sort_direction == expected_direction
            kwargs = client.calls[-1][1]
            assert kwargs["order"] == server_order
            assert kwargs["direction"] == expected_direction

        application.execute_command("sort bogus")
        assert application.status_error is True
        assert "invalid order" in application.status_line()[0]
        application.execute_command("sort title sideways")
        assert application.status_error is True
        assert "invalid direction" in application.status_line()[0]
        application.execute_command("sort")
        assert application.status_error is True
        assert "expected ORDER" in application.status_line()[0]
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Pagination / load more


def test_pagination_load_more_online_and_offline() -> None:
    entries = [
        make_entry(i, title=f"Item {i}", published_at=f"2026-12-{20 - i:02d}T12:00:00Z")
        for i in range(1, 6)
    ]
    config = Config(reading=ReadingConfig(entry_page_size=2))
    client = FakeClient(entries)
    application, cache = make_app(client, config)
    try:
        screen = push_entrylist(application, EntrySource.all_source())
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [1, 2]
        assert screen.total == 5
        assert screen.has_more is True
        assert screen.header_text().startswith("All entries — all — 1/5")

        # Moving down on the last loaded row loads the next page.
        application.handle_key(Key("j", "j"))
        assert screen.list.cursor == 1
        application.handle_key(Key("j", "j"))
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [1, 2, 3, 4]
        assert screen.list.cursor == 2
        assert screen.offset == 4
        assert client.calls[-1][1]["offset"] == 2
        assert client.calls[-1][1]["limit"] == 2

        # Scroll past the end again -> final page; no more requests after.
        screen.list.ensure_visible(5)
        application.handle_key(Key("j", "j"))
        application.handle_key(Key("j", "j"))
        assert screen.list.cursor == 3
        application.handle_key(Key("j", "j"))
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [1, 2, 3, 4, 5]
        assert screen.list.cursor == 4
        assert screen.has_more is False
        call_count = len(client.calls)
        application.handle_key(Key("j", "j"))
        assert screen.list.cursor == 4
        assert len(client.calls) == call_count
        assert all(cache.entry(i) is not None for i in range(1, 6))
    finally:
        cache.close()

    # Offline cache pagination: load more is served from the cache and the
    # header keeps "(cached)".
    offline_client = FakeClient()
    offline_client.fail_load = True
    app2, cache2 = make_app(offline_client, config)
    try:
        cache2.store_entries(entries)
        cached = push_entrylist(app2, EntrySource.all_source())
        assert app2.wait_for_background(2.0)
        assert [e["id"] for e in cached.entries] == [1, 2]
        assert cached.offline is True
        assert "(cached)" in cached.header_text()
        app2.handle_key(Key("j", "j"))
        app2.handle_key(Key("j", "j"))
        assert [e["id"] for e in cached.entries] == [1, 2, 3, 4]
        assert cached.list.cursor == 2
        assert cached.offline is True
        assert "(cached)" in cached.header_text()
        cached.list.ensure_visible(5)
        app2.handle_key(Key("j", "j"))
        app2.handle_key(Key("j", "j"))
        app2.handle_key(Key("j", "j"))
        assert [e["id"] for e in cached.entries] == [1, 2, 3, 4, 5]
        assert cached.offline is True
        assert "(cached)" in cached.header_text()
    finally:
        cache2.close()


# ---------------------------------------------------------------------------
# Marks / optimistic write-through / rollback / offline queue


def test_marks_online_optimistic_and_server_writes() -> None:
    entries = [make_entry(101, title="Newest"), make_entry(102, title="Second")]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)
        frame = FakeFrame()
        application.frame = frame
        application.render()
        assert screen.list.items[0].text.startswith("N")

        # m: optimistic local + cache update immediately, server write async.
        application.handle_key(Key("m", "m"))
        assert screen.entries[0]["status"] == "read"
        assert cache.entry(101)["status"] == "read"
        assert cache.pending_count() == 1
        assert entry_flag(screen.entries[0]) == "-"
        application.render()
        assert screen.list.items[0].text.startswith("-")
        assert application.wait_for_background(2.0)
        assert client._entry_ref(101)["status"] == "read"
        assert cache.pending_count() == 0
        assert "Marked read" in application.status_line()[0]
        assert cache.entry(101)["status"] == "read"

        # m toggles back to unread.
        application.handle_key(Key("m", "m"))
        assert screen.entries[0]["status"] == "unread"
        assert application.wait_for_background(2.0)
        assert client._entry_ref(101)["status"] == "unread"
        assert cache.pending_count() == 0
        assert screen.list.items[0].text.startswith("N")

        # b: optimistic star via GET + conditional toggle endpoint.
        application.handle_key(Key("b", "b"))
        assert screen.entries[0]["starred"] is True
        assert cache.entry(101)["starred"] is True
        assert cache.pending_count() == 1
        assert application.wait_for_background(2.0)
        assert client._entry_ref(101)["starred"] is True
        assert cache.pending_count() == 0
        assert [name for name, _ in client.calls].count("entry") >= 1
        assert ("toggle_bookmark", {"entry_id": 101}) in client.calls
        assert screen.list.items[0].text.startswith("*")

        # * also toggles starred; server already starred so conditional logic
        # toggles it back.
        application.handle_key(Key("*", "*"))
        assert screen.entries[0]["starred"] is False
        assert application.wait_for_background(2.0)
        assert client._entry_ref(101)["starred"] is False
        assert cache.pending_count() == 0
        assert screen.list.items[0].text.startswith("N")
    finally:
        cache.close()


def test_mark_api_failure_reverts_local_and_cache() -> None:
    entries = [make_entry(101, title="Newest")]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)
        application.frame = FakeFrame()
        application.render()

        client.fail_writes = ApiError("server rejected write", status=400)
        application.handle_key(Key("m", "m"))
        assert screen.entries[0]["status"] == "read"
        assert cache.pending_count() == 1
        assert application.wait_for_background(2.0)
        assert screen.entries[0]["status"] == "unread"
        assert cache.entry(101)["status"] == "unread"
        assert cache.pending_count() == 0
        assert application.status_error is True
        assert "Mark failed" in application.status_line()[0]
        assert "server rejected write" in application.status_line()[0]
        application.render()
        assert screen.list.items[0].text.startswith("N")

        client.fail_writes = ApiError("bookmark rejected", status=400)
        application.handle_key(Key("b", "b"))
        assert screen.entries[0]["starred"] is True
        assert application.wait_for_background(2.0)
        assert screen.entries[0]["starred"] is False
        assert cache.entry(101)["starred"] is False
        assert cache.pending_count() == 0
        assert "Star failed" in application.status_line()[0]
    finally:
        cache.close()


def test_mark_network_failure_queues_and_flushes_on_reconnect() -> None:
    entries = [make_entry(101, title="Newest")]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)
        application.frame = FakeFrame()
        application.render()

        client.fail_writes = NetworkError("network unreachable")
        application.handle_key(Key("m", "m"))
        application.handle_key(Key("b", "b"))
        assert application.wait_for_background(2.0)
        assert screen.entries[0]["status"] == "read"
        assert screen.entries[0]["starred"] is True
        assert cache.entry(101)["status"] == "read"
        assert cache.entry(101)["starred"] is True
        pending = cache.pending_list()
        assert sorted(p.kind for p in pending) == ["starred", "status"]
        assert cache.pending_list(kind="status")[0].value == "read"
        assert cache.pending_list(kind="starred")[0].desired_starred is True
        assert application.status_error is True
        assert "queued" in application.status_line()[0]
        assert screen.offline is True
        assert "(cached)" in screen.header_text()

        # Reconnect: the queued writes sync (status batch + conditional star
        # toggle), the queue is empty and cache/server agree.
        client.fail_writes = None
        assert application.flush_pending_writes() is True
        assert application.wait_for_background(2.0)
        assert cache.pending_count() == 0
        assert client._entry_ref(101)["status"] == "read"
        assert client._entry_ref(101)["starred"] is True
        assert cache.entry(101)["status"] == "read"
        assert cache.entry(101)["starred"] is True
        assert "Synced 2 queued change(s)" in application.status_line()[0]
    finally:
        cache.close()


def test_d_marks_read_moves_down_and_uses_session_flag() -> None:
    entries = [make_entry(101, title="One"), make_entry(102, title="Two"), make_entry(103, title="Three")]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)
        application.frame = FakeFrame()
        application.render()

        application.handle_key(Key("d", "d"))
        assert screen.entries[0]["status"] == "read"
        assert screen.list.cursor == 1
        assert 101 in screen._session_read
        application.render()
        assert screen.list.items[0].text.startswith("d")
        assert application.wait_for_background(2.0)
        assert client._entry_ref(101)["status"] == "read"
        assert cache.pending_count() == 0

        application.handle_key(Key("d", "d"))
        assert screen.entries[1]["status"] == "read"
        assert screen.list.cursor == 2
        assert 102 in screen._session_read
        assert application.wait_for_background(2.0)

        # d on the last entry marks it read without moving past the end.
        application.handle_key(Key("d", "d"))
        assert screen.entries[2]["status"] == "read"
        assert screen.list.cursor == 2
        assert application.wait_for_background(2.0)
        application.render()
        assert all(row.text.startswith("d") for row in screen.list.items)

        # Toggling one back to unread clears its session flag.
        application.handle_key(Key("HOME"))
        assert screen.list.cursor == 0
        application.handle_key(Key("m", "m"))
        assert screen.entries[0]["status"] == "unread"
        assert 101 not in screen._session_read
        assert application.wait_for_background(2.0)
        application.render()
        assert screen.list.items[0].text.startswith("N")
    finally:
        cache.close()


def test_C_marks_unread_entries_above_cursor_in_one_batch() -> None:
    entries = [
        make_entry(1, title="One", published_at="2026-12-20T12:00:00Z"),
        make_entry(2, status="read", title="Two", published_at="2026-12-19T12:00:00Z"),
        make_entry(3, title="Three", published_at="2026-12-18T12:00:00Z"),
        make_entry(4, title="Four", published_at="2026-12-17T12:00:00Z"),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.all_source())
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [1, 2, 3, 4]
        application.handle_key(Key("j", "j"))
        application.handle_key(Key("j", "j"))
        application.handle_key(Key("j", "j"))
        assert screen.list.cursor == 3
        assert screen.entries[3]["id"] == 4

        application.frame = FakeFrame()
        application.handle_key(Key("C", "C"))
        assert screen.list.cursor == 3
        assert [e["status"] for e in screen.entries] == [
            "read",
            "read",
            "read",
            "unread",
        ]
        assert 1 in screen._session_read
        assert 3 in screen._session_read
        assert 4 not in screen._session_read
        assert cache.entry(1)["status"] == "read"
        assert cache.entry(3)["status"] == "read"
        assert cache.entry(4)["status"] == "unread"

        assert application.wait_for_background(2.0)
        status_calls = [
            kwargs
            for name, kwargs in client.calls
            if name == "set_entries_status"
        ]
        assert status_calls == [
            {"entry_ids": [1, 3], "status": "read"}
        ]
        assert client._entry_ref(1)["status"] == "read"
        assert client._entry_ref(2)["status"] == "read"
        assert client._entry_ref(3)["status"] == "read"
        assert client._entry_ref(4)["status"] == "unread"
        assert cache.pending_count() == 0
        assert application.status_line()[0] == "Marked 2 entries above as read"

        application.render()
        assert screen.list.items[0].text.startswith("d")
        assert screen.list.items[1].text.startswith("-")
        assert screen.list.items[2].text.startswith("d")
        assert screen.list.items[3].text.startswith("N")
    finally:
        cache.close()


def test_C_above_read_no_ops_at_top_or_when_above_is_already_read() -> None:
    entries = [
        make_entry(1, status="read", published_at="2026-12-20T12:00:00Z"),
        make_entry(2, status="unread", published_at="2026-12-19T12:00:00Z"),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.all_source())
        assert application.wait_for_background(2.0)

        application.handle_key(Key("C", "C"))
        assert screen.list.cursor == 0
        assert "No entries above cursor" in application.status_line()[0]
        assert not any(
            name == "set_entries_status" for name, _kwargs in client.calls
        )

        application.handle_key(Key("j", "j"))
        assert screen.list.cursor == 1
        application.handle_key(Key("C", "C"))
        assert screen.list.cursor == 1
        assert "No unread entries above cursor" in application.status_line()[0]
        assert not any(
            name == "set_entries_status" for name, _kwargs in client.calls
        )
    finally:
        cache.close()


def test_C_marks_above_read_offline_and_on_network_failure_queues() -> None:
    offline_client = FakeClient()
    offline_client.fail_load = True
    app, cache = make_app(offline_client)
    try:
        cache.store_entries(
            [
                make_entry(11, published_at="2026-12-20T12:00:00Z"),
                make_entry(12, published_at="2026-12-19T12:00:00Z"),
                make_entry(13, published_at="2026-12-18T12:00:00Z"),
            ]
        )
        screen = push_entrylist(app, EntrySource.all_source())
        assert app.wait_for_background(2.0)
        assert screen.offline is True
        app.handle_key(Key("j", "j"))
        app.handle_key(Key("j", "j"))
        app.handle_key(Key("C", "C"))
        assert [e["status"] for e in screen.entries] == ["read", "read", "unread"]
        assert cache.pending_count() == 2
        assert "queued 2 mark-read change(s)" in app.status_line()[0]
    finally:
        cache.close()

    online_client = FakeClient(
        [
            make_entry(21, published_at="2026-12-20T12:00:00Z"),
            make_entry(22, published_at="2026-12-19T12:00:00Z"),
            make_entry(23, published_at="2026-12-18T12:00:00Z"),
        ]
    )
    app2, cache2 = make_app(online_client)
    try:
        screen2 = push_entrylist(app2, EntrySource.all_source())
        assert app2.wait_for_background(2.0)
        app2.handle_key(Key("j", "j"))
        app2.handle_key(Key("j", "j"))
        online_client.fail_writes = NetworkError("connection lost")
        app2.handle_key(Key("C", "C"))
        assert app2.wait_for_background(2.0)
        assert [e["status"] for e in screen2.entries] == [
            "read",
            "read",
            "unread",
        ]
        assert cache2.pending_count() == 2
        assert screen2.offline is True
        assert "queued 2 mark-read change(s)" in app2.status_line()[0]
        assert app2.status_error is True
    finally:
        cache2.close()


# ---------------------------------------------------------------------------
# Navigation


def test_next_prev_unread_and_no_unread() -> None:
    entries = [
        make_entry(1, status="read"),
        make_entry(2, status="unread"),
        make_entry(3, status="read"),
        make_entry(4, status="unread"),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.all_source())
        assert application.wait_for_background(2.0)
        assert screen.list.cursor == 0
        application.handle_key(Key("n", "n"))
        assert screen.list.cursor == 1
        application.handle_key(Key("n", "n"))
        assert screen.list.cursor == 3
        # wraps around
        application.handle_key(Key("n", "n"))
        assert screen.list.cursor == 1
        application.handle_key(Key("p", "p"))
        assert screen.list.cursor == 3
        application.handle_key(Key("p", "p"))
        assert screen.list.cursor == 1

        # All read -> status message.
        screen.entries = [dict(e, status="read") for e in screen.entries]
        application.handle_key(Key("n", "n"))
        assert "No unread entries" in application.status_line()[0]
    finally:
        cache.close()


def test_next_prev_feed_with_unread_replaces_screen() -> None:
    feeds = [
        make_feed(11, "Alpha", 1, "Cat A"),
        make_feed(12, "Beta", 1, "Cat A"),
        make_feed(13, "Gamma", 2, "Cat B"),
        make_feed(14, "Delta", 2, "Cat B"),
    ]
    entries = [
        make_entry(1, feed_id=11, feed_title="Alpha", category_id=1, category_title="Cat A"),
        make_entry(2, feed_id=13, feed_title="Gamma", category_id=2, category_title="Cat B"),
        make_entry(3, feed_id=14, feed_title="Delta", category_id=2, category_title="Cat B"),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        cache.store_feeds(feeds)
        cache.store_entries(entries)
        screen = push_entrylist(application, EntrySource.feed_source(feeds[0], feeds[0]["category"]))
        assert application.wait_for_background(2.0)
        assert screen.source.title == "Alpha"

        # Feeds are ordered by category then title: Alpha, Beta (Cat A),
        # Delta, Gamma (Cat B).  N skips Beta (no unread) and moves to Delta.
        application.handle_key(Key("N", "N"))
        assert application.current is not screen
        new_screen = application.current
        assert isinstance(new_screen, EntryListScreen)
        assert new_screen.source.kind == "feed"
        assert new_screen.source.title == "Delta"
        assert new_screen.view == "unread"
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in new_screen.entries] == [3]

        # N again moves on to Gamma.
        application.handle_key(Key("N", "N"))
        gamma = application.current
        assert isinstance(gamma, EntryListScreen)
        assert gamma.source.title == "Gamma"
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in gamma.entries] == [2]

        # P walks back through Delta to Alpha.
        application.handle_key(Key("P", "P"))
        assert application.current.source.title == "Delta"
        assert application.wait_for_background(2.0)
        application.handle_key(Key("P", "P"))
        assert isinstance(application.current, EntryListScreen)
        assert application.current.source.title == "Alpha"
        assert application.wait_for_background(2.0)

        # Only one feed with unread left -> no other feed message.
        cache.store_entry(make_entry(2, feed_id=13, status="read", feed_title="Gamma", category_id=2, category_title="Cat B"))
        cache.store_entry(make_entry(3, feed_id=14, status="read", feed_title="Delta", category_id=2, category_title="Cat B"))
        application.handle_key(Key("N", "N"))
        assert "No other feed with unread entries" in application.status_line()[0]
    finally:
        cache.close()


def test_entrylist_move_unread_loads_more_pages_before_wrapping() -> None:
    entries = [
        make_entry(i, title=f"Item {i}", published_at=f"2026-12-{20 - i:02d}T12:00:00Z")
        for i in range(1, 6)
    ]
    for entry in entries:
        entry["status"] = "read"
    entries[2]["status"] = "unread"  # id 3 on page 2
    entries[3]["status"] = "unread"  # id 4 on page 2
    config = Config(reading=ReadingConfig(entry_page_size=2))
    client = FakeClient(entries)
    application, cache = make_app(client, config)
    try:
        screen = push_entrylist(application, EntrySource.all_source())
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [1, 2]
        assert screen.has_more is True
        assert screen.list.cursor == 0

        # n finds no unread on the loaded page and requests the next page
        # before wrapping around.
        application.handle_key(Key("n", "n"))
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [1, 2, 3, 4]
        assert screen.list.cursor == 2
        last_call = client.calls[-1][1]
        assert last_call["offset"] == 2
        assert last_call["limit"] == 2
    finally:
        cache.close()


def test_next_feed_uses_feed_sort_order_and_direction() -> None:
    feeds = [
        make_feed(11, "Alpha", 1, "Cat A"),
        make_feed(12, "Beta", 1, "Cat A"),
        make_feed(13, "Gamma", 2, "Cat B"),
        make_feed(14, "Delta", 2, "Cat B"),
    ]
    entries: list[dict[str, Any]] = []
    for feed_id, count in ((11, 1), (12, 3), (13, 2), (14, 4)):
        feed = next(f for f in feeds if f["id"] == feed_id)
        for offset in range(count):
            entries.append(
                make_entry(
                    feed_id * 10 + offset,
                    feed_id=feed_id,
                    feed_title=feed["title"],
                    category_id=feed["category"]["id"],
                    category_title=feed["category"]["title"],
                )
            )
    config = Config(
        reading=ReadingConfig(
            feed_sort_order="unread", feed_sort_direction="desc"
        )
    )
    client = FakeClient(entries)
    application, cache = make_app(client, config)
    try:
        cache.store_categories(
            [{"id": 1, "title": "Cat A"}, {"id": 2, "title": "Cat B"}]
        )
        cache.store_feeds(feeds)
        cache.store_entries(entries)
        screen = push_entrylist(
            application,
            EntrySource.feed_source(feeds[0], feeds[0]["category"]),
        )
        assert application.wait_for_background(2.0)
        assert screen.source.title == "Alpha"

        # Categories sort by aggregate unread desc, feeds within each
        # category by unread desc: Cat B (Delta, Gamma, 6 unread), then Cat A
        # (Beta, Alpha, 4 unread).  N from Alpha (last) wraps to Delta.
        application.handle_key(Key("N", "N"))
        assert application.wait_for_background(2.0)
        assert application.current.source.title == "Delta"

        application.handle_key(Key("N", "N"))
        assert application.wait_for_background(2.0)
        assert application.current.source.title == "Gamma"

        application.handle_key(Key("P", "P"))
        assert application.wait_for_background(2.0)
        assert application.current.source.title == "Delta"
    finally:
        cache.close()


def test_next_feed_sorts_categories_by_aggregate_unread() -> None:
    feeds = [
        make_feed(11, "Alpha", 1, "Cat A"),
        make_feed(12, "Beta", 2, "Cat B"),
        make_feed(13, "Gamma", 3, "Cat C"),
    ]
    entries: list[dict[str, Any]] = []
    for feed_id, count in ((11, 5), (12, 10), (13, 1)):
        feed = next(f for f in feeds if f["id"] == feed_id)
        for offset in range(count):
            entries.append(
                make_entry(
                    feed_id * 100 + offset,
                    feed_id=feed_id,
                    feed_title=feed["title"],
                    category_id=feed["category"]["id"],
                    category_title=feed["category"]["title"],
                )
            )
    config = Config(
        reading=ReadingConfig(
            feed_sort_order="unread", feed_sort_direction="desc"
        )
    )
    client = FakeClient(entries)
    application, cache = make_app(client, config)
    try:
        cache.store_categories(
            [
                {"id": 1, "title": "Cat A"},
                {"id": 2, "title": "Cat B"},
                {"id": 3, "title": "Cat C"},
            ]
        )
        cache.store_feeds(feeds)
        cache.store_entries(entries)
        push_entrylist(
            application,
            EntrySource.feed_source(feeds[0], feeds[0]["category"]),
        )
        assert application.wait_for_background(2.0)

        # unread desc orders categories Cat B (10), Cat A (5), Cat C (1);
        # title order would put Cat B next after Cat A.  N from Alpha
        # (Cat A) therefore lands on Cat C's Gamma, not Cat B's Beta.
        application.handle_key(Key("N", "N"))
        assert application.wait_for_background(2.0)
        assert application.current.source.title == "Gamma"
        application.handle_key(Key("P", "P"))
        assert application.wait_for_background(2.0)
        assert application.current.source.title == "Alpha"
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Fetch content, save, browser, refresh, catch-up


def test_fetch_content_and_save_actions_and_commands() -> None:
    entries = [make_entry(101, title="Newest")]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)

        # r fetches full content (server-side scraper) and updates cache.
        application.handle_key(Key("r", "r"))
        assert application.wait_for_background(2.0)
        call = ("fetch_content", {"entry_id": 101})
        assert call in client.calls
        assert screen.entries[0]["content"] == "<p>Full scraped content</p>"
        assert screen.entries[0]["reading_time"] == 3
        assert cache.entry(101)["content"] == "<p>Full scraped content</p>"
        assert "Fetched full content" in application.status_line()[0]

        # Empty content reports "no content returned".
        client.fetch_result = {"content": "", "reading_time": 0}
        application.handle_key(Key("r", "r"))
        assert application.wait_for_background(2.0)
        assert application.status_error is True
        assert "No content returned for Newest" in application.status_line()[0]
        assert cache.entry(101)["content"] == "<p>Full scraped content</p>"

        # Scrape error is reported as no content returned.
        client.fail_writes = ApiError("scraper failed", status=500)
        application.handle_key(Key("r", "r"))
        assert application.wait_for_background(2.0)
        assert application.status_error is True
        assert "No content returned for Newest" in application.status_line()[0]
        assert "scraper failed" in application.status_line()[0]

        # w saves server-side.
        client.fail_writes = None
        application.handle_key(Key("w", "w"))
        assert application.wait_for_background(2.0)
        assert client.saved == [101]
        assert "Saved entry: Newest" in application.status_line()[0]

        # :save-entry works too.
        client.saved.clear()
        application.execute_command("save-entry")
        assert application.wait_for_background(2.0)
        assert client.saved == [101]

        # Save failure is reported without touching the cache.
        client.fail_writes = ApiError("no third-party integration enabled", status=400)
        application.handle_key(Key("w", "w"))
        assert application.wait_for_background(2.0)
        assert application.status_error is True
        assert "Save failed" in application.status_line()[0]
        assert "no third-party integration enabled" in application.status_line()[0]
    finally:
        cache.close()


def test_browser_command_quoting_and_spawn() -> None:
    url = "https://example.com/a b?x=1&y='q'"
    quoted = shlex.quote(url)
    assert build_browser_command("firefox %u", url) == f"firefox {quoted}"
    assert build_browser_command("true %u", "https://x/y") == "true 'https://x/y'"
    assert build_browser_command("open %u --new-window", "https://x/y") == (
        "open 'https://x/y' --new-window"
    )
    assert build_browser_command("firefox", "https://x/y") == "firefox 'https://x/y'"
    assert build_browser_command("", "https://x/y") == "'https://x/y'"
    assert build_browser_command("echo %u %u", "https://x/y") == "echo 'https://x/y' 'https://x/y'"

    captured: dict[str, Any] = {}

    class FakeProc:
        pass

    proc = FakeProc()

    def fake_popen(args: list[str], **kwargs: Any) -> FakeProc:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return proc

    assert spawn_browser("true 'https://x/y'", popen=fake_popen) is proc
    assert captured["args"] == ["/bin/sh", "-c", "true 'https://x/y'"]
    assert captured["kwargs"]["start_new_session"] is True
    assert captured["kwargs"]["stdin"] is subprocess.DEVNULL
    assert captured["kwargs"]["stdout"] is subprocess.DEVNULL
    assert captured["kwargs"]["stderr"] is subprocess.DEVNULL
    assert captured["kwargs"]["close_fds"] is True
    assert "wait" not in captured["kwargs"]

    # Real detached spawn with shell quoting: a URL containing shell
    # metacharacters is passed as a single argument and nothing is injected.
    out = "/tmp/opencode-miniread-browser-test.txt"
    marker = "/tmp/opencode-miniread-browser-injected"
    for path in (out, marker):
        try:
            __import__("os").unlink(path)
        except FileNotFoundError:
            pass
    nested = f"https://example.com/a; touch {marker}"
    command = build_browser_command(f"printf '%s' %u > {shlex.quote(out)}", nested)
    child = spawn_browser(command)
    assert child.wait(timeout=5.0) == 0
    with open(out, encoding="utf-8") as handle:
        assert handle.read() == nested
    assert not __import__("os").path.exists(marker)
    __import__("os").unlink(out)


def test_browser_action_spawns_without_blocking(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [make_entry(101, title="Newest", url="https://example.com/a b?x=1&y=2")]
    client = FakeClient(entries)
    application, cache = make_app(client)
    calls: list[tuple[list[str], dict[str, Any]]] = []
    proc = object()

    def fake_popen(args: list[str], **kwargs: Any) -> object:
        calls.append((args, kwargs))
        return proc

    monkeypatch.setattr(entrylist_module.subprocess, "Popen", fake_popen)
    try:
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)
        application.browser_command = "mybrowser --new %u"
        application.handle_key(Key("v", "v"))
        assert len(calls) == 1
        args, kwargs = calls[0]
        assert args[:2] == ["/bin/sh", "-c"]
        assert args[2].startswith("mybrowser --new '")
        assert "https://example.com/a b?x=1&y=2" in args[2]
        assert kwargs["start_new_session"] is True
        assert "Opening https://example.com/a b?x=1&y=2 in browser" in application.status_line()[0]
        assert screen.entries[0]["url"] == "https://example.com/a b?x=1&y=2"

        # Session `:browser` command changes the template.
        application.execute_command("browser true %u")
        assert application.browser_command == "true %u"
        assert "Browser command: true %u" in application.status_line()[0]
        application.handle_key(Key("v", "v"))
        assert calls[-1][0][2].startswith("true '")

        # Spawn failure is reported on the status line.
        monkeypatch.setattr(
            entrylist_module.subprocess,
            "Popen",
            lambda *a, **k: (_ for _ in ()).throw(OSError("no browser")),
        )
        application.handle_key(Key("v", "v"))
        assert application.status_error is True
        assert "Cannot open browser" in application.status_line()[0]
    finally:
        cache.close()


def test_refresh_feed_and_reload() -> None:
    client = FakeClient([make_entry(1, title="First")])
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [1]
        client.entries_data = [make_entry(2, title="After refresh")]
        client.total_override = 1
        application.handle_key(Key("R", "R"))
        assert application.wait_for_background(2.0)
        assert ("refresh_feed", {"feed_id": 11}) in client.calls
        assert [e["id"] for e in screen.entries] == [2]
        assert "Refreshed Alpha" in application.status_line()[0]

        # :refresh does the same; category source refreshes the category.
        client.entries_data = [make_entry(3, title="Again")]
        application.execute_command("refresh")
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [3]

        # Failure is reported on the status line.
        client.fail_writes = NetworkError("offline")
        application.handle_key(Key("R", "R"))
        assert application.wait_for_background(2.0)
        assert application.status_error is True
        assert "Refresh failed" in application.status_line()[0]
    finally:
        cache.close()

    # Category and all sources use the matching refresh endpoint.
    for source, expected in (
        (EntrySource.category_source({"id": 2, "title": "Tech"}), ("category", 2)),
        (EntrySource.all_source(), ("all", None)),
    ):
        client = FakeClient()
        application, cache = make_app(client)
        try:
            push_entrylist(application, source)
            assert application.wait_for_background(2.0)
            application.execute_command("refresh")
            assert application.wait_for_background(2.0)
            assert client.refreshed == [expected]
        finally:
            cache.close()

    # Search refreshes only reload the matching search results; they must
    # not trigger a full feed refresh.
    client = FakeClient([make_entry(1, title="x first")])
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.search_source("x"))
        assert application.wait_for_background(2.0)
        client.entries_data = [make_entry(2, title="x reloaded")]
        client.total_override = 1
        application.handle_key(Key("R", "R"))
        assert application.wait_for_background(2.0)
        assert client.refreshed == []
        assert ("refresh_all_feeds", {}) not in client.calls
        assert [e["id"] for e in screen.entries] == [2]
        status = application.status_line()[0]
        assert "Reloaded" in status
        assert "Search: x" in status
        assert "1 entries" in status
    finally:
        cache.close()


def test_reload_action_fetches_entries_without_refreshing_feeds() -> None:
    client = FakeClient([make_entry(1, title="First")])
    application, cache = make_app(client)
    try:
        screen = push_entrylist(
            application, EntrySource.feed_source({"id": 11, "title": "Alpha"})
        )
        assert application.wait_for_background(2.0)
        client.entries_data = [make_entry(2, title="After L")]
        client.total_override = 1
        application.handle_key(Key("L", "L"))
        assert application.wait_for_background(2.0)
        assert client.refreshed == []
        assert not [
            name for name, _kwargs in client.calls if name.startswith("refresh")
        ]
        assert [e["id"] for e in screen.entries] == [2]
    finally:
        cache.close()

    client = FakeClient([make_entry(1, title="First")])
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.all_source())
        assert application.wait_for_background(2.0)
        client.entries_data = [make_entry(3, title="After F5")]
        client.total_override = 1
        application.handle_key(Key("F5"))
        assert application.wait_for_background(2.0)
        assert client.refreshed == []
        assert ("refresh_all_feeds", {}) not in client.calls
        assert [e["id"] for e in screen.entries] == [3]
    finally:
        cache.close()


def test_catchup_view_batches_put_and_offline_queue() -> None:
    entries = [
        make_entry(1, title="One"),
        make_entry(2, title="Two"),
        make_entry(3, status="read", title="Already read"),
        make_entry(4, title="Four"),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)
        assert sorted(e["id"] for e in screen.entries) == [1, 2, 4]
        application.handle_key(Key("c", "c"))
        assert application.confirm_state is not None
        assert "Catch up all unread entries" in application.confirm_state.message
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        status_calls = [
            kwargs
            for name, kwargs in client.calls
            if name == "set_entries_status"
        ]
        assert len(status_calls) == 1
        assert sorted(status_calls[0]["entry_ids"]) == [1, 2, 4]
        assert status_calls[0]["status"] == "read"
        assert all(
            client._entry_ref(entry_id)["status"] == "read"
            for entry_id in (1, 2, 4)
        )
        assert cache.entry(1)["status"] == "read"
        assert cache.pending_count() == 0
        # Unread view reloaded and now empty.
        assert screen.entries == []
        assert "Caught up 3 entries" in application.status_line()[0]

        # Cancelling the confirmation does nothing.
        screen2_entries = [make_entry(10, title="Ten")]
        client.entries_data = screen2_entries
        client.total_override = 1
        screen2 = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)
        application.handle_key(Key("c", "c"))
        application.handle_key(Key("n", "n"))
        assert application.confirm_state is None
        assert client._entry_ref(10)["status"] == "unread"
    finally:
        cache.close()

    # Offline catch-up queues pending status writes and marks local entries.
    offline_client = FakeClient()
    offline_client.fail_load = True
    offline_client.fail_writes = NetworkError("offline")
    app2, cache2 = make_app(offline_client)
    try:
        cache2.store_entries([make_entry(20), make_entry(21), make_entry(22, status="read")])
        screen = push_entrylist(app2, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert app2.wait_for_background(2.0)
        assert screen.offline is True
        assert sorted(e["id"] for e in screen.entries) == [20, 21]
        app2.handle_key(Key("c", "c"))
        app2.handle_key(Key("y", "y"))
        assert cache2.pending_count() == 2
        assert sorted(p.entry_id for p in cache2.pending_list()) == [20, 21]
        assert cache2.entry(20)["status"] == "read"
        assert cache2.entry(21)["status"] == "read"
        assert all(e["status"] == "read" for e in screen.entries)
        assert "queued 2 catch-up change(s)" in app2.status_line()[0]
    finally:
        cache2.close()


def test_catchup_network_failure_queues_cached_entries() -> None:
    entries = [make_entry(1), make_entry(2)]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)
        client.fail_writes = NetworkError("connection lost")
        application.execute_command("catchup")
        assert application.confirm_state is not None
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert cache.pending_count() == 2
        assert cache.entry(1)["status"] == "read"
        assert cache.entry(2)["status"] == "read"
        assert screen.offline is True
        assert "queued 2 catch-up change(s)" in application.status_line()[0]
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Offline fallback and reconnect flush


def test_offline_fallback_cached_header_and_flush_on_reconnect() -> None:
    client = FakeClient([make_entry(99, title="Cached one")])
    client.fail_load = True
    client.fail_writes = NetworkError("offline")
    application, cache = make_app(client)
    try:
        cache.store_entry(make_entry(99, title="Cached one"))
        screen = push_entrylist(application, EntrySource.feed_source({"id": 11, "title": "Alpha"}))
        assert application.wait_for_background(2.0)
        assert [e["id"] for e in screen.entries] == [99]
        assert screen.offline is True
        assert screen._from_cache is True
        frame = FakeFrame()
        application.frame = frame
        application.render()
        assert "(cached)" in frame.header
        assert "Working from cache" in application.status_line()[0]
        assert "offline" in application.status_line()[0]

        # Offline mark queues a pending write and keeps local state.
        application.handle_key(Key("m", "m"))
        assert application.wait_for_background(2.0)
        assert screen.entries[0]["status"] == "read"
        assert cache.entry(99)["status"] == "read"
        assert cache.pending_count() == 1
        assert "(cached)" in screen.header_text()

        # Reconnect: reload merges pending optimistic state and flushes the
        # queued write to the server.
        client.fail_load = False
        client.fail_writes = None
        application.handle_key(Key("R", "R"))
        assert application.wait_for_background(2.0)
        assert cache.pending_count() == 0
        assert client._entry_ref(99)["status"] == "read"
        assert cache.entry(99)["status"] == "read"
        assert screen.entries[0]["status"] == "read"
        assert screen.offline is False
        assert "(cached)" not in screen.header_text()
        assert "Synced 1 queued change(s)" in application.status_line()[0]
    finally:
        cache.close()


def test_flush_failure_keeps_pending_and_reports_error() -> None:
    client = FakeClient([make_entry(99)])
    application, cache = make_app(client)
    try:
        cache.store_entry(make_entry(99))
        cache.set_entry_read(99, True, queue=True)
        client.fail_writes = NetworkError("still offline")
        assert application.flush_pending_writes() is True
        assert application.wait_for_background(2.0)
        pending = cache.pending_list()
        assert len(pending) == 1
        assert pending[0].attempts == 1
        assert "still offline" in pending[0].last_error
        assert application.status_error is True
        assert "failed" in application.status_line()[0]
        # A second attempt increments attempts and can still succeed later.
        client.fail_writes = None
        assert application.flush_pending_writes() is True
        assert application.wait_for_background(2.0)
        assert cache.pending_count() == 0
        assert client._entry_ref(99)["status"] == "read"
    finally:
        cache.close()


def test_default_bindings_cover_manual_and_help_text() -> None:
    actions = {binding.action: binding.keys for binding in EntryListScreen.default_bindings}
    assert "ENTER" in actions["open"]
    assert actions["toggle_read"] == ("m",)
    assert actions["mark_read_down"] == ("d",)
    assert actions["mark_above_read"] == ("C",)
    assert actions["mark_unread_view"] == ("U",)
    assert set(actions["toggle_star"]) == {"b", "*"}
    assert actions["next_unread"] == ("n",)
    assert actions["prev_unread"] == ("p",)
    assert actions["next_feed"] == ("N",)
    assert actions["prev_feed"] == ("P",)
    assert set(actions["top"]) == {"g", "HOME"}
    assert set(actions["bottom"]) == {"G", "END"}
    assert actions["view_unread_all"] == ("TAB",)
    assert actions["view_all_starred"] == ("s",)
    assert actions["cycle_order"] == ("o",)
    assert actions["reverse_sort"] == ("S",)
    assert actions["search"] == ("/",)
    assert actions["refresh"] == ("R",)
    assert actions["reload"] == ("L", "F5")
    assert actions["catchup"] == ("c",)
    assert actions["fetch_content"] == ("r",)
    assert actions["browser"] == ("v",)
    assert actions["save"] == ("w",)

    # The live keymap resolves every key uniquely.
    application, cache = make_app(FakeClient())
    try:
        keymap = application._keymap("entrylist", EntryListScreen.default_bindings)
        assert keymap["G"] == "bottom"
        assert keymap["g"] == "top"
        assert keymap["END"] == "bottom"
        assert keymap["HOME"] == "top"
        assert keymap["r"] == "fetch_content"
        assert keymap["m"] == "toggle_read"
        assert keymap["U"] == "mark_unread_view"
        for key in (
            "m", "r", "d", "C", "U", "b", "*", "n", "p", "N", "P",
            "g", "G", "TAB", "s", "o", "S", "/", "R", "L", "F5",
            "c", "v", "w",
        ):
            assert key in keymap
        assert keymap["L"] == "reload"
        assert keymap["F5"] == "reload"
        sections = application.binding_sections(
            EntryListScreen(application, EntrySource.all_source())
        )
        lines: list[str] = []
        for _title, entries in sections:
            for entry in entries:
                if len(entry) >= 3:
                    keys, _action, description = entry[0], entry[1], entry[2]
                else:
                    keys, description = entry[0], entry[1]
                lines.append(f"{keys} {description}")
        text = "\n".join(lines)
        assert "Fetch full content from the original site" in text
        assert "Fetch full content from the server" not in text
        assert "Open the selected entry in the browser" in text
        assert "Catch up all entries in this view" in text
        assert "Mark all entries above the cursor read" in text
        assert "Mark all entries in this view unread" in text
        assert "Search entries" in text
        assert "Refresh the current feed or category (or all feeds) and reload" in text
        assert "Reload entry list from server" in text
    finally:
        cache.close()


def test_bulk_mark_unread_view_syncs_server_and_cache() -> None:
    entries = [
        make_entry(1, status="read", title="Read one"),
        make_entry(2, status="unread", title="Unread one"),
        make_entry(3, status="read", title="Read two"),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.all_source())
        assert application.wait_for_background(2.0)
        assert screen.view == "all"
        assert screen.entries[0]["status"] == "read"
        application.handle_key(Key("U", "U"))
        assert application.confirm_state is not None
        assert "Mark all entries" in application.confirm_state.message
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        status_calls = [
            kwargs
            for name, kwargs in client.calls
            if name == "set_entries_status"
        ]
        assert len(status_calls) == 1
        assert sorted(status_calls[0]["entry_ids"]) == [1, 3]
        assert status_calls[0]["status"] == "unread"
        for entry_id in (1, 2, 3):
            assert client._entry_ref(entry_id)["status"] == "unread"
            assert cache.entry(entry_id)["status"] == "unread"
        assert all(entry["status"] == "unread" for entry in screen.entries)
        assert "Marked 2 entries unread" in application.status_line()[0]
    finally:
        cache.close()


def test_bulk_mark_unread_in_unread_only_view_is_noop() -> None:
    entries = [
        make_entry(1, status="read", title="Read one"),
        make_entry(2, status="unread", title="Unread one"),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        screen = push_entrylist(application, EntrySource.all_source())
        screen.view = "unread"
        screen._reset_and_reload()
        assert application.wait_for_background(2.0)
        client.calls.clear()
        application.handle_key(Key("U", "U"))
        assert application.confirm_state is None
        assert application.status_line()[0] == "No read entries in view"
        assert not [name for name, _ in client.calls if name == "set_entries_status"]
    finally:
        cache.close()


def test_entrylist_commands_accept_target_args_and_completion() -> None:
    entries = [
        make_entry(
            1,
            feed_id=11,
            feed_title="Alpha Feed",
            category_id=1,
            category_title="News",
            title="Alpha entry",
        ),
        make_entry(
            2,
            feed_id=12,
            feed_title="Beta Feed",
            category_id=1,
            category_title="News",
            title="Beta entry",
        ),
    ]
    client = FakeClient(entries)
    application, cache = make_app(client)
    try:
        cache.store_categories([{"id": 1, "title": "News"}])
        cache.store_feeds(
            [make_feed(11, "Alpha Feed", 1, "News"), make_feed(12, "Beta Feed", 1, "News")]
        )
        screen = push_entrylist(
            application, EntrySource.feed_source(make_feed(11, "Alpha Feed", 1, "News"))
        )
        assert application.wait_for_background(2.0)

        application.execute_command("refresh Alpha Feed")
        assert application.wait_for_background(2.0)
        assert ("refresh_feed", {"feed_id": 11}) in client.calls

        application.execute_command("refresh 12")
        assert application.wait_for_background(2.0)
        assert ("refresh_feed", {"feed_id": 12}) in client.calls

        application.execute_command("refresh News")
        assert application.wait_for_background(2.0)
        assert ("refresh_category", {"category_id": 1}) in client.calls

        application.execute_command("refresh all")
        assert application.wait_for_background(2.0)
        assert ("refresh_all_feeds", {}) in client.calls

        application.execute_command("refresh feed")
        assert application.wait_for_background(2.0)
        assert ("refresh_feed", {"feed_id": 11}) in client.calls

        application.execute_command("refresh NotThere")
        assert application.status_error is True
        assert "not found" in application.status_line()[0]

        application.execute_command("catchup Alpha Feed")
        assert application.confirm_state is not None
        assert "catch up feed" in application.confirm_state.message.casefold()
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("mark_feed_read", {"feed_id": 11}) in client.calls
        assert client._entry_ref(2)["status"] == "unread"

        application.execute_command("catchup all")
        assert application.confirm_state is not None
        application.handle_key(Key("y", "y"))
        assert application.wait_for_background(2.0)
        assert ("me", {}) in client.calls
        assert ("mark_user_as_read", {"user_id": 42}) in client.calls

        application.execute_command("catchup nope")
        assert application.status_error is True
        assert "not found" in application.status_line()[0]

        application.open_command_prompt()
        assert application.prompt is not None
        completer = application.prompt.editor.completer
        assert completer is not None
        assert "save-entry" in completer("s")
        assert "sort" in completer("s")
        assert "search" in completer("s")
        assert "browser" in completer("b")
        application.handle_key(Key("ESC"))
    finally:
        cache.close()



def test_catchup_keyword_and_named_targets_ignore_view_filters() -> None:
    def build_entries() -> list[dict[str, Any]]:
        return [
            make_entry(
                1,
                feed_id=11,
                feed_title="Alpha Feed",
                category_id=1,
                category_title="News",
                title="Match one",
            ),
            make_entry(
                2,
                feed_id=11,
                feed_title="Alpha Feed",
                category_id=1,
                category_title="News",
                title="Other unread",
            ),
            make_entry(
                3,
                feed_id=11,
                feed_title="Alpha Feed",
                category_id=1,
                category_title="News",
                title="Match read",
                status="read",
            ),
            make_entry(
                4,
                feed_id=12,
                feed_title="Beta Feed",
                category_id=1,
                category_title="News",
                title="Match beta",
            ),
            make_entry(
                5,
                feed_id=13,
                feed_title="Gamma Feed",
                category_id=2,
                category_title="Other",
                title="Match gamma",
            ),
        ]

    def setup(source: EntrySource) -> tuple[App, Cache, FakeClient, EntryListScreen]:
        client = FakeClient(build_entries())
        application, cache = make_app(client)
        cache.store_categories(
            [{"id": 1, "title": "News"}, {"id": 2, "title": "Other"}]
        )
        cache.store_feeds(
            [
                make_feed(11, "Alpha Feed", 1, "News"),
                make_feed(12, "Beta Feed", 1, "News"),
                make_feed(13, "Gamma Feed", 2, "Other"),
            ]
        )
        cache.store_entries(client.entries_data)
        screen = push_entrylist(application, source)
        assert application.wait_for_background(2.0)
        application.execute_command("search Match")
        assert application.wait_for_background(2.0)
        assert screen.view == "search"
        return application, cache, client, screen

    # Named catchup from a search view still catches up the whole feed.
    app, cache, client, screen = setup(
        EntrySource.feed_source(make_feed(11, "Alpha Feed", 1, "News"))
    )
    try:
        assert sorted(e["id"] for e in screen.entries) == [1]
        cache.store_entries(client.entries_data)
        app.execute_command("catchup Alpha Feed")
        assert app.confirm_state is not None
        assert "Catch up feed 'Alpha Feed'?" in app.confirm_state.message
        app.handle_key(Key("y", "y"))
        assert app.wait_for_background(2.0)
        assert ("mark_feed_read", {"feed_id": 11}) in client.calls
        assert client._entry_ref(2)["status"] == "read"
        assert client._entry_ref(4)["status"] == "unread"
        assert client._entry_ref(5)["status"] == "unread"
    finally:
        cache.close()

    # Keyword `feed` catches up the whole feed, not just search matches.
    app, cache, client, screen = setup(
        EntrySource.feed_source(make_feed(11, "Alpha Feed", 1, "News"))
    )
    try:
        app.execute_command("catchup feed")
        assert app.confirm_state is not None
        assert "Catch up feed 'Alpha Feed'?" in app.confirm_state.message
        app.handle_key(Key("y", "y"))
        assert app.wait_for_background(2.0)
        assert ("mark_feed_read", {"feed_id": 11}) in client.calls
        assert client._entry_ref(2)["status"] == "read"
        assert client._entry_ref(3)["status"] == "read"
        assert client._entry_ref(4)["status"] == "unread"
    finally:
        cache.close()

    # Keyword `category` catches up the whole category (both feeds in News)
    # even from a search view, and wrong source kinds report an error.
    app, cache, client, screen = setup(
        EntrySource.category_source({"id": 1, "title": "News"})
    )
    try:
        app.execute_command("catchup category")
        assert app.confirm_state is not None
        assert "Catch up category 'News'?" in app.confirm_state.message
        app.handle_key(Key("y", "y"))
        assert app.wait_for_background(2.0)
        assert ("mark_category_read", {"category_id": 1}) in client.calls
        assert client._entry_ref(2)["status"] == "read"
        assert client._entry_ref(4)["status"] == "read"
        assert client._entry_ref(5)["status"] == "unread"

        app.execute_command("catchup feed")
        assert app.status_error is True
        assert "not a feed" in app.status_line()[0]
    finally:
        cache.close()

    app, cache, client, screen = setup(
        EntrySource.feed_source(make_feed(11, "Alpha Feed", 1, "News"))
    )
    try:
        app.execute_command("catchup category")
        assert app.status_error is True
        assert "not a category" in app.status_line()[0]
    finally:
        cache.close()
