"""Command-line entry point for miniread.

Loads and validates the configuration, dispatches the command-line actions
(``--dump-url``, ``--rebuild-cache``) and starts the curses application.
Runtime modules are imported lazily so missing Python dependencies produce
a clear diagnostic instead of a traceback.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from typing import Any

from .options import PROGRAM, build_parser, parse_args

__all__ = ["PROGRAM", "build_parser", "main"]


def _error(message: object) -> None:
    print(f"{PROGRAM}: {' '.join(str(message).split())}", file=sys.stderr)


def _report_missing_dependency(exc: ImportError) -> None:
    name = getattr(exc, "name", None)
    detail = str(exc).strip()
    if name:
        message = f"missing required dependency '{name}'"
        if detail and detail != f"No module named '{name}'":
            message += f": {detail}"
    else:
        message = f"missing required dependency: {detail or exc}"
    _error(
        f"{message} "
        "(install it with pip or your system package manager)"
    )


def _run_app(config: Any) -> int:
    from .api import Client
    from .app import App
    from .cache import Cache, CacheError
    from .config import ConfigError
    from .http import HttpError, NetworkError
    from .tui.term import Terminal

    try:
        cache = Cache()
    except CacheError as exc:
        _error(exc)
        return 2
    try:
        try:
            client = Client.from_config(config)
        except ValueError as exc:
            _error(exc)
            return 2
        try:
            app = App(config, client, cache)
        except ConfigError as exc:
            _error(exc)
            return 2
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            _error("standard input/output is not a terminal")
            return 2
        try:
            with Terminal() as term:
                return app.run(term)
        except KeyboardInterrupt:
            return 130
        except ImportError as exc:
            _report_missing_dependency(exc)
            return 2
        except (CacheError, ConfigError, HttpError, NetworkError, ValueError) as exc:
            _error(exc)
            return 1
        except Exception as exc:  # terminal already restored by Terminal
            _error(exc)
            return 1
    finally:
        cache.close()


def _dispatch(args: Any) -> int:
    from .config import ConfigError, load_config
    from .http import HttpError, NetworkError

    try:
        config = load_config(
            args.config,
            env=os.environ,
            warn=lambda message: print(
                f"{PROGRAM}: warning: {' '.join(message.split())}",
                file=sys.stderr,
            ),
            token=args.token,
            url=args.url,
        )
    except ConfigError as exc:
        _error(exc)
        return 2

    if args.dump_url:
        print(config.server.url)
        return 0

    if args.rebuild_cache:
        from .api import Client
        from .cache import Cache, CacheError, rebuild_cache

        if not config.server.api_token:
            _error(
                "no API token configured; set [server] api_token or "
                "api_token_from_file (or use --token)"
            )
            return 2
        try:
            cache = Cache()
        except CacheError as exc:
            _error(exc)
            return 2
        try:
            client = Client.from_config(config)
            stats = rebuild_cache(client, cache)
        except (CacheError, HttpError, NetworkError, ValueError) as exc:
            _error(exc)
            return 2
        finally:
            cache.close()
        print(
            "cache rebuilt: "
            f"{stats.categories} categories, "
            f"{stats.feeds} feeds, "
            f"{stats.entries} entries"
        )
        return 0

    if not config.server.api_token:
        _error(
            "no API token configured; set [server] api_token or "
            "api_token_from_file (or use --token)"
        )
        return 2
    return _run_app(config)


def main(argv: Sequence[str] | None = None) -> int:
    """Run miniread and return a process exit status."""
    args = parse_args(argv)
    try:
        return _dispatch(args)
    except ImportError as exc:
        _report_missing_dependency(exc)
        return 2
