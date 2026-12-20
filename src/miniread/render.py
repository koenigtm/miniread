"""HTML to plain-text rendering for the article pager (M7).

The built-in renderer is built on the standard-library
:class:`html.parser.HTMLParser` and :func:`html.unescape`.  It turns an
HTML article body into readable plain text:

* paragraphs and other block elements are separated by blank lines;
* ``<br>`` creates a line break;
* unordered/ordered lists get ``-``/``1.`` markers (nested lists indent);
* blockquotes prefix their lines with ``> `` per nesting level;
* tables are linearised to one line per row with `` | `` between cells;
* ``<pre>`` preserves whitespace and line breaks;
* links become ``[n]`` markers with a numbered link footer;
* images become ``[image: alt]``;
* entities are decoded with :func:`html.unescape`;
* normal-flow whitespace is collapsed;
* ``<script>``/``<style>`` contents are dropped;
* malformed markup and unclosed void elements degrade to text.

An external renderer command (``[rendering] html_renderer``) can be used
instead: the command runs through ``/bin/sh`` with the HTML on stdin and
its stdout on exit status 0 becomes the rendered text.  A non-zero exit,
timeout or execution error falls back to the built-in renderer and records
a warning in the result.
"""

from __future__ import annotations

import html
import re
import subprocess
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Callable, Sequence

__all__ = [
    "DEFAULT_RENDER_TIMEOUT",
    "ExternalRendererError",
    "RenderedArticle",
    "extract_links",
    "render_builtin",
    "render_html",
    "render_html_builtin",
    "run_external_renderer",
]

DEFAULT_RENDER_TIMEOUT = 10.0

_WHITESPACE = frozenset(" \t\r\n\f\v\xa0")
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "dd",
        "details",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "main",
        "nav",
        "p",
        "section",
        "summary",
    }
)
_SKIP_TAGS = frozenset({"script", "style"})
_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


@dataclass(frozen=True)
class RenderedArticle:
    """Rendered article body plus the link table used by the pager."""

    text: str
    links: tuple[str, ...] = ()
    renderer: str = "builtin"
    warning: str = ""


class ExternalRendererError(RuntimeError):
    """Raised when the configured external renderer fails."""


def _clean_href(raw: object) -> str:
    if raw is None:
        return ""
    value = str(raw).strip()
    if not value:
        return ""
    lower = value.lower()
    if lower.startswith("javascript:"):
        return ""
    return value


def _error_text(error: BaseException) -> str:
    if isinstance(error, subprocess.TimeoutExpired):
        return "timed out"
    text = " ".join(str(error).split())
    if not text:
        text = type(error).__name__
    return text


