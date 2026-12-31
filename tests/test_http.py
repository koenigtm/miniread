"""Unit tests for miniread.http (no network access)."""

from __future__ import annotations

import builtins
import email.message
import io
import json
import socket
import ssl
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from miniread.http import (
    ApiError,
    HttpClient,
    HttpError,
    NetworkError,
    Response,
    TimeoutError,
    default_transport,
    encode_query,
    join_url,
)

FIXTURES = Path(__file__).parent / "fixtures"


class RecordingTransport:
    def __init__(self, response: Response | Exception) -> None:
        self.response = response
        self.calls: list[dict[str, object]] = []

    def __call__(self, method, url, headers, body, timeout):  # noqa: ANN001
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
            }
        )
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def json_response(
    payload: object,
    status: int = 200,
    *,
    url: str = "",
) -> Response:
    return Response(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload).encode("utf-8"),
        url=url,
    )


def test_join_url_preserves_subpath_deployment() -> None:
    assert (
        join_url("http://eber/miniflux", "/v1/me")
        == "http://eber/miniflux/v1/me"
    )
    assert (
        join_url("http://eber/miniflux/", "/v1/me")
        == "http://eber/miniflux/v1/me"
    )
    assert (
        join_url("http://eber/miniflux", "v1/me")
        == "http://eber/miniflux/v1/me"
    )
    assert (
        join_url("https://example.test/a/b/", "/v1/feeds")
        == "https://example.test/a/b/v1/feeds"
    )
    assert join_url("https://example.test", "/") == "https://example.test"


def test_encode_query_percent_encodes_values_and_repeats_status() -> None:
    encoded = encode_query(
        [
            ("search", "café & tea/coffee?"),
            ("status", "read"),
            ("status", "unread"),
            ("starred", True),
            ("flag", False),
            ("ignored", None),
        ]
    )
    assert encoded == (
        "search=caf%C3%A9%20%26%20tea%2Fcoffee%3F"
        "&status=read&status=unread&starred=true&flag=false"
    )
    assert encode_query({}) == ""
    assert encode_query({"missing": None}) == ""
    assert encode_query({"values": ["a b", None, "c&d"]}) == (
        "values=a%20b&values=c%26d"
    )


def test_http_client_sends_auth_headers_json_body_query_and_timeout() -> None:
    transport = RecordingTransport(json_response({"id": 7}))
    client = HttpClient(
        "https://example.test/miniflux/",
        "unit-test-token",
        3.5,
        transport=transport,
    )

    result = client.post_json(
        "/v1/categories",
        {"title": "News & Views", "hide_globally": False},
        query={"counts": "true", "q": "x y"},
    )

    assert result == {"id": 7}
    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == (
        "https://example.test/miniflux/v1/categories"
        "?counts=true&q=x%20y"
    )
    assert call["timeout"] == 3.5
    headers = call["headers"]
    assert headers["X-Auth-Token"] == "unit-test-token"
    assert headers["Accept"] == "application/json"
    assert headers["Content-Type"] == "application/json"
    assert headers["User-Agent"].startswith("miniread/")
    assert json.loads(call["body"].decode("utf-8")) == {
        "title": "News & Views",
        "hide_globally": False,
    }


def test_http_client_omits_auth_header_when_token_empty_and_accepts_no_body() -> None:
    transport = RecordingTransport(
        Response(status=204, headers={}, body=b"", url="")
    )
    client = HttpClient("http://localhost:8080", "", 10, transport=transport)

    assert client.put_json("/v1/entries/1/bookmark") is None
    assert client.delete_json("/v1/entries/1") is None

    assert len(transport.calls) == 2
    put_call, delete_call = transport.calls
    assert put_call["method"] == "PUT"
    assert delete_call["method"] == "DELETE"
    for call in transport.calls:
        assert "X-Auth-Token" not in call["headers"]
        assert "Content-Type" not in call["headers"]
        assert call["body"] is None


def test_http_client_get_text_returns_raw_body_with_xml_accept() -> None:
    opml = (FIXTURES / "export.opml").read_bytes()
    transport = RecordingTransport(
        Response(
            status=200,
            headers={"Content-Type": "text/xml; charset=utf-8"},
            body=opml,
        )
    )
    client = HttpClient(
        "http://eber/miniflux", "unit-test-token", transport=transport
    )

    text = client.get_text("/v1/export")

    assert text == opml.decode("utf-8")
    call = transport.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "http://eber/miniflux/v1/export"
    assert call["headers"]["Accept"] == "application/xml, text/xml, */*"
    assert call["headers"]["X-Auth-Token"] == "unit-test-token"
    assert call["body"] is None


