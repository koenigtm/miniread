"""Unit tests for miniread.options (M1)."""

from __future__ import annotations

import pytest

from miniread.options import build_parser, parse_args


def test_defaults() -> None:
    args = parse_args([])

    assert args.url is None
    assert args.token is None
    assert args.config is None
    assert args.rebuild_cache is False
    assert args.dump_url is False


@pytest.mark.parametrize(
    "argv",
    [
        ["-u", "http://example.test"],
        ["-uhttp://example.test"],
        ["--url", "http://example.test"],
        ["--url=http://example.test"],
    ],
)
def test_url_forms(argv: list[str]) -> None:
    assert parse_args(argv).url == "http://example.test"


@pytest.mark.parametrize(
    "argv",
    [
        ["-t", "secret-token"],
        ["-tsecret-token"],
        ["--token", "secret-token"],
        ["--token=secret-token"],
    ],
)
def test_token_forms(argv: list[str]) -> None:
    assert parse_args(argv).token == "secret-token"


@pytest.mark.parametrize(
    "argv",
    [
        ["-c", "/tmp/miniread.ini"],
        ["-c/tmp/miniread.ini"],
        ["--config", "/tmp/miniread.ini"],
        ["--config=/tmp/miniread.ini"],
    ],
)
def test_config_forms(argv: list[str]) -> None:
    assert parse_args(argv).config == "/tmp/miniread.ini"


def test_flags_and_combined_options() -> None:
    args = parse_args(
        [
            "--rebuild-cache",
            "--dump-url",
            "-uhttps://host/miniflux",
            "-tTOKEN",
            "-c/tmp/c.ini",
        ]
    )

    assert args.rebuild_cache is True
    assert args.dump_url is True
    assert args.url == "https://host/miniflux"
    assert args.token == "TOKEN"
    assert args.config == "/tmp/c.ini"


def test_parser_has_documented_options() -> None:
    help_text = build_parser().format_help()

    for option in (
        "-u",
        "--url",
        "-t",
        "--token",
        "-c",
        "--config",
        "--rebuild-cache",
        "--dump-url",
        "-v",
        "--version",
        "-h",
        "--help",
    ):
        assert option in help_text


@pytest.mark.parametrize(
    "argv",
    [
        ["--url"],
        ["-u"],
        ["--token"],
        ["--config"],
        ["--no-such-option"],
        ["positional"],
    ],
)
def test_bad_arguments_exit_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        parse_args(argv)
    assert excinfo.value.code == 2