class _TextExtractor(HTMLParser):
    """Tolerant HTML-to-text builder."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.lines: list[str] = []
        self.buf: list[str] = []
        self.pending_space = False
        self.pre_depth = 0
        self.quote_depth = 0
        self.skip_stack: list[str] = []
        self.list_stack: list[dict[str, Any]] = []
        self.links: list[str] = []
        self.anchor_stack: list[int | None] = []
        self.table_stack: list[dict[str, Any]] = []
        self._in_cell = False

    # -- inline text ----------------------------------------------------
    def _append_normal_text(self, text: str) -> None:
        for char in text:
            if char in _WHITESPACE:
                if self.buf:
                    self.pending_space = True
                continue
            if self.pending_space:
                if self.buf and self.buf[-1] != " ":
                    self.buf.append(" ")
                self.pending_space = False
            self.buf.append(char)

    def _append_pre_text(self, text: str) -> None:
        for char in text:
            if char == "\r":
                continue
            if char == "\n":
                self._flush_line(force=True)
            else:
                self.buf.append(char)

    def _append_data(self, text: str) -> None:
        if not text or self.skip_stack:
            return
        if self.pre_depth > 0 and not self._in_cell:
            self._append_pre_text(text)
        else:
            self._append_normal_text(text)

    def _append_atom(self, text: str) -> None:
        """Append an inline marker such as ``[1]`` or ``[image: alt]``."""
        if self.buf and self.buf[-1] != " ":
            self.buf.append(" ")
        self.pending_space = False
        self.buf.append(text)

    # -- line / block output -------------------------------------------
    def _add_direct_line(self, text: str) -> None:
        if self.quote_depth > 0 and text:
            text = ("> " * self.quote_depth) + text
        self.lines.append(text)

    def _flush_line(self, *, force: bool = False) -> None:
        if self._in_cell:
            if self.buf:
                self.pending_space = True
            return
        if not self.buf and not force:
            return
        text = "".join(self.buf)
        self.buf = []
        self.pending_space = False
        if self.pre_depth > 0:
            line = text
        else:
            line = text.rstrip(" ")
        if line:
            if self.quote_depth > 0:
                line = ("> " * self.quote_depth) + line
            self.lines.append(line)
        else:
            self.lines.append("")

    def _blank_line(self) -> None:
        if self._in_cell:
            self.pending_space = True
            return
        self._flush_line()
        if self.lines and self.lines[-1] != "":
            self.lines.append("")

    def _ensure_block_start(self) -> None:
        if self._in_cell:
            self.pending_space = True
            return
        self._flush_line()
        if self.lines and self.lines[-1] != "":
            self.lines.append("")

    # -- parser callbacks ----------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {name.lower(): value for name, value in attrs}
        if self.skip_stack:
            if tag in _SKIP_TAGS:
                self.skip_stack.append(tag)
            return
        if tag in _SKIP_TAGS:
            self.skip_stack.append(tag)
            return

        if tag == "a":
            href = _clean_href(attr_map.get("href"))
            if href:
                self.links.append(href)
                self.anchor_stack.append(len(self.links))
            else:
                self.anchor_stack.append(None)
            return

        if tag == "img":
            alt = " ".join(str(attr_map.get("alt") or "").split())
            self._append_atom(f"[image: {alt}]" if alt else "[image]")
            return

        if self._in_cell:
            if tag == "br":
                self.pending_space = True
            elif tag in _BLOCK_TAGS or tag in (
                "blockquote",
                "li",
                "pre",
                "table",
                "tr",
                "td",
                "th",
                "ul",
                "ol",
            ):
                self.pending_space = True
            elif tag == "hr":
                self.pending_space = True
            return

        if tag == "br":
            if self.pre_depth > 0:
                self._flush_line(force=True)
            else:
                self._flush_line(force=True)
            return

        if tag == "hr":
            self._ensure_block_start()
            self._add_direct_line("---")
            self._blank_line()
            return

        if tag in _BLOCK_TAGS:
            self._ensure_block_start()
            return

        if tag == "blockquote":
            self._ensure_block_start()
            self.quote_depth += 1
            return

        if tag in ("ul", "ol"):
            nested = bool(self.list_stack)
            if nested:
                self._flush_line()
            else:
                self._ensure_block_start()
            self.list_stack.append(
                {"ordered": tag == "ol", "counter": 0}
            )
            return

        if tag == "li":
            if not self.list_stack:
                self.list_stack.append({"ordered": False, "counter": 0})
            self._flush_line()
            info = self.list_stack[-1]
            depth = len(self.list_stack)
            if info["ordered"]:
                info["counter"] += 1
                marker = f"{info['counter']}. "
            else:
                marker = "- "
            prefix = "  " * (depth - 1) + marker
            self.buf.append(prefix)
            self.pending_space = False
            return

        if tag == "pre":
            self._ensure_block_start()
            self.pre_depth += 1
            return

        if tag == "table":
            self._ensure_block_start()
            self.table_stack.append(
                {"rows": [], "cells": [], "in_row": False}
            )
            return

        if tag == "tr":
            if not self.table_stack:
                self.table_stack.append(
                    {"rows": [], "cells": [], "in_row": False}
                )
            self._flush_line()
            self.table_stack[-1]["cells"] = []
            self.table_stack[-1]["in_row"] = True
            return

        if tag in ("td", "th"):
            if not self.table_stack:
                self.table_stack.append(
                    {"rows": [], "cells": [], "in_row": False}
                )
            self._finish_cell()
            self.buf = []
            self.pending_space = False
            self._in_cell = True
            if not self.table_stack[-1]["in_row"]:
                self.table_stack[-1]["in_row"] = True
                self.table_stack[-1]["cells"] = []
            return

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        self.handle_starttag(tag, attrs)
        lower = tag.lower()
        if lower in _VOID_TAGS or lower in ("a", "br", "img", "hr"):
            self.handle_endtag(lower)
        elif lower not in _SKIP_TAGS:
            self.handle_endtag(lower)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self.skip_stack:
            if tag == self.skip_stack[-1]:
                self.skip_stack.pop()
            return
        if tag in _VOID_TAGS:
            return

        if tag == "a":
            number = self.anchor_stack.pop() if self.anchor_stack else None
            if number is not None:
                self._append_atom(f"[{number}]")
            return

        if self._in_cell:
            if tag in ("td", "th"):
                self._finish_cell()
            elif tag in ("table", "tr"):
                self._finish_cell()
            return

        if tag in _BLOCK_TAGS:
            self._blank_line()
            return

        if tag == "blockquote":
            self._flush_line()
            self.quote_depth = max(0, self.quote_depth - 1)
            self._blank_line()
            return

        if tag == "li":
            self._flush_line()
            return

        if tag in ("ul", "ol"):
            self._flush_line()
            if self.list_stack:
                self.list_stack.pop()
            if not self.list_stack:
                self._blank_line()
            return

        if tag == "pre":
            self._flush_line()
            self.pre_depth = max(0, self.pre_depth - 1)
            self._blank_line()
            return

        if tag in ("td", "th"):
            self._finish_cell()
            return

        if tag == "tr":
            self._finish_cell()
            if self.table_stack:
                state = self.table_stack[-1]
                cells = state["cells"]
                state["cells"] = []
                state["in_row"] = False
                if cells:
                    self._add_direct_line(" | ".join(cells).strip())
            return

        if tag == "table":
            self._finish_cell()
            if self.table_stack:
                state = self.table_stack.pop()
                cells = state.get("cells") or []
                if cells:
                    self._add_direct_line(" | ".join(cells).strip())
            self._blank_line()
            return

    def handle_data(self, data: str) -> None:
        self._append_data(data)

    def handle_entityref(self, name: str) -> None:
        if self.skip_stack:
            return
        self._append_data(html.unescape(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        if self.skip_stack:
            return
        self._append_data(html.unescape(f"&#{name};"))

    def handle_comment(self, data: str) -> None:
        # Comments are not article content.
        return

    def handle_decl(self, decl: str) -> None:
        return

    def handle_pi(self, data: str) -> None:
        return

    def unknown_decl(self, data: str) -> None:
        return

    # -- table helpers --------------------------------------------------
    def _finish_cell(self) -> None:
        if not self._in_cell:
            return
        cell_text = " ".join("".join(self.buf).split())
        self.buf = []
        self.pending_space = False
        self._in_cell = False
        if self.table_stack:
            self.table_stack[-1]["cells"].append(cell_text)

    # -- finalisation ---------------------------------------------------
    def finish_text(self) -> str:
        while True:
            before = (self.buf, self.pending_space)
            self._flush_line()
            if (self.buf, self.pending_space) == before:
                break
        while self.lines and self.lines[-1] == "":
            self.lines.pop()
        while self.lines and self.lines[0] == "":
            self.lines.pop(0)
        compact: list[str] = []
        for line in self.lines:
            if line == "" and compact and compact[-1] == "":
                continue
            compact.append(line)
        return "\n".join(compact)


class _LinkCollector(HTMLParser):
    """Collect anchor hrefs from HTML (used when an external renderer runs)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.skip_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self.skip_stack:
            if tag in _SKIP_TAGS:
                self.skip_stack.append(tag)
            return
        if tag in _SKIP_TAGS:
            self.skip_stack.append(tag)
            return
        if tag == "a":
            attr_map = {name.lower(): value for name, value in attrs}
            href = _clean_href(attr_map.get("href"))
            if href:
                self.links.append(href)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self.skip_stack and tag == self.skip_stack[-1]:
            self.skip_stack.pop()


