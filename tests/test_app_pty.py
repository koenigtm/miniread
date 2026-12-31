"""End-to-end pty tests for the M5/M6 application shell (local fake server).

These run the real curses application inside a pseudo-terminal against an
in-process Miniflux-compatible HTTP fixture server.  The live-server
checkpoint verification is documented in MILESTONES.md; the gated live
suite remains in test_integration.py.
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import struct
import subprocess
import sys
import termios
import threading
import time
import unicodedata
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from xml.sax.saxutils import quoteattr

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
FIXTURES = ROOT / "tests" / "fixtures"

_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_OSC_RE = re.compile(r"\x1b\].*?(?:\x07|\x1b\\)", re.DOTALL)
_ESC_RE = re.compile(r"\x1b[()][A-Z0-9]")


def strip_terminal(data: str) -> str:
    text = _OSC_RE.sub("", data)
    text = _CSI_RE.sub("", text)
    text = _ESC_RE.sub("", text)
    text = text.replace("\r", "\n")
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    return text


_ACS_REPLACEMENTS = {
    "q": "─",
    "x": "│",
    "l": "┌",
    "k": "┐",
    "m": "└",
    "j": "┘",
    "t": "├",
    "u": "┤",
    "v": "┴",
    "w": "┬",
    "n": "┼",
    "0": "█",
    "a": "▒",
    "f": "°",
    "g": "±",
    "~": "·",
}


def _cell_width(ch: str) -> int:
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


class _TerminalScreen:
    """Small VT/xterm screen model sufficient to replay curses output.

    Curses optimises redraws into cursor-addressed cell diffs, so stripping
    escape sequences from a raw byte stream does not preserve what is actually
    visible.  Replaying the stream into a character grid reconstructs the
    screen rows that the user sees.
    """

    def __init__(self, rows: int, cols: int) -> None:
        self.rows = rows
        self.cols = cols
        self.grid = [[" "] * cols for _ in range(rows)]
        self.row = 0
        self.col = 0
        self.scroll_top = 0
        self.scroll_bottom = rows - 1
        self.autowrap = True
        self.wrap_pending = False
        self._saved_cursor = (0, 0)
        self._main_grid: list[list[str]] | None = None
        self._main_cursor = (0, 0)
        self._g0_line_drawing = False
        self._g1_line_drawing = False
        self._shift_out = False

    def text(self) -> str:
        return "\n".join("".join(row).rstrip() for row in self.grid)

    def feed(self, data: str) -> None:
        i = 0
        n = len(data)
        while i < n:
            ch = data[i]
            if ch == "\x1b":
                if i + 1 >= n:
                    break
                nxt = data[i + 1]
                if nxt == "[":
                    j = i + 2
                    while j < n and not ("@" <= data[j] <= "~"):
                        j += 1
                    if j >= n:
                        break
                    self._handle_csi(data[i + 2 : j], data[j])
                    i = j + 1
                    continue
                if nxt == "]":
                    j = i + 2
                    while j < n:
                        if data[j] == "\x07":
                            j += 1
                            break
                        if (
                            data[j] == "\x1b"
                            and j + 1 < n
                            and data[j + 1] == "\\"
                        ):
                            j += 2
                            break
                        j += 1
                    i = j
                    continue
                if nxt in "()*+":
                    if i + 2 >= n:
                        break
                    designator = data[i + 2]
                    if nxt == "(":
                        self._g0_line_drawing = designator == "0"
                    elif nxt == ")":
                        self._g1_line_drawing = designator == "0"
                    i += 3
                    continue
                if nxt in "=>":
                    i += 2
                    continue
                if nxt == "M":
                    self._reverse_index()
                    i += 2
                    continue
                if nxt == "D":
                    self._index()
                    i += 2
                    continue
                if nxt == "E":
                    self.col = 0
                    self._index()
                    i += 2
                    continue
                if nxt == "7":
                    self._saved_cursor = (self.row, self.col)
                    i += 2
                    continue
                if nxt == "8":
                    self.row, self.col = self._saved_cursor
                    self.wrap_pending = False
                    i += 2
                    continue
                i += 2
                continue
            if ch == "\r":
                self.col = 0
                self.wrap_pending = False
                i += 1
                continue
            if ch == "\n":
                self._index()
                self.wrap_pending = False
                i += 1
                continue
            if ch == "\b":
                self.col = max(0, self.col - 1)
                self.wrap_pending = False
                i += 1
                continue
            if ch == "\t":
                self.col = min(self.cols - 1, (self.col // 8 + 1) * 8)
                self.wrap_pending = False
                i += 1
                continue
            if ch == "\x0e":
                self._shift_out = True
                i += 1
                continue
            if ch == "\x0f":
                self._shift_out = False
                i += 1
                continue
            if ord(ch) < 32:
                i += 1
                continue
            if self.wrap_pending and self.autowrap:
                self.col = 0
                self._index()
            self.wrap_pending = False
            width = _cell_width(ch)
            if width == 0:
                prev = self.col - 1 if self.col > 0 else self.cols - 1
                if self.grid[self.row][prev].strip():
                    self.grid[self.row][prev] += ch
                i += 1
                continue
            if width == 2 and self.col == self.cols - 1:
                if self.autowrap:
                    self.col = 0
                    self._index()
            if self._active_line_drawing():
                ch = _ACS_REPLACEMENTS.get(ch, ch)
            self.grid[self.row][self.col] = ch
            if width == 2 and self.col + 1 < self.cols:
                self.grid[self.row][self.col + 1] = " "
            if self.col + width >= self.cols:
                self.col = self.cols - 1
                self.wrap_pending = self.autowrap
            else:
                self.col += width
            i += 1

    def _active_line_drawing(self) -> bool:
        if self._shift_out:
            return self._g1_line_drawing
        return self._g0_line_drawing

    def _index(self) -> None:
        if self.row == self.scroll_bottom:
            self._scroll_up(1)
        elif self.row < self.rows - 1:
            self.row += 1

    def _reverse_index(self) -> None:
        if self.row == self.scroll_top:
            self._scroll_down(1)
        elif self.row > 0:
            self.row -= 1

    def _scroll_up(self, count: int) -> None:
        top, bottom = self.scroll_top, self.scroll_bottom
        count = max(1, min(count, bottom - top + 1))
        for _ in range(count):
            self.grid.pop(top)
            self.grid.insert(bottom, [" "] * self.cols)

    def _scroll_down(self, count: int) -> None:
        top, bottom = self.scroll_top, self.scroll_bottom
        count = max(1, min(count, bottom - top + 1))
        for _ in range(count):
            self.grid.pop(bottom)
            self.grid.insert(top, [" "] * self.cols)

    def _enter_alt_screen(self) -> None:
        if self._main_grid is None:
            self._main_grid = [row[:] for row in self.grid]
            self._main_cursor = (self.row, self.col)
        self.grid = [[" "] * self.cols for _ in range(self.rows)]
        self.row = self.col = 0
        self.scroll_top = 0
        self.scroll_bottom = self.rows - 1
        self.wrap_pending = False

    def _leave_alt_screen(self) -> None:
        if self._main_grid is not None:
            self.grid = self._main_grid
            self.row, self.col = self._main_cursor
            self._main_grid = None
        else:
            self.grid = [[" "] * self.cols for _ in range(self.rows)]
            self.row = self.col = 0
        self.scroll_top = 0
        self.scroll_bottom = self.rows - 1
        self.wrap_pending = False

    def _handle_csi(self, params: str, final: str) -> None:
        private = ""
        if params and params[0] in "?><!>":
            private = params[0]
            params = params[1:]
        nums: list[int] = []
        if params:
            for part in params.split(";"):
                part = part.strip()
                nums.append(int(part) if part.isdigit() else 0)

        def arg(index: int, default: int) -> int:
            if index < len(nums) and nums[index] != 0:
                return nums[index]
            return default

        if final in ("h", "l"):
            if private == "?":
                if final == "h":
                    for num in nums:
                        if num == 7:
                            self.autowrap = True
                        elif num in (47, 1047, 1049):
                            self._enter_alt_screen()
                else:
                    for num in nums:
                        if num == 7:
                            self.autowrap = False
                        elif num in (47, 1047, 1049):
                            self._leave_alt_screen()
            return
        if final == "m":
            return
        if final == "A":
            self.row = max(0, self.row - arg(0, 1))
            self.wrap_pending = False
            return
        if final == "B":
            self.row = min(self.rows - 1, self.row + arg(0, 1))
            self.wrap_pending = False
            return
        if final == "C":
            self.col = min(self.cols - 1, self.col + arg(0, 1))
            self.wrap_pending = False
            return
        if final == "D":
            self.col = max(0, self.col - arg(0, 1))
            self.wrap_pending = False
            return
        if final == "E":
            self.row = min(self.rows - 1, self.row + arg(0, 1))
            self.col = 0
            self.wrap_pending = False
            return
        if final == "F":
            self.row = max(0, self.row - arg(0, 1))
            self.col = 0
            self.wrap_pending = False
            return
        if final == "G":
            self.col = max(0, min(self.cols - 1, arg(0, 1) - 1))
            self.wrap_pending = False
            return
        if final == "d":
            self.row = max(0, min(self.rows - 1, arg(0, 1) - 1))
            self.wrap_pending = False
            return
        if final == "e":
            self.row = min(self.rows - 1, self.row + arg(0, 1))
            self.wrap_pending = False
            return
        if final in ("H", "f"):
            self.row = max(0, min(self.rows - 1, arg(0, 1) - 1))
            self.col = max(0, min(self.cols - 1, arg(1, 1) - 1))
            self.wrap_pending = False
            return
        if final == "J":
            mode = nums[0] if nums else 0
            if mode == 0:
                for c in range(self.col, self.cols):
                    self.grid[self.row][c] = " "
                for r in range(self.row + 1, self.rows):
                    self.grid[r] = [" "] * self.cols
            elif mode == 1:
                for c in range(0, self.col + 1):
                    self.grid[self.row][c] = " "
                for r in range(0, self.row):
                    self.grid[r] = [" "] * self.cols
            else:
                for r in range(self.rows):
                    self.grid[r] = [" "] * self.cols
            self.wrap_pending = False
            return
        if final == "K":
            mode = nums[0] if nums else 0
            if mode == 0:
                start, end = self.col, self.cols
            elif mode == 1:
                start, end = 0, self.col + 1
            else:
                start, end = 0, self.cols
            for c in range(start, end):
                self.grid[self.row][c] = " "
            self.wrap_pending = False
            return
        if final == "L":
            if self.scroll_top <= self.row <= self.scroll_bottom:
                count = max(1, min(arg(0, 1), self.scroll_bottom - self.row + 1))
                for _ in range(count):
                    self.grid.pop(self.scroll_bottom)
                    self.grid.insert(self.row, [" "] * self.cols)
            self.wrap_pending = False
            return
        if final == "M":
            if self.scroll_top <= self.row <= self.scroll_bottom:
                count = max(1, min(arg(0, 1), self.scroll_bottom - self.row + 1))
                for _ in range(count):
                    self.grid.pop(self.row)
                    self.grid.insert(self.scroll_bottom, [" "] * self.cols)
            self.wrap_pending = False
            return
        if final == "@":
            count = max(1, min(arg(0, 1), self.cols - self.col))
            line = self.grid[self.row]
            line[self.col : self.col] = [" "] * count
            del line[self.cols :]
            return
        if final == "P":
            count = max(1, min(arg(0, 1), self.cols - self.col))
            line = self.grid[self.row]
            del line[self.col : self.col + count]
            line.extend([" "] * count)
            return
        if final == "X":
            count = max(1, min(arg(0, 1), self.cols - self.col))
            for c in range(self.col, self.col + count):
                self.grid[self.row][c] = " "
            return
        if final == "S":
            self._scroll_up(arg(0, 1))
            return
        if final == "T":
            self._scroll_down(arg(0, 1))
            return
        if final == "r":
            top = arg(0, 1) - 1
            bottom = arg(1, self.rows) - 1
            if 0 <= top < bottom < self.rows:
                self.scroll_top = top
                self.scroll_bottom = bottom
                self.row = 0
                self.col = 0
                self.wrap_pending = False
            return
        if final == "s":
            self._saved_cursor = (self.row, self.col)
            return
        if final == "u":
            self.row, self.col = self._saved_cursor
            self.wrap_pending = False
            return


class FakeServer:
    """In-process Miniflux-compatible server for the pty tests."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.categories = json.loads((FIXTURES / "categories.json").read_text())
        self.feeds = json.loads((FIXTURES / "feeds.json").read_text())
        self.entries = json.loads((FIXTURES / "entries.json").read_text())
        self.unreads = {"11": 1}
        self.refresh_started = threading.Event()
        self.refresh_release = threading.Event()
        self.refresh_finished = threading.Event()
        self.block_refresh = False
        self.fetch_content_empty = False
        self.block_fetch_content = False
        self.fetch_content_started = threading.Event()
        self.fetch_content_release = threading.Event()
        self.saved: list[int] = []
        self.entry_updates: list[tuple[list[int], str]] = []
        self.discover_results: list[dict[str, Any]] = [
            {
                "title": "Example New Feed",
                "url": "https://example.com/new.xml",
                "type": "rss",
            }
        ]
        self.discovered_titles: dict[str, str] = {}
        self.next_feed_id = 100
        self.next_category_id = 10
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    def entry_by_id(self, entry_id: int) -> dict[str, Any] | None:
        for entry in self.entries["entries"]:
            if int(entry["id"]) == int(entry_id):
                return entry
        return None

    def feed_by_id(self, feed_id: int) -> dict[str, Any] | None:
        for feed in self.feeds:
            if int(feed["id"]) == int(feed_id):
                return feed
        return None

    def category_by_id(self, category_id: int) -> dict[str, Any] | None:
        for category in self.categories:
            if int(category["id"]) == int(category_id):
                return category
        return None

    def _remove_entries_for_feeds(self, feed_ids: set[int]) -> None:
        self.entries["entries"] = [
            entry
            for entry in self.entries["entries"]
            if int(entry.get("feed_id", 0)) not in feed_ids
        ]
        for feed_id in feed_ids:
            self.unreads.pop(str(feed_id), None)

    def opml_xml(self) -> str:
        lines = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<opml version="2.0">',
            "  <head>",
            "    <title>Miniflux</title>",
            "  </head>",
            "  <body>",
        ]
        for category in sorted(
            self.categories,
            key=lambda item: (str(item.get("title") or "").casefold(), int(item["id"])),
        ):
            lines.append(
                f"    <outline text={quoteattr(str(category.get('title') or ''))}>"
            )
            for feed in sorted(
                self.feeds,
                key=lambda item: (str(item.get("title") or "").casefold(), int(item["id"])),
            ):
                nested = feed.get("category") or {}
                if int(nested.get("id", 0)) != int(category["id"]):
                    continue
                title = str(feed.get("title") or "")
                xml_url = str(feed.get("feed_url") or "")
                html_url = str(feed.get("site_url") or "")
                lines.append(
                    "      <outline type=\"rss\""
                    f" text={quoteattr(title)}"
                    f" title={quoteattr(title)}"
                    f" xmlUrl={quoteattr(xml_url)}"
                    f" htmlUrl={quoteattr(html_url)}/>"
                )
            lines.append("    </outline>")
        lines.extend(["  </body>", "</opml>", ""])
        return "\n".join(lines)

    def _entries_page(
        self,
        query: dict[str, list[str]],
        *,
        feed_id: int | None = None,
        category_id: int | None = None,
    ) -> dict[str, Any]:
        entries = [entry for entry in self.entries["entries"]]

        def first(name: str) -> str | None:
            values = query.get(name)
            return values[0] if values else None

        if feed_id is None and first("feed_id") is not None:
            feed_id = int(first("feed_id") or 0)
        if category_id is None and first("category_id") is not None:
            category_id = int(first("category_id") or 0)
        if feed_id is not None:
            entries = [
                entry for entry in entries if int(entry.get("feed_id", 0)) == feed_id
            ]
        if category_id is not None:
            feed_ids = {
                int(feed["id"])
                for feed in self.feeds
                if int((feed.get("category") or {}).get("id", 0)) == category_id
                or int(feed.get("category_id") or 0) == category_id
            }
            entries = [
                entry
                for entry in entries
                if int(entry.get("feed_id", 0)) in feed_ids
            ]
        statuses: list[str] = []
        for raw in query.get("status", []):
            statuses.extend(part for part in raw.split(",") if part)
        if statuses:
            entries = [
                entry
                for entry in entries
                if str(entry.get("status") or "unread") in statuses
            ]
        starred = first("starred")
        if starred is not None and starred.strip().lower() in ("1", "true", "yes"):
            entries = [entry for entry in entries if bool(entry.get("starred"))]
        search = first("search")
        if search:
            needle = search.casefold()
            entries = [
                entry
                for entry in entries
                if needle in str(entry.get("title") or "").casefold()
                or needle in str(entry.get("url") or "").casefold()
            ]

        order = first("order") or "published_at"
        direction = (first("direction") or "asc").lower()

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
        offset = int(first("offset") or 0)
        limit = int(first("limit") or 0)
        page = entries[offset:]
        if limit > 0:
            page = page[:limit]
        return {"total": total, "entries": page}

    def start(self, *, port: int = 0) -> None:
        server_state = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def _send_json(self, payload: Any, status: int = 200) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_empty(self, status: int = 204) -> None:
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _record(self) -> tuple[str, str, urllib.parse.SplitResult]:
                parsed = urllib.parse.urlsplit(self.path)
                server_state.calls.append(
                    (
                        self.command,
                        parsed.path,
                        parsed.query,
                    )
                )
                return self.command, parsed.path, parsed

            def do_GET(self) -> None:  # noqa: N802
                method, path, parsed = self._record()
                if path == "/v1/categories":
                    self._send_json(server_state.categories)
                    return
                if path == "/v1/feeds":
                    self._send_json(server_state.feeds)
                    return
                if path == "/v1/feeds/counters":
                    self._send_json(
                        {
                            "reads": {},
                            "unreads": {
                                k: v for k, v in server_state.unreads.items() if v
                            },
                        }
                    )
                    return
                if path == "/v1/export":
                    payload = server_state.opml_xml().encode("utf-8")
                    self.send_response(200)
                    self.send_header(
                        "Content-Type", "text/xml; charset=utf-8"
                    )
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                feed_match = re.fullmatch(r"/v1/feeds/(\d+)/entries", path)
                category_match = re.fullmatch(
                    r"/v1/categories/(\d+)/entries", path
                )
                if feed_match or category_match or path == "/v1/entries":
                    query = urllib.parse.parse_qs(parsed.query)
                    feed_id = int(feed_match.group(1)) if feed_match else None
                    category_id = (
                        int(category_match.group(1)) if category_match else None
                    )
                    self._send_json(
                        server_state._entries_page(
                            query, feed_id=feed_id, category_id=category_id
                        )
                    )
                    return
                fetch_match = re.fullmatch(
                    r"/v1/entries/(\d+)/fetch-content", path
                )
                if fetch_match:
                    entry_id = int(fetch_match.group(1))
                    server_state.fetch_content_started.set()
                    if server_state.block_fetch_content:
                        server_state.fetch_content_release.wait(5.0)
                    if server_state.entry_by_id(entry_id) is None:
                        self._send_json(
                            {"error_message": "entry not found"}, status=404
                        )
                        return
                    if server_state.fetch_content_empty:
                        self._send_json({"content": "", "reading_time": 0})
                    else:
                        self._send_json(
                            {
                                "content": (
                                    "<p>Scraped full content for entry "
                                    f"{entry_id}</p>"
                                ),
                                "reading_time": 3,
                            }
                        )
                    return
                entry_match = re.fullmatch(r"/v1/entries/(\d+)", path)
                if entry_match:
                    entry = server_state.entry_by_id(int(entry_match.group(1)))
                    if entry is None:
                        self._send_json(
                            {"error_message": "entry not found"}, status=404
                        )
                    else:
                        self._send_json(entry)
                    return
                if path == "/v1/me":
                    self._send_json(json.loads((FIXTURES / "me.json").read_text()))
                    return
                self._send_json({"error_message": "not found"}, status=404)

            def do_PUT(self) -> None:  # noqa: N802
                method, path, parsed = self._record()
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                if path == "/v1/entries":
                    payload = json.loads(body.decode("utf-8") or "{}")
                    ids = [int(value) for value in payload.get("entry_ids", [])]
                    status = str(payload.get("status") or "")
                    for entry in server_state.entries["entries"]:
                        if int(entry["id"]) in ids:
                            entry["status"] = status
                    server_state.entry_updates.append((ids, status))
                    self._send_empty(204)
                    return
                bookmark_match = re.fullmatch(
                    r"/v1/entries/(\d+)/(?:bookmark|star)", path
                )
                if bookmark_match:
                    entry = server_state.entry_by_id(
                        int(bookmark_match.group(1))
                    )
                    if entry is None:
                        self._send_json(
                            {"error_message": "entry not found"}, status=404
                        )
                        return
                    entry["starred"] = not bool(entry.get("starred"))
                    self._send_empty(204)
                    return
                if path == "/v1/feeds/refresh":
                    server_state.refresh_started.set()
                    if server_state.block_refresh:
                        server_state.refresh_release.wait(5.0)
                    server_state.refresh_finished.set()
                    self._send_empty(204)
                    return
                if re.fullmatch(r"/v1/feeds/\d+/refresh", path):
                    self._send_empty(204)
                    return
                if re.fullmatch(r"/v1/categories/\d+/refresh", path):
                    self._send_empty(204)
                    return
                feed_update = re.fullmatch(r"/v1/feeds/(\d+)", path)
                if feed_update:
                    payload = json.loads(body.decode("utf-8") or "{}")
                    feed = server_state.feed_by_id(int(feed_update.group(1)))
                    if feed is None:
                        self._send_json(
                            {"error_message": "feed not found"}, status=404
                        )
                        return
                    if "title" in payload:
                        feed["title"] = str(payload["title"])
                    if "category_id" in payload:
                        category = server_state.category_by_id(
                            int(payload["category_id"])
                        )
                        if category is None:
                            self._send_json(
                                {"error_message": "category not found"},
                                status=400,
                            )
                            return
                        feed["category"] = dict(category)
                    self._send_json(feed, status=201)
                    return
                category_update = re.fullmatch(
                    r"/v1/categories/(\d+)", path
                )
                if category_update:
                    payload = json.loads(body.decode("utf-8") or "{}")
                    category = server_state.category_by_id(
                        int(category_update.group(1))
                    )
                    if category is None:
                        self._send_json(
                            {"error_message": "category not found"},
                            status=404,
                        )
                        return
                    if "title" in payload:
                        title = str(payload["title"])
                        category["title"] = title
                        for feed in server_state.feeds:
                            nested = feed.get("category")
                            if (
                                isinstance(nested, dict)
                                and int(nested.get("id", 0))
                                == int(category["id"])
                            ):
                                nested["title"] = title
                    if "hide_globally" in payload:
                        category["hide_globally"] = bool(
                            payload["hide_globally"]
                        )
                    self._send_json(category, status=201)
                    return
                if re.fullmatch(r"/v1/feeds/\d+/mark-all-as-read", path):
                    feed_id = int(path.split("/")[3])
                    server_state.unreads[str(feed_id)] = 0
                    self._send_empty(204)
                    return
                if re.fullmatch(r"/v1/categories/\d+/mark-all-as-read", path):
                    self._send_empty(204)
                    return
                if re.fullmatch(r"/v1/users/\d+/mark-all-as-read", path):
                    server_state.unreads = {k: 0 for k in server_state.unreads}
                    self._send_empty(204)
                    return
                self._send_json({"error_message": "not found"}, status=404)

            def do_POST(self) -> None:  # noqa: N802
                method, path, parsed = self._record()
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                if path == "/v1/discover":
                    payload = json.loads(body.decode("utf-8") or "{}")
                    url = str(payload.get("url") or "")
                    for subscription in server_state.discover_results:
                        if subscription.get("url") and subscription.get("title"):
                            server_state.discovered_titles[
                                str(subscription["url"])
                            ] = str(subscription["title"])
                    self._send_json(server_state.discover_results)
                    return
                if path == "/v1/feeds":
                    payload = json.loads(body.decode("utf-8") or "{}")
                    feed_url = str(payload.get("feed_url") or "")
                    category_id = payload.get("category_id")
                    if category_id in (None, 0):
                        category = (
                            server_state.categories[0]
                            if server_state.categories
                            else None
                        )
                    else:
                        category = server_state.category_by_id(
                            int(category_id)
                        )
                    if category is None or not feed_url:
                        self._send_json(
                            {"error_message": "invalid feed creation request"},
                            status=400,
                        )
                        return
                    feed_id = server_state.next_feed_id
                    server_state.next_feed_id += 1
                    title = server_state.discovered_titles.get(
                        feed_url, f"Feed {feed_id}"
                    )
                    server_state.feeds.append(
                        {
                            "id": feed_id,
                            "user_id": 7,
                            "feed_url": feed_url,
                            "site_url": feed_url,
                            "title": title,
                            "description": "",
                            "checked_at": "2026-12-18T12:10:00Z",
                            "next_check_at": "2026-12-18T13:10:00Z",
                            "parsing_error_message": "",
                            "parsing_error_count": 0,
                            "disabled": False,
                            "category": dict(category),
                        }
                    )
                    server_state.unreads[str(feed_id)] = 0
                    self._send_json({"feed_id": feed_id}, status=201)
                    return
                if path == "/v1/categories":
                    payload = json.loads(body.decode("utf-8") or "{}")
                    title = str(payload.get("title") or "").strip()
                    if not title or any(
                        str(category.get("title") or "").casefold()
                        == title.casefold()
                        for category in server_state.categories
                    ):
                        self._send_json(
                            {"error_message": "invalid category title"},
                            status=400,
                        )
                        return
                    category = {
                        "id": server_state.next_category_id,
                        "title": title,
                        "user_id": 7,
                        "hide_globally": bool(
                            payload.get("hide_globally", False)
                        ),
                    }
                    server_state.next_category_id += 1
                    server_state.categories.append(category)
                    self._send_json(category, status=201)
                    return
                save_match = re.fullmatch(r"/v1/entries/(\d+)/save", path)
                if save_match:
                    entry_id = int(save_match.group(1))
                    if server_state.entry_by_id(entry_id) is None:
                        self._send_json(
                            {"error_message": "entry not found"}, status=404
                        )
                        return
                    server_state.saved.append(entry_id)
                    self._send_empty(204)
                    return
                self._send_json({"error_message": "not found"}, status=404)

            def do_DELETE(self) -> None:  # noqa: N802
                method, path, parsed = self._record()
                feed_match = re.fullmatch(r"/v1/feeds/(\d+)", path)
                if feed_match:
                    feed_id = int(feed_match.group(1))
                    feed = server_state.feed_by_id(feed_id)
                    if feed is None:
                        self._send_json(
                            {"error_message": "feed not found"}, status=404
                        )
                        return
                    server_state.feeds.remove(feed)
                    server_state._remove_entries_for_feeds({feed_id})
                    self._send_empty(204)
                    return
                category_match = re.fullmatch(
                    r"/v1/categories/(\d+)", path
                )
                if category_match:
                    category_id = int(category_match.group(1))
                    category = server_state.category_by_id(category_id)
                    if category is None:
                        self._send_json(
                            {"error_message": "category not found"},
                            status=404,
                        )
                        return
                    feed_ids = {
                        int(feed["id"])
                        for feed in server_state.feeds
                        if int(
                            (feed.get("category") or {}).get("id", 0)
                        )
                        == category_id
                    }
                    server_state.feeds = [
                        feed
                        for feed in server_state.feeds
                        if int(feed["id"]) not in feed_ids
                    ]
                    server_state._remove_entries_for_feeds(feed_ids)
                    server_state.categories.remove(category)
                    self._send_empty(204)
                    return
                self._send_json({"error_message": "not found"}, status=404)

        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self.refresh_release.set()
        self.fetch_content_release.set()
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2.0)


