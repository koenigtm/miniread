"""Application shell for miniread.

This module owns the screen stack (feed list -> entry list -> article ->
help/error overlays), the shared application state (config, API client,
cache), the live keymap and command prompt, background jobs, and the main
curses event loop.  All curses calls happen on the main thread; background
workers only perform HTTP/cache work and post results to a queue that the
event loop drains.
"""

from __future__ import annotations

import curses
import os
import queue
import shlex
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .cache import Cache, CacheError
from .config import Config, ConfigError
from .http import ApiError, HttpError, NetworkError
from .tui.draw import Frame, ListRow, ScrollableList, fit_text
from .tui.input import Key, KeyReader, normalize_key_name
from .tui.term import ColorPair
from .ui.command import InputPrompt, LineEditor

__all__ = [
    "App",
    "BackgroundJob",
    "BackgroundResult",
    "Binding",
    "ChoiceState",
    "COMMAND_DESCRIPTIONS",
    "ConfirmState",
    "ErrorChoiceScreen",
    "GLOBAL_BINDINGS",
    "SPINNER_FRAMES",
    "Screen",
]

SPINNER_FRAMES = ("|", "/", "-", "\\")
MACRO_MAX_DEPTH = 16

COMMAND_DESCRIPTIONS: dict[str, str] = {
    "quit": "Quit miniread",
    "refresh": "Refresh all feeds or a named feed",
    "catchup": "Catch up the selected feed/category or current view",
    "help": "Show the keybindings help",
    "source": "Execute a Python file (scripting hook)",
    "browser": "Change the browser command for this session",
    "search": "Search entries (server-side)",
    "sort": "Set the sort order and direction",
    "save-entry": "Save the selected entry to a third-party service",
}


@dataclass(frozen=True)
class Binding:
    """One keymap entry shown in the help overlay."""

    action: str
    keys: tuple[str, ...]
    description: str
    label: str | None = None

    def keys_text(self) -> str:
        if self.label is not None:
            return self.label
        return ", ".join(self.keys)


GLOBAL_BINDINGS: tuple[Binding, ...] = (
    Binding("help", ("?",), "Show help for this screen"),
    Binding("command", (":",), "Open the command prompt"),
    Binding("back", ("q", "BACKSPACE"), "Leave this screen (one level back)"),
    Binding("quit", ("Q",), "Quit miniread"),
)


@dataclass
class BackgroundJob:
    """A running background task and its main-thread callbacks."""

    name: str
    label: str
    on_success: Callable[[Any], None] | None = None
    on_error: Callable[[BaseException], None] | None = None
    thread: threading.Thread | None = None


@dataclass(frozen=True)
class BackgroundResult:
    name: str
    ok: bool
    value: Any = None
    error: BaseException | None = None


@dataclass
class ConfirmState:
    """A pending yes/no confirmation shown on the status line."""

    message: str
    on_confirm: Callable[[], None]
    on_cancel: Callable[[], None] | None = None


@dataclass
class ChoiceState:
    """A modal j/k list picker (used by subscription discovery)."""

    title: str
    labels: tuple[str, ...]
    values: tuple[Any, ...]
    on_select: Callable[[Any], None]
    on_cancel: Callable[[], None] | None = None
    cursor: int = 0


class Screen:
    """Base class for screens pushed onto the application stack.

    Lifecycle hooks: ``on_enter`` (pushed on top), ``on_resume`` (screen
    above was popped), ``on_leave`` (removed/quit), ``on_resize``.  The
    application draws the status line; screens draw their header and body.
    """

    name = "screen"
    title = "Screen"
    default_bindings: tuple[Binding, ...] = ()
    modal = False

    def __init__(self, app: App) -> None:
        self.app = app

    def on_enter(self) -> None:
        pass

    def on_resume(self) -> None:
        pass

    def on_leave(self) -> None:
        pass

    def on_resize(self) -> None:
        pass

    def render(self, frame: Any) -> None:
        raise NotImplementedError

    def handle_action(self, action: str, key: Key) -> bool:
        return False

    def command(self, name: str, args: str) -> bool:
        """Handle a ``:`` command; return True when recognised."""
        return False

    def command_names(self) -> tuple[str, ...]:
        """Return screen-specific command names offered by completion."""
        return ()

    def status_text(self) -> str:
        return ""


def _one_line(text: object) -> str:
    return " ".join(str(text).split())


def _coerce_key(key: Key | str) -> Key:
    if isinstance(key, Key):
        return key
    text = str(key)
    if text == " ":
        return Key("SPACE", " ")
    if len(text) == 1:
        return Key(text, text if text.isprintable() else None)
    return Key(text)


