"""Entry list ("article list") screen for miniread (M6).

One line per entry: slrn-style flag, feed title, date and title.  Views
(unread / all / starred / search), sorting, pagination and marks are
server-driven through the Miniflux entry APIs and written through to the
local cache.  When the server is unreachable the cache supplies the list
(``(cached)`` in the header) and mutations are queued in the cache's
pending-write queue for replay once the server is reachable again.
"""

from __future__ import annotations

import curses
import shlex
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

from ..app import Binding, Screen
from ..http import NetworkError
from ..tui.draw import ListRow, ScrollableList, clip_text, display_width
from ..tui.input import Key
from .ordering import (
    ENTRY_SORT_DEFAULT_DIRECTION,
    ENTRY_SORT_ORDERS,
    ordered_feeds,
    parse_sort_args,
)

__all__ = [
    "EntryListScreen",
    "EntrySource",
    "ORDERS",
    "build_browser_command",
    "entry_flag",
    "format_entry_row",
    "spawn_browser",
]

ORDERS = ENTRY_SORT_ORDERS
_MORE_UNREAD = "unread"

# Internal sort names mapped to the server's accepted ``order`` values.
# Miniflux 2.3.x has no "updated_at" order; its updated timestamp column is
# named "changed_at".
_SERVER_ORDER = {
    "published_at": "published_at",
    "updated_at": "changed_at",
    "title": "title",
    # The server cannot sort by unread-ness: fetch by published_at and sort
    # each page locally with unread entries first.
    "unread": "published_at",
}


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


def entry_flag(entry: dict[str, Any], *, session_marked: bool = False) -> str:
    """Return the one-character flag.

    ``*`` starred, ``d`` read and marked read in this session (``d``),
    ``-`` read, ``N`` unread.
    """
    if bool(entry.get("starred")):
        return "*"
    if str(entry.get("status") or "unread") == "read":
        return "d" if session_marked else "-"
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


def format_entry_row(
    entry: dict[str, Any],
    width: int,
    *,
    session_marked: bool = False,
) -> ListRow:
    """Format one entry as a dense line clipped to *width* cells."""
    width = max(1, int(width))
    flag = entry_flag(entry, session_marked=session_marked)
    feed = entry.get("feed") if isinstance(entry.get("feed"), dict) else {}
    feed_title = str(feed.get("title") or entry.get("feed_id") or "")
    date = _entry_date(entry)
    title = str(entry.get("title") or "")

    feed_col = clip_text(feed_title, 18)
    feed_col += " " * max(0, 18 - display_width(feed_col))
    date_col = clip_text(date, 11)
    date_col += " " * max(0, 11 - display_width(date_col))
    prefix = f"{flag}  {feed_col}  {date_col}  "
    prefix_width = display_width(prefix)
    remaining = max(1, width - prefix_width)
    text = clip_text(prefix + clip_text(title, remaining), width)
    attr = curses.A_BOLD if flag == "*" else 0
    return ListRow(text, attr)


def _shell_quote(value: str) -> str:
    """Quote *value* for POSIX shell use, always wrapping it in single quotes."""
    return "'" + str(value).replace("'", "'\"'\"'") + "'"


def build_browser_command(template: str, url: str) -> str:
    """Build a POSIX shell command for *template* and *url*.

    ``%u`` is replaced by a single-quoted URL; when the template has no
    ``%u`` placeholder the quoted URL is appended.
    """
    quoted = _shell_quote(str(url))
    template = str(template or "").strip()
    if not template:
        return quoted
    if "%u" in template:
        return template.replace("%u", quoted)
    return f"{template} {quoted}"


