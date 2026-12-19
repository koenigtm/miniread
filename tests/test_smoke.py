"""Smoke tests for the M0 package scaffolding."""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from pathlib import Path

from miniread import __version__
from miniread.main import main

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def run_module(*args: str) -> subprocess.CompletedProcess[str]:
    """Run ``python -m miniread`` against the source tree."""
    env = os.environ.copy()
    path = str(SRC)
    if env.get("PYTHONPATH"):
        path = os.pathsep.join([path, env["PYTHONPATH"]])
    env["PYTHONPATH"] = path
    return subprocess.run(
        [sys.executable, "-m", "miniread", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_help_exits_zero_and_prints_usage() -> None:
    result = run_module("--help")

    assert result.returncode == 0
    assert "usage: miniread" in result.stdout
    assert "--version" in result.stdout


def test_version_exits_zero() -> None:
    result = run_module("--version")

    assert result.returncode == 0
    assert result.stdout.strip() == f"miniread {__version__}"


def test_main_without_arguments_without_token_returns_2(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    for key in ("MINIREAD_CONFIG", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert main([]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    lines = captured.err.strip().splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("miniread: no API token configured")


def test_package_version_is_0_1_0() -> None:
    assert __version__ == "0.1.0"


def test_pyproject_metadata() -> None:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        project = tomllib.load(handle)["project"]

    assert project["name"] == "miniread"
    assert project["version"] == __version__
    assert project["requires-python"] == ">=3.11"
    assert project["dependencies"] == []
    assert project["scripts"]["miniread"] == "miniread.main:main"
    assert any(dep.startswith("pytest") for dep in project["optional-dependencies"]["test"])