class PtyProcess:
    def __init__(self, args: list[str], env: dict[str, str]) -> None:
        self.master, slave = pty.openpty()
        self.rows = 24
        self.cols = 100
        fcntl.ioctl(
            slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", self.rows, self.cols, 0, 0),
        )
        self.raw = bytearray()
        self._screen_cache: _TerminalScreen | None = None
        self._screen_cache_len = -1
        self.proc = subprocess.Popen(
            args,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            close_fds=True,
            start_new_session=True,
        )
        os.close(slave)

    @property
    def text(self) -> str:
        return strip_terminal(self.raw.decode("utf-8", errors="replace"))

    def screen_at(self, offset: int) -> str:
        screen = _TerminalScreen(self.rows, self.cols)
        screen.feed(bytes(self.raw[:offset]).decode("utf-8", errors="replace"))
        return screen.text()

    @property
    def screen_text(self) -> str:
        if (
            self._screen_cache is None
            or self._screen_cache_len != len(self.raw)
        ):
            screen = _TerminalScreen(self.rows, self.cols)
            screen.feed(bytes(self.raw).decode("utf-8", errors="replace"))
            self._screen_cache = screen
            self._screen_cache_len = len(self.raw)
        return self._screen_cache.text()

    def read_once(self, timeout: float = 0.05) -> bool:
        ready, _, _ = select.select([self.master], [], [], timeout)
        if not ready:
            return False
        try:
            chunk = os.read(self.master, 65536)
        except OSError:
            return False
        if not chunk:
            return False
        self.raw.extend(chunk)
        return True

    def wait_for(
        self,
        predicate: Callable[[str], bool],
        *,
        timeout: float = 5.0,
    ) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            text = self.text
            if predicate(text):
                return text
            if self.proc.poll() is not None:
                # Drain remaining bytes before giving up.
                while self.read_once(0.01):
                    pass
                text = self.text
                if predicate(text):
                    return text
                break
            self.read_once(0.05)
        raise AssertionError(
            "timed out waiting for terminal output; tail:\n"
            + self.text[-2000:]
        )

    def mark(self) -> int:
        """Return the current output offset for :meth:`wait_for_since`."""
        while self.read_once(0.0):
            pass
        return len(self.raw)

    def wait_for_since(
        self,
        offset: int,
        predicate: Callable[[str], bool],
        *,
        timeout: float = 5.0,
    ) -> str:
        """Wait for *predicate* over output emitted after *offset*."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                while self.read_once(0.01):
                    pass
            else:
                while self.read_once(0.05):
                    pass
            fresh = strip_terminal(
                self.raw[offset:].decode("utf-8", errors="replace")
            )
            if predicate(fresh):
                return fresh
            if self.proc.poll() is not None:
                break
        fresh = strip_terminal(
            self.raw[offset:].decode("utf-8", errors="replace")
        )
        raise AssertionError(
            "timed out waiting for fresh terminal output; tail:\n"
            + fresh[-2000:]
        )

    def wait_for_screen(
        self,
        predicate: Callable[[str], bool],
        *,
        timeout: float = 5.0,
    ) -> str:
        """Wait for *predicate* over the reconstructed visible screen."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                while self.read_once(0.01):
                    pass
            else:
                while self.read_once(0.05):
                    pass
            screen = self.screen_text
            if predicate(screen):
                return screen
            if self.proc.poll() is not None:
                break
        screen = self.screen_text
        raise AssertionError(
            "timed out waiting for terminal screen; screen:\n" + screen
        )

    def wait_for_screen_since(
        self,
        offset: int,
        predicate: Callable[[str], bool],
        *,
        timeout: float = 5.0,
    ) -> str:
        """Wait for a screen change after *offset* satisfying *predicate*."""
        baseline = self.screen_at(offset)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                while self.read_once(0.01):
                    pass
            else:
                while self.read_once(0.05):
                    pass
            screen = self.screen_text
            if screen != baseline and predicate(screen):
                return screen
            if self.proc.poll() is not None:
                break
        screen = self.screen_text
        raise AssertionError(
            "timed out waiting for changed terminal screen; screen:\n" + screen
        )

    def send(self, data: str) -> None:
        os.write(self.master, data.encode("utf-8"))

    def wait_exit(self, timeout: float = 5.0) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.read_once(0.05)
            code = self.proc.poll()
            if code is not None:
                while self.read_once(0.01):
                    pass
                return code
        self.proc.kill()
        raise AssertionError(
            "process did not exit; tail:\n" + self.text[-2000:]
        )

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=2.0)
        try:
            os.close(self.master)
        except OSError:
            pass


