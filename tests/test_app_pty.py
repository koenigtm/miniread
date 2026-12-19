"""End-to-end pty tests for the M5 application shell (local fake server).

These run the real curses application inside a pseudo-terminal against an
in-process Miniflux-compatible HTTP fixture server.  The live-server
checkpoint verification is documented in MILESTONES.md; the gated live
suite remains in test_integration.py.
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import struct
import subprocess
import sys
import termios
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
FIXTURES = ROOT / "tests" / "fixtures"

_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_OSC_RE = re.compile(r"\x1b\].*?(?:\x07|\x1b\\)", re.DOTALL)
_ESC_RE = re.compile(r"\x1b[()][A-Z0-9]")


def strip_terminal(data: str) -> str:
    text = _OSC_RE.sub("", data)
    text = _CSI_RE.sub("", text)
    text = _ESC_RE.sub("", text)
    text = text.replace("\r", "\n")
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    return text


class FakeServer:
    """In-process Miniflux-compatible server for the pty tests."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.categories = json.loads((FIXTURES / "categories.json").read_text())
        self.feeds = json.loads((FIXTURES / "feeds.json").read_text())
        self.entries = json.loads((FIXTURES / "entries.json").read_text())
        self.unreads = {"11": 1}
        self.refresh_started = threading.Event()
        self.refresh_release = threading.Event()
        self.refresh_finished = threading.Event()
        self.block_refresh = False
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    def start(self) -> None:
        server_state = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def _send_json(self, payload: Any, status: int = 200) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_empty(self, status: int = 204) -> None:
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _record(self) -> tuple[str, str, urllib.parse.SplitResult]:
                parsed = urllib.parse.urlsplit(self.path)
                server_state.calls.append(
                    (
                        self.command,
                        parsed.path,
                        parsed.query,
                    )
                )
                return self.command, parsed.path, parsed

            def do_GET(self) -> None:  # noqa: N802
                method, path, parsed = self._record()
                if path == "/v1/categories":
                    self._send_json(server_state.categories)
                    return
                if path == "/v1/feeds":
                    self._send_json(server_state.feeds)
                    return
                if path == "/v1/feeds/counters":
                    self._send_json(
                        {
                            "reads": {},
                            "unreads": {
                                k: v for k, v in server_state.unreads.items() if v
                            },
                        }
                    )
                    return
                match = re.fullmatch(r"/v1/feeds/(\d+)/entries", path)
                if match or path == "/v1/entries":
                    query = urllib.parse.parse_qs(parsed.query)
                    feed_id = int(match.group(1)) if match else None
                    if feed_id is None and "feed_id" in query:
                        feed_id = int(query["feed_id"][0])
                    statuses = query.get("status")
                    entries = list(server_state.entries["entries"])
                    if feed_id is not None:
                        entries = [e for e in entries if e["feed_id"] == feed_id]
                    if statuses:
                        entries = [e for e in entries if e["status"] in statuses]
                    self._send_json(
                        {"total": len(entries), "entries": entries}
                    )
                    return
                if path == "/v1/me":
                    self._send_json(json.loads((FIXTURES / "me.json").read_text()))
                    return
                self._send_json({"error_message": "not found"}, status=404)

            def do_PUT(self) -> None:  # noqa: N802
                method, path, parsed = self._record()
                # Drain any request body (none expected).
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                if path == "/v1/feeds/refresh":
                    server_state.refresh_started.set()
                    if server_state.block_refresh:
                        server_state.refresh_release.wait(5.0)
                    server_state.refresh_finished.set()
                    self._send_empty(204)
                    return
                if re.fullmatch(r"/v1/feeds/\d+/refresh", path):
                    self._send_empty(204)
                    return
                if re.fullmatch(r"/v1/feeds/\d+/mark-all-as-read", path):
                    feed_id = int(path.split("/")[3])
                    server_state.unreads[str(feed_id)] = 0
                    self._send_empty(204)
                    return
                if re.fullmatch(r"/v1/categories/\d+/mark-all-as-read", path):
                    self._send_empty(204)
                    return
                if re.fullmatch(r"/v1/users/\d+/mark-all-as-read", path):
                    server_state.unreads = {k: 0 for k in server_state.unreads}
                    self._send_empty(204)
                    return
                self._send_json({"error_message": "not found"}, status=404)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self.refresh_release.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


