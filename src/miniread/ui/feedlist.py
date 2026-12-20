"""Feed list ("group buffer") screen for miniread (M5).

Renders categories and their feeds with unread counters, error badges and
last-check ages, and implements navigation, refresh (background threads),
catch-up with confirmation, category jumps, reload and feed-management
placeholders (implemented in M8).
"""

from __future__ import annotations

import curses
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ..app import Binding, Screen
from ..cache import UnreadCounts
from ..http import NetworkError
from ..tui.draw import ListRow, ScrollableList, clip_text, display_width
from ..tui.input import Key
from ..tui.term import ColorPair

__all__ = [
    "FeedListRow",
    "FeedListScreen",
    "FeedListSnapshot",
    "align_left_right",
    "format_age",
    "make_cache_snapshot",
    "make_server_snapshot",
]


def align_left_right(left: str, right: str, width: int) -> str:
    """Left-align *left* and right-align *right* within *width* cells."""
    if width <= 0:
        return ""
    left = left or ""
    right = right or ""
    if not right:
        return clip_text(left, width)
    right_w = display_width(right)
    if right_w >= width:
        return clip_text(right, width)
    left_limit = width - right_w - 1
    left_text = clip_text(left, max(0, left_limit))
    gap = width - display_width(left_text) - right_w
    if gap < 1:
        gap = 1
    return left_text + (" " * gap) + right


