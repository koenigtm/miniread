"""Live Miniflux integration tests (gated by environment variables).

Set ``MINIREAD_TEST_URL`` (for example ``http://eber/miniflux``) and
``MINIREAD_TEST_TOKEN`` to run these tests.  Without both variables the
whole module is skipped.

The only mutating test flips one unread entry to read and toggles its star,
verifies both through follow-up GETs, and restores the original status and
star value in a ``finally`` block.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from miniread.api import ApiError, Client, HttpError
from miniread.cache import Cache, rebuild_cache

pytestmark = pytest.mark.skipif(
    not (
        os.environ.get("MINIREAD_TEST_URL")
        and os.environ.get("MINIREAD_TEST_TOKEN")
    ),
    reason="MINIREAD_TEST_URL and MINIREAD_TEST_TOKEN are not set",
)


@pytest.fixture
def live_client() -> Client:
    url = os.environ.get("MINIREAD_TEST_URL", "")
    token = os.environ.get("MINIREAD_TEST_TOKEN", "")
    if not url or not token:
        pytest.skip("MINIREAD_TEST_URL and MINIREAD_TEST_TOKEN are not set")
    return Client(url, token, timeout=15.0)


def test_live_wrong_token_raises_http_error_401() -> None:
    base_url = os.environ.get("MINIREAD_TEST_URL", "")
    client = Client(base_url, "definitely-not-a-valid-token", timeout=10.0)

    with pytest.raises(HttpError) as excinfo:
        client.me()

    error = excinfo.value
    assert isinstance(error, ApiError)
    assert error.status == 401
    assert error.status_code == 401
    assert error.error_message == "access unauthorized"
    assert "401" in str(error)
    assert "access unauthorized" in str(error)


def test_live_read_only_api_surface(live_client: Client) -> None:
    me = live_client.me()
    assert isinstance(me, dict)
    assert isinstance(me["id"], int)
    assert isinstance(me["username"], str) and me["username"]

    categories = live_client.categories()
    assert isinstance(categories, list)
    assert categories
    for category in categories:
        assert isinstance(category["id"], int)
        assert isinstance(category["title"], str)

    with_counts = live_client.categories(include_counts=True)
    assert isinstance(with_counts, list)
    assert all("feed_count" in category for category in with_counts)
    assert all("total_unread" in category for category in with_counts)

    feeds = live_client.feeds()
    assert isinstance(feeds, list) and feeds
    for feed in feeds:
        assert isinstance(feed["id"], int)
        assert isinstance(feed["title"], str)
        assert isinstance(feed["category"], dict)

    first_feed = feeds[0]
    feed = live_client.feed(first_feed["id"])
    assert feed["id"] == first_feed["id"]

    counters = live_client.feed_counters()
    assert isinstance(counters["reads"], dict)
    assert isinstance(counters["unreads"], dict)

    category_feeds = live_client.category_feeds(first_feed["category"]["id"])
    assert isinstance(category_feeds, list)

    page = live_client.entries(
        status="unread",
        order="published_at",
        direction="desc",
        limit=2,
    )
    assert isinstance(page["total"], int)
    assert isinstance(page["entries"], list)
    assert len(page["entries"]) <= 2
    for entry in page["entries"]:
        assert entry["status"] == "unread"
        assert isinstance(entry["starred"], bool)

    if page["entries"]:
        entry = live_client.entry(page["entries"][0]["id"])
        assert entry["id"] == page["entries"][0]["id"]

    feed_page = live_client.feed_entries(first_feed["id"], limit=1)
    assert isinstance(feed_page["total"], int)
    assert len(feed_page["entries"]) <= 1

    category_id = first_feed["category"]["id"]
    category_page = live_client.category_entries(category_id, limit=1)
    assert isinstance(category_page["entries"], list)
    assert len(category_page["entries"]) <= 1

    opml = live_client.export_opml()
    assert "<opml" in opml
    assert "</opml>" in opml
    assert "<body" in opml


def test_checkpoint2_flip_read_and_star_verify_and_restore(
    live_client: Client,
) -> None:
    feeds = live_client.feeds()
    titles = [feed["title"] for feed in feeds]
    assert feeds, "live server should have at least one feed"
    # The documented live instance includes Ars Technica; do not require it
    # on other instances, but show the feed list is populated.
    assert any(title.strip() for title in titles)

    page = live_client.entries(
        status="unread",
        order="published_at",
        direction="desc",
        limit=5,
    )
    assert page["entries"], "live server should have at least one unread entry"
    target = page["entries"][0]
    entry_id = target["id"]

    original = live_client.entry(entry_id)
    original_status = original["status"]
    original_starred = original["starred"]

    try:
        # Flip status to read and verify with a follow-up GET.
        live_client.set_entries_status([entry_id], "read")
        after_read = live_client.entry(entry_id)
        assert after_read["status"] == "read"
        assert after_read["id"] == entry_id

        # Toggle starred state and verify the GET reflects both changes.
        live_client.toggle_bookmark(entry_id)
        after_star = live_client.entry(entry_id)
        assert after_star["status"] == "read"
        assert after_star["starred"] is (not original_starred)
    finally:
        # Restore exactly the original status and starred state.
        current = live_client.entry(entry_id)
        if current["starred"] != original_starred:
            live_client.toggle_bookmark(entry_id)
        current = live_client.entry(entry_id)
        if current["status"] != original_status:
            live_client.set_entries_status([entry_id], original_status)

    restored = live_client.entry(entry_id)
    assert restored["status"] == original_status
    assert restored["starred"] is original_starred


def test_live_rebuild_cache_matches_server(
    live_client: Client, tmp_path: Path
) -> None:
    with Cache(tmp_path / "cache.db") as cache:
        stats = rebuild_cache(live_client, cache, page_size=1000)
        categories = cache.categories()
        feeds = cache.feeds()
        entries = cache.entries()

        assert stats.categories == len(categories) > 0
        assert stats.feeds == len(feeds) > 0
        assert stats.entries == len(entries)
        assert all(entry["feed"]["id"] == entry["feed_id"] for entry in entries)
        assert all(entry["content"] is not None for entry in entries)

        counts = cache.unread_counts()
        unread_feed_ids = {
            entry["feed_id"] for entry in entries if entry["status"] == "unread"
        }
        assert counts.total == sum(
            1 for entry in entries if entry["status"] == "unread"
        )
        assert set(counts.feeds) == unread_feed_ids

        counters = live_client.feed_counters()
        server_unread = sum(
            int(value) for value in counters.get("unreads", {}).values()
        )
        assert counts.total == server_unread

        # Rebuild is idempotent.
        second = rebuild_cache(live_client, cache, page_size=1000)
        assert second == stats
        assert len(cache.categories()) == stats.categories
        assert len(cache.feeds()) == stats.feeds
        assert len(cache.entries()) == stats.entries
