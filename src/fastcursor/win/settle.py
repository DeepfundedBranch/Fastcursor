"""Notices when the interface stops changing, so that the next step can start at once.

It listens to accessibility events (SetWinEventHook, out of context). Windows sends those to this
process as messages. Nothing is loaded into another program and no input is intercepted: this is not
an input hook. It listens only between begin() and end().
"""

from __future__ import annotations

import time
from collections.abc import Callable

from . import windows
from .message_thread import MessageThread
from .winapi import (
    WINEVENTPROC,
    GetAncestor,
    GetForegroundWindow,
    SetWinEventHook,
    UnhookWinEvent,
    process_of,
)

_FOREGROUND, _SHOW = 0x0003, 0x8002
_RANGES = (
    (_FOREGROUND, 0x0007),  # foreground window, menus
    (0x0010, 0x0017),  # dialogs, scrolling, minimize and restore
    (0x8000, 0x800E),  # objects: create, destroy, show, hide, focus, selection, state, place, name, value
)
_OBJID_WINDOW, _OBJID_CARET, _OBJID_CURSOR = 0, -8, -9
_FLAGS = 0x0000 | 0x0002  # OUTOFCONTEXT | SKIPOWNPROCESS
_GA_ROOT = 2
_TASKBARS = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")
_STOP_CHECK_S = 0.05


class SettleWatcher:
    """The message thread writes the time of the last change, the worker thread waits for quiet."""

    def __init__(self, thread: MessageThread):
        self._thread = thread
        self._hooks: list[int] = []
        self._callback = WINEVENTPROC(self._on_event)  # Windows keeps only a bare pointer to it
        self._changed = 0.0  # time.perf_counter() of the last change that counts
        self._marked = 0.0
        self._pids: dict[int, int] = {}  # thread -> process, because a destroyed window has no process

    def begin(self) -> None:
        def install() -> None:
            self._pids.clear()
            hooks = (SetWinEventHook(low, high, None, self._callback, 0, 0, _FLAGS) for low, high in _RANGES)
            self._hooks = [hook for hook in hooks if hook]

        if not self._hooks:
            self._thread.call(install)

    def end(self) -> None:
        def remove() -> None:
            for hook in self._hooks:
                UnhookWinEvent(hook)
            self._hooks = []

        if self._hooks:
            self._thread.call(remove)

    def mark(self) -> None:
        self._marked = time.perf_counter()

    def wait(self, quiet_ms: int, limit_ms: int, stop: Callable[[], bool] | None = None) -> bool:
        """True when nothing changed for quiet_ms since mark(). False at the limit or when stopped."""
        deadline = time.perf_counter() + limit_ms / 1000
        while True:
            now = time.perf_counter()
            quiet_at = max(self._marked, self._changed) + quiet_ms / 1000
            if now >= quiet_at:
                return True
            if now >= deadline or (stop and stop()):
                return False
            # Until the exact moment. time.sleep is precise on Windows, waits on a lock are 16 ms coarse.
            time.sleep(min(quiet_at - now, deadline - now, _STOP_CHECK_S))

    def _on_event(self, _hook, event: int, window: int, obj: int, _child: int, thread: int, _ms: int) -> None:
        if window and obj not in (_OBJID_CARET, _OBJID_CURSOR) and self._counts(event, window, obj, thread):
            self._changed = time.perf_counter()

    def _counts(self, event: int, window: int, obj: int, thread: int) -> bool:
        """Only the program in front and new windows, so that a video next to it does not delay a step."""
        if event == _FOREGROUND:
            return True
        front, root = GetForegroundWindow(), GetAncestor(window, _GA_ROOT)
        if (
            root and windows.class_name(root) in _TASKBARS
        ):  # the clock, and it can share a process with the front window
            return False
        # Store apps live in a frame window of another process, so the root window counts as well.
        if root and (root == front or (root == window and event == _SHOW and obj == _OBJID_WINDOW)):
            return True
        pid = process_of(window)
        if pid:
            self._pids[thread] = pid
        return self._pids.get(thread, 0) == process_of(front) != 0
