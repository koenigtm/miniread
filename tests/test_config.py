"""Unit tests for miniread.config (M1)."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from miniread.config import (
    DEFAULT_BROWSER,
    DEFAULT_URL,
    ConfigError,
    load_config,
    resolve_config_path,
)


def write_config(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    return path


def load_with_warnings(path: Path | None, *, env: dict[str, str] | None = None, **kwargs):
    warnings: list[str] = []
    config = load_config(path, env=env or {}, warn=warnings.append, **kwargs)
    return config, warnings


def test_defaults_when_default_config_missing(tmp_path: Path) -> None:
    config, warnings = load_with_warnings(None, env={"HOME": str(tmp_path)})

    assert config.path is None
    assert config.server.url == DEFAULT_URL == "http://localhost:8080"
    assert config.server.api_token == ""
    assert config.server.api_token_from_file == ""
    assert config.server.timeout == 15
    assert config.reading.browser == DEFAULT_BROWSER == "xdg-open %u"
    assert config.reading.sort_order == "published_at"
    assert config.reading.sort_direction == "desc"
    assert config.reading.feed_sort_order == "title"
    assert config.reading.feed_sort_direction == "asc"
    assert config.reading.entry_page_size == 100
    assert config.reading.open_read_on_next_unread is True
    assert config.behaviour.confirm_catchup is True
    assert config.rendering.text_width == 0
    assert config.rendering.html_renderer == ""
    assert config.keybindings == {}
    assert config.macros == {}
    assert warnings == []


def test_empty_config_file_uses_defaults(tmp_path: Path) -> None:
    path = write_config(tmp_path / "config.ini", "")
    config, warnings = load_with_warnings(path)

    assert config.path == path
    assert config.server.url == DEFAULT_URL
    assert config.reading.browser == DEFAULT_BROWSER
    assert warnings == []


def test_parse_all_documented_options(tmp_path: Path) -> None:
    path = write_config(
        tmp_path / "config.ini",
        """
        # top-level comment
        [server]
        url = https://miniflux.example.com/miniflux
        api_token = inline-secret   # inline hash comment
        timeout = 12.5              ; inline semicolon comment

        [reading]
        browser = firefox %u
        sort_order = title
        sort_direction = asc
        feed_sort_order = unread
        feed_sort_direction = desc
        entry_page_size = 42
        open_read_on_next_unread = false

        [behaviour]
        confirm_catchup = no

        [rendering]
        text_width = 88
        html_renderer = w3m -dump -T text/html %s

        [keybindings]
        # screen.action = key1, key2
        entrylist.open = o, RET
        feedlist.refresh = R
        entrylist.mark_read = m , r
        """,
    )

    config, warnings = load_with_warnings(path)

    assert warnings == []
    assert config.path == path
    assert config.server.url == "https://miniflux.example.com/miniflux"
    assert config.server.api_token == "inline-secret"
    assert config.server.api_token_from_file == ""
    assert config.server.timeout == 12.5
    assert config.reading.browser == "firefox %u"
    assert config.reading.sort_order == "title"
    assert config.reading.sort_direction == "asc"
    assert config.reading.feed_sort_order == "unread"
    assert config.reading.feed_sort_direction == "desc"
    assert config.reading.entry_page_size == 42
    assert config.reading.open_read_on_next_unread is False
    assert config.behaviour.confirm_catchup is False
    assert config.rendering.text_width == 88
    assert config.rendering.html_renderer == "w3m -dump -T text/html %s"
    assert config.keybindings == {
        "entrylist.open": ["o", "RET"],
        "feedlist.refresh": ["R"],
        "entrylist.mark_read": ["m", "r"],
    }


def test_parse_macros_preserves_trigger_case_and_normalises_expansions(
    tmp_path: Path,
) -> None:
    path = write_config(
        tmp_path / "config.ini",
        """
        [macros]
        gN = ENTER, m
        gn = j, ret
        z = PgUp , Ctrl-b
        """,
    )

    config, warnings = load_with_warnings(path)

    assert warnings == []
    assert config.macros == {
        "gN": ["ENTER", "m"],
        "gn": ["j", "ENTER"],
        "z": ["PGUP", "C-b"],
    }


def test_other_config_options_remain_case_insensitive_with_macros(
    tmp_path: Path,
) -> None:
    path = write_config(
        tmp_path / "config.ini",
        """
        [server]
        URL = https://case.example
        TIMEOUT = 9

        [reading]
        BROWSER = firefox %u

        [keybindings]
        EntryList.Open = o, RET

        [macros]
        gN = ENTER, m
        """,
    )

    config, warnings = load_with_warnings(path)

    assert warnings == []
    assert config.server.url == "https://case.example"
    assert config.server.timeout == 9
    assert config.reading.browser == "firefox %u"
    assert config.keybindings == {"entrylist.open": ["o", "RET"]}
    assert config.macros == {"gN": ["ENTER", "m"]}


def test_percent_sequences_are_literal(tmp_path: Path) -> None:
    path = write_config(
        tmp_path / "config.ini",
        """
        [reading]
        browser = custom %u %(name)s %s

        [rendering]
        html_renderer = render --fmt %(x)s %u
        """,
    )
    config, _ = load_with_warnings(path)

    assert config.reading.browser == "custom %u %(name)s %s"
    assert config.rendering.html_renderer == "render --fmt %(x)s %u"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("true", True),
        ("TRUE", True),
        ("yes", True),
        ("Yes", True),
        ("1", True),
        ("on", True),
        ("false", False),
        ("FALSE", False),
        ("no", False),
        ("No", False),
        ("0", False),
        ("off", False),
    ],
)
def test_boolean_spellings(tmp_path: Path, value: str, expected: bool) -> None:
    path = write_config(
        tmp_path / "config.ini",
        f"""
        [reading]
        open_read_on_next_unread = {value}

        [behaviour]
        confirm_catchup = {value}
        """,
    )
    config, warnings = load_with_warnings(path)

    assert warnings == []
    assert config.reading.open_read_on_next_unread is expected
    assert config.behaviour.confirm_catchup is expected


def test_browser_falls_back_to_BROWSER_env(tmp_path: Path) -> None:
    path = write_config(tmp_path / "config.ini", "[reading]\n")
    config, _ = load_with_warnings(path, env={"BROWSER": "firefox"})
    assert config.reading.browser == "firefox %u"

    config, _ = load_with_warnings(
        path, env={"BROWSER": "firefox --new-tab %u"}
    )
    assert config.reading.browser == "firefox --new-tab %u"


def test_configured_browser_beats_BROWSER_env(tmp_path: Path) -> None:
    path = write_config(
        tmp_path / "config.ini",
        "[reading]\nbrowser = chromium %u\n",
    )
    config, _ = load_with_warnings(path, env={"BROWSER": "firefox"})
    assert config.reading.browser == "chromium %u"


def test_resolve_config_path_precedence(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit.ini"
    env = {
        "HOME": str(tmp_path / "home"),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "MINIREAD_CONFIG": str(tmp_path / "env.ini"),
    }

    assert resolve_config_path(explicit, env=env) == explicit
    assert resolve_config_path(None, env=env) == tmp_path / "env.ini"
    assert (
        resolve_config_path(None, env={"XDG_CONFIG_HOME": str(tmp_path / "xdg")})
        == tmp_path / "xdg" / "miniread" / "config.ini"
    )
    assert (
        resolve_config_path(None, env={"HOME": str(tmp_path / "home")})
        == tmp_path / "home" / ".config" / "miniread" / "config.ini"
    )


def test_resolve_config_path_expands_tilde() -> None:
    assert resolve_config_path(
        "~/custom.ini", env={"HOME": "/srv/home"}
    ) == Path("/srv/home/custom.ini")
    assert resolve_config_path(
        None, env={"HOME": "/srv/home", "MINIREAD_CONFIG": "~/env.ini"}
    ) == Path("/srv/home/env.ini")


def test_miniread_config_env_is_used(tmp_path: Path) -> None:
    env_path = write_config(
        tmp_path / "env.ini",
        "[server]\nurl = http://from-env.example\n",
    )
    xdg_path = write_config(
        tmp_path / "xdg" / "miniread" / "config.ini",
        "[server]\nurl = http://from-xdg.example\n",
    )
    env = {
        "HOME": str(tmp_path / "home"),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "MINIREAD_CONFIG": str(env_path),
    }

    config, _ = load_with_warnings(None, env=env)
    assert config.server.url == "http://from-env.example"
    assert config.path == env_path

    env.pop("MINIREAD_CONFIG")
    config, _ = load_with_warnings(None, env=env)
    assert config.server.url == "http://from-xdg.example"
    assert config.path == xdg_path


def test_explicit_path_overrides_environment(tmp_path: Path) -> None:
    explicit = write_config(
        tmp_path / "explicit.ini",
        "[server]\nurl = http://explicit.example\n",
    )
    write_config(
        tmp_path / "env.ini",
        "[server]\nurl = http://from-env.example\n",
    )
    env = {"MINIREAD_CONFIG": str(tmp_path / "env.ini")}

    config, _ = load_with_warnings(explicit, env=env)
    assert config.server.url == "http://explicit.example"


def test_explicit_missing_config_is_an_error(tmp_path: Path) -> None:
    missing = tmp_path / "missing.ini"
    with pytest.raises(ConfigError) as excinfo:
        load_with_warnings(missing)

    assert "not found" in str(excinfo.value)
    assert str(missing) in str(excinfo.value)


def test_miniread_config_missing_is_an_error(tmp_path: Path) -> None:
    missing = tmp_path / "missing.ini"
    with pytest.raises(ConfigError, match="not found"):
        load_with_warnings(None, env={"MINIREAD_CONFIG": str(missing)})


def test_token_from_file_reads_and_expands_tilde(tmp_path: Path) -> None:
    token_path = tmp_path / "token"
    token_path.write_text("file-secret\n", encoding="utf-8")
    token_path.chmod(0o600)
    path = write_config(
        tmp_path / "config.ini",
        """
        [server]
        url = https://reader.example
        api_token_from_file = ~/token
        """,
    )

    config, warnings = load_with_warnings(path, env={"HOME": str(tmp_path)})

    assert config.server.api_token == "file-secret"
    assert config.server.api_token_from_file == "~/token"
    assert warnings == []


def test_token_from_file_world_readable_warns(tmp_path: Path) -> None:
    token_path = tmp_path / "token"
    token_path.write_text("file-secret\n", encoding="utf-8")
    token_path.chmod(0o644)
    path = write_config(
        tmp_path / "config.ini",
        "[server]\napi_token_from_file = ~/token\n",
    )

    config, warnings = load_with_warnings(path, env={"HOME": str(tmp_path)})

    assert config.server.api_token == "file-secret"
    assert len(warnings) == 1
    assert "0644" in warnings[0]
    assert "0600" in warnings[0]
    assert str(token_path) in warnings[0]


def test_token_from_file_group_readable_warns(tmp_path: Path) -> None:
    token_path = tmp_path / "token"
    token_path.write_text("file-secret\n", encoding="utf-8")
    token_path.chmod(0o640)
    path = write_config(
        tmp_path / "config.ini",
        "[server]\napi_token_from_file = ~/token\n",
    )

    config, warnings = load_with_warnings(path, env={"HOME": str(tmp_path)})

    assert config.server.api_token == "file-secret"
    assert len(warnings) == 1


def test_token_from_file_missing_is_error(tmp_path: Path) -> None:
    path = write_config(
        tmp_path / "config.ini",
        "[server]\napi_token_from_file = ~/missing-token\n",
    )

    with pytest.raises(ConfigError) as excinfo:
        load_with_warnings(path, env={"HOME": str(tmp_path)})

    message = str(excinfo.value)
    assert "api_token_from_file" in message
    assert "not found" in message


def test_token_from_file_empty_is_error(tmp_path: Path) -> None:
    token_path = tmp_path / "token"
    token_path.write_text("\n", encoding="utf-8")
    token_path.chmod(0o600)
    path = write_config(
        tmp_path / "config.ini",
        "[server]\napi_token_from_file = ~/token\n",
    )

    with pytest.raises(ConfigError, match="empty"):
        load_with_warnings(path, env={"HOME": str(tmp_path)})


def test_inline_token_takes_precedence_over_token_file(tmp_path: Path) -> None:
    path = write_config(
        tmp_path / "config.ini",
        """
        [server]
        api_token = inline-secret
        api_token_from_file = ~/does-not-exist
        """,
    )

    config, warnings = load_with_warnings(path, env={"HOME": str(tmp_path)})

    assert config.server.api_token == "inline-secret"
    assert warnings == []


def test_cli_token_overrides_config_and_skips_token_file(tmp_path: Path) -> None:
    path = write_config(
        tmp_path / "config.ini",
        """
        [server]
        api_token = inline-secret
        api_token_from_file = ~/does-not-exist
        """,
    )

    config, warnings = load_with_warnings(
        path, env={"HOME": str(tmp_path)}, token="cli-secret"
    )

    assert config.server.api_token == "cli-secret"
    assert warnings == []


def test_cli_url_overrides_config(tmp_path: Path) -> None:
    path = write_config(
        tmp_path / "config.ini",
        "[server]\nurl = https://configured.example\n",
    )

    config, _ = load_with_warnings(path, url="https://cli.example")

    assert config.server.url == "https://cli.example"


def test_cli_empty_url_is_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="--url"):
        load_with_warnings(None, env={"HOME": str(tmp_path)}, url="  ")


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("[bogus]\n", "unknown section [bogus]"),
        ("[server]\nnope = 1\n", "unknown option 'nope'"),
        ("[reading]\nunknown = 1\n", "unknown option 'unknown'"),
        ("[rendering]\ncolour = red\n", "unknown option 'colour'"),
        ("[DEFAULT]\nurl = http://x\n", "unknown section [DEFAULT]"),
        ("url = http://missing-section.example\n", "no section headers"),
        ("[server]\n[server]\n", "already exists"),
        ("[server]\nurl = http://a\nurl = http://b\n", "already exists"),
        ("[server]\ntimeout = soon\n", "timeout"),
        ("[server]\ntimeout = 0\n", "positive number"),
        ("[server]\ntimeout = -2\n", "positive number"),
        ("[server]\ntimeout = nan\n", "positive number"),
        ("[server]\ntimeout = inf\n", "positive number"),
        ("[server]\nurl =\n", "must not be empty"),
        ("[reading]\nentry_page_size = many\n", "entry_page_size"),
        ("[reading]\nentry_page_size = 0\n", ">= 1"),
        ("[reading]\nentry_page_size = -3\n", ">= 1"),
        ("[reading]\nsort_order = author\n", "sort_order"),
        ("[reading]\nsort_direction = up\n", "sort_direction"),
        ("[reading]\nfeed_sort_order = author\n", "feed_sort_order"),
        ("[reading]\nfeed_sort_direction = up\n", "feed_sort_direction"),
        ("[reading]\nopen_read_on_next_unread = perhaps\n", "boolean"),
        ("[behaviour]\nconfirm_catchup = maybe\n", "boolean"),
        ("[rendering]\ntext_width = wide\n", "text_width"),
        ("[rendering]\ntext_width = -1\n", ">= 0"),
        ("[keybindings]\nentrylist = o\n", "screen.action"),
        ("[keybindings]\n.open = o\n", "screen.action"),
        ("[keybindings]\nentrylist. = o\n", "screen.action"),
        ("[keybindings]\nentrylist.a.b = o\n", "screen.action"),
        ("[keybindings]\nentrylist.open =\n", "at least one key"),
        ("[keybindings]\nentrylist.open = , ,\n", "at least one key"),
        ("[macros]\ngN =\n", "at least one key"),
        ("[macros]\ngN = , ,\n", "at least one key"),
        ("[macros]\ngN = NOTAKEY\n", "unknown key name"),
        ("[macros]\ng N = ENTER\n", "whitespace"),
        ("[macros]\ngN ENTER\n", "parsing errors"),
        ("[macros]\n = ENTER\n", "parsing errors"),
    ],
)
def test_config_errors_are_single_line(
    tmp_path: Path, text: str, fragment: str
) -> None:
    path = write_config(tmp_path / "config.ini", text)

    with pytest.raises(ConfigError) as excinfo:
        load_with_warnings(path)

    message = str(excinfo.value)
    assert fragment in message
    assert "\n" not in message
    assert "\r" not in message
    assert path.name in message or fragment in message
