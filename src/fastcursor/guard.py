"""Two watchers: one for protected games, one for the user's hand on the mouse."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from .control import RunControl
from .interfaces import Desktop

GAME_CHECK_S = 1.0
POINTER_CHECK_S = 0.015


class GameGuard:
    """Calls on_found(name) once when a protected program runs, then ends.

    This polls the process list. Windows reports new processes only to administrators (ETW) or through WMI,
    which polls too, and waiting on a process needs a handle to it, which anti-cheat software watches for.
    """

    def __init__(self, desktop: Desktop, games: frozenset[str], on_found: Callable[[str], None]):
        self._desktop, self._games, self._on_found = desktop, games, on_found
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._watch, name="guard", daemon=True)

    def check(self) -> str | None:
        """The name of a protected program that runs now."""
        return min(self._games & self._desktop.running_processes(), default=None)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._done.set()
        # on_found runs in the guard thread and may call stop().
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(GAME_CHECK_S)

    def _watch(self) -> None:
        while not self._done.is_set():
            try:
                name = self.check()
            except Exception:  # one failed read must not end the guard, the next one is a second away
                name = None
            if name:
                self._on_found(name)
                return
            self._done.wait(GAME_CHECK_S)


class PointerGuard:
    """Pauses the command when the user moves the mouse. Watches only inside `with guard:`."""

    def __init__(self, desktop: Desktop, control: RunControl, threshold: int):
        self._desktop, self._control, self._threshold = desktop, control, threshold
        self._done = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()  # so that no check runs while suspended() changes the state
        self._suspended = False

    def __enter__(self) -> PointerGuard:
        self._desktop.reset_pointer()
        self._done.clear()
        self._thread = threading.Thread(target=self._watch, name="pointer guard", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_) -> None:
        self._done.set()
        self._thread.join()

    @contextmanager
    def suspended(self) -> Iterator[None]:
        """For questions: the user needs the mouse to answer them."""
        with self._lock:
            self._suspended = True
        try:
            yield
        finally:
            with self._lock:
                self._desktop.reset_pointer()
                self._suspended = False

    def _watch(self) -> None:
        was_paused = False
        while not self._done.wait(POINTER_CHECK_S):
            with self._lock:
                if self._control.paused:
                    was_paused = True
                elif was_paused:
                    self._desktop.reset_pointer()  # the mouse is where the user left it, not where we did
                    was_paused = False
                elif not self._suspended and self._desktop.user_moved_pointer(self._threshold):
                    self._control.pause()
                    was_paused = True