class PtyProcess:
    def __init__(self, args: list[str], env: dict[str, str]) -> None:
        self.master, slave = pty.openpty()
        fcntl.ioctl(
            slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", 24, 100, 0, 0),
        )
        self.raw = bytearray()
        self.proc = subprocess.Popen(
            args,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            close_fds=True,
            start_new_session=True,
        )
        os.close(slave)

    @property
    def text(self) -> str:
        return strip_terminal(self.raw.decode("utf-8", errors="replace"))

    def read_once(self, timeout: float = 0.05) -> bool:
        ready, _, _ = select.select([self.master], [], [], timeout)
        if not ready:
            return False
        try:
            chunk = os.read(self.master, 65536)
        except OSError:
            return False
        if not chunk:
            return False
        self.raw.extend(chunk)
        return True

    def wait_for(
        self,
        predicate: Callable[[str], bool],
        *,
        timeout: float = 5.0,
    ) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            text = self.text
            if predicate(text):
                return text
            if self.proc.poll() is not None:
                # Drain remaining bytes before giving up.
                while self.read_once(0.01):
                    pass
                text = self.text
                if predicate(text):
                    return text
                break
            self.read_once(0.05)
        raise AssertionError(
            "timed out waiting for terminal output; tail:\n"
            + self.text[-2000:]
        )

    def send(self, data: str) -> None:
        os.write(self.master, data.encode("utf-8"))

    def wait_exit(self, timeout: float = 5.0) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.read_once(0.05)
            code = self.proc.poll()
            if code is not None:
                while self.read_once(0.01):
                    pass
                return code
        self.proc.kill()
        raise AssertionError(
            "process did not exit; tail:\n" + self.text[-2000:]
        )

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=2.0)
        try:
            os.close(self.master)
        except OSError:
            pass


@pytest.fixture
def fake_server():
    server = FakeServer()
    server.start()
    try:
        yield server
    finally:
        server.stop()


def make_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key in ("MINIREAD_CONFIG", "BROWSER"):
        env.pop(key, None)
    env["HOME"] = str(tmp_path / "home")
    Path(env["HOME"]).mkdir(parents=True, exist_ok=True)
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg-config")
    env["XDG_CACHE_HOME"] = str(tmp_path / "xdg-cache")
    env["TERM"] = "xterm-256color"
    env["LANG"] = "C.UTF-8"
    env["LC_ALL"] = "C.UTF-8"
    path = str(SRC)
    if env.get("PYTHONPATH"):
        path = os.pathsep.join([path, env["PYTHONPATH"]])
    env["PYTHONPATH"] = path
    return env


def run_miniread(server: FakeServer, tmp_path: Path) -> PtyProcess:
    env = make_env(tmp_path)
    return PtyProcess(
        [
            sys.executable,
            "-m",
            "miniread",
            "-u",
            f"http://127.0.0.1:{server.port}",
            "-t",
            "test-token",
        ],
        env,
    )


