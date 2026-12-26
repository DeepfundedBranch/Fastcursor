"""Hotkeys, tray icon and interface-change events."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import threading
import time

import pytest

from fastcursor.errors import FastcursorError
from fastcursor.win import input as sent
from fastcursor.win import message_thread, winapi
from fastcursor.win.message_thread import MessageThread
from fastcursor.win.settle import SettleWatcher

pytestmark = pytest.mark.windows
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

from tk_window import TkWindow  # noqa: E402

KEYS = "ctrl+alt+shift+f9"


@pytest.fixture
def thread(caplog):
    caplog.set_level(logging.ERROR)
    thread = MessageThread()
    thread.start()
    yield thread
    thread.stop()
    assert not caplog.records, caplog.text


@pytest.fixture(scope="module")
def window():
    sent.set_dpi_awareness()
    window = TkWindow()
    yield window
    window.close()


# Calls


def test_call_returns_and_raises(thread):
    name = thread.call(lambda: threading.current_thread().name)
    assert name == "messages" != threading.current_thread().name
    assert thread.call(lambda: thread.call(lambda: 7)) == 7  # from the thread itself
    with pytest.raises(ZeroDivisionError):
        thread.call(lambda: 1 / 0)
    start = time.perf_counter()
    for _ in range(100):
        thread.call(int)
    print(f"call: {(time.perf_counter() - start) * 10:.3f} ms")


def test_stop_is_final_and_repeatable():
    thread = MessageThread()
    thread.stop()
    thread.start()
    thread.start()
    thread.stop()
    thread.stop()
    with pytest.raises(FastcursorError):
        thread.call(int)
    thread.start()
    assert thread.call(lambda: 5) == 5
    thread.stop()


# Hotkeys


def test_hotkey_calls_back(thread):
    pressed = threading.Event()
    thread.add_hotkey(KEYS, pressed.set)
    sent.press(KEYS)
    assert pressed.wait(5)


def test_slow_callback_does_not_block_the_thread(thread):
    release, started = threading.Event(), threading.Event()
    thread.add_hotkey(KEYS, lambda: (started.set(), release.wait(10)))
    sent.press(KEYS)
    assert started.wait(5)
    assert thread.call(lambda: 1) == 1
    release.set()


def test_stop_from_a_callback():
    thread, stopped = MessageThread(), threading.Event()
    thread.start()
    thread.add_hotkey(KEYS, lambda: (thread.stop(), stopped.set()))
    sent.press(KEYS)
    assert stopped.wait(5)


def test_hotkey_conflict_and_release(thread):
    other = MessageThread()
    other.start()
    try:
        other.add_hotkey(KEYS, lambda: None)
        with pytest.raises(FastcursorError, match=r"ctrl\+alt\+shift\+f9"):
            thread.add_hotkey(KEYS, lambda: None)
    finally:
        other.stop()
    thread.add_hotkey(KEYS, lambda: None)  # free again


def test_hotkey_with_space(thread):
    pressed = threading.Event()
    thread.add_hotkey("ctrl+alt+shift+space", pressed.set)
    sent.press("ctrl+alt+shift+space")
    assert pressed.wait(5)


@pytest.mark.parametrize("kept", [False, True])
def test_the_rest_of_a_held_shortcut(thread, window, kept):
    """The user lets go of Ctrl and Shift first, and Space repeats. Without keep_key() the spaces go into the text."""
    talk, pressed = "ctrl+shift+space", threading.Event()
    ctrl, shift, space = (sent.VK[name] for name in talk.split("+"))
    thread.add_hotkey(talk, pressed.set)
    window.start_in_entry()
    sent._send([sent._key(ctrl), sent._key(shift), sent._key(space)])
    try:
        assert pressed.wait(5)
        with thread.keep_key(talk) if kept else contextlib.nullcontext():
            assert sent.is_held(talk) and sent.is_held(talk, any_key=True)
            sent._send([sent._key(ctrl, up=True)])
            sent._send([sent._key(space)])
            sent._send([sent._key(shift, up=True)])
            for _ in range(3):
                sent._send([sent._key(space)])
            assert sent.is_held(talk)
            sent._send([sent._key(space, up=True), sent._key(shift)])
            assert not sent.is_held(talk) and sent.is_held(talk, any_key=True)
    finally:
        sent._send([sent._key(code, up=True) for code in (ctrl, shift, space)])
    assert not sent.is_held(talk, any_key=True)
    sent.press("space")
    sent.press("a")
    state = window.until(lambda s: "a" in s["entry"])
    assert state["entry"] == " a" if kept else state["entry"].startswith("  ")


# Tray


def wait_for_menu() -> winapi.RECT:
    end = time.monotonic() + 5
    while time.monotonic() < end:
        menu, area = winapi.FindWindowExW(None, None, "#32768", None), winapi.RECT()
        if menu and winapi.IsWindowVisible(menu) and winapi.GetWindowRect(menu, ctypes.byref(area)):
            return area
        time.sleep(0.01)
    raise AssertionError("the menu did not open")


def test_tray_icon_and_menu(thread):
    chosen = threading.Event()
    thread.show_tray("fastcursor test", [("First", lambda: None), (lambda: "Second", chosen.set)])
    data = thread._tray
    assert data.hIcon, "no icon"
    if winapi.FindWindowExW(None, None, "Shell_TrayWnd", None):
        assert thread.call(lambda: winapi.Shell_NotifyIconW(message_thread._NIM_MODIFY, ctypes.byref(data)))
    taskbar_created = winapi.RegisterWindowMessageW("TaskbarCreated")
    winapi.PostMessageW(thread._window, taskbar_created, 0, 0)

    winapi.PostMessageW(thread._window, message_thread._WM_TRAY, 200 << 16 | 300, 0x10000 | message_thread._NIN_SELECT)
    area = wait_for_menu()
    sent.click((area.left + area.right) // 2, area.bottom - (area.bottom - area.top) // 4)  # the second of two
    assert chosen.wait(5)

    thread.show_tray("another text", [("Only", lambda: None)])
    thread.stop()
    assert thread._tray is None


def test_stop_closes_an_open_menu():
    thread = MessageThread()
    thread.start()
    thread.show_tray("fastcursor test", [("First", lambda: None)])
    winapi.PostMessageW(thread._window, message_thread._WM_TRAY, 200 << 16 | 300, 0x10000 | message_thread._NIN_SELECT)
    wait_for_menu()
    thread.stop()
    assert not winapi.FindWindowExW(None, None, "#32768", None)


# Interface changes


@pytest.fixture
def watcher(thread, window):
    """The test window is in front and listening has started."""
    window.start_in_entry()
    watcher = SettleWatcher(thread)
    watcher.begin()
    yield watcher
    watcher.end()


def test_quiet_when_nothing_happens(watcher):
    watcher.mark()
    start = time.perf_counter()
    assert watcher.wait(50, 2000)
    ms = (time.perf_counter() - start) * 1000
    print(f"quiet for 50 ms seen after {ms:.1f} ms")
    assert ms > 45


def test_sees_changes_then_quiet(watcher, window):
    watcher.mark()
    before = time.perf_counter()
    window.ask("change")
    assert watcher.wait(100, 5000)
    seen = watcher._changed
    assert seen > before, "no event for a changed label and a new window"
    assert time.perf_counter() - seen >= 0.1


def test_limit_while_it_keeps_changing(watcher, window):
    done = threading.Event()

    def keep_changing():
        while not done.is_set():
            window.ask("change")
            time.sleep(0.02)

    changer = threading.Thread(target=keep_changing)
    changer.start()
    try:
        watcher.mark()
        start = time.perf_counter()
        assert not watcher.wait(200, 500)
        assert 0.45 < time.perf_counter() - start < 1.0
    finally:
        done.set()
        changer.join()


def test_stop_ends_the_wait(watcher):
    watcher.mark()
    start = time.perf_counter()
    assert not watcher.wait(3000, 5000, lambda: time.perf_counter() - start > 0.1)
    assert time.perf_counter() - start < 0.5


def test_no_events_after_end(watcher, window):
    watcher.end()
    watcher.end()
    before = watcher._changed
    window.ask("change")
    assert watcher.wait(100, 1000)
    assert watcher._changed == before


def test_only_the_window_in_front_counts(watcher):
    value_change, client = 0x800E, -4
    assert watcher._counts(value_change, winapi.GetForegroundWindow(), client, 0)
    for name in ("Progman", "Shell_TrayWnd"):  # the desktop and the taskbar
        if behind := winapi.FindWindowExW(None, None, name, None):
            assert not watcher._counts(value_change, behind, client, 0), name
