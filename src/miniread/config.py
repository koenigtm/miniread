"""Configuration loading for miniread.

Configuration lives in a plain INI file (``~/.config/miniread/config.ini``
by default).  It is read with the standard-library :mod:`configparser`
with interpolation disabled, so placeholders such as ``%u`` in browser
commands are literal, and with inline ``#``/``;`` comments enabled.
"""

from __future__ import annotations

import configparser
import math
import os
import stat
import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .tui.input import normalize_key_name

DEFAULT_URL = "http://localhost:8080"
DEFAULT_BROWSER = "xdg-open %u"

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})

_SORT_ORDERS = ("published_at", "updated_at", "title")
_FEED_SORT_ORDERS = ("title", "unread", "checked_at")
_SORT_DIRECTIONS = ("asc", "desc")

_SECTION_KEYS: dict[str, frozenset[str]] = {
    "server": frozenset({"url", "api_token", "api_token_from_file", "timeout"}),
    "reading": frozenset(
        {
            "browser",
            "sort_order",
            "sort_direction",
            "feed_sort_order",
            "feed_sort_direction",
            "entry_page_size",
            "open_read_on_next_unread",
        }
    ),
    "behaviour": frozenset({"confirm_catchup"}),
    "rendering": frozenset({"text_width", "html_renderer"}),
    "keybindings": frozenset(),  # dynamic: screen.action keys
    "macros": frozenset(),  # dynamic: case-sensitive trigger key sequences
}


class _CasePreservingConfigParser(configparser.ConfigParser):
    """ConfigParser that keeps option-name case for macro triggers.

    The loader normalises option names case-insensitively for every
    section except ``[macros]``, where the trigger sequence is
    deliberately case-sensitive (``gN`` != ``gn``).
    """

    def optionxform(self, optionstr: str) -> str:
        return optionstr


class ConfigError(Exception):
    """A user-facing configuration problem.

    The message is intended to be printed on a single line after the
    ``miniread: `` prefix.
    """


@dataclass(frozen=True)
class ServerConfig:
    url: str = DEFAULT_URL
    api_token: str = ""
    api_token_from_file: str = ""
    timeout: float = 15.0


@dataclass(frozen=True)
class ReadingConfig:
    browser: str = DEFAULT_BROWSER
    sort_order: str = "published_at"
    sort_direction: str = "desc"
    feed_sort_order: str = "title"
    feed_sort_direction: str = "asc"
    entry_page_size: int = 100
    open_read_on_next_unread: bool = True


@dataclass(frozen=True)
class BehaviourConfig:
    confirm_catchup: bool = True


@dataclass(frozen=True)
class RenderingConfig:
    text_width: int = 0
    html_renderer: str = ""


@dataclass(frozen=True)
class Config:
    """Fully validated miniread configuration."""

    server: ServerConfig = field(default_factory=ServerConfig)
    reading: ReadingConfig = field(default_factory=ReadingConfig)
    behaviour: BehaviourConfig = field(default_factory=BehaviourConfig)
    rendering: RenderingConfig = field(default_factory=RenderingConfig)
    keybindings: dict[str, list[str]] = field(default_factory=dict)
    macros: dict[str, list[str]] = field(default_factory=dict)
    path: Path | None = None


WarningCallback = Callable[[str], None]


def _expand_user(path: str, env: Mapping[str, str]) -> str:
    """Expand ``~`` using *env*'s HOME when available."""
    if path == "~" or path.startswith("~/"):
        home = env.get("HOME")
        if home:
            return home + path[1:]
    return os.path.expanduser(path)


def _resolve_config_path(
    config_path: str | os.PathLike[str] | None,
    env: Mapping[str, str],
) -> tuple[Path, bool]:
    """Return ``(path, explicit)`` for the configuration file."""
    if config_path is not None:
        return Path(_expand_user(os.fspath(config_path), env)), True

    env_path = env.get("MINIREAD_CONFIG")
    if env_path:
        return Path(_expand_user(env_path, env)), True

    xdg_config_home = env.get("XDG_CONFIG_HOME")
    if xdg_config_home:
        base = Path(_expand_user(xdg_config_home, env))
        return base / "miniread" / "config.ini", False

    return Path(_expand_user("~/.config/miniread/config.ini", env)), False


