"""Command-line option parsing for miniread (standard-library argparse)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from . import __version__

PROGRAM = "miniread"


def build_parser() -> argparse.ArgumentParser:
    """Return the top-level miniread argument parser."""
    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        description="Console client for the Miniflux feed reader.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "-u",
        "--url",
        metavar="URL",
        help="Miniflux base URL (overrides config)",
    )
    parser.add_argument(
        "-t",
        "--token",
        metavar="TOKEN",
        help="API token (overrides config; avoid in shells)",
    )
    parser.add_argument(
        "-c",
        "--config",
        metavar="FILE",
        help="use an alternative configuration file",
    )
    parser.add_argument(
        "--rebuild-cache",
        action="store_true",
        help="wipe and refill the local cache, then exit",
    )
    parser.add_argument(
        "--dump-url",
        action="store_true",
        help="print the resolved server URL and exit",
    )
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="print version",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments.

    ``argparse`` accepts both ``-u URL``/``-uURL`` and
    ``--url URL``/``--url=URL`` forms (likewise for ``-t``/``-c``).
    """
    return build_parser().parse_args(argv)
