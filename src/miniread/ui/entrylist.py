"""Minimal entry-list screen for M5 (expanded in M6).

M5 only needs a working list for the checkpoint: cover a feed (or category /
all entries), display titles with the slrn-style flags and allow moving and
returning to the feed list.  M6 replaces/extends this with views, sorting,
pagination, search and mark actions; the :class:`EntrySource` and screen
hooks are the extension points.
"""

from __future__ import annotations

import curses
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ..app import Binding, Screen
from ..tui.draw import ListRow, ScrollableList, clip_text, display_width
from ..tui.input import Key

__all__ = ["EntryListScreen", "EntrySource", "format_entry_row", "entry_flag"]


@dataclass(frozen=True)
class EntrySource:
    """Describes which entries an :class:`EntryListScreen` shows."""

    kind: str  # "feed" | "category" | "all" | "search"
    title: str = "Entries"
    feed: dict[str, Any] | None = None
    category: dict[str, Any] | None = None
    search: str = ""

    @classmethod
    def feed_source(cls, feed: dict[str, Any], category: dict[str, Any] | None = None) -> "EntrySource":
        return cls(
            kind="feed",
            title=str(feed.get("title") or "Feed"),
            feed=dict(feed),
            category=dict(category) if isinstance(category, dict) else None,
        )

    @classmethod
    def category_source(cls, category: dict[str, Any]) -> "EntrySource":
        return cls(
            kind="category",
            title=str(category.get("title") or "Category"),
            category=dict(category),
        )

    @classmethod
    def all_source(cls, title: str = "All entries") -> "EntrySource":
        return cls(kind="all", title=title)

    @classmethod
    def search_source(cls, query: str) -> "EntrySource":
        return cls(
            kind="search",
            title=f"Search: {query}",
            search=query,
        )


def entry_flag(entry: dict[str, Any]) -> str:
    """Return the one-character flag: ``*`` starred, ``-`` read, ``N`` unread."""
    if bool(entry.get("starred")):
        return "*"
    if str(entry.get("status") or "unread") == "read":
        return "-"
    return "N"


def _entry_date(entry: dict[str, Any]) -> str:
    raw = str(entry.get("published_at") or entry.get("created_at") or "").strip()
    if not raw:
        return ""
    text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return raw[:16].replace("T", " ")
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.strftime("%m-%d %H:%M")


def format_entry_row(entry: dict[str, Any], width: int) -> ListRow:
    flag = entry_flag(entry)
    feed = entry.get("feed") if isinstance(entry.get("feed"), dict) else {}
    feed_title = str(feed.get("title") or entry.get("feed_id") or "")
    date = _entry_date(entry)
    title = str(entry.get("title") or "")
    prefix = f"{flag}  {clip_text(feed_title, 18):<18}  {date:<11}  "
    # The prefix columns are rendered with display-width clipping; the title
    # fills the remaining width (ScrollableList/render clips again safely).
    prefix_width = display_width(prefix)
    remaining = max(1, int(width) - prefix_width)
    text = prefix + clip_text(title, remaining)
    attr = 0
    if flag == "*":
        attr = curses.A_BOLD
    return ListRow(text, attr)