def test_http_client_post_raw_json_sends_body_verbatim_and_decodes_json() -> None:
    opml = (FIXTURES / "export.opml").read_text(encoding="utf-8")
    transport = RecordingTransport(
        json_response({"message": "Feeds imported successfully"}, status=201)
    )
    client = HttpClient(
        "http://eber/miniflux", "unit-test-token", transport=transport
    )

    result = client.post_raw_json(
        "/v1/import", opml, content_type="text/xml; charset=utf-8"
    )

    assert result == {"message": "Feeds imported successfully"}
    call = transport.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "http://eber/miniflux/v1/import"
    assert call["headers"]["Content-Type"] == "text/xml; charset=utf-8"
    assert call["headers"]["Accept"] == "application/json"
    assert call["headers"]["X-Auth-Token"] == "unit-test-token"
    assert call["body"] == opml.encode("utf-8")


def test_http_client_non_2xx_json_error_raises_api_error_with_details() -> None:
    transport = RecordingTransport(
        Response(
            status=401,
            headers={"Content-Type": "application/json"},
            body=b'{"error_message":"access unauthorized"}',
        )
    )
    client = HttpClient(
        "http://eber/miniflux", "bad-token", transport=transport
    )

    with pytest.raises(ApiError) as excinfo:
        client.get_json("/v1/me")

    error = excinfo.value
    assert isinstance(error, HttpError)
    assert error.status == 401
    assert error.status_code == 401
    assert error.error_message == "access unauthorized"
    assert error.body == '{"error_message":"access unauthorized"}'
    assert error.method == "GET"
    assert error.url == "http://eber/miniflux/v1/me"
    assert error.reason == "Unauthorized"
    assert "HTTP 401" in str(error)
    assert "access unauthorized" in str(error)
    assert "bad-token" not in str(error)


def test_http_client_non_2xx_plain_text_error_includes_status_and_body() -> None:
    transport = RecordingTransport(
        Response(status=503, headers={}, body=b"upstream unavailable")
    )
    client = HttpClient("http://eber/miniflux", transport=transport)

    with pytest.raises(ApiError) as excinfo:
        client.get_json("/v1/feeds")

    error = excinfo.value
    assert error.status == 503
    assert error.body == "upstream unavailable"
    assert error.error_message is None
    assert "HTTP 503" in str(error)
    assert "upstream unavailable" in str(error)


def test_http_client_invalid_json_response_raises_api_error() -> None:
    transport = RecordingTransport(
        Response(status=200, headers={}, body=b"<html>not json</html>")
    )
    client = HttpClient("http://eber/miniflux", transport=transport)

    with pytest.raises(ApiError) as excinfo:
        client.get_json("/v1/me")

    error = excinfo.value
    assert error.status == 200
    assert error.reason == "invalid JSON"
    assert error.body == "<html>not json</html>"
    assert "invalid JSON" in str(error)


def test_http_client_invalid_utf8_response_raises_api_error() -> None:
    transport = RecordingTransport(
        Response(status=200, headers={}, body=b"\xff\xfe")
    )
    client = HttpClient("http://eber/miniflux", transport=transport)

    with pytest.raises(ApiError) as excinfo:
        client.get_json("/v1/me")
    assert excinfo.value.reason == "invalid response encoding"

    with pytest.raises(ApiError) as text_excinfo:
        client.get_text("/v1/export")
    assert text_excinfo.value.reason == "invalid response encoding"


def test_http_client_transport_errors_propagate() -> None:
    client = HttpClient(
        "http://eber/miniflux",
        transport=RecordingTransport(NetworkError("connection refused")),
    )
    with pytest.raises(NetworkError, match="connection refused"):
        client.get_json("/v1/me")

    timeout_client = HttpClient(
        "http://eber/miniflux",
        transport=RecordingTransport(TimeoutError("timed out")),
    )
    with pytest.raises(TimeoutError, match="timed out"):
        timeout_client.get_json("/v1/me")
    assert issubclass(TimeoutError, NetworkError)