@pytest.fixture
def fake_server():
    server = FakeServer()
    server.start()
    try:
        yield server
    finally:
        server.stop()


def make_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key in ("MINIREAD_CONFIG", "BROWSER"):
        env.pop(key, None)
    env["HOME"] = str(tmp_path / "home")
    Path(env["HOME"]).mkdir(parents=True, exist_ok=True)
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg-config")
    env["XDG_CACHE_HOME"] = str(tmp_path / "xdg-cache")
    env["TERM"] = "xterm-256color"
    env["LANG"] = "C.UTF-8"
    env["LC_ALL"] = "C.UTF-8"
    path = str(SRC)
    if env.get("PYTHONPATH"):
        path = os.pathsep.join([path, env["PYTHONPATH"]])
    env["PYTHONPATH"] = path
    return env


def run_miniread(server: FakeServer, tmp_path: Path) -> PtyProcess:
    env = make_env(tmp_path)
    return PtyProcess(
        [
            sys.executable,
            "-m",
            "miniread",
            "-u",
            f"http://127.0.0.1:{server.port}",
            "-t",
            "test-token",
        ],
        env,
    )


def test_pty_checkpoint5_feed_list_help_entries_refresh_and_quit(
    fake_server: FakeServer, tmp_path: Path
) -> None:
    proc = run_miniread(fake_server, tmp_path)
    try:
        # Feed list from the server. Categories start collapsed with markers.
        proc.wait_for(
            lambda t: "miniread — 2 feeds, 1 unread" in t
            and "Connected — 2 feeds, 1 unread" in t
            and "All" in t
            and "Reading" in t
        )
        screen = proc.wait_for_screen(
            lambda s: "▸ All" in s and "▸ Reading" in s
        )
        assert "Example Feed" not in screen
        assert "Another Feed" not in screen
        assert "All" in screen and "1 unread" in screen
        assert {"/v1/categories", "/v1/feeds", "/v1/feeds/counters"} <= {
            path for _method, path, _query in fake_server.calls
        }

        # Cache database was created in the temporary XDG_CACHE_HOME only.
        cache_path = tmp_path / "xdg-cache" / "miniread" / "cache.db"
        assert cache_path.exists()

        # ? help overlay generated from live keymap, q closes it.
        proc.send("?")
        proc.wait_for(
            lambda t: "Help — Feed list" in t
            and "Global keys" in t
            and "Refresh all feeds (background)" in t
            and "Refresh selected feed or category (background)" in t
            and "Collapse or expand the selected category" in t
            and "Page down" in t
        )
        proc.send("G")
        proc.wait_for(
            lambda t: "Help — Feed list" in t
            and "Catch up all feeds" in t
            and "Import feeds from an OPML file" in t
        )
        proc.send("q")
        proc.wait_for(lambda t: "All — 1 unread — ? help, Q quit" in t)

        # TAB toggles unread only / all: read categories are hidden.
        offset = proc.mark()
        proc.send("\t")
        proc.wait_for_screen_since(
            offset,
            lambda s: "▸ All" in s
            and "unread only" in s
            and "Reading" not in s,
        )
        proc.send("\t")
        proc.wait_for_screen(
            lambda s: "▸ All" in s
            and "▸ Reading" in s
            and "unread only" not in s
        )

        # ENTER on a category opens that category's entry list.
        offset = proc.mark()
        proc.send("\r")
        proc.wait_for_since(
            offset,
            lambda t: "All — unread —" in t
            and "Example entry one" in t
            and "Loaded 1 entries from All" in t,
        )
        assert any(
            method == "GET" and path == "/v1/categories/1/entries"
            for method, path, _query in fake_server.calls
        )
        category_query = next(
            query
            for method, path, query in fake_server.calls
            if method == "GET" and path == "/v1/categories/1/entries"
        )
        assert "status=unread" in category_query
        proc.send("q")
        proc.wait_for(
            lambda t: "All — 1 unread — ? help, Q quit" in t
        )

        # SPACE expands/collapses the selected category; feeds and badges
        # appear only while it is expanded.
        offset = proc.mark()
        proc.send(" ")
        proc.wait_for_screen_since(
            offset,
            lambda s: "▾ All" in s
            and "Example Feed" in s
            and "Another Feed" not in s,
        )
        proc.send(" ")
        proc.wait_for_screen(
            lambda s: "▸ All" in s and "Example Feed" not in s
        )
        proc.send(" ")
        proc.wait_for_screen(
            lambda s: "▾ All" in s and "Example Feed" in s
        )

        # Category jump 2 -> Reading, expand it, then j -> Another Feed.
        proc.send("2")
        proc.wait_for(lambda t: "Reading — 0 unread — ? help, Q quit" in t)
        offset = proc.mark()
        proc.send(" ")
        proc.wait_for_screen_since(
            offset,
            lambda s: "▾ Reading" in s
            and "Another Feed" in s
            and "(fetch error ×1)" in s,
        )
        proc.send("j")
        proc.wait_for(lambda t: "Another Feed — 0 unread — ? help, Q quit" in t)

        # Jump 1 -> All, j -> Example Feed, ENTER opens its entry list.
        proc.send("1")
        proc.wait_for(lambda t: "All — 1 unread — ? help, Q quit" in t)
        proc.send("j")
        proc.wait_for(lambda t: "Example Feed — 1 unread — ? help, Q quit" in t)
        proc.send("\r")
        proc.wait_for(
            lambda t: "Example Feed — unread —" in t
            and "1/1" in t
            and "Example entry one" in t
            and "Loaded 1 entries from Example Feed" in t
        )
        assert any(
            method == "GET" and path == "/v1/feeds/11/entries"
            for method, path, _query in fake_server.calls
        )
        query = next(
            query
            for method, path, query in fake_server.calls
            if method == "GET" and path == "/v1/feeds/11/entries"
        )
        assert "status=unread" in query
        # q returns to the feed list.
        proc.send("q")
        proc.wait_for(
            lambda t: "Example Feed — 1 unread — ? help, Q quit" in t
        )

        # R runs refresh-all in a background thread with a visible spinner;
        # the UI stays responsive (help opens while the request is blocked).
        fake_server.block_refresh = True
        proc.send("R")
        proc.wait_for(
            lambda t: "Refreshing all feeds" in t
            and any(
                marker in t
                for marker in (
                    "| Refreshing all feeds",
                    "/ Refreshing all feeds",
                    "- Refreshing all feeds",
                    "\\ Refreshing all feeds",
                )
            )
        )
        assert fake_server.refresh_started.wait(2.0)
        assert not fake_server.refresh_finished.is_set()
        proc.send("?")
        proc.wait_for(
            lambda t: "Global keys" in t and "Refresh all feeds (background)" in t
        )
        assert not fake_server.refresh_finished.is_set(), (
            "help opened only after the blocked refresh finished; "
            "the main loop was not responsive"
        )
        fake_server.refresh_release.set()
        assert fake_server.refresh_finished.wait(2.0)
        proc.wait_for(lambda t: "Refresh triggered for all feeds" in t)
        proc.send("q")
        proc.wait_for(
            lambda t: "Example Feed — 1 unread — ? help, Q quit" in t
        )

        # Command prompt accepts :help; q closes help.
        proc.send(":help\r")
        proc.wait_for(
            lambda t: "Help — Feed list" in t
            and "Global keys" in t
        )
        proc.send("q")
        proc.wait_for(
            lambda t: "Example Feed — 1 unread — ? help, Q quit" in t
        )

        # Q exits cleanly (exit 0) and restores the terminal.
        proc.send("Q")
        code = proc.wait_exit()
        raw = proc.raw.decode("utf-8", errors="replace")
        assert code == 0
        assert "Traceback" not in proc.text
        assert "\x1b[?25h" in raw or "\x1b[?1049l" in raw
        assert "\x1b[?1049l" in raw
    finally:
        fake_server.refresh_release.set()
        proc.close()


