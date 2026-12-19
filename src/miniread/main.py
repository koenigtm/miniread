"""Command-line entry point for miniread.

M1 loads and validates the configuration and implements ``--dump-url``.
``--rebuild-cache`` is parsed here and is wired to the cache in M3; the
curses application starts in M5.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence

from .config import ConfigError, load_config
from .options import PROGRAM, build_parser, parse_args

__all__ = ["PROGRAM", "build_parser", "main"]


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
        print(f"{PROGRAM}: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2

    if args.dump_url:
        print(config.server.url)
        return 0

    if args.rebuild_cache:
        # M3 wires this to cache rebuild; M1 only recognises the option.
        return 0

    # M5 will start the application shell here.
    return 0
