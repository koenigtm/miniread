"""Unit tests for miniread.api using representative recorded fixtures."""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any, Callable

import pytest

from miniread.api import (
    ApiError,
    Client,
    HttpError,
    build_entry_query,
)
from miniread.config import Config, ServerConfig
from miniread.http import Response

FIXTURES = Path(__file__).parent / "fixtures"
BASE_URL = "https://miniflux.example/miniflux"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def json_response(name: str, status: int = 200) -> Response:
    return Response(
        status=status,
        headers={"Content-Type": "application/json"},
        body=fixture_bytes(name),
        url="",
    )


ClassHandler = Callable[[dict[str, Any]], Response]


class FixtureTransport:
    """Route ``(method, full path)`` to fixture Response values."""

    def __init__(self, routes: dict[tuple[str, str], Response | ClassHandler]):
        self.routes = routes
        self.calls: list[dict[str, Any]] = []

    def __call__(self, method, url, headers, body, timeout):  # noqa: ANN001
        parsed = urllib.parse.urlsplit(url)
        call: dict[str, Any] = {
            "method": method,
            "url": url,
            "path": parsed.path,
            "query": parsed.query,
            "headers": dict(headers),
            "body": body,
            "timeout": timeout,
        }
        self.calls.append(call)
        key = (method, parsed.path)
        if key not in self.routes:
            raise AssertionError(f"unexpected request: {method} {url}")
        handler = self.routes[key]
        if callable(handler):
            return handler(call)
        return handler

    def only_call(self) -> dict[str, Any]:
        assert len(self.calls) == 1
        return self.calls[0]


def make_client(
    routes: dict[tuple[str, str], Response | ClassHandler],
) -> tuple[Client, FixtureTransport]:
    transport = FixtureTransport(routes)
    client = Client(BASE_URL, "unit-test-token", 4.0, transport=transport)
    return client, transport


def no_content(status: int = 204) -> Response:
    return Response(status=status)


def test_client_attributes_and_from_config() -> None:
    transport = FixtureTransport({})
    client = Client("https://example.test/miniflux/", "unit-token", 7.5, transport=transport)
    assert client.base_url == "https://example.test/miniflux"
    assert client.token == "unit-token"
    assert client.timeout == 7.5
    assert client.http.base_url == client.base_url

    config = Config(
        server=ServerConfig(
            url="http://eber/miniflux",
            api_token="config-token",
            timeout=11.0,
        )
    )
    from_config = Client.from_config(config, transport=transport)
    assert from_config.base_url == "http://eber/miniflux"
    assert from_config.token == "config-token"
    assert from_config.timeout == 11.0


def test_build_entry_query_covers_all_documented_filters() -> None:
    params = build_entry_query(
        status=["unread", "read"],
        order="published_at",
        direction="desc",
        limit=50,
        offset=10,
        feed_id=11,
        category_id=2,
        starred=True,
        search="café & tea",
        before=1700000000,
        after=1600000000,
        before_entry_id=102,
        after_entry_id=100,
    )
    assert params == [
        ("status", "unread"),
        ("status", "read"),
        ("order", "published_at"),
        ("direction", "desc"),
        ("limit", "50"),
        ("offset", "10"),
        ("feed_id", "11"),
        ("category_id", "2"),
        ("starred", "true"),
        ("search", "café & tea"),
        ("before", "1700000000"),
        ("after", "1600000000"),
        ("before_entry_id", "102"),
        ("after_entry_id", "100"),
    ]
    assert build_entry_query() == []
    assert build_entry_query(
        status="unread",
        starred=False,
        search="",
        limit=None,
    ) == [("status", "unread"), ("starred", "false")]
    assert build_entry_query(status=[]) == []


def test_me_and_categories_with_optional_counts() -> None:
    def categories_handler(call: dict[str, Any]) -> Response:
        if call["query"] == "counts=true":
            return json_response("categories_counts.json")
        return json_response("categories.json")

    client, transport = make_client(
        {
            ("GET", "/miniflux/v1/me"): json_response("me.json"),
            ("GET", "/miniflux/v1/categories"): categories_handler,
        }
    )

    me = client.me()
    assert me["id"] == 7
    assert me["username"] == "reader"

    plain = client.categories()
    assert [category["title"] for category in plain] == ["All", "Reading"]
    assert "feed_count" not in plain[0]

    with_counts = client.categories(include_counts=True)
    assert with_counts[0]["feed_count"] == 1
    assert with_counts[0]["total_unread"] == 1

    assert [call["query"] for call in transport.calls] == [
        "",
        "",
        "counts=true",
    ]
    assert all(
        call["headers"]["X-Auth-Token"] == "unit-test-token"
        for call in transport.calls
    )


