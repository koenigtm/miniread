"""Tests for the headless logic in examples/demo_tui.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from miniread.tui.input import Key

ROOT = Path(__file__).resolve().parents[1]
DEMO_PATH = ROOT / "examples" / "demo_tui.py"


def load_demo():
    spec = importlib.util.spec_from_file_location("miniread_demo_tui", DEMO_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo = load_demo()


class FakeFrame:
    def __init__(self) -> None:
        self.header = None
        self.listed = None
        self.status = None
        self.refreshed = 0

    def draw_header(self, text: str) -> None:
        self.header = text

    def render_list(self, widget) -> None:
        self.listed = widget

    def draw_status(self, text: str) -> None:
        self.status = text

    def refresh(self) -> None:
        self.refreshed += 1


def test_demo_state_initial_position_and_status() -> None:
    state = demo.DemoState()
    assert state.running is True
    assert state.cursor == 0
    assert len(state.list) == len(demo.DEMO_ITEMS)
    assert state.status() == f"Cursor 1/{len(demo.DEMO_ITEMS)}  (j/k move, q quit)"


def test_demo_state_handles_j_k_and_bounds() -> None:
    state = demo.DemoState(["one", "two", "three"])
    assert state.handle_key(Key("j", "j")) is True
    assert state.cursor == 1
    assert state.status().startswith("Cursor 2/3")
    assert state.handle_key("j") is True
    assert state.cursor == 2
    assert state.handle_key("j") is True
    assert state.cursor == 2
    assert state.handle_key("k") is True
    assert state.cursor == 1
    assert state.handle_key("k") is True
    assert state.handle_key("k") is True
    assert state.cursor == 0


def test_demo_state_handles_navigation_keys() -> None:
    state = demo.DemoState([f"row {i}" for i in range(20)])
    state.list.visible(5)
    assert state.handle_key(Key("DOWN")) is True
    assert state.cursor == 1
    assert state.handle_key("PGDN") is True
    assert state.cursor == 6
    assert state.handle_key("PGUP") is True
    assert state.cursor == 1
    assert state.handle_key("END") is True
    assert state.cursor == 19
    assert state.handle_key("HOME") is True
    assert state.cursor == 0


def test_demo_state_handles_quit() -> None:
    for quit_key in (Key("q", "q"), "Q", Key("ESC")):
        state = demo.DemoState(["one"])
        assert state.handle_key(quit_key) is False
        assert state.running is False


def test_demo_state_render_draws_header_list_and_status() -> None:
    state = demo.DemoState(["one", "two"])
    frame = FakeFrame()
    state.render(frame)
    assert frame.header is not None and "miniread" in frame.header
    assert frame.listed is state.list
    assert frame.status == "Cursor 1/2  (j/k move, q quit)"
    assert frame.refreshed == 1


def test_demo_state_empty_list_status() -> None:
    state = demo.DemoState([])
    assert state.status() == "Cursor 0/0  (j/k move, q quit)"
    assert state.handle_key("j") is True
    assert state.cursor == 0
