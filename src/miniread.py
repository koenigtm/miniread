#!/usr/bin/env python3
"""Executable launcher for running miniread directly from a source tree.

This file makes it possible to run the application without installing it,
for example by symlinking it onto ``PATH``::

    ln -s /opt/miniread/src/miniread.py ~/.local/bin/miniread
    miniread

It resolves its own location so the symlink works from any directory.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

try:
    from miniread.main import main
except ImportError as exc:  # pragma: no cover - defensive top-level guard
    name = getattr(exc, "name", None)
    detail = str(exc).strip()
    if name:
        message = f"missing required dependency '{name}'"
        if detail and detail != f"No module named '{name}'":
            message += f": {detail}"
    else:
        message = f"missing required dependency: {detail or exc}"
    print(
        f"miniread: {' '.join(message.split())} "
        "(install it with pip or your system package manager)",
        file=sys.stderr,
    )
    raise SystemExit(2) from None

if __name__ == "__main__":
    raise SystemExit(main())
