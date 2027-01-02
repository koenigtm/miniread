"""Shared sorting semantics and feed ordering for list screens.

Both the entry list and the feed list expose the same ``o``/``S``/``:sort``
rules: cycling the sort order selects that order's natural default
direction, ``S`` reverses only the direction, and ``:sort ORDER DIR`` uses
an explicit direction (or the order's default when omitted).  Feed
ordering is shared by the feed list and the next/previous-feed navigation
on the entry list and article pager.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Sequence

__all__ = [
    "ENTRY_SORT_DEFAULT_DIRECTION",
    "ENTRY_SORT_ORDERS",
    "FEED_SORT_DEFAULT_DIRECTION",
    "FEED_SORT_ORDERS",
    "category_sort_key",
    "default_sort_direction",
    "feed_sort_key",
    "ordered_feeds",
    "parse_sort_args",
    "resolve_sort_order",
    "sort_categories",
    "sort_feeds",
]

ENTRY_SORT_ORDERS = ("published_at", "updated_at", "title", "unread")
FEED_SORT_ORDERS = ("title", "unread", "checked_at")

ENTRY_SORT_DEFAULT_DIRECTION = {
    "published_at": "desc",
    "updated_at": "desc",
    "title": "asc",
    "unread": "desc",
}
FEED_SORT_DEFAULT_DIRECTION = {
    "title": "asc",
    "unread": "desc",
    "checked_at": "desc",
}

_ENTRY_SORT_ALIASES = {
    "published_at": "published_at",
    "published": "published_at",
    "updated_at": "updated_at",
    "updated": "updated_at",
    "changed_at": "updated_at",
    "changed": "updated_at",
    "title": "title",
    "name": "title",
    "feed": "title",
    "unread": "unread",
}
_FEED_SORT_ALIASES = {
    "title": "title",
    "name": "title",
    "feed": "title",
    "unread": "unread",
    "checked_at": "checked_at",
    "checked": "checked_at",
    "age": "checked_at",
    "updated_at": "checked_at",
    "updated": "checked_at",
}

_DIRECTIONS = ("asc", "desc")


def _as_int(value: object, default: int = 0) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def resolve_sort_order(kind: str, raw: str) -> str | None:
    """Resolve a user-facing sort name/alias for ``"entry"`` or ``"feed"``."""
    text = str(raw).strip().lower()
    aliases = _ENTRY_SORT_ALIASES if kind == "entry" else _FEED_SORT_ALIASES
    return aliases.get(text)


def default_sort_direction(kind: str, order: str) -> str:
    defaults = (
        ENTRY_SORT_DEFAULT_DIRECTION
        if kind == "entry"
        else FEED_SORT_DEFAULT_DIRECTION
    )
    return defaults.get(order, "asc")


def parse_sort_args(kind: str, args: str) -> tuple[str, str]:
    """Parse ``ORDER [asc|desc]`` for a screen.

    When the direction is omitted the order's natural default direction is
    used.  Raises :class:`ValueError` with a short message for the caller
    to prefix with ``sort:``.
    """
    parts = str(args).split()
    if not parts:
        raise ValueError("expected ORDER [asc|desc]")
    order = resolve_sort_order(kind, parts[0])
    if order is None:
        raise ValueError(f"invalid order {parts[0]!r}")
    direction = (
        parts[1].strip().lower()
        if len(parts) > 1
        else default_sort_direction(kind, order)
    )
    if direction not in _DIRECTIONS:
        raise ValueError(f"invalid direction {parts[1]!r}")
    return order, direction


def _parse_timestamp(value: object) -> datetime:
    text = str(value or "").strip()
    if text:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            parsed = None
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
    return datetime.min.replace(tzinfo=timezone.utc)


def feed_sort_key(
    feed: dict[str, Any],
    order: str,
    feed_unread: dict[int, int] | None = None,
) -> Any:
    """Sort key for one feed under a feed-list sort order."""
    title = str(feed.get("title") or "").casefold()
    feed_id = _as_int(feed.get("id"), 0)
    unreads = feed_unread or {}
    if order == "unread":
        return (int(unreads.get(feed_id, 0)), title, feed_id)
    if order == "checked_at":
        return (_parse_timestamp(feed.get("checked_at")), title, feed_id)
    return (title, feed_id)


def _feed_category_id(feed: dict[str, Any]) -> Any:
    nested = feed.get("category")
    if isinstance(nested, dict):
        return nested.get("id")
    return feed.get("category_id")


def category_sort_key(
    category: dict[str, Any],
    order: str,
    category_feeds: Sequence[dict[str, Any]] | None = None,
    feed_unread: dict[int, int] | None = None,
) -> Any:
    """Sort key for one category under a feed-list sort order.

    ``unread`` aggregates the unread counts of the category's feeds, and
    ``checked_at`` uses the most recent refresh time among its feeds.
    """
    title = str(category.get("title") or "").casefold()
    category_id = _as_int(category.get("id"), 0)
    feeds = category_feeds or ()
    if order == "unread":
        unreads = feed_unread or {}
        unread = sum(
            int(unreads.get(_as_int(feed.get("id"), 0), 0))
            for feed in feeds
        )
        return (unread, title, category_id)
    if order == "checked_at":
        timestamps = [
            _parse_timestamp(feed.get("checked_at")) for feed in feeds
        ]
        if not timestamps:
            timestamps = [_parse_timestamp(category.get("checked_at"))]
        return (max(timestamps), title, category_id)
    return (title, category_id)


def sort_feeds(
    feeds: Sequence[dict[str, Any]],
    feed_unread: dict[int, int] | None,
    order: str,
    direction: str,
) -> list[dict[str, Any]]:
    """Return *feeds* sorted by the feed-list key and direction."""
    return sorted(
        (dict(feed) for feed in feeds),
        key=lambda feed: feed_sort_key(feed, order, feed_unread),
        reverse=(direction == "desc"),
    )


def sort_categories(
    categories: Sequence[dict[str, Any]],
    feeds: Sequence[dict[str, Any]],
    feed_unread: dict[int, int] | None,
    order: str,
    direction: str,
) -> list[dict[str, Any]]:
    """Return *categories* sorted by the feed-list order and direction."""
    grouped: dict[Any, list[dict[str, Any]]] = {}
    for raw in feeds:
        if not isinstance(raw, dict):
            continue
        feed = dict(raw)
        grouped.setdefault(_feed_category_id(feed), []).append(feed)
    return sorted(
        (
            dict(category)
            for category in categories
            if isinstance(category, dict)
        ),
        key=lambda category: category_sort_key(
            category,
            order,
            grouped.get(category.get("id"), ()),
            feed_unread,
        ),
        reverse=(direction == "desc"),
    )


def ordered_feeds(
    feeds: Sequence[dict[str, Any]],
    feed_unread: dict[int, int] | None,
    order: str,
    direction: str,
) -> list[dict[str, Any]]:
    """Order feeds the way the feed list presents them.

    Categories and the feeds within them both follow ``order`` and
    ``direction`` (using category aggregates for unread/checked_at).
    Used by next/previous-feed navigation so it matches the visible
    feed-list order.
    """
    groups: dict[Any, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    for raw in feeds:
        if not isinstance(raw, dict):
            continue
        feed = dict(raw)
        category_id = _feed_category_id(feed)
        nested = feed.get("category")
        category_title = (
            str(nested.get("title") or "")
            if isinstance(nested, dict)
            else ""
        )
        if category_id not in groups:
            category = {"id": category_id, "title": category_title}
            groups[category_id] = (category, [])
        category, bucket = groups[category_id]
        if not category["title"] and category_title:
            category["title"] = category_title
        bucket.append(feed)
    ordered: list[dict[str, Any]] = []
    for _category, bucket in sorted(
        groups.values(),
        key=lambda item: category_sort_key(
            item[0], order, item[1], feed_unread
        ),
        reverse=(direction == "desc"),
    ):
        ordered.extend(sort_feeds(bucket, feed_unread, order, direction))
    return ordered
