"""Feed list ("group buffer") screen for miniread (M5/M8).

Renders categories and their feeds with unread counters, error badges and
last-check ages (categories start collapsed and can be toggled), and
implements navigation and paging, refresh (background threads),
catch-up with confirmation, category jumps, reload and feed management:
add/edit/delete feeds, category create/rename/delete (empty categories
only), and OPML export.  All mutations run as background jobs; callbacks on
the main thread apply the server snapshot and keep the cache in sync.
"""

from __future__ import annotations

import curses
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..app import Binding, Screen
from ..cache import UnreadCounts
from ..http import NetworkError
from ..tui.draw import ListRow, ScrollableList, clip_text, display_width
from ..tui.input import Key
from ..tui.term import ColorPair
from .ordering import (
    FEED_SORT_DEFAULT_DIRECTION,
    FEED_SORT_ORDERS,
    feed_sort_key,
    parse_sort_args,
    sort_categories,
    sort_feeds,
)

__all__ = [
    "FEED_SORT_DEFAULT_DIRECTION",
    "FEED_SORT_ORDERS",
    "FeedListRow",
    "FeedListScreen",
    "FeedListSnapshot",
    "align_left_right",
    "feed_sort_key",
    "format_age",
    "format_subscription",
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


def _feed_category_id(feed: dict[str, Any]) -> Any:
    nested = feed.get("category")
    if isinstance(nested, dict):
        return nested.get("id")
    return feed.get("category_id")


_NO_CHANGES = object()


def format_subscription(subscription: dict[str, Any]) -> str:
    """Format one discovery result for the app_choose picker."""
    title = str(subscription.get("title") or "").strip()
    url = str(subscription.get("url") or "").strip()
    kind = str(subscription.get("type") or "").strip()
    main = title or url or "(unnamed subscription)"
    if url and url != title:
        main = f"{main} — {url}"
    if kind:
        main = f"{main} [{kind}]"
    return main


def format_category_row(
    category: dict[str, Any],
    unread: int,
    width: int,
    *,
    expanded: bool = False,
) -> ListRow:
    title = str(category.get("title") or "")
    marker = "▾" if expanded else "▸"
    left = f"{marker} {title}"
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
        Binding("page_up", ("PGUP", "C-b"), "Page up"),
        Binding("page_down", ("PGDN", "f"), "Page down"),
        Binding("top", ("g", "HOME"), "Top"),
        Binding("bottom", ("G", "END"), "Bottom"),
        Binding(
            "toggle_collapse",
            ("SPACE",),
            "Collapse or expand category (on a feed: its parent, moving cursor there)",
        ),
        Binding(
            "view_unread_all",
            ("TAB",),
            "Toggle unread only / all categories and feeds",
        ),
        Binding(
            "open",
            ("ENTER",),
            "Open the selected feed's or category's entry list",
        ),
        Binding("next_unread", ("n",), "Jump to next feed with unread entries"),
        Binding("prev_unread", ("p",), "Jump to previous feed with unread entries"),
        Binding("cycle_order", ("o",), "Cycle feed sort order"),
        Binding("reverse_sort", ("S",), "Reverse feed sort direction"),
        Binding("refresh", ("R",), "Refresh all feeds (background)"),
        Binding("refresh_feed", ("r",), "Refresh selected feed or category (background)"),
        Binding("catchup", ("c",), "Catch up selected feed or category"),
        Binding("catchup_all", ("C",), "Catch up all feeds"),
        Binding(
            "mark_unread",
            ("U",),
            "Mark all entries in the selected feed or category unread",
        ),
        Binding(
            "jump_category",
            ("1", "2", "3", "4", "5", "6", "7", "8", "9"),
            "Jump to the n-th category",
            label="1–9",
        ),
        Binding("search", ("/",), "Search across all entries"),
        Binding("add_feed", ("a",), "Add a feed (URL discovery + category)"),
        Binding("add_category", ("A",), "Create a new category"),
        Binding("edit", ("e",), "Edit selected feed or rename selected category"),
        Binding("delete", ("D",), "Delete selected feed or empty category"),
        Binding("export", ("x",), "Export all feeds as OPML to a file"),
        Binding("import", ("i",), "Import feeds from an OPML file"),
        Binding("reload", ("F5", "L"), "Reload feed list from server"),
    )

    def __init__(self, app: Any) -> None:
        super().__init__(app)
        self.categories: list[dict[str, Any]] = []
        self.feeds: list[dict[str, Any]] = []
        self.feed_unread: dict[int, int] = {}
        self.total_unread = 0
        self.source = "none"
        self.view = "all"  # "all" | "unread"
        self.order = getattr(app, "feed_sort_order", "title")
        self.direction = getattr(app, "feed_sort_direction", "asc")
        self.rows: list[FeedListRow] = []
        self._all_rows: list[FeedListRow] = []
        self.expanded_categories: set[Any] = set()
        self.list = ScrollableList([])
        self._last_width = -1
        self._server_ok = False
        self._initial_load = True
        self._search_history: list[str] = []
        self._url_history: list[str] = []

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
        feed_unread = dict(snapshot.feed_unread)
        categories = sort_categories(
            categories, feeds, feed_unread, self.order, self.direction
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
        self.categories = categories
        self.feeds = feeds
        self.feed_unread = feed_unread
        self.total_unread = int(snapshot.total_unread)
        self.source = snapshot.source
        rows: list[FeedListRow] = []
        for category in categories:
            cat_id = category.get("id")
            rows.append(FeedListRow("category", category, None))
            cat_feeds = sort_feeds(
                grouped.get(cat_id, []),
                self.feed_unread,
                self.order,
                self.direction,
            )
            for feed in cat_feeds:
                rows.append(FeedListRow("feed", category, feed))
        self._all_rows = rows
        valid_ids = {category.get("id") for category in categories}
        self.expanded_categories.intersection_update(valid_ids)
        self.rows = self._visible_rows()
        self._rebuild_items(self._last_width if self._last_width > 0 else 80)
        if self.rows:
            if selected is not None:
                for index, row in enumerate(self.rows):
                    if row.key == selected:
                        current_cursor = index
                        break
            current_cursor = max(0, min(current_cursor, len(self.rows) - 1))
            self.list.set_items(self.list.items, cursor=current_cursor)
        self.app._dirty = True

    def _feed_sort_key(self, feed: dict[str, Any]) -> Any:
        return feed_sort_key(feed, self.order, self.feed_unread)

    def _visible_rows(self) -> list[FeedListRow]:
        visible: list[FeedListRow] = []
        for row in self._all_rows:
            if row.kind == "category":
                if self.view == "unread" and self._category_unread(
                    row.category.get("id")
                ) <= 0:
                    continue
                visible.append(row)
                continue
            if row.category.get("id") not in self.expanded_categories:
                continue
            if row.feed is not None and self.view == "unread":
                unread = int(
                    self.feed_unread.get(_as_int(row.feed.get("id")), 0)
                )
                if unread <= 0:
                    continue
            visible.append(row)
        return visible

    def _refresh_visible_rows(
        self, selected_key: tuple[str, Any] | None = None
    ) -> None:
        self.rows = self._visible_rows()
        self._rebuild_items(self._last_width if self._last_width > 0 else 80)
        cursor = self.list.cursor
        if selected_key is not None:
            for index, row in enumerate(self.rows):
                if row.key == selected_key:
                    cursor = index
                    break
        if self.rows:
            cursor = max(0, min(cursor, len(self.rows) - 1))
            self.list.set_items(self.list.items, cursor=cursor)
        else:
            self.list.set_items(self.list.items)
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
                items.append(
                    format_category_row(
                        row.category,
                        unread,
                        width,
                        expanded=row.category.get("id")
                        in self.expanded_categories,
                    )
                )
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

    def _fetch_snapshot_checked(
        self, client: Any, cache: Any
    ) -> tuple[FeedListSnapshot | None, BaseException | None]:
        """Fetch and cache a snapshot; return ``(snapshot, error)``.

        Mutations run as background jobs.  Once the server mutation has
        succeeded a failed reload must not be reported as a failed mutation
        (and must not trigger a rollback of server state), so the reload
        failure is returned to the main-thread callback separately.
        """
        try:
            return self._fetch_snapshot(client, cache), None
        except BaseException as exc:  # noqa: BLE001 - reported on the status line
            return None, exc

    def _apply_mutation_snapshot(
        self,
        snapshot: FeedListSnapshot | None,
        fetch_error: BaseException | None,
    ) -> None:
        if snapshot is not None:
            self._server_ok = True
            self.apply_snapshot(snapshot)
        else:
            # The server mutation succeeded and the cache was already
            # updated/forgotten; show what the cache now holds.
            self.load_from_cache()

    def _category_by_title(self, categories: list[dict[str, Any]], title: str) -> dict[str, Any] | None:
        wanted = title.strip().casefold()
        if not wanted:
            return None
        for category in categories:
            if not isinstance(category, dict):
                continue
            if str(category.get("title") or "").strip().casefold() == wanted:
                return category
        return None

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

    def refresh_category(self, category: dict[str, Any]) -> None:
        category_id = _as_int(category.get("id"))
        title = str(category.get("title") or category_id)
        client = self.app.client
        cache = self.app.cache

        def work() -> FeedListSnapshot:
            client.refresh_category(category_id)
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
            f"feedlist_refresh_category_{category_id}",
            f"Refreshing {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def cycle_order(self) -> None:
        try:
            index = FEED_SORT_ORDERS.index(self.order)
        except ValueError:
            index = -1
        self.order = FEED_SORT_ORDERS[(index + 1) % len(FEED_SORT_ORDERS)]
        self.direction = FEED_SORT_DEFAULT_DIRECTION[self.order]
        self.app.feed_sort_order = self.order
        self.app.feed_sort_direction = self.direction
        self._resort()
        self.app.set_status(f"Sort: {self.order} {self.direction}")

    def reverse_direction(self) -> None:
        self.direction = "asc" if self.direction == "desc" else "desc"
        self.app.feed_sort_order = self.order
        self.app.feed_sort_direction = self.direction
        self._resort()
        self.app.set_status(f"Sort: {self.order} {self.direction}")

    def _resort(self) -> None:
        snapshot = FeedListSnapshot(
            categories=[dict(category) for category in self.categories],
            feeds=[dict(feed) for feed in self.feeds],
            feed_unread=dict(self.feed_unread),
            total_unread=self.total_unread,
            source=self.source,
        )
        self.apply_snapshot(snapshot)

    # -- actions --------------------------------------------------------
    def open_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        from .entrylist import EntrySource

        if row.kind == "feed" and row.feed is not None:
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
            return
        if row.kind == "category":
            if row.category.get("id") is None:
                self.app.set_status(
                    "Cannot open an uncategorized placeholder", error=True
                )
                return
            self.app.open_entrylist(
                EntrySource.category_source(row.category)
            )
            return
        self.app.set_status("Select a feed or category to open its entries")

    def move_unread(self, direction: int) -> None:
        if not self._all_rows:
            self.app.set_status("No feeds", error=True)
            return
        selected = self._selected_key()
        start = 0
        for index, row in enumerate(self._all_rows):
            if row.key == selected:
                start = index
                break
        count = len(self._all_rows)
        for step in range(1, count + 1):
            index = (start + direction * step) % count
            row = self._all_rows[index]
            if row.kind == "feed" and row.feed is not None:
                if int(self.feed_unread.get(_as_int(row.feed.get("id")), 0)) > 0:
                    self.expanded_categories.add(row.category.get("id"))
                    self._refresh_visible_rows(selected_key=row.key)
                    return
        self.app.set_status("No unread feeds")

    def next_unread(self) -> None:
        self.move_unread(1)

    def prev_unread(self) -> None:
        self.move_unread(-1)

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

    def toggle_collapse(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        category_id = row.category.get("id")
        if category_id in self.expanded_categories:
            self.expanded_categories.discard(category_id)
        else:
            self.expanded_categories.add(category_id)
        self._refresh_visible_rows(selected_key=("category", category_id))

    def toggle_unread_view(self) -> None:
        self.view = "all" if self.view == "unread" else "unread"
        self._refresh_visible_rows(selected_key=self._selected_key())

    def refresh_selected_feed(self) -> None:
        row = self._selected_row()
        if row is None:
            self.app.set_status("Select a feed or category to refresh", error=True)
            return
        if row.kind == "feed" and row.feed is not None:
            self.refresh_feed(row.feed)
            return
        if row.category.get("id") is None:
            self.app.set_status(
                "Cannot refresh an uncategorized placeholder", error=True
            )
            return
        self.refresh_category(row.category)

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
        if category.get("id") is None:
            self.app.set_status(
                "Cannot catch up an uncategorized placeholder", error=True
            )
            return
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
            return
        if row.kind != "category":
            self.app.set_status(
                "Select a feed or category to catch up", error=True
            )
            return
        if row.category.get("id") is None:
            self.app.set_status(
                "Cannot catch up an uncategorized placeholder", error=True
            )
            return
        title = str(row.category.get("title") or row.category.get("id"))
        unread = self._category_unread(row.category.get("id"))
        category = dict(row.category)
        self.app.request_confirm(
            f"Catch up category {title!r} ({unread} unread)?",
            lambda: self._catchup_category(category),
        )

    # -- bulk mark unread ----------------------------------------------
    @staticmethod
    def _read_entry_ids(fetch_page: Any) -> list[int]:
        ids: list[int] = []
        offset = 0
        while True:
            page = fetch_page(offset)
            if not isinstance(page, dict):
                break
            entries = page.get("entries")
            if not isinstance(entries, list) or not entries:
                break
            for entry in entries:
                if isinstance(entry, dict) and entry.get("id") is not None:
                    ids.append(_as_int(entry.get("id")))
            offset += len(entries)
            raw_total = page.get("total")
            if raw_total is not None and offset >= _as_int(raw_total, len(ids)):
                break
        return ids

    def _mark_feed_unread(self, feed: dict[str, Any]) -> None:
        feed_id = _as_int(feed.get("id"))
        title = str(feed.get("title") or feed_id)
        client = self.app.client
        cache = self.app.cache

        def work() -> tuple[int, FeedListSnapshot]:
            ids = self._read_entry_ids(
                lambda offset: client.feed_entries(
                    feed_id, status="read", limit=1000, offset=offset
                )
            )
            if ids:
                for start in range(0, len(ids), 1000):
                    client.set_entries_status(
                        ids[start : start + 1000], "unread"
                    )
                cache.set_entries_status(ids, "unread", queue=False)
            snapshot = self._fetch_snapshot(client, cache)
            return len(ids), snapshot

        def on_success(result: tuple[int, FeedListSnapshot]) -> None:
            count, snapshot = result
            self._server_ok = True
            self.apply_snapshot(snapshot)
            if count:
                self.app.set_status(
                    f"Marked {count} entries unread in {title}"
                )
            else:
                self.app.set_status(f"No read entries in {title}")

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Mark unread {title} failed: {_error_text(error)}",
                error=True,
            )

        self.app.start_background(
            f"feedlist_mark_unread_feed_{feed_id}",
            f"Marking {title} unread…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def _mark_category_unread(self, category: dict[str, Any]) -> None:
        if category.get("id") is None:
            self.app.set_status(
                "Cannot mark an uncategorized placeholder unread", error=True
            )
            return
        category_id = _as_int(category.get("id"))
        title = str(category.get("title") or category_id)
        client = self.app.client
        cache = self.app.cache

        def work() -> tuple[int, FeedListSnapshot]:
            ids = self._read_entry_ids(
                lambda offset: client.category_entries(
                    category_id, status="read", limit=1000, offset=offset
                )
            )
            if ids:
                for start in range(0, len(ids), 1000):
                    client.set_entries_status(
                        ids[start : start + 1000], "unread"
                    )
                cache.set_entries_status(ids, "unread", queue=False)
            snapshot = self._fetch_snapshot(client, cache)
            return len(ids), snapshot

        def on_success(result: tuple[int, FeedListSnapshot]) -> None:
            count, snapshot = result
            self._server_ok = True
            self.apply_snapshot(snapshot)
            if count:
                self.app.set_status(
                    f"Marked {count} entries unread in {title}"
                )
            else:
                self.app.set_status(f"No read entries in {title}")

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Mark unread {title} failed: {_error_text(error)}",
                error=True,
            )

        self.app.start_background(
            f"feedlist_mark_unread_category_{category_id}",
            f"Marking {title} unread…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def request_mark_unread_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            self.app.set_status(
                "Select a feed or category to mark unread", error=True
            )
            return
        if row.kind == "feed" and row.feed is not None:
            feed = dict(row.feed)
            title = str(feed.get("title") or feed.get("id"))
            self.app.request_confirm(
                f"Mark all entries in feed {title!r} unread?",
                lambda: self._mark_feed_unread(feed),
            )
            return
        if row.kind != "category":
            self.app.set_status(
                "Select a feed or category to mark unread", error=True
            )
            return
        if row.category.get("id") is None:
            self.app.set_status(
                "Cannot mark an uncategorized placeholder unread", error=True
            )
            return
        category = dict(row.category)
        title = str(category.get("title") or category.get("id"))
        self.app.request_confirm(
            f"Mark all entries in category {title!r} unread?",
            lambda: self._mark_category_unread(category),
        )

    def request_catchup_all(self) -> None:
        self.app.request_confirm(
            f"Catch up all feeds ({self.total_unread} unread)?",
            self._catchup_all,
        )

    # -- feed management (M8) ------------------------------------------
    def prompt_add_feed(self) -> None:
        def submit(text: str) -> None:
            url = text.strip()
            if not url:
                self.app.set_status("Feed URL required", error=True)
                return
            self._discover_feed(url)

        self.app.open_prompt(
            "Feed URL: ",
            history=self._url_history,
            on_submit=submit,
        )

    def _discover_feed(self, url: str) -> None:
        client = self.app.client

        def work() -> Any:
            return client.discover(url)

        def on_success(result: Any) -> None:
            subscriptions = (
                [item for item in result if isinstance(item, dict)]
                if isinstance(result, list)
                else []
            )
            if not subscriptions:
                self.app.set_status(
                    f"No subscriptions discovered for {url}", error=True
                )
                return
            if len(subscriptions) == 1:
                self._prompt_feed_category(url, subscriptions[0])
                return
            self.app.open_choose(
                f"Select subscription for {url}",
                subscriptions,
                lambda subscription: self._prompt_feed_category(
                    url, subscription
                ),
                label=format_subscription,
            )

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Discover failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            "feed_discover",
            f"Discovering {url}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def _prompt_feed_category(
        self, url: str, subscription: dict[str, Any]
    ) -> None:
        feed_url = str(subscription.get("url") or url).strip() or url
        discovered_title = str(
            subscription.get("title") or feed_url
        ).strip()

        def submit(text: str) -> None:
            self._add_feed(feed_url, discovered_title, text.strip())

        self.app.open_prompt(
            "Category (empty = server default): ",
            on_submit=submit,
        )

    def _add_feed(
        self,
        feed_url: str,
        discovered_title: str,
        category_text: str,
    ) -> None:
        client = self.app.client
        cache = self.app.cache

        def work() -> tuple[
            FeedListSnapshot | None,
            BaseException | None,
            Any,
        ]:
            created_category_id: int | None = None
            try:
                category_id: int | None = None
                if category_text:
                    wanted = category_text.strip()
                    categories = client.categories()
                    existing = self._category_by_title(categories, wanted)
                    if existing is not None:
                        category_id = _as_int(existing.get("id"))
                    else:
                        created = client.create_category(wanted)
                        created_category_id = _as_int(created.get("id"))
                        category_id = created_category_id
                        cache.store_category(created)
                created_feed = client.create_feed(
                    feed_url, category_id=category_id
                )
            except BaseException:
                # Roll back an empty category we just created if creating
                # the feed failed; never leave an orphan behind.
                if created_category_id is not None:
                    try:
                        client.delete_category(created_category_id)
                    except BaseException:  # noqa: BLE001 - best effort
                        pass
                    cache.forget_category(created_category_id)
                raise
            snapshot, fetch_error = self._fetch_snapshot_checked(
                client, cache
            )
            return snapshot, fetch_error, created_feed

        def on_success(
            result: tuple[
                FeedListSnapshot | None,
                BaseException | None,
                Any,
            ],
        ) -> None:
            snapshot, fetch_error, created_feed = result
            self._apply_mutation_snapshot(snapshot, fetch_error)
            added_title = discovered_title
            feed_id = (
                created_feed.get("feed_id")
                if isinstance(created_feed, dict)
                else None
            )
            if feed_id is not None:
                for feed in self.feeds:
                    if _as_int(feed.get("id")) == _as_int(feed_id):
                        added_title = str(
                            feed.get("title") or discovered_title
                        )
                        break
            message = f"feed added: {added_title}"
            if fetch_error is not None:
                self.app.set_status(
                    f"{message} (reload failed: {_error_text(fetch_error)})",
                    error=True,
                )
            else:
                self.app.set_status(message)

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Add feed failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            "feed_add",
            f"Adding {discovered_title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def prompt_add_category(self) -> None:
        def submit(text: str) -> None:
            title = text.strip()
            if not title:
                self.app.set_status("Category name cannot be empty", error=True)
                return
            self._create_category(title)

        self.app.open_prompt("Category name: ", on_submit=submit)

    def _create_category(self, title: str) -> None:
        client = self.app.client
        cache = self.app.cache

        def work() -> tuple[
            FeedListSnapshot | None, BaseException | None, Any
        ]:
            created = client.create_category(title)
            if isinstance(created, dict) and created.get("id") is not None:
                cache.store_category(created)
            snapshot, fetch_error = self._fetch_snapshot_checked(
                client, cache
            )
            return snapshot, fetch_error, created

        def on_success(
            result: tuple[
                FeedListSnapshot | None, BaseException | None, Any
            ],
        ) -> None:
            snapshot, fetch_error, _created = result
            self._apply_mutation_snapshot(snapshot, fetch_error)
            message = f"category created: {title}"
            if fetch_error is not None:
                self.app.set_status(
                    f"{message} (reload failed: {_error_text(fetch_error)})",
                    error=True,
                )
            else:
                self.app.set_status(message)

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Create category failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            "category_create",
            f"Creating category {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def prompt_edit_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            self.app.set_status("Nothing selected", error=True)
            return
        if row.kind == "category":
            if row.category.get("id") is None:
                self.app.set_status(
                    "Cannot rename an uncategorized placeholder", error=True
                )
                return
            self._prompt_rename_category(row.category)
            return
        if row.feed is None:
            return
        feed = dict(row.feed)
        current_title = str(feed.get("title") or "")
        category = feed.get("category")
        if not isinstance(category, dict):
            category = row.category
        current_category = str(category.get("title") or "")
        title = current_title

        def submit_category(category_text: str) -> None:
            self._update_feed(
                feed,
                current_title,
                current_category,
                title,
                category_text,
            )

        def submit_title(title_text: str) -> None:
            nonlocal title
            title = title_text.strip()
            if not title:
                self.app.set_status("Feed title cannot be empty", error=True)
                return
            if title == current_title and not current_category:
                # Nothing to confirm on the category prompt either.
                self._update_feed(
                    feed, current_title, current_category, title, ""
                )
                return
            self.app.open_prompt(
                "Category: ",
                initial=current_category,
                on_submit=submit_category,
            )

        self.app.open_prompt(
            "Feed title: ",
            initial=current_title,
            on_submit=submit_title,
        )

    def _update_feed(
        self,
        feed: dict[str, Any],
        current_title: str,
        current_category: str,
        new_title: str,
        category_text: str,
    ) -> None:
        feed_id = _as_int(feed.get("id"))
        title_changed = new_title != current_title
        wanted_category = category_text.strip()
        category_changed = bool(wanted_category) and (
            wanted_category.casefold()
            != current_category.strip().casefold()
        )
        if not title_changed and not category_changed:
            self.app.set_status("No changes")
            return
        current_category_id = _feed_category_id(feed)
        client = self.app.client
        cache = self.app.cache

        def work() -> tuple[
            FeedListSnapshot | None, BaseException | None, Any
        ]:
            changes: dict[str, Any] = {}
            if title_changed:
                changes["title"] = new_title
            created_category_id: int | None = None
            try:
                if category_changed:
                    categories = client.categories()
                    existing = self._category_by_title(
                        categories, wanted_category
                    )
                    if existing is not None:
                        category_id = _as_int(existing.get("id"))
                    else:
                        created = client.create_category(wanted_category)
                        created_category_id = _as_int(created.get("id"))
                        category_id = created_category_id
                        cache.store_category(created)
                    if (
                        current_category_id is None
                        or _as_int(current_category_id, -1) != category_id
                    ):
                        changes["category_id"] = category_id
                if not changes:
                    return None, None, _NO_CHANGES
                updated = client.update_feed(feed_id, **changes)
                if (
                    isinstance(updated, dict)
                    and updated.get("id") is not None
                ):
                    cache.store_feeds([updated])
            except BaseException:
                # If we created a category for this edit and the feed update
                # failed, remove the freshly created empty category again.
                if created_category_id is not None:
                    try:
                        client.delete_category(created_category_id)
                    except BaseException:  # noqa: BLE001 - best effort
                        pass
                    cache.forget_category(created_category_id)
                raise
            snapshot, fetch_error = self._fetch_snapshot_checked(
                client, cache
            )
            return snapshot, fetch_error, updated

        def on_success(
            result: tuple[
                FeedListSnapshot | None, BaseException | None, Any
            ],
        ) -> None:
            snapshot, fetch_error, updated = result
            if updated is _NO_CHANGES:
                self.app.set_status("No changes")
                return
            self._apply_mutation_snapshot(snapshot, fetch_error)
            display_title = (
                str(updated.get("title") or new_title)
                if isinstance(updated, dict)
                else new_title
            )
            message = f"feed updated: {display_title}"
            if fetch_error is not None:
                self.app.set_status(
                    f"{message} (reload failed: {_error_text(fetch_error)})",
                    error=True,
                )
            else:
                self.app.set_status(message)

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Update feed failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            "feed_update",
            f"Updating {current_title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def _prompt_rename_category(self, category: dict[str, Any]) -> None:
        if category.get("id") is None:
            self.app.set_status(
                "Cannot rename an uncategorized placeholder", error=True
            )
            return
        category_id = _as_int(category.get("id"))
        current_title = str(category.get("title") or "")

        def submit(text: str) -> None:
            title = text.strip()
            if not title:
                self.app.set_status("Category name cannot be empty", error=True)
                return
            if title == current_title:
                self.app.set_status("No changes")
                return
            self._rename_category(category_id, current_title, title)

        self.app.open_prompt(
            "Category name: ",
            initial=current_title,
            on_submit=submit,
        )

    def _rename_category(
        self, category_id: int, current_title: str, new_title: str
    ) -> None:
        client = self.app.client
        cache = self.app.cache

        def work() -> tuple[
            FeedListSnapshot | None, BaseException | None, Any
        ]:
            updated = client.update_category(category_id, title=new_title)
            if isinstance(updated, dict) and updated.get("id") is not None:
                cache.store_category(updated)
            snapshot, fetch_error = self._fetch_snapshot_checked(
                client, cache
            )
            return snapshot, fetch_error, updated

        def on_success(
            result: tuple[
                FeedListSnapshot | None, BaseException | None, Any
            ],
        ) -> None:
            snapshot, fetch_error, updated = result
            self._apply_mutation_snapshot(snapshot, fetch_error)
            display_title = (
                str(updated.get("title") or new_title)
                if isinstance(updated, dict)
                else new_title
            )
            message = f"category renamed: {display_title}"
            if fetch_error is not None:
                self.app.set_status(
                    f"{message} (reload failed: {_error_text(fetch_error)})",
                    error=True,
                )
            else:
                self.app.set_status(message)

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Rename category failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            "category_rename",
            f"Renaming category {current_title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def request_delete_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            self.app.set_status("Nothing selected", error=True)
            return
        if row.kind == "feed" and row.feed is not None:
            feed = dict(row.feed)
            title = str(feed.get("title") or feed.get("id"))
            self.app.request_confirm(
                f"Delete feed {title!r}?",
                lambda: self._delete_feed(feed),
                respect_config=False,
            )
            return
        category = dict(row.category)
        title = str(category.get("title") or category.get("id"))
        category_id = category.get("id")
        feed_count = sum(
            1
            for feed in self.feeds
            if _feed_category_id(feed) == category_id
        )
        if feed_count:
            self.app.set_status(
                f"Category {title!r} still has {feed_count} feed(s) "
                "— move or delete them first",
                error=True,
            )
            return
        if category_id is None:
            self.app.set_status(
                "Cannot delete an uncategorized placeholder", error=True
            )
            return
        self.app.request_confirm(
            f"Delete category {title!r}?",
            lambda: self._delete_category(category),
            respect_config=False,
        )

    def _delete_feed(self, feed: dict[str, Any]) -> None:
        feed_id = _as_int(feed.get("id"))
        title = str(feed.get("title") or feed_id)
        client = self.app.client
        cache = self.app.cache

        def work() -> tuple[
            FeedListSnapshot | None, BaseException | None
        ]:
            client.delete_feed(feed_id)
            cache.forget_feed(feed_id)
            return self._fetch_snapshot_checked(client, cache)

        def on_success(
            result: tuple[
                FeedListSnapshot | None, BaseException | None
            ],
        ) -> None:
            snapshot, fetch_error = result
            self._apply_mutation_snapshot(snapshot, fetch_error)
            message = f"feed deleted: {title}"
            if fetch_error is not None:
                self.app.set_status(
                    f"{message} (reload failed: {_error_text(fetch_error)})",
                    error=True,
                )
            else:
                self.app.set_status(message)

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Delete feed failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            "feed_delete",
            f"Deleting {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def _delete_category(self, category: dict[str, Any]) -> None:
        category_id = _as_int(category.get("id"))
        title = str(category.get("title") or category_id)
        client = self.app.client
        cache = self.app.cache

        def work() -> tuple[
            FeedListSnapshot | None, BaseException | None
        ]:
            client.delete_category(category_id)
            cache.forget_category(category_id)
            return self._fetch_snapshot_checked(client, cache)

        def on_success(
            result: tuple[
                FeedListSnapshot | None, BaseException | None
            ],
        ) -> None:
            snapshot, fetch_error = result
            self._apply_mutation_snapshot(snapshot, fetch_error)
            message = f"category deleted: {title}"
            if fetch_error is not None:
                self.app.set_status(
                    f"{message} (reload failed: {_error_text(fetch_error)})",
                    error=True,
                )
            else:
                self.app.set_status(message)

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"Delete category failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            "category_delete",
            f"Deleting category {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def prompt_export_opml(self) -> None:
        def submit(text: str) -> None:
            raw_path = text.strip()
            if not raw_path:
                self.app.set_status("Export cancelled")
                return
            self._export_opml(raw_path)

        self.app.open_prompt(
            "Export OPML to: ",
            initial="~/miniread.opml",
            on_submit=submit,
        )

    def _export_opml(self, raw_path: str) -> None:
        path = Path(raw_path).expanduser()
        client = self.app.client

        def work() -> Path:
            xml = client.export_opml()
            parent = path.parent
            if parent and not parent.exists():
                parent.mkdir(parents=True, exist_ok=True)
            path.write_text(xml, encoding="utf-8")
            return path

        def on_success(written: Path) -> None:
            self.app.set_status(f"OPML exported to {written}")

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"OPML export failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            "opml_export",
            f"Exporting OPML to {path}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def prompt_import_opml(self) -> None:
        def submit(text: str) -> None:
            raw_path = text.strip()
            if not raw_path:
                self.app.set_status("Import cancelled")
                return
            self._import_opml(raw_path)

        self.app.open_prompt(
            "Import OPML from: ",
            initial="~/miniread.opml",
            on_submit=submit,
        )

    def _import_opml(self, raw_path: str) -> None:
        path = Path(raw_path).expanduser()
        client = self.app.client
        cache = self.app.cache

        def work() -> tuple[
            FeedListSnapshot | None, BaseException | None, Path
        ]:
            xml = path.read_text(encoding="utf-8")
            if not xml.strip():
                raise ValueError("empty OPML file")
            client.import_opml(xml)
            snapshot, fetch_error = self._fetch_snapshot_checked(
                client, cache
            )
            return snapshot, fetch_error, path

        def on_success(
            result: tuple[
                FeedListSnapshot | None, BaseException | None, Path
            ],
        ) -> None:
            snapshot, fetch_error, written = result
            self._apply_mutation_snapshot(snapshot, fetch_error)
            message = f"OPML imported from {written}"
            if fetch_error is not None:
                self.app.set_status(
                    f"{message} (reload failed: {_error_text(fetch_error)})",
                    error=True,
                )
            else:
                self.app.set_status(message)

        def on_error(error: BaseException) -> None:
            self.app.set_status(
                f"OPML import failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            "opml_import",
            f"Importing OPML from {path}…",
            work,
            on_success=on_success,
            on_error=on_error,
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

    def resolve_category(self, spec: str) -> dict[str, Any] | None:
        text = spec.strip()
        if not text:
            return None
        if text.isdigit():
            category_id = int(text)
            for category in self.categories:
                if _as_int(category.get("id"), -1) == category_id:
                    return category
        lowered = text.casefold()
        for category in self.categories:
            if str(category.get("title") or "").casefold() == lowered:
                return category
        for category in self.categories:
            if lowered in str(category.get("title") or "").casefold():
                return category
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

    def command_names(self) -> tuple[str, ...]:
        return ("search", "refresh", "catchup", "sort")

    def _command_sort(self, args: str) -> None:
        try:
            order, direction = parse_sort_args("feed", args)
        except ValueError as exc:
            self.app.set_status(f"sort: {exc}", error=True)
            return
        self.order = order
        self.direction = direction
        self.app.feed_sort_order = order
        self.app.feed_sort_direction = direction
        self._resort()
        self.app.set_status(f"Sort: {self.order} {self.direction}")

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
            arg = args.strip()
            if not arg:
                self.refresh_all()
                return True
            lowered = arg.casefold()
            if lowered == "all":
                self.refresh_all()
                return True
            if lowered in ("feed", "category"):
                row = self._selected_row()
                if row is None:
                    return True
                if lowered == "feed":
                    if row.kind != "feed" or row.feed is None:
                        self.app.set_status("refresh: select a feed", error=True)
                        return True
                    self.refresh_feed(row.feed)
                else:
                    if row.kind != "category" or row.category.get("id") is None:
                        self.app.set_status(
                            "refresh: select a category", error=True
                        )
                        return True
                    self.refresh_category(row.category)
                return True
            feed = self.resolve_feed(arg)
            if feed is not None:
                self.refresh_feed(feed)
                return True
            category = self.resolve_category(arg)
            if category is not None and category.get("id") is not None:
                self.refresh_category(category)
                return True
            self.app.set_status(
                f"refresh: feed not found: {args}", error=True
            )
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
                    if row.kind != "category":
                        self.app.set_status(
                            "catchup: select a category", error=True
                        )
                        return True
                    if row.category.get("id") is None:
                        self.app.set_status(
                            "Cannot catch up an uncategorized placeholder",
                            error=True,
                        )
                        return True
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
            category = self.resolve_category(arg)
            if category is not None:
                if category.get("id") is None:
                    self.app.set_status(
                        "Cannot catch up an uncategorized placeholder",
                        error=True,
                    )
                    return True
                cat = dict(category)
                self.app.request_confirm(
                    f"Catch up category {cat.get('title')!r}?",
                    lambda c=cat: self._catchup_category(dict(c)),
                )
                return True
            self.app.set_status(f"catchup: not found: {arg}", error=True)
            return True
        if name == "sort":
            self._command_sort(args)
            return True
        return False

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
        elif action == "toggle_collapse":
            self.toggle_collapse()
        elif action == "view_unread_all":
            self.toggle_unread_view()
        elif action == "open":
            self.open_selected()
        elif action == "next_unread":
            self.next_unread()
        elif action == "prev_unread":
            self.prev_unread()
        elif action == "cycle_order":
            self.cycle_order()
        elif action == "reverse_sort":
            self.reverse_direction()
        elif action == "refresh":
            self.refresh_all()
        elif action == "refresh_feed":
            self.refresh_selected_feed()
        elif action == "catchup":
            self.request_catchup_selected()
        elif action == "catchup_all":
            self.request_catchup_all()
        elif action == "mark_unread":
            self.request_mark_unread_selected()
        elif action == "jump_category":
            name = key.name
            if len(name) == 1 and name.isdigit():
                self.jump_category(int(name))
            else:
                for binding in self.app._effective_for(
                    self.name, self.default_bindings
                ):
                    if binding.action != "jump_category":
                        continue
                    if name in binding.keys:
                        self.jump_category(binding.keys.index(name) + 1)
                    break
        elif action == "reload":
            self.request_server_load(initial=False)
        elif action == "search":
            self.prompt_search()
        elif action == "add_feed":
            self.prompt_add_feed()
        elif action == "add_category":
            self.prompt_add_category()
        elif action == "edit":
            self.prompt_edit_selected()
        elif action == "delete":
            self.request_delete_selected()
        elif action == "export":
            self.prompt_export_opml()
        elif action == "import":
            self.prompt_import_opml()
        else:
            return False
        return True

    # -- rendering ------------------------------------------------------
    def header_text(self) -> str:
        count = len(self.feeds)
        noun = "feed" if count == 1 else "feeds"
        cached = " (cached)" if self.source == "cache" else ""
        view = " — unread only" if self.view == "unread" else ""
        return (
            f"miniread — {count} {noun}, "
            f"{self.total_unread} unread{cached}{view}"
        )

    def status_text(self) -> str:
        if not self.rows:
            if self.feeds and self.view == "unread":
                return "No unread feeds — TAB shows all"
            return "No feeds — press L to reload"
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
    message = getattr(error, "error_message", None)
    text = " ".join(str(message or error).split())
    if not text:
        text = type(error).__name__
    return text
