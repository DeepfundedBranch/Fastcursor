"""Stop and pause. One RunControl exists for the whole app; each command calls begin()."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from .errors import Stopped


class RunControl:
    """Set from any thread, checked by the worker before and during every action."""

    def __init__(self, on_change: Callable[[str], None] | None = None):
        self._stop = threading.Event()
        self._go = threading.Event()
        self._go.set()
        self.on_change = on_change or (lambda state: None)

    def begin(self) -> None:
        self._stop.clear()
        self._go.set()

    def stop(self) -> None:
        self._stop.set()
        self._go.set()  # wake a paused worker so that it can leave
        self.on_change("stopped")

    def pause(self) -> None:
        if self._go.is_set() and not self._stop.is_set():
            self._go.clear()
            self.on_change("paused")

    def resume(self) -> None:
        if not self._go.is_set():
            self._go.set()
            self.on_change("running")

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    @property
    def paused(self) -> bool:
        return not self._go.is_set()

    def is_stopped(self) -> bool:
        """The same as `stopped`, as a function to pass to waits."""
        return self._stop.is_set()

    def wait(self, seconds: float) -> None:
        """Wait, but not longer than until Stop."""
        self._stop.wait(seconds)

    def checkpoint(self) -> float:
        """Block while paused. Raise Stopped when stopped. Returns the seconds spent paused."""
        if self._stop.is_set():
            raise Stopped("Stopped.")
        if self._go.is_set():
            return 0.0
        start = time.monotonic()
        self._go.wait()
        if self._stop.is_set():
            raise Stopped("Stopped.")
        return time.monotonic() - start
