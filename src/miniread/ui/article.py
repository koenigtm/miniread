"""Article view (pager) screen for miniread (M7).

The pager renders the cached HTML of the parent entry list's cursor entry
as wrapped plain text, with a title/feed/date header.  It keeps no content
of its own: opening, advancing, re-fetching and resizing all render from
the cache (or from the parent entry's HTML that the cache holds), and the
read/starred flag actions go through the parent entry list's toggle
functions so the list, cache and pending-write queue stay in sync.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from ..app import Binding, Screen
from ..http import NetworkError
from ..render import RenderedArticle, render_html
from ..tui.draw import (
    ListRow,
    ScrollableList,
    char_width,
    clip_text,
    display_width,
)
from ..tui.input import Key
from .entrylist import EntryListScreen, build_browser_command, spawn_browser

__all__ = [
    "ArticleScreen",
    "article_header",
    "effective_text_width",
    "find_link_marker",
    "format_article_date",
    "layout_dimensions",
    "wrap_line",
    "wrap_text",
]

_DEFAULT_TERMINAL_COLS = 80
_LEFT_MARGIN = 2
_TOTAL_MARGINS = 4
_DEFAULT_VIEWPORT_HEIGHT = 22
_PAGE_NUMBER_KEYS = frozenset("123456789")


def _error_text(error: BaseException) -> str:
    text = " ".join(str(error).split())
    if not text:
        text = type(error).__name__
    return text


def _entry_feed_title(entry: dict[str, Any]) -> str:
    feed = entry.get("feed")
    if isinstance(feed, dict):
        title = str(feed.get("title") or "").strip()
        if title:
            return title
    feed_id = entry.get("feed_id")
    return str(feed_id) if feed_id is not None else ""


def format_article_date(entry: dict[str, Any]) -> str:
    """Format an entry's publication date for the pager header."""
    raw = str(
        entry.get("published_at") or entry.get("created_at") or ""
    ).strip()
    if not raw:
        return ""
    text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return raw[:16].replace("T", " ")
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc)
        return parsed.strftime("%Y-%m-%d %H:%M UTC")
    return parsed.strftime("%Y-%m-%d %H:%M")


def article_header(
    entry: dict[str, Any], *, max_width: int | None = None
) -> str:
    """Build the pager header repeating title, feed and date.

    When *max_width* is given a long title is shortened with an ellipsis so
    the feed name and date stay visible on narrow terminals.
    """
    title = str(entry.get("title") or "").strip() or "(untitled)"
    feed = _entry_feed_title(entry)
    date = format_article_date(entry)
    parts = [title]
    if feed:
        parts.append(feed)
    if date:
        parts.append(date)
    header = " — ".join(parts)
    if max_width is None or max_width <= 0 or display_width(header) <= max_width:
        return header
    suffix = (" — " + " — ".join(parts[1:])) if len(parts) > 1 else ""
    title_width = max_width - display_width(suffix)
    if title_width >= 2:
        return clip_text(title, title_width, ellipsis="…") + suffix
    return clip_text(header, max_width, ellipsis="…")


def effective_text_width(configured_width: int, terminal_cols: int) -> int:
    """Resolve the wrap width: configured > 0, else terminal width - margins."""
    configured = int(configured_width or 0)
    if configured > 0:
        return configured
    cols = max(1, int(terminal_cols or _DEFAULT_TERMINAL_COLS))
    return max(1, cols - _TOTAL_MARGINS)


def layout_dimensions(
    configured_width: int, terminal_cols: int
) -> tuple[int, int]:
    """Return ``(wrap_width, left_margin_x)`` for the pager body."""
    cols = max(1, int(terminal_cols or _DEFAULT_TERMINAL_COLS))
    configured = int(configured_width or 0)
    if configured > 0:
        width = max(1, configured)
        margin = min(_LEFT_MARGIN, max(0, cols - 1))
        return width, margin
    width = max(1, cols - _TOTAL_MARGINS)
    margin = _LEFT_MARGIN if cols >= _LEFT_MARGIN + 2 else 0
    return width, margin


def _split_line_cells(text: str, width: int) -> list[str]:
    """Hard-break a single over-long token by display cells."""
    pieces: list[str] = []
    current = ""
    used = 0
    for char in text:
        cell = char_width(char)
        if current and used + cell > width:
            pieces.append(current)
            current = ""
            used = 0
        current += char
        used += cell
    if current or not pieces:
        pieces.append(current)
    return pieces