def resolve_config_path(
    config_path: str | os.PathLike[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Return the configuration file path that would be loaded.

    Precedence: explicit path, ``$MINIREAD_CONFIG``,
    ``$XDG_CONFIG_HOME/miniread/config.ini``, ``~/.config/miniread/config.ini``.
    """
    if env is None:
        env = os.environ
    path, _ = _resolve_config_path(config_path, env)
    return path


def _one_line(text: object) -> str:
    return " ".join(str(text).split())


def _parse_bool(
    section: str,
    key: str,
    raw: str,
    where: str,
) -> bool:
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise ConfigError(
        f"{where}: [{section}] {key}: expected a boolean "
        f"(true/false, yes/no, 1/0), got {raw!r}"
    )


def _parse_int(
    section: str,
    key: str,
    raw: str,
    where: str,
    *,
    minimum: int | None = None,
) -> int:
    text = raw.strip()
    try:
        value = int(text)
    except ValueError:
        raise ConfigError(
            f"{where}: [{section}] {key}: expected an integer, got {raw!r}"
        ) from None
    if minimum is not None and value < minimum:
        raise ConfigError(
            f"{where}: [{section}] {key}: must be >= {minimum}, got {value}"
        )
    return value


def _parse_timeout(
    raw: str,
    where: str,
) -> float:
    text = raw.strip()
    try:
        value = float(text)
    except ValueError:
        raise ConfigError(
            f"{where}: [server] timeout: expected a number of seconds, got {raw!r}"
        ) from None
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(
            f"{where}: [server] timeout: must be a positive number, got {raw!r}"
        )
    return value


def _parse_keybindings(
    parser: configparser.ConfigParser,
    option_map: Mapping[str, str],
    where: str,
) -> dict[str, list[str]]:
    bindings: dict[str, list[str]] = {}
    for option, original in option_map.items():
        screen, dot, action = option.partition(".")
        if not dot or not screen or not action or "." in action:
            raise ConfigError(
                f"{where}: [keybindings] {option}: expected a name of the "
                "form 'screen.action'"
            )
        raw = parser.get("keybindings", original)
        keys = [part.strip() for part in raw.split(",") if part.strip()]
        if not keys:
            raise ConfigError(
                f"{where}: [keybindings] {option}: expected at least one key name"
            )
        bindings[option] = keys
    return bindings


def _parse_macros(
    parser: configparser.ConfigParser,
    where: str,
) -> dict[str, list[str]]:
    if not parser.has_section("macros"):
        return {}

    macros: dict[str, list[str]] = {}
    for trigger in parser.options("macros"):
        if (
            not trigger
            or not trigger.isprintable()
            or any(char.isspace() for char in trigger)
        ):
            raise ConfigError(
                f"{where}: [macros] {trigger!r}: macro trigger must be a "
                "non-empty key sequence without whitespace"
            )
        raw = parser.get("macros", trigger)
        tokens = [part.strip() for part in raw.split(",") if part.strip()]
        if not tokens:
            raise ConfigError(
                f"{where}: [macros] {trigger}: expected at least one key name"
            )
        try:
            keys = [normalize_key_name(token) for token in tokens]
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{where}: [macros] {trigger}: {exc}") from None
        macros[trigger] = keys
    return macros


def _read_token_file(
    raw_path: str,
    where: str,
    warn: WarningCallback,
    env: Mapping[str, str],
) -> str:
    token_path = Path(_expand_user(raw_path, env))
    try:
        file_stat = token_path.stat()
    except FileNotFoundError:
        raise ConfigError(
            f"{where}: [server] api_token_from_file: file not found: {token_path}"
        ) from None
    except OSError as exc:
        raise ConfigError(
            f"{where}: [server] api_token_from_file: cannot access "
            f"{token_path}: {exc.strerror or exc}"
        ) from None

    mode = stat.S_IMODE(file_stat.st_mode)
    if mode & 0o077:
        warn(
            f"token file {token_path} has mode {mode:04o}; "
            "recommended permissions are 0600"
        )

    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(
            f"{where}: [server] api_token_from_file: cannot read "
            f"{token_path}: {exc.strerror or exc}"
        ) from None
    except UnicodeDecodeError as exc:
        raise ConfigError(
            f"{where}: [server] api_token_from_file: {token_path} is not valid "
            f"UTF-8 ({exc.reason})"
        ) from None

    if not token:
        raise ConfigError(
            f"{where}: [server] api_token_from_file: {token_path} is empty"
        )
    return token


def load_config(
    config_path: str | os.PathLike[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    warn: WarningCallback | None = None,
    token: str | None = None,
    url: str | None = None,
) -> Config:
    """Load and validate the miniread configuration.

    ``config_path`` overrides the environment lookup.  ``token`` and
    ``url`` are command-line overrides and take precedence over the file
    (a supplied ``token`` also skips reading ``api_token_from_file``).
    A missing *default* configuration file yields built-in defaults; a
    missing file named explicitly (``-c`` or ``$MINIREAD_CONFIG``) is an
    error.
    """
    if env is None:
        env = os.environ
    if warn is None:

        def warn(message: str) -> None:
            warnings.warn(message, stacklevel=2)

    path, explicit = _resolve_config_path(config_path, env)
    parser = _CasePreservingConfigParser(
        interpolation=None,
        inline_comment_prefixes=("#", ";"),
        strict=True,
    )

    try:
        text: str | None = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if explicit:
            raise ConfigError(f"config file not found: {path}") from None
        text = None
    except UnicodeDecodeError as exc:
        raise ConfigError(
            f"cannot read config file {path}: not valid UTF-8 ({exc.reason})"
        ) from None
    except OSError as exc:
        raise ConfigError(
            f"cannot read config file {path}: {exc.strerror or exc}"
        ) from None

    loaded_path: Path | None = None
    if text is not None:
        loaded_path = path
        try:
            parser.read_string(text, source=str(path))
        except configparser.Error as exc:
            raise ConfigError(_one_line(exc)) from None

    where = str(loaded_path) if loaded_path is not None else str(path)

    if parser.defaults():
        raise ConfigError(f"{where}: unknown section [DEFAULT]")
    for section in parser.sections():
        if section not in _SECTION_KEYS:
            raise ConfigError(f"{where}: unknown section [{section}]")

    # Non-macro options remain case-insensitive.  Build lower-case
    # option-name maps pointing at the original spelling in the parser.
    option_maps: dict[str, dict[str, str]] = {}
    for section in parser.sections():
        if section == "macros":
            continue
        mapping: dict[str, str] = {}
        for option in parser.options(section):
            lowered = option.lower()
            if lowered in mapping:
                raise ConfigError(
                    f"{where}: [{section}] duplicate option '{lowered}'"
                )
            mapping[lowered] = option
        option_maps[section] = mapping

    for section in parser.sections():
        if section in ("keybindings", "macros"):
            continue
        allowed = _SECTION_KEYS[section]
        for option in option_maps[section]:
            if option not in allowed:
                raise ConfigError(
                    f"{where}: [{section}] unknown option '{option}'"
                )

    def get(section: str, key: str, default: str) -> str:
        original = option_maps.get(section, {}).get(key.lower())
        if original is None:
            return default
        return parser.get(section, original)

    # [server]
    configured_url = get("server", "url", DEFAULT_URL).strip()
    if url is not None:
        url_value = url.strip()
        if not url_value:
            raise ConfigError("--url must not be empty")
    else:
        url_value = configured_url
        if not url_value:
            raise ConfigError(f"{where}: [server] url: must not be empty")

    inline_token = get("server", "api_token", "").strip()
    token_file = get("server", "api_token_from_file", "").strip()
    timeout = _parse_timeout(get("server", "timeout", "15"), where)

    if token is not None:
        api_token = token.strip()
    elif inline_token:
        api_token = inline_token
    elif token_file:
        api_token = _read_token_file(token_file, where, warn, env)
    else:
        api_token = ""

    # [reading]
    browser = get("reading", "browser", "").strip()
    if not browser:
        env_browser = env.get("BROWSER", "").strip()
        if env_browser:
            browser = (
                env_browser if "%u" in env_browser else f"{env_browser} %u"
            )
        else:
            browser = DEFAULT_BROWSER

    sort_order = get("reading", "sort_order", "published_at").strip().lower()
    if sort_order not in _SORT_ORDERS:
        raise ConfigError(
            f"{where}: [reading] sort_order: must be one of "
            f"{', '.join(_SORT_ORDERS)}; got {sort_order!r}"
        )

    sort_direction = (
        get("reading", "sort_direction", "desc").strip().lower()
    )
    if sort_direction not in _SORT_DIRECTIONS:
        raise ConfigError(
            f"{where}: [reading] sort_direction: must be one of "
            f"{', '.join(_SORT_DIRECTIONS)}; got {sort_direction!r}"
        )

    feed_sort_order = (
        get("reading", "feed_sort_order", "title").strip().lower()
    )
    if feed_sort_order not in _FEED_SORT_ORDERS:
        raise ConfigError(
            f"{where}: [reading] feed_sort_order: must be one of "
            f"{', '.join(_FEED_SORT_ORDERS)}; got {feed_sort_order!r}"
        )

    feed_sort_direction = (
        get("reading", "feed_sort_direction", "asc").strip().lower()
    )
    if feed_sort_direction not in _SORT_DIRECTIONS:
        raise ConfigError(
            f"{where}: [reading] feed_sort_direction: must be one of "
            f"{', '.join(_SORT_DIRECTIONS)}; got {feed_sort_direction!r}"
        )

    entry_page_size = _parse_int(
        "reading",
        "entry_page_size",
        get("reading", "entry_page_size", "100"),
        where,
        minimum=1,
    )
    open_read_on_next_unread = _parse_bool(
        "reading",
        "open_read_on_next_unread",
        get("reading", "open_read_on_next_unread", "true"),
        where,
    )

    # [behaviour]
    confirm_catchup = _parse_bool(
        "behaviour",
        "confirm_catchup",
        get("behaviour", "confirm_catchup", "true"),
        where,
    )
    # [rendering]
    text_width = _parse_int(
        "rendering",
        "text_width",
        get("rendering", "text_width", "0"),
        where,
        minimum=0,
    )
    html_renderer = get("rendering", "html_renderer", "").strip()

    # [keybindings]
    keybindings = _parse_keybindings(
        parser, option_maps.get("keybindings", {}), where
    )

    # [macros]
    macros = _parse_macros(parser, where)

    return Config(
        server=ServerConfig(
            url=url_value,
            api_token=api_token,
            api_token_from_file=token_file,
            timeout=timeout,
        ),
        reading=ReadingConfig(
            browser=browser,
            sort_order=sort_order,
            sort_direction=sort_direction,
            feed_sort_order=feed_sort_order,
            feed_sort_direction=feed_sort_direction,
            entry_page_size=entry_page_size,
            open_read_on_next_unread=open_read_on_next_unread,
        ),
        behaviour=BehaviourConfig(
            confirm_catchup=confirm_catchup,
        ),
        rendering=RenderingConfig(
            text_width=text_width,
            html_renderer=html_renderer,
        ),
        keybindings=keybindings,
        macros=macros,
        path=loaded_path,
    )
