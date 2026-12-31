"""Minimal HTTP client layer for the Miniflux API.

This module wraps the standard-library HTTP client (:mod:`urllib.request`,
:mod:`http.client` and :mod:`ssl`) in a small, testable request helper.
It handles base-URL joining (including deployments under a sub-path such as
``/miniflux``), token authentication (``X-Auth-Token``), JSON encoding and
decoding, timeouts and typed errors.

Unit tests inject an alternative *transport* function (see :data:`Transport`)
so no network access is needed.  Production code uses
:func:`default_transport`, which is built on :mod:`urllib.request`.
"""

from __future__ import annotations

import builtins
import http
import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import __version__

__all__ = [
    "ApiError",
    "HttpClient",
    "HttpError",
    "NetworkError",
    "Response",
    "TimeoutError",
    "Transport",
    "default_transport",
    "encode_query",
    "join_url",
]


class HttpError(Exception):
    """Base class for errors caused by an HTTP exchange with the server.

    ``status`` is the HTTP status code when one was received (it may be
    ``None`` for an invalid response that never had a meaningful status).
    ``body`` contains the decoded response body, when available.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        body: str = "",
        url: str = "",
        method: str = "",
        error_message: str | None = None,
        reason: str = "",
    ) -> None:
        super().__init__(message)
        self.status = status
        self.body = body
        self.url = url
        self.method = method
        self.error_message = error_message
        self.reason = reason

    @property
    def status_code(self) -> int | None:
        """Alias for :attr:`status` (matches common HTTP client naming)."""
        return self.status


class ApiError(HttpError):
    """The server answered with a non-2xx status or an invalid JSON body.

    Miniflux error responses are JSON objects of the form
    ``{"error_message": "..."}``.  The message is extracted once here and
    exposed as :attr:`error_message`; the full raw body remains available as
    :attr:`body`.
    """


class NetworkError(Exception):
    """The request could not be completed at the transport level."""


class TimeoutError(NetworkError):
    """The request timed out before the server answered."""


@dataclass(frozen=True)
class Response:
    """A raw HTTP response as returned by a :data:`Transport`."""

    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""
    url: str = ""


# Transport signature: (method, url, headers, body, timeout) -> Response.
# The default transport translates urllib exceptions into NetworkError /
# TimeoutError and returns HTTP error statuses as normal Response objects so
# status handling is centralised in HttpClient.
Transport = Callable[
    [str, str, Mapping[str, str], bytes | None, float],
    Response,
]


def _encode_scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def encode_query(
    query: Mapping[str, object]
    | Sequence[tuple[str, object]]
    | None,
) -> str:
    """Encode query parameters, preserving order and percent-encoding values.

    ``None`` values are omitted.  Sequences of values for one key produce
    repeated parameters (``status=read&status=unread``), as Miniflux expects
    for the ``status`` filter.  ``True``/``False`` become ``true``/``false``.
    Spaces are encoded as ``%20`` (rather than ``+``) and slashes, ampersands,
    equals signs and non-ASCII characters are percent-encoded as UTF-8.
    """
    if not query:
        return ""

    items: list[tuple[str, str]] = []
    if isinstance(query, Mapping):
        pairs = query.items()
    else:
        pairs = query

    for key, value in pairs:
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            for item in value:
                if item is not None:
                    items.append((str(key), _encode_scalar(item)))
        else:
            items.append((str(key), _encode_scalar(value)))

    if not items:
        return ""
    return urllib.parse.urlencode(items, doseq=True, quote_via=urllib.parse.quote)


def join_url(base_url: str, path: str) -> str:
    """Join a base URL (possibly with a sub-path) and an API path.

    ``join_url("http://host/miniflux", "/v1/me")`` yields
    ``"http://host/miniflux/v1/me"``.  Trailing slashes on the base and
    leading slashes on the path are normalised so the deployment sub-path is
    always preserved.
    """
    base = base_url.strip().rstrip("/")
    suffix = path.lstrip("/")
    if not suffix:
        return base
    return f"{base}/{suffix}"


def _read_stream(stream: Any) -> bytes:
    try:
        return stream.read()
    except Exception:  # pragma: no cover - defensive cleanup path
        return b""


def default_transport(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes | None,
    timeout: float,
) -> Response:
    """Perform a request with :mod:`urllib.request`.

    HTTP error statuses are returned as :class:`Response` objects (rather
    than raised) so :class:`HttpClient` can build one consistent error type.
    Connection/TLS failures become :class:`NetworkError`; timeouts become
    :class:`TimeoutError`.
    """
    request = urllib.request.Request(
        url,
        data=body,
        headers=dict(headers),
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as stream:
            return Response(
                status=stream.status,
                headers=dict(stream.headers.items()),
                body=stream.read(),
                url=stream.geturl(),
            )
    except urllib.error.HTTPError as exc:
        try:
            error_body = exc.read()
        except Exception:
            error_body = b""
        error_headers: Mapping[str, str] = {}
        if exc.headers is not None:
            error_headers = dict(exc.headers.items())
        return Response(
            status=exc.code,
            headers=error_headers,
            body=error_body,
            url=exc.geturl() or url,
        )
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (builtins.TimeoutError, socket.timeout)):
            raise TimeoutError(
                f"{method} {url} timed out after {timeout:g}s"
            ) from exc
        raise NetworkError(f"{method} {url} failed: {reason}") from exc
    except (builtins.TimeoutError, socket.timeout) as exc:
        raise TimeoutError(f"{method} {url} timed out after {timeout:g}s") from exc
    except OSError as exc:
        raise NetworkError(f"{method} {url} failed: {exc}") from exc


def _decode_body(body: bytes) -> str:
    return body.decode("utf-8", errors="replace")


def _extract_error_message(body_text: str) -> str | None:
    """Extract Miniflux's ``error_message`` from a JSON error body.

    This is the single place that knows the error-object key, so all API
    errors expose it consistently.
    """
    if not body_text.strip():
        return None
    try:
        parsed = json.loads(body_text)
    except (json.JSONDecodeError, ValueError):
        return None
    if isinstance(parsed, dict):
        message = parsed.get("error_message")
        if isinstance(message, str) and message.strip():
            return message.strip()
    return None


class HttpClient:
    """Small JSON-over-HTTP client for one Miniflux base URL.

    ``transport`` is injectable for tests; when omitted,
    :func:`default_transport` is used.
    """

    def __init__(
        self,
        base_url: str,
        token: str = "",
        timeout: float = 15.0,
        *,
        transport: Transport | None = None,
    ) -> None:
        base = base_url.strip().rstrip("/")
        parts = urllib.parse.urlsplit(base)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"invalid base URL: {base_url!r}")
        if timeout <= 0:
            raise ValueError(f"timeout must be positive, got {timeout!r}")
        self.base_url = base
        self.token = token
        self.timeout = float(timeout)
        self.transport: Transport = transport or default_transport

    def _headers(
        self,
        headers: Mapping[str, str] | None,
        *,
        has_body: bool,
        accept: str,
    ) -> dict[str, str]:
        result: dict[str, str] = {
            "User-Agent": f"miniread/{__version__}",
            "Accept": accept,
        }
        if self.token:
            result["X-Auth-Token"] = self.token
        if has_body:
            result["Content-Type"] = "application/json"
        if headers:
            result.update(headers)
        return result

    @staticmethod
    def _with_url(response: Response, url: str) -> Response:
        if response.url:
            return response
        return Response(
            status=response.status,
            headers=response.headers,
            body=response.body,
            url=url,
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, object]
        | Sequence[tuple[str, object]]
        | None = None,
        json_body: Any = None,
        has_json_body: bool | None = None,
        raw_body: bytes | str | None = None,
        headers: Mapping[str, str] | None = None,
        accept: str = "application/json",
    ) -> Response:
        """Send one HTTP request and return its :class:`Response`.

        Non-2xx responses raise :class:`ApiError` (a :class:`HttpError`) with
        status, raw body and parsed Miniflux error message attached.
        """
        method = method.upper()
        url = join_url(self.base_url, path)
        encoded_query = encode_query(query)
        if encoded_query:
            url = f"{url}?{encoded_query}"

        if raw_body is not None:
            if has_json_body:
                raise ValueError("raw_body and json_body are mutually exclusive")
            body = (
                raw_body.encode("utf-8")
                if isinstance(raw_body, str)
                else bytes(raw_body)
            )
            has_body = True
        else:
            if has_json_body is None:
                has_json_body = json_body is not None
            has_body = bool(has_json_body)
            if has_body:
                body = json.dumps(
                    json_body,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            else:
                body = None

        request_headers = self._headers(
            headers,
            has_body=has_body,
            accept=accept,
        )
        response = self.transport(
            method,
            url,
            request_headers,
            body,
            self.timeout,
        )
        response = self._with_url(response, url)

        if not 200 <= response.status < 300:
            body_text = _decode_body(response.body)
            error_message = _extract_error_message(body_text)
            try:
                reason = http.HTTPStatus(response.status).phrase
            except ValueError:
                reason = ""
            detail = (
                error_message
                or body_text.strip()
                or reason
                or "request failed"
            )
            raise ApiError(
                f"{method} {url} -> HTTP {response.status}: {detail}",
                status=response.status,
                body=body_text,
                url=url,
                method=method,
                error_message=error_message,
                reason=reason,
            )
        return response

    def request_json(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, object]
        | Sequence[tuple[str, object]]
        | None = None,
        json_body: Any = None,
        has_json_body: bool | None = None,
        raw_body: bytes | str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """Send a request and decode its JSON response body.

        An empty 2xx body (for example ``204 No Content``) decodes to
        ``None``.  Invalid JSON raises :class:`ApiError`.
        """
        response = self.request(
            method,
            path,
            query=query,
            json_body=json_body,
            has_json_body=has_json_body,
            raw_body=raw_body,
            headers=headers,
        )
        try:
            body_text = response.body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApiError(
                f"{method} {response.url} returned a non-UTF-8 body: {exc}",
                status=response.status,
                body=_decode_body(response.body),
                url=response.url,
                method=method.upper(),
                reason="invalid response encoding",
            ) from exc
        if not body_text.strip():
            return None
        try:
            return json.loads(body_text)
        except json.JSONDecodeError as exc:
            raise ApiError(
                f"{method} {response.url} returned invalid JSON: {exc.msg}",
                status=response.status,
                body=body_text,
                url=response.url,
                method=method.upper(),
                reason="invalid JSON",
            ) from exc

    def request_text(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, object]
        | Sequence[tuple[str, object]]
        | None = None,
        headers: Mapping[str, str] | None = None,
        accept: str = "application/xml, text/xml, */*",
    ) -> str:
        """Send a request and return its response body as text."""
        response = self.request(
            method,
            path,
            query=query,
            headers=headers,
            accept=accept,
            has_json_body=False,
        )
        try:
            return response.body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApiError(
                f"{method} {response.url} returned a non-UTF-8 body: {exc}",
                status=response.status,
                body=_decode_body(response.body),
                url=response.url,
                method=method.upper(),
                reason="invalid response encoding",
            ) from exc

    def get_json(
        self,
        path: str,
        *,
        query: Mapping[str, object]
        | Sequence[tuple[str, object]]
        | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        return self.request_json("GET", path, query=query, headers=headers)

    def post_json(
        self,
        path: str,
        json_body: Any = None,
        *,
        query: Mapping[str, object]
        | Sequence[tuple[str, object]]
        | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        # POST endpoints sometimes accept an empty body (e.g. save-entry is
        # 202 Accepted with an empty response).  Only send a JSON body when
        # the caller supplied one.
        return self.request_json(
            "POST",
            path,
            query=query,
            json_body=json_body,
            has_json_body=json_body is not None,
            headers=headers,
        )

    def post_raw_json(
        self,
        path: str,
        raw_body: bytes | str,
        *,
        content_type: str = "application/octet-stream",
        query: Mapping[str, object]
        | Sequence[tuple[str, object]]
        | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """POST a raw (non-JSON-encoded) body and decode the JSON response."""
        request_headers = {"Content-Type": content_type}
        if headers:
            request_headers.update(headers)
        return self.request_json(
            "POST",
            path,
            query=query,
            raw_body=raw_body,
            headers=request_headers,
        )

    def put_json(
        self,
        path: str,
        json_body: Any = None,
        *,
        query: Mapping[str, object]
        | Sequence[tuple[str, object]]
        | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        return self.request_json(
            "PUT",
            path,
            query=query,
            json_body=json_body,
            has_json_body=json_body is not None,
            headers=headers,
        )

    def delete_json(
        self,
        path: str,
        *,
        query: Mapping[str, object]
        | Sequence[tuple[str, object]]
        | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        return self.request_json(
            "DELETE",
            path,
            query=query,
            has_json_body=False,
            headers=headers,
        )

    def get_text(
        self,
        path: str,
        *,
        query: Mapping[str, object]
        | Sequence[tuple[str, object]]
        | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> str:
        """GET a raw-text response (used for OPML export)."""
        return self.request_text("GET", path, query=query, headers=headers)