def wrap_line(line: str, width: int) -> list[str]:
    """Wrap one logical line to *width* display cells, preserving words."""
    width = max(1, int(width))
    if line == "":
        return [""]
    if display_width(line) <= width:
        return [line]

    tokens = re.findall(r"\S+|\s+", line)
    out: list[str] = []
    current = ""
    current_width = 0

    def flush() -> None:
        nonlocal current, current_width
        out.append(current.rstrip())
        current = ""
        current_width = 0

    for token in tokens:
        token_width = display_width(token)
        if token.isspace():
            if current_width + token_width <= width:
                current += token
                current_width += token_width
            elif current.strip():
                flush()
            else:
                # Leading whitespace on an over-wide indented line.
                trimmed = ""
                used = 0
                for char in token:
                    cell = char_width(char)
                    if used + cell > width:
                        break
                    trimmed += char
                    used += cell
                current = trimmed
                current_width = used
            continue

        if current_width + token_width <= width:
            current += token
            current_width += token_width
            continue
        if current.strip():
            flush()
        if token_width <= width:
            current = token
            current_width = token_width
            continue
        pieces = _split_line_cells(token, width)
        for index, piece in enumerate(pieces):
            if index < len(pieces) - 1:
                out.append(piece)
            else:
                current = piece
                current_width = display_width(piece)
    if current or not out:
        out.append(current.rstrip())
    return out or [""]


def wrap_text(text: str, width: int) -> list[str]:
    """Wrap all lines of rendered article *text* to *width* cells."""
    source = str(text or "")
    if source == "":
        return [""]
    lines: list[str] = []
    for logical in source.split("\n"):
        lines.extend(wrap_line(logical, width))
    return lines or [""]


def find_link_marker(lines: list[str], number: int) -> int | None:
    """Return the first line index containing the in-text ``[n]`` marker."""
    marker = f"[{number}]"
    for index, line in enumerate(lines):
        if marker in line:
            return index
    return None