def test_category_crud_and_category_feeds_entries() -> None:
    client, transport = make_client(
        {
            ("POST", "/miniflux/v1/categories"): json_response(
                "category.json", 201
            ),
            ("PUT", "/miniflux/v1/categories/2"): json_response(
                "category.json", 201
            ),
            ("DELETE", "/miniflux/v1/categories/2"): no_content(),
            (
                "PUT",
                "/miniflux/v1/categories/2/mark-all-as-read",
            ): no_content(),
            ("PUT", "/miniflux/v1/categories/2/refresh"): no_content(),
            ("GET", "/miniflux/v1/categories/1/feeds"): json_response(
                "feeds.json"
            ),
            ("GET", "/miniflux/v1/categories/1/entries"): json_response(
                "entries.json"
            ),
            (
                "GET",
                "/miniflux/v1/categories/1/entries/101",
            ): json_response("entry.json"),
        }
    )

    created = client.create_category("Reading")
    assert created["id"] == 2
    call = transport.calls[-1]
    assert call["method"] == "POST"
    assert json.loads(call["body"]) == {
        "title": "Reading",
        "hide_globally": False,
    }

    updated = client.update_category(2, title="Reading List")
    assert updated["title"] == "Reading"
    assert json.loads(transport.calls[-1]["body"]) == {"title": "Reading List"}

    client.update_category(2, hide_globally=False)
    assert json.loads(transport.calls[-1]["body"]) == {"hide_globally": False}

    assert client.delete_category(2) is None
    assert transport.calls[-1]["method"] == "DELETE"
    assert transport.calls[-1]["body"] is None

    assert client.mark_category_read(2) is None
    assert client.refresh_category(2) is None

    feeds = client.category_feeds(1)
    assert [feed["id"] for feed in feeds] == [11, 12]

    page = client.category_entries(
        1,
        status="unread",
        order="published_at",
        limit=25,
        search="hello",
    )
    assert page["total"] == 2
    assert [entry["id"] for entry in page["entries"]] == [101, 102]
    query = urllib.parse.parse_qs(
        transport.calls[-1]["query"], keep_blank_values=True
    )
    assert query == {
        "status": ["unread"],
        "order": ["published_at"],
        "limit": ["25"],
        "search": ["hello"],
    }

    entry = client.category_entry(1, 101)
    assert entry["id"] == 101
    assert transport.calls[-1]["path"] == (
        "/miniflux/v1/categories/1/entries/101"
    )

    assert transport.calls[0]["path"] == "/miniflux/v1/categories"


def test_feeds_crud_counters_refresh_and_scoped_entries() -> None:
    client, transport = make_client(
        {
            ("GET", "/miniflux/v1/feeds"): json_response("feeds.json"),
            ("GET", "/miniflux/v1/feeds/11"): json_response("feed.json"),
            ("POST", "/miniflux/v1/feeds"): json_response(
                "create_feed.json", 201
            ),
            ("PUT", "/miniflux/v1/feeds/11"): json_response("feed.json", 201),
            ("DELETE", "/miniflux/v1/feeds/11"): no_content(),
            ("GET", "/miniflux/v1/feeds/counters"): json_response(
                "feed_counters.json"
            ),
            ("PUT", "/miniflux/v1/feeds/11/refresh"): no_content(),
            ("PUT", "/miniflux/v1/feeds/refresh"): no_content(),
            ("PUT", "/miniflux/v1/feeds/11/mark-all-as-read"): no_content(),
            ("GET", "/miniflux/v1/feeds/11/entries"): json_response(
                "entries.json"
            ),
            (
                "GET",
                "/miniflux/v1/feeds/11/entries/101",
            ): json_response("entry.json"),
        }
    )

    feeds = client.feeds()
    assert [feed["title"] for feed in feeds] == [
        "Example Feed",
        "Another Feed",
    ]
    assert client.feed(11)["id"] == 11

    created = client.create_feed(
        "https://example.com/new.xml",
        category_id=2,
        user_agent="miniread-test",
    )
    assert created == {"feed_id": 42}
    assert json.loads(transport.calls[-1]["body"]) == {
        "feed_url": "https://example.com/new.xml",
        "category_id": 2,
        "user_agent": "miniread-test",
    }

    updated = client.update_feed(11, title="Example Feed (updated)")
    assert updated["id"] == 11
    assert json.loads(transport.calls[-1]["body"]) == {
        "title": "Example Feed (updated)"
    }

    client.update_feed(11, category_id=2, title=None)
    assert json.loads(transport.calls[-1]["body"]) == {"category_id": 2}

    assert client.delete_feed(11) is None
    counters = client.feed_counters()
    assert counters == {"reads": {"12": 1}, "unreads": {"11": 1}}

    assert client.refresh_feed(11) is None
    assert client.refresh_all_feeds() is None
    assert client.mark_feed_read(11) is None

    page = client.feed_entries(
        11,
        status="read",
        direction="asc",
        offset=5,
        starred=False,
    )
    assert page["total"] == 2
    query = urllib.parse.parse_qs(
        transport.calls[-1]["query"], keep_blank_values=True
    )
    assert query == {
        "status": ["read"],
        "direction": ["asc"],
        "offset": ["5"],
        "starred": ["false"],
    }

    assert client.feed_entry(11, 101)["id"] == 101
    assert transport.calls[-1]["path"] == (
        "/miniflux/v1/feeds/11/entries/101"
    )