class EntryListScreen(Screen):
    name = "entrylist"
    title = "Entry list"
    default_bindings = (
        Binding("up", ("k", "UP"), "Move up"),
        Binding("down", ("j", "DOWN"), "Move down"),
        Binding("page_up", ("PGUP", "C-b"), "Page up"),
        Binding("page_down", ("PGDN", "SPACE", "f"), "Page down"),
        Binding("top", ("HOME",), "Top"),
        Binding("bottom", ("END",), "Bottom"),
        Binding("open", ("ENTER",), "Open the article (M7)"),
        Binding("refresh", ("R",), "Refresh this view from the server"),
    )

    def __init__(
        self,
        app: Any,
        source: EntrySource | dict[str, Any],
    ) -> None:
        super().__init__(app)
        if isinstance(source, dict):
            source = EntrySource.feed_source(source)
        self.source = source
        self.view = "unread"
        self.order = app.sort_order
        self.direction = app.sort_direction
        self.entries: list[dict[str, Any]] = []
        self.total = 0
        self.offline = False
        self._from_cache = False
        self.list = ScrollableList([])
        self._last_width = -1
        self._loaded = False

    # -- lifecycle ------------------------------------------------------
    def on_enter(self) -> None:
        self.load_from_cache()
        self.load_from_server()

    def on_resume(self) -> None:
        pass

    # -- query helpers --------------------------------------------------
    def _cache_filters(self) -> dict[str, Any]:
        filters: dict[str, Any] = {
            "status": "unread" if self.view == "unread" else None,
            "order": self.order,
            "direction": self.direction,
            "limit": self.app.config.reading.entry_page_size,
        }
        if self.view == "starred":
            filters["starred"] = True
            filters["status"] = None
        if self.source.kind == "feed" and self.source.feed is not None:
            filters["feed_id"] = int(self.source.feed.get("id"))
        elif self.source.kind == "category" and self.source.category is not None:
            filters["category_id"] = int(self.source.category.get("id"))
        elif self.source.kind == "search":
            filters["search"] = self.source.search
        return filters

    def _server_fetch(self) -> dict[str, Any]:
        client = self.app.client
        filters = self._cache_filters()
        limit = filters.pop("limit")
        status = filters.pop("status")
        order = filters.pop("order")
        direction = filters.pop("direction")
        common: dict[str, Any] = {
            "status": status,
            "order": order,
            "direction": direction,
            "limit": limit,
            "starred": filters.get("starred"),
            "search": filters.get("search"),
        }
        if self.source.kind == "feed" and self.source.feed is not None:
            page = client.feed_entries(int(self.source.feed.get("id")), **common)
        elif self.source.kind == "category" and self.source.category is not None:
            page = client.category_entries(
                int(self.source.category.get("id")), **common
            )
        else:
            page = client.entries(**common)
        if not isinstance(page, dict):
            raise ValueError("unexpected entries response")
        if not isinstance(page.get("entries"), list):
            raise ValueError("entries response is missing an entries list")
        if "total" not in page:
            page = dict(page)
            page["total"] = len(page["entries"])
        return page

    def load_from_cache(self) -> None:
        try:
            page = self.app.cache.entry_page(**self._cache_filters())
        except Exception:
            page = {"total": 0, "entries": []}
        entries = list(page.get("entries") or [])
        self.entries = entries
        self.total = int(page.get("total") or len(entries))
        self._from_cache = bool(entries)
        if entries:
            self.offline = True
            self._rebuild_items(self._last_width if self._last_width > 0 else 80)
        self._loaded = True

    def load_from_server(self) -> bool:
        cache = self.app.cache

        def work() -> dict[str, Any]:
            page = self._server_fetch()
            cache.store_entry_page(page)
            return page

        def on_success(page: dict[str, Any]) -> None:
            self.entries = list(page.get("entries") or [])
            self.total = int(page.get("total") or len(self.entries))
            self.offline = False
            self._from_cache = False
            self._rebuild_items(self._last_width if self._last_width > 0 else 80)
            self.app.set_status(
                f"Loaded {len(self.entries)} entries from {self.source.title}"
            )

        def on_error(error: BaseException) -> None:
            message = " ".join(str(error).split()) or type(error).__name__
            if self.entries:
                self.offline = True
                self._from_cache = True
                self.app.set_status(
                    f"Working from cache: {message}", error=True
                )
            else:
                self.offline = True
                self.app.set_status(f"Could not load entries: {message}", error=True)

        return self.app.start_background(
            f"entrylist_load_{self.source.kind}",
            f"Loading {self.source.title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def refresh_from_server(self) -> None:
        self.load_from_server()

    # -- actions / commands --------------------------------------------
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
        elif action == "open":
            self.app.set_status("Article view arrives in M7")
        elif action == "refresh":
            self.refresh_from_server()
        else:
            return False
        return True

    def command(self, name: str, args: str) -> bool:
        if name == "refresh" and not args:
            self.refresh_from_server()
            return True
        if name == "catchup":
            self.app.set_status("Catch-up in the entry list arrives in M6", error=True)
            return True
        return False

    # -- rendering ------------------------------------------------------
    def header_text(self) -> str:
        pos = self.list.cursor + 1 if self.entries else 0
        total = self.total if self.total >= len(self.entries) else len(self.entries)
        view = "unread" if self.view == "unread" else self.view
        cached = " — (cached)" if self.offline and self._from_cache else ""
        return (
            f"{self.source.title} — {view} — {pos}/{total} — "
            f"{self.order} {self.direction}{cached}"
        )

    def status_text(self) -> str:
        if not self.entries:
            return "No entries — R refresh, q back"
        return "q back — ? help, Q quit"

    def _rebuild_items(self, width: int) -> None:
        width = max(1, int(width))
        self._last_width = width
        self.list.set_items(
            [format_entry_row(entry, width) for entry in self.entries]
        )

    def render(self, frame: Any) -> None:
        frame.draw_header(self.header_text())
        width = int(getattr(frame, "cols", 80) or 80)
        if width != self._last_width:
            self._rebuild_items(width)
        frame.render_list(self.list)