class ArticleScreen(Screen):
    name = "article"
    title = "Article"
    default_bindings = (
        Binding("up", ("k", "UP"), "Scroll up one line"),
        Binding("down", ("j", "DOWN"), "Scroll down one line"),
        Binding("page_down", ("SPACE", "f", "PGDN"), "Page down (next unread at end)"),
        Binding("page_up", ("PGUP", "C-b"), "Page up"),
        Binding("top", ("g", "HOME"), "Top of article"),
        Binding("bottom", ("G", "END"), "Bottom of article"),
        Binding("next_entry", ("n",), "Next entry in the list"),
        Binding("prev_entry", ("p",), "Previous entry in the list"),
        Binding("next_unread", ("]",), "Next unread entry"),
        Binding("prev_unread", ("[",), "Previous unread entry"),
        Binding("next_feed", ("N",), "Next feed with unread entries"),
        Binding("prev_feed", ("P",), "Previous feed with unread entries"),
        Binding("toggle_read", ("m",), "Toggle read/unread"),
        Binding("toggle_star", ("b", "*"), "Toggle starred"),
        Binding("search", ("/",), "Search within the entry list"),
        Binding("refresh", ("R",), "Refresh the current feed/category (or all feeds) and reload"),
        Binding("catchup", ("c",), "Catch up all entries in this view"),
        Binding("select_link", tuple("123456789"), "Select link n", label="1–9"),
        Binding("browser", ("v",), "Open current link or entry URL in browser"),
        Binding("save", ("w",), "Save the entry (server-side integration)"),
        Binding("refetch", ("r",), "Re-fetch full content from the original site"),
    )

    def __init__(self, app: Any, parent: EntryListScreen) -> None:
        super().__init__(app)
        self.parent = parent
        self.entry_id: int | None = None
        self.entry: dict[str, Any] | None = None
        self.rendered: RenderedArticle | None = None
        self.text = ""
        self.links: list[str] = []
        self.lines: list[str] = [""]
        self.scroll = 0
        self.selected_link: int | None = None
        self.renderer = "builtin"
        self.render_warning = ""
        self._cached_html = ""
        self._terminal_cols = _DEFAULT_TERMINAL_COLS
        self._viewport_height = _DEFAULT_VIEWPORT_HEIGHT
        self.wrap_width = effective_text_width(0, _DEFAULT_TERMINAL_COLS)
        self.draw_x = _LEFT_MARGIN
        self.list = ScrollableList([])
        self._layout_dirty = True
        self._rows_dirty = True
        self._job_seq = 0

    # -- lifecycle ------------------------------------------------------
    def on_enter(self) -> None:
        self.load_current(mark_read=True, reset_scroll=True)

    def on_resume(self) -> None:
        # Returning from the help overlay must not lose the reading position.
        pass

    def on_resize(self) -> None:
        frame = getattr(self.app, "frame", None)
        cols = getattr(frame, "cols", None)
        rows = getattr(frame, "rows", None)
        if cols is not None:
            try:
                self._terminal_cols = max(1, int(cols))
            except (TypeError, ValueError):
                pass
        if rows is not None:
            try:
                row_count = int(rows)
            except (TypeError, ValueError):
                row_count = 0
            if row_count:
                self._viewport_height = (
                    max(1, row_count - 2) if row_count >= 3 else 1
                )
        self.reload_from_cache(preserve_scroll=True, reset_scroll=False)

    # -- entry / content lookup ----------------------------------------
    def _find_parent_entry(self, entry_id: int | None) -> dict[str, Any] | None:
        if entry_id is None:
            return None
        entries = getattr(self.parent, "entries", None) or []
        for entry in entries:
            try:
                if int(entry.get("id")) == entry_id:
                    return entry
            except (TypeError, ValueError):
                continue
        try:
            cached = self.app.cache.entry(entry_id)
        except Exception:
            cached = None
        if isinstance(cached, dict):
            return cached
        return None

    def current_entry(self) -> dict[str, Any] | None:
        entry = self._find_parent_entry(self.entry_id)
        if entry is not None:
            self.entry = entry
            return entry
        return self.entry

    def _read_cached_html(self, entry: dict[str, Any]) -> str:
        cache = self.app.cache
        try:
            entry_id = int(entry.get("id"))
        except (TypeError, ValueError):
            return str(entry.get("content") or "")
        try:
            cached = cache.entry(entry_id)
        except Exception:
            cached = None
        if cached is None:
            try:
                cache.store_entry(dict(entry))
                cached = cache.entry(entry_id)
            except Exception:
                cached = None
        content = ""
        if isinstance(cached, dict):
            content = str(cached.get("content") or "")
        if not content:
            content = str(entry.get("content") or "")
        return content

    def _render_html(self, html_text: str) -> RenderedArticle:
        return render_html(
            html_text,
            html_renderer=getattr(
                self.app.config.rendering, "html_renderer", ""
            ),
        )

    # -- layout ---------------------------------------------------------
    @property
    def max_scroll(self) -> int:
        return max(0, len(self.lines) - max(1, self._viewport_height))

    @property
    def page_height(self) -> int:
        return max(1, self._viewport_height)

    @property
    def at_bottom(self) -> bool:
        return self.scroll >= self.max_scroll

    def _relayout(self) -> None:
        configured = int(
            getattr(self.app.config.rendering, "text_width", 0) or 0
        )
        width, margin = layout_dimensions(configured, self._terminal_cols)
        self.wrap_width = width
        self.draw_x = margin
        self.lines = wrap_text(self.text, width)
        self._layout_dirty = False
        self._rows_dirty = True
        self._clamp_scroll()

    def _clamp_scroll(self) -> None:
        self.scroll = max(0, min(int(self.scroll), self.max_scroll))
        if self.selected_link is not None and not (
            1 <= self.selected_link <= len(self.links)
        ):
            self.selected_link = None

    def _apply_rendered(
        self,
        entry: dict[str, Any],
        html_text: str,
        *,
        keep_state: bool,
        reset_scroll: bool,
    ) -> None:
        rendered = self._render_html(html_text)
        self._cached_html = html_text
        self.rendered = rendered
        self.text = rendered.text
        self.links = list(rendered.links)
        self.renderer = rendered.renderer
        self.render_warning = rendered.warning
        if reset_scroll:
            self.scroll = 0
            self.selected_link = None
        elif not keep_state:
            self.scroll = 0
            self.selected_link = None
        self._relayout()

    # -- loading / navigation ------------------------------------------
    def load_current(
        self,
        *,
        mark_read: bool = True,
        reset_scroll: bool = False,
        preserve_scroll: bool = False,
    ) -> None:
        entry = None
        if isinstance(self.parent, EntryListScreen):
            entry = self.parent._entry_at_cursor()
        if entry is None:
            self.entry = None
            self.entry_id = None
            self._cached_html = ""
            self.rendered = RenderedArticle(text="")
            self.text = ""
            self.links = []
            self.lines = [""]
            self.scroll = 0
            self.selected_link = None
            self._layout_dirty = True
            return
        try:
            entry_id = int(entry.get("id"))
        except (TypeError, ValueError):
            return
        same_entry = entry_id == self.entry_id
        self.entry_id = entry_id
        self.entry = entry
        html_text = self._read_cached_html(entry)
        self._apply_rendered(
            entry,
            html_text,
            keep_state=preserve_scroll and same_entry,
            reset_scroll=reset_scroll or not same_entry,
        )
        if mark_read and str(entry.get("status") or "unread") != "read":
            if hasattr(self.parent, "_set_read"):
                self.parent._set_read(entry, True)
        if self.render_warning:
            self.app.set_status(self.render_warning, error=True)

    def reload_from_cache(
        self,
        *,
        preserve_scroll: bool = True,
        reset_scroll: bool = False,
    ) -> None:
        entry = self.current_entry()
        if entry is None:
            return
        try:
            entry_id = int(entry.get("id"))
        except (TypeError, ValueError):
            return
        same_entry = entry_id == self.entry_id
        self.entry_id = entry_id
        self.entry = entry
        html_text = self._read_cached_html(entry)
        self._apply_rendered(
            entry,
            html_text,
            keep_state=preserve_scroll and same_entry,
            reset_scroll=reset_scroll or not same_entry,
        )

    def _parent_cursor_index(self) -> int | None:
        if isinstance(self.parent, EntryListScreen):
            if self.entry_id is not None:
                index = self.parent._entry_index(self.entry_id)
                if index is not None:
                    return index
            return int(self.parent.list.cursor)
        return None

    def move_entry(self, delta: int) -> bool:
        entries = getattr(self.parent, "entries", None) or []
        if not entries:
            self.app.set_status("No entries", error=True)
            return False
        current = self._parent_cursor_index()
        if current is None:
            current = int(self.parent.list.cursor)
        target = current + int(delta)
        if target < 0:
            self.app.set_status("No previous entry", error=True)
            return False
        if target >= len(entries):
            if delta > 0 and getattr(self.parent, "has_more", False):
                self.parent._request_more("down")
                self.app.set_status("Loading more entries…")
            else:
                self.app.set_status("No next entry", error=True)
            return False
        self.parent.list.set_items(self.parent.list.items, cursor=target)
        self.app.clear_status()
        self.load_current(mark_read=True, reset_scroll=True)
        return True

    def next_unread(self) -> bool:
        entries = getattr(self.parent, "entries", None) or []
        if not entries:
            self.app.set_status("No next unread entry")
            return False
        current = self._parent_cursor_index()
        if current is None:
            current = int(self.parent.list.cursor)
        for index in range(current + 1, len(entries)):
            try:
                status = str(entries[index].get("status") or "unread")
            except AttributeError:
                continue
            if status != "read":
                self.parent.list.set_items(self.parent.list.items, cursor=index)
                self.app.clear_status()
                self.load_current(mark_read=True, reset_scroll=True)
                return True
        if (
            isinstance(self.parent, EntryListScreen)
            and self.parent.has_more
        ):
            moved = False

            def on_more(cursor: int | None) -> None:
                nonlocal moved
                if cursor is None:
                    self.app.set_status("No next unread entry")
                    return
                self.parent.list.set_items(
                    self.parent.list.items, cursor=cursor
                )
                self.app.clear_status()
                self.load_current(mark_read=True, reset_scroll=True)
                moved = True

            if self.parent.request_more_unread(1, on_more):
                if self.parent._loading_more:
                    self.app.set_status("Loading more entries…")
                    return False
                return moved
        self.app.set_status("No next unread entry")
        return False

    def prev_unread(self) -> bool:
        entries = getattr(self.parent, "entries", None) or []
        if not entries:
            self.app.set_status("No previous unread entry")
            return False
        current = self._parent_cursor_index()
        if current is None:
            current = int(self.parent.list.cursor)
        for index in range(current - 1, -1, -1):
            try:
                status = str(entries[index].get("status") or "unread")
            except AttributeError:
                continue
            if status != "read":
                self.parent.list.set_items(self.parent.list.items, cursor=index)
                self.app.clear_status()
                self.load_current(mark_read=True, reset_scroll=True)
                return True
        if (
            isinstance(self.parent, EntryListScreen)
            and self.parent.has_more
        ):
            moved = False

            def on_more(cursor: int | None) -> None:
                nonlocal moved
                if cursor is None:
                    self.app.set_status("No previous unread entry")
                    return
                self.parent.list.set_items(
                    self.parent.list.items, cursor=cursor
                )
                self.app.clear_status()
                self.load_current(mark_read=True, reset_scroll=True)
                moved = True

            if self.parent.request_more_unread(-1, on_more):
                if self.parent._loading_more:
                    self.app.set_status("Loading more entries…")
                    return False
                return moved
        self.app.set_status("No previous unread entry")
        return False

    def prompt_search(self) -> None:
        parent = self.parent
        if not isinstance(parent, EntryListScreen):
            return

        def submit(text: str) -> None:
            if parent._set_search(text):
                if self.app.current is self:
                    self.app.pop_screen()

        self.app.open_prompt(
            "/",
            history=parent._search_history,
            on_submit=submit,
        )

    # -- actions --------------------------------------------------------
    def _scroll_by(self, delta: int) -> None:
        self.scroll = max(0, min(self.scroll + int(delta), self.max_scroll))

    def page_down(self) -> None:
        if self.at_bottom:
            if getattr(
                self.app.config.reading, "open_read_on_next_unread", False
            ):
                self.next_unread()
            else:
                self.app.set_status("At end of article")
            return
        self._scroll_by(self.page_height)

    def select_link(self, number: int) -> bool:
        if number < 1 or number > len(self.links):
            self.app.set_status(f"No link {number}", error=True)
            return False
        self.selected_link = number
        url = self.links[number - 1]
        marker_index = find_link_marker(self.lines, number)
        if marker_index is not None:
            self.scroll = max(0, min(marker_index, self.max_scroll))
        self.app.set_status(f"Link {number}: {url}")
        return True

    def _link_number_for_key(self, key: Key) -> int | None:
        name = str(key.name or "")
        if name in _PAGE_NUMBER_KEYS:
            return int(name)
        bindings = self.app._effective_for(self.name, self.default_bindings)
        for binding in bindings:
            if binding.action != "select_link":
                continue
            keys = tuple(binding.keys)
            if name in keys:
                return keys.index(name) + 1
            return None
        return None

    def open_browser(self) -> None:
        url = ""
        if self.selected_link is not None and (
            1 <= self.selected_link <= len(self.links)
        ):
            url = self.links[self.selected_link - 1]
        if not url:
            entry = self.current_entry() or {}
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

    def toggle_read(self) -> None:
        entry = self.current_entry()
        if entry is None:
            self.app.set_status("No entry selected", error=True)
            return
        is_read = str(entry.get("status") or "unread") == "read"
        if hasattr(self.parent, "_set_read"):
            self.parent._set_read(entry, not is_read)

    def toggle_star(self) -> None:
        entry = self.current_entry()
        if entry is None:
            self.app.set_status("No entry selected", error=True)
            return
        if hasattr(self.parent, "_set_starred"):
            self.parent._set_starred(entry, not bool(entry.get("starred")))

    def save_entry(self) -> None:
        entry = self.current_entry()
        self.parent.save_entry(entry)

    def refetch_content(self) -> bool:
        entry = self.current_entry()
        if entry is None:
            self.app.set_status("No entry selected", error=True)
            return False
        try:
            entry_id = int(entry.get("id"))
        except (TypeError, ValueError):
            self.app.set_status("No entry selected", error=True)
            return False
        title = str(entry.get("title") or entry_id)
        client = self.app.client
        cache = self.app.cache
        self._job_seq += 1
        job_name = f"article_fetch_{entry_id}_{self._job_seq}"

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
            current_screen = self.app.current
            if not content.strip():
                if current_screen is self:
                    self.app.set_status(
                        f"No content returned for {title}", error=True
                    )
                return
            if isinstance(self.parent, EntryListScreen):
                index = self.parent._entry_index(entry_id)
                if index is not None:
                    self.parent.entries[index]["content"] = content
                    if reading_time is not None:
                        self.parent.entries[index]["reading_time"] = reading_time
            try:
                cache.update_entry_content(
                    entry_id, content, reading_time=reading_time
                )
            except Exception:
                pass
            if isinstance(current_screen, ArticleScreen) and (
                current_screen.entry_id == entry_id
            ):
                current_screen.reload_from_cache(
                    preserve_scroll=False, reset_scroll=True
                )
                current_screen.app.set_status(
                    f"Fetched full content for {title} ({len(content)} chars)"
                )

        def on_error(error: BaseException) -> None:
            if isinstance(error, NetworkError):
                if hasattr(self.parent, "offline"):
                    self.parent.offline = True
                if hasattr(self.parent, "_from_cache"):
                    self.parent._from_cache = True
            current_screen = self.app.current
            if current_screen is not self and not (
                isinstance(current_screen, ArticleScreen)
                and current_screen.entry_id == entry_id
            ):
                return
            message = _error_text(error)
            if isinstance(error, NetworkError):
                self.app.set_status(
                    f"Fetch content failed: {message}", error=True
                )
            else:
                self.app.set_status(
                    f"No content returned for {title}: {message}", error=True
                )

        return self.app.start_background(
            job_name,
            f"Fetching full content for {title}…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    # -- screen dispatch ------------------------------------------------
    def handle_action(self, action: str, key: Key) -> bool:
        if action == "up":
            self._scroll_by(-1)
        elif action == "down":
            self._scroll_by(1)
        elif action == "page_up":
            self._scroll_by(-self.page_height)
        elif action == "page_down":
            self.page_down()
        elif action == "top":
            self.scroll = 0
        elif action == "bottom":
            self.scroll = self.max_scroll
        elif action == "next_entry":
            self.move_entry(1)
        elif action == "prev_entry":
            self.move_entry(-1)
        elif action == "next_unread":
            self.next_unread()
        elif action == "prev_unread":
            self.prev_unread()
        elif action == "next_feed":
            if isinstance(self.parent, EntryListScreen):
                self.parent.next_feed(1)
        elif action == "prev_feed":
            if isinstance(self.parent, EntryListScreen):
                self.parent.next_feed(-1)
        elif action == "search":
            self.prompt_search()
        elif action == "refresh":
            if isinstance(self.parent, EntryListScreen):
                self.parent.refresh_view()
        elif action == "catchup":
            if isinstance(self.parent, EntryListScreen):
                self.parent.request_catchup_view()
        elif action == "toggle_read":
            self.toggle_read()
        elif action == "toggle_star":
            self.toggle_star()
        elif action == "select_link":
            number = self._link_number_for_key(key)
            if number is None:
                self.app.set_status(
                    "Select a link with 1–9", error=True
                )
            else:
                self.select_link(number)
        elif action == "browser":
            self.open_browser()
        elif action == "save":
            self.save_entry()
        elif action == "refetch":
            self.refetch_content()
        elif action == "back":
            self.app.back()
        else:
            return False
        return True

    def command(self, name: str, args: str) -> bool:
        if not isinstance(self.parent, EntryListScreen):
            return False
        if name == "search":
            text = str(args).strip()
            if text:
                if self.parent._set_search(text) and self.app.current is self:
                    self.app.pop_screen()
            else:
                self.prompt_search()
            return True
        return self.parent.command(name, args)

    def command_names(self) -> tuple[str, ...]:
        if isinstance(self.parent, EntryListScreen):
            return self.parent.command_names()
        return ()

    # -- rendering ------------------------------------------------------
    def header_text(self) -> str:
        entry = self.current_entry()
        if entry is None:
            return "Article"
        return article_header(entry, max_width=max(1, self._terminal_cols))

    def status_text(self) -> str:
        if self.selected_link is not None and (
            1 <= self.selected_link <= len(self.links)
        ):
            return f"Link {self.selected_link}: {self.links[self.selected_link - 1]}"
        if self.current_entry() is None:
            return "No entry — q back"
        if self.render_warning:
            return self.render_warning
        return "j/k scroll — SPACE page — q back — ? help, Q quit"

    def render(self, frame: Any) -> None:
        cols = int(
            getattr(frame, "cols", _DEFAULT_TERMINAL_COLS)
            or _DEFAULT_TERMINAL_COLS
        )
        rows = int(getattr(frame, "rows", 24) or 24)
        viewport = max(1, rows - 2) if rows >= 3 else 1
        if cols != self._terminal_cols:
            self._terminal_cols = max(1, cols)
            self._relayout()
        if viewport != self._viewport_height:
            self._viewport_height = viewport
            self._relayout()
        frame.draw_header(self.header_text())
        self._clamp_scroll()
        if self._rows_dirty or len(self.list.items) != len(self.lines):
            self.list.items = [ListRow(line) for line in self.lines]
            self._rows_dirty = False
        self.list.cursor = self.scroll
        self.list.offset = self.scroll
        frame.render_list(self.list, x=self.draw_x, selected_attr=0)