def _wrap_text(text: str, width: int) -> list[str]:
    if width <= 0:
        return [""]
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = word if not current else f"{current} {word}"
        if len(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        while len(word) > width:
            lines.append(word[:width])
            word = word[width:]
        current = word
    if current:
        lines.append(current)
    return lines or [""]


def build_box_lines(
    title: str,
    message: str,
    width: int,
    *,
    continue_key: str = "y",
    discard_key: str = "n",
) -> list[ListRow]:
    """Build a simple boxed error dialog as list rows."""
    box_width = max(10, min(int(width), 76))
    inner = max(1, box_width - 4)
    top_inner = max(0, box_width - 2)
    label = f" {title} "
    top = "┌" + fit_text(label, top_inner, pad=True, fill="─") + "┐"
    lines: list[ListRow] = [ListRow(top, curses.A_BOLD)]
    for part in _wrap_text(message, inner):
        lines.append(ListRow("│ " + fit_text(part, inner) + " │"))
    lines.append(ListRow("│ " + " " * inner + " │"))
    choices = (
        f"[{continue_key}] Work from cache   [{discard_key}] Quit"
    )
    lines.append(ListRow("│ " + fit_text(choices, inner) + " │"))
    lines.append(ListRow("└" + "─" * top_inner + "┘"))
    return lines


class ErrorChoiceScreen(Screen):
    """Modal connection-error box offering to continue from the cache."""

    name = "error"
    title = "Connection error"
    modal = True
    default_bindings = (
        Binding("continue_cache", ("y",), "Work from the local cache"),
        Binding("discard_quit", ("n", "Q"), "Quit miniread"),
    )

    def __init__(
        self,
        app: App,
        message: object,
        *,
        on_continue: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(app)
        self.message = _one_line(message)
        self.on_continue = on_continue
        self.on_quit = on_quit
        self._list = ScrollableList([])
        self._last_width = -1

    def _display_keys(self) -> tuple[str, str]:
        bindings = {
            binding.action: binding.keys
            for binding in self.app._effective_for(
                self.name, self.default_bindings
            )
        }
        cont = bindings.get("continue_cache") or ("y",)
        discard = bindings.get("discard_quit") or ("n",)
        return cont[0], discard[0]

    def status_text(self) -> str:
        continue_key, discard_key = self._display_keys()
        return f"{continue_key} work from cache — {discard_key} quit"

    def render(self, frame: Any) -> None:
        frame.draw_header(self.title)
        width = int(getattr(frame, "cols", 80) or 80)
        # Refresh on every render so live keymap changes are reflected.
        self._list.set_items(
            build_box_lines(
                self.title,
                self.message,
                width,
                continue_key=self._display_keys()[0],
                discard_key=self._display_keys()[1],
            )
        )
        self._last_width = width
        frame.render_list(self._list)

    def handle_action(self, action: str, key: Key) -> bool:
        if action == "continue_cache":
            self.app.pop_screen()
            if self.on_continue is not None:
                self.on_continue()
            else:
                self.app.set_status("Working from cache")
            return True
        if action == "discard_quit":
            if self.on_quit is not None:
                self.on_quit()
            else:
                self.app.quit()
            return True
        return False


class App:
    """Shared application state, screen stack and event loop."""

    def __init__(
        self,
        config: Config,
        client: Any,
        cache: Cache,
        *,
        env: Mapping[str, str] | None = None,
        now: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        self.config = config
        self.client = client
        self.cache = cache
        self.env = os.environ if env is None else env
        self.now = now or (lambda: datetime.now(timezone.utc))
        self._monotonic = monotonic or time.monotonic
        self.running = True
        self.screens: list[Screen] = []
        self.status_message = ""
        self.status_error = False
        self.prompt: InputPrompt | None = None
        self.confirm_state: ConfirmState | None = None
        self.choose_state: ChoiceState | None = None
        self._choice_list = ScrollableList([])
        self.spinner_index = 0
        self.jobs: dict[str, BackgroundJob] = {}
        self._results: queue.Queue[BackgroundResult] = queue.Queue()
        self.command_history: list[str] = []
        self.browser_command = config.reading.browser
        self.sort_order = config.reading.sort_order
        self.sort_direction = config.reading.sort_direction
        self.feed_sort_order = config.reading.feed_sort_order
        self.feed_sort_direction = config.reading.feed_sort_direction
        self.term: Any = None
        self.frame: Any = None
        self._dirty = True
        self._config_keybindings = self._parse_keybindings(config.keybindings)
        self._validate_keybindings()
        self._macros = self._parse_macros(config.macros)
        self._macro_buffer: list[Key] = []
        self._macro_aborted = False

    # -- keybindings ----------------------------------------------------
    def _screen_binding_sets(self) -> dict[str, tuple[Binding, ...]]:
        from .ui.article import ArticleScreen
        from .ui.entrylist import EntryListScreen
        from .ui.feedlist import FeedListScreen
        from .ui.help import HelpScreen

        return {
            "global": GLOBAL_BINDINGS,
            "feedlist": FeedListScreen.default_bindings,
            "entrylist": EntryListScreen.default_bindings,
            "article": ArticleScreen.default_bindings,
            "help": HelpScreen.default_bindings,
            "error": ErrorChoiceScreen.default_bindings,
        }

    def _parse_keybindings(
        self, raw: Mapping[str, Sequence[str]]
    ) -> dict[str, dict[str, tuple[str, ...]]]:
        known = self._screen_binding_sets()
        known_actions = {
            name: {binding.action for binding in bindings}
            for name, bindings in known.items()
        }
        parsed: dict[str, dict[str, tuple[str, ...]]] = {}
        for option, tokens in raw.items():
            screen, _, action = str(option).partition(".")
            if screen not in known_actions or action not in known_actions[screen]:
                raise ConfigError(
                    f"[keybindings] {option}: unknown keybinding action"
                )
            try:
                keys = tuple(normalize_key_name(str(token)) for token in tokens)
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"[keybindings] {option}: {exc}") from None
            parsed.setdefault(screen, {})[action] = keys
        return parsed

    def _validate_keybindings(self) -> None:
        """Validate effective keymaps after applying config overrides."""
        known = self._screen_binding_sets()
        effective: dict[str, list[Binding]] = {
            name: self._effective_for(name, bindings)
            for name, bindings in known.items()
        }

        def unique_keys(screen_name: str, bindings: list[Binding]) -> dict[str, str]:
            key_actions: dict[str, str] = {}
            for binding in bindings:
                seen_in_action: set[str] = set()
                for key in binding.keys:
                    if key in seen_in_action:
                        raise ConfigError(
                            f"[keybindings] {screen_name}.{binding.action}: "
                            f"duplicate key {key!r} in action "
                            f"{binding.action!r}"
                        )
                    seen_in_action.add(key)
                    previous = key_actions.get(key)
                    if previous is not None and previous != binding.action:
                        raise ConfigError(
                            f"[keybindings] {screen_name}: duplicate key "
                            f"{key!r} for actions {previous!r} and "
                            f"{binding.action!r}"
                        )
                    key_actions[key] = binding.action
            return key_actions

        global_keys = unique_keys("global", effective["global"])
        for screen_name, bindings in effective.items():
            if screen_name == "global":
                continue
            screen_keys = unique_keys(screen_name, bindings)
            for key, action in screen_keys.items():
                global_action = global_keys.get(key)
                if global_action is None:
                    continue
                # The error overlay's default Q binding intentionally mirrors
                # the global quit action; the modal dispatcher never lets the
                # global binding shadow it.
                if (
                    screen_name == "error"
                    and key == "Q"
                    and action == "discard_quit"
                    and global_action == "quit"
                ):
                    continue
                raise ConfigError(
                    f"[keybindings] {screen_name}.{action}: key {key!r} "
                    f"conflicts with global action {global_action!r}"
                )

    def _parse_macros(
        self, raw: Mapping[str, Sequence[str]]
    ) -> dict[tuple[str, ...], tuple[str, ...]]:
        parsed: dict[tuple[str, ...], tuple[str, ...]] = {}
        for trigger, tokens in raw.items():
            trigger_text = str(trigger)
            if (
                not trigger_text
                or not trigger_text.isprintable()
                or any(char.isspace() for char in trigger_text)
            ):
                raise ConfigError(
                    f"[macros] {trigger_text!r}: macro trigger must be a "
                    "non-empty key sequence without whitespace"
                )
            try:
                trigger_keys = tuple(
                    normalize_key_name(char) for char in trigger_text
                )
            except (TypeError, ValueError) as exc:
                raise ConfigError(
                    f"[macros] {trigger_text}: {exc}"
                ) from None
            try:
                keys = tuple(
                    normalize_key_name(str(token)) for token in tokens
                )
            except (TypeError, ValueError) as exc:
                raise ConfigError(
                    f"[macros] {trigger_text}: {exc}"
                ) from None
            if not keys:
                raise ConfigError(
                    f"[macros] {trigger_text}: expected at least one key name"
                )
            parsed[trigger_keys] = keys
        return parsed

    def _effective_for(
        self, screen_name: str, defaults: tuple[Binding, ...]
    ) -> list[Binding]:
        overrides = self._config_keybindings.get(screen_name, {})
        result: list[Binding] = []
        for binding in defaults:
            keys = overrides.get(binding.action, binding.keys)
            label = binding.label if keys == binding.keys else None
            result.append(
                Binding(binding.action, tuple(keys), binding.description, label)
            )
        return result

    def effective_bindings(self, screen: Screen | None) -> list[Binding]:
        result = self._effective_for("global", GLOBAL_BINDINGS)
        if screen is not None:
            result.extend(
                self._effective_for(screen.name, screen.default_bindings)
            )
        return result

    def binding_sections(
        self,
        screen: Screen | None,
        *,
        extra_screens: Sequence[Screen] = (),
    ) -> list[tuple[str, list[tuple[str, str, str]]]]:
        sections: list[tuple[str, list[tuple[str, str, str]]]] = []
        globals_ = self._effective_for("global", GLOBAL_BINDINGS)
        sections.append(
            (
                "Global keys",
                [
                    (b.keys_text(), b.action, b.description)
                    for b in globals_
                ],
            )
        )
        if screen is not None:
            bindings = self._effective_for(screen.name, screen.default_bindings)
            sections.append(
                (
                    screen.title or screen.name,
                    [
                        (b.keys_text(), b.action, b.description)
                        for b in bindings
                    ],
                )
            )
        for extra in extra_screens:
            bindings = self._effective_for(extra.name, extra.default_bindings)
            sections.append(
                (
                    extra.title or extra.name,
                    [
                        (b.keys_text(), b.action, b.description)
                        for b in bindings
                    ],
                )
            )
        if self._macros:
            sections.append(
                (
                    "Macros",
                    [
                        (
                            "".join(trigger),
                            "macro",
                            f"Expands to {', '.join(expansion)}",
                        )
                        for trigger, expansion in self._macros.items()
                    ],
                )
            )
        return sections

    def _keymap(
        self, screen_name: str, defaults: tuple[Binding, ...]
    ) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for binding in self._effective_for(screen_name, defaults):
            for key in binding.keys:
                mapping[key] = binding.action
        return mapping

    # -- status / colours ----------------------------------------------
    def color(self, pair: int | ColorPair) -> int:
        term = self.term
        colors = getattr(term, "colors", None) if term is not None else None
        if colors is not None and hasattr(colors, "attr"):
            return int(colors.attr(pair))
        return 0

    def set_status(self, message: object | None, *, error: bool = False) -> None:
        self.status_message = "" if message is None else _one_line(message)
        self.status_error = bool(error and self.status_message)
        self._dirty = True

    def clear_status(self) -> None:
        self.status_message = ""
        self.status_error = False
        self._dirty = True

    def status_line(self) -> tuple[str, int]:
        if self.prompt is not None:
            return self.prompt.display_text(), self.color(ColorPair.STATUS)
        if self.confirm_state is not None:
            return self.confirm_state.message, self.color(ColorPair.STATUS)
        if self.choose_state is not None:
            return (
                "j/k move — ENTER select — ESC cancel",
                self.color(ColorPair.STATUS),
            )
        if self.jobs:
            labels = " | ".join(job.label for job in self.jobs.values())
            spinner = SPINNER_FRAMES[self.spinner_index % len(SPINNER_FRAMES)]
            return f"{spinner} {labels}", self.color(ColorPair.STATUS)
        if self.status_message:
            if self.status_error:
                attr = self.color(ColorPair.ERROR) | curses.A_BOLD
                return self.status_message, attr
            return self.status_message, self.color(ColorPair.STATUS)
        screen = self.current
        if screen is not None:
            return screen.status_text(), self.color(ColorPair.STATUS)
        return "", 0

    # -- screen stack ---------------------------------------------------
    @property
    def current(self) -> Screen | None:
        return self.screens[-1] if self.screens else None

    @property
    def busy(self) -> bool:
        return bool(self.jobs)

    def push_screen(self, screen: Screen) -> Screen:
        self.screens.append(screen)
        self.status_message = ""
        self.status_error = False
        self._dirty = True
        screen.on_enter()
        return screen

    def pop_screen(self) -> Screen | None:
        if not self.screens:
            return None
        popped = self.screens.pop()
        popped.on_leave()
        self.status_message = ""
        self.status_error = False
        self._dirty = True
        if self.screens:
            self.screens[-1].on_resume()
        return popped

    def replace_screen(self, screen: Screen) -> Screen:
        if self.screens:
            old = self.screens.pop()
            old.on_leave()
        self.status_message = ""
        self.status_error = False
        self.screens.append(screen)
        self._dirty = True
        screen.on_enter()
        return screen

    def back(self) -> None:
        if len(self.screens) > 1:
            self.pop_screen()
        else:
            self.quit()

    def quit(self) -> None:
        if not self.running:
            return
        self.running = False
        self.prompt = None
        self.confirm_state = None
        self.choose_state = None
        for screen in reversed(self.screens):
            screen.on_leave()
        self.screens.clear()
        self._dirty = True

    def open_feedlist(self) -> Screen:
        from .ui.feedlist import FeedListScreen

        screen = FeedListScreen(self)
        self.push_screen(screen)
        return screen

    def open_entrylist(self, source: Any) -> Screen:
        from .ui.entrylist import EntryListScreen

        screen = EntryListScreen(self, source)
        self.push_screen(screen)
        return screen

    def open_article(self, parent: Any) -> Screen:
        from .ui.article import ArticleScreen

        screen = ArticleScreen(self, parent)
        self.push_screen(screen)
        return screen

    def open_help(self) -> Screen | None:
        from .ui.help import HelpScreen

        if self.current is not None and self.current.name == "help":
            return None
        screen = HelpScreen(self, self.current)
        self.push_screen(screen)
        return screen

    def open_error_choice(
        self,
        message: object,
        *,
        on_continue: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> ErrorChoiceScreen:
        screen = ErrorChoiceScreen(
            self, message, on_continue=on_continue, on_quit=on_quit
        )
        self.push_screen(screen)
        return screen

    # -- background jobs ------------------------------------------------
    def flush_pending_writes(self) -> bool:
        """Replay queued offline writes (status and starred) to the server.

        Runs as a background job so the UI stays responsive.  Status writes
        are replayed with ``PUT /v1/entries``; starred writes fetch the entry
        and toggle only when the server state differs from the desired one.
        Successful writes are removed from the queue; failures stay queued
        with an error recorded for diagnostics.
        """
        cache = self.cache
        if cache.pending_count() == 0:
            return False
        if "pending_flush" in self.jobs:
            return False
        client = self.client

        def work() -> tuple[int, int, BaseException | None]:
            synced = 0
            failed = 0
            last_error: BaseException | None = None
            for write in cache.pending_list():
                try:
                    if write.kind == "status":
                        client.set_entries_status([write.entry_id], write.value)
                    elif write.kind == "starred":
                        entry = client.entry(write.entry_id)
                        current = bool(
                            entry.get("starred")
                            if isinstance(entry, dict)
                            else False
                        )
                        if current != bool(write.desired_starred):
                            client.toggle_bookmark(write.entry_id)
                    else:
                        continue
                    cache.pending_remove(write.id)
                    synced += 1
                except BaseException as exc:  # noqa: BLE001 - reported below
                    cache.pending_mark_error(
                        write.id, _one_line(str(exc)) or type(exc).__name__
                    )
                    failed += 1
                    last_error = exc
                    if isinstance(exc, NetworkError):
                        break
            return synced, failed, last_error

        def on_success(result: tuple[int, int, BaseException | None]) -> None:
            synced, failed, last_error = result
            if failed:
                self.set_status(
                    f"Queued changes: {synced} synced, {failed} failed: "
                    f"{_one_line(str(last_error)) or 'error'}",
                    error=True,
                )
            elif synced:
                self.set_status(f"Synced {synced} queued change(s)")

        def on_error(error: BaseException) -> None:
            self.set_status(
                f"Syncing queued changes failed: {_one_line(str(error))}",
                error=True,
            )

        return self.start_background(
            "pending_flush",
            "Syncing queued changes…",
            work,
            on_success=on_success,
            on_error=on_error,
        )

    def start_background(
        self,
        name: str,
        label: str,
        work: Callable[[], Any],
        *,
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> bool:
        if not self.running:
            return False
        if name in self.jobs:
            self.set_status(f"{label} already in progress")
            return False
        job = BackgroundJob(
            name=name,
            label=_one_line(label),
            on_success=on_success,
            on_error=on_error,
        )
        self.jobs[name] = job

        def runner() -> None:
            try:
                value = work()
            except BaseException as exc:  # noqa: BLE001 - reported on UI
                result = BackgroundResult(name, False, error=exc)
            else:
                result = BackgroundResult(name, True, value=value)
            self._results.put(result)

        thread = threading.Thread(
            target=runner, name=f"miniread-{name}", daemon=True
        )
        job.thread = thread
        thread.start()
        self._dirty = True
        return True

    def drain_events(self) -> bool:
        changed = False
        while True:
            try:
                result = self._results.get_nowait()
            except queue.Empty:
                break
            job = self.jobs.pop(result.name, None)
            if job is None:
                continue
            changed = True
            self._dirty = True
            try:
                if result.ok:
                    if job.on_success is not None:
                        job.on_success(result.value)
                else:
                    error = result.error or RuntimeError("background job failed")
                    if job.on_error is not None:
                        job.on_error(error)
                    else:
                        self.set_status(error, error=True)
            except Exception as exc:  # noqa: BLE001
                self.set_status(f"internal error: {exc}", error=True)
        return changed

    def tick(self) -> bool:
        was_busy = bool(self.jobs)
        if was_busy:
            self.spinner_index = (self.spinner_index + 1) % len(SPINNER_FRAMES)
            self._dirty = True
        changed = self.drain_events()
        return was_busy or changed

    def wait_for_background(self, timeout: float = 5.0) -> bool:
        """Wait for running jobs and drain their results (tests/tools)."""
        deadline = self._monotonic() + float(timeout)
        while self.jobs:
            remaining = max(0.0, deadline - self._monotonic())
            for job in list(self.jobs.values()):
                if job.thread is not None:
                    job.thread.join(remaining)
            self.drain_events()
            if self._monotonic() >= deadline:
                break
        self.drain_events()
        return not self.jobs

    # -- prompt / confirmations ----------------------------------------
    def open_prompt(
        self,
        label: str = ":",
        *,
        initial: str = "",
        history: list[str] | None = None,
        completer: Callable[[str], list[str]] | None = None,
        on_submit: Callable[[str], None] | None = None,
        on_cancel: Callable[[], None] | None = None,
    ) -> InputPrompt:
        editor = LineEditor(
            text=initial,
            cursor=len(initial),
            history=history if history is not None else [],
            completer=completer,
        )
        prompt = InputPrompt(
            label=label,
            editor=editor,
            on_submit=on_submit,
            on_cancel=on_cancel,
            record_history=history is not None,
        )
        self.prompt = prompt
        self._dirty = True
        return prompt

    def open_choose(
        self,
        title: str,
        options: Sequence[Any],
        on_select: Callable[[Any], None],
        *,
        on_cancel: Callable[[], None] | None = None,
        label: Callable[[Any], str] | None = None,
    ) -> ChoiceState:
        """Open a modal j/k list picker; *on_select* gets the chosen value.

        The picker captures keys until ENTER selects, ESC/q cancels or Q
        quits, mirroring the prompt/confirmation modal states.  *label*
        formats each option for display (``str`` by default).
        """
        values = tuple(options)
        if label is None:
            labels = tuple(str(value) for value in values)
        else:
            labels = tuple(str(label(value)) for value in values)
        state = ChoiceState(
            title=_one_line(title),
            labels=labels,
            values=values,
            on_select=on_select,
            on_cancel=on_cancel,
        )
        self.choose_state = state
        self._dirty = True
        return state

    app_choose = open_choose

    def open_command_prompt(self) -> InputPrompt:
        available = {"quit", "help", "source", "browser"}
        if self.current is not None:
            available.update(self.current.command_names())
        names = [
            name for name in COMMAND_DESCRIPTIONS if name in available
        ]

        def complete(prefix: str) -> list[str]:
            return [name for name in names if name.startswith(prefix)]

        return self.open_prompt(
            ":",
            history=self.command_history,
            completer=complete,
            on_submit=self.execute_command,
        )

    def request_confirm(
        self,
        message: object,
        on_confirm: Callable[[], None],
        *,
        on_cancel: Callable[[], None] | None = None,
        respect_config: bool = True,
    ) -> None:
        if respect_config and not self.config.behaviour.confirm_catchup:
            on_confirm()
            return
        text = _one_line(message)
        if not text.endswith("[y/N]"):
            text = f"{text} [y/N]"
        self.confirm_state = ConfirmState(text, on_confirm, on_cancel)
        self._dirty = True

    def _handle_confirm_key(self, key: Key) -> None:
        state = self.confirm_state
        if state is None:
            return
        name = key.name
        if name in ("y", "Y"):
            self.confirm_state = None
            self._dirty = True
            state.on_confirm()
            return
        if name == "Q":
            self.confirm_state = None
            self.quit()
            return
        if name in ("n", "N", "ESC", "ENTER", "q"):
            self.confirm_state = None
            self._dirty = True
            if state.on_cancel is not None:
                state.on_cancel()
            else:
                self.set_status("Cancelled")
            return

    def _handle_choose_key(self, key: Key) -> None:
        state = self.choose_state
        if state is None:
            return
        name = key.name
        count = len(state.values)
        if name in ("j", "DOWN"):
            if count:
                state.cursor = min(count - 1, state.cursor + 1)
        elif name in ("k", "UP"):
            if count:
                state.cursor = max(0, state.cursor - 1)
        elif name in ("PGDN", "SPACE"):
            if count:
                state.cursor = min(count - 1, state.cursor + 10)
        elif name == "PGUP":
            if count:
                state.cursor = max(0, state.cursor - 10)
        elif name in ("g", "HOME"):
            state.cursor = 0
        elif name in ("G", "END"):
            if count:
                state.cursor = count - 1
        elif name == "ENTER":
            if count == 0:
                return
            value = state.values[state.cursor]
            self.choose_state = None
            self._dirty = True
            state.on_select(value)
            return
        elif name in ("ESC", "q"):
            self.choose_state = None
            self._dirty = True
            if state.on_cancel is not None:
                state.on_cancel()
            else:
                self.set_status("Cancelled")
            return
        elif name == "Q":
            self.choose_state = None
            self._dirty = True
            self.quit()
            return
        self._dirty = True

    def _handle_prompt_key(self, key: Key) -> None:
        prompt = self.prompt
        if prompt is None:
            return
        event = prompt.editor.handle_key(key)
        if event == "cancel":
            self.prompt = None
            self._dirty = True
            if prompt.on_cancel is not None:
                prompt.on_cancel()
            return
        if event == "submit":
            self.prompt = None
            self._dirty = True
            text = prompt.editor.text.strip()
            if prompt.record_history and text:
                if not prompt.editor.history or prompt.editor.history[-1] != text:
                    prompt.editor.history.append(text)
            if prompt.on_submit is not None:
                prompt.on_submit(text)
            return
        self._dirty = True

    # -- commands -------------------------------------------------------
    def execute_command(self, line: str) -> None:
        raw = line.strip()
        if raw.startswith(":"):
            raw = raw[1:].strip()
        if not raw:
            return
        try:
            parts = shlex.split(raw)
        except ValueError as exc:
            self.set_status(f"command: {exc}", error=True)
            return
        if not parts:
            return
        name = parts[0]
        args = " ".join(parts[1:]).strip()
        try:
            if name == "quit":
                self.quit()
            elif name == "help":
                self.open_help()
            elif name == "source":
                self._command_source(parts[1:])
            elif name == "browser":
                # Preserve the original shell quoting/spacing in the
                # browser template instead of rejoining shlex tokens.
                remainder = raw.lstrip()
                while remainder and not remainder[0].isspace():
                    remainder = remainder[1:]
                command = remainder.strip()
                if command:
                    self.browser_command = command
                    self.set_status(f"Browser command: {command}")
                else:
                    self.set_status(f"Browser command: {self.browser_command}")
            else:
                screen = self.current
                if screen is None or not screen.command(name, args):
                    self.set_status(f"unknown command: {name}", error=True)
        except (HttpError, NetworkError, CacheError, ConfigError, OSError, ValueError) as exc:
            self.set_status(f"{name}: {exc}", error=True)

    def _resolve_source_path(self, args: Sequence[str]) -> Path | None:
        if not args:
            self.set_status("source: missing filename", error=True)
            return None
        raw = args[0]
        path = Path(os.path.expanduser(raw))
        if not path.exists():
            self.set_status(f"source: file not found: {path}", error=True)
            return None
        if path.is_dir():
            self.set_status(f"source: not a file: {path}", error=True)
            return None
        return path

    def _command_source(self, args: Sequence[str]) -> None:
        path = self._resolve_source_path(args)
        if path is None:
            return
        try:
            code = path.read_text(encoding="utf-8")
            compiled = compile(code, str(path), "exec")
        except (OSError, UnicodeError, SyntaxError) as exc:
            self.set_status(f"source: {exc}", error=True)
            return
        namespace: dict[str, Any] = {
            "__name__": "__miniread_source__",
            "__file__": str(path),
            "app": self,
            "state": self,
            "config": self.config,
            "client": self.client,
            "cache": self.cache,
        }
        self.set_status(f"sourcing {path}")
        try:
            exec(compiled, namespace)
        except Exception as exc:  # noqa: BLE001 - user script error
            self.set_status(f"source: {type(exc).__name__}: {exc}", error=True)
            return
        if self.status_message == f"sourcing {path}":
            self.set_status(f"sourced {path}")

    # -- key dispatch ---------------------------------------------------
    def handle_key(self, key: Key | str) -> bool:
        self._macro_aborted = False
        return self._route_key(_coerce_key(key), depth=0)

    def _route_key(
        self, key: Key, *, depth: int, allow_macros: bool = True
    ) -> bool:
        if key.name == "RESIZE":
            self.handle_resize()
            return True
        if self.prompt is not None:
            self._macro_buffer.clear()
            self._handle_prompt_key(key)
            return True
        if self.confirm_state is not None:
            self._macro_buffer.clear()
            self._handle_confirm_key(key)
            return True
        if self.choose_state is not None:
            self._macro_buffer.clear()
            self._handle_choose_key(key)
            return True
        screen = self.current
        if screen is not None and getattr(screen, "modal", False):
            self._macro_buffer.clear()
            return self._dispatch_screen_key(key)
        if allow_macros and self._macros:
            return self._handle_macro_key(key, depth)
        return self._dispatch_key(key)

    def _dispatch_screen_key(self, key: Key) -> bool:
        screen = self.current
        if screen is None:
            return False
        keymap = self._keymap(screen.name, screen.default_bindings)
        action = keymap.get(key.name)
        if action is None:
            return False
        screen.handle_action(action, key)
        self._dirty = True
        return True

    def _dispatch_key(self, key: Key) -> bool:
        screen = self.current
        if screen is not None and getattr(screen, "modal", False):
            return self._dispatch_screen_key(key)
        global_map = self._keymap("global", GLOBAL_BINDINGS)
        action = global_map.get(key.name)
        if action is not None:
            if action == "quit":
                self.quit()
            elif action == "back":
                self.back()
            elif action == "help":
                self.open_help()
            elif action == "command":
                if self.current is not None:
                    self.open_command_prompt()
            self._dirty = True
            return True
        return self._dispatch_screen_key(key)

    def _handle_macro_key(self, key: Key, depth: int) -> bool:
        if self._macro_buffer and key.name == "ESC":
            self._macro_buffer.clear()
            self._dirty = True
            return True
        candidate = tuple(k.name for k in (*self._macro_buffer, key))
        if candidate in self._macros:
            self._macro_buffer.clear()
            self._execute_macro(
                candidate, self._macros[candidate], depth=depth
            )
            self._dirty = True
            return True
        if any(
            len(candidate) <= len(trigger) and trigger[: len(candidate)] == candidate
            for trigger in self._macros
        ):
            self._macro_buffer.append(key)
            self._dirty = True
            return True
        buffered = list(self._macro_buffer)
        self._macro_buffer.clear()
        handled = False
        for buffered_key in buffered:
            if not self.running:
                break
            handled = (
                self._route_key(buffered_key, depth=depth, allow_macros=False)
                or handled
            )
        if self.running:
            handled = (
                self._route_key(key, depth=depth, allow_macros=False) or handled
            )
        return handled

    def _execute_macro(
        self,
        trigger: tuple[str, ...],
        expansion: tuple[str, ...],
        *,
        depth: int,
    ) -> None:
        if depth >= MACRO_MAX_DEPTH:
            self._macro_aborted = True
            self.set_status(
                f"Macro {''.join(trigger)}: expansion depth limit exceeded",
                error=True,
            )
            return
        for name in expansion:
            if not self.running or self._macro_aborted:
                break
            self._route_key(_coerce_key(name), depth=depth + 1)

    def handle_resize(self) -> None:
        if self.term is not None and hasattr(self.term, "handle_resize"):
            try:
                self.term.handle_resize(Key("RESIZE"))
            except Exception:
                pass
        if self.frame is not None and hasattr(self.frame, "resize"):
            self.frame.resize()
        screen = self.current
        if screen is not None:
            screen.on_resize()
        self._dirty = True

    # -- rendering / main loop -----------------------------------------
    def _render_choose(self, frame: Any) -> None:
        state = self.choose_state
        if state is None:
            return
        frame.draw_header(state.title)
        rows = [
            ListRow(f"{'>' if index == state.cursor else ' '} {label}")
            for index, label in enumerate(state.labels)
        ]
        self._choice_list.set_items(rows, cursor=state.cursor)
        frame.render_list(self._choice_list)

    def render(self) -> None:
        frame = self.frame
        if frame is None:
            return
        if self.choose_state is not None:
            self._render_choose(frame)
        else:
            screen = self.current
            if screen is not None:
                screen.render(frame)
        text, attr = self.status_line()
        frame.draw_status(text, attr=attr)
        frame.refresh()
        self._dirty = False

    def _read_key(self, reader: Any, timeout_ms: int) -> Key | None:
        poll = getattr(reader, "poll", None)
        if callable(poll):
            return poll(timeout_ms)
        read = getattr(reader, "read", None)
        if callable(read):
            return read()
        raise TypeError("key reader must provide poll() or read()")

    def run(
        self,
        term: Any,
        *,
        frame: Any = None,
        key_reader: Any = None,
        max_iterations: int | None = None,
    ) -> int:
        self.term = term
        own_frame = frame is None
        if frame is None:
            frame = Frame(term.screen)
        self.frame = frame
        reader = key_reader if key_reader is not None else KeyReader(term.screen)
        if not self.screens:
            self.open_feedlist()
        iterations = 0
        try:
            self.render()
            while self.running:
                if max_iterations is not None and iterations >= max_iterations:
                    break
                iterations += 1
                self.drain_events()
                if self._dirty:
                    self.render()
                if not self.running:
                    break
                timeout = 100 if self.jobs else -1
                key = self._read_key(reader, timeout)
                if key is None:
                    if self.tick():
                        self.render()
                    continue
                if term is not None and hasattr(term, "handle_resize"):
                    try:
                        if term.handle_resize(key):
                            if hasattr(frame, "resize"):
                                frame.resize()
                            screen = self.current
                            if screen is not None:
                                screen.on_resize()
                            self._dirty = True
                            self.render()
                            continue
                    except Exception:
                        pass
                self.handle_key(key)
                if self.running:
                    self.render()
        finally:
            if own_frame and hasattr(frame, "close"):
                frame.close()
        return 0
