"""Unit tests for the disposable SQLite cache (M3)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from miniread.cache import (
    SCHEMA_VERSION,
    Cache,
    CacheError,
    PendingWrite,
    cache_clear,
    cache_forget_category,
    cache_forget_feed,
    cache_unread_counts,
    default_cache_path,
    rebuild_cache,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def make_cache(tmp_path: Path) -> Cache:
    return Cache(tmp_path / "cache.db")


def seed(cache: Cache) -> None:
    cache.store_categories(load_fixture("categories.json"))
    cache.store_feeds(load_fixture("feeds.json"))
    cache.store_entry_page(load_fixture("entries.json"))


def test_schema_version_and_wal_mode(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    cache = Cache(path)
    cache.close()

    conn = sqlite3.connect(path)
    try:
        version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        assert version == SCHEMA_VERSION == 1
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert journal_mode.lower() == "wal"
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"schema_version", "categories", "feeds", "entries", "pending_writes"} <= tables
    finally:
        conn.close()


def test_in_memory_cache_works() -> None:
    with Cache(":memory:") as cache:
        cache.store_categories([{"id": 1, "title": "All"}])
        assert [category["title"] for category in cache.categories()] == ["All"]
        assert cache.entries() == []


def test_category_feed_entry_round_trip(tmp_path: Path) -> None:
    cache = make_cache(tmp_path)
    try:
        seed(cache)

        categories = cache.categories()
        assert [category["title"] for category in categories] == ["All", "Reading"]
        assert categories[0] == {
            "id": 1,
            "title": "All",
            "user_id": 7,
            "hide_globally": False,
        }

        feeds = cache.feeds()
        assert [feed["id"] for feed in feeds] == [12, 11]
        assert {feed["id"]: feed["title"] for feed in feeds} == {
            11: "Example Feed",
            12: "Another Feed",
        }
        feed = cache.feed(11)
        assert feed is not None
        assert feed["category"]["id"] == 1
        assert feed["description"] == "Representative fixture feed."
        assert feed["parsing_error_count"] == 0
        assert cache.feed(999) is None

        assert [feed["id"] for feed in cache.feeds(category_id=1)] == [11]

        entry = cache.entry(101)
        assert entry is not None
        assert entry["id"] == 101
        assert entry["status"] == "unread"
        assert entry["starred"] is False
        assert entry["title"] == "Example entry one"
        assert "<p>Hello" in entry["content"]
        assert entry["feed"]["title"] == "Example Feed"
        assert entry["feed"]["category"]["id"] == 1
        assert entry["enclosures"] == []
        assert entry["tags"] == []

        starred_entry = cache.entry(102)
        assert starred_entry is not None
        assert starred_entry["status"] == "read"
        assert starred_entry["starred"] is True
        assert starred_entry["tags"] == ["fixture"]
        assert cache.entry(999) is None

        page = cache.entry_page()
        assert page["total"] == 2
        assert {item["id"] for item in page["entries"]} == {101, 102}
    finally:
        cache.close()


def test_store_entry_upserts_merge_fields(tmp_path: Path) -> None:
    cache = make_cache(tmp_path)
    try:
        cache.store_feeds(load_fixture("feeds.json"))
        cache.store_entry_page(load_fixture("entries.json"))

        # A partial feed update must not clobber fields omitted from the dict.
        cache.store_feed({"id": 11, "title": "Renamed Feed"})
        feed = cache.feed(11)
        assert feed is not None
        assert feed["title"] == "Renamed Feed"
        assert feed["description"] == "Representative fixture feed."
        assert feed["category"]["id"] == 1

        # Re-storing an entry updates flags without duplicating or losing body.
        cache.store_entry(
            {
                "id": 101,
                "feed_id": 11,
                "status": "read",
                "starred": True,
            }
        )
        entry = cache.entry(101)
        assert entry is not None
        assert entry["status"] == "read"
        assert entry["starred"] is True
        assert entry["title"] == "Example entry one"
        assert "<p>Hello" in entry["content"]
        assert len(cache.entries()) == 2

        updated = cache.update_entry_content(
            101, "<p>Scraped body.</p>", reading_time=3
        )
        assert updated is not None
        assert updated["content"] == "<p>Scraped body.</p>"
        assert updated["reading_time"] == 3
        assert cache.update_entry_content(999, "x") is None
    finally:
        cache.close()


def test_entry_filters_ordering_pagination_and_search(tmp_path: Path) -> None:
    cache = make_cache(tmp_path)
    try:
        seed(cache)
        cache.store_entries(
            [
                {
                    "id": 103,
                    "user_id": 7,
                    "feed_id": 12,
                    "status": "unread",
                    "title": "Third title",
                    "url": "https://example.net/3",
                    "published_at": "2026-12-19T10:00:00Z",
                    "changed_at": "2026-12-19T10:00:00Z",
                    "content": "<p>Third body 100%</p>",
                    "starred": False,
                }
            ]
        )

        assert [entry["id"] for entry in cache.entries(status="unread", order="published_at", direction="desc")] == [103, 101]
        assert [entry["id"] for entry in cache.entries(status=("read",))] == [102]
        assert [entry["id"] for entry in cache.entries(status=["read", "unread"], order="title", direction="asc")] == [101, 102, 103]
        assert [entry["id"] for entry in cache.entries(feed_id=11)] == [101]
        assert [entry["id"] for entry in cache.entries(category_id=2, order="id", direction="asc")] == [102, 103]
        assert [entry["id"] for entry in cache.entries(starred=True)] == [102]
        assert [entry["id"] for entry in cache.entries(starred=False, order="id", direction="asc")] == [101, 103]

        # Search matches title, URL and content; LIKE wildcards are escaped.
        assert [entry["id"] for entry in cache.entries(search="Third title")] == [103]
        assert [entry["id"] for entry in cache.entries(search="example.org")] == [102]
        assert [entry["id"] for entry in cache.entries(search="Second fixture")] == [102]
        assert [entry["id"] for entry in cache.entries(search="100%")] == [103]
        assert cache.entries(search="_") == []  # literal underscore, not wildcard

        # unread order keeps unread entries first even in asc/desc.
        assert [entry["id"] for entry in cache.entries(order="unread", direction="desc")] == [103, 101, 102]
        assert [entry["id"] for entry in cache.entries(order="updated_at", direction="desc")] == [103, 101, 102]

        assert [entry["id"] for entry in cache.entries(order="id", direction="asc", limit=2)] == [101, 102]
        assert [entry["id"] for entry in cache.entries(order="id", direction="asc", limit=2, offset=2)] == [103]
        assert [entry["id"] for entry in cache.entries(order="id", direction="asc", offset=1)] == [102, 103]

        page = cache.entry_page(order="id", direction="asc", limit=1)
        assert page["total"] == 3
        assert [entry["id"] for entry in page["entries"]] == [101]

        with pytest.raises(CacheError):
            cache.entries(order="bogus")
        with pytest.raises(CacheError):
            cache.entries(direction="sideways")
        with pytest.raises(CacheError):
            cache.entries(limit=-1)
    finally:
        cache.close()


def test_unread_counts_and_optimistic_updates(tmp_path: Path) -> None:
    cache = make_cache(tmp_path)
    try:
        seed(cache)

        counts = cache.unread_counts()
        assert counts.total == 1
        assert counts.feeds == {11: 1}
        assert counts.categories == {1: 1}
        assert cache_unread_counts(cache) == counts

        # Marking read updates the cache immediately and queues a write.
        updated = cache.set_entry_read(101, True)
        assert updated is not None
        assert updated["status"] == "read"
        assert cache.unread_counts().total == 0
        pending = cache.pending_list()
        assert len(pending) == 1
        assert pending[0].entry_id == 101
        assert pending[0].kind == "status"
        assert pending[0].value == "read"
        assert pending[0].desired_status == "read"

        # Starring is optimistic and coalesces with existing star queue.
        starred = cache.set_entry_starred(101, True)
        assert starred is not None and starred["starred"] is True
        assert cache.pending_count() == 2

        # A server refresh overwrites flags, but unsynced optimistic state wins.
        cache.store_entries(load_fixture("entries.json")["entries"])
        refreshed = cache.entry(101)
        assert refreshed is not None
        assert refreshed["status"] == "read"
        assert refreshed["starred"] is True

        # Once the write is marked synced, a fresh server read sticks.
        for item in cache.pending_list():
            assert cache.pending_mark_synced(item.id)
        cache.store_entries(load_fixture("entries.json")["entries"])
        reverted = cache.entry(101)
        assert reverted is not None
        assert reverted["status"] == "unread"
        assert reverted["starred"] is False

        # Bulk status update (catch-up) reports changed rows and queues writes.
        changed = cache.set_entries_status([101, 102], "read")
        assert changed == 1
        assert cache.entry(102)["status"] == "read"  # was already read
        queued = cache.pending_list()
        assert {item.entry_id for item in queued} == {101}
        assert queued[0].value == "read"

        # queue=False mutates locally without creating pending writes.
        cache.pending_clear()
        cache.set_entry_starred(102, False, queue=False)
        assert cache.entry(102)["starred"] is False
        assert cache.pending_count() == 0
    finally:
        cache.close()


def test_pending_queue_lifecycle(tmp_path: Path) -> None:
    cache = make_cache(tmp_path)
    try:
        seed(cache)

        first = cache.pending_add(101, "status", "read")
        second = cache.pending_add(101, "starred", True)
        assert isinstance(first, int) and first != second

        listed = cache.pending_list()
        assert [item.kind for item in listed] == ["status", "starred"]
        assert all(isinstance(item, PendingWrite) for item in listed)
        assert listed[0].desired_status == "read"
        assert listed[1].desired_starred is True

        # Same (entry, kind) coalesces and returns the same row id.
        coalesced = cache.pending_add(101, "status", "unread")
        assert coalesced == first
        assert [item.value for item in cache.pending_list(entry_id=101, kind="status")] == ["unread"]
        assert cache.pending_count() == 2

        pending_second = cache.pending_get(second)
        assert pending_second is not None
        assert pending_second.value == "1"
        assert cache.pending_mark_error(second, "network down")
        errored = cache.pending_get(second)
        assert errored is not None
        assert errored.attempts == 1
        assert errored.last_error == "network down"

        assert cache.pending_mark_synced(second)
        assert cache.pending_count() == 1
        assert cache.pending_count(include_synced=True) == 2
        assert [item.id for item in cache.pending_list()] == [first]
        assert {item.id for item in cache.pending_list(include_synced=True)} == {first, second}

        # A new write on a synced row resets it to pending.
        assert cache.pending_add(101, "starred", False) == second
        reset = cache.pending_get(second)
        assert reset is not None
        assert reset.pending is True
        assert reset.attempts == 0

        assert cache.pending_remove(first)
        assert not cache.pending_remove(first)
        assert cache.pending_get(first) is None

        cache.pending_clear()
        assert cache.pending_count(include_synced=True) == 0
        assert cache.pending_list(include_synced=True) == []

        with pytest.raises(CacheError):
            cache.pending_add(101, "", "x")
    finally:
        cache.close()


def test_clear_removes_data_and_pending_but_keeps_schema(tmp_path: Path) -> None:
    cache = make_cache(tmp_path)
    try:
        seed(cache)
        cache.set_entry_read(101, True)
        assert cache.pending_count() == 1

        cache_clear(cache)
        assert cache.categories() == []
        assert cache.feeds() == []
        assert cache.entries() == []
        assert cache.pending_count(include_synced=True) == 0
        assert cache.unread_counts().total == 0
        assert cache.schema_version == SCHEMA_VERSION

        seed(cache)
        assert len(cache.entries()) == 2
    finally:
        cache.close()


def test_outdated_schema_version_recreates_cache(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
        conn.execute("INSERT INTO schema_version VALUES (0)")
        conn.execute("CREATE TABLE legacy_data (value TEXT)")
        conn.execute("INSERT INTO legacy_data VALUES ('old')")
        conn.commit()
    finally:
        conn.close()

    cache = Cache(path)
    try:
        assert cache.schema_version == SCHEMA_VERSION
        assert cache.categories() == []
        cache.store_categories([{"id": 1, "title": "Fresh"}])
        assert cache.categories()[0]["title"] == "Fresh"
    finally:
        cache.close()

    conn = sqlite3.connect(path)
    try:
        version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        assert version == SCHEMA_VERSION
        legacy = conn.execute(
            "SELECT name FROM sqlite_master WHERE name='legacy_data'"
        ).fetchone()
        assert legacy is None
        assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1
    finally:
        conn.close()


def test_missing_schema_version_and_corrupt_file_are_recreated(tmp_path: Path) -> None:
    # Existing tables without schema_version: treated as outdated.
    path = tmp_path / "no-version.db"
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE categories (id INTEGER PRIMARY KEY, title TEXT)")
        conn.execute("INSERT INTO categories VALUES (1, 'Legacy')")
        conn.commit()
    finally:
        conn.close()

    cache = Cache(path)
    try:
        assert cache.categories() == []
        cache.store_categories([{"id": 2, "title": "New"}])
        assert cache.categories()[0]["title"] == "New"
    finally:
        cache.close()

    # Corrupt file: disposable cache is replaced.
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"this is not a sqlite database")
    cache = Cache(corrupt)
    try:
        cache.store_categories([{"id": 3, "title": "Recovered"}])
        assert cache.categories()[0]["title"] == "Recovered"
    finally:
        cache.close()


class FakeApiClient:
    def __init__(self) -> None:
        self.categories_data = load_fixture("categories.json")
        self.feeds_data = load_fixture("feeds.json")
        self.entries_data = load_fixture("entries.json")["entries"] + [
            {
                "id": 103,
                "feed_id": 11,
                "status": "read",
                "title": "Third",
                "url": "https://example.net/3",
                "published_at": "2026-12-19T10:00:00Z",
                "content": "<p>Third</p>",
                "starred": False,
                "feed": {"id": 11, "title": "Example Feed", "category": {"id": 1, "title": "All"}},
            },
            {
                "id": 104,
                "feed_id": 12,
                "status": "unread",
                "title": "Fourth",
                "url": "https://example.org/4",
                "published_at": "2026-12-19T11:00:00Z",
                "content": "<p>Fourth</p>",
                "starred": False,
                "feed": {"id": 12, "title": "Another Feed", "category": {"id": 2, "title": "Reading"}},
            },
            {
                "id": 105,
                "feed_id": 12,
                "status": "unread",
                "title": "Fifth",
                "url": "https://example.org/5",
                "published_at": "2026-12-19T12:00:00Z",
                "content": "<p>Fifth</p>",
                "starred": False,
                "feed": {"id": 12, "title": "Another Feed", "category": {"id": 2, "title": "Reading"}},
            },
        ]
        self.entry_calls: list[dict[str, Any]] = []

    def categories(self) -> list[dict[str, Any]]:
        return self.categories_data

    def feeds(self) -> list[dict[str, Any]]:
        return self.feeds_data

    def entries(self, **kwargs: Any) -> dict[str, Any]:
        self.entry_calls.append(dict(kwargs))
        limit = int(kwargs.get("limit", 100))
        offset = int(kwargs.get("offset", 0))
        if limit < 1:
            raise AssertionError("limit must be >= 1")
        page = self.entries_data[offset : offset + limit]
        return {"total": len(self.entries_data), "entries": page}


def test_rebuild_cache_is_idempotent_and_paginates(tmp_path: Path) -> None:
    client = FakeApiClient()
    cache = make_cache(tmp_path)
    try:
        cache.store_entries(load_fixture("entries.json")["entries"])
        cache.set_entry_read(101, True)
        assert cache.pending_count() == 1

        stats = rebuild_cache(client, cache, page_size=2)
        assert stats.categories == 2
        assert stats.feeds == 2
        assert stats.entries == 5
        assert [call["offset"] for call in client.entry_calls] == [0, 2, 4]
        assert all(call["limit"] == 2 for call in client.entry_calls)
        assert all(call["status"] == ("read", "unread") for call in client.entry_calls)
        assert cache.pending_count() == 0

        assert len(cache.categories()) == 2
        assert len(cache.feeds()) == 2
        assert len(cache.entries()) == 5
        assert cache.unread_counts().total == 3

        # A second rebuild wipes and refills without duplicating rows.
        stats_again = rebuild_cache(client, cache, page_size=2)
        assert stats_again == stats
        assert len(cache.categories()) == 2
        assert len(cache.feeds()) == 2
        assert len(cache.entries()) == 5
        assert cache.unread_counts().total == 3
    finally:
        cache.close()


def test_rebuild_cache_validates_responses(tmp_path: Path) -> None:
    class BadClient:
        def categories(self) -> Any:
            return {"not": "a list"}

        def feeds(self) -> Any:
            return []

        def entries(self, **kwargs: Any) -> Any:
            return {"entries": []}

    cache = make_cache(tmp_path)
    try:
        with pytest.raises(CacheError):
            rebuild_cache(BadClient(), cache)
        with pytest.raises(CacheError):
            rebuild_cache(FakeApiClient(), cache, page_size=0)
    finally:
        cache.close()


def test_forget_feed_removes_feed_entries_and_pending_writes(tmp_path: Path) -> None:
    cache = make_cache(tmp_path)
    try:
        seed(cache)
        cache.pending_add(101, "status", "read")
        cache.pending_add(102, "starred", True)

        assert cache.feed(11) is not None
        assert cache.forget_feed(11) is True
        assert cache.forget_feed(11) is False
        assert cache.feed(11) is None
        assert cache.feed(12) is not None
        assert [entry["id"] for entry in cache.entries()] == [102]
        remaining = {write.entry_id for write in cache.pending_list()}
        assert remaining == {102}
        # The module-level helper delegates to the same operation.
        assert cache_forget_feed(cache, 12) is True
        assert cache.feeds() == []
    finally:
        cache.close()


def test_forget_category_removes_only_the_category(tmp_path: Path) -> None:
    cache = make_cache(tmp_path)
    try:
        seed(cache)
        before_feeds = cache.feeds()
        before_entries = cache.entries()
        before_total = cache.unread_counts().total
        cache.store_category({"id": 3, "title": "Empty"})
        assert cache_forget_category(cache, 3) is True
        assert cache_forget_category(cache, 3) is False
        assert [category["id"] for category in cache.categories()] == [1, 2]
        # Feeds and entries are untouched.
        assert cache.feeds() == before_feeds
        assert cache.entries() == before_entries
        assert cache.unread_counts().total == before_total
    finally:
        cache.close()


def test_forget_category_detaches_stale_feed_references_without_deleting(
    tmp_path: Path,
) -> None:
    cache = make_cache(tmp_path)
    try:
        seed(cache)
        cache.forget_category(2)
        assert cache.feed(12) is not None
        assert "category" not in cache.feed(12)
        assert len(cache.feeds()) == 2
    finally:
        cache.close()


def test_default_cache_path_respects_xdg_and_home() -> None:
    assert default_cache_path(
        {"XDG_CACHE_HOME": "/tmp/xdg-cache", "HOME": "/home/user"}
    ) == Path("/tmp/xdg-cache/miniread/cache.db")
    assert default_cache_path({"HOME": "/home/user"}) == Path(
        "/home/user/.cache/miniread/cache.db"
    )
    assert default_cache_path({"XDG_CACHE_HOME": "~/xdg", "HOME": "/home/user"}) == Path(
        "/home/user/xdg/miniread/cache.db"
    )


def test_cache_uses_xdg_cache_home_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    cache = Cache()
    try:
        assert cache.path == tmp_path / "xdg" / "miniread" / "cache.db"
        assert cache.path.exists()
    finally:
        cache.close()