def test_pty_colon_quit_and_source_hook(
    fake_server: FakeServer, tmp_path: Path
) -> None:
    hook = tmp_path / "hook.py"
    hook.write_text("app.set_status('hook status ok')\n", encoding="utf-8")
    proc = run_miniread(fake_server, tmp_path)
    try:
        proc.wait_for(lambda t: "miniread — 2 feeds, 1 unread" in t)

        # :source executes a Python hook and displays its status.
        proc.send(":source " + str(hook) + "\r")
        proc.wait_for(lambda t: "hook status ok" in t)

        # Missing source file is a safe one-line error, app remains alive.
        proc.send(":source /no/such/miniread-hook.py\r")
        proc.wait_for(
            lambda t: "source: file not found" in t
            and "miniread-hook.py" in t
        )

        # :quit leaves cleanly and restores the terminal.
        proc.send(":quit\r")
        code = proc.wait_exit()
        raw = proc.raw.decode("utf-8", errors="replace")
        assert code == 0
        assert "Traceback" not in proc.text
        assert "\x1b[?1049l" in raw
    finally:
        proc.close()


# ---------------------------------------------------------------------------
# M6 entry list end-to-end pty tests


def _clone_entry(
    server: FakeServer,
    source_id: int,
    entry_id: int,
    **changes: Any,
) -> dict[str, Any]:
    source = server.entry_by_id(source_id)
    assert source is not None
    entry = json.loads(json.dumps(source))
    entry["id"] = entry_id
    entry["hash"] = f"fixture-hash-{entry_id}"
    entry["comments_url"] = ""
    entry["share_code"] = ""
    entry["enclosures"] = []
    entry["tags"] = []
    entry.update(changes)
    return entry


