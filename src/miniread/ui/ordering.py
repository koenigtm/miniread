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
    "default_sort_direction",
    "feed_sort_key",
    "ordered_feeds",
    "parse_sort_args",
    "resolve_sort_order",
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


def ordered_feeds(
    feeds: Sequence[dict[str, Any]],
    feed_unread: dict[int, int] | None,
    order: str,
    direction: str,
) -> list[dict[str, Any]]:
    """Order feeds the way the feed list presents them.

    Categories are ordered by title ascending; within each category feeds
    follow ``order`` and ``direction``.  Used by next/previous-feed
    navigation so it matches the visible feed-list order.
    """
    groups: dict[Any, tuple[str, int, list[dict[str, Any]]]] = {}
    for raw in feeds:
        if not isinstance(raw, dict):
            continue
        feed = dict(raw)
        nested = feed.get("category")
        if isinstance(nested, dict):
            category_id = nested.get("id")
            category_title = str(nested.get("title") or "")
        else:
            category_id = feed.get("category_id")
            category_title = ""
        key = category_id
        if key not in groups:
            groups[key] = (category_title, _as_int(category_id, 0), [])
        title, id_num, bucket = groups[key]
        if not title and category_title:
            title = category_title
        bucket.append(feed)
        groups[key] = (title, id_num, bucket)
    ordered: list[dict[str, Any]] = []
    for title, _id_num, bucket in sorted(
        groups.values(), key=lambda item: (item[0].casefold(), item[1])
    ):
        ordered.extend(sort_feeds(bucket, feed_unread, order, direction))
    return ordered
