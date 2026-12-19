"""End-to-end CLI tests for M1 configuration handling."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from miniread import __version__

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def run_cli(
    *args: str,
    home: Path,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for key in ("MINIREAD_CONFIG", "XDG_CONFIG_HOME", "BROWSER"):
        env.pop(key, None)
    env["HOME"] = str(home)
    path = str(SRC)
    if env.get("PYTHONPATH"):
        path = os.pathsep.join([path, env["PYTHONPATH"]])
    env["PYTHONPATH"] = path
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "miniread", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def write_config(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    return path


def assert_one_line_diagnostic(result: subprocess.CompletedProcess[str]) -> str:
    assert result.returncode == 2
    assert result.stdout == ""
    stderr = result.stderr.strip()
    assert stderr.startswith("miniread: ")
    assert "Traceback" not in result.stderr
    assert len(stderr.splitlines()) == 1
    return stderr


def test_dump_url_from_explicit_config(tmp_path: Path) -> None:
    config = write_config(
        tmp_path / "config.ini",
        "[server]\nurl = https://miniflux.example.com/miniflux\n",
    )
    result = run_cli("--dump-url", "-c", str(config), home=tmp_path)

    assert result.returncode == 0
    assert result.stdout == "https://miniflux.example.com/miniflux\n"
    assert result.stderr == ""


def test_dump_url_defaults_without_config(tmp_path: Path) -> None:
    result = run_cli("--dump-url", home=tmp_path)

    assert result.returncode == 0
    assert result.stdout == "http://localhost:8080\n"
    assert result.stderr == ""


def test_dump_url_from_MINIREAD_CONFIG(tmp_path: Path) -> None:
    config = write_config(
        tmp_path / "env.ini",
        "[server]\nurl = http://env.example\n",
    )
    result = run_cli(
        "--dump-url",
        home=tmp_path,
        env_extra={"MINIREAD_CONFIG": str(config)},
    )

    assert result.returncode == 0
    assert result.stdout == "http://env.example\n"


def test_dump_url_from_XDG_CONFIG_HOME(tmp_path: Path) -> None:
    write_config(
        tmp_path / "xdg" / "miniread" / "config.ini",
        "[server]\nurl = http://xdg.example\n",
    )
    result = run_cli(
        "--dump-url",
        home=tmp_path,
        env_extra={"XDG_CONFIG_HOME": str(tmp_path / "xdg")},
    )

    assert result.returncode == 0
    assert result.stdout == "http://xdg.example\n"


def test_dump_url_from_home_default_path(tmp_path: Path) -> None:
    write_config(
        tmp_path / ".config" / "miniread" / "config.ini",
        "[server]\nurl = http://home.example\n",
    )
    result = run_cli("--dump-url", home=tmp_path)

    assert result.returncode == 0
    assert result.stdout == "http://home.example\n"


def test_cli_url_overrides_config_for_dump_url(tmp_path: Path) -> None:
    config = write_config(
        tmp_path / "config.ini",
        "[server]\nurl = http://configured.example\n",
    )
    for args in (
        ("-u", "http://cli.example"),
        ("-uhttp://cli.example",),
        ("--url", "http://cli.example"),
        ("--url=http://cli.example",),
    ):
        result = run_cli("--dump-url", "-c", str(config), *args, home=tmp_path)
        assert result.returncode == 0
        assert result.stdout == "http://cli.example\n"
        assert result.stderr == ""


def test_cli_token_skips_broken_token_file(tmp_path: Path) -> None:
    config = write_config(
        tmp_path / "config.ini",
        """
        [server]
        url = http://configured.example
        api_token_from_file = ~/missing-token
        """,
    )
    result = run_cli(
        "--dump-url",
        "-c",
        str(config),
        "-t",
        "cli-token",
        home=tmp_path,
    )

    assert result.returncode == 0
    assert result.stdout == "http://configured.example\n"
    assert result.stderr == ""


def test_token_file_warning_on_stderr(tmp_path: Path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("secret\n", encoding="utf-8")
    token_file.chmod(0o644)
    config = write_config(
        tmp_path / "config.ini",
        """
        [server]
        url = http://configured.example
        api_token_from_file = ~/token
        """,
    )
    result = run_cli("--dump-url", "-c", str(config), home=tmp_path)

    assert result.returncode == 0
    assert result.stdout == "http://configured.example\n"
    stderr = result.stderr.strip()
    assert stderr.startswith("miniread: warning: ")
    assert "0600" in stderr
    assert len(stderr.splitlines()) == 1


def test_token_file_0600_no_warning(tmp_path: Path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("secret\n", encoding="utf-8")
    token_file.chmod(0o600)
    config = write_config(
        tmp_path / "config.ini",
        """
        [server]
        url = http://configured.example
        api_token_from_file = ~/token
        """,
    )
    result = run_cli("--dump-url", "-c", str(config), home=tmp_path)

    assert result.returncode == 0
    assert result.stdout == "http://configured.example\n"
    assert result.stderr == ""


def test_version_and_help_work_with_broken_config(tmp_path: Path) -> None:
    broken = write_config(
        tmp_path / "broken.ini",
        "[server]\ntimeout = not-a-number\n",
    )
    env = {"MINIREAD_CONFIG": str(broken)}

    version = run_cli("--version", home=tmp_path, env_extra=env)
    assert version.returncode == 0
    assert version.stdout.strip() == f"miniread {__version__}"
    assert version.stderr == ""

    short_version = run_cli("-v", home=tmp_path, env_extra=env)
    assert short_version.returncode == 0
    assert short_version.stdout.strip() == f"miniread {__version__}"

    help_result = run_cli("--help", home=tmp_path, env_extra=env)
    assert help_result.returncode == 0
    assert "usage: miniread" in help_result.stdout
    assert "--dump-url" in help_result.stdout
    assert "--rebuild-cache" in help_result.stdout
    assert help_result.stderr == ""


@pytest.mark.parametrize(
    ("config_text", "fragment"),
    [
        ("[server]\ntimeout = nope\n", "timeout"),
        ("[reading]\nentry_page_size = nope\n", "entry_page_size"),
        ("[reading]\nopen_read_on_next_unread = sometimes\n", "boolean"),
        ("url = http://missing-section.example\n", "no section headers"),
        ("[server]\nunknown_option = 1\n", "unknown option"),
        ("[mystery]\nfoo = bar\n", "unknown section [mystery]"),
        ("[server]\nurl =\n", "must not be empty"),
        ("[keybindings]\nnot_a_pair = x\n", "screen.action"),
    ],
)
def test_broken_config_gives_one_line_error_exit_2(
    tmp_path: Path, config_text: str, fragment: str
) -> None:
    config = write_config(tmp_path / "broken.ini", config_text)
    result = run_cli("--dump-url", "-c", str(config), home=tmp_path)

    stderr = assert_one_line_diagnostic(result)
    assert fragment in stderr


def test_missing_explicit_config_gives_one_line_error_exit_2(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.ini"
    result = run_cli("--dump-url", "-c", str(missing), home=tmp_path)

    stderr = assert_one_line_diagnostic(result)
    assert "not found" in stderr
    assert str(missing) in stderr


def test_rebuild_cache_flag_is_accepted(tmp_path: Path) -> None:
    result = run_cli("--rebuild-cache", home=tmp_path)

    assert result.returncode == 0
    assert result.stderr == ""