def test_discover_posts_url_and_returns_subscriptions() -> None:
    payload = [
        {
            "title": "Example Feed",
            "url": "https://example.com/feed.xml",
            "type": "rss",
        },
        {
            "title": "Comments",
            "url": "https://example.com/comments.xml",
            "type": "atom",
        },
    ]
    client, transport = make_client(
        {
            ("POST", "/miniflux/v1/discover"): Response(
                status=200,
                headers={"Content-Type": "application/json"},
                body=json.dumps(payload).encode("utf-8"),
            )
        }
    )

    subscriptions = client.discover("https://example.com/")

    assert subscriptions == payload
    call = transport.only_call()
    assert call["method"] == "POST"
    assert call["path"] == "/miniflux/v1/discover"
    assert json.loads(call["body"]) == {"url": "https://example.com/"}
    assert call["headers"]["X-Auth-Token"] == "unit-test-token"


def test_discover_not_found_raises_api_error_with_server_message() -> None:
    client, _ = make_client(
        {
            ("POST", "/miniflux/v1/discover"): Response(
                status=404,
                headers={"Content-Type": "application/json"},
                body=b'{"error_message":"no subscription found"}',
            )
        }
    )

    with pytest.raises(ApiError) as excinfo:
        client.discover_subscriptions("https://example.com/none")

    assert excinfo.value.status == 404
    assert excinfo.value.error_message == "no subscription found"