def extract_links(html_text: str) -> tuple[str, ...]:
    """Return the anchor URLs in *html_text* in document order."""
    parser = _LinkCollector()
    try:
        parser.feed(str(html_text or ""))
        parser.close()
    except Exception:
        pass
    return tuple(parser.links)


def render_builtin(html_text: str) -> RenderedArticle:
    """Render *html_text* with the built-in, dependency-free renderer."""
    parser = _TextExtractor()
    try:
        parser.feed(str(html_text or ""))
        parser.close()
    except Exception:
        # HTMLParser is very tolerant; if it still surprises us, salvage the
        # text accumulated so far rather than failing the pager.
        pass
    text = parser.finish_text()
    links = tuple(parser.links)
    if links:
        if text:
            text += "\n\n"
        text += "Links:\n"
        text += "\n".join(
            f"[{index}] {url}" for index, url in enumerate(links, 1)
        )
    return RenderedArticle(text=text, links=links, renderer="builtin")


# Friendly alias matching the milestone wording.
render_html_builtin = render_builtin


def run_external_renderer(
    html_text: str,
    command: str,
    *,
    timeout: float = DEFAULT_RENDER_TIMEOUT,
    runner: Callable[..., Any] | None = None,
) -> str:
    """Run *command* with *html_text* on stdin and return its stdout.

    Raises :class:`ExternalRendererError` on a non-zero exit status and lets
    subprocess timeout/OS errors propagate; :func:`render_html` converts all
    failures into a built-in fallback with a recorded warning.
    """
    launcher = subprocess.run if runner is None else runner
    result = launcher(
        ["/bin/sh", "-c", command],
        input=str(html_text or ""),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    returncode = getattr(result, "returncode", 0)
    if returncode != 0:
        stderr = getattr(result, "stderr", "") or ""
        detail = " ".join(str(stderr).split())
        if detail:
            raise ExternalRendererError(
                f"exit status {returncode}: {detail}"
            )
        raise ExternalRendererError(f"exit status {returncode}")
    stdout = getattr(result, "stdout", "") or ""
    return str(stdout)


def render_html(
    html_text: str,
    *,
    html_renderer: str = "",
    timeout: float = DEFAULT_RENDER_TIMEOUT,
    runner: Callable[..., Any] | None = None,
) -> RenderedArticle:
    """Render *html_text*, honouring an optional external renderer command."""
    command = str(html_renderer or "").strip()
    if command:
        try:
            output = run_external_renderer(
                html_text, command, timeout=timeout, runner=runner
            )
        except Exception as exc:  # noqa: BLE001 - always fall back safely
            warning = (
                "external renderer failed "
                f"({_error_text(exc)}); using built-in renderer"
            )
            builtin = render_builtin(html_text)
            return RenderedArticle(
                text=builtin.text,
                links=builtin.links,
                renderer="builtin",
                warning=warning,
            )
        text = str(output).replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        return RenderedArticle(
            text=text,
            links=extract_links(html_text),
            renderer="external",
            warning="",
        )
    return render_builtin(html_text)