def test_http_client_validates_base_url_and_timeout() -> None:
    for bad_url in ("", "localhost:8080", "ftp://example.test/miniflux"):
        with pytest.raises(ValueError, match="invalid base URL"):
            HttpClient(bad_url)
    with pytest.raises(ValueError, match="timeout must be positive"):
        HttpClient("http://localhost:8080", timeout=0)


def test_http_client_accepts_header_overrides_and_empty_body_204() -> None:
    transport = RecordingTransport(Response(status=204))
    client = HttpClient(
        "http://eber/miniflux", "token", transport=transport
    )
    assert (
        client.request_json(
            "PUT",
            "/v1/entries",
            json_body={"entry_ids": [1], "status": "read"},
            headers={"X-Custom": "yes"},
        )
        is None
    )
    call = transport.calls[0]
    assert call["headers"]["X-Custom"] == "yes"
    assert call["headers"]["Content-Type"] == "application/json"
    assert json.loads(call["body"]) == {
        "entry_ids": [1],
        "status": "read",
    }


def test_default_transport_returns_response_for_http_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = email.message.Message()
    headers["Content-Type"] = "application/json"
    http_error = urllib.error.HTTPError(
        "http://eber/miniflux/v1/me",
        401,
        "Unauthorized",
        headers,
        io.BytesIO(b'{"error_message":"access unauthorized"}'),
    )

    def fake_urlopen(request, timeout):  # noqa: ANN001
        assert request.full_url == "http://eber/miniflux/v1/me"
        assert timeout == 4.0
        raise http_error

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    response = default_transport(
        "GET",
        "http://eber/miniflux/v1/me",
        {"X-Auth-Token": "unit-test-token"},
        None,
        4.0,
    )
    assert isinstance(response, Response)
    assert response.status == 401
    assert response.headers["Content-Type"] == "application/json"
    assert response.body == b'{"error_message":"access unauthorized"}'
    assert response.url == "http://eber/miniflux/v1/me"


def test_default_transport_success_and_timeout_and_network_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeStream:
        status = 200
        headers = {"Content-Type": "application/json"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"id":7}'

        def geturl(self):
            return "http://eber/miniflux/v1/me"

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda request, timeout: FakeStream()
    )
    response = default_transport(
        "GET", "http://eber/miniflux/v1/me", {}, None, 5.0
    )
    assert response.status == 200
    assert response.body == b'{"id":7}'
    assert response.url == "http://eber/miniflux/v1/me"

    def raise_timeout_via_urlerror(request, timeout):  # noqa: ANN001
        raise urllib.error.URLError(socket.timeout("timed out"))

    monkeypatch.setattr(
        urllib.request, "urlopen", raise_timeout_via_urlerror
    )
    with pytest.raises(TimeoutError, match="timed out"):
        default_transport("GET", "http://eber/miniflux/v1/me", {}, None, 5.0)

    def raise_builtin_timeout(request, timeout):  # noqa: ANN001
        raise builtins.TimeoutError("slow")

    monkeypatch.setattr(urllib.request, "urlopen", raise_builtin_timeout)
    with pytest.raises(TimeoutError):
        default_transport("GET", "http://eber/miniflux/v1/me", {}, None, 5.0)

    def raise_network(request, timeout):  # noqa: ANN001
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr(urllib.request, "urlopen", raise_network)
    with pytest.raises(NetworkError, match="refused"):
        default_transport("GET", "http://eber/miniflux/v1/me", {}, None, 5.0)

    def raise_ssl(request, timeout):  # noqa: ANN001
        raise ssl.SSLError("certificate verify failed")

    monkeypatch.setattr(urllib.request, "urlopen", raise_ssl)
    with pytest.raises(NetworkError, match="certificate verify failed"):
        default_transport("GET", "http://eber/miniflux/v1/me", {}, None, 5.0)


def test_error_message_extraction_handles_non_object_or_non_string_json() -> None:
    for payload in (b"[]", b'{"error_message": 42}', b'{"other":"x"}'):
        transport = RecordingTransport(Response(status=400, body=payload))
        client = HttpClient("http://eber/miniflux", transport=transport)
        with pytest.raises(ApiError) as excinfo:
            client.get_json("/v1/feeds")
        assert excinfo.value.error_message is None
        assert excinfo.value.body == payload.decode("utf-8")
