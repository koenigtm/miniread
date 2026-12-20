"""Disposable SQLite cache for miniread (schema version 1).

The cache is derivative of the Miniflux server state and may be deleted at
any time.  It stores categories, feeds, entries (metadata plus content) and a
queue of pending writes for optimistic local flag changes.  The database is
opened in WAL mode and uses only the standard-library :mod:`sqlite3` module.

Design rules (see ``MILESTONES.md`` M3 and MANUAL §6):

* ``SCHEMA_VERSION`` is stored in the ``schema_version`` table.  There are no
  migrations: an outdated (or corrupt) cache is dropped and recreated.
* Cached objects are returned as plain dictionaries shaped like the Miniflux
  API responses, so the application can use the same rendering code for live
  and cached data.
* API reads are written through in bulk inside transactions.  Local
  optimistic changes update the entry immediately and enqueue a pending
  write (``kind`` ``"status"`` with value ``"read"``/``"unread"`` or
  ``"starred"`` with value ``"1"``/``"0"``).  Pending optimistic state is
  re-applied when fresher API data is stored.
* The default path is ``$XDG_CACHE_HOME/miniread/cache.db`` with a
  ``~/.cache/miniread/cache.db`` fallback.  Tests may pass ``:memory:`` or
  any temporary file path.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

__all__ = [
    "SCHEMA_VERSION",
    "Cache",
    "CacheError",
    "PendingWrite",
    "RebuildStats",
    "UnreadCounts",
    "cache_clear",
    "cache_forget_category",
    "cache_forget_feed",
    "cache_unread_counts",
    "default_cache_path",
    "rebuild_cache",
]

SCHEMA_VERSION = 1

_SCHEMA_SQL = """
CREATE TABLE schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE categories (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    user_id INTEGER,
    hide_globally INTEGER NOT NULL DEFAULT 0,
    feed_count INTEGER,
    total_unread INTEGER,
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE feeds (
    id INTEGER PRIMARY KEY,
    user_id INTEGER,
    category_id INTEGER,
    feed_url TEXT NOT NULL DEFAULT '',
    site_url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    checked_at TEXT,
    next_check_at TEXT,
    parsing_error_message TEXT NOT NULL DEFAULT '',
    parsing_error_count INTEGER NOT NULL DEFAULT 0,
    disabled INTEGER NOT NULL DEFAULT 0,
    data TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE entries (
    id INTEGER PRIMARY KEY,
    user_id INTEGER,
    feed_id INTEGER,
    category_id INTEGER,
    status TEXT NOT NULL DEFAULT 'unread',
    hash TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    comments_url TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    created_at TEXT,
    changed_at TEXT,
    content TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    share_code TEXT NOT NULL DEFAULT '',
    starred INTEGER NOT NULL DEFAULT 0,
    reading_time INTEGER NOT NULL DEFAULT 0,
    data TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE pending_writes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    synced_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    UNIQUE (entry_id, kind)
);

CREATE INDEX idx_feeds_category ON feeds(category_id);
CREATE INDEX idx_entries_feed_status ON entries(feed_id, status);
CREATE INDEX idx_entries_category_status ON entries(category_id, status);
CREATE INDEX idx_entries_status_starred ON entries(status, starred);
CREATE INDEX idx_entries_published_at ON entries(published_at);
CREATE INDEX idx_pending_unsynced ON pending_writes(synced_at);
"""

_TABLES = ("pending_writes", "entries", "feeds", "categories", "schema_version")


class CacheError(Exception):
    """A user-facing cache failure (single-line message)."""


class _CacheInvalidError(CacheError):
    """The cache file cannot be reused and should be recreated."""


@dataclass(frozen=True)
class UnreadCounts:
    """Unread counters computed from cached entries."""

    total: int
    feeds: dict[int, int]
    categories: dict[int, int]


@dataclass(frozen=True)
class PendingWrite:
    """One queued optimistic write for an entry."""

    id: int
    entry_id: int
    kind: str
    value: str
    created_at: str
    updated_at: str
    synced_at: str | None = None
    attempts: int = 0
    last_error: str = ""

    @property
    def pending(self) -> bool:
        return self.synced_at is None

    @property
    def desired_status(self) -> str | None:
        """Desired entry status when :attr:`kind` is ``"status"``."""
        if self.kind == "status":
            return self.value
        return None

    @property
    def desired_starred(self) -> bool | None:
        """Desired starred flag when :attr:`kind` is ``"starred"``."""
        if self.kind == "starred":
            return _parse_stored_bool(self.value)
        return None


@dataclass(frozen=True)
class RebuildStats:
    """Summary returned by :func:`rebuild_cache`."""

    categories: int
    feeds: int
    entries: int


def _utcnow() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _dump_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _parse_stored_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def _bool_to_int(value: Any) -> int:
    if isinstance(value, str):
        return 1 if _parse_stored_bool(value) else 0
    return 1 if value else 0


def _expand_user(raw: str, env: Mapping[str, str]) -> str:
    if raw == "~" or raw.startswith("~/"):
        home = env.get("HOME")
        if home:
            return home + raw[1:]
    return os.path.expanduser(raw)


def default_cache_path(env: Mapping[str, str] | None = None) -> Path:
    """Return the default cache file path.

    Uses ``$XDG_CACHE_HOME/miniread/cache.db`` when ``XDG_CACHE_HOME`` is set,
    otherwise ``~/.cache/miniread/cache.db``.
    """
    if env is None:
        env = os.environ
    xdg_cache = env.get("XDG_CACHE_HOME", "").strip()
    if xdg_cache:
        base = Path(_expand_user(xdg_cache, env))
    else:
        home = env.get("HOME", "").strip()
        if home:
            base = Path(_expand_user(home, env)) / ".cache"
        else:
            base = Path.home() / ".cache"
    return base / "miniread" / "cache.db"


def _normalize_pending_value(kind: str, value: Any) -> str:
    if kind == "starred":
        if isinstance(value, str):
            return "1" if _parse_stored_bool(value) else "0"
        return "1" if value else "0"
    if kind == "status":
        return str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return _dump_json(value)


def _upsert_row(conn: sqlite3.Connection, table: str, values: Mapping[str, Any]) -> None:
    if "id" not in values or values["id"] is None:
        raise CacheError(f"{table}: object is missing id")
    columns = list(values)
    placeholders = ",".join("?" for _ in columns)
    updates = ",".join(
        f"{column}=excluded.{column}" for column in columns if column != "id"
    )
    sql = (
        f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders}) "
        f"ON CONFLICT(id) DO UPDATE SET {updates}"
    )
    conn.execute(sql, [values[column] for column in columns])


def _load_json_object(raw: str) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _is_invalid_db_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return (
        "not a database" in message
        or "malformed" in message
        or "encrypted" in message
    )


class Cache:
    """SQLite-backed cache with write-through API helpers.

    The connection is safe to share between threads (serialised by an
    internal lock), which lets the M5 refresh worker write through while the
    UI thread reads.
    """

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        env: Mapping[str, str] | None = None,
        schema_version: int = SCHEMA_VERSION,
    ) -> None:
        if path is None:
            path = default_cache_path(env)
        self.path = Path(path)
        self.path_str = str(self.path)
        self.schema_version = schema_version
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        if self.path_str != ":memory:":
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CacheError(
                    f"cannot create cache directory {self.path.parent}: "
                    f"{exc.strerror or exc}"
                ) from None
        try:
            self._conn = self._open_and_initialize()
        except CacheError:
            raise
        except sqlite3.Error as exc:
            raise CacheError(f"cannot open cache {self.path}: {exc}") from None

    # -- Connection / schema -------------------------------------------

    def _open_and_initialize(self) -> sqlite3.Connection:
        try:
            conn = self._connect()
            self._ensure_schema(conn)
            return conn
        except _CacheInvalidError as exc:
            if self.path_str == ":memory:":
                raise CacheError(f"cannot initialise cache: {exc}") from None
            # The cache is disposable: delete a corrupt/outdated file.
            try:
                self._unlink_cache_files()
            except OSError as unlink_exc:
                raise CacheError(
                    f"cannot recreate cache {self.path}: "
                    f"{unlink_exc.strerror or unlink_exc}"
                ) from None
            try:
                conn = self._connect()
                self._ensure_schema(conn, force=True)
                return conn
            except _CacheInvalidError as retry_exc:
                raise CacheError(
                    f"cannot recreate cache {self.path}: {retry_exc}"
                ) from None

    def _connect(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(
                self.path_str,
                timeout=5.0,
                check_same_thread=False,
            )
        except sqlite3.Error as exc:
            raise CacheError(f"cannot open cache {self.path}: {exc}") from None
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.Error as exc:
            conn.close()
            if _is_invalid_db_error(exc):
                raise _CacheInvalidError(str(exc)) from None
            raise CacheError(f"cannot configure cache {self.path}: {exc}") from None
        return conn

    def _unlink_cache_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            target = Path(self.path_str + suffix)
            target.unlink(missing_ok=True)

    def _ensure_schema(
        self,
        conn: sqlite3.Connection,
        *,
        force: bool = False,
    ) -> None:
        if not force:
            try:
                version = self._stored_version(conn)
            except sqlite3.DatabaseError as exc:
                message = str(exc).lower()
                if (
                    "not a database" in message
                    or "malformed" in message
                    or "encrypted" in message
                ):
                    conn.close()
                    raise _CacheInvalidError(str(exc)) from None
                conn.close()
                raise CacheError(f"cannot read cache {self.path}: {exc}") from None
            if version == self.schema_version:
                return
        self._recreate_schema(conn)

    def _stored_version(self, conn: sqlite3.Connection) -> int | None:
        row = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='schema_version'"
        ).fetchone()
        if row is None:
            return None
        try:
            version_row = conn.execute(
                "SELECT version FROM schema_version LIMIT 1"
            ).fetchone()
        except sqlite3.Error:
            return None
        if version_row is None:
            return None
        try:
            return int(version_row[0])
        except (TypeError, ValueError):
            return None

    def _recreate_schema(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        try:
            for row in rows:
                name = str(row[0]).replace('"', '""')
                conn.execute(f'DROP TABLE IF EXISTS "{name}"')
            conn.executescript(_SCHEMA_SQL)
            conn.execute(
                "INSERT INTO schema_version (version) VALUES (?)",
                (self.schema_version,),
            )
            conn.commit()
        except sqlite3.Error as exc:
            conn.close()
            raise CacheError(f"cannot initialise cache {self.path}: {exc}") from None

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn:
                    yield conn
            except sqlite3.Error as exc:
                raise CacheError(f"cache transaction failed: {exc}") from None

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise CacheError("cache is closed")
        return self._conn

    @contextmanager
    def _read_conn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            yield self._require_conn()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def __enter__(self) -> Cache:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    # -- Clear / schema info -------------------------------------------

    def clear(self) -> None:
        """Delete all cached rows and pending writes, keeping the schema."""
        with self._transaction() as conn:
            for table in ("pending_writes", "entries", "feeds", "categories"):
                conn.execute(f"DELETE FROM {table}")

    # -- Categories ----------------------------------------------------

    def store_categories(self, categories: Iterable[Mapping[str, Any]]) -> int:
        """Upsert category dictionaries in one transaction."""
        items = list(categories)
        with self._transaction() as conn:
            for category in items:
                self._store_category(conn, category)
        return len(items)

    def store_category(self, category: Mapping[str, Any]) -> int:
        return self.store_categories([category])

    def _store_category(
        self,
        conn: sqlite3.Connection,
        category: Mapping[str, Any],
    ) -> None:
        if category.get("id") is None:
            raise CacheError("category is missing id")
        values: dict[str, Any] = {"id": int(category["id"])}
        if "title" in category:
            values["title"] = "" if category["title"] is None else str(category["title"])
        if "user_id" in category and category["user_id"] is not None:
            values["user_id"] = int(category["user_id"])
        if "hide_globally" in category:
            values["hide_globally"] = _bool_to_int(category["hide_globally"])
        if "feed_count" in category:
            feed_count = category["feed_count"]
            values["feed_count"] = None if feed_count is None else int(feed_count)
        if "total_unread" in category:
            total_unread = category["total_unread"]
            values["total_unread"] = (
                None if total_unread is None else int(total_unread)
            )
        values["updated_at"] = _utcnow()
        _upsert_row(conn, "categories", values)

    def categories(self) -> list[dict[str, Any]]:
        """Return cached categories sorted by title."""
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM categories ORDER BY title COLLATE NOCASE, id"
            ).fetchall()
            return [self._row_to_category(row) for row in rows]

    @staticmethod
    def _row_to_category(row: sqlite3.Row) -> dict[str, Any]:
        category: dict[str, Any] = {
            "id": row["id"],
            "title": row["title"],
            "hide_globally": bool(row["hide_globally"]),
        }
        if row["user_id"] is not None:
            category["user_id"] = row["user_id"]
        if row["feed_count"] is not None:
            category["feed_count"] = row["feed_count"]
        if row["total_unread"] is not None:
            category["total_unread"] = row["total_unread"]
        return category

    def forget_category(self, category_id: int) -> bool:
        """Remove a deleted category from the cache.

        Cached feeds are never removed implicitly (the server would cascade
        them, but miniread refuses to delete non-empty categories).  Any
        dangling references in a stale cache are detached instead.  Returns
        whether the category row existed.
        """
        category_id = int(category_id)
        with self._transaction() as conn:
            conn.execute(
                "UPDATE feeds SET category_id = NULL WHERE category_id = ?",
                (category_id,),
            )
            conn.execute(
                "UPDATE entries SET category_id = NULL WHERE category_id = ?",
                (category_id,),
            )
            cursor = conn.execute(
                "DELETE FROM categories WHERE id = ?", (category_id,)
            )
            return cursor.rowcount > 0

    cache_forget_category = forget_category

    # -- Feeds ---------------------------------------------------------

    def store_feeds(self, feeds: Iterable[Mapping[str, Any]]) -> int:
        """Upsert feed dictionaries (with nested categories) in one transaction."""
        items = list(feeds)
        with self._transaction() as conn:
            for feed in items:
                self._store_feed(conn, feed)
        return len(items)

    def store_feed(self, feed: Mapping[str, Any]) -> int:
        return self.store_feeds([feed])

    def _store_feed(self, conn: sqlite3.Connection, feed: Mapping[str, Any]) -> None:
        if feed.get("id") is None:
            raise CacheError("feed is missing id")
        feed_id = int(feed["id"])
        values: dict[str, Any] = {"id": feed_id}

        category_value = feed.get("category")
        if isinstance(category_value, Mapping) and category_value.get("id") is not None:
            self._store_category(conn, category_value)
            values["category_id"] = int(category_value["id"])
        elif "category_id" in feed and feed["category_id"] is not None:
            values["category_id"] = int(feed["category_id"])

        if "user_id" in feed and feed["user_id"] is not None:
            values["user_id"] = int(feed["user_id"])
        for key in (
            "feed_url",
            "site_url",
            "title",
            "description",
            "parsing_error_message",
        ):
            if key in feed:
                values[key] = "" if feed[key] is None else str(feed[key])
        for key in ("checked_at", "next_check_at"):
            if key in feed:
                value = feed[key]
                values[key] = None if value is None else str(value)
        if "parsing_error_count" in feed:
            count = feed["parsing_error_count"]
            values["parsing_error_count"] = 0 if count is None else int(count)
        if "disabled" in feed:
            values["disabled"] = _bool_to_int(feed["disabled"])

        existing = conn.execute(
            "SELECT data FROM feeds WHERE id = ?", (feed_id,)
        ).fetchone()
        payload = (
            _load_json_object(existing["data"]) if existing is not None else {}
        )
        payload.update(
            {key: value for key, value in feed.items() if key != "category"}
        )
        values["data"] = _dump_json(payload)
        values["updated_at"] = _utcnow()
        _upsert_row(conn, "feeds", values)

        if "category_id" in values:
            conn.execute(
                "UPDATE entries SET category_id = ? WHERE feed_id = ?",
                (values["category_id"], feed_id),
            )

    def feeds(self, *, category_id: int | None = None) -> list[dict[str, Any]]:
        """Return cached feeds (optionally filtered by category)."""
        with self._read_conn() as conn:
            if category_id is None:
                rows = conn.execute(
                    "SELECT * FROM feeds ORDER BY title COLLATE NOCASE, id"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM feeds WHERE category_id = ? "
                    "ORDER BY title COLLATE NOCASE, id",
                    (int(category_id),),
                ).fetchall()
            categories = self._categories_map(conn)
            return [self._row_to_feed(row, categories) for row in rows]

    def feed(self, feed_id: int) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM feeds WHERE id = ?", (int(feed_id),)
            ).fetchone()
            if row is None:
                return None
            categories = self._categories_map(conn)
            return self._row_to_feed(row, categories)

    def forget_feed(self, feed_id: int) -> bool:
        """Remove a deleted feed, its cached entries and pending writes.

        Returns whether the feed row existed.  Pending writes for entries
        of the deleted feed are dropped too, since the server entries are
        gone and replaying them would only produce errors.
        """
        feed_id = int(feed_id)
        with self._transaction() as conn:
            conn.execute(
                "DELETE FROM pending_writes WHERE entry_id IN "
                "(SELECT id FROM entries WHERE feed_id = ?)",
                (feed_id,),
            )
            conn.execute("DELETE FROM entries WHERE feed_id = ?", (feed_id,))
            cursor = conn.execute("DELETE FROM feeds WHERE id = ?", (feed_id,))
            return cursor.rowcount > 0

    cache_forget_feed = forget_feed

    @staticmethod
    def _categories_map(conn: sqlite3.Connection) -> dict[int, dict[str, Any]]:
        rows = conn.execute("SELECT * FROM categories").fetchall()
        return {row["id"]: Cache._row_to_category(row) for row in rows}

    def _feeds_map(self, conn: sqlite3.Connection) -> dict[int, dict[str, Any]]:
        categories = self._categories_map(conn)
        rows = conn.execute("SELECT * FROM feeds").fetchall()
        return {
            row["id"]: Cache._row_to_feed(row, categories) for row in rows
        }

    @staticmethod
    def _row_to_feed(
        row: sqlite3.Row,
        categories: Mapping[int, dict[str, Any]],
    ) -> dict[str, Any]:
        feed = _load_json_object(row["data"])
        feed["id"] = row["id"]
        feed["feed_url"] = row["feed_url"]
        feed["site_url"] = row["site_url"]
        feed["title"] = row["title"]
        feed["description"] = row["description"]
        feed["parsing_error_message"] = row["parsing_error_message"]
        feed["parsing_error_count"] = row["parsing_error_count"]
        feed["disabled"] = bool(row["disabled"])
        if row["user_id"] is not None:
            feed["user_id"] = row["user_id"]
        if row["checked_at"] is not None:
            feed["checked_at"] = row["checked_at"]
        if row["next_check_at"] is not None:
            feed["next_check_at"] = row["next_check_at"]
        feed.pop("category", None)
        category = (
            categories.get(row["category_id"])
            if row["category_id"] is not None
            else None
        )
        if category is not None:
            feed["category"] = dict(category)
        return feed

    # -- Entries -------------------------------------------------------

    def store_entries(self, entries: Iterable[Mapping[str, Any]]) -> int:
        """Upsert entries (metadata, content and nested feeds) in one transaction."""
        items = list(entries)
        with self._transaction() as conn:
            pending = self._pending_map(conn)
            for entry in items:
                self._store_entry(conn, entry, pending=pending)
        return len(items)

    def store_entry(self, entry: Mapping[str, Any]) -> int:
        return self.store_entries([entry])

    def store_entry_page(self, page: Mapping[str, Any]) -> int:
        """Store the entries of a ``{"total": ..., "entries": [...]}`` page."""
        entries = page.get("entries") if isinstance(page, Mapping) else None
        if not isinstance(entries, list):
            raise CacheError("entry page is missing an entries list")
        return self.store_entries(entries)

    def _store_entry(
        self,
        conn: sqlite3.Connection,
        entry: Mapping[str, Any],
        *,
        pending: Mapping[int, list[tuple[str, str]]] | None = None,
    ) -> None:
        if entry.get("id") is None:
            raise CacheError("entry is missing id")
        entry_id = int(entry["id"])
        values: dict[str, Any] = {"id": entry_id}

        feed_value = entry.get("feed")
        feed_id: int | None = None
        category_id: int | None = None
        if isinstance(feed_value, Mapping):
            if feed_value.get("id") is not None:
                self._store_feed(conn, feed_value)
                feed_id = int(feed_value["id"])
            nested_category = feed_value.get("category")
            if (
                isinstance(nested_category, Mapping)
                and nested_category.get("id") is not None
            ):
                category_id = int(nested_category["id"])

        if feed_id is None and entry.get("feed_id") is not None:
            feed_id = int(entry["feed_id"])
        if feed_id is not None:
            values["feed_id"] = feed_id
        if category_id is None and entry.get("category_id") is not None:
            category_id = int(entry["category_id"])
        if category_id is None and feed_id is not None:
            row = conn.execute(
                "SELECT category_id FROM feeds WHERE id = ?", (feed_id,)
            ).fetchone()
            if row is not None and row["category_id"] is not None:
                category_id = int(row["category_id"])
        if category_id is not None:
            values["category_id"] = category_id

        if "user_id" in entry and entry["user_id"] is not None:
            values["user_id"] = int(entry["user_id"])
        if "status" in entry:
            values["status"] = str(entry["status"] or "unread")
        for key in (
            "hash",
            "title",
            "url",
            "comments_url",
            "content",
            "author",
            "share_code",
        ):
            if key in entry:
                values[key] = "" if entry[key] is None else str(entry[key])
        for key in ("published_at", "created_at", "changed_at"):
            if key in entry:
                value = entry[key]
                values[key] = None if value is None else str(value)
        if "starred" in entry:
            values["starred"] = _bool_to_int(entry["starred"])
        if "reading_time" in entry:
            reading_time = entry["reading_time"]
            values["reading_time"] = 0 if reading_time is None else int(reading_time)

        existing = conn.execute(
            "SELECT data FROM entries WHERE id = ?", (entry_id,)
        ).fetchone()
        payload = (
            _load_json_object(existing["data"]) if existing is not None else {}
        )
        payload.update(
            {
                key: value
                for key, value in entry.items()
                if key not in ("feed", "content")
            }
        )
        values["data"] = _dump_json(payload)
        values["updated_at"] = _utcnow()
        _upsert_row(conn, "entries", values)

        if pending is None:
            pending = self._pending_map(conn, entry_id=entry_id)
        self._apply_pending_rows(conn, entry_id, pending.get(entry_id, ()))

    @staticmethod
    def _pending_map(
        conn: sqlite3.Connection,
        *,
        entry_id: int | None = None,
    ) -> dict[int, list[tuple[str, str]]]:
        if entry_id is None:
            rows = conn.execute(
                "SELECT entry_id, kind, value FROM pending_writes "
                "WHERE synced_at IS NULL"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT entry_id, kind, value FROM pending_writes "
                "WHERE synced_at IS NULL AND entry_id = ?",
                (entry_id,),
            ).fetchall()
        result: dict[int, list[tuple[str, str]]] = {}
        for row in rows:
            result.setdefault(row["entry_id"], []).append(
                (row["kind"], row["value"])
            )
        return result

    @staticmethod
    def _apply_pending_rows(
        conn: sqlite3.Connection,
        entry_id: int,
        rows: Iterable[tuple[str, str]],
    ) -> None:
        for kind, value in rows:
            if kind == "status":
                conn.execute(
                    "UPDATE entries SET status = ? WHERE id = ?",
                    (value, entry_id),
                )
            elif kind == "starred":
                conn.execute(
                    "UPDATE entries SET starred = ? WHERE id = ?",
                    (_bool_to_int(value), entry_id),
                )

    def entry(self, entry_id: int) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM entries WHERE id = ?", (int(entry_id),)
            ).fetchone()
            if row is None:
                return None
            feeds = self._feeds_map(conn)
            return self._row_to_entry(row, feeds)

    def entries(
        self,
        *,
        status: str | Sequence[str] | None = None,
        order: str = "published_at",
        direction: str = "desc",
        limit: int | None = None,
        offset: int | None = None,
        feed_id: int | None = None,
        category_id: int | None = None,
        starred: bool | None = None,
        search: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return cached entries matching the filters.

        Supported ``status`` values are ``"read"``/``"unread"`` (single or
        sequence); ``None`` means all statuses.  ``search`` matches title, URL
        and content using SQLite ``LIKE``.  ``order`` accepts
        ``published_at``, ``updated_at``, ``title``, ``unread`` (unread
        entries first) and ``id``.
        """
        with self._read_conn() as conn:
            where_sql, where_args = self._entry_where(
                status=status,
                feed_id=feed_id,
                category_id=category_id,
                starred=starred,
                search=search,
            )
            order_sql = self._entry_order(order, direction)
            sql = f"SELECT * FROM entries{where_sql} ORDER BY {order_sql}"
            args = list(where_args)
            if limit is not None:
                limit_value = int(limit)
                if limit_value < 0:
                    raise CacheError("limit must be >= 0")
                sql += " LIMIT ?"
                args.append(limit_value)
                if offset is not None:
                    offset_value = int(offset)
                    if offset_value < 0:
                        raise CacheError("offset must be >= 0")
                    sql += " OFFSET ?"
                    args.append(offset_value)
            elif offset is not None:
                offset_value = int(offset)
                if offset_value < 0:
                    raise CacheError("offset must be >= 0")
                sql += " LIMIT -1 OFFSET ?"
                args.append(offset_value)
            rows = conn.execute(sql, args).fetchall()
            feeds = self._feeds_map(conn)
            return [self._row_to_entry(row, feeds) for row in rows]

    def entry_page(
        self,
        *,
        status: str | Sequence[str] | None = None,
        order: str = "published_at",
        direction: str = "desc",
        limit: int | None = None,
        offset: int | None = None,
        feed_id: int | None = None,
        category_id: int | None = None,
        starred: bool | None = None,
        search: str | None = None,
    ) -> dict[str, Any]:
        """Return a ``{"total": n, "entries": [...]}`` page from the cache."""
        with self._read_conn() as conn:
            where_sql, where_args = self._entry_where(
                status=status,
                feed_id=feed_id,
                category_id=category_id,
                starred=starred,
                search=search,
            )
            total_row = conn.execute(
                f"SELECT COUNT(*) FROM entries{where_sql}", where_args
            ).fetchone()
            total = int(total_row[0]) if total_row is not None else 0
        entries = self.entries(
            status=status,
            order=order,
            direction=direction,
            limit=limit,
            offset=offset,
            feed_id=feed_id,
            category_id=category_id,
            starred=starred,
            search=search,
        )
        return {"total": total, "entries": entries}

    @staticmethod
    def _entry_where(
        *,
        status: str | Sequence[str] | None,
        feed_id: int | None,
        category_id: int | None,
        starred: bool | None,
        search: str | None,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if status is not None:
            statuses = [status] if isinstance(status, str) else list(status)
            statuses = [str(value) for value in statuses if value]
            if statuses:
                placeholders = ",".join("?" for _ in statuses)
                clauses.append(f"status IN ({placeholders})")
                args.extend(statuses)
        if feed_id is not None:
            clauses.append("feed_id = ?")
            args.append(int(feed_id))
        if category_id is not None:
            clauses.append("category_id = ?")
            args.append(int(category_id))
        if starred is not None:
            clauses.append("starred = ?")
            args.append(1 if starred else 0)
        if search is not None and search != "":
            escaped = (
                search.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            clauses.append(
                "(title LIKE ? ESCAPE '\\' OR url LIKE ? ESCAPE '\\' "
                "OR content LIKE ? ESCAPE '\\')"
            )
            args.extend([pattern, pattern, pattern])
        where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return where_sql, args

    @staticmethod
    def _entry_order(order: str, direction: str) -> str:
        direction_sql = str(direction).lower()
        if direction_sql not in ("asc", "desc"):
            raise CacheError(f"invalid direction: {direction!r}")
        order_sql = str(order).lower()
        if order_sql == "published_at":
            return f"published_at {direction_sql.upper()}, id {direction_sql.upper()}"
        if order_sql == "updated_at":
            return f"changed_at {direction_sql.upper()}, id {direction_sql.upper()}"
        if order_sql == "title":
            return f"title COLLATE NOCASE {direction_sql.upper()}, id {direction_sql.upper()}"
        if order_sql == "unread":
            return (
                "(status = 'unread') DESC, "
                f"published_at {direction_sql.upper()}, "
                f"id {direction_sql.upper()}"
            )
        if order_sql == "id":
            return f"id {direction_sql.upper()}"
        raise CacheError(f"invalid order: {order!r}")

    @staticmethod
    def _row_to_entry(
        row: sqlite3.Row,
        feeds: Mapping[int, dict[str, Any]],
    ) -> dict[str, Any]:
        entry = _load_json_object(row["data"])
        entry.pop("feed", None)
        entry["id"] = row["id"]
        entry["status"] = row["status"]
        entry["starred"] = bool(row["starred"])
        entry["content"] = row["content"]
        entry["hash"] = row["hash"]
        entry["title"] = row["title"]
        entry["url"] = row["url"]
        entry["comments_url"] = row["comments_url"]
        entry["author"] = row["author"]
        entry["share_code"] = row["share_code"]
        entry["reading_time"] = row["reading_time"]
        if row["user_id"] is not None:
            entry["user_id"] = row["user_id"]
        if row["feed_id"] is not None:
            entry["feed_id"] = row["feed_id"]
        if row["published_at"] is not None:
            entry["published_at"] = row["published_at"]
        if row["created_at"] is not None:
            entry["created_at"] = row["created_at"]
        if row["changed_at"] is not None:
            entry["changed_at"] = row["changed_at"]
        entry.setdefault("enclosures", [])
        entry.setdefault("tags", [])
        feed = feeds.get(row["feed_id"]) if row["feed_id"] is not None else None
        entry["feed"] = dict(feed) if feed is not None else {"id": row["feed_id"]}
        return entry

    def update_entry_content(
        self,
        entry_id: int,
        content: str,
        *,
        reading_time: int | None = None,
    ) -> dict[str, Any] | None:
        """Store fetched/scraped content for an entry (no pending write)."""
        entry_id = int(entry_id)
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT data FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()
            if row is None:
                return None
            values: dict[str, Any] = {
                "id": entry_id,
                "content": str(content),
                "updated_at": _utcnow(),
            }
            if reading_time is not None:
                values["reading_time"] = int(reading_time)
            payload = _load_json_object(row["data"])
            payload["content"] = str(content)
            if reading_time is not None:
                payload["reading_time"] = int(reading_time)
            payload["id"] = entry_id
            values["data"] = _dump_json(payload)
            _upsert_row(conn, "entries", values)
        return self.entry(entry_id)

    # -- Unread counters -----------------------------------------------

    def unread_counts(self) -> UnreadCounts:
        """Compute unread totals per feed and per category from the cache."""
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT e.feed_id AS feed_id, "
                "COALESCE(e.category_id, f.category_id) AS category_id, "
                "COUNT(*) AS unread "
                "FROM entries e LEFT JOIN feeds f ON f.id = e.feed_id "
                "WHERE e.status = 'unread' "
                "GROUP BY e.feed_id, COALESCE(e.category_id, f.category_id)"
            ).fetchall()
        feeds: dict[int, int] = {}
        categories: dict[int, int] = {}
        total = 0
        for row in rows:
            count = int(row["unread"])
            total += count
            if row["feed_id"] is not None:
                feed_id = int(row["feed_id"])
                feeds[feed_id] = feeds.get(feed_id, 0) + count
            if row["category_id"] is not None:
                category_id = int(row["category_id"])
                categories[category_id] = categories.get(category_id, 0) + count
        return UnreadCounts(total=total, feeds=feeds, categories=categories)

    # -- Optimistic updates + pending writes ---------------------------

    def update_entry_flags(
        self,
        entry_id: int,
        *,
        read: bool | None = None,
        starred: bool | None = None,
        queue: bool = True,
    ) -> dict[str, Any] | None:
        """Optimistically update read/starred flags and enqueue pending writes.

        Returns the updated entry dictionary, or ``None`` when the entry is
        not cached.  When ``queue`` is true, each changed flag is recorded in
        ``pending_writes`` (coalescing with an earlier unsynced write).
        """
        entry_id = int(entry_id)
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT status, starred FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()
            if row is None:
                return None
            current_status = str(row["status"])
            current_starred = bool(row["starred"])
            new_status = (
                current_status
                if read is None
                else ("read" if read else "unread")
            )
            new_starred = current_starred if starred is None else bool(starred)
            if new_status != current_status or new_starred != current_starred:
                conn.execute(
                    "UPDATE entries SET status = ?, starred = ?, updated_at = ? "
                    "WHERE id = ?",
                    (
                        new_status,
                        1 if new_starred else 0,
                        _utcnow(),
                        entry_id,
                    ),
                )
            if queue and read is not None and new_status != current_status:
                self._pending_add(conn, entry_id, "status", new_status)
            if queue and starred is not None and new_starred != current_starred:
                self._pending_add(conn, entry_id, "starred", new_starred)
        return self.entry(entry_id)

    def set_entry_read(
        self,
        entry_id: int,
        read: bool = True,
        *,
        queue: bool = True,
    ) -> dict[str, Any] | None:
        return self.update_entry_flags(entry_id, read=read, queue=queue)

    def set_entry_starred(
        self,
        entry_id: int,
        starred: bool = True,
        *,
        queue: bool = True,
    ) -> dict[str, Any] | None:
        return self.update_entry_flags(entry_id, starred=starred, queue=queue)

    def set_entries_status(
        self,
        entry_ids: Iterable[int],
        status: str,
        *,
        queue: bool = True,
    ) -> int:
        """Bulk optimistic status update (for catch-up); returns rows changed."""
        new_status = str(status)
        ids = [int(entry_id) for entry_id in entry_ids]
        changed = 0
        with self._transaction() as conn:
            for entry_id in ids:
                row = conn.execute(
                    "SELECT status FROM entries WHERE id = ?", (entry_id,)
                ).fetchone()
                if row is None:
                    continue
                previous = str(row["status"])
                if previous == new_status:
                    continue
                conn.execute(
                    "UPDATE entries SET status = ?, updated_at = ? WHERE id = ?",
                    (new_status, _utcnow(), entry_id),
                )
                if queue:
                    self._pending_add(conn, entry_id, "status", new_status)
                changed += 1
        return changed

    def _pending_add(
        self,
        conn: sqlite3.Connection,
        entry_id: int,
        kind: str,
        value: Any,
    ) -> int:
        if not kind:
            raise CacheError("pending write kind must not be empty")
        normalized = _normalize_pending_value(kind, value)
        now = _utcnow()
        conn.execute(
            "INSERT INTO pending_writes "
            "(entry_id, kind, value, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(entry_id, kind) DO UPDATE SET "
            "value = excluded.value, updated_at = excluded.updated_at, "
            "synced_at = NULL, attempts = 0, last_error = ''",
            (int(entry_id), kind, normalized, now, now),
        )
        row = conn.execute(
            "SELECT id FROM pending_writes WHERE entry_id = ? AND kind = ?",
            (int(entry_id), kind),
        ).fetchone()
        return int(row[0])

    def pending_add(self, entry_id: int, kind: str, value: Any) -> int:
        """Add or coalesce an unsynced write; returns its pending row id."""
        with self._transaction() as conn:
            return self._pending_add(conn, entry_id, kind, value)

    def pending_list(
        self,
        *,
        include_synced: bool = False,
        entry_id: int | None = None,
        kind: str | None = None,
    ) -> list[PendingWrite]:
        """List pending writes ordered by id (unsynced only by default)."""
        clauses: list[str] = []
        args: list[Any] = []
        if not include_synced:
            clauses.append("synced_at IS NULL")
        if entry_id is not None:
            clauses.append("entry_id = ?")
            args.append(int(entry_id))
        if kind is not None:
            clauses.append("kind = ?")
            args.append(kind)
        where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._read_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM pending_writes{where_sql} ORDER BY id", args
            ).fetchall()
            return [self._row_to_pending(row) for row in rows]

    def pending_get(self, pending_id: int) -> PendingWrite | None:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM pending_writes WHERE id = ?", (int(pending_id),)
            ).fetchone()
            return self._row_to_pending(row) if row is not None else None

    @staticmethod
    def _row_to_pending(row: sqlite3.Row) -> PendingWrite:
        return PendingWrite(
            id=row["id"],
            entry_id=row["entry_id"],
            kind=row["kind"],
            value=row["value"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            synced_at=row["synced_at"],
            attempts=row["attempts"],
            last_error=row["last_error"],
        )

    def pending_count(self, *, include_synced: bool = False) -> int:
        with self._read_conn() as conn:
            if include_synced:
                row = conn.execute(
                    "SELECT COUNT(*) FROM pending_writes"
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM pending_writes WHERE synced_at IS NULL"
                ).fetchone()
            return int(row[0]) if row is not None else 0

    def pending_remove(self, pending_id: int) -> bool:
        with self._transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM pending_writes WHERE id = ?", (int(pending_id),)
            )
            return cursor.rowcount > 0

    def pending_mark_synced(self, pending_id: int) -> bool:
        with self._transaction() as conn:
            cursor = conn.execute(
                "UPDATE pending_writes SET synced_at = ?, last_error = '' "
                "WHERE id = ?",
                (_utcnow(), int(pending_id)),
            )
            return cursor.rowcount > 0

    def pending_mark_error(self, pending_id: int, message: str) -> bool:
        with self._transaction() as conn:
            cursor = conn.execute(
                "UPDATE pending_writes SET attempts = attempts + 1, "
                "last_error = ? WHERE id = ?",
                (str(message), int(pending_id)),
            )
            return cursor.rowcount > 0

    def pending_clear(self) -> None:
        with self._transaction() as conn:
            conn.execute("DELETE FROM pending_writes")

    # Object-oriented aliases matching the ``cache_pending_*`` names used in
    # the milestone checklist.
    cache_pending_add = pending_add
    cache_pending_list = pending_list
    cache_pending_get = pending_get
    cache_pending_count = pending_count
    cache_pending_remove = pending_remove
    cache_pending_mark_synced = pending_mark_synced
    cache_pending_mark_error = pending_mark_error
    cache_pending_clear = pending_clear

    def cache_clear(self) -> None:
        self.clear()

    def cache_unread_counts(self) -> UnreadCounts:
        return self.unread_counts()


def cache_clear(cache: Cache) -> None:
    """Invalidate all cached data and pending writes, keeping the schema."""
    cache.clear()


def cache_unread_counts(cache: Cache) -> UnreadCounts:
    """Compute unread counters from *cache*."""
    return cache.unread_counts()


def cache_forget_feed(cache: Cache, feed_id: int) -> bool:
    """Remove a deleted feed (and its entries/pending writes) from *cache*."""
    return cache.forget_feed(feed_id)


def cache_forget_category(cache: Cache, category_id: int) -> bool:
    """Remove a deleted category from *cache* without deleting feeds."""
    return cache.forget_category(category_id)


def rebuild_cache(
    client: Any,
    cache: Cache,
    *,
    page_size: int = 1000,
) -> RebuildStats:
    """Wipe *cache* and refill it from the Miniflux API through *client*.

    Fetches categories, feeds and every entry (read and unread) in pages.
    HTTP/API errors propagate to the caller; the cache may be partially
    filled and will be wiped on the next rebuild.
    """
    if int(page_size) < 1:
        raise CacheError("page_size must be >= 1")
    cache.clear()

    categories = client.categories()
    if not isinstance(categories, list):
        raise CacheError("unexpected categories response")
    cache.store_categories(categories)

    feeds = client.feeds()
    if not isinstance(feeds, list):
        raise CacheError("unexpected feeds response")
    cache.store_feeds(feeds)

    offset = 0
    entries_stored = 0
    while True:
        page = client.entries(
            status=("read", "unread"),
            limit=int(page_size),
            offset=offset,
        )
        if not isinstance(page, Mapping):
            raise CacheError("unexpected entries response")
        batch = page.get("entries")
        if not isinstance(batch, list):
            raise CacheError("entries response is missing an entries list")
        if not batch:
            break
        cache.store_entries(batch)
        entries_stored += len(batch)
        offset += len(batch)
        total = page.get("total")
        if total is not None:
            try:
                total_value = int(total)
            except (TypeError, ValueError):
                raise CacheError("entries response has an invalid total") from None
            if offset >= total_value:
                break
        if len(batch) < int(page_size):
            break

    return RebuildStats(
        categories=len(categories),
        feeds=len(feeds),
        entries=entries_stored,
    )