def _parse_timestamp(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_age(
    checked_at: object,
    now: datetime | None = None,
) -> str:
    """Format the age of a feed's last check (``now``, ``5m``, ``2h``, ``3d``)."""
    parsed = _parse_timestamp(checked_at)
    if parsed is None:
        return ""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    seconds = max(0, int((current - parsed).total_seconds()))
    if seconds < 60:
        return "now"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


@dataclass
class FeedListRow:
    """One selectable row: a category header or a feed below it."""

    kind: str  # "category" | "feed"
    category: dict[str, Any]
    feed: dict[str, Any] | None = None

    @property
    def key(self) -> tuple[str, Any]:
        if self.kind == "feed" and self.feed is not None:
            return ("feed", self.feed.get("id"))
        return ("category", self.category.get("id"))

    @property
    def title(self) -> str:
        if self.kind == "feed" and self.feed is not None:
            return str(self.feed.get("title") or "")
        return str(self.category.get("title") or "")


@dataclass
class FeedListSnapshot:
    """Feed-list data from either the server or the local cache."""

    categories: list[dict[str, Any]]
    feeds: list[dict[str, Any]]
    feed_unread: dict[int, int]
    total_unread: int
    source: str  # "server" | "cache"


def _as_int(value: object, default: int = 0) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def make_server_snapshot(
    categories: Any,
    feeds: Any,
    counters: Any,
) -> FeedListSnapshot:
    """Build a snapshot from GET categories, feeds and feeds/counters."""
    if not isinstance(categories, list):
        categories = []
    if not isinstance(feeds, list):
        feeds = []
    raw_unreads = counters.get("unreads") if isinstance(counters, dict) else None
    if not isinstance(raw_unreads, dict):
        raw_unreads = {}
    feed_unread: dict[int, int] = {}
    for raw_id, raw_count in raw_unreads.items():
        try:
            feed_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        feed_unread[feed_id] = max(0, _as_int(raw_count))
    total = sum(feed_unread.values())
    return FeedListSnapshot(
        categories=[dict(item) for item in categories if isinstance(item, dict)],
        feeds=[dict(item) for item in feeds if isinstance(item, dict)],
        feed_unread=feed_unread,
        total_unread=total,
        source="server",
    )


def make_cache_snapshot(cache: Any) -> FeedListSnapshot:
    """Build a snapshot from the local cache."""
    categories = cache.categories()
    feeds = cache.feeds()
    counts: UnreadCounts = cache.unread_counts()
    source = "cache" if (categories or feeds) else "none"
    return FeedListSnapshot(
        categories=list(categories),
        feeds=list(feeds),
        feed_unread=dict(counts.feeds),
        total_unread=int(counts.total),
        source=source,
    )


def format_category_row(
    category: dict[str, Any],
    unread: int,
    width: int,
) -> ListRow:
    title = str(category.get("title") or "")
    left = f"  {title}"
    right = f"{int(unread)} unread"
    return ListRow(align_left_right(left, right, width), curses.A_BOLD)


def format_feed_row(
    feed: dict[str, Any],
    unread: int,
    width: int,
    *,
    now: datetime | None = None,
    error_attr: int = 0,
) -> ListRow:
    title = str(feed.get("title") or "")
    error_count = _as_int(feed.get("parsing_error_count"))
    error_message = str(feed.get("parsing_error_message") or "").strip()
    has_error = error_count > 0 or bool(error_message)
    prefix = "[feed error] " if has_error else ""
    left = f"    {prefix}{title}"
    suffix = ""
    if has_error:
        if error_count > 0:
            suffix = f"(fetch error ×{error_count})"
        else:
            suffix = "(fetch error)"
    else:
        age = format_age(feed.get("checked_at"), now)
        if age:
            suffix = f"({age})"
    right = f"{int(unread)}  {suffix}" if suffix else f"{int(unread)}"
    attr = (error_attr | curses.A_BOLD) if has_error else 0
    return ListRow(align_left_right(left, right, width), attr)


class FeedListScreen(Screen):
    name = "feedlist"
    title = "Feed list"
    default_bindings = (
        Binding("up", ("k", "UP"), "Move up"),
        Binding("down", ("j", "DOWN"), "Move down"),
        Binding("open", ("ENTER",), "Open the selected feed's entry list"),
        Binding("next_unread", ("n",), "Jump to next feed with unread entries"),
        Binding("refresh", ("R",), "Refresh all feeds (background)"),
        Binding("refresh_feed", ("r",), "Refresh selected feed (background)"),
        Binding("catchup", ("c",), "Catch up selected feed or category"),
        Binding("catchup_all", ("C",), "Catch up all feeds"),
        Binding(
            "jump_category",
            ("1", "2", "3", "4", "5", "6", "7", "8", "9"),
            "Jump to the n-th category",
            label="1–9",
        ),
        Binding("search", ("/",), "Search across all entries"),
        Binding("add_feed", ("a",), "Add a feed (M8)"),
        Binding("add_category", ("A",), "Create a category (M8)"),
        Binding("edit", ("e",), "Edit selected feed/category (M8)"),
        Binding("delete", ("D",), "Delete selected feed/category (M8)"),
        Binding("export", ("x",), "Export OPML (M8)"),
        Binding("reload", ("g",), "Reload feed list from server"),
    )

    def __init__(self, app: Any) -> None:
        super().__init__(app)
        self.categories: list[dict[str, Any]] = []
        self.feeds: list[dict[str, Any]] = []
        self.feed_unread: dict[int, int] = {}
        self.total_unread = 0
        self.source = "none"
        self.rows: list[FeedListRow] = []
        self.list = ScrollableList([])
        self._last_width = -1
        self._server_ok = False
        self._initial_load = True
        self._search_history: list[str] = []

    # -- lifecycle ------------------------------------------------------
    def on_enter(self) -> None:
        self.load_from_cache()
        self.request_server_load(initial=True)

    # -- data loading ---------------------------------------------------
    def load_from_cache(self) -> None:
        snapshot = make_cache_snapshot(self.app.cache)
        self.apply_snapshot(snapshot)

    def apply_snapshot(self, snapshot: FeedListSnapshot) -> None:
        selected = self._selected_key()
        current_cursor = self.list.cursor
        categories = [dict(c) for c in snapshot.categories]
        feeds = [dict(f) for f in snapshot.feeds]
        category_map: dict[Any, dict[str, Any]] = {}
        for category in categories:
            category_map[category.get("id")] = category
        for feed in feeds:
            nested = feed.get("category")
            if isinstance(nested, dict):
                cat_id = nested.get("id")
                if cat_id not in category_map:
                    category_map[cat_id] = dict(nested)
                    categories.append(category_map[cat_id])
            else:
                cat_id = feed.get("category_id")
                if cat_id is not None and cat_id not in category_map:
                    category_map[cat_id] = {"id": cat_id, "title": "Uncategorized"}
                    categories.append(category_map[cat_id])
        if any(
            not isinstance(f.get("category"), dict)
            and f.get("category_id") is None
            for f in feeds
        ):
            if None not in category_map:
                category_map[None] = {"id": None, "title": "Uncategorized"}
                categories.append(category_map[None])
        categories.sort(
            key=lambda c: (
                str(c.get("title") or "").casefold(),
                _as_int(c.get("id"), 0),
            )
        )
        grouped: dict[Any, list[dict[str, Any]]] = {
            c.get("id"): [] for c in categories
        }
        for feed in feeds:
            nested = feed.get("category")
            if isinstance(nested, dict):
                cat_id = nested.get("id")
            else:
                cat_id = feed.get("category_id")
            grouped.setdefault(cat_id, []).append(feed)
        rows: list[FeedListRow] = []
        for category in categories:
            cat_id = category.get("id")
            rows.append(FeedListRow("category", category, None))
            cat_feeds = sorted(
                grouped.get(cat_id, []),
                key=lambda f: (
                    str(f.get("title") or "").casefold(),
                    _as_int(f.get("id"), 0),
                ),
            )
            for feed in cat_feeds:
                rows.append(FeedListRow("feed", category, feed))
        self.categories = categories
        self.feeds = feeds
        self.feed_unread = dict(snapshot.feed_unread)
        self.total_unread = int(snapshot.total_unread)
        self.source = snapshot.source
        self.rows = rows
        self._rebuild_items(self._last_width if self._last_width > 0 else 80)
        if rows:
            if selected is not None:
                for index, row in enumerate(rows):
                    if row.key == selected:
                        current_cursor = index
                        break
            current_cursor = max(0, min(current_cursor, len(rows) - 1))
            self.list.set_items(self.list.items, cursor=current_cursor)
        self.app._dirty = True

    def _selected_row(self) -> FeedListRow | None:
        if not self.rows:
            return None
        index = max(0, min(self.list.cursor, len(self.rows) - 1))
        return self.rows[index]

    def _selected_key(self) -> tuple[str, Any] | None:
        row = self._selected_row()
        return row.key if row is not None else None

    def _category_unread(self, category_id: Any) -> int:
        total = 0
        for feed in self.feeds:
            nested = feed.get("category")
            if isinstance(nested, dict):
                feed_cat = nested.get("id")
            else:
                feed_cat = feed.get("category_id")
            if feed_cat == category_id:
                total += int(self.feed_unread.get(_as_int(feed.get("id")), 0))
        return total

    def _rebuild_items(self, width: int) -> None:
        width = max(1, int(width))
        self._last_width = width
        now = self.app.now()
        error_attr = self.app.color(ColorPair.ERROR)
        items: list[ListRow] = []
        for row in self.rows:
            if row.kind == "category":
                unread = self._category_unread(row.category.get("id"))
                items.append(format_category_row(row.category, unread, width))
            else:
                assert row.feed is not None
                unread = int(self.feed_unread.get(_as_int(row.feed.get("id")), 0))
                items.append(
                    format_feed_row(
                        row.feed, unread, width, now=now, error_attr=error_attr
                    )
                )
        self.list.set_items(items)

    @staticmethod
    def _fetch_snapshot(client: Any, cache: Any) -> FeedListSnapshot:
        categories = client.categories()
        feeds = client.feeds()
        counters = client.feed_counters()
        snapshot = make_server_snapshot(categories, feeds, counters)
        cache.store_categories(snapshot.categories)
        cache.store_feeds(snapshot.feeds)
        return snapshot

    def request_server_load(
        self,
        *,
        initial: bool = False,
        label: str = "Connecting to server…",
        success_message: str | None = None,
    ) -> bool:
        client = self.app.client
        cache = self.app.cache

        def work() -> FeedListSnapshot:
            return self._fetch_snapshot(client, cache)

        def on_success(snapshot: FeedListSnapshot) -> None:
            self._server_ok = True
            self._initial_load = False
            self.apply_snapshot(snapshot)
            if success_message is not None:
                message = success_message
            elif initial:
                message = (
                    f"Connected — {len(self.feeds)} feeds, "
                    f"{self.total_unread} unread"
                )
            else:
                message = (
                    f"Feed list reloaded — {len(self.feeds)} feeds, "
                    f"{self.total_unread} unread"
                )
            self.app.set_status(message)
            if self.app.cache.pending_count():
                self.app.flush_pending_writes()

        def on_error(error: BaseException) -> None:
            self._initial_load = False
            message = _error_text(error)
            if initial and not self._server_ok:
                self.app.open_error_choice(
                    f"Server unreachable: {message}"
                )
            else:
                self.app.set_status(f"Reload failed: {message}", error=True)

        return self.app.start_background(
            "feedlist_load",
            label,
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def refresh_all(self) -> None:
        client = self.app.client
        cache = self.app.cache

        def work() -> FeedListSnapshot:
            client.refresh_all_feeds()
            return self._fetch_snapshot(client, cache)

        def on_success(snapshot: FeedListSnapshot) -> None:
            self._server_ok = True
            self.apply_snapshot(snapshot)
            self.app.set_status(
                f"Refresh triggered for all feeds — {len(self.feeds)} feeds, "
                f"{self.total_unread} unread"
            )

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Refresh all failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            "feedlist_refresh_all",
            "Refreshing all feeds…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def refresh_feed(self, feed: dict[str, Any]) -> None:
        feed_id = _as_int(feed.get("id"))
        title = str(feed.get("title") or feed_id)
        client = self.app.client
        cache = self.app.cache

        def work() -> FeedListSnapshot:
            client.refresh_feed(feed_id)
            return self._fetch_snapshot(client, cache)

        def on_success(snapshot: FeedListSnapshot) -> None:
            self._server_ok = True
            self.apply_snapshot(snapshot)
            self.app.set_status(f"Refreshed {title}")

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Refresh {title} failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            f"feedlist_refresh_feed_{feed_id}",
            f"Refreshing {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    # -- actions --------------------------------------------------------
    def open_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        if row.kind != "feed" or row.feed is None:
            self.app.set_status("Select a feed to open its entries")
            return
        from .entrylist import EntrySource

        feed = dict(row.feed)
        category = row.category
        self.app.open_entrylist(
            EntrySource(
                kind="feed",
                title=str(feed.get("title") or "Feed"),
                feed=feed,
                category=category,
            )
        )

    def next_unread(self) -> None:
        if not self.rows:
            self.app.set_status("No feeds", error=True)
            return
        count = len(self.rows)
        start = self.list.cursor
        for step in range(1, count + 1):
            index = (start + step) % count
            row = self.rows[index]
            if row.kind == "feed" and row.feed is not None:
                if int(self.feed_unread.get(_as_int(row.feed.get("id")), 0)) > 0:
                    self.list.set_items(self.list.items, cursor=index)
                    return
        self.app.set_status("No unread feeds")

    def jump_category(self, number: int) -> None:
        category_rows = [
            (index, row)
            for index, row in enumerate(self.rows)
            if row.kind == "category"
        ]
        if number < 1 or number > len(category_rows):
            self.app.set_status(f"No category {number}", error=True)
            return
        index, _row = category_rows[number - 1]
        self.list.set_items(self.list.items, cursor=index)

    def refresh_selected_feed(self) -> None:
        row = self._selected_row()
        if row is None or row.kind != "feed" or row.feed is None:
            self.app.set_status("Select a feed to refresh", error=True)
            return
        self.refresh_feed(row.feed)

    def _catchup_feed(self, feed: dict[str, Any]) -> None:
        feed_id = _as_int(feed.get("id"))
        title = str(feed.get("title") or feed_id)
        client = self.app.client
        cache = self.app.cache
        entries = cache.entries(feed_id=feed_id, status="unread")

        def work() -> FeedListSnapshot:
            client.mark_feed_read(feed_id)
            cache.set_entries_status(
                [int(entry["id"]) for entry in entries], "read", queue=False
            )
            return self._fetch_snapshot(client, cache)

        def on_success(snapshot: FeedListSnapshot) -> None:
            self._server_ok = True
            self.apply_snapshot(snapshot)
            self.app.set_status(f"Caught up {title}")

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Catch up {title} failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            f"feedlist_catchup_feed_{feed_id}",
            f"Catching up {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def _catchup_category(self, category: dict[str, Any]) -> None:
        category_id = _as_int(category.get("id"))
        title = str(category.get("title") or category_id)
        client = self.app.client
        cache = self.app.cache
        entries = cache.entries(category_id=category_id, status="unread")

        def work() -> FeedListSnapshot:
            client.mark_category_read(category_id)
            cache.set_entries_status(
                [int(entry["id"]) for entry in entries], "read", queue=False
            )
            return self._fetch_snapshot(client, cache)

        def on_success(snapshot: FeedListSnapshot) -> None:
            self._server_ok = True
            self.apply_snapshot(snapshot)
            self.app.set_status(f"Caught up {title}")

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Catch up {title} failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            f"feedlist_catchup_category_{category_id}",
            f"Catching up {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def _catchup_all(self) -> None:
        client = self.app.client
        cache = self.app.cache
        entries = cache.entries(status="unread")

        def work() -> FeedListSnapshot:
            me = client.me()
            client.mark_user_as_read(int(me["id"]))
            cache.set_entries_status(
                [int(entry["id"]) for entry in entries], "read", queue=False
            )
            return self._fetch_snapshot(client, cache)

        def on_success(snapshot: FeedListSnapshot) -> None:
            self._server_ok = True
            self.apply_snapshot(snapshot)
            self.app.set_status("Caught up all feeds")

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Catch up all failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            "feedlist_catchup_all",
            "Catching up all feeds…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def request_catchup_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        if row.kind == "feed" and row.feed is not None:
            title = str(row.feed.get("title") or row.feed.get("id"))
            unread = int(self.feed_unread.get(_as_int(row.feed.get("id")), 0))
            feed = dict(row.feed)
            self.app.request_confirm(
                f"Catch up feed {title!r} ({unread} unread)?",
                lambda: self._catchup_feed(feed),
            )
        else:
            title = str(row.category.get("title") or row.category.get("id"))
            unread = self._category_unread(row.category.get("id"))
            category = dict(row.category)
            self.app.request_confirm(
                f"Catch up category {title!r} ({unread} unread)?",
                lambda: self._catchup_category(category),
            )

    def request_catchup_all(self) -> None:
        self.app.request_confirm(
            f"Catch up all feeds ({self.total_unread} unread)?",
            self._catchup_all,
        )

    def resolve_feed(self, spec: str) -> dict[str, Any] | None:
        text = spec.strip()
        if not text:
            row = self._selected_row()
            if row is not None and row.kind == "feed" and row.feed is not None:
                return row.feed
            return None
        if text.isdigit():
            feed_id = int(text)
            for feed in self.feeds:
                if _as_int(feed.get("id")) == feed_id:
                    return feed
        lowered = text.casefold()
        for feed in self.feeds:
            if str(feed.get("title") or "").casefold() == lowered:
                return feed
        for feed in self.feeds:
            if lowered in str(feed.get("title") or "").casefold():
                return feed
        return None

    def prompt_search(self) -> None:
        from .entrylist import EntrySource

        def submit(text: str) -> None:
            query = text.strip()
            if not query:
                self.app.set_status("Search cancelled")
                return
            if query not in self._search_history:
                self._search_history.append(query)
            self.app.open_entrylist(EntrySource.search_source(query))

        self.app.open_prompt(
            "/",
            history=self._search_history,
            on_submit=submit,
        )

    def command(self, name: str, args: str) -> bool:
        if name == "search":
            if args.strip():
                from .entrylist import EntrySource

                query = args.strip()
                if query not in self._search_history:
                    self._search_history.append(query)
                self.app.open_entrylist(EntrySource.search_source(query))
            else:
                self.prompt_search()
            return True
        if name == "refresh":
            if not args:
                self.refresh_all()
                return True
            feed = self.resolve_feed(args)
            if feed is None:
                self.app.set_status(
                    f"refresh: feed not found: {args}", error=True
                )
                return True
            self.refresh_feed(feed)
            return True
        if name == "catchup":
            arg = args.strip()
            if not arg:
                self.request_catchup_selected()
                return True
            lowered = arg.casefold()
            if lowered == "all":
                self.request_catchup_all()
                return True
            if lowered in ("feed", "category"):
                row = self._selected_row()
                if row is None:
                    return True
                if lowered == "feed":
                    if row.kind != "feed" or row.feed is None:
                        self.app.set_status("catchup: select a feed", error=True)
                        return True
                    feed = dict(row.feed)
                    self.app.request_confirm(
                        f"Catch up feed {feed.get('title')!r}?", 
                        lambda: self._catchup_feed(feed),
                    )
                else:
                    category = dict(row.category)
                    self.app.request_confirm(
                        f"Catch up category {category.get('title')!r}?",
                        lambda: self._catchup_category(category),
                    )
                return True
            feed = self.resolve_feed(arg)
            if feed is not None:
                self.app.request_confirm(
                    f"Catch up feed {feed.get('title')!r}?",
                    lambda f=feed: self._catchup_feed(dict(f)),
                )
                return True
            for category in self.categories:
                if str(category.get("title") or "").casefold() == lowered:
                    cat = dict(category)
                    self.app.request_confirm(
                        f"Catch up category {cat.get('title')!r}?",
                        lambda c=cat: self._catchup_category(dict(c)),
                    )
                    return True
            self.app.set_status(f"catchup: not found: {arg}", error=True)
            return True
        return False

    def handle_action(self, action: str, key: Key) -> bool:
        if action == "up":
            self.list.move(-1)
        elif action == "down":
            self.list.move(1)
        elif action == "open":
            self.open_selected()
        elif action == "next_unread":
            self.next_unread()
        elif action == "refresh":
            self.refresh_all()
        elif action == "refresh_feed":
            self.refresh_selected_feed()
        elif action == "catchup":
            self.request_catchup_selected()
        elif action == "catchup_all":
            self.request_catchup_all()
        elif action == "jump_category":
            if key.name.isdigit():
                self.jump_category(int(key.name))
        elif action == "reload":
            self.request_server_load(initial=False)
        elif action == "search":
            self.prompt_search()
        elif action == "add_feed":
            self.app.set_status("Adding feeds arrives in M8")
        elif action == "add_category":
            self.app.set_status("Creating categories arrives in M8")
        elif action == "edit":
            self.app.set_status("Editing feeds/categories arrives in M8")
        elif action == "delete":
            self.app.set_status("Deleting feeds/categories arrives in M8")
        elif action == "export":
            self.app.set_status("OPML export arrives in M8")
        else:
            return False
        return True

    # -- rendering ------------------------------------------------------
    def header_text(self) -> str:
        count = len(self.feeds)
        noun = "feed" if count == 1 else "feeds"
        cached = " (cached)" if self.source == "cache" else ""
        return f"miniread — {count} {noun}, {self.total_unread} unread{cached}"

    def status_text(self) -> str:
        if not self.rows:
            return "No feeds — press g to reload"
        row = self._selected_row()
        if row is None:
            return ""
        if row.kind == "feed" and row.feed is not None:
            unread = int(self.feed_unread.get(_as_int(row.feed.get("id")), 0))
            return f"{row.title} — {unread} unread — ? help, Q quit"
        unread = self._category_unread(row.category.get("id"))
        return f"{row.title} — {unread} unread — ? help, Q quit"

    def render(self, frame: Any) -> None:
        frame.draw_header(self.header_text())
        width = int(getattr(frame, "cols", 80) or 80)
        if width != self._last_width:
            self._rebuild_items(width)
        frame.render_list(self.list)


def _error_text(error: BaseException) -> str:
    text = " ".join(str(error).split())
    if not text:
        text = type(error).__name__
    return text