def spawn_browser(command: str, *, popen: Any = None) -> Any:
    """Launch *command* through ``/bin/sh`` detached from the UI process.

    The process is started in a new session with its standard streams
    detached; this function does not wait for it.
    """
    launcher = popen or subprocess.Popen
    return launcher(
        ["/bin/sh", "-c", command],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def _error_text(error: BaseException) -> str:
    text = " ".join(str(error).split())
    if not text:
        text = type(error).__name__
    return text


class EntryListScreen(Screen):
    name = "entrylist"
    title = "Entry list"
    default_bindings = (
        Binding("up", ("k", "UP"), "Move up"),
        Binding("down", ("j", "DOWN"), "Move down"),
        Binding("page_up", ("PGUP", "C-b"), "Page up"),
        Binding("page_down", ("PGDN", "SPACE", "f"), "Page down"),
        Binding("top", ("g", "HOME"), "Top"),
        Binding("bottom", ("G", "END"), "Bottom"),
        Binding("open", ("ENTER",), "Open the article"),
        Binding("toggle_read", ("m",), "Toggle read/unread"),
        Binding("mark_read_down", ("d",), "Mark read and move down"),
        Binding("mark_above_read", ("C",), "Mark all entries above the cursor read"),
        Binding("mark_unread_view", ("U",), "Mark all entries in this view unread"),
        Binding("toggle_star", ("b", "*"), "Toggle starred"),
        Binding("next_unread", ("n",), "Next unread entry"),
        Binding("prev_unread", ("p",), "Previous unread entry"),
        Binding("next_feed", ("N",), "Next feed with unread entries"),
        Binding("prev_feed", ("P",), "Previous feed with unread entries"),
        Binding("view_unread_all", ("TAB",), "Toggle unread only / all entries"),
        Binding("view_all_starred", ("s",), "Toggle all / starred only"),
        Binding("cycle_order", ("o",), "Cycle sort order"),
        Binding("reverse_sort", ("S",), "Reverse sort direction"),
        Binding("search", ("/",), "Search entries"),
        Binding(
            "refresh",
            ("R",),
            "Refresh the current feed or category (or all feeds) and reload",
        ),
        Binding("reload", ("L", "F5"), "Reload entry list from server"),
        Binding("catchup", ("c",), "Catch up all entries in this view"),
        Binding(
            "fetch_content",
            ("r",),
            "Fetch full content from the original site",
        ),
        Binding("browser", ("v",), "Open the selected entry in the browser"),
        Binding("save", ("w",), "Save the entry (server-side integration)"),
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
        self.search = source.search if source.kind == "search" else ""
        if source.kind == "search" and source.search:
            self.view = "search"
        elif source.kind == "all":
            self.view = "all"
        else:
            self.view = "unread"
        self.order = app.sort_order
        self.direction = app.sort_direction
        self.entries: list[dict[str, Any]] = []
        self.total = 0
        self.offset = 0
        self.offline = False
        self._from_cache = False
        self.list = ScrollableList([])
        self._last_width = -1
        self._session_read: set[int] = set()
        self._generation = 0
        self._job_seq = 0
        self._loading_more = False
        self._more_move: int | str = 1
        self._more_callback: Callable[[int | None], None] | None = None
        self._more_unread_direction = 1
        self._search_base_view = "all"
        self._search_history: list[str] = []

    # -- lifecycle ------------------------------------------------------
    def on_enter(self) -> None:
        self._reset_and_reload()

    def on_resume(self) -> None:
        pass

    @property
    def page_size(self) -> int:
        return max(1, int(self.app.config.reading.entry_page_size))

    def _reset_and_reload(self) -> None:
        self._generation += 1
        self._loading_more = False
        self._more_callback = None
        self.entries = []
        self.total = 0
        self.offset = 0
        self._from_cache = False
        self.offline = False
        self.list.set_items([], cursor=0)
        self.list.offset = 0
        self._rebuild_items(self._last_width if self._last_width > 0 else 80)
        self.load_from_cache()
        self.load_from_server()

    # -- query helpers --------------------------------------------------
    def _view_label(self) -> str:
        if self.view == "search":
            if self.source.kind == "search":
                return "search"
            return f"search: {self.search}" if self.search else "search"
        return self.view

    def _status_filter(self) -> str | None:
        if self.view == "unread":
            return "unread"
        if self.view == "search" and self._search_base_view == "unread":
            return "unread"
        return None

    def _starred_filter(self) -> bool | None:
        if self.view == "starred":
            return True
        if self.view == "search" and self._search_base_view == "starred":
            return True
        return None

    def _source_filters(self) -> dict[str, Any]:
        filters: dict[str, Any] = {}
        if self.source.kind == "feed" and self.source.feed is not None:
            filters["feed_id"] = int(self.source.feed.get("id"))
        elif self.source.kind == "category" and self.source.category is not None:
            filters["category_id"] = int(self.source.category.get("id"))
        return filters

    def _cache_filters(
        self,
        *,
        offset: int = 0,
        limit: int | None = None,
        status_override: str | None = None,
    ) -> dict[str, Any]:
        filters: dict[str, Any] = {
            "status": self._status_filter() if status_override is None else status_override,
            "order": self.order,
            "direction": self.direction,
            "limit": self.page_size if limit is None else int(limit),
            "offset": int(offset),
            "starred": self._starred_filter(),
            "search": self.search or None,
        }
        filters.update(self._source_filters())
        return filters

    def _server_fetch(
        self,
        *,
        offset: int = 0,
        limit: int | None = None,
        status_override: str | None = None,
    ) -> dict[str, Any]:
        client = self.app.client
        status = self._status_filter() if status_override is None else status_override
        common: dict[str, Any] = {
            "status": status,
            "order": _SERVER_ORDER[self.order],
            "direction": self.direction,
            "limit": self.page_size if limit is None else int(limit),
            "offset": int(offset),
            "starred": self._starred_filter(),
            "search": self.search or None,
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
        result = dict(page)
        entries = [dict(entry) for entry in page["entries"] if isinstance(entry, dict)]
        if "total" not in result:
            result["total"] = len(entries)
        if self.order == "unread":
            # Local-only order: unread first, preserving the server's
            # published_at order within each group.
            entries.sort(key=lambda entry: 0 if entry.get("status") == "unread" else 1)
        result["entries"] = entries
        return result

    def _pending_by_entry(self) -> dict[int, dict[str, Any]]:
        result: dict[int, dict[str, Any]] = {}
        try:
            pending = self.app.cache.pending_list()
        except Exception:
            return result
        for write in pending:
            result.setdefault(int(write.entry_id), {})[write.kind] = write
        return result

    def _merge_pending(self, entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        pending = self._pending_by_entry()
        merged: list[dict[str, Any]] = []
        for raw in entries:
            entry = dict(raw)
            writes = pending.get(int(entry.get("id", 0)), {})
            status_write = writes.get("status")
            if status_write is not None:
                entry["status"] = str(status_write.value)
            star_write = writes.get("starred")
            if star_write is not None:
                entry["starred"] = bool(star_write.desired_starred)
            merged.append(entry)
        return merged

    def load_from_cache(self) -> None:
        try:
            page = self.app.cache.entry_page(
                **self._cache_filters(offset=0, limit=self.page_size)
            )
        except Exception:
            page = {"total": 0, "entries": []}
        entries = [dict(entry) for entry in page.get("entries") or [] if isinstance(entry, dict)]
        self.entries = entries
        self.total = int(page.get("total") or len(entries))
        self.offset = len(entries)
        if entries:
            self.offline = True
            self._from_cache = True
            self._rebuild_items(self._last_width if self._last_width > 0 else 80)
        else:
            self._from_cache = False

    def _cursor_entry_id(self) -> int | None:
        if not self.entries:
            return None
        index = max(0, min(self.list.cursor, len(self.entries) - 1))
        try:
            return int(self.entries[index].get("id"))
        except (TypeError, ValueError):
            return None

    def _apply_entries(
        self,
        entries: list[dict[str, Any]],
        *,
        selected_id: int | None = None,
    ) -> None:
        self.entries = entries
        self.offset = len(entries)
        width = self._last_width if self._last_width > 0 else 80
        self._rebuild_items(width)
        cursor = 0
        if selected_id is not None:
            for index, entry in enumerate(entries):
                if int(entry.get("id", -1)) == selected_id:
                    cursor = index
                    break
        if entries:
            cursor = max(0, min(cursor, len(entries) - 1))
        self.list.set_items(self.list.items, cursor=cursor)

    def _apply_server_page(self, page: dict[str, Any]) -> None:
        selected_id = self._cursor_entry_id()
        entries = self._merge_pending(page.get("entries") or [])
        total = page.get("total")
        try:
            total_value = int(total) if total is not None else len(entries)
        except (TypeError, ValueError):
            total_value = len(entries)
        self.offline = False
        self._from_cache = False
        self.total = total_value
        self._apply_entries(entries, selected_id=selected_id)

    def load_from_server(self) -> bool:
        cache = self.app.cache
        generation = self._generation
        self._job_seq += 1
        job_seq = self._job_seq

        def work() -> dict[str, Any]:
            page = self._server_fetch(offset=0, limit=self.page_size)
            cache.store_entry_page(page)
            return page

        def on_success(page: dict[str, Any]) -> None:
            if generation != self._generation:
                return
            self._apply_server_page(page)
            self.app.set_status(
                f"Loaded {len(self.entries)} entries from {self.source.title}"
            )
            if cache.pending_count():
                self.app.flush_pending_writes()

        def on_error(error: BaseException) -> None:
            if generation != self._generation:
                return
            message = _error_text(error)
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
            f"entrylist_load_{generation}_{job_seq}",
            f"Loading {self.source.title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def refresh_from_server(self) -> None:
        self.load_from_server()

    def reload_view(self) -> None:
        self.load_from_server()

    # -- pagination / load more ----------------------------------------
    @property
    def has_more(self) -> bool:
        return len(self.entries) < int(self.total)

    def _next_job_name(self, prefix: str) -> str:
        self._job_seq += 1
        return f"{prefix}_{self._generation}_{self._job_seq}"

    def _request_more(
        self,
        move: int | str = 1,
        *,
        callback: Callable[[int | None], None] | None = None,
    ) -> bool:
        if not self.has_more or self._loading_more:
            return False
        self._loading_more = True
        self._more_move = move
        self._more_callback = callback
        offset = len(self.entries)
        if self.offline:
            try:
                page = self.app.cache.entry_page(
                    **self._cache_filters(offset=offset, limit=self.page_size)
                )
            except Exception as exc:
                self._loading_more = False
                self._more_callback = None
                self.app.set_status(f"Load more failed: {_error_text(exc)}", error=True)
                return False
            self._append_more_page(page, move, from_server=False)
            return True

        cache = self.app.cache
        generation = self._generation

        def work() -> dict[str, Any]:
            page = self._server_fetch(
                offset=offset, limit=self.page_size
            )
            cache.store_entry_page(page)
            return page

        def on_success(page: dict[str, Any]) -> None:
            if generation != self._generation:
                return
            self._append_more_page(page, move, from_server=True)

        def on_error(error: BaseException) -> None:
            if generation != self._generation:
                return
            self._loading_more = False
            self._more_callback = None
            message = _error_text(error)
            if isinstance(error, NetworkError):
                self.offline = True
                self._from_cache = True
            self.app.set_status(f"Load more failed: {message}", error=True)

        started = self.app.start_background(
            self._next_job_name("entrylist_more"),
            "Loading more entries…",
            work,
            on_success=on_success,
            on_error=on_error,
        )
        if not started:
            self._loading_more = False
            self._more_callback = None
        return started

    def request_more_unread(
        self,
        direction: int,
        callback: Callable[[int | None], None] | None = None,
    ) -> bool:
        self._more_unread_direction = 1 if int(direction) > 0 else -1
        return self._request_more(_MORE_UNREAD, callback=callback)

    def _append_more_page(
        self, page: dict[str, Any], move: int | str, *, from_server: bool
    ) -> None:
        self._loading_more = False
        callback = self._more_callback if move == _MORE_UNREAD else None
        self._more_callback = None
        old_count = len(self.entries)
        raw_entries = page.get("entries") if isinstance(page, dict) else None
        if not isinstance(raw_entries, list):
            raw_entries = []
        new_entries = self._merge_pending(
            [dict(entry) for entry in raw_entries if isinstance(entry, dict)]
        )
        self.entries.extend(new_entries)
        total = page.get("total") if isinstance(page, dict) else None
        try:
            total_value = int(total) if total is not None else len(self.entries)
        except (TypeError, ValueError):
            total_value = len(self.entries)
        if not new_entries:
            total_value = len(self.entries)
        self.total = max(total_value, len(self.entries))
        self.offset = len(self.entries)
        if new_entries and from_server:
            self.offline = False
            self._from_cache = False
        width = self._last_width if self._last_width > 0 else 80
        self._rebuild_items(width)
        unread_cursor: int | None = None
        if new_entries and move == _MORE_UNREAD:
            indices = range(old_count, len(self.entries))
            if self._more_unread_direction < 0:
                indices = range(len(self.entries) - 1, old_count - 1, -1)
            for index in indices:
                if str(self.entries[index].get("status") or "unread") != "read":
                    unread_cursor = index
                    break
        if new_entries:
            if move == "down":
                cursor = old_count
            elif move == "end":
                cursor = len(self.entries) - 1
            elif move == _MORE_UNREAD:
                cursor = (
                    unread_cursor
                    if unread_cursor is not None
                    else max(0, min(old_count, len(self.entries) - 1))
                )
            else:
                cursor = max(0, min(old_count, len(self.entries) - 1))
            self.list.set_items(self.list.items, cursor=cursor)
            self.app.set_status(f"Loaded {len(new_entries)} more entries")
        else:
            self.app.set_status("No more entries")
        if callback is not None:
            callback(unread_cursor)

    # -- marks / optimistic write-through ------------------------------
    def _entry_at_cursor(self) -> dict[str, Any] | None:
        if not self.entries:
            return None
        index = max(0, min(self.list.cursor, len(self.entries) - 1))
        return self.entries[index]

    def _entry_index(self, entry_id: int) -> int | None:
        for index, entry in enumerate(self.entries):
            try:
                if int(entry.get("id")) == entry_id:
                    return index
            except (TypeError, ValueError):
                continue
        return None

    def _ensure_cached(self, entry: dict[str, Any]) -> None:
        cache = self.app.cache
        try:
            entry_id = int(entry.get("id"))
        except (TypeError, ValueError):
            return
        if cache.entry(entry_id) is None:
            cache.store_entry(dict(entry))

    def _pending_for(self, entry_id: int, kind: str) -> Any:
        try:
            rows = self.app.cache.pending_list(entry_id=entry_id, kind=kind)
        except Exception:
            return None
        return rows[-1] if rows else None

    def _set_read(
        self,
        entry: dict[str, Any],
        read: bool,
        *,
        session_mark: bool = False,
    ) -> None:
        try:
            entry_id = int(entry.get("id"))
        except (TypeError, ValueError):
            return
        previous = str(entry.get("status") or "unread")
        desired = "read" if read else "unread"
        if previous == desired:
            return
        title = str(entry.get("title") or entry_id)
        self._ensure_cached(entry)
        cache = self.app.cache
        entry["status"] = desired
        if desired == "read":
            if session_mark:
                self._session_read.add(entry_id)
        else:
            self._session_read.discard(entry_id)
        cache.update_entry_flags(entry_id, read=(desired == "read"), queue=True)
        pending = self._pending_for(entry_id, "status")
        self._rebuild_items(self._last_width if self._last_width > 0 else 80)
        if pending is None:
            return

        client = self.app.client

        def work() -> None:
            client.set_entries_status([entry_id], desired)

        def on_success(_value: Any) -> None:
            current = cache.pending_get(pending.id)
            if (
                current is not None
                and current.synced_at is None
                and current.value == desired
            ):
                cache.pending_remove(pending.id)
            self.app.set_status(
                f"{'Marked read' if desired == 'read' else 'Marked unread'}: {title}"
            )

        def on_error(error: BaseException) -> None:
            message = _error_text(error)
            if isinstance(error, NetworkError):
                self.offline = True
                self._from_cache = True
                self.app.set_status(
                    f"Offline — change queued: {message}", error=True
                )
                return
            current = cache.pending_get(pending.id)
            if current is not None and current.value != desired:
                # A newer optimistic change superseded this write.
                return
            if current is not None:
                cache.pending_remove(pending.id)
            index = self._entry_index(entry_id)
            live = self.entries[index] if index is not None else entry
            if str(live.get("status") or "unread") == desired:
                live["status"] = previous
                if previous != "read":
                    self._session_read.discard(entry_id)
                cache.update_entry_flags(
                    entry_id, read=(previous == "read"), queue=False
                )
                self._rebuild_items(self._last_width if self._last_width > 0 else 80)
            self.app.set_status(f"Mark failed: {message}", error=True)

        self.app.start_background(
            self._next_job_name("entrylist_mark_status"),
            f"Updating {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def _set_starred(self, entry: dict[str, Any], starred: bool) -> None:
        try:
            entry_id = int(entry.get("id"))
        except (TypeError, ValueError):
            return
        previous = bool(entry.get("starred"))
        if previous == starred:
            return
        title = str(entry.get("title") or entry_id)
        self._ensure_cached(entry)
        cache = self.app.cache
        entry["starred"] = starred
        cache.update_entry_flags(entry_id, starred=starred, queue=True)
        pending = self._pending_for(entry_id, "starred")
        self._rebuild_items(self._last_width if self._last_width > 0 else 80)
        if pending is None:
            return

        client = self.app.client

        def work() -> None:
            # Miniflux exposes only a toggle endpoint; fetch the current state
            # and toggle only when it differs from the desired state.
            current = client.entry(entry_id)
            current_starred = bool(
                current.get("starred") if isinstance(current, dict) else False
            )
            if current_starred != starred:
                client.toggle_bookmark(entry_id)

        def on_success(_value: Any) -> None:
            current = cache.pending_get(pending.id)
            if (
                current is not None
                and current.synced_at is None
                and current.desired_starred == starred
            ):
                cache.pending_remove(pending.id)
            self.app.set_status(
                f"{'Starred' if starred else 'Unstarred'}: {title}"
            )

        def on_error(error: BaseException) -> None:
            message = _error_text(error)
            if isinstance(error, NetworkError):
                self.offline = True
                self._from_cache = True
                self.app.set_status(
                    f"Offline — change queued: {message}", error=True
                )
                return
            current = cache.pending_get(pending.id)
            if current is not None and current.desired_starred != starred:
                return
            if current is not None:
                cache.pending_remove(pending.id)
            index = self._entry_index(entry_id)
            live = self.entries[index] if index is not None else entry
            if bool(live.get("starred")) == starred:
                live["starred"] = previous
                cache.update_entry_flags(entry_id, starred=previous, queue=False)
                self._rebuild_items(self._last_width if self._last_width > 0 else 80)
            self.app.set_status(f"Star failed: {message}", error=True)

        self.app.start_background(
            self._next_job_name("entrylist_mark_star"),
            f"Updating {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def _move_down_after_action(self) -> None:
        if not self.entries:
            return
        if self.list.cursor >= len(self.entries) - 1:
            if self.has_more:
                self._request_more("down")
            return
        self.list.move(1)

    # -- actions --------------------------------------------------------
    def toggle_read_cursor(self) -> None:
        entry = self._entry_at_cursor()
        if entry is None:
            return
        is_read = str(entry.get("status") or "unread") == "read"
        self._set_read(entry, not is_read)

    def mark_read_down(self) -> None:
        entry = self._entry_at_cursor()
        if entry is not None and str(entry.get("status") or "unread") != "read":
            self._set_read(entry, True, session_mark=True)
        self._move_down_after_action()

    def mark_above_read(self) -> None:
        """Mark all unread entries above the cursor as read.

        The cursor entry itself is left unchanged.  The update is applied
        optimistically to the cache and list, sent as a single batched
        request, and queued as pending writes when offline.
        """
        if not self.entries:
            self.app.set_status("No entries", error=True)
            return
        cursor = max(0, min(self.list.cursor, len(self.entries) - 1))
        if cursor == 0:
            self.app.set_status("No entries above cursor")
            return
        targets: list[tuple[int, dict[str, Any], str]] = []
        for entry in self.entries[:cursor]:
            previous = str(entry.get("status") or "unread")
            if previous == "read":
                continue
            try:
                entry_id = int(entry.get("id"))
            except (TypeError, ValueError):
                continue
            targets.append((entry_id, entry, previous))
        if not targets:
            self.app.set_status("No unread entries above cursor")
            return

        ids = [entry_id for entry_id, _entry, _previous in targets]
        previous_status = {entry_id: previous for entry_id, _entry, previous in targets}
        cache = self.app.cache
        for _entry_id, entry, _previous in targets:
            self._ensure_cached(entry)
            entry["status"] = "read"
        self._session_read.update(ids)
        cache.set_entries_status(ids, "read", queue=True)
        width = self._last_width if self._last_width > 0 else 80
        self._rebuild_items(width)
        count = len(ids)

        if self.offline:
            self._from_cache = True
            self.app.set_status(f"Offline — queued {count} mark-read change(s)")
            return

        client = self.app.client
        generation = self._generation

        def work() -> None:
            for start in range(0, count, 1000):
                client.set_entries_status(ids[start : start + 1000], "read")

        def _pending_status_writes() -> list[Any]:
            try:
                return list(cache.pending_list(kind="status"))
            except Exception:
                return []

        def on_success(_value: Any) -> None:
            wanted = set(ids)
            for write in _pending_status_writes():
                if write.entry_id in wanted and write.value == "read":
                    cache.pending_remove(write.id)
            if generation == self._generation:
                self.app.set_status(f"Marked {count} entries above as read")

        def on_error(error: BaseException) -> None:
            message = _error_text(error)
            if isinstance(error, NetworkError):
                self.offline = True
                self._from_cache = True
                if generation == self._generation:
                    self.app.set_status(
                        f"Offline — queued {count} mark-read change(s)",
                        error=True,
                    )
                return
            wanted = set(ids)
            superseded: set[int] = set()
            for write in _pending_status_writes():
                if write.entry_id not in wanted:
                    continue
                if write.value == "read":
                    cache.pending_remove(write.id)
                else:
                    superseded.add(write.entry_id)
            for entry_id in ids:
                if entry_id in superseded:
                    continue
                index = self._entry_index(entry_id)
                if index is None:
                    continue
                live = self.entries[index]
                if str(live.get("status") or "unread") != "read":
                    continue
                prior = previous_status[entry_id]
                live["status"] = prior
                if prior != "read":
                    self._session_read.discard(entry_id)
                cache.update_entry_flags(
                    entry_id, read=(prior == "read"), queue=False
                )
            self._rebuild_items(width)
            if generation == self._generation:
                self.app.set_status(
                    f"Mark above read failed: {message}", error=True
                )

        self.app.start_background(
            self._next_job_name("entrylist_mark_above"),
            f"Marking {count} entries read…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def request_mark_unread_view(self) -> None:
        if not self.entries:
            self.app.set_status("No entries", error=True)
            return
        if self._status_filter() == "unread":
            self.app.set_status("No read entries in view")
            return
        label = self._view_label()
        self.app.request_confirm(
            f"Mark all entries in {self.source.title} ({label}) unread?",
            self._mark_unread_view,
        )

    def _cached_read_ids(self) -> list[int]:
        if self._status_filter() == "unread":
            return []
        cache = self.app.cache
        filters: dict[str, Any] = {
            "status": "read",
            "order": "published_at",
            "direction": self.direction,
            "feed_id": self._source_filters().get("feed_id"),
            "category_id": self._source_filters().get("category_id"),
            "starred": self._starred_filter(),
            "search": self.search or None,
        }
        try:
            rows = cache.entries(**filters)
        except Exception:
            return []
        return [int(entry["id"]) for entry in rows]

    def _fetch_read_ids(self) -> list[int]:
        if self._status_filter() == "unread":
            return []
        ids: list[int] = []
        offset = 0
        while True:
            page = self._server_fetch(
                offset=offset, limit=1000, status_override="read"
            )
            batch = page.get("entries") or []
            if not batch:
                break
            ids.extend(int(entry["id"]) for entry in batch)
            offset += len(batch)
            total = int(page.get("total") or 0)
            if offset >= total or len(batch) < 1000:
                break
        return ids

    def _mark_local_unread(self, ids: Sequence[int]) -> None:
        wanted = {int(entry_id) for entry_id in ids}
        for entry in self.entries:
            try:
                if int(entry.get("id")) in wanted:
                    entry["status"] = "unread"
            except (TypeError, ValueError):
                continue
        self._session_read.difference_update(wanted)
        self._rebuild_items(self._last_width if self._last_width > 0 else 80)

    def _mark_unread_view(self) -> None:
        cache = self.app.cache
        cached_ids = self._cached_read_ids()
        if self.offline:
            if not cached_ids:
                self.app.set_status("No read entries in view")
                return
            cache.set_entries_status(cached_ids, "unread", queue=True)
            self._mark_local_unread(cached_ids)
            self.offline = True
            self._from_cache = True
            self.app.set_status(
                f"Offline — queued {len(cached_ids)} mark-unread change(s)"
            )
            return

        client = self.app.client
        generation = self._generation

        def work() -> dict[str, Any] | None:
            ids = self._fetch_read_ids()
            if not ids:
                return None
            for start in range(0, len(ids), 1000):
                client.set_entries_status(ids[start : start + 1000], "unread")
            cache.set_entries_status(ids, "unread", queue=False)
            page = self._server_fetch(offset=0, limit=self.page_size)
            cache.store_entry_page(page)
            return {"count": len(ids), "page": page}

        def on_success(result: dict[str, Any] | None) -> None:
            if generation != self._generation:
                return
            if result is None:
                self.app.set_status("No read entries in view")
                return
            self._apply_server_page(result["page"])
            self.app.set_status(
                f"Marked {result['count']} entries unread in {self.source.title}"
            )

        def on_error(error: BaseException) -> None:
            if generation != self._generation:
                return
            message = _error_text(error)
            if isinstance(error, NetworkError):
                if cached_ids:
                    cache.set_entries_status(cached_ids, "unread", queue=True)
                    self._mark_local_unread(cached_ids)
                self.offline = True
                self._from_cache = True
                self.app.set_status(
                    f"Offline — queued {len(cached_ids)} mark-unread change(s)",
                    error=True,
                )
                return
            self.app.set_status(
                f"Mark unread failed: {message}", error=True
            )

        self.app.start_background(
            self._next_job_name("entrylist_mark_unread"),
            f"Marking {self.source.title} unread…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def toggle_star_cursor(self) -> None:
        entry = self._entry_at_cursor()
        if entry is None:
            return
        self._set_starred(entry, not bool(entry.get("starred")))

    def move_unread(self, direction: int) -> None:
        if not self.entries:
            self.app.set_status("No entries", error=True)
            return
        count = len(self.entries)
        start = max(0, min(self.list.cursor, count - 1))
        for step in range(1, count):
            index = start + direction * step
            if index < 0 or index >= count:
                break
            if str(self.entries[index].get("status") or "unread") != "read":
                self.list.set_items(self.list.items, cursor=index)
                return
        if direction > 0 and self.has_more:
            def on_more(cursor: int | None) -> None:
                if cursor is None:
                    self.app.set_status("No unread entries")

            if self.request_more_unread(1, on_more):
                if self._loading_more:
                    self.app.set_status("Loading more entries…")
                return
        for step in range(1, count + 1):
            index = (start + direction * step) % count
            if str(self.entries[index].get("status") or "unread") != "read":
                self.list.set_items(self.list.items, cursor=index)
                return
        self.app.set_status("No unread entries")

    def next_feed(self, direction: int) -> None:
        cache = self.app.cache
        try:
            counts = cache.unread_counts().feeds
            feeds = ordered_feeds(
                cache.feeds(),
                counts,
                self.app.feed_sort_order,
                self.app.feed_sort_direction,
            )
        except Exception as exc:
            self.app.set_status(
                f"Cannot switch feed: {_error_text(exc)}", error=True
            )
            return
        if not feeds:
            self.app.set_status("No feeds available", error=True)
            return
        current_id: int | None = None
        if self.source.kind == "feed" and self.source.feed is not None:
            try:
                current_id = int(self.source.feed.get("id"))
            except (TypeError, ValueError):
                current_id = None
        if current_id is None:
            entry = self._entry_at_cursor()
            if entry is not None and entry.get("feed_id") is not None:
                try:
                    current_id = int(entry["feed_id"])
                except (TypeError, ValueError):
                    current_id = None
        ids = [int(feed.get("id") or 0) for feed in feeds]
        if current_id in ids:
            start = ids.index(current_id)
        else:
            start = 0 if direction > 0 else len(feeds) - 1
        for step in range(1, len(feeds) + 1):
            index = (start + direction * step) % len(feeds)
            feed = feeds[index]
            feed_id = int(feed.get("id") or 0)
            if feed_id == current_id:
                continue
            if int(counts.get(feed_id, 0)) <= 0:
                continue
            category = feed.get("category")
            new_source = EntrySource.feed_source(
                feed,
                category if isinstance(category, dict) else None,
            )
            screen = EntryListScreen(self.app, new_source)
            screen.view = "unread"
            app = self.app
            if app.current is not self and self in app.screens:
                # Called from a child screen such as the article pager:
                # replace the child and this entry list together so back
                # returns to the feed list rather than the old feed view.
                while app.screens and app.screens[-1] is not self:
                    popped = app.screens.pop()
                    popped.on_leave()
            app.replace_screen(screen)
            app.set_status(
                f"{feed.get('title') or feed_id} — "
                f"{int(counts.get(feed_id, 0))} unread"
            )
            return
        self.app.set_status("No other feed with unread entries")

    def toggle_unread_view(self) -> None:
        self.view = "all" if self.view == "unread" else "unread"
        self.search = ""
        self._reset_and_reload()

    def toggle_starred_view(self) -> None:
        self.view = "all" if self.view == "starred" else "starred"
        self.search = ""
        self._reset_and_reload()

    def cycle_order(self) -> None:
        try:
            index = ORDERS.index(self.order)
        except ValueError:
            index = -1
        self.order = ORDERS[(index + 1) % len(ORDERS)]
        self.direction = ENTRY_SORT_DEFAULT_DIRECTION[self.order]
        self.app.sort_order = self.order
        self.app.sort_direction = self.direction
        self._reset_and_reload()
        self.app.set_status(f"Sort: {self.order} {self.direction}")

    def reverse_direction(self) -> None:
        self.direction = "asc" if self.direction == "desc" else "desc"
        self.app.sort_direction = self.direction
        self._reset_and_reload()
        self.app.set_status(f"Sort: {self.order} {self.direction}")

    def _set_search(self, query: str) -> bool:
        text = str(query).strip()
        if not text:
            self.app.set_status("Search cancelled")
            return False
        if self.view in ("unread", "all", "starred"):
            self._search_base_view = self.view
        self.search = text
        self.view = "search"
        if text not in self._search_history:
            self._search_history.append(text)
        self._reset_and_reload()
        self.app.set_status(f"Search: {text}")
        return True

    def prompt_search(self) -> None:
        def submit(text: str) -> None:
            self._set_search(text)

        self.app.open_prompt(
            "/",
            history=self._search_history,
            on_submit=submit,
        )

    def _cached_unread_ids(self) -> list[int]:
        cache = self.app.cache
        filters: dict[str, Any] = {
            "status": "unread",
            "order": "published_at",
            "direction": self.direction,
            "feed_id": self._source_filters().get("feed_id"),
            "category_id": self._source_filters().get("category_id"),
            "starred": self._starred_filter(),
            "search": self.search or None,
        }
        try:
            rows = cache.entries(**filters)
        except Exception:
            return []
        return [int(entry["id"]) for entry in rows]

    def _fetch_unread_ids(self) -> list[int]:
        ids: list[int] = []
        offset = 0
        while True:
            page = self._server_fetch(
                offset=offset, limit=1000, status_override="unread"
            )
            batch = page.get("entries") or []
            if not batch:
                break
            ids.extend(int(entry["id"]) for entry in batch)
            offset += len(batch)
            total = int(page.get("total") or 0)
            if offset >= total or len(batch) < 1000:
                break
        return ids

    def request_catchup_view(self) -> None:
        label = self._view_label()
        self.app.request_confirm(
            f"Catch up all unread entries in {self.source.title} ({label})?",
            self._catchup_view,
        )

    def _mark_local_read(self, ids: Sequence[int]) -> None:
        wanted = {int(entry_id) for entry_id in ids}
        for entry in self.entries:
            try:
                if int(entry.get("id")) in wanted:
                    entry["status"] = "read"
            except (TypeError, ValueError):
                continue
        self._rebuild_items(self._last_width if self._last_width > 0 else 80)

    def _catchup_view(self) -> None:
        cache = self.app.cache
        cached_ids = self._cached_unread_ids()
        if self.offline:
            if not cached_ids:
                self.app.set_status("No unread entries in view")
                return
            cache.set_entries_status(cached_ids, "read", queue=True)
            self._mark_local_read(cached_ids)
            self.offline = True
            self._from_cache = True
            self.app.set_status(
                f"Offline — queued {len(cached_ids)} catch-up change(s)"
            )
            return

        client = self.app.client
        generation = self._generation

        def work() -> dict[str, Any] | None:
            ids = self._fetch_unread_ids()
            if not ids:
                return None
            for start in range(0, len(ids), 1000):
                client.set_entries_status(ids[start : start + 1000], "read")
            cache.set_entries_status(ids, "read", queue=False)
            page = self._server_fetch(offset=0, limit=self.page_size)
            cache.store_entry_page(page)
            return {"count": len(ids), "page": page}

        def on_success(result: dict[str, Any] | None) -> None:
            if generation != self._generation:
                return
            if result is None:
                self.app.set_status("No unread entries in view")
                return
            self._apply_server_page(result["page"])
            self.app.set_status(
                f"Caught up {result['count']} entries in {self.source.title}"
            )

        def on_error(error: BaseException) -> None:
            if generation != self._generation:
                return
            message = _error_text(error)
            if isinstance(error, NetworkError):
                if cached_ids:
                    cache.set_entries_status(cached_ids, "read", queue=True)
                    self._mark_local_read(cached_ids)
                self.offline = True
                self._from_cache = True
                self.app.set_status(
                    f"Offline — queued {len(cached_ids)} catch-up change(s)",
                    error=True,
                )
                return
            self.app.set_status(
                f"Catch up failed: {message}", error=True
            )

        self.app.start_background(
            self._next_job_name("entrylist_catchup"),
            f"Catching up {self.source.title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def fetch_content_cursor(self) -> None:
        entry = self._entry_at_cursor()
        if entry is None:
            self.app.set_status("No entry selected", error=True)
            return
        entry_id = int(entry.get("id"))
        title = str(entry.get("title") or entry_id)
        client = self.app.client
        cache = self.app.cache

        def work() -> Any:
            return client.fetch_content(entry_id)

        def on_success(result: Any) -> None:
            content = ""
            reading_time: int | None = None
            if isinstance(result, dict):
                content = str(result.get("content") or "")
                if result.get("reading_time") is not None:
                    try:
                        reading_time = int(result["reading_time"])
                    except (TypeError, ValueError):
                        reading_time = None
            if not content.strip():
                self.app.set_status(
                    f"No content returned for {title}", error=True
                )
                return
            index = self._entry_index(entry_id)
            if index is not None:
                self.entries[index]["content"] = content
                if reading_time is not None:
                    self.entries[index]["reading_time"] = reading_time
            cache.update_entry_content(
                entry_id, content, reading_time=reading_time
            )
            self.app.set_status(
                f"Fetched full content for {title} ({len(content)} chars)"
            )

        def on_error(error: BaseException) -> None:
            if isinstance(error, NetworkError):
                self.offline = True
                self._from_cache = True
                self.app.set_status(
                    f"Fetch content failed: {_error_text(error)}", error=True
                )
                return
            # The server-side scraper reports failures (for example a 403
            # from the origin) as HTTP errors; treat those as no content.
            self.app.set_status(
                f"No content returned for {title}: {_error_text(error)}",
                error=True,
            )

        self.app.start_background(
            self._next_job_name("entrylist_fetch_content"),
            f"Fetching full content for {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def open_cursor_article(self) -> None:
        entry = self._entry_at_cursor()
        if entry is None:
            self.app.set_status("No entry selected", error=True)
            return
        if hasattr(self.app, "open_article"):
            self.app.open_article(self)
        else:
            from .article import ArticleScreen

            self.app.push_screen(ArticleScreen(self.app, self))

    def open_cursor_browser(self) -> None:
        entry = self._entry_at_cursor()
        if entry is None:
            self.app.set_status("No entry selected", error=True)
            return
        url = str(entry.get("url") or "").strip()
        if not url:
            self.app.set_status("Entry has no URL", error=True)
            return
        command = build_browser_command(self.app.browser_command, url)
        try:
            spawn_browser(command)
        except OSError as exc:
            self.app.set_status(
                f"Cannot open browser: {_error_text(exc)}", error=True
            )
            return
        self.app.set_status(f"Opening {url} in browser")

    def save_entry(self, entry: dict[str, Any] | None) -> None:
        if entry is None:
            self.app.set_status("No entry selected", error=True)
            return
        entry_id = int(entry.get("id"))
        title = str(entry.get("title") or entry_id)
        client = self.app.client

        def work() -> None:
            client.save_entry(entry_id)

        def on_success(_value: Any) -> None:
            self.app.set_status(f"Saved entry: {title}")

        def on_error(error: BaseException) -> None:
            if isinstance(error, NetworkError):
                self.offline = True
                self._from_cache = True
            self.app.set_status(
                f"Save failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            self._next_job_name("entrylist_save"),
            f"Saving {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def save_cursor(self) -> None:
        self.save_entry(self._entry_at_cursor())

    def _resolve_feed(self, spec: str) -> dict[str, Any] | None:
        text = spec.strip()
        if not text:
            return None
        try:
            feeds = [dict(feed) for feed in self.app.cache.feeds()]
        except Exception:
            feeds = []
        if text.isdigit():
            wanted = int(text)
            for feed in feeds:
                try:
                    if int(feed.get("id")) == wanted:
                        return feed
                except (TypeError, ValueError):
                    continue
        lowered = text.casefold()
        for feed in feeds:
            if str(feed.get("title") or "").casefold() == lowered:
                return feed
        for feed in feeds:
            if lowered in str(feed.get("title") or "").casefold():
                return feed
        return None

    def _resolve_category(self, spec: str) -> dict[str, Any] | None:
        text = spec.strip()
        if not text:
            return None
        try:
            categories = [dict(category) for category in self.app.cache.categories()]
        except Exception:
            categories = []
        if text.isdigit():
            wanted = int(text)
            for category in categories:
                try:
                    if int(category.get("id")) == wanted:
                        return category
                except (TypeError, ValueError):
                    continue
        lowered = text.casefold()
        for category in categories:
            if str(category.get("title") or "").casefold() == lowered:
                return category
        for category in categories:
            if lowered in str(category.get("title") or "").casefold():
                return category
        return None

    def _refresh_target(self) -> tuple[str, int | None, str]:
        if self.source.kind == "search":
            return ("reload", None, self.source.title)
        if self.source.kind == "feed" and self.source.feed is not None:
            return ("feed", int(self.source.feed.get("id")), self.source.title)
        if self.source.kind == "category" and self.source.category is not None:
            return (
                "category",
                int(self.source.category.get("id")),
                self.source.title,
            )
        return ("all", None, self.source.title or "all feeds")

    def refresh_view(
        self,
        target: tuple[str, int | None, str] | None = None,
    ) -> None:
        client = self.app.client
        cache = self.app.cache
        generation = self._generation
        kind, target_id, label = target or self._refresh_target()

        def work() -> dict[str, Any]:
            if kind == "feed" and target_id is not None:
                client.refresh_feed(int(target_id))
            elif kind == "category" and target_id is not None:
                client.refresh_category(int(target_id))
            elif kind == "all":
                client.refresh_all_feeds()
            page = self._server_fetch(offset=0, limit=self.page_size)
            cache.store_entry_page(page)
            return page

        def on_success(page: dict[str, Any]) -> None:
            if generation != self._generation:
                return
            self._apply_server_page(page)
            if kind == "reload":
                self.app.set_status(
                    f"Reloaded {label} — {len(self.entries)} entries"
                )
            else:
                self.app.set_status(
                    f"Refreshed {label} — {len(self.entries)} entries"
                )
            if cache.pending_count():
                self.app.flush_pending_writes()

        def on_error(error: BaseException) -> None:
            if generation != self._generation:
                return
            verb = "Reload" if kind == "reload" else "Refresh"
            self.app.set_status(
                f"{verb} failed: {_error_text(error)}", error=True
            )

        label_verb = "Reloading" if kind == "reload" else "Refreshing"
        self.app.start_background(
            self._next_job_name("entrylist_refresh"),
            f"{label_verb} {label}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def request_catchup_target(
        self, kind: str, target_id: int | None, title: str
    ) -> None:
        self.app.request_confirm(
            f"Catch up {kind} {title!r}?",
            lambda: self._catchup_target(kind, target_id, title),
        )

    def _catchup_target(
        self, kind: str, target_id: int | None, title: str
    ) -> None:
        client = self.app.client
        cache = self.app.cache
        generation = self._generation

        def work() -> dict[str, Any]:
            if kind == "feed" and target_id is not None:
                cached = cache.entries(feed_id=int(target_id), status="unread")
                client.mark_feed_read(int(target_id))
            elif kind == "category" and target_id is not None:
                cached = cache.entries(
                    category_id=int(target_id), status="unread"
                )
                client.mark_category_read(int(target_id))
            else:
                cached = cache.entries(status="unread")
                me = client.me()
                client.mark_user_as_read(int(me["id"]))
            cache.set_entries_status(
                [int(entry["id"]) for entry in cached], "read", queue=False
            )
            page = self._server_fetch(offset=0, limit=self.page_size)
            cache.store_entry_page(page)
            return page

        def on_success(page: dict[str, Any]) -> None:
            if generation != self._generation:
                return
            self._apply_server_page(page)
            self.app.set_status(f"Caught up {title}")

        def on_error(error: BaseException) -> None:
            if generation != self._generation:
                return
            self.app.set_status(
                f"Catch up {title} failed: {_error_text(error)}", error=True
            )

        self.app.start_background(
            self._next_job_name(f"entrylist_catchup_{kind}"),
            f"Catching up {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def _command_sort(self, args: str) -> None:
        try:
            order, direction = parse_sort_args("entry", args)
        except ValueError as exc:
            self.app.set_status(f"sort: {exc}", error=True)
            return
        self.order = order
        self.direction = direction
        self.app.sort_order = order
        self.app.sort_direction = direction
        self._reset_and_reload()
        self.app.set_status(f"Sort: {self.order} {self.direction}")

    # -- actions / commands --------------------------------------------
    def handle_action(self, action: str, key: Key) -> bool:
        if action == "up":
            self.list.move(-1)
        elif action == "down":
            if self.entries and self.list.cursor >= len(self.entries) - 1 and self.has_more:
                self._request_more("down")
            else:
                self.list.move(1)
        elif action == "page_up":
            self.list.page(-1)
        elif action == "page_down":
            if self.entries and self.list.cursor >= len(self.entries) - 1 and self.has_more:
                self._request_more("down")
            else:
                self.list.page(1)
        elif action == "top":
            self.list.home()
        elif action == "bottom":
            self.list.end()
        elif action == "open":
            self.open_cursor_article()
        elif action == "toggle_read":
            self.toggle_read_cursor()
        elif action == "mark_read_down":
            self.mark_read_down()
        elif action == "mark_above_read":
            self.mark_above_read()
        elif action == "mark_unread_view":
            self.request_mark_unread_view()
        elif action == "toggle_star":
            self.toggle_star_cursor()
        elif action == "next_unread":
            self.move_unread(1)
        elif action == "prev_unread":
            self.move_unread(-1)
        elif action == "next_feed":
            self.next_feed(1)
        elif action == "prev_feed":
            self.next_feed(-1)
        elif action == "view_unread_all":
            self.toggle_unread_view()
        elif action == "view_all_starred":
            self.toggle_starred_view()
        elif action == "cycle_order":
            self.cycle_order()
        elif action == "reverse_sort":
            self.reverse_direction()
        elif action == "search":
            self.prompt_search()
        elif action == "refresh":
            self.refresh_view()
        elif action == "reload":
            self.reload_view()
        elif action == "catchup":
            self.request_catchup_view()
        elif action == "fetch_content":
            self.fetch_content_cursor()
        elif action == "browser":
            self.open_cursor_browser()
        elif action == "save":
            self.save_cursor()
        else:
            return False
        return True

    def command_names(self) -> tuple[str, ...]:
        return ("search", "refresh", "catchup", "sort", "save-entry")

    def command(self, name: str, args: str) -> bool:
        if name == "refresh":
            arg = args.strip()
            if not arg:
                self.refresh_view()
                return True
            lowered = arg.casefold()
            if lowered == "all":
                self.refresh_view(("all", None, "all feeds"))
                return True
            if lowered == "feed":
                if self.source.kind != "feed" or self.source.feed is None:
                    self.app.set_status(
                        "refresh: current view is not a feed", error=True
                    )
                    return True
                self.refresh_view()
                return True
            if lowered == "category":
                if (
                    self.source.kind != "category"
                    or self.source.category is None
                ):
                    self.app.set_status(
                        "refresh: current view is not a category", error=True
                    )
                    return True
                self.refresh_view()
                return True
            feed = self._resolve_feed(arg)
            if feed is not None:
                try:
                    feed_id = int(feed.get("id"))
                except (TypeError, ValueError):
                    feed_id = None
                if feed_id is not None:
                    title = str(feed.get("title") or feed_id)
                    self.refresh_view(("feed", feed_id, title))
                    return True
            category = self._resolve_category(arg)
            if category is not None:
                try:
                    category_id = int(category.get("id"))
                except (TypeError, ValueError):
                    category_id = None
                if category_id is not None:
                    title = str(category.get("title") or category_id)
                    self.refresh_view(("category", category_id, title))
                    return True
            self.app.set_status(
                f"refresh: feed or category not found: {args}", error=True
            )
            return True
        if name == "catchup":
            arg = args.strip()
            if not arg:
                self.request_catchup_view()
                return True
            lowered = arg.casefold()
            if lowered == "all":
                self.request_catchup_target("all", None, "all feeds")
                return True
            if lowered == "feed":
                if self.source.kind != "feed" or self.source.feed is None:
                    self.app.set_status(
                        "catchup: current view is not a feed", error=True
                    )
                    return True
                try:
                    feed_id = int(self.source.feed.get("id"))
                except (TypeError, ValueError):
                    feed_id = None
                if feed_id is None:
                    self.app.set_status(
                        "catchup: feed has no id", error=True
                    )
                    return True
                self.request_catchup_target(
                    "feed", feed_id, self.source.title
                )
                return True
            if lowered == "category":
                if (
                    self.source.kind != "category"
                    or self.source.category is None
                ):
                    self.app.set_status(
                        "catchup: current view is not a category", error=True
                    )
                    return True
                try:
                    category_id = int(self.source.category.get("id"))
                except (TypeError, ValueError):
                    category_id = None
                if category_id is None:
                    self.app.set_status(
                        "catchup: category has no id", error=True
                    )
                    return True
                self.request_catchup_target(
                    "category", category_id, self.source.title
                )
                return True
            feed = self._resolve_feed(arg)
            if feed is not None:
                try:
                    feed_id = int(feed.get("id"))
                except (TypeError, ValueError):
                    feed_id = None
                if feed_id is not None:
                    title = str(feed.get("title") or feed_id)
                    self.request_catchup_target("feed", feed_id, title)
                    return True
            category = self._resolve_category(arg)
            if category is not None:
                try:
                    category_id = int(category.get("id"))
                except (TypeError, ValueError):
                    category_id = None
                if category_id is not None:
                    title = str(category.get("title") or category_id)
                    self.request_catchup_target(
                        "category", category_id, title
                    )
                    return True
            self.app.set_status(f"catchup: not found: {arg}", error=True)
            return True
        if name == "search":
            if args.strip():
                self._set_search(args)
            else:
                self.prompt_search()
            return True
        if name == "sort":
            self._command_sort(args)
            return True
        if name == "save-entry":
            self.save_cursor()
            return True
        return False

    # -- rendering ------------------------------------------------------
    def header_text(self) -> str:
        pos = self.list.cursor + 1 if self.entries else 0
        total = self.total if self.total >= len(self.entries) else len(self.entries)
        cached = " — (cached)" if self.offline and self._from_cache else ""
        return (
            f"{self.source.title} — {self._view_label()} — {pos}/{total} — "
            f"{self.order} {self.direction}{cached}"
        )

    def status_text(self) -> str:
        if not self.entries:
            return "No entries — R refresh, q back"
        return "q back — ? help, Q quit"

    def _rebuild_items(self, width: int) -> None:
        width = max(1, int(width))
        self._last_width = width
        cursor = self.list.cursor
        items = [
            format_entry_row(
                entry,
                width,
                session_marked=(
                    int(entry.get("id", -1)) in self._session_read
                    if entry.get("id") is not None
                    else False
                ),
            )
            for entry in self.entries
        ]
        self.list.set_items(items, cursor=cursor)

    def render(self, frame: Any) -> None:
        frame.draw_header(self.header_text())
        width = int(getattr(frame, "cols", 80) or 80)
        if width != self._last_width:
            self._rebuild_items(width)
        frame.render_list(self.list)
