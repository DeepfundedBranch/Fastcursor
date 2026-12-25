"""The recorder with real hooks. The lookups use the test window itself instead of UI Automation."""

from __future__ import annotations

import logging
import sys
import threading
import time

import pytest

from fastcursor.model import Element, Rect
from fastcursor.win import input as sent
from fastcursor.win import windows
from fastcursor.win.recorder import Recorder

pytestmark = pytest.mark.windows
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

from tk_window import TkWindow  # noqa: E402

ROLES = {"entry": "edit", "password": "edit", "button": "button"}


class Lookups:
    """What UI Automation would say about the test window."""

    def __init__(self, window: TkWindow):
        self.window = window

    def _element(self, state: dict, name: str) -> Element | None:
        if name not in ROLES:
            return None
        secret = name == "password"
        value = "" if secret else state.get(name, "")
        return Element(ROLES[name], name, name, rect=Rect(*state["rects"][name]), password=secret, value=value)

    def element_at(self, x: int, y: int) -> Element | None:
        state = self.window.ask("state")
        name = next((n for n, r in state["rects"].items() if Rect(*r).contains(x, y)), "")
        return self._element(state, name)

    def focused(self) -> Element | None:
        state = self.window.ask("state")
        return self._element(state, state["focus"])


@pytest.fixture(scope="module")
def shared():
    sent.set_dpi_awareness()
    window = TkWindow()
    yield window
    window.close()


@pytest.fixture
def window(shared):
    shared.start_in_entry()
    time.sleep(0.6)  # so that the next click never makes a double click with this one
    return shared


class Recording:
    def __init__(self, window: TkWindow, **options):
        self.events: list = []
        look = Lookups(window)
        self.recorder = Recorder(look.element_at, look.focused, windows.foreground, **options)
        self.recorder.start(self.events.append, None)

    def short(self) -> list[tuple]:
        out = []
        for e in self.events:
            name = e.element.name if e.element else ""
            match e.kind:
                case "click":
                    out.append(("click", name, e.button, e.amount))
                case "text":
                    out.append(("text", name, e.before, e.after))
                case "key":
                    out.append(("key", e.keys))
                case "scroll":
                    out.append(("scroll", name, e.direction, e.amount))
                case kind:
                    out.append((kind,))
        return out


@pytest.fixture
def recording(window, caplog):
    caplog.set_level(logging.ERROR)
    recording = Recording(window, accept_injected=True)
    assert recording.recorder.active
    yield recording
    recording.recorder.stop()
    assert not recording.recorder.active
    assert not caplog.records, caplog.text


def type_keys(text: str) -> None:
    for char in text:
        sent.press(char)


def test_click_text_and_keys(recording, window):
    type_keys("hi")
    sent.press("backspace")
    sent.press("enter")
    type_keys("ey")
    sent.click(*window.center("button"))
    sent.press("ctrl+shift+f7")
    window.until(lambda s: s["entry"] == "hey")
    recording.recorder.stop()
    assert recording.short() == [
        ("text", "entry", "", "h"),
        ("key", "enter"),
        ("text", "entry", "h", "hey"),
        ("click", "button", "left", 1),
        ("key", "ctrl+shift+f7"),
    ]
    click = recording.events[3]
    assert click.window.title == "fastcursor test window"
    left, top, right, bottom = (getattr(click.window.rect, side) for side in ("left", "top", "right", "bottom"))
    x, y = window.center("button")
    assert click.point == pytest.approx(((x - left) / (right - left), (y - top) / (bottom - top)))
    assert window.state["entry"] == "hey"  # the recorder swallowed nothing


def test_double_and_right_click(recording, window):
    sent.click(*window.center("button"), count=2)
    sent.click(*window.center("button"), button="right")
    recording.recorder.stop()
    assert recording.short() == [("click", "button", "left", 2), ("click", "button", "right", 1)]


def test_click_is_reported_without_a_next_event(recording, window):
    sent.click(*window.center("button"))
    end = time.monotonic() + 3
    while not recording.events and time.monotonic() < end:
        time.sleep(0.01)
    assert recording.short() == [("click", "button", "left", 1)]


def test_scroll(recording, window):
    sent.wheel("down", 3, *window.center("button"))
    sent.wheel("up", 1)
    recording.recorder.stop()
    assert recording.short() == [("scroll", "button", "down", 3), ("scroll", "button", "up", 1)]


def test_never_a_password(recording, window):
    sent.click(*window.center("password"))
    window.until(lambda s: s["focus"] == "password")
    type_keys("secret")
    sent.press("ctrl+a")
    sent.press("enter")
    type_keys("more")
    window.until(lambda s: "more" in s["password"])
    recording.recorder.stop()
    assert window.state["password"], "the password did not reach the field"
    assert recording.short() == [("click", "password", "left", 1)]
    assert "secret" not in repr(recording.events) and "more" not in repr(recording.events)


def test_text_ends_with_the_recording(recording, window):
    type_keys("abc")
    window.until(lambda s: s["entry"] == "abc")
    recording.recorder.stop()
    assert recording.short() == [("text", "entry", "", "abc")]


def test_nothing_after_stop(recording, window):
    recording.recorder.stop()
    recording.recorder.stop()
    assert not recording.recorder.active
    names = {t.name for t in threading.enumerate()}
    assert not {"recorder hooks", "recorder lookups"} & names, names
    sent.click(*window.center("button"))
    window.until(lambda s: any(e[0] == "button" for e in s["log"]))
    assert recording.events == []


def test_input_of_other_programs_is_ignored(window):
    recording = Recording(window)
    sent.click(*window.center("button"))
    type_keys("a")
    recording.recorder.stop()
    assert recording.events == []


def test_a_failing_lookup_and_receiver_do_not_stop_the_input(window, caplog):
    def broken(*_):
        raise RuntimeError("broken")

    recorder = Recorder(broken, broken, windows.foreground, accept_injected=True)
    recorder.start(broken, None)
    try:
        type_keys("ok")
        assert window.until(lambda s: s["entry"] == "ok")["entry"] == "ok"
    finally:
        recorder.stop()
    assert not recorder.active


def test_slow_lookup_delays_a_click_only_a_little(window):
    recorder = Recorder(lambda x, y: time.sleep(0.5), lambda: None, windows.foreground, accept_injected=True)
    recorder.start(lambda e: None, None)
    try:
        start = time.perf_counter()
        sent.click(*window.center("button"))
        window.until(lambda s: any(e[0] == "button" for e in s["log"]))
        ms = (time.perf_counter() - start) * 1000
        print(f"click with a slow lookup: {ms:.0f} ms")
        assert ms < 400
    finally:
        recorder.stop()


def test_window_change(recording):
    first = windows.foreground().handle
    other = TkWindow()
    try:
        sent.click(*other.center("button"))  # both windows are at the same place, the new one is on top
        end = time.monotonic() + 3
        while ("window",) not in recording.short() and time.monotonic() < end:
            time.sleep(0.01)
        assert ("window",) in recording.short(), recording.short()
        event = next(e for e in recording.events if e.kind == "window")
        assert event.window.title == "fastcursor test window" and event.window.handle != first
    finally:
        other.close()