def test_entries_query_encoding_and_mutations() -> None:
    client, transport = make_client(
        {
            ("GET", "/miniflux/v1/entries"): json_response("entries.json"),
            ("GET", "/miniflux/v1/entries/101"): json_response("entry.json"),
            ("PUT", "/miniflux/v1/entries"): no_content(),
            ("PUT", "/miniflux/v1/entries/101/bookmark"): no_content(),
            ("PUT", "/miniflux/v1/entries/101/star"): no_content(),
            ("POST", "/miniflux/v1/entries/101/save"): no_content(202),
            (
                "GET",
                "/miniflux/v1/entries/101/fetch-content",
            ): json_response("fetch_content.json"),
            ("PUT", "/miniflux/v1/entries/101"): json_response(
                "entry.json", 201
            ),
        }
    )

    page = client.entries(
        status=["unread", "read"],
        order="published_at",
        direction="desc",
        limit=50,
        offset=10,
        feed_id=11,
        category_id=2,
        starred=True,
        search="café & tea/x",
        before=1700000000,
        after=1600000000,
        before_entry_id=102,
        after_entry_id=100,
    )
    assert page["total"] == 2
    assert len(page["entries"]) == 2
    entries_call = transport.calls[-1]
    assert entries_call["query"] == (
        "status=unread&status=read&order=published_at&direction=desc"
        "&limit=50&offset=10&feed_id=11&category_id=2&starred=true"
        "&search=caf%C3%A9%20%26%20tea%2Fx&before=1700000000"
        "&after=1600000000&before_entry_id=102&after_entry_id=100"
    )

    entry = client.entry(101)
    assert entry["id"] == 101
    assert module_url_path(transport.calls[-1]["url"]) == (
        "/miniflux/v1/entries/101"
    )

    assert client.set_entries_status([101, 102], "read") is None
    status_call = transport.calls[-1]
    assert status_call["method"] == "PUT"
    assert status_call["path"] == "/miniflux/v1/entries"
    assert json.loads(status_call["body"]) == {
        "entry_ids": [101, 102],
        "status": "read",
    }

    assert client.toggle_bookmark(101) is None
    assert transport.calls[-1]["path"] == "/miniflux/v1/entries/101/bookmark"
    assert client.toggle_starred(101) is None
    assert transport.calls[-1]["path"] == "/miniflux/v1/entries/101/star"

    assert client.save_entry(101) is None
    save_call = transport.calls[-1]
    assert save_call["method"] == "POST"
    assert save_call["body"] is None

    content = client.fetch_content(101)
    assert content == {
        "content": (
            '<p>Hello <a href="https://example.com/1">world</a>. '
            "Fetched from the original site.</p>"
        ),
        "reading_time": 1,
    }
    assert transport.calls[-1]["query"] == ""

    content = client.fetch_content(101, update_content=True)
    assert content["reading_time"] == 1
    assert transport.calls[-1]["query"] == "update_content=true"

    updated = client.update_entry(101, title="New title")
    assert updated["id"] == 101
    assert json.loads(transport.calls[-1]["body"]) == {"title": "New title"}
    client.update_entry(101, content="<p>Body</p>", title=None)
    assert json.loads(transport.calls[-1]["body"]) == {"content": "<p>Body</p>"}


def module_url_path(url: str) -> str:
    return urllib.parse.urlsplit(url).path


def test_export_opml_returns_raw_text() -> None:
    xml = fixture_bytes("export.opml").decode("utf-8")
    transport = FixtureTransport(
        {
            ("GET", "/miniflux/v1/export"): Response(
                status=200,
                headers={"Content-Type": "text/xml; charset=utf-8"},
                body=fixture_bytes("export.opml"),
            )
        }
    )
    client = Client(BASE_URL, "unit-test-token", transport=transport)

    result = client.export_opml()

    assert result == xml
    assert "<opml" in result
    call = transport.only_call()
    assert call["headers"]["Accept"].startswith("application/xml")
    assert call["headers"]["X-Auth-Token"] == "unit-test-token"


def test_import_opml_posts_raw_xml_and_decodes_json() -> None:
    xml = fixture_bytes("export.opml")
    transport = FixtureTransport(
        {
            ("POST", "/miniflux/v1/import"): Response(
                status=201,
                headers={"Content-Type": "application/json"},
                body=b'{"message":"Feeds imported successfully"}',
            )
        }
    )
    client = Client(BASE_URL, "unit-test-token", transport=transport)

    result = client.import_opml(xml)

    assert result == {"message": "Feeds imported successfully"}
    call = transport.only_call()
    assert call["method"] == "POST"
    assert call["path"] == "/miniflux/v1/import"
    assert call["headers"]["Content-Type"] == "text/xml; charset=utf-8"
    assert call["headers"]["Accept"] == "application/json"
    assert call["headers"]["X-Auth-Token"] == "unit-test-token"
    assert call["body"] == xml


def test_client_raises_http_error_for_non_2xx() -> None:
    client, _ = make_client(
        {
            ("GET", "/miniflux/v1/me"): Response(
                status=401,
                headers={"Content-Type": "application/json"},
                body=b'{"error_message":"access unauthorized"}',
            )
        }
    )

    with pytest.raises(HttpError) as excinfo:
        client.me()

    error = excinfo.value
    assert isinstance(error, ApiError)
    assert error.status == 401
    assert error.error_message == "access unauthorized"
    assert "access unauthorized" in str(error)


def test_mark_user_as_read_puts_mark_all_as_read_endpoint() -> None:
    client, transport = make_client(
        {
            ("PUT", "/miniflux/v1/users/7/mark-all-as-read"): no_content(),
        }
    )

    assert client.mark_user_as_read(7) is None
    call = transport.calls[-1]
    assert call["method"] == "PUT"
    assert call["path"] == "/miniflux/v1/users/7/mark-all-as-read"
    assert call["body"] is None
    assert call["headers"]["X-Auth-Token"] == "unit-test-token"
