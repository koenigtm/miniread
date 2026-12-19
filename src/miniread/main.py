"""Command-line entry point for miniread.

M1 loads and validates the configuration and implements ``--dump-url``.
M3 implements ``--rebuild-cache``; the curses application starts in M5.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence

from .api import Client
from .cache import Cache, CacheError, rebuild_cache
from .config import ConfigError, load_config
from .http import HttpError, NetworkError
from .options import PROGRAM, build_parser, parse_args

__all__ = ["PROGRAM", "build_parser", "main"]


def _error(message: object) -> None:
    print(f"{PROGRAM}: {' '.join(str(message).split())}", file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    """Run miniread and return a process exit status."""
    args = parse_args(argv)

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

    # M5 will start the application shell here.
    return 0