def test_pty_checkpoint5_feed_list_help_entries_refresh_and_quit(
    fake_server: FakeServer, tmp_path: Path
) -> None:
    proc = run_miniread(fake_server, tmp_path)
    try:
        # Feed list from the server, including counts, error badge and age.
        text = proc.wait_for(
            lambda t: "miniread — 2 feeds, 1 unread" in t
            and "Connected — 2 feeds, 1 unread" in t
            and "Example Feed" in t
            and "Another Feed" in t
            and "All" in t
            and "Reading" in t
            and "(fetch error ×1)" in t
        )
        assert "All" in text and "1 unread" in text
        assert {"/v1/categories", "/v1/feeds", "/v1/feeds/counters"} <= {
            path for _method, path, _query in fake_server.calls
        }

        # Cache database was created in the temporary XDG_CACHE_HOME only.
        cache_path = tmp_path / "xdg-cache" / "miniread" / "cache.db"
        assert cache_path.exists()

        # ? help overlay generated from live keymap, q closes it.
        proc.send("?")
        proc.wait_for(
            lambda t: "Help — Feed list" in t
            and "Global keys" in t
            and "Refresh all feeds (background)" in t
            and "Catch up all feeds" in t
        )
        proc.send("q")
        proc.wait_for(lambda t: "All — 1 unread — ? help, Q quit" in t)

        # Category jump 2 -> Reading, then j -> Another Feed.
        proc.send("2")
        proc.wait_for(lambda t: "Reading — 0 unread — ? help, Q quit" in t)
        proc.send("j")
        proc.wait_for(lambda t: "Another Feed — 0 unread — ? help, Q quit" in t)

        # Jump 1 -> All, j -> Example Feed, ENTER opens its entry list.
        proc.send("1")
        proc.wait_for(lambda t: "All — 1 unread — ? help, Q quit" in t)
        proc.send("j")
        proc.wait_for(lambda t: "Example Feed — 1 unread — ? help, Q quit" in t)
        proc.send("\r")
        proc.wait_for(
            lambda t: "Example Feed — unread —" in t
            and "1/1" in t
            and "Example entry one" in t
            and "Loaded 1 entries from Example Feed" in t
        )
        assert any(
            method == "GET" and path == "/v1/feeds/11/entries"
            for method, path, _query in fake_server.calls
        )
        query = next(
            query
            for method, path, query in fake_server.calls
            if method == "GET" and path == "/v1/feeds/11/entries"
        )
        assert "status=unread" in query
        # q returns to the feed list.
        proc.send("q")
        proc.wait_for(
            lambda t: "Example Feed — 1 unread — ? help, Q quit" in t
        )

        # R runs refresh-all in a background thread with a visible spinner;
        # the UI stays responsive (help opens while the request is blocked).
        fake_server.block_refresh = True
        proc.send("R")
        proc.wait_for(
            lambda t: "Refreshing all feeds" in t
            and any(
                marker in t
                for marker in (
                    "| Refreshing all feeds",
                    "/ Refreshing all feeds",
                    "- Refreshing all feeds",
                    "\\ Refreshing all feeds",
                )
            )
        )
        assert fake_server.refresh_started.wait(2.0)
        assert not fake_server.refresh_finished.is_set()
        proc.send("?")
        proc.wait_for(
            lambda t: "Global keys" in t and "Refresh all feeds (background)" in t
        )
        assert not fake_server.refresh_finished.is_set(), (
            "help opened only after the blocked refresh finished; "
            "the main loop was not responsive"
        )
        fake_server.refresh_release.set()
        assert fake_server.refresh_finished.wait(2.0)
        proc.wait_for(lambda t: "Refresh triggered for all feeds" in t)
        proc.send("q")
        proc.wait_for(
            lambda t: "Example Feed — 1 unread — ? help, Q quit" in t
        )

        # Command prompt accepts :help; q closes help.
        proc.send(":help\r")
        proc.wait_for(
            lambda t: "Help — Feed list" in t
            and "Global keys" in t
        )
        proc.send("q")
        proc.wait_for(
            lambda t: "Example Feed — 1 unread — ? help, Q quit" in t
        )

        # Q exits cleanly (exit 0) and restores the terminal.
        proc.send("Q")
        code = proc.wait_exit()
        raw = proc.raw.decode("utf-8", errors="replace")
        assert code == 0
        assert "Traceback" not in proc.text
        assert "\x1b[?25h" in raw or "\x1b[?1049l" in raw
        assert "\x1b[?1049l" in raw
    finally:
        fake_server.refresh_release.set()
        proc.close()


def test_pty_colon_quit_and_source_hook(
    fake_server: FakeServer, tmp_path: Path
) -> None:
    hook = tmp_path / "hook.py"
    hook.write_text("app.set_status('hook status ok')\n", encoding="utf-8")
    proc = run_miniread(fake_server, tmp_path)
    try:
        proc.wait_for(lambda t: "miniread — 2 feeds, 1 unread" in t)

        # :source executes a Python hook and displays its status.
        proc.send(":source " + str(hook) + "\r")
        proc.wait_for(lambda t: "hook status ok" in t)

        # Missing source file is a safe one-line error, app remains alive.
        proc.send(":source /no/such/miniread-hook.py\r")
        proc.wait_for(
            lambda t: "source: file not found" in t
            and "miniread-hook.py" in t
        )

        # :quit leaves cleanly and restores the terminal.
        proc.send(":quit\r")
        code = proc.wait_exit()
        raw = proc.raw.decode("utf-8", errors="replace")
        assert code == 0
        assert "Traceback" not in proc.text
        assert "\x1b[?1049l" in raw
    finally:
        proc.close()