def _install_m6_fixture(server: FakeServer) -> None:
    """Add read/starred/Python entries to exercise M6 views and marks."""

    def add(entry_id: int, *tags: str, **changes: Any) -> None:
        server.entries["entries"].append(
            _clone_entry(server, 101, entry_id, **changes)
        )

    # Entry 102 belongs to Another Feed and is searchable across feeds; it
    # stays starred but is made unread so N has another feed to open.
    entry_102 = server.entry_by_id(102)
    assert entry_102 is not None
    entry_102["status"] = "unread"
    entry_102["title"] = "Python example entry two"

    add(
        103,
        title="Python search entry",
        url="https://example.com/entries/3",
        status="unread",
        published_at="2026-12-16T10:00:00Z",
        created_at="2026-12-16T10:01:00Z",
        changed_at="2026-12-16T10:01:00Z",
    )
    add(
        104,
        title="Starred read entry",
        url="https://example.com/entries/4",
        status="read",
        starred=True,
        published_at="2026-12-15T10:00:00Z",
        created_at="2026-12-15T10:01:00Z",
        changed_at="2026-12-15T10:01:00Z",
    )
    add(
        105,
        title="Python old read entry",
        url="https://example.com/entries/5",
        status="read",
        starred=False,
        published_at="2026-12-14T10:00:00Z",
        created_at="2026-12-14T10:01:00Z",
        changed_at="2026-12-14T10:01:00Z",
    )
    add(
        106,
        title="Another unread entry",
        url="https://example.com/entries/6",
        status="unread",
        starred=False,
        published_at="2026-12-13T10:00:00Z",
        created_at="2026-12-13T10:01:00Z",
        changed_at="2026-12-13T10:01:00Z",
    )
    server.unreads = {"11": 3, "12": 1}


