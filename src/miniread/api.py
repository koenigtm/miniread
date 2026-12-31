"""Typed wrappers for the Miniflux REST API (v1).

The :class:`Client` holds the server base URL, API token and timeout and
delegates HTTP details to :class:`miniread.http.HttpClient`.  Responses are
returned as the dictionaries/lists produced by the server's JSON (typed with
:class:`TypedDict` aliases for clarity); successful empty responses return
``None``.

REST routes, query parameters, request bodies and response shapes match
Miniflux 2.3.x (see the reference tree's ``internal/api`` handlers).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, TypedDict

from .http import (
    ApiError,
    HttpClient,
    HttpError,
    NetworkError,
    TimeoutError,
    Transport,
)

# Keep the error types re-exported from miniread.api for convenience.
__all__ = [
    "ApiError",
    "Category",
    "Client",
    "Entry",
    "EntryContent",
    "EntryPage",
    "Feed",
    "FeedCounters",
    "FeedCreationResponse",
    "HttpError",
    "NetworkError",
    "Subscription",
    "TimeoutError",
    "User",
    "build_entry_query",
]


class User(TypedDict, total=False):
    id: int
    username: str
    is_admin: bool
    language: str
    timezone: str
    entry_sorting_direction: str
    entry_sorting_order: str
    entries_per_page: int
    categories_sorting_order: str
    mark_read_on_view: bool


class Category(TypedDict, total=False):
    id: int
    title: str
    user_id: int
    hide_globally: bool
    # Present when GET /v1/categories?counts=true is used.
    feed_count: int
    total_unread: int


class FeedIcon(TypedDict, total=False):
    feed_id: int
    icon_id: int
    external_icon_id: str


class Feed(TypedDict, total=False):
    id: int
    user_id: int
    feed_url: str
    site_url: str
    title: str
    description: str
    checked_at: str
    next_check_at: str
    parsing_error_message: str
    parsing_error_count: int
    disabled: bool
    category: Category
    icon: FeedIcon


class Enclosure(TypedDict, total=False):
    id: int
    user_id: int
    entry_id: int
    url: str
    mime_type: str
    size: int


class Entry(TypedDict, total=False):
    id: int
    user_id: int
    feed_id: int
    status: str
    hash: str
    title: str
    url: str
    comments_url: str
    published_at: str
    created_at: str
    changed_at: str
    content: str
    author: str
    share_code: str
    starred: bool
    reading_time: int
    enclosures: list[Enclosure]
    feed: Feed
    tags: list[str]


class EntryPage(TypedDict):
    total: int
    entries: list[Entry]


class EntryContent(TypedDict, total=False):
    content: str
    reading_time: int


class FeedCounters(TypedDict, total=False):
    reads: dict[str, int]
    unreads: dict[str, int]


class FeedCreationResponse(TypedDict):
    feed_id: int


class Subscription(TypedDict, total=False):
    title: str
    url: str
    type: str


# Entry list filters accepted by GET /v1/entries and its feed/category
# variants.  Miniflux splits ``status`` into repeatable query parameters and
# accepts ``read`` and ``unread`` values; starred, feed, category and date
# filters are separate parameters.
def build_entry_query(
    *,
    status: str | Sequence[str] | None = None,
    order: str | None = None,
    direction: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
    feed_id: int | None = None,
    category_id: int | None = None,
    starred: bool | None = None,
    search: str | None = None,
    before: int | None = None,
    after: int | None = None,
    before_entry_id: int | None = None,
    after_entry_id: int | None = None,
) -> list[tuple[str, str]]:
    """Build the query parameters for an entry list request.

    Returns an ordered list of ``(name, value)`` pairs suitable for
    :func:`miniread.http.encode_query` / :class:`HttpClient`.  ``None``
    values are omitted; string values are not pre-encoded (the HTTP layer
    percent-encodes them exactly once).  ``status`` may be a single value or
    an iterable of values and is emitted as repeated parameters.
    """
    params: list[tuple[str, str]] = []

    if status is not None:
        if isinstance(status, str):
            statuses: Sequence[str] = (status,)
        else:
            statuses = status
        for value in statuses:
            if value:
                params.append(("status", str(value)))

    if order is not None:
        params.append(("order", str(order)))
    if direction is not None:
        params.append(("direction", str(direction)))
    if limit is not None:
        params.append(("limit", str(int(limit))))
    if offset is not None:
        params.append(("offset", str(int(offset))))
    if feed_id is not None:
        params.append(("feed_id", str(int(feed_id))))
    if category_id is not None:
        params.append(("category_id", str(int(category_id))))
    if starred is not None:
        params.append(("starred", "true" if starred else "false"))
    if search is not None and search != "":
        params.append(("search", search))
    if before is not None:
        params.append(("before", str(int(before))))
    if after is not None:
        params.append(("after", str(int(after))))
    if before_entry_id is not None:
        params.append(("before_entry_id", str(int(before_entry_id))))
    if after_entry_id is not None:
        params.append(("after_entry_id", str(int(after_entry_id))))

    return params


def _changes(**values: Any) -> dict[str, Any]:
    """Drop keyword arguments left at ``None`` for partial update bodies."""
    return {key: value for key, value in values.items() if value is not None}


class Client:
    """Miniflux API v1 client bound to one server and API token."""

    def __init__(
        self,
        base_url: str,
        token: str = "",
        timeout: float = 15.0,
        *,
        transport: Transport | None = None,
    ) -> None:
        self.http = HttpClient(
            base_url,
            token,
            timeout,
            transport=transport,
        )
        self.base_url = self.http.base_url
        self.token = token
        self.timeout = self.http.timeout

    @classmethod
    def from_config(
        cls,
        config: Any,
        *,
        transport: Transport | None = None,
    ) -> Client:
        """Create a client from a :class:`miniread.config.Config` object."""
        server = config.server
        return cls(
            server.url,
            server.api_token,
            server.timeout,
            transport=transport,
        )

    # -- User -----------------------------------------------------------

    def me(self) -> User:
        """GET /v1/me."""
        return self.http.get_json("/v1/me")

    def mark_user_as_read(self, user_id: int) -> None:
        """PUT /v1/users/{userID}/mark-all-as-read."""
        return self.http.put_json(f"/v1/users/{user_id}/mark-all-as-read")

    # -- Categories -----------------------------------------------------

    def categories(self, *, include_counts: bool = False) -> list[Category]:
        """GET /v1/categories (``?counts=true`` adds feed/unread counts)."""
        query = {"counts": "true"} if include_counts else None
        return self.http.get_json("/v1/categories", query=query)

    def create_category(
        self,
        title: str,
        *,
        hide_globally: bool = False,
    ) -> Category:
        """POST /v1/categories."""
        return self.http.post_json(
            "/v1/categories",
            {"title": title, "hide_globally": hide_globally},
        )

    def update_category(
        self,
        category_id: int,
        *,
        title: str | None = None,
        hide_globally: bool | None = None,
    ) -> Category:
        """PUT /v1/categories/{categoryID}."""
        return self.http.put_json(
            f"/v1/categories/{category_id}",
            _changes(title=title, hide_globally=hide_globally),
        )

    def delete_category(self, category_id: int) -> None:
        """DELETE /v1/categories/{categoryID}."""
        return self.http.delete_json(f"/v1/categories/{category_id}")

    def mark_category_read(self, category_id: int) -> None:
        """PUT /v1/categories/{categoryID}/mark-all-as-read."""
        return self.http.put_json(
            f"/v1/categories/{category_id}/mark-all-as-read"
        )

    def refresh_category(self, category_id: int) -> None:
        """PUT /v1/categories/{categoryID}/refresh."""
        return self.http.put_json(f"/v1/categories/{category_id}/refresh")

    def category_feeds(self, category_id: int) -> list[Feed]:
        """GET /v1/categories/{categoryID}/feeds."""
        return self.http.get_json(f"/v1/categories/{category_id}/feeds")

    def category_entries(
        self,
        category_id: int,
        *,
        status: str | Sequence[str] | None = None,
        order: str | None = None,
        direction: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
        feed_id: int | None = None,
        starred: bool | None = None,
        search: str | None = None,
        before: int | None = None,
        after: int | None = None,
        before_entry_id: int | None = None,
        after_entry_id: int | None = None,
    ) -> EntryPage:
        """GET /v1/categories/{categoryID}/entries."""
        query = build_entry_query(
            status=status,
            order=order,
            direction=direction,
            limit=limit,
            offset=offset,
            feed_id=feed_id,
            starred=starred,
            search=search,
            before=before,
            after=after,
            before_entry_id=before_entry_id,
            after_entry_id=after_entry_id,
        )
        return self.http.get_json(
            f"/v1/categories/{category_id}/entries",
            query=query or None,
        )

    def category_entry(self, category_id: int, entry_id: int) -> Entry:
        """GET /v1/categories/{categoryID}/entries/{entryID}."""
        return self.http.get_json(
            f"/v1/categories/{category_id}/entries/{entry_id}"
        )

    # -- Feeds ----------------------------------------------------------

    def discover(self, url: str) -> list[Subscription]:
        """POST /v1/discover — find feed subscriptions for a URL/site."""
        return self.http.post_json("/v1/discover", {"url": url})

    def discover_subscriptions(self, url: str) -> list[Subscription]:
        """Alias for :meth:`discover` (Miniflux ``POST /v1/discover``)."""
        return self.discover(url)

    def feeds(self) -> list[Feed]:
        """GET /v1/feeds."""
        return self.http.get_json("/v1/feeds")

    def feed(self, feed_id: int) -> Feed:
        """GET /v1/feeds/{feedID}."""
        return self.http.get_json(f"/v1/feeds/{feed_id}")

    def create_feed(
        self,
        feed_url: str,
        *,
        category_id: int | None = None,
        **options: Any,
    ) -> FeedCreationResponse:
        """POST /v1/feeds.

        ``options`` may carry any additional fields from Miniflux's
        ``FeedCreationRequest`` (for example ``user_agent`` or ``crawler``).
        """
        body: dict[str, Any] = {"feed_url": feed_url}
        if category_id is not None:
            body["category_id"] = category_id
        body.update(options)
        return self.http.post_json("/v1/feeds", body)

    def update_feed(self, feed_id: int, **changes: Any) -> Feed:
        """PUT /v1/feeds/{feedID} with partial feed fields.

        Common fields are ``title``, ``category_id``, ``feed_url``,
        ``site_url`` and the various rules/options accepted by Miniflux.
        ``None`` values are omitted.
        """
        body = _changes(**changes)
        return self.http.put_json(f"/v1/feeds/{feed_id}", body)

    def delete_feed(self, feed_id: int) -> None:
        """DELETE /v1/feeds/{feedID}."""
        return self.http.delete_json(f"/v1/feeds/{feed_id}")

    def feed_counters(self) -> FeedCounters:
        """GET /v1/feeds/counters."""
        return self.http.get_json("/v1/feeds/counters")

    def refresh_feed(self, feed_id: int) -> None:
        """PUT /v1/feeds/{feedID}/refresh."""
        return self.http.put_json(f"/v1/feeds/{feed_id}/refresh")

    def refresh_all_feeds(self) -> None:
        """PUT /v1/feeds/refresh."""
        return self.http.put_json("/v1/feeds/refresh")

    def mark_feed_read(self, feed_id: int) -> None:
        """PUT /v1/feeds/{feedID}/mark-all-as-read."""
        return self.http.put_json(f"/v1/feeds/{feed_id}/mark-all-as-read")

    def feed_entries(
        self,
        feed_id: int,
        *,
        status: str | Sequence[str] | None = None,
        order: str | None = None,
        direction: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
        category_id: int | None = None,
        starred: bool | None = None,
        search: str | None = None,
        before: int | None = None,
        after: int | None = None,
        before_entry_id: int | None = None,
        after_entry_id: int | None = None,
    ) -> EntryPage:
        """GET /v1/feeds/{feedID}/entries."""
        query = build_entry_query(
            status=status,
            order=order,
            direction=direction,
            limit=limit,
            offset=offset,
            category_id=category_id,
            starred=starred,
            search=search,
            before=before,
            after=after,
            before_entry_id=before_entry_id,
            after_entry_id=after_entry_id,
        )
        return self.http.get_json(
            f"/v1/feeds/{feed_id}/entries",
            query=query or None,
        )

    def feed_entry(self, feed_id: int, entry_id: int) -> Entry:
        """GET /v1/feeds/{feedID}/entries/{entryID}."""
        return self.http.get_json(
            f"/v1/feeds/{feed_id}/entries/{entry_id}"
        )

    # -- Entries --------------------------------------------------------

    def entries(
        self,
        *,
        status: str | Sequence[str] | None = None,
        order: str | None = None,
        direction: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
        feed_id: int | None = None,
        category_id: int | None = None,
        starred: bool | None = None,
        search: str | None = None,
        before: int | None = None,
        after: int | None = None,
        before_entry_id: int | None = None,
        after_entry_id: int | None = None,
    ) -> EntryPage:
        """GET /v1/entries with the supported server-side filters."""
        query = build_entry_query(
            status=status,
            order=order,
            direction=direction,
            limit=limit,
            offset=offset,
            feed_id=feed_id,
            category_id=category_id,
            starred=starred,
            search=search,
            before=before,
            after=after,
            before_entry_id=before_entry_id,
            after_entry_id=after_entry_id,
        )
        return self.http.get_json("/v1/entries", query=query or None)

    def entry(self, entry_id: int) -> Entry:
        """GET /v1/entries/{entryID}."""
        return self.http.get_json(f"/v1/entries/{entry_id}")

    def set_entries_status(
        self,
        entry_ids: Sequence[int],
        status: str,
    ) -> None:
        """PUT /v1/entries — batch update the status of entries."""
        return self.http.put_json(
            "/v1/entries",
            {
                "entry_ids": [int(entry_id) for entry_id in entry_ids],
                "status": status,
            },
        )

    def update_entry(
        self,
        entry_id: int,
        *,
        title: str | None = None,
        content: str | None = None,
    ) -> Entry:
        """PUT /v1/entries/{entryID}."""
        return self.http.put_json(
            f"/v1/entries/{entry_id}",
            _changes(title=title, content=content),
        )

    def toggle_bookmark(self, entry_id: int) -> None:
        """PUT /v1/entries/{entryID}/bookmark — toggle starred state."""
        return self.http.put_json(f"/v1/entries/{entry_id}/bookmark")

    def toggle_starred(self, entry_id: int) -> None:
        """PUT /v1/entries/{entryID}/star — toggle starred state."""
        return self.http.put_json(f"/v1/entries/{entry_id}/star")

    def save_entry(self, entry_id: int) -> None:
        """POST /v1/entries/{entryID}/save (third-party integration)."""
        return self.http.post_json(f"/v1/entries/{entry_id}/save")

    def fetch_content(
        self,
        entry_id: int,
        *,
        update_content: bool = False,
    ) -> EntryContent:
        """GET /v1/entries/{entryID}/fetch-content."""
        query = {"update_content": "true"} if update_content else None
        return self.http.get_json(
            f"/v1/entries/{entry_id}/fetch-content",
            query=query,
        )

    # -- Export / Import ------------------------------------------------

    def export_opml(self) -> str:
        """GET /v1/export — raw OPML XML document."""
        return self.http.get_text("/v1/export")

    def import_opml(self, xml: str | bytes) -> Any:
        """POST /v1/import — upload an OPML subscription document."""
        return self.http.post_raw_json(
            "/v1/import",
            xml,
            content_type="text/xml; charset=utf-8",
        )
