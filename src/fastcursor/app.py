"""Puts the parts together: startup, one worker for commands, recording, and a clean exit."""

from __future__ import annotations

import contextlib
import os
import queue
import sys
import threading
import time
from pathlib import Path

from . import keys, recording
from .config import GAMES_FILE, Settings
from .control import RunControl
from .errors import FastcursorError
from .executor import Executor
from .guard import GameGuard
from .interfaces import Backend, Browser, Desktop
from .model import RecordedEvent, Status
from .router import Router
from .stats import RouteStats
from .steplog import StepLog
from .vault import RouteStore

RECORD = {"record", "record route", "record a route", "start recording"}
QUIT = {"quit fastcursor", "exit fastcursor", "close fastcursor"}
EXIT_LIMIT_S = 3.0  # a hung program must not keep fastcursor alive next to a game


class SingleInstance:
    """A locked file. Windows releases it when the process ends, also after a crash."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(path, "a+b")  # noqa: SIM115 - stays open for the life of the app
        try:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._file.close()
            raise FastcursorError("fastcursor already runs. Look for its icon in the tray.") from None

    def release(self) -> None:
        self._file.close()


class App:
    """`ui` needs the UI protocol plus show_box, set_recording, mainloop and close (see ui/tk_ui.py)."""

    def __init__(self, settings: Settings, desktop: Desktop, browser: Browser, backend: Backend | None, usage, make_ui):
        self.settings, self.desktop, self.browser, self.backend, self.usage = settings, desktop, browser, backend, usage
        self.control = RunControl()
        self.log = StepLog(settings.log_dir)
        self.store = RouteStore(settings.routes_dir)
        self.stats = RouteStats(settings.stats_file)
        self.ui = make_ui(self.control, self.submit, self.suggest)
        self.executor = Executor(desktop, browser, self.ui, self.control, settings, self.log)
        agent = None
        if backend:
            from .claude.agent import ClaudeAgent

            agent = ClaudeAgent(backend, self.executor, self.ui, usage, desktop, browser, self.log)
        self.router = Router(desktop, browser, self.store, self.stats, self.executor, agent, self.ui, self.control)
        self.guard = GameGuard(desktop, settings.games, self._game_found, self.stop_recording)
        self._work: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self._busy = threading.Event()
        self._events: list[RecordedEvent] | None = None
        self._closing, self._closed = threading.Lock(), threading.Event()
        self._worker = threading.Thread(target=self._run_worker, name="worker", daemon=True)

    # Start and exit

    def start(self, allow_elevated: bool = False) -> None:
        """Raises FastcursorError when the app must not run now. `allow_elevated` is for the Windows CI tests."""
        if self.desktop.is_elevated() and not allow_elevated:
            raise FastcursorError("fastcursor must not run as administrator. Start it normally.")
        if name := self.guard.check():
            games = self.settings.data_dir / GAMES_FILE
            raise FastcursorError(f"{name} is running, so fastcursor does not start. The list is in {games}.")
        # Python switches threads every 5 ms. Shorter turns show the command box faster while the worker is busy.
        sys.setswitchinterval(0.0005)
        self.desktop.start()
        self.guard.start()
        self.store.load()
        self._worker.start()
        self.desktop.add_hotkey(self.settings.hotkey, self.open_box)
        self.desktop.add_hotkey(self.settings.stop_hotkey, self.stop)
        self.desktop.show_tray(
            f"fastcursor ({self.settings.hotkey})",
            [
                ("Command box", self.open_box),
                ("Record a route", self.start_recording),
                ("Quit", self.close),
            ],
        )
        if self.backend:
            self.backend.warm()
        self._find_chrome()
        self.log.event("start")
        for file, problem in self.store.errors.items():
            self.ui.notify(f"{file}: {problem}", error=True)

    def run(self) -> None:
        """Blocks in the interface until close() is called."""
        try:
            self.ui.mainloop()
        finally:
            self.close()
            self._closed.wait(EXIT_LIMIT_S)  # another thread may be in close(), and it ends with this one

    def close(self) -> None:
        """Hooks go first. The rest gets EXIT_LIMIT_S, then the process ends in any case."""
        if not self._closing.acquire(blocking=False):
            return
        watchdog = threading.Timer(EXIT_LIMIT_S, os._exit, (0,))
        watchdog.daemon = True
        watchdog.start()
        try:
            self.control.stop()
            self.desktop.close()
        finally:
            self.guard.stop()
            self._work.put(None)
            for part in (self.ui, self.backend, self.browser, self.stats, self.log):
                with contextlib.suppress(Exception):  # one broken part must not keep the others open
                    (part.flush if part is self.stats else part.close)() if part else None
            watchdog.cancel()
            self._closed.set()

    def _game_found(self, name: str) -> None:
        self.log.event("protected_app", name=name)
        self.close()

    # Commands

    def open_box(self) -> None:
        if self._busy.is_set():  # the box would take the focus from the program that the command works in
            self.ui.notify("A command is still running. Stop it first.", error=True)
            return
        if self.backend:
            self.backend.warm()  # does nothing when a session is ready
        self._find_chrome()
        self.ui.show_box()

    def _find_chrome(self) -> None:
        """The dedicated Chrome stays open when fastcursor ends. Without a connection it is a window like any other."""
        if not self.browser.running():
            threading.Thread(target=self._connect_chrome, name="find-chrome", daemon=True).start()

    def _connect_chrome(self) -> None:
        with contextlib.suppress(FastcursorError):  # a command that needs Chrome tells what is wrong
            self.browser.connect_running()

    def suggest(self, text: str) -> list[str]:
        return self.router.suggest(text)

    def stop(self) -> None:
        if self._events is not None:
            self.stop_recording()
        else:
            self.control.stop()

    def submit(self, command: str) -> None:
        command = command.strip()
        if not command:
            return
        if command.casefold() in QUIT:
            self.close()
        elif command.casefold() in RECORD:
            self.start_recording()
        elif self._events is not None:
            self.ui.notify("Stop the recording first.", error=True)
        elif self._busy.is_set():
            self.ui.notify("A command is still running. Stop it first.", error=True)
        else:
            self._busy.set()
            self._work.put(command)

    def _run_worker(self) -> None:
        while (command := self._work.get()) is not None:
            start = time.perf_counter()
            try:
                result = self.router.handle(command)
                self.log.event("command", outcome=result.outcome, steps=len(result.results),
                               ms=round((time.perf_counter() - start) * 1000, 1))  # fmt: skip
            except Exception as e:  # a bug in one command must not end the app
                self.log.event("crash", error=f"{type(e).__name__}: {e}")
                self.ui.notify(f"Unexpected error: {type(e).__name__}: {e}", error=True)
            finally:
                self._busy.clear()

    # Recording

    def start_recording(self) -> None:
        if self._busy.is_set() or self._events is not None:
            return
        events: list[RecordedEvent] = []
        self._events = events
        try:
            self.desktop.start_recording(events.append, self.browser if self.browser.running() else None)
        except FastcursorError as e:
            self._events = None
            self.ui.notify(str(e), error=True)
            return
        self.ui.set_recording(True, self.stop_recording)
        self.ui.status(Status(goal="Recording", state="recording", calls_today=self.usage.calls_today,
                              started=time.monotonic()))  # fmt: skip

    def stop_recording(self) -> None:
        events, self._events = self._events, None
        if events is None:
            return
        self.desktop.stop_recording()
        self.ui.set_recording(False, None)
        self.ui.status(Status(state="idle"))
        # The save form blocks, and this can be the hotkey or the interface thread.
        threading.Thread(target=self._save_later, args=(events,), name="save-recording", daemon=True).start()

    def _save_later(self, events: list[RecordedEvent]) -> None:
        while self.desktop.fullscreen_game():  # it ended the recording, and no form may open over it
            if self._closed.wait(1):
                return
        self._save_recording(events)

    def _save_recording(self, events: list[RecordedEvent]) -> None:
        # The recorder sees our own hotkeys too. A route that ends with Stop would stop itself.
        own = {keys.normal(self.settings.hotkey), keys.normal(self.settings.stop_hotkey)}
        events = [e for e in events if not (e.kind == "key" and e.keys in own)]
        draft = recording.draft(events)
        # The recorder sends an empty text event when it cannot read a field.
        unread = sum(e.kind == "text" and not (e.before or e.after) for e in events)
        if unread:
            self.ui.notify(f"The text of {unread} field(s) could not be read. Add it to the route file.", error=True)
        if not draft.steps:
            self.ui.notify("Nothing was recorded.")
            return
        typed = [("text" if i == 0 else f"text{i + 1}", text) for i, text in enumerate(draft.typed)]
        self.router.saver.save(draft.steps, "", "", typed)


def build(settings: Settings) -> App:
    """The real app. The desktop comes first: it sets the scaling mode before any window exists."""
    from .chrome import Chrome
    from .claude.sdk_backend import SdkBackend
    from .claude.usage import Usage
    from .ui.tk_ui import TkUI
    from .win import create_desktop

    desktop = create_desktop()
    usage = Usage(settings.usage_file)
    browser = Chrome(settings.chrome_profile, settings.chrome_path)
    return App(settings, desktop, browser, SdkBackend(settings, usage), usage, TkUI)
