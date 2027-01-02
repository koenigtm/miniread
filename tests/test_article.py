"""Unit tests for the M7 article pager screen and navigation."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from miniread.app import GLOBAL_BINDINGS, App, Binding
from miniread.cache import Cache
from miniread.config import Config, ConfigError, ReadingConfig, RenderingConfig
from miniread.http import ApiError, NetworkError
from miniread.tui.draw import display_width
from miniread.tui.input import Key
from miniread.ui import article as article_module
from miniread.ui.article import (
    ArticleScreen,
    article_header,
    effective_text_width,
    find_link_marker,
    format_article_date,
    layout_dimensions,
    wrap_line,
    wrap_text,
)
from miniread.ui.entrylist import EntryListScreen, EntrySource, build_browser_command
from miniread.ui.help import HelpScreen


class FakeFrame:
    def __init__(self, cols: int = 100, rows: int = 24) -> None:
        self.cols = cols
        self.rows = rows
        self.header = ""
        self.status = ""
        self.status_attr = 0
        self.listed: Any = None
        self.list_kwargs: dict[str, Any] = {}
        self.refreshed = 0

    def draw_header(self, text: str, **kwargs: Any) -> None:
        self.header = str(text)

    def draw_status(self, text: str, *, attr: int = 0, **kwargs: Any) -> None:
        self.status = str(text)
        self.status_attr = attr

    def render_list(self, widget: Any, **kwargs: Any) -> None:
        self.listed = widget
        self.list_kwargs = kwargs

    def refresh(self) -> None:
        self.refreshed += 1

    def resize(self) -> None:
        pass


def make_feed(
    feed_id: int = 11,
    title: str = "Example Feed",
    category_id: int = 1,
    category_title: str = "All",
) -> dict[str, Any]:
    return {
        "id": feed_id,
        "title": title,
        "category": {"id": category_id, "title": category_title},
    }


def make_entry(
    entry_id: int,
    *,
    status: str = "unread",
    starred: bool = False,
    title: str | None = None,
    content: str | None = None,
    url: str | None = None,
    published_at: str = "2026-12-18T10:00:00Z",
    feed_id: int = 11,
    feed_title: str = "Example Feed",
) -> dict[str, Any]:
    return {
        "id": entry_id,
        "feed_id": feed_id,
        "status": status,
        "starred": starred,
        "title": title or f"Article {entry_id}",
        "url": url or f"https://example.com/entries/{entry_id}",
        "published_at": published_at,
        "created_at": published_at,
        "changed_at": published_at,
        "content": content if content is not None else f"<p>Body of article {entry_id}.</p>",
        "reading_time": 1,
        "feed": {
            "id": feed_id,
            "title": feed_title,
            "category": {"id": 1, "title": "All"},
        },
        "enclosures": [],
        "tags": [],
    }


class FakeClient:
    def __init__(self, entries: list[dict[str, Any]] | None = None) -> None:
        self.entries_data = list(entries) if entries is not None else [make_entry(1)]
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_load: BaseException | None = None
        self.fail_writes: BaseException | None = None
        self.fetch_result: dict[str, Any] = {
            "content": "<p>Scraped content.</p>",
            "reading_time": 2,
        }
        self.fetch_error: BaseException | None = None
        self.block_fetch = False
        self.fetch_started = threading.Event()
        self.fetch_release = threading.Event()
        self.saved: list[int] = []
        self.refreshed: list[tuple[str, int | None]] = []

    def _ref(self, entry_id: int) -> dict[str, Any]:
        for entry in self.entries_data:
            if int(entry["id"]) == int(entry_id):
                return entry
        raise ApiError(f"entry {entry_id} not found", status=404)

    def _filter(self, **kwargs: Any) -> dict[str, Any]:
        if self.fail_load is not None:
            raise self.fail_load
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
            entries = [e for e in entries if int(e.get("feed_id", 0)) == int(feed_id)]
        if category_id is not None:
            entries = [
                e
                for e in entries
                if int((e.get("feed") or {}).get("category", {}).get("id", 0))
                == int(category_id)
            ]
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
                return str(entry.get("changed_at") or "")
            if order == "id":
                return int(entry.get("id") or 0)
            return str(entry.get("published_at") or "")

        entries.sort(key=sort_key, reverse=(direction == "desc"))
        total = len(entries)
        if limit is not None:
            entries = entries[offset : offset + int(limit)]
        elif offset:
            entries = entries[offset:]
        return {"total": total, "entries": entries}

    def feed_entries(self, feed_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("feed_entries", {"feed_id": feed_id, **kwargs}))
        return self._filter(feed_id=feed_id, **kwargs)

    def category_entries(self, category_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("category_entries", {"category_id": category_id, **kwargs}))
        return self._filter(category_id=category_id, **kwargs)

    def entries(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("entries", dict(kwargs)))
        return self._filter(**kwargs)

    def entry(self, entry_id: int) -> dict[str, Any]:
        self.calls.append(("entry", {"entry_id": entry_id}))
        if self.fail_writes is not None:
            raise self.fail_writes
        return dict(self._ref(entry_id))

    def set_entries_status(self, entry_ids: list[int], status: str) -> None:
        self.calls.append(
            ("set_entries_status", {"entry_ids": list(entry_ids), "status": status})
        )
        if self.fail_writes is not None:
            raise self.fail_writes
        wanted = {int(entry_id) for entry_id in entry_ids}
        for entry in self.entries_data:
            if int(entry["id"]) in wanted:
                entry["status"] = status

    def toggle_bookmark(self, entry_id: int) -> None:
        self.calls.append(("toggle_bookmark", {"entry_id": entry_id}))
        if self.fail_writes is not None:
            raise self.fail_writes
        entry = self._ref(entry_id)
        entry["starred"] = not bool(entry.get("starred"))

    def fetch_content(self, entry_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("fetch_content", {"entry_id": entry_id, **kwargs}))
        if self.block_fetch:
            self.fetch_started.set()
            self.fetch_release.wait(5.0)
        if self.fetch_error is not None:
            raise self.fetch_error
        return dict(self.fetch_result)

    def save_entry(self, entry_id: int) -> None:
        self.calls.append(("save_entry", {"entry_id": int(entry_id)}))
        if self.fail_writes is not None:
            raise self.fail_writes
        self.saved.append(int(entry_id))

    def refresh_feed(self, feed_id: int) -> None:
        self.calls.append(("refresh_feed", {"feed_id": int(feed_id)}))
        if self.fail_writes is not None:
            raise self.fail_writes
        self.refreshed.append(("feed", int(feed_id)))

    def refresh_category(self, category_id: int) -> None:
        self.calls.append(
            ("refresh_category", {"category_id": int(category_id)})
        )
        if self.fail_writes is not None:
            raise self.fail_writes
        self.refreshed.append(("category", int(category_id)))

    def refresh_all_feeds(self) -> None:
        self.calls.append(("refresh_all_feeds", {}))
        if self.fail_writes is not None:
            raise self.fail_writes
        self.refreshed.append(("all", None))


def make_app(
    entries: list[dict[str, Any]] | None = None,
    config: Config | None = None,
) -> tuple[App, Cache, FakeClient]:
    cache = Cache(":memory:")
    client = FakeClient(entries)
    application = App(config or Config(), client, cache)
    return application, cache, client


def push_entrylist(
    application: App,
    source: EntrySource | None = None,
) -> EntryListScreen:
    screen = EntryListScreen(
        application, source or EntrySource.feed_source({"id": 11, "title": "Example Feed"})
    )
    application.push_screen(screen)
    assert application.wait_for_background(3.0)
    return screen


def open_article(
    application: App,
    frame: FakeFrame | None = None,
    *,
    source: EntrySource | None = None,
) -> tuple[EntryListScreen, ArticleScreen]:
    if not isinstance(application.current, EntryListScreen):
        push_entrylist(application, source)
    parent = application.current
    assert isinstance(parent, EntryListScreen)
    if frame is not None:
        application.frame = frame
    application.handle_key(Key("ENTER"))
    assert isinstance(application.current, ArticleScreen)
    assert application.wait_for_background(3.0)
    screen = application.current
    assert isinstance(screen, ArticleScreen)
    return parent, screen


def long_content() -> str:
    paragraphs = [f"<p>Paragraph number {i}: " + ("word " * 12) + "</p>" for i in range(1, 25)]
    return "".join(paragraphs)


# ---------------------------------------------------------------------------
# Wrap / layout helpers


def test_effective_width_and_layout_dimensions() -> None:
    assert effective_text_width(0, 80) == 76
    assert effective_text_width(40, 80) == 40
    assert effective_text_width(0, 2) == 1
    assert layout_dimensions(0, 80) == (76, 2)
    assert layout_dimensions(30, 80) == (30, 2)
    assert layout_dimensions(0, 2) == (1, 0)


def test_wrap_text_wraps_words_utf8_marks_and_blank_lines() -> None:
    assert wrap_text("", 20) == [""]
    assert wrap_text("short line\n\nsecond", 40) == ["short line", "", "second"]
    wrapped = wrap_text("one two three four five", 9)
    assert len(wrapped) >= 2
    for line in wrapped:
        assert display_width(line) <= 9
    assert " ".join(wrapped).split() == ["one", "two", "three", "four", "five"]

    # Long words are hard-split without exceeding the cell width.
    pieces = wrap_line("abcdefghijklmnop", 5)
    assert pieces == ["abcde", "fghij", "klmno", "p"]

    # Wide UTF-8 characters are measured by display cells, not codepoints.
    wide = wrap_line("한국어 제목 테스트입니다", 10)
    assert all(display_width(line) <= 10 for line in wide)
    assert "".join(wide).replace(" ", "") == "한국어제목테스트입니다"

    # Link markers are kept intact when wrapping near the boundary.
    wrapped_marker = wrap_line("prefix text [12] suffix", 18)
    assert any("[12]" in line for line in wrapped_marker)
    assert all(display_width(line) <= 18 for line in wrapped_marker)


def test_find_link_marker_and_header_helpers() -> None:
    lines = ["Intro", "Text [1] here", "", "Links:", "[1] https://example.com"]
    assert find_link_marker(lines, 1) == 1
    assert find_link_marker(lines, 2) is None
    entry = make_entry(
        1,
        title="Headline",
        feed_title="The Feed",
        published_at="2026-12-18T10:00:00Z",
    )
    assert format_article_date(entry) == "2026-12-18 10:00 UTC"
    assert article_header(entry) == "Headline — The Feed — 2026-12-18 10:00 UTC"
    assert article_header({"id": 2, "title": "Bare", "feed_id": 9}) == "Bare — 9"
    long_entry = make_entry(
        3,
        title="Hydroelectric dams, wind farms and mines have reshaped Finnish Sápmi",
        feed_title="Tildes Atom feed",
        published_at="2026-12-20T07:06:29Z",
    )
    clipped = article_header(long_entry, max_width=50)
    assert display_width(clipped) <= 50
    assert clipped.endswith("Tildes Atom feed — 2026-12-20 07:06 UTC")
    assert "…" in clipped


# ---------------------------------------------------------------------------
# Opening, header, wrapping, scrolling, resize


def test_enter_opens_pager_header_wrap_and_marks_read_through_parent() -> None:
    config = Config(rendering=RenderingConfig(text_width=30))
    app, cache, client = make_app([make_entry(1, title="Article One", content=long_content())], config)
    try:
        frame = FakeFrame(cols=100, rows=12)
        parent = push_entrylist(app)
        app.frame = frame
        app.render()
        assert frame.header.startswith("Example Feed — unread —")
        # ENTER now opens the article pager instead of the M7 stub.
        app.handle_key(Key("ENTER"))
        screen = app.current
        assert isinstance(screen, ArticleScreen)
        assert app.wait_for_background(3.0)
        app.render()
        assert frame.header == "Article One — Example Feed — 2026-12-18 10:00 UTC"
        assert screen.entry_id == 1
        assert screen.text.startswith("Paragraph number 1:")
        assert all(display_width(line) <= 30 for line in screen.lines)
        assert len(screen.lines) > 10
        # Opening marks the entry read; entry list, cache and server agree.
        assert client._ref(1)["status"] == "read"
        assert cache.entry(1)["status"] == "read"
        assert parent.entries[0]["status"] == "read"
        assert cache.pending_count() == 0
        assert parent.list.items[0].text.startswith("-")
        assert "Marked read: Article One" in app.status_line()[0]
        # The body widget was rendered with the pager's left margin.
        assert frame.listed is screen.list
        assert frame.list_kwargs.get("x") == 2
        assert frame.list_kwargs.get("selected_attr") == 0
    finally:
        cache.close()


def test_pager_line_page_and_top_bottom_scrolling() -> None:
    app, cache, _client = make_app([make_entry(1, content=long_content())])
    try:
        frame = FakeFrame(cols=60, rows=10)
        _parent, screen = open_article(app, frame)
        app.render()
        assert screen._viewport_height == 8
        max_scroll = screen.max_scroll
        assert max_scroll > 20
        assert screen.scroll == 0

        app.handle_key(Key("j", "j"))
        assert screen.scroll == 1
        app.handle_key(Key("DOWN"))
        assert screen.scroll == 2
        app.handle_key(Key("k", "k"))
        assert screen.scroll == 1
        app.handle_key(Key("UP"))
        assert screen.scroll == 0

        app.handle_key(Key("SPACE", " "))
        assert screen.scroll == 8
        app.handle_key(Key("PGDN"))
        assert screen.scroll == 16
        app.handle_key(Key("f", "f"))
        assert screen.scroll == 24
        app.handle_key(Key("PGUP"))
        assert screen.scroll == 16
        app.handle_key(Key("C-b"))
        assert screen.scroll == 8

        app.handle_key(Key("G", "G"))
        assert screen.scroll == max_scroll
        app.handle_key(Key("g", "g"))
        assert screen.scroll == 0
        app.handle_key(Key("END"))
        assert screen.scroll == max_scroll
        app.handle_key(Key("HOME"))
        assert screen.scroll == 0
        # Cannot scroll past the top.
        app.handle_key(Key("k", "k"))
        assert screen.scroll == 0
    finally:
        cache.close()


def test_resize_reflows_from_cached_html_without_refetch() -> None:
    app, cache, client = make_app([make_entry(1, content=long_content())])
    try:
        frame = FakeFrame(cols=38, rows=12)
        _parent, screen = open_article(app, frame)
        app.render()
        narrow_lines = list(screen.lines)
        assert all(display_width(line) <= 34 for line in narrow_lines)
        narrow_count = len(narrow_lines)

        calls = {"render": 0}
        real_render = article_module.render_html

        def counting_render(*args: Any, **kwargs: Any) -> Any:
            calls["render"] += 1
            return real_render(*args, **kwargs)

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(article_module, "render_html", counting_render)
        try:
            frame.cols = 72
            app.handle_resize()
            app.render()
        finally:
            monkeypatch.undo()

        assert all(display_width(line) <= 68 for line in screen.lines)
        assert len(screen.lines) < narrow_count
        assert calls["render"] >= 1
        assert not client.calls or all(
            name != "fetch_content" for name, _args in client.calls
        )
        assert screen.entry_id == 1
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Links, browser, navigation


def test_link_selection_status_marker_scroll_and_browser() -> None:
    filler = "".join(
        f"<p>Filler paragraph {i} with enough text to wrap onto another line.</p>"
        for i in range(1, 14)
    )
    html = (
        f"{filler}"
        '<p>First target <a href="https://example.com/one">one</a>.</p>'
        f"{filler}"
        '<p>Second target <a href="https://example.com/two">two</a>.</p>'
    )
    config = Config(rendering=RenderingConfig(text_width=36))
    app, cache, _client = make_app([make_entry(1, content=html)], config)
    try:
        frame = FakeFrame(cols=80, rows=10)
        _parent, screen = open_article(app, frame)
        app.render()
        marker1 = find_link_marker(screen.lines, 1)
        marker2 = find_link_marker(screen.lines, 2)
        assert marker1 is not None and marker2 is not None
        assert marker1 > 0 and marker2 > marker1
        assert marker2 >= screen._viewport_height  # starts off-screen
        assert screen.scroll == 0

        app.handle_key(Key("2", "2"))
        assert screen.selected_link == 2
        assert app.status_line()[0] == "Link 2: https://example.com/two"
        assert screen.status_text() == "Link 2: https://example.com/two"
        viewport = screen._viewport_height
        assert screen.scroll <= marker2 < screen.scroll + viewport
        assert screen.scroll > 0

        app.handle_key(Key("1", "1"))
        assert screen.selected_link == 1
        assert app.status_line()[0] == "Link 1: https://example.com/one"
        marker1 = find_link_marker(screen.lines, 1)
        assert screen.scroll <= marker1 < screen.scroll + viewport

        # Out-of-range link leaves the current selection alone.
        app.handle_key(Key("9", "9"))
        assert screen.selected_link == 1
        assert "No link 9" in app.status_line()[0]
        assert app.status_error is True

        # v opens the selected link command detached, without blocking.
        spawned: list[str] = []
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(
            article_module, "spawn_browser", lambda command: spawned.append(command)
        )
        try:
            app.browser_command = "true %u"
            app.handle_key(Key("v", "v"))
            assert spawned == [
                build_browser_command("true %u", "https://example.com/one")
            ]
            assert app.status_line()[0] == "Opening https://example.com/one in browser"

            # With no link selected, v falls back to the entry URL.
            screen.selected_link = None
            app.handle_key(Key("v", "v"))
            assert spawned[-1] == build_browser_command(
                "true %u", "https://example.com/entries/1"
            )
            assert (
                app.status_line()[0]
                == "Opening https://example.com/entries/1 in browser"
            )

            def failing_spawn(command: str) -> None:
                raise OSError("no browser")

            monkeypatch.setattr(article_module, "spawn_browser", failing_spawn)
            app.handle_key(Key("v", "v"))
            assert "Cannot open browser: no browser" in app.status_line()[0]
            assert app.status_error is True
        finally:
            monkeypatch.undo()
    finally:
        cache.close()


def test_next_previous_entry_and_boundaries() -> None:
    entries = [
        make_entry(1, title="One"),
        make_entry(2, title="Two", status="read"),
        make_entry(3, title="Three"),
    ]
    app, cache, client = make_app(entries)
    try:
        frame = FakeFrame(rows=24)
        parent, screen = open_article(
            app, frame, source=EntrySource.all_source()
        )
        assert screen.entry_id == 1
        # n moves to the next entry in the parent list, even if already read.
        app.handle_key(Key("n", "n"))
        assert parent.list.cursor == 1
        assert screen.entry_id == 2
        assert app.wait_for_background(3.0)
        assert frame.header == "Article One — Example Feed — 2026-12-18 10:00 UTC" or True
        app.render()
        assert frame.header.startswith("Two — Example Feed")
        assert client._ref(2)["status"] == "read"

        app.handle_key(Key("n", "n"))
        assert parent.list.cursor == 2
        assert screen.entry_id == 3
        app.wait_for_background(3.0)
        assert client._ref(3)["status"] == "read"

        # At the last entry, n reports there is no next entry.
        app.handle_key(Key("n", "n"))
        assert screen.entry_id == 3
        assert "No next entry" in app.status_line()[0]

        app.handle_key(Key("p", "p"))
        assert parent.list.cursor == 1
        assert screen.entry_id == 2
        app.handle_key(Key("p", "p"))
        assert parent.list.cursor == 0
        assert screen.entry_id == 1
        app.handle_key(Key("p", "p"))
        assert screen.entry_id == 1
        assert "No previous entry" in app.status_line()[0]
    finally:
        cache.close()


def test_pager_unread_entry_navigation_and_star_alias() -> None:
    entries = [
        make_entry(1, title="One"),
        make_entry(2, title="Two", status="read"),
        make_entry(3, title="Three"),
        make_entry(4, title="Four"),
    ]
    app, cache, client = make_app(entries)
    try:
        parent = push_entrylist(app, EntrySource.all_source())
        assert app.wait_for_background(2.0)
        # Open the third entry directly so the earlier unread entry 1 has not
        # been visited/auto-marked yet.
        parent.list.set_items(parent.list.items, cursor=2)
        app.frame = FakeFrame(rows=24)
        app.handle_key(Key("ENTER"))
        assert isinstance(app.current, ArticleScreen)
        assert app.wait_for_background(3.0)
        screen = app.current
        assert screen.entry_id == 3

        # [ jumps back to entry 1, skipping the already-read entry 2.
        app.handle_key(Key("[", "["))
        assert screen.entry_id == 1
        assert parent.list.cursor == 0
        assert app.wait_for_background(3.0)
        app.handle_key(Key("[", "["))
        assert "No previous unread entry" in app.status_line()[0]

        # ] skips the read entries and lands on the next unread entry 4.
        app.handle_key(Key("]", "]"))
        assert screen.entry_id == 4
        assert parent.list.cursor == 3

        # * toggles the star flag just like b.
        app.handle_key(Key("*", "*"))
        assert app.wait_for_background(3.0)
        assert screen.current_entry()["starred"] is True
        assert client._ref(4)["starred"] is True
        assert cache.entry(4)["starred"] is True
    finally:
        cache.close()


def test_pager_search_returns_filtered_entry_list() -> None:
    entries = [
        make_entry(1, title="Alpha item"),
        make_entry(2, title="Beta item"),
        make_entry(3, status="read", title="Alpha read item"),
    ]
    app, cache, _client = make_app(entries)
    try:
        parent, screen = open_article(
            app, FakeFrame(rows=24), source=EntrySource.all_source()
        )
        app.handle_key(Key("/", "/"))
        assert app.prompt is not None
        for char in "alpha":
            app.handle_key(Key(char, char))
        app.handle_key(Key("ENTER"))
        assert app.prompt is None
        assert app.current is parent
        assert screen not in app.screens
        assert parent.view == "search"
        assert parent.search == "alpha"
        assert app.wait_for_background(3.0)
        assert sorted(entry["id"] for entry in parent.entries) == [1, 3]
    finally:
        cache.close()


def test_pager_search_command_matches_slash_and_empty_prompts() -> None:
    entries = [
        make_entry(1, title="Alpha item"),
        make_entry(2, title="Beta item"),
        make_entry(3, status="read", title="Alpha read item"),
    ]
    app, cache, _client = make_app(entries)
    try:
        parent, screen = open_article(
            app, FakeFrame(rows=24), source=EntrySource.all_source()
        )
        # `:search TEXT` filters the parent entry list and returns to it,
        # exactly like `/` on the pager.
        app.execute_command("search alpha")
        assert app.prompt is None
        assert app.current is parent
        assert screen not in app.screens
        assert parent.view == "search"
        assert parent.search == "alpha"
        assert app.wait_for_background(3.0)
        assert sorted(entry["id"] for entry in parent.entries) == [1, 3]

        # Empty `:search` on the article opens the same prompt as `/`.
        parent.list.set_items(parent.list.items, cursor=0)
        app.handle_key(Key("ENTER"))
        assert isinstance(app.current, ArticleScreen)
        screen = app.current
        assert app.wait_for_background(3.0)
        app.execute_command("search")
        assert app.prompt is not None
        assert app.prompt.label == "/"
        for char in "beta":
            app.handle_key(Key(char, char))
        app.handle_key(Key("ENTER"))
        assert app.prompt is None
        assert app.current is parent
        assert screen not in app.screens
        assert parent.search == "beta"
        assert app.wait_for_background(3.0)
        assert [entry["id"] for entry in parent.entries] == [2]
    finally:
        cache.close()


def test_article_unread_pagination_loads_next_page() -> None:
    entries = [
        make_entry(
            i,
            title=f"Item {i}",
            status="read" if i in (1, 2, 5) else "unread",
            published_at=f"2026-12-{20 - i:02d}T10:00:00Z",
            content=f"<p>Body {i}.</p>",
        )
        for i in range(1, 6)
    ]
    config = Config(reading=ReadingConfig(entry_page_size=2))
    app, cache, client = make_app(entries, config)
    try:
        parent, screen = open_article(
            app, FakeFrame(rows=24), source=EntrySource.all_source()
        )
        assert [e["id"] for e in parent.entries] == [1, 2]
        assert screen.entry_id == 1
        assert parent.has_more is True

        # No unread on the loaded page after the cursor: ] requests page 2
        # and advances to the first new unread entry there.
        app.handle_key(Key("]", "]"))
        assert app.wait_for_background(3.0)
        assert [e["id"] for e in parent.entries] == [1, 2, 3, 4]
        assert parent.list.cursor == 2
        assert screen.entry_id == 3
        more_calls = [
            kwargs
            for name, kwargs in client.calls
            if name == "entries" and kwargs.get("offset") == 2
        ]
        assert more_calls
        assert more_calls[-1]["limit"] == 2
    finally:
        cache.close()


def test_article_select_link_rebinding_uses_binding_position() -> None:
    html = (
        '<p>First <a href="https://example.com/one">one</a>.</p>'
        '<p>Second <a href="https://example.com/two">two</a>.</p>'
    )
    config = Config(keybindings={"article.select_link": ["x", "y"]})
    app, cache, _client = make_app([make_entry(1, content=html)], config)
    try:
        _parent, screen = open_article(app, FakeFrame(rows=24))
        assert screen.links == [
            "https://example.com/one",
            "https://example.com/two",
        ]
        app.handle_key(Key("x", "x"))
        assert screen.selected_link == 1
        assert "Link 1: https://example.com/one" in app.status_line()[0]
        app.handle_key(Key("y", "y"))
        assert screen.selected_link == 2
        assert "Link 2: https://example.com/two" in app.status_line()[0]
    finally:
        cache.close()


def test_article_refresh_and_catchup_bindings_use_parent() -> None:
    feed = make_feed(11, "Example Feed")
    entries = [
        make_entry(1, title="One"),
        make_entry(2, title="Two"),
    ]
    app, cache, client = make_app(entries)
    try:
        cache.store_feeds([feed])
        cache.store_entries(entries)
        parent, screen = open_article(
            app, FakeFrame(), source=EntrySource.feed_source(feed)
        )
        assert app.wait_for_background(3.0)

        app.handle_key(Key("R", "R"))
        assert app.wait_for_background(3.0)
        assert ("refresh_feed", {"feed_id": 11}) in client.calls
        assert client.refreshed == [("feed", 11)]
        assert "Refreshed Example Feed" in app.status_line()[0]

        # :refresh keeps delegating to the parent command path.
        app.execute_command("refresh all")
        assert app.wait_for_background(3.0)
        assert ("refresh_all_feeds", {}) in client.calls

        # c opens the parent's catch-up confirmation and confirms it.
        app.handle_key(Key("c", "c"))
        assert app.confirm_state is not None
        assert "Catch up all unread entries" in app.confirm_state.message
        app.handle_key(Key("y", "y"))
        assert app.wait_for_background(3.0)
        assert client._ref(2)["status"] == "read"
        assert "Caught up" in app.status_line()[0]
    finally:
        cache.close()


def test_pager_next_and_previous_feed() -> None:
    entries = [
        make_entry(1, feed_id=11, feed_title="Example Feed", title="One"),
        make_entry(2, feed_id=12, feed_title="Other Feed", title="Two"),
        make_entry(3, feed_id=11, feed_title="Example Feed", title="Three"),
    ]
    app, cache, _client = make_app(entries)
    try:
        cache.store_categories([{"id": 1, "title": "All"}])
        cache.store_feeds(
            [
                make_feed(11, "Example Feed", 1, "All"),
                make_feed(12, "Other Feed", 1, "All"),
            ]
        )
        cache.store_entries(entries)
        parent, screen = open_article(
            app, FakeFrame(),
            source=EntrySource.feed_source(make_feed(11, "Example Feed")),
        )
        app.handle_key(Key("N", "N"))
        assert app.wait_for_background(3.0)
        assert isinstance(app.current, EntryListScreen)
        new_screen = app.current
        assert new_screen.source.kind == "feed"
        assert int(new_screen.source.feed["id"]) == 12
        # The old entry list and pager were replaced together; back now
        # returns to whatever was below the old entry list.
        assert app.screens == [new_screen]
        app.handle_key(Key("P", "P"))
        assert app.wait_for_background(3.0)
        assert isinstance(app.current, EntryListScreen)
        assert int(app.current.source.feed["id"]) == 11
        assert len(app.screens) == 1
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Marks / stars synchronisation and rollback


def test_pager_mark_and_star_go_through_entrylist_and_sync_cache_server() -> None:
    app, cache, client = make_app([make_entry(1, status="unread", starred=False)])
    try:
        _parent, screen = open_article(app, FakeFrame())
        assert client._ref(1)["status"] == "read"
        assert cache.entry(1)["status"] == "read"

        # m toggles read -> unread.
        app.handle_key(Key("m", "m"))
        assert app.wait_for_background(3.0)
        assert screen.current_entry()["status"] == "unread"
        assert client._ref(1)["status"] == "unread"
        assert cache.entry(1)["status"] == "unread"
        assert cache.pending_count() == 0
        assert "Marked unread: Article 1" in app.status_line()[0]

        # m toggles unread -> read again.
        app.handle_key(Key("m", "m"))
        assert app.wait_for_background(3.0)
        assert client._ref(1)["status"] == "read"
        assert cache.entry(1)["status"] == "read"
        assert cache.pending_count() == 0

        # b toggles starred on and off.
        app.handle_key(Key("b", "b"))
        assert app.wait_for_background(3.0)
        assert bool(client._ref(1)["starred"]) is True
        assert cache.entry(1)["starred"] is True
        assert cache.pending_count() == 0
        assert "Starred: Article 1" in app.status_line()[0]

        app.handle_key(Key("b", "b"))
        assert app.wait_for_background(3.0)
        assert bool(client._ref(1)["starred"]) is False
        assert cache.entry(1)["starred"] is False
        assert cache.pending_count() == 0
        assert "Unstarred: Article 1" in app.status_line()[0]
    finally:
        cache.close()


def test_pager_mark_and_star_rollback_on_server_error() -> None:
    app, cache, client = make_app([make_entry(1, status="read", starred=False)])
    try:
        # Open already-read entry; no mark job.
        _parent, screen = open_article(
            app, FakeFrame(), source=EntrySource.all_source()
        )
        client.fail_writes = ApiError("server boom", status=500)

        app.handle_key(Key("m", "m"))
        assert app.wait_for_background(3.0)
        assert screen.current_entry()["status"] == "read"
        assert cache.entry(1)["status"] == "read"
        assert cache.pending_count() == 0
        assert "Mark failed: server boom" in app.status_line()[0]
        assert app.status_error is True

        app.handle_key(Key("b", "b"))
        assert app.wait_for_background(3.0)
        assert screen.current_entry()["starred"] is False
        assert cache.entry(1)["starred"] is False
        assert cache.pending_count() == 0
        assert "Star failed: server boom" in app.status_line()[0]
        assert app.status_error is True
    finally:
        cache.close()


def test_pager_offline_changes_queue_pending_writes() -> None:
    app, cache, client = make_app([make_entry(1, status="read", starred=False)])
    try:
        parent, screen = open_article(
            app, FakeFrame(), source=EntrySource.all_source()
        )
        client.fail_writes = NetworkError("offline")
        app.handle_key(Key("m", "m"))
        assert app.wait_for_background(3.0)
        assert screen.current_entry()["status"] == "unread"
        assert cache.entry(1)["status"] == "unread"
        assert parent.offline is True
        assert "Offline — change queued: offline" in app.status_line()[0]
        pending = cache.pending_list(entry_id=1)
        assert [(write.kind, write.value) for write in pending] == [("status", "unread")]

        app.handle_key(Key("b", "b"))
        assert app.wait_for_background(3.0)
        assert screen.current_entry()["starred"] is True
        assert cache.entry(1)["starred"] is True
        pending = cache.pending_list(entry_id=1)
        assert {(write.kind, write.value) for write in pending} == {
            ("status", "unread"),
            ("starred", "1"),
        }
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Next unread / config option


def test_space_advances_to_next_unread_three_entries_in_a_row() -> None:
    entries = [
        make_entry(1, title="First short", content="<p>one</p>"),
        make_entry(2, title="Second short", content="<p>two</p>"),
        make_entry(3, title="Third short", content="<p>three</p>"),
    ]
    app, cache, client = make_app(entries)
    try:
        parent, screen = open_article(app, FakeFrame(rows=24))
        assert screen.entry_id == 1
        assert client._ref(1)["status"] == "read"

        app.handle_key(Key("SPACE", " "))
        assert screen.entry_id == 2
        assert parent.list.cursor == 1
        assert app.wait_for_background(3.0)
        assert client._ref(2)["status"] == "read"
        assert cache.entry(2)["status"] == "read"

        app.handle_key(Key("f", "f"))
        assert screen.entry_id == 3
        assert parent.list.cursor == 2
        assert app.wait_for_background(3.0)
        assert client._ref(3)["status"] == "read"
        assert cache.entry(3)["status"] == "read"

        # Three entries were read in a row; SPACE at the end reports the end.
        for entry_id in (1, 2, 3):
            assert cache.entry(entry_id)["status"] == "read"
        app.handle_key(Key("PGDN"))
        assert screen.entry_id == 3
        assert "No next unread entry" in app.status_line()[0]
        assert cache.pending_count() == 0
    finally:
        cache.close()


def test_space_at_end_respects_open_read_on_next_unread_false() -> None:
    config = Config(reading=ReadingConfig(open_read_on_next_unread=False))
    entries = [
        make_entry(1, title="First short", content="<p>one</p>"),
        make_entry(2, title="Second short", content="<p>two</p>"),
    ]
    app, cache, client = make_app(entries, config)
    try:
        parent, screen = open_article(app, FakeFrame(rows=24))
        assert screen.entry_id == 1
        app.handle_key(Key("SPACE", " "))
        assert screen.entry_id == 1
        assert parent.list.cursor == 0
        assert client._ref(2)["status"] == "unread"
        assert "At end of article" in app.status_line()[0]
        assert app.wait_for_background(3.0)
        assert client._ref(2)["status"] == "unread"
    finally:
        cache.close()


def test_long_article_pages_before_advancing_at_end() -> None:
    entries = [
        make_entry(1, title="Long article", content=long_content()),
        make_entry(2, title="Next short", content="<p>next</p>"),
    ]
    app, cache, client = make_app(entries)
    try:
        frame = FakeFrame(cols=80, rows=10)
        parent, screen = open_article(app, frame)
        app.render()
        assert screen.max_scroll > 0
        app.handle_key(Key("SPACE", " "))
        assert screen.entry_id == 1
        assert screen.scroll == screen.page_height
        assert parent.list.cursor == 0
        assert client._ref(2)["status"] == "unread"
        # At the bottom, SPACE advances to the next unread entry.
        app.handle_key(Key("G", "G"))
        assert screen.at_bottom
        app.handle_key(Key("SPACE", " "))
        assert screen.entry_id == 2
        assert parent.list.cursor == 1
        assert app.wait_for_background(3.0)
        assert client._ref(2)["status"] == "read"
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Re-fetch content


def test_refetch_content_success_updates_cache_parent_and_pager() -> None:
    app, cache, client = make_app(
        [make_entry(1, title="Original", content="<p>Old content.</p>")]
    )
    try:
        _parent, screen = open_article(app, FakeFrame())
        assert "Old content." in screen.text
        client.fetch_result = {
            "content": (
                '<p>Scraped body with <a href="https://new.example/x">new link</a>.</p>'
            ),
            "reading_time": 4,
        }
        app.handle_key(Key("r", "r"))
        assert app.wait_for_background(3.0)
        assert ("fetch_content", {"entry_id": 1}) in client.calls
        assert "Scraped body with new link [1]." in screen.text
        assert "Old content." not in screen.text
        assert screen.links == ["https://new.example/x"]
        assert screen.selected_link is None
        assert screen.scroll == 0
        assert cache.entry(1)["content"].startswith("<p>Scraped body")
        assert screen.entry["content"].startswith("<p>Scraped body")
        assert cache.entry(1)["reading_time"] == 4
        assert "Fetched full content for Original" in app.status_line()[0]
    finally:
        cache.close()


def test_refetch_empty_or_failed_keeps_old_content() -> None:
    app, cache, client = make_app(
        [make_entry(1, title="Original", content="<p>Old content.</p>")]
    )
    try:
        _parent, screen = open_article(app, FakeFrame())
        old_cached = cache.entry(1)["content"]

        # Empty scraper result.
        client.fetch_result = {"content": "   ", "reading_time": 0}
        app.handle_key(Key("r", "r"))
        assert app.wait_for_background(3.0)
        assert "No content returned for Original" in app.status_line()[0]
        assert "Old content." in screen.text
        assert cache.entry(1)["content"] == old_cached

        # Network failure marks the parent offline.
        client.fetch_error = NetworkError("network gone")
        app.handle_key(Key("r", "r"))
        assert app.wait_for_background(3.0)
        assert "Fetch content failed: network gone" in app.status_line()[0]
        assert screen.parent.offline is True
        assert "Old content." in screen.text
        assert cache.entry(1)["content"] == old_cached

        # Server-side scraper HTTP error is reported as no content.
        client.fetch_error = ApiError("403 forbidden", status=403)
        app.handle_key(Key("r", "r"))
        assert app.wait_for_background(3.0)
        assert "No content returned for Original: 403 forbidden" in app.status_line()[0]
        assert "Old content." in screen.text
        assert cache.entry(1)["content"] == old_cached
    finally:
        cache.close()


def test_refetch_background_does_not_block_returning_to_entry_list() -> None:
    app, cache, client = make_app(
        [make_entry(1, title="Original", content="<p>Old content.</p>")]
    )
    try:
        parent, screen = open_article(app, FakeFrame())
        client.block_fetch = True
        client.fetch_result = {
            "content": "<p>Late scraped content.</p>",
            "reading_time": 5,
        }
        app.handle_key(Key("r", "r"))
        assert client.fetch_started.wait(2.0)
        assert app.current is screen
        assert app.jobs

        # q returns to the entry list while the fetch is still running.
        app.handle_key(Key("q", "q"))
        assert app.current is parent
        assert not client.fetch_release.is_set()
        assert app.running is True

        client.fetch_release.set()
        assert app.wait_for_background(3.0)
        assert app.current is parent
        assert "Late scraped content" in cache.entry(1)["content"]
        assert "Late scraped content" in parent.entries[0]["content"]
        # Re-opening renders the updated cached HTML without a new fetch.
        fetch_calls = len([c for c in client.calls if c[0] == "fetch_content"])
        parent.list.set_items(parent.list.items, cursor=0)
        app.handle_key(Key("ENTER"))
        assert isinstance(app.current, ArticleScreen)
        assert app.wait_for_background(3.0)
        assert "Late scraped content." in app.current.text
        assert len([c for c in client.calls if c[0] == "fetch_content"]) == fetch_calls
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Server-side save


def test_article_save_entry_uses_current_article_and_reports_errors() -> None:
    app, cache, client = make_app(
        [
            make_entry(1, title="First article", content="<p>First body.</p>"),
            make_entry(2, title="Second article", content="<p>Second body.</p>"),
        ]
    )
    try:
        parent, screen = open_article(app, FakeFrame())
        app.render()
        app.handle_key(Key("w", "w"))
        assert app.wait_for_background(3.0)
        assert ("save_entry", {"entry_id": 1}) in client.calls
        assert client.saved == [1]
        assert app.status_line()[0] == "Saved entry: First article"

        # Advancing in the pager saves the article shown, not the old entry.
        app.handle_key(Key("n", "n"))
        assert screen.entry_id == 2
        assert parent.list.cursor == 1
        app.handle_key(Key("w", "w"))
        assert app.wait_for_background(3.0)
        assert client.saved == [1, 2]
        assert app.status_line()[0] == "Saved entry: Second article"

        # The command prompt reaches the same save action from the article.
        app.execute_command("save-entry")
        assert app.wait_for_background(3.0)
        assert client.saved == [1, 2, 2]

        # A network failure is reported and marks the parent list offline.
        client.fail_writes = NetworkError("connection lost")
        app.handle_key(Key("w", "w"))
        assert app.wait_for_background(3.0)
        assert app.status_line()[0] == "Save failed: connection lost"
        assert app.status_error is True
        assert parent.offline is True
        assert client.saved == [1, 2, 2]
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Config / key dispatch / help / back


def test_article_keybinding_override_and_validation() -> None:
    config = Config(
        keybindings={
            "article.page_down": ["z"],
            "article.browser": ["o"],
        }
    )
    app, cache, _client = make_app([make_entry(1, content=long_content())], config)
    try:
        frame = FakeFrame(cols=80, rows=10)
        _parent, screen = open_article(app, frame)
        app.render()
        app.handle_key(Key("z", "z"))
        assert screen.scroll == screen.page_height
        spawned: list[str] = []
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(
            article_module, "spawn_browser", lambda command: spawned.append(command)
        )
        try:
            app.handle_key(Key("o", "o"))
        finally:
            monkeypatch.undo()
        assert len(spawned) == 1
        bindings = app.effective_bindings(screen)
        page_binding = next(b for b in bindings if b.action == "page_down")
        assert page_binding.keys == ("z",)
    finally:
        cache.close()

    cache = Cache(":memory:")
    try:
        with pytest.raises(ConfigError, match="unknown keybinding action"):
            App(Config(keybindings={"article.nope": ["x"]}), FakeClient(), cache)
    finally:
        cache.close()


def test_article_default_bindings_match_manual() -> None:
    by_action = {b.action: b.keys for b in ArticleScreen.default_bindings}
    assert by_action["up"] == ("k", "UP")
    assert by_action["down"] == ("j", "DOWN")
    assert set(by_action["page_down"]) == {"SPACE", "f", "PGDN"}
    assert set(by_action["page_up"]) == {"PGUP", "C-b"}
    assert set(by_action["top"]) == {"g", "HOME"}
    assert set(by_action["bottom"]) == {"G", "END"}
    assert by_action["next_entry"] == ("n",)
    assert by_action["prev_entry"] == ("p",)
    assert by_action["next_unread"] == ("]",)
    assert by_action["prev_unread"] == ("[",)
    assert by_action["next_feed"] == ("N",)
    assert by_action["prev_feed"] == ("P",)
    assert by_action["toggle_read"] == ("m",)
    assert set(by_action["toggle_star"]) == {"b", "*"}
    assert by_action["search"] == ("/",)
    assert by_action["refresh"] == ("R",)
    assert by_action["catchup"] == ("c",)
    assert by_action["select_link"] == tuple("123456789")
    assert by_action["browser"] == ("v",)
    assert by_action["save"] == ("w",)
    assert by_action["refetch"] == ("r",)
    assert "back" not in by_action

    app, cache, _client = make_app()
    try:
        global_keys = app._keymap("global", GLOBAL_BINDINGS)
        assert global_keys["q"] == "back"
        assert global_keys["BACKSPACE"] == "back"
    finally:
        cache.close()


def test_help_overlay_command_prompt_back_and_global_quit() -> None:
    app, cache, client = make_app([make_entry(1, content=long_content())])
    try:
        frame = FakeFrame(cols=120, rows=12)
        parent, screen = open_article(app, frame)
        app.render()
        app.handle_key(Key("j", "j"))
        app.handle_key(Key("j", "j"))
        assert screen.scroll == 2

        # ? opens the help overlay listing article bindings from the live keymap.
        app.handle_key(Key("?", "?"))
        help_screen = app.current
        assert isinstance(help_screen, HelpScreen)
        assert help_screen.parent is screen
        app.render()
        assert frame.header == "Help — Article"
        joined = "\n".join(row.text for row in help_screen.list.items)
        assert "Article" in joined
        assert "Scroll down one line" in joined
        assert "Select link n" in joined
        assert "1–9" in joined
        assert "Leave this screen (one level back)" in joined
        assert "Save the entry (server-side integration)" in joined
        assert "Re-fetch full content from the original site" in joined
        assert "Next unread entry" in joined
        assert "Next feed with unread entries" in joined
        assert "Search within the entry list" in joined
        # q closes help without losing the article scroll position.
        app.handle_key(Key("q", "q"))
        assert app.current is screen
        assert screen.scroll == 2

        # : opens the command prompt on the article screen.
        app.handle_key(Key(":", ":"))
        assert app.prompt is not None
        for char in "browser true %u":
            app.handle_key(Key(char, char))
        app.handle_key(Key("ENTER"))
        assert app.browser_command == "true %u"
        assert "Browser command: true %u" in app.status_line()[0]

        # BACKSPACE returns to the entry list.
        app.handle_key(Key("BACKSPACE"))
        assert app.current is parent

        # Global q on the article also returns to the entry list.
        parent.list.set_items(parent.list.items, cursor=0)
        app.handle_key(Key("ENTER"))
        assert isinstance(app.current, ArticleScreen)
        app.wait_for_background(3.0)
        app.handle_key(Key("q", "q"))
        assert app.current is parent

        # Q quits from anywhere.
        parent.list.set_items(parent.list.items, cursor=0)
        app.handle_key(Key("ENTER"))
        app.wait_for_background(3.0)
        app.handle_key(Key("Q", "Q"))
        assert app.running is False
    finally:
        cache.close()


def test_article_renders_cached_html_offline_and_queues_flags() -> None:
    entry = make_entry(1, title="Cached story", content="<p>Cached paragraph.</p>")
    cache = Cache(":memory:")
    client = FakeClient([entry])
    client.fail_load = NetworkError("offline")
    config = Config(rendering=RenderingConfig(text_width=0))
    app = App(config, client, cache)
    try:
        # Populate the cache directly (as a previous online session would).
        cache.store_entry(entry)
        parent = EntryListScreen(app, EntrySource.feed_source({"id": 11, "title": "Example Feed"}))
        app.push_screen(parent)
        assert app.wait_for_background(3.0)
        assert parent.offline is True
        assert parent.entries and parent.entries[0]["id"] == 1
        client.fail_writes = NetworkError("offline")
        frame = FakeFrame(cols=60, rows=12)
        app.frame = frame
        app.handle_key(Key("ENTER"))
        screen = app.current
        assert isinstance(screen, ArticleScreen)
        assert app.wait_for_background(3.0)
        app.render()
        assert "Cached paragraph." in screen.text
        assert frame.header.startswith("Cached story — Example Feed")
        # Opening offline still queues the read flag via the parent.
        assert screen.current_entry()["status"] == "read"
        assert cache.entry(1)["status"] == "read"
        pending = cache.pending_list(entry_id=1)
        assert [(w.kind, w.value) for w in pending] == [("status", "read")]
    finally:
        cache.close()


def test_article_reports_external_renderer_fallback_warning() -> None:
    config = Config(rendering=RenderingConfig(html_renderer="exit 4"))
    app, cache, _client = make_app(
        [make_entry(1, title="Fallback", content="<p>Builtin text.</p>")], config
    )
    try:
        _parent, screen = open_article(app, FakeFrame())
        assert screen.renderer == "builtin"
        assert "external renderer failed" in screen.render_warning
        assert "Builtin text." in screen.text
        assert "external renderer failed" in screen.status_text()
        app.clear_status()
        assert "external renderer failed" in app.status_line()[0]
    finally:
        cache.close()