def _wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float = 5.0,
    what: str = "condition",
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def _cache_query(
    tmp_path: Path,
    sql: str,
    params: tuple[Any, ...] = (),
) -> list[tuple[Any, ...]]:
    import sqlite3

    db = tmp_path / "xdg-cache" / "miniread" / "cache.db"
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
    try:
        return [tuple(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _entry_updates(server: FakeServer, entry_id: int) -> list[tuple[list[int], str]]:
    return [
        (ids, status)
        for ids, status in server.entry_updates
        if entry_id in ids
    ]


def _latest_query(server: FakeServer, path: str) -> list[str]:
    for method, call_path, query in reversed(server.calls):
        if method == "GET" and call_path == path:
            return urllib.parse.parse_qs(query).get("status", [])
    return []


def test_pty_checkpoint6_entry_list_views_marks_actions(
    fake_server: FakeServer, tmp_path: Path
) -> None:
    _install_m6_fixture(fake_server)
    proc = run_miniread(fake_server, tmp_path)
    try:
        proc.wait_for(
            lambda t: "miniread — 2 feeds, 4 unread" in t
            and "Connected — 2 feeds, 4 unread" in t
        )

        # Feed-list `/` opens a server-side search entry list across feeds.
        offset = proc.mark()
        proc.send("/Python\r")
        proc.wait_for_since(
            offset,
            lambda t: "Search: Python — search —" in t
            and "Loaded 3 entries from Search: Python" in t
            and "Python example entry two" in t
            and "Python search entry" in t
            and "Python old read entry" in t,
        )
        search_call = next(
            query
            for method, path, query in fake_server.calls
            if method == "GET" and path == "/v1/entries" and "search=Python" in query
        )
        assert "status=" not in search_call
        assert "limit=" in search_call and "offset=0" in search_call
        # q returns to the feed list at the collapsed All category row;
        # SPACE expands it, then j selects Example Feed.
        proc.send("q")
        proc.wait_for(lambda t: "All — 3 unread — ? help, Q quit" in t)
        offset = proc.mark()
        proc.send(" ")
        proc.wait_for_screen_since(
            offset, lambda s: "▾ All" in s and "Example Feed" in s
        )
        proc.send("j")
        proc.wait_for(
            lambda t: "Example Feed — 3 unread — ? help, Q quit" in t
        )

        # Open Example Feed: unread view, sorted newest first.
        offset = proc.mark()
        proc.send("\r")
        proc.wait_for_since(
            offset,
            lambda t: "Example Feed — unread —" in t
            and "Loaded 3 entries from Example Feed" in t
            and "Example entry one" in t,
        )
        assert _latest_query(fake_server, "/v1/feeds/11/entries") == ["unread"]
        feed_call = next(
            query
            for method, path, query in fake_server.calls
            if method == "GET" and path == "/v1/feeds/11/entries"
        )
        assert "order=published_at" in feed_call
        assert "direction=desc" in feed_call
        assert "limit=" in feed_call and "offset=0" in feed_call

        # TAB toggles unread -> all (five entries on Example Feed).
        offset = proc.mark()
        proc.send("\t")
        proc.wait_for_since(
            offset,
            lambda t: "Loaded 5 entries from Example Feed" in t
            and "Starred read entry" in t
            and "Python old read entry" in t,
        )
        assert _latest_query(fake_server, "/v1/feeds/11/entries") == []

        # s toggles all -> starred only.
        offset = proc.mark()
        proc.send("s")
        proc.wait_for_since(
            offset,
            lambda t: "Loaded 1 entries from Example Feed" in t
            and "Starred read entry" in t,
        )
        starred_calls = [
            urllib.parse.parse_qs(query)
            for method, path, query in fake_server.calls
            if method == "GET" and path == "/v1/feeds/11/entries"
        ]
        assert any(params.get("starred") == ["true"] for params in starred_calls)
        # s again returns to all; TAB returns to unread.
        offset = proc.mark()
        proc.send("s")
        proc.wait_for_since(
            offset,
            lambda t: "Loaded 5 entries from Example Feed" in t
            and "Example entry one" in t,
        )
        offset = proc.mark()
        proc.send("\t")
        proc.wait_for_since(
            offset,
            lambda t: "Loaded 3 entries from Example Feed" in t,
        )
        assert _latest_query(fake_server, "/v1/feeds/11/entries") == ["unread"]

        # m marks read optimistically and writes through to server/cache.
        offset = proc.mark()
        proc.send("m")
        _wait_until(
            lambda: fake_server.entry_by_id(101)["status"] == "read",
            what="entry 101 read on server",
        )
        proc.wait_for_since(offset, lambda t: "Marked read: Example entry one" in t)
        _wait_until(
            lambda: _cache_query(
                tmp_path, "SELECT status FROM entries WHERE id = 101"
            )
            == [("read",)],
            what="cached entry 101 read",
        )
        _wait_until(
            lambda: _cache_query(
                tmp_path,
                "SELECT COUNT(*) FROM pending_writes WHERE synced_at IS NULL",
            )
            == [(0,)],
            what="empty pending queue after m",
        )
        assert _entry_updates(fake_server, 101)[-1][1] == "read"

        # b toggles starred on and off; * also uses the toggle binding.
        offset = proc.mark()
        proc.send("b")
        _wait_until(
            lambda: bool(fake_server.entry_by_id(101)["starred"]),
            what="entry 101 starred on server",
        )
        proc.wait_for_since(offset, lambda t: "Starred: Example entry one" in t)
        _wait_until(
            lambda: _cache_query(
                tmp_path, "SELECT starred FROM entries WHERE id = 101"
            )
            == [(1,)],
            what="cached entry 101 starred",
        )
        offset = proc.mark()
        proc.send("b")
        _wait_until(
            lambda: not bool(fake_server.entry_by_id(101)["starred"]),
            what="entry 101 unstarred on server",
        )
        proc.wait_for_since(offset, lambda t: "Unstarred:" in t)
        # m toggles back to unread, then m toggles to read again.  Repeated
        # status lines may only emit the changed cells under curses diffing,
        # so wait on the server/cache/pending state for the write-through.
        offset = proc.mark()
        proc.send("m")
        _wait_until(
            lambda: fake_server.entry_by_id(101)["status"] == "unread"
            and _cache_query(
                tmp_path, "SELECT status FROM entries WHERE id = 101"
            )
            == [("unread",)]
            and _cache_query(
                tmp_path,
                "SELECT COUNT(*) FROM pending_writes WHERE synced_at IS NULL",
            )
            == [(0,)],
            what="entry 101 unread on server and cache",
        )
        proc.send("m")
        _wait_until(
            lambda: fake_server.entry_by_id(101)["status"] == "read"
            and _cache_query(
                tmp_path, "SELECT status FROM entries WHERE id = 101"
            )
            == [("read",)]
            and _cache_query(
                tmp_path,
                "SELECT COUNT(*) FROM pending_writes WHERE synced_at IS NULL",
            )
            == [(0,)],
            what="entry 101 read again on server and cache",
        )

        # Move down to entry 103 for the remaining cursor actions.
        proc.send("j")
        # * toggles star for the cursor entry and back.
        proc.send("*")
        _wait_until(
            lambda: bool(fake_server.entry_by_id(103)["starred"])
            and _cache_query(
                tmp_path, "SELECT starred FROM entries WHERE id = 103"
            )
            == [(1,)],
            what="entry 103 starred via *",
        )
        proc.send("*")
        _wait_until(
            lambda: not bool(fake_server.entry_by_id(103)["starred"])
            and _cache_query(
                tmp_path, "SELECT starred FROM entries WHERE id = 103"
            )
            == [(0,)],
            what="entry 103 unstarred via *",
        )

        # r fetches full content for cursor entry 103 and updates the cache.
        offset = proc.mark()
        proc.send("r")
        proc.wait_for_since(
            offset,
            lambda t: "Fetched full content for Python search entry" in t,
        )
        assert any(
            method == "GET" and path == "/v1/entries/103/fetch-content"
            for method, path, _query in fake_server.calls
        )
        _wait_until(
            lambda: any(
                "Scraped full content for entry 103" in (row[0] or "")
                for row in _cache_query(
                    tmp_path, "SELECT content FROM entries WHERE id = 103"
                )
            ),
            what="cached scraped content",
        )

        # Empty scrape reports "No content returned" and leaves cache alone.
        fake_server.fetch_content_empty = True
        offset = proc.mark()
        proc.send("r")
        proc.wait_for_since(
            offset,
            lambda t: "No content returned" in t,
        )
        assert any(
            "Scraped full content for entry 103" in (row[0] or "")
            for row in _cache_query(
                tmp_path, "SELECT content FROM entries WHERE id = 103"
            )
        )
        fake_server.fetch_content_empty = False

        # v launches the configured browser command detached via /bin/sh;
        # `true %u` exits immediately without blocking the UI.
        offset = proc.mark()
        proc.send(":browser true %u\r")
        proc.wait_for_since(offset, lambda t: "Browser command: true %u" in t)
        offset = proc.mark()
        proc.send("v")
        proc.wait_for_since(
            offset,
            lambda t: "Opening https://example.com/entries/3 in browser" in t,
        )
        assert proc.proc.poll() is None

        # w saves the entry server-side; status line reports success.
        offset = proc.mark()
        proc.send("w")
        _wait_until(
            lambda: 103 in fake_server.saved,
            what="entry 103 saved",
        )
        proc.wait_for_since(offset, lambda t: "Saved entry:" in t)

        # d marks cursor entry 103 read and moves down to the last row (106).
        proc.send("d")
        _wait_until(
            lambda: fake_server.entry_by_id(103)["status"] == "read"
            and _cache_query(
                tmp_path, "SELECT status FROM entries WHERE id = 103"
            )
            == [("read",)]
            and _cache_query(
                tmp_path,
                "SELECT COUNT(*) FROM pending_writes WHERE synced_at IS NULL",
            )
            == [(0,)],
            what="entry 103 marked read by d",
        )
        assert fake_server.entry_by_id(106)["status"] == "unread"

        # R refreshes the current feed and reloads.
        offset = proc.mark()
        call_count = len(fake_server.calls)
        proc.send("R")
        _wait_until(
            lambda: any(
                method == "PUT" and path == "/v1/feeds/11/refresh"
                for method, path, _query in fake_server.calls[call_count:]
            ),
            what="feed refresh request",
        )
        proc.wait_for_since(offset, lambda t: "Refreshed Example Feed" in t)

        # c catch-up confirms and batch-marks remaining unread (106) read.
        offset = proc.mark()
        proc.send("c")
        proc.wait_for_since(
            offset,
            lambda t: "Catch up all unread entries in Example Feed" in t,
        )
        offset = proc.mark()
        proc.send("y")
        _wait_until(
            lambda: fake_server.entry_by_id(106)["status"] == "read",
            what="entry 106 caught up",
        )
        proc.wait_for_since(offset, lambda t: "Caught up 1 entries in Example Feed" in t)
        assert _entry_updates(fake_server, 106)[-1][1] == "read"

        # N opens the next feed with unread entries (Another Feed, 102).
        offset = proc.mark()
        proc.send("N")
        proc.wait_for_since(
            offset,
            lambda t: "Loaded 1 entries from Another Feed" in t
            and "Python example entry two" in t,
        )
        assert any(
            method == "GET" and path == "/v1/feeds/12/entries"
            for method, path, _query in fake_server.calls
        )

        offset = proc.mark()
        proc.send("Q")
        code = proc.wait_exit()
        assert code == 0
        assert "Traceback" not in proc.text
    finally:
        proc.close()


def test_pty_checkpoint6_offline_cache_pending_and_reconnect_flush(
    fake_server: FakeServer, tmp_path: Path
) -> None:
    # First run online populates the cache with feeds and Example Feed's entry.
    proc = run_miniread(fake_server, tmp_path)
    try:
        proc.wait_for(
            lambda t: "miniread — 2 feeds, 1 unread" in t
            and "Connected — 2 feeds, 1 unread" in t
        )
        # Help open/close clears the "Connected" status message so status_text
        # becomes visible, then navigate to Example Feed.
        proc.send("?")
        proc.wait_for(lambda t: "Help — Feed list" in t)
        offset = proc.mark()
        proc.send("q")
        proc.wait_for_since(
            offset,
            lambda t: "All — 1 unread — ? help, Q quit" in t,
        )
        offset = proc.mark()
        proc.send(" ")
        proc.wait_for_screen_since(
            offset, lambda s: "▾ All" in s and "Example Feed" in s
        )
        proc.send("j")
        proc.wait_for(
            lambda t: "Example Feed — 1 unread — ? help, Q quit" in t
        )
        offset = proc.mark()
        proc.send("\r")
        proc.wait_for_since(
            offset,
            lambda t: "Example Feed — unread —" in t
            and "Loaded 1 entries from Example Feed" in t
            and "Example entry one" in t,
        )
        proc.send("Q")
        assert proc.wait_exit() == 0
    finally:
        proc.close()
    _wait_until(
        lambda: _cache_query(
            tmp_path, "SELECT status FROM entries WHERE id = 101"
        )
        == [("unread",)],
        what="cached entry before offline run",
    )

    # Stop the server: the next run falls back to the cache.
    fake_server.stop()
    proc2 = run_miniread(fake_server, tmp_path)
    try:
        proc2.wait_for(
            lambda t: "Connection error" in t
            and "Server unreachable" in t
            and "y work from cache — n quit" in t
        )
        offset = proc2.mark()
        proc2.send("y")
        proc2.wait_for_since(
            offset,
            lambda t: "Working from cache" in t
            and "miniread — 2 feeds, 1 unread (cached)" in t
            and "All" in t
            and "Reading" in t,
        )
        proc2.wait_for_screen(
            lambda s: "▸ All" in s and "▸ Reading" in s
        )
        # Cursor is on All; expand it, move to Example Feed and open it.
        offset = proc2.mark()
        proc2.send(" ")
        proc2.wait_for_screen_since(
            offset, lambda s: "▾ All" in s and "Example Feed" in s
        )
        offset = proc2.mark()
        proc2.send("j\r")
        proc2.wait_for_since(
            offset,
            lambda t: "Example Feed — unread —" in t
            and "Working from cache:" in t
            and "Example entry one" in t
            and "(cached)" in t,
        )
        # Offline read toggle updates cache optimistically and queues a write.
        offset = proc2.mark()
        proc2.send("m")
        proc2.wait_for_since(
            offset, lambda t: "Offline — change queued:" in t
        )
        _wait_until(
            lambda: _cache_query(
                tmp_path, "SELECT status FROM entries WHERE id = 101"
            )
            == [("read",)],
            what="optimistic offline cache update",
        )
        _wait_until(
            lambda: _cache_query(
                tmp_path,
                "SELECT kind, value FROM pending_writes WHERE synced_at IS NULL",
            )
            == [("status", "read")],
            what="queued offline pending write",
        )
        proc2.send("Q")
        assert proc2.wait_exit() == 0
        assert "Traceback" not in proc2.text
    finally:
        proc2.close()

    # Restart the server on the same port; the next run flushes the queue.
    fake_server.start(port=fake_server.port)
    proc3 = run_miniread(fake_server, tmp_path)
    try:
        proc3.wait_for(
            lambda t: "miniread — 2 feeds, 1 unread" in t
            and "Synced 1 queued change(s)" in t
        )
        _wait_until(
            lambda: fake_server.entry_by_id(101)["status"] == "read",
            what="queued status flushed to server",
        )
        _wait_until(
            lambda: _cache_query(
                tmp_path,
                "SELECT COUNT(*) FROM pending_writes",
            )
            == [(0,)],
            what="pruned pending queue after flush",
        )
        proc3.send("Q")
        assert proc3.wait_exit() == 0
    finally:
        proc3.close()


# ---------------------------------------------------------------------------
# M7 article view end-to-end pty tests


def _install_m7_fixture(server: FakeServer) -> None:
    """Install three unread Example Feed entries: two short, one long with links."""
    filler_before = "".join(
        f"<p>Filler paragraph {i} before the first link target.</p>"
        for i in range(1, 31)
    )
    filler_after = "".join(
        f"<p>Filler paragraph {i} between the two link targets.</p>"
        for i in range(1, 31)
    )
    long_html = (
        "<p>Intro paragraph at the very top.</p>"
        f"{filler_before}"
        '<p>First target <a href="https://example.com/link-one">one</a>.</p>'
        f"{filler_after}"
        '<p>Second target <a href="https://example.com/link-two">two</a>.</p>'
    )
    server.entries["entries"] = [
        _clone_entry(
            server,
            101,
            entry_id=101,
            title="Short one",
            url="https://example.com/entries/m7-1",
            status="unread",
            content="<p>Short first article.</p>",
            published_at="2026-12-18T10:00:00Z",
            created_at="2026-12-18T10:01:00Z",
            changed_at="2026-12-18T10:01:00Z",
        ),
        _clone_entry(
            server,
            101,
            entry_id=103,
            title="Short two",
            url="https://example.com/entries/m7-2",
            status="unread",
            content="<p>Short second article.</p>",
            published_at="2026-12-17T10:00:00Z",
            created_at="2026-12-17T10:01:00Z",
            changed_at="2026-12-17T10:01:00Z",
        ),
        _clone_entry(
            server,
            101,
            104,
            title="Linked article",
            url="https://example.com/entries/m7-3",
            status="unread",
            content=long_html,
            published_at="2026-12-16T10:00:00Z",
            created_at="2026-12-16T10:01:00Z",
            changed_at="2026-12-16T10:01:00Z",
        ),
    ]
    server.unreads = {"11": 3, "12": 0}


def test_pty_checkpoint7_article_view_scroll_links_star_save_refetch_and_back(
    fake_server: FakeServer, tmp_path: Path
) -> None:
    _install_m7_fixture(fake_server)
    proc = run_miniread(fake_server, tmp_path)
    try:
        proc.wait_for(
            lambda t: "miniread — 2 feeds, 3 unread" in t
            and "Connected — 2 feeds, 3 unread" in t
            and "All" in t
            and "Reading" in t
        )
        # Open/close help once to clear the Connected status message.
        proc.send("?")
        proc.wait_for(lambda t: "Help — Feed list" in t)
        offset = proc.mark()
        proc.send("q")
        proc.wait_for_since(
            offset, lambda t: "All — 3 unread — ? help, Q quit" in t
        )
        # Expand All, then open Example Feed's unread entry list.
        offset = proc.mark()
        proc.send(" ")
        proc.wait_for_screen_since(
            offset, lambda s: "▾ All" in s and "Example Feed" in s
        )
        offset = proc.mark()
        proc.send("j")
        proc.wait_for_since(
            offset, lambda t: "Example Feed — 3 unread — ? help, Q quit" in t
        )
        offset = proc.mark()
        proc.send("\r")
        proc.wait_for_since(
            offset,
            lambda t: "Example Feed — unread —" in t
            and "Loaded 3 entries from Example Feed" in t
            and "1/3" in t
            and "Short one" in t,
        )

        # ENTER opens the newest unread entry in the pager and marks it read.
        offset = proc.mark()
        proc.send("\r")
        proc.wait_for_since(
            offset,
            lambda t: "Short one — Example Feed — 2026-12-18 10:00 UTC" in t
            and "Short first article." in t
            and "Marked read: Short one" in t,
        )
        article_lines = [
            line
            for line in proc.screen_text.splitlines()
            if "Short first article." in line
        ]
        assert article_lines == ["  Short first article."]
        _wait_until(
            lambda: fake_server.entry_by_id(101)["status"] == "read",
            what="entry 101 read on server when opened",
        )
        _wait_until(
            lambda: _cache_query(
                tmp_path, "SELECT status FROM entries WHERE id = 101"
            )
            == [("read",)]
            and _cache_query(
                tmp_path,
                "SELECT COUNT(*) FROM pending_writes WHERE synced_at IS NULL",
            )
            == [(0,)],
            what="entry 101 read in cache with empty pending queue",
        )

        # Help overlay works on the article screen and q returns to the pager.
        offset = proc.mark()
        proc.send("?")
        proc.wait_for_since(
            offset,
            lambda t: "Help — Article" in t
            and "Toggle starred" in t
            and "Next unread entry" in t
            and "Leave this screen (one level back)" in t,
        )
        offset = proc.mark()
        proc.send("q")
        proc.wait_for_since(
            offset,
            lambda t: "Short first article." in t,
        )

        # SPACE at the end of short articles advances to the next unread entry,
        # marking each one read on the list, cache and server.
        offset = proc.mark()
        proc.send(" ")
        proc.wait_for_since(
            offset,
            lambda t: "Marked read: Short two" in t
            and "second article" in t,
        )
        _wait_until(
            lambda: fake_server.entry_by_id(103)["status"] == "read"
            and _cache_query(
                tmp_path, "SELECT status FROM entries WHERE id = 103"
            )
            == [("read",)],
            what="entry 103 read through pager advance",
        )
        offset = proc.mark()
        proc.send("f")
        proc.wait_for_since(
            offset,
            lambda t: "Marked read: Linked article" in t
            and "Intro paragraph at the very top." in t,
        )
        _wait_until(
            lambda: fake_server.entry_by_id(104)["status"] == "read"
            and _cache_query(
                tmp_path, "SELECT status FROM entries WHERE id = 104"
            )
            == [("read",)],
            what="entry 104 read through pager advance",
        )
        for entry_id in (101, 103, 104):
            assert fake_server.entry_by_id(entry_id)["status"] == "read"
        _wait_until(
            lambda: _cache_query(
                tmp_path,
                "SELECT COUNT(*) FROM pending_writes WHERE synced_at IS NULL",
            )
            == [(0,)],
            what="empty pending queue after three article reads",
        )

        # The pager scrolls within the long article; g/G jump to top/bottom.
        offset = proc.mark()
        proc.send("G")
        proc.wait_for_since(
            offset,
            lambda t: "Second target" in t and "[2] https://example.com/link-two" in t,
        )
        offset = proc.mark()
        proc.send("g")
        proc.wait_for_since(
            offset,
            lambda t: "Intro paragraph at the very top." in t,
        )

        # 1/2 select links, show the URL in the status line and scroll to marker.
        offset = proc.mark()
        proc.send("1")
        proc.wait_for_since(
            offset,
            lambda t: "Link 1: https://example.com/link-one" in t
            and "First target" in t,
        )
        offset = proc.mark()
        proc.send("2")
        proc.wait_for_since(
            offset,
            lambda t: "Second target" in t
            and "https://example.com/link-two" in t,
        )

        # v opens the selected link detached (non-blocking).
        offset = proc.mark()
        proc.send(":browser true %u\r")
        proc.wait_for_since(offset, lambda t: "Browser command: true %u" in t)
        offset = proc.mark()
        proc.send("v")
        proc.wait_for_since(
            offset,
            lambda t: "Opening https://example.com/link-two in browser" in t,
        )
        assert proc.proc.poll() is None

        # b toggles starred through the parent entry list and syncs server/cache.
        offset = proc.mark()
        proc.send("b")
        _wait_until(
            lambda: bool(fake_server.entry_by_id(104)["starred"]),
            what="entry 104 starred on server from pager",
        )
        proc.wait_for_since(offset, lambda t: "Starred: Linked article" in t)
        _wait_until(
            lambda: _cache_query(
                tmp_path, "SELECT starred FROM entries WHERE id = 104"
            )
            == [(1,)],
            what="entry 104 starred in cache",
        )

        # w saves the current article through the server-side integration.
        offset = proc.mark()
        proc.send("w")
        _wait_until(
            lambda: 104 in fake_server.saved,
            what="entry 104 saved from pager",
        )
        proc.wait_for_since(offset, lambda t: "Saved entry: Linked article" in t)

        # r re-fetches full content from the server scraper and re-renders.
        offset = proc.mark()
        proc.send("r")
        proc.wait_for_since(
            offset,
            lambda t: "Fetched full content for Linked article" in t
            and "Scraped full content for entry 104" in t,
        )
        assert any(
            method == "GET" and path == "/v1/entries/104/fetch-content"
            for method, path, _query in fake_server.calls
        )
        _wait_until(
            lambda: any(
                "Scraped full content for entry 104" in (row[0] or "")
                for row in _cache_query(
                    tmp_path, "SELECT content FROM entries WHERE id = 104"
                )
            ),
            what="scraped content cached from pager",
        )

        # r in the background while q returns to the entry list immediately.
        fake_server.block_fetch_content = True
        fake_server.fetch_content_started.clear()
        fake_server.fetch_content_release.clear()
        fetch_calls_before = len(
            [
                call
                for call in fake_server.calls
                if call[0] == "GET" and call[1].endswith("/fetch-content")
            ]
        )
        proc.send("r")
        assert fake_server.fetch_content_started.wait(2.0)
        offset = proc.mark()
        proc.send("q")
        proc.wait_for_since(
            offset,
            lambda t: "Example Feed — unread —" in t
            and "Linked article" in t,
        )
        assert proc.proc.poll() is None
        assert not fake_server.fetch_content_release.is_set()
        fake_server.fetch_content_release.set()
        _wait_until(
            lambda: _cache_query(
                tmp_path,
                "SELECT COUNT(*) FROM pending_writes WHERE synced_at IS NULL",
            )
            == [(0,)],
            what="pending queue idle after background refetch returned",
        )
        _wait_until(
            lambda: any(
                "Scraped full content for entry 104" in (row[0] or "")
                for row in _cache_query(
                    tmp_path, "SELECT content FROM entries WHERE id = 104"
                )
            ),
            what="scraped content still cached after q",
        )
        # Reopening the cursor article renders cached scraped HTML with no
        # additional fetch request.
        fetch_calls_after = len(
            [
                call
                for call in fake_server.calls
                if call[0] == "GET" and call[1].endswith("/fetch-content")
            ]
        )
        offset = proc.mark()
        proc.send("\r")
        proc.wait_for_since(
            offset,
            lambda t: "Linked article — Example Feed — 2026-12-16 10:00 UTC" in t
            and "Scraped full content for entry 104" in t,
        )
        # The parent list row shows the entry now starred.
        assert fake_server.entry_by_id(104)["starred"] is True
        assert (
            len(
                [
                    call
                    for call in fake_server.calls
                    if call[0] == "GET" and call[1].endswith("/fetch-content")
                ]
            )
            == fetch_calls_after
        )
        assert fetch_calls_after == fetch_calls_before + 1

        # Q quits cleanly and restores the terminal.
        proc.send("Q")
        code = proc.wait_exit()
        raw = proc.raw.decode("utf-8", errors="replace")
        assert code == 0
        assert "Traceback" not in proc.text
        assert "\x1b[?1049l" in raw
    finally:
        fake_server.fetch_content_release.set()
        proc.close()

# ---------------------------------------------------------------------------
# M8 feed management end-to-end pty tests


def test_pty_checkpoint8_feed_and_category_management_opml_and_guard(
    fake_server: FakeServer, tmp_path: Path
) -> None:
    fake_server.discover_results = [
        {
            "title": "Tigerdata Blog",
            "url": "https://www.timescale.com/blog/rss/",
            "type": "rss",
        }
    ]
    proc = run_miniread(fake_server, tmp_path)
    try:
        proc.wait_for(
            lambda t: "miniread — 2 feeds, 1 unread" in t
            and "Connected — 2 feeds, 1 unread" in t
            and "All" in t
            and "Reading" in t
        )

        # a: URL -> discover (one subscription) -> default category -> feed added.
        offset = proc.mark()
        proc.send("a")
        proc.wait_for_since(offset, lambda t: "Feed URL:" in t)
        proc.send("https://www.timescale.com/blog/rss/\r")
        proc.wait_for_since(
            offset, lambda t: "Category (empty = server default):" in t
        )
        proc.send("\r")
        proc.wait_for_since(
            offset,
            lambda t: "feed added: Tigerdata Blog" in t
            and "Tigerdata Blog" in t,
        )
        new_feed = next(
            feed
            for feed in fake_server.feeds
            if feed["feed_url"] == "https://www.timescale.com/blog/rss/"
        )
        new_feed_id = int(new_feed["id"])
        assert new_feed["title"] == "Tigerdata Blog"
        assert int(new_feed["category"]["id"]) == 1  # server default All

        # Expand All (cursor is still on it) to operate on its feed rows.
        offset = proc.mark()
        proc.send(" ")
        proc.wait_for_screen_since(
            offset,
            lambda s: "▾ All" in s
            and "Example Feed" in s
            and "Tigerdata Blog" in s,
        )

        # e on the feed: pre-filled title edited in place, then pre-filled
        # category accepted, PUT /v1/feeds/{id}.
        proc.send("1")  # jump to category All (first)
        proc.send("j")
        proc.send("j")  # Example Feed, Tigerdata Blog
        offset = proc.mark()
        proc.send("e")
        proc.wait_for_since(offset, lambda t: "Feed title" in t)
        offset = proc.mark()
        proc.send(" Renamed")
        proc.wait_for_since(offset, lambda t: "Renamed" in t)
        offset = proc.mark()
        proc.send("\r")
        proc.wait_for_since(offset, lambda t: "Category: All" in t)
        offset = proc.mark()
        proc.send("\r")
        proc.wait_for_since(
            offset, lambda t: "feed updated: Tigerdata Blog Renamed" in t
        )
        assert fake_server.feed_by_id(new_feed_id)["title"] == (
            "Tigerdata Blog Renamed"
        )

        # D + y deletes the feed; list repaints without it.
        offset = proc.mark()
        proc.send("D")
        proc.wait_for_since(
            offset,
            lambda t: "Delete feed 'Tigerdata Blog Renamed'?" in t
            and "[y/N]" in t,
        )
        offset = proc.mark()
        proc.send("y")
        proc.wait_for_since(
            offset,
            lambda t: "feed deleted: Tigerdata Blog Renamed" in t,
        )
        assert fake_server.feed_by_id(new_feed_id) is None
        assert len(fake_server.feeds) == 2

        # Category round-trip: A creates, 2 jumps to it, e renames.
        offset = proc.mark()
        proc.send("A")
        proc.wait_for_since(offset, lambda t: "Category name:" in t)
        proc.send("M8 Test Category\r")
        proc.wait_for_since(
            offset,
            lambda t: "category created: M8 Test Category" in t
            and "M8 Test Category" in t,
        )
        assert any(
            category["title"] == "M8 Test Category"
            for category in fake_server.categories
        )
        sorted_titles = sorted(
            [str(category["title"]) for category in fake_server.categories],
            key=str.casefold,
        )
        assert sorted_titles[1] == "M8 Test Category"
        offset = proc.mark()
        proc.send("2")
        proc.send("e")
        proc.wait_for_since(offset, lambda t: "name" in t)
        offset = proc.mark()
        proc.send(" Renamed")
        proc.wait_for_since(offset, lambda t: "Renamed" in t)
        offset = proc.mark()
        proc.send("\r")
        proc.wait_for_since(
            offset, lambda t: "category renamed" in t
        )
        renamed_category = next(
            category
            for category in fake_server.categories
            if category["title"] == "M8 Test Category Renamed"
        )
        renamed_category_id = int(renamed_category["id"])

        # D + y deletes the now-empty category; feeds stay intact.
        offset = proc.mark()
        proc.send("D")
        proc.wait_for_since(
            offset,
            lambda t: "Delete category 'M8 Test Category Renamed'?" in t
            and "[y/N]" in t,
        )
        offset = proc.mark()
        proc.send("y")
        proc.wait_for_since(
            offset,
            lambda t: "category deleted: M8 Test Category Renamed" in t,
        )
        assert fake_server.category_by_id(renamed_category_id) is None
        assert len(fake_server.feeds) == 2

        # x exports valid OPML 2.0 to ~/miniread.opml.
        offset = proc.mark()
        proc.send("x")
        proc.wait_for_since(
            offset, lambda t: "Export OPML to: ~/miniread.opml" in t
        )
        offset = proc.mark()
        proc.send("\r")
        export_path = tmp_path / "home" / "miniread.opml"
        screen = proc.wait_for_screen_since(
            offset, lambda s: f"OPML exported to {export_path}" in s
        )
        assert f"OPML exported to {export_path}" in screen.splitlines()[-1]
        assert export_path.exists()
        import xml.etree.ElementTree as ET

        root = ET.parse(export_path).getroot()
        assert root.tag == "opml"
        assert root.attrib.get("version") == "2.0"
        feed_outlines = [
            outline
            for outline in root.iter("outline")
            if outline.attrib.get("type") == "rss"
        ]
        assert len(feed_outlines) == len(fake_server.feeds) == 2
        assert {outline.attrib["xmlUrl"] for outline in feed_outlines} == {
            str(feed["feed_url"]) for feed in fake_server.feeds
        }

        # D on non-empty All is refused without a confirmation or request.
        offset = proc.mark()
        proc.send("1")
        proc.send("D")
        proc.wait_for_since(
            offset,
            lambda t: "Category 'All' still has 1 feed(s) "
            "— move or delete them first" in t,
        )
        assert not any(
            method == "DELETE" and path == "/v1/categories/1"
            for method, path, _query in fake_server.calls
        )
        assert len(fake_server.feeds) == 2
        assert fake_server.category_by_id(1) is not None

        # Q quits cleanly and restores the terminal.
        proc.send("Q")
        code = proc.wait_exit()
        raw = proc.raw.decode("utf-8", errors="replace")
        assert code == 0
        assert "Traceback" not in proc.text
        assert "\x1b[?1049l" in raw
    finally:
        proc.close()


# ---------------------------------------------------------------------------
# M9 macros and crash-safety pty tests


def test_pty_macros_configured_in_ini_expand_through_live_ui(
    fake_server: FakeServer, tmp_path: Path
) -> None:
    config_dir = tmp_path / "xdg-config" / "miniread"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.ini").write_text(
        "[macros]\nzX = ?\n",
        encoding="utf-8",
    )
    proc = run_miniread(fake_server, tmp_path)
    try:
        proc.wait_for_screen(
            lambda s: "miniread — 2 feeds, 1 unread" in s
            and "All" in s
            and "Reading" in s
        )

        # The first trigger key waits for the second; the macro then opens
        # the live help screen through the normal key dispatch path.
        proc.send("z")
        time.sleep(0.05)
        assert "Help — Feed list" not in proc.screen_text
        proc.send("X")
        proc.wait_for_screen(lambda s: "Help — Feed list" in s)
        proc.send("G")
        proc.wait_for_screen(
            lambda s: "Macros" in s and "zX" in s and "Expands to ?" in s
        )

        proc.send("Q")
        code = proc.wait_exit()
        raw = proc.raw.decode("utf-8", errors="replace")
        assert code == 0
        assert "Traceback" not in proc.text
        assert "\x1b[?1049l" in raw
    finally:
        proc.close()


def test_pty_fatal_error_restores_terminal_and_prints_diagnostic(
    fake_server: FakeServer, tmp_path: Path
) -> None:
    hook = tmp_path / "crash_hook.py"
    hook.write_text(
        "def boom(*args, **kwargs):\n"
        "    raise RuntimeError('fatal boom')\n"
        "state.current.handle_action = boom\n"
        "state.set_status('crash armed')\n",
        encoding="utf-8",
    )
    proc = run_miniread(fake_server, tmp_path)
    try:
        proc.wait_for_screen(
            lambda s: "miniread — 2 feeds, 1 unread" in s
            and "All" in s
            and "Reading" in s
        )
        proc.send(":source " + str(hook) + "\r")
        proc.wait_for_screen(lambda s: "crash armed" in s)

        # Trigger a screen action; the injected exception escapes the app loop.
        proc.send("n")
        code = proc.wait_exit()
        raw = proc.raw.decode("utf-8", errors="replace")
        assert code == 1
        assert "miniread: fatal boom" in proc.text
        assert "Traceback" not in proc.text
        assert "\x1b[?1049l" in raw
        assert "\x1b[?25h" in raw
    finally:
        proc.close()
