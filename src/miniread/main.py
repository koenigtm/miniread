"""Command-line entry point for miniread.

M0 provides only the option skeleton: ``--help`` and ``--version``.  The
full option set, configuration loading and application startup are added
in M1 and later milestones.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from . import __version__

PROGRAM = "miniread"


def build_parser() -> argparse.ArgumentParser:
    """Return the top-level argument parser."""
    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        description="Console client for the Miniflux feed reader.",
    )
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run miniread and return a process exit status."""
    parser = build_parser()
    parser.parse_args(argv)
    return 0
