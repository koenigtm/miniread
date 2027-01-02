"""Unit tests for the M5 application shell (state machine, keymap, jobs)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from miniread.app import (
    App,
    Binding,
    ErrorChoiceScreen,
    Screen,
    SPINNER_FRAMES,
)
from miniread.cache import Cache
from miniread.config import BehaviourConfig, Config, ConfigError
from miniread.tui.input import Key


class FakeFrame:
    def __init__(self, cols: int = 80, rows: int = 24) -> None:
        self.cols = cols
        self.rows = rows
        self.header = ""
        self.status = ""
        self.status_attr = 0
        self.listed: Any = None
        self.refreshed = 0
        self.resized = 0

    def draw_header(self, text: str, **kwargs: Any) -> None:
        self.header = str(text)

    def draw_status(self, text: str, *, attr: int = 0, **kwargs: Any) -> None:
        self.status = str(text)
        self.status_attr = attr

    def render_list(self, widget: Any, **kwargs: Any) -> None:
        self.listed = widget

    def refresh(self) -> None:
        self.refreshed += 1

    def resize(self) -> None:
        self.resized += 1


class FakeColors:
    def attr(self, pair: Any) -> int:
        return 0


class FakeTerminal:
    def __init__(self, cols: int = 80, rows: int = 24) -> None:
        self.screen = object()
        self.colors = FakeColors()
        self.size = (rows, cols)
        self.resize_keys: list[Key] = []
        self.handle_resize_calls = 0

    def handle_resize(self, key: Any) -> bool:
        name = getattr(key, "name", key)
        if name == "RESIZE":
            self.handle_resize_calls += 1
            return True
        return False


class ScriptedReader:
    def __init__(self, keys: list[Key], *, after_seconds: float | None = None, final_key: Key | None = None) -> None:
        self.keys = list(keys)
        self.after_seconds = after_seconds
        self.final_key = final_key
        self.start = time.monotonic()
        self.polls: list[int] = []
        self.sent_final = False

    def poll(self, timeout_ms: int) -> Key | None:
        self.polls.append(timeout_ms)
        if self.after_seconds is not None:
            if time.monotonic() - self.start >= self.after_seconds:
                if self.sent_final:
                    return None
                self.sent_final = True
                return self.final_key or Key("Q")
            if self.keys:
                return self.keys.pop(0)
            time.sleep(0.005)
            return None
        if self.keys:
            return self.keys.pop(0)
        return None


class DummyScreen(Screen):
    name = "feedlist"
    title = "Dummy"
    default_bindings = (
        Binding("up", ("k", "UP"), "Move up"),
        Binding("do_thing", ("x",), "Do a thing"),
    )

    def __init__(self, app: App) -> None:
        super().__init__(app)
        self.events: list[str] = []
        self.actions: list[tuple[str, str]] = []

    def on_enter(self) -> None:
        self.events.append("enter")

    def on_resume(self) -> None:
        self.events.append("resume")

    def on_leave(self) -> None:
        self.events.append("leave")

    def on_resize(self) -> None:
        self.events.append("resize")

    def render(self, frame: Any) -> None:
        frame.draw_header("dummy")
        frame.draw_status("ignored")

    def handle_action(self, action: str, key: Key) -> bool:
        self.actions.append((action, key.name))
        return True

    def status_text(self) -> str:
        return "dummy status"


@pytest.fixture
def app() -> App:
    cache = Cache(":memory:")
    client = object()
    application = App(Config(), client, cache)
    yield application
    cache.close()


def test_screen_stack_lifecycle_and_back(app: App) -> None:
    first = DummyScreen(app)
    second = Screen(app)
    second.name = "help"
    second.title = "Help"
    second.render = lambda frame: None  # type: ignore[method-assign]

    app.push_screen(first)
    assert app.current is first
    assert first.events == ["enter"]

    app.push_screen(second)
    assert app.current is second
    assert app.screens == [first, second]

    popped = app.pop_screen()
    assert popped is second
    assert app.current is first
    assert first.events == ["enter", "resume"]

    replacement = DummyScreen(app)
    replacement.name = "help"
    app.replace_screen(replacement)
    assert app.current is replacement
    assert first.events[-1] == "leave"


def test_global_q_back_and_Q_quit_anywhere(app: App) -> None:
    root = DummyScreen(app)
    app.push_screen(root)
    overlay = DummyScreen(app)
    overlay.name = "help"
    app.push_screen(overlay)
    app.handle_key(Key("q", "q"))
    assert app.current is root
    assert app.running is True
    app.handle_key(Key("q", "q"))
    assert app.running is False
    assert app.screens == []


def test_Q_quits_from_any_screen(app: App) -> None:
    root = DummyScreen(app)
    app.push_screen(root)
    help_overlay = DummyScreen(app)
    help_overlay.name = "help"
    app.push_screen(help_overlay)
    app.handle_key(Key("Q", "Q"))
    assert app.running is False
    assert root.events[-1] == "leave"
    assert help_overlay.events[-1] == "leave"


def test_screen_key_dispatch_and_arrows(app: App) -> None:
    screen = DummyScreen(app)
    app.push_screen(screen)
    assert app.handle_key(Key("x", "x")) is True
    assert screen.actions == [("do_thing", "x")]
    assert app.handle_key(Key("UP")) is True
    assert screen.actions[-1] == ("up", "UP")
    assert app.handle_key(Key("Z", "Z")) is False


def test_resize_handling_calls_terminal_frame_and_screen(app: App) -> None:
    screen = DummyScreen(app)
    app.push_screen(screen)
    term = FakeTerminal()
    frame = FakeFrame()
    app.term = term
    app.frame = frame
    app.handle_key(Key("RESIZE"))
    app.render()
    assert term.handle_resize_calls == 1
    assert frame.resized == 1
    assert "resize" in screen.events
    assert frame.refreshed >= 1


def test_config_keybinding_override_and_live_help(app: App) -> None:
    config = Config(keybindings={"feedlist.refresh": ["z", "F2"]})
    cache = Cache(":memory:")
    try:
        class MinimalClient:
            def categories(self):
                return []

            def feeds(self):
                return []

            def feed_counters(self):
                return {"reads": {}, "unreads": {}}

            def refresh_all_feeds(self):
                pass

        custom_app = App(config, MinimalClient(), cache)
        from miniread.ui.feedlist import FeedListScreen

        screen = FeedListScreen(custom_app)
        custom_app.push_screen(screen)
        custom_app.wait_for_background(1.0)
        assert custom_app.handle_key(Key("z", "z")) is True
        assert "feedlist_refresh_all" in custom_app.jobs
        custom_app.wait_for_background(1.0)
        assert custom_app.handle_key(Key("?", "?")) is True
        help_screen = custom_app.current
        assert help_screen is not None and help_screen.name == "help"
        from miniread.ui.help import build_help_lines

        lines = [row.text for row in build_help_lines(custom_app, help_screen.parent)]
        joined = "\n".join(lines)
        refresh_line = next(
            line for line in lines if "feedlist.refresh" in line
        )
        assert "z, F2" in refresh_line
        assert "Refresh all feeds (background)" in refresh_line
        assert not any(
            line.strip().startswith("R")
            and "Refresh all feeds" in line
            for line in lines
        )
        assert "Global keys" in joined
        assert "Show help for this screen" in joined
        assert "Q" in joined
    finally:
        cache.close()


def test_invalid_keybinding_config_rejected() -> None:
    with pytest.raises(ConfigError) as excinfo:
        App(Config(keybindings={"feedlist.nope": ["x"]}), object(), Cache(":memory:"))
    assert "unknown keybinding action" in str(excinfo.value)

    cache = Cache(":memory:")
    try:
        with pytest.raises(ConfigError) as excinfo:
            App(Config(keybindings={"feedlist.refresh": ["NOTAKEY"]}), object(), cache)
        assert "unknown key name" in str(excinfo.value)
    finally:
        cache.close()


def test_keybinding_conflict_and_duplicate_validation_rejects_bad_configs() -> None:
    cases = [
        (
            {"entrylist.open": ["o", "RET"]},
            ("duplicate", "o", "open", "cycle_order"),
        ),
        (
            {"feedlist.refresh": ["q"]},
            ("conflict", "q", "feedlist.refresh", "back"),
        ),
        (
            {"feedlist.refresh": ["j"]},
            ("duplicate", "j", "down", "refresh"),
        ),
        (
            {"feedlist.refresh": ["z", "z"]},
            ("duplicate", "z", "refresh"),
        ),
        (
            {"global.quit": ["q"]},
            ("duplicate", "q", "back", "quit"),
        ),
        (
            {"error.continue_cache": ["q"]},
            ("conflict", "error.continue_cache", "q", "back"),
        ),
    ]
    for keybindings, fragments in cases:
        cache = Cache(":memory:")
        try:
            with pytest.raises(ConfigError) as excinfo:
                App(Config(keybindings=keybindings), object(), cache)
            message = str(excinfo.value)
            lowered = message.lower()
            assert "conflict" in lowered or "duplicate" in lowered
            assert "[keybindings]" in message
            for fragment in fragments:
                assert fragment in message
        finally:
            cache.close()


def test_valid_keybinding_overrides_are_accepted() -> None:
    from miniread.ui.entrylist import EntryListScreen
    from miniread.ui.feedlist import FeedListScreen

    cache = Cache(":memory:")
    try:
        config = Config(
            keybindings={
                "feedlist.refresh": ["z"],
                "entrylist.open": ["l", "RET"],
            }
        )
        application = App(config, object(), cache)
        feed_bindings = {
            binding.action: binding.keys
            for binding in application._effective_for(
                "feedlist", FeedListScreen.default_bindings
            )
        }
        entry_bindings = {
            binding.action: binding.keys
            for binding in application._effective_for(
                "entrylist", EntryListScreen.default_bindings
            )
        }
        assert feed_bindings["refresh"] == ("z",)
        assert entry_bindings["open"] == ("l", "ENTER")
    finally:
        cache.close()


def test_background_job_runs_in_thread_and_callback_on_main(app: App) -> None:
    main_thread = threading.get_ident()
    worker_thread: list[int] = []
    callback_thread: list[int] = []

    def work() -> str:
        worker_thread.append(threading.get_ident())
        time.sleep(0.02)
        return "done"

    def done(value: str) -> None:
        callback_thread.append(threading.get_ident())
        app.set_status(value)

    assert app.start_background("job", "Working…", work, on_success=done) is True
    assert app.busy is True
    assert app.status_line()[0].startswith(SPINNER_FRAMES[0])
    assert "Working…" in app.status_line()[0]
    # Duplicate job name is refused while active.
    assert app.start_background("job", "Again…", work) is False
    assert app.wait_for_background(2.0) is True
    assert worker_thread and worker_thread[0] != main_thread
    assert callback_thread == [main_thread]
    assert app.status_line()[0] == "done"
    assert app.busy is False


def test_background_error_calls_error_callback_and_spinner_ticks(app: App) -> None:
    errors: list[str] = []

    def work() -> None:
        time.sleep(0.03)
        raise RuntimeError("network down")

    app.start_background(
        "fail", "Trying…", work, on_error=lambda exc: errors.append(str(exc))
    )
    assert app.tick() is True
    assert app.spinner_index == 1
    app.wait_for_background(2.0)
    assert errors == ["network down"]
    assert app.busy is False


def test_confirm_prompt_yes_no_and_config_skip(app: App) -> None:
    calls: list[str] = []
    app.request_confirm("Catch up all?", lambda: calls.append("yes"))
    assert app.status_line()[0].endswith("[y/N]")
    app.handle_key(Key("n", "n"))
    assert calls == []
    assert app.status_line()[0] == "Cancelled"

    app.request_confirm("Catch up all?", lambda: calls.append("yes"))
    app.handle_key(Key("y", "y"))
    assert calls == ["yes"]

    # ESC cancels, Q still quits from a confirmation.
    app.request_confirm("Again?", lambda: calls.append("no"), on_cancel=lambda: calls.append("cancel"))
    app.handle_key(Key("ESC"))
    assert calls == ["yes", "cancel"]

    app.status_line()
    no_confirm_config = Config(behaviour=BehaviourConfig(confirm_catchup=False))
    app2 = App(no_confirm_config, object(), Cache(":memory:"))
    try:
        app2.request_confirm("Skip?", lambda: calls.append("skipped"))
        assert calls[-1] == "skipped"
        assert app2.confirm_state is None
    finally:
        app2.cache.close()


def test_command_prompt_history_completion_editing_and_esc(app: App) -> None:
    screen = DummyScreen(app)
    app.push_screen(screen)
    app.handle_key(Key(":", ":"))
    prompt = app.prompt
    assert prompt is not None
    assert app.status_line()[0] == ":"
    for char in "he":
        app.handle_key(Key(char, char))
    assert app.status_line()[0] == ":he"
    app.handle_key(Key("TAB"))
    assert app.prompt is not None
    assert app.prompt.editor.text == "help "
    # Backspace, left/right editing, ESC cancel.
    for _ in range(5):
        app.handle_key(Key("BACKSPACE"))
    assert app.prompt.editor.text == ""
    for char in "quit":
        app.handle_key(Key(char, char))
    app.handle_key(Key("ESC"))
    assert app.prompt is None
    assert app.running is True

    # Submit a command and check history browsing.
    app.handle_key(Key(":", ":"))
    for char in "help":
        app.handle_key(Key(char, char))
    app.handle_key(Key("ENTER"))
    assert app.current is not None and app.current.name == "help"
    assert app.command_history == ["help"]
    app.handle_key(Key("q", "q"))  # close help
    app.handle_key(Key(":", ":"))
    app.handle_key(Key("UP"))
    assert app.prompt is not None
    assert app.prompt.editor.text == "help"
    app.handle_key(Key("DOWN"))
    assert app.prompt.editor.text == ""
    app.handle_key(Key("ESC"))


def test_command_line_editing_keys(app: App) -> None:
    screen = DummyScreen(app)
    app.push_screen(screen)
    app.open_command_prompt()
    for ch in "abcd":
        app.handle_key(Key(ch, ch))
    app.handle_key(Key("LEFT"))
    app.handle_key(Key("LEFT"))
    app.handle_key(Key("BACKSPACE"))  # remove b -> acd, cursor after a
    assert app.prompt is not None
    assert app.prompt.editor.text == "acd"
    assert app.prompt.editor.cursor == 1
    app.handle_key(Key("DELETE"))
    assert app.prompt.editor.text == "ad"
    app.handle_key(Key("HOME"))
    app.handle_key(Key("RIGHT"))
    app.handle_key(Key("SPACE"))
    assert app.prompt.editor.text == "a d"
    app.handle_key(Key("END"))
    app.handle_key(Key("BACKSPACE"))
    app.handle_key(Key("BACKSPACE"))
    assert app.prompt.editor.text == "a"
    app.handle_key(Key("ESC"))


def test_command_source_hook_and_errors(app: App, tmp_path: Path) -> None:
    script = tmp_path / "hook.py"
    script.write_text(
        "app.set_flag = True\napp.set_status('hook ran')\n", encoding="utf-8"
    )
    app.execute_command(f"source {script}")
    assert getattr(app, "set_flag", False) is True
    assert app.status_line()[0] == "hook ran"

    missing = tmp_path / "missing.py"
    app.execute_command(f"source {missing}")
    assert app.status_error is True
    assert "file not found" in app.status_message

    broken = tmp_path / "broken.py"
    broken.write_text("raise ValueError('boom')\n", encoding="utf-8")
    app.execute_command(f"source {broken}")
    assert app.status_error is True
    assert "ValueError: boom" in app.status_message

    app.execute_command("unknown-command")
    assert app.status_error is True
    assert "unknown command" in app.status_message


def test_command_quit_exits(app: App) -> None:
    screen = DummyScreen(app)
    app.push_screen(screen)
    app.execute_command("quit")
    assert app.running is False


def test_error_choice_screen_actions() -> None:
    cache = Cache(":memory:")
    try:
        application = App(Config(), object(), cache)
        screen = DummyScreen(application)
        application.push_screen(screen)
        continued: list[str] = []
        error_screen = ErrorChoiceScreen(
            application,
            "connection refused",
            on_continue=lambda: continued.append("cache"),
        )
        application.push_screen(error_screen)
        frame = FakeFrame()
        application.frame = frame
        application.render()
        assert frame.header == "Connection error"
        rendered = "\n".join(row.text for row in error_screen._list.items)
        assert "connection refused" in rendered
        assert "[y] Work from cache" in rendered
        assert "[n] Quit" in rendered
        assert application.status_line()[0] == "y work from cache — n quit"
        application.handle_key(Key("y", "y"))
        assert continued == ["cache"]
        assert application.current is screen
    finally:
        cache.close()


def test_error_choice_modal_blocks_global_keys_and_macros() -> None:
    cache = Cache(":memory:")
    try:
        application = App(Config(macros={"z": ["y"]}), object(), cache)
        parent = DummyScreen(application)
        application.push_screen(parent)
        continued: list[str] = []
        error_screen = ErrorChoiceScreen(
            application,
            "offline",
            on_continue=lambda: continued.append("cache"),
        )
        application.push_screen(error_screen)
        for key in (
            Key("q", "q"),
            Key("BACKSPACE"),
            Key("?", "?"),
            Key(":", ":"),
            Key("z", "z"),
        ):
            assert application.handle_key(key) is False
            assert application.current is error_screen
            assert application.prompt is None
            assert application.running is True
            assert continued == []
        # Q remains bound to discard_quit on the error screen.
        assert application.handle_key(Key("Q", "Q")) is True
        assert application.running is False
    finally:
        cache.close()


def test_error_choice_rebound_keys_update_labels_and_dispatch() -> None:
    cache = Cache(":memory:")
    try:
        config = Config(
            keybindings={
                "error.continue_cache": ["c"],
                "error.discard_quit": ["x"],
            }
        )
        application = App(config, object(), cache)
        parent = DummyScreen(application)
        application.push_screen(parent)
        continued: list[str] = []
        error_screen = ErrorChoiceScreen(
            application,
            "offline",
            on_continue=lambda: continued.append("cache"),
        )
        application.push_screen(error_screen)
        frame = FakeFrame()
        application.frame = frame
        application.render()
        rendered = "\n".join(row.text for row in error_screen._list.items)
        assert "[c] Work from cache" in rendered
        assert "[x] Quit" in rendered
        assert "[y] Work from cache" not in rendered
        assert application.status_line()[0] == "c work from cache — x quit"
        assert application.handle_key(Key("c", "c")) is True
        assert continued == ["cache"]
        assert application.current is parent
    finally:
        cache.close()


def test_browser_command_preserves_quotes_and_rejects_malformed(app: App) -> None:
    app.execute_command(':browser "/path/with spaces/browser" %u')
    assert app.browser_command == '"/path/with spaces/browser" %u'
    assert app.status_error is False
    assert (
        app.status_message
        == 'Browser command: "/path/with spaces/browser" %u'
    )

    # No arguments shows the current template without changing it.
    app.execute_command("browser")
    assert app.browser_command == '"/path/with spaces/browser" %u'
    assert (
        app.status_message
        == 'Browser command: "/path/with spaces/browser" %u'
    )

    # Leading whitespace after the command is stripped; inner spacing is kept.
    app.execute_command('browser    "/other path/browser"   --new %u')
    assert app.browser_command == '"/other path/browser"   --new %u'

    app.execute_command('browser "unterminated %u')
    assert app.status_error is True
    assert "command:" in app.status_message


def test_run_loop_renders_dispatches_resize_and_quits() -> None:
    cache = Cache(":memory:")
    try:
        application = App(Config(), object(), cache)
        screen = DummyScreen(application)
        term = FakeTerminal()
        frame = FakeFrame()
        reader = ScriptedReader([Key("k", "k"), Key("x", "x"), Key("RESIZE"), Key("Q", "Q")])
        application.screens.append(screen)
        screen.on_enter()
        result = application.run(term, frame=frame, key_reader=reader)
        assert result == 0
        assert screen.actions == [("up", "k"), ("do_thing", "x")]
        assert term.handle_resize_calls == 1
        assert frame.resized == 1
        assert frame.refreshed >= 4
    finally:
        cache.close()


def test_run_loop_spinner_ticks_while_background_job_runs() -> None:
    cache = Cache(":memory:")
    try:
        application = App(Config(), object(), cache)
        screen = DummyScreen(application)

        def slow() -> str:
            time.sleep(0.08)
            return "finished"

        def start_job(action: str, key: Key) -> bool:
            if action == "do_thing":
                application.start_background(
                    "slow", "Working…", slow, on_success=application.set_status
                )
            return True

        screen.handle_action = start_job  # type: ignore[method-assign]
        term = FakeTerminal()
        frame = FakeFrame()
        reader = ScriptedReader(
            [Key("x", "x")], after_seconds=0.25, final_key=Key("Q", "Q")
        )
        application.screens.append(screen)
        screen.on_enter()
        start = time.monotonic()
        result = application.run(term, frame=frame, key_reader=reader)
        elapsed = time.monotonic() - start
        assert result == 0
        assert elapsed < 1.0
        # While the job was running the loop polled with a timeout and
        # eventually drained the success callback.
        assert any(t == 100 for t in reader.polls)
        assert application.status_message == "finished"
        assert application.busy is False
    finally:
        cache.close()


def test_open_prompt_generic_supports_initial_and_callback(app: App) -> None:
    submitted: list[str] = []
    app.open_prompt(
        "Name: ",
        initial="abc",
        on_submit=submitted.append,
    )
    assert app.status_line()[0] == "Name: abc"
    app.handle_key(Key("d", "d"))
    app.handle_key(Key("ENTER"))
    assert submitted == ["abcd"]
    assert app.prompt is None


def test_open_choose_modal_picker_jk_select_and_render(app: App) -> None:
    screen = DummyScreen(app)
    app.push_screen(screen)
    selected: list[Any] = []
    app.app_choose(
        "Pick one",
        [{"name": "one"}, {"name": "two"}, {"name": "three"}],
        selected.append,
        label=lambda item: str(item["name"]).upper(),
    )
    assert app.choose_state is not None
    assert app.status_line()[0] == "j/k move — ENTER select — ESC cancel"

    frame = FakeFrame()
    app.frame = frame
    app.render()
    assert frame.header == "Pick one"
    assert [row.text for row in frame.listed.items] == [
        "> ONE",
        "  TWO",
        "  THREE",
    ]

    app.handle_key(Key("j", "j"))
    app.handle_key(Key("DOWN"))
    app.handle_key(Key("j", "j"))  # clamped at the end
    app.render()
    assert [row.text for row in frame.listed.items][2] == "> THREE"

    app.handle_key(Key("k", "k"))
    app.handle_key(Key("UP"))
    app.render()
    assert [row.text for row in frame.listed.items][0].startswith("> ")
    assert frame.listed.items[0].text == "> ONE"

    app.handle_key(Key("G", "G"))
    app.render()
    assert [row.text for row in frame.listed.items][2] == "> THREE"
    app.handle_key(Key("g", "g"))
    app.render()
    assert app.choose_state is not None and app.choose_state.cursor == 0
    assert frame.listed.items[0].text == "> ONE"
    app.handle_key(Key("j", "j"))
    app.handle_key(Key("ENTER"))
    assert app.choose_state is None
    assert selected == [{"name": "two"}]


def _macro_screen(application: App) -> DummyScreen:
    screen = DummyScreen(application)
    screen.default_bindings = (
        Binding("up", ("k", "UP"), "Move up"),
        Binding("do_thing", ("x",), "Do a thing"),
        Binding("open", ("ENTER",), "Open"),
        Binding("mark", ("m",), "Mark"),
        Binding("top", ("g",), "Top"),
    )
    application.push_screen(screen)
    return screen


def test_invalid_macro_config_rejected() -> None:
    cases = [
        ({"": ["ENTER"]}, "non-empty"),
        ({"g N": ["ENTER"]}, "whitespace"),
        ({"gN": []}, "at least one key"),
        ({"gN": ["NOTAKEY"]}, "unknown key name"),
        ({"gN": ["ENTER", ""]}, "empty key name"),
    ]
    for macros, fragment in cases:
        cache = Cache(":memory:")
        try:
            with pytest.raises(ConfigError) as excinfo:
                App(Config(macros=macros), object(), cache)
            assert fragment in str(excinfo.value)
        finally:
            cache.close()


def test_single_key_macro_takes_priority_over_binding() -> None:
    cache = Cache(":memory:")
    try:
        application = App(Config(macros={"x": ["k"]}), object(), cache)
        screen = _macro_screen(application)
        assert application.handle_key(Key("x", "x")) is True
        assert screen.actions == [("up", "k")]
    finally:
        cache.close()


def test_multi_key_macro_prefix_case_and_expansion_order() -> None:
    cache = Cache(":memory:")
    try:
        config = Config(macros={"gN": ["ENTER", "m"], "gn": ["x"]})
        application = App(config, object(), cache)
        screen = _macro_screen(application)

        # First key of a multi-key trigger is buffered, not dispatched.
        assert application.handle_key(Key("g", "g")) is True
        assert screen.actions == []
        assert application.handle_key(Key("N", "N")) is True
        assert screen.actions == [("open", "ENTER"), ("mark", "m")]

        # Triggers are case-sensitive: gn is a different macro.
        screen.actions.clear()
        application.handle_key(Key("g", "g"))
        application.handle_key(Key("n", "n"))
        assert screen.actions == [("do_thing", "x")]
    finally:
        cache.close()


def test_macro_prefix_fallback_replays_buffered_and_current_keys() -> None:
    cache = Cache(":memory:")
    try:
        application = App(Config(macros={"gN": ["ENTER"]}), object(), cache)
        screen = _macro_screen(application)

        assert application.handle_key(Key("g", "g")) is True
        assert screen.actions == []
        assert application.handle_key(Key("x", "x")) is True
        assert screen.actions == [("top", "g"), ("do_thing", "x")]
    finally:
        cache.close()


def test_escape_cancels_pending_macro_prefix() -> None:
    cache = Cache(":memory:")
    try:
        application = App(Config(macros={"gN": ["ENTER"]}), object(), cache)
        screen = _macro_screen(application)

        application.handle_key(Key("g", "g"))
        assert application.handle_key(Key("ESC")) is True
        assert screen.actions == []
        assert application.handle_key(Key("N", "N")) is False
        assert screen.actions == []

        application.handle_key(Key("g", "g"))
        assert application.handle_key(Key("N", "N")) is True
        assert screen.actions == [("open", "ENTER")]
    finally:
        cache.close()


def test_macros_not_intercepted_in_prompts_confirm_or_choose() -> None:
    cache = Cache(":memory:")
    try:
        config = Config(macros={"a": ["x"], "gz": ["ENTER"]})
        application = App(config, object(), cache)
        screen = _macro_screen(application)

        application.open_prompt("Name: ")
        for char in "gza":
            application.handle_key(Key(char, char))
        assert application.prompt is not None
        assert application.prompt.editor.text == "gza"
        assert screen.actions == []
        application.handle_key(Key("ESC"))
        assert application.prompt is None

        confirmed: list[str] = []
        application.request_confirm("Proceed?", lambda: confirmed.append("yes"))
        application.handle_key(Key("g", "g"))
        application.handle_key(Key("z", "z"))
        assert application.confirm_state is not None
        assert confirmed == []
        application.handle_key(Key("y", "y"))
        assert confirmed == ["yes"]
        assert screen.actions == []

        chosen: list[str] = []
        application.app_choose("Pick", ["one", "two"], chosen.append)
        application.handle_key(Key("g", "g"))
        application.handle_key(Key("j", "j"))
        assert application.choose_state is not None
        assert application.choose_state.cursor == 1
        application.handle_key(Key("ENTER"))
        assert chosen == ["two"]
        assert screen.actions == []
    finally:
        cache.close()


def test_macro_expansion_runs_global_actions_and_supports_self_reference_guard() -> None:
    cache = Cache(":memory:")
    try:
        application = App(Config(macros={"h": ["?"]}), object(), cache)
        _macro_screen(application)
        assert application.handle_key(Key("h", "h")) is True
        assert application.current is not None
        assert application.current.name == "help"
    finally:
        cache.close()

    for macros in ({"a": ["a"]}, {"a": ["b"], "b": ["a"]}):
        cache = Cache(":memory:")
        try:
            application = App(Config(macros=macros), object(), cache)
            screen = _macro_screen(application)
            assert application.handle_key(Key("a", "a")) is True
            assert application.status_error is True
            message = application.status_message.lower()
            assert "macro" in message
            assert "depth" in message
            assert screen.actions == []
        finally:
            cache.close()


def test_open_choose_cancel_esc_q_and_Q_quit(app: App) -> None:
    screen = DummyScreen(app)
    app.push_screen(screen)
    selected: list[Any] = []
    cancelled: list[str] = []

    app.open_choose(
        "Pick",
        ["a", "b"],
        selected.append,
        on_cancel=lambda: cancelled.append("esc"),
    )
    app.handle_key(Key("ESC"))
    assert app.choose_state is None
    assert selected == []
    assert cancelled == ["esc"]

    app.open_choose("Pick", ["a"], selected.append)
    app.handle_key(Key("q", "q"))
    assert app.choose_state is None
    assert app.status_message == "Cancelled"
    assert app.current is screen

    app.open_choose("Pick", [], selected.append)
    app.handle_key(Key("ENTER"))  # empty picker stays open and ignores ENTER
    assert app.choose_state is not None
    app.handle_key(Key("Q", "Q"))
    assert app.choose_state is None
    assert app.running is False
