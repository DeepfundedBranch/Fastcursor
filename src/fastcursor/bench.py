"""`fastcursor bench`: measure the parts that decide how fast a command is, on this computer."""

from __future__ import annotations

import os
import platform
import statistics
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from .claude.usage import Usage
from .config import Settings
from .doctor import describe
from .errors import ActionFailed
from .interfaces import Desktop, Surface
from .model import WindowInfo

ROUNDS = 20
KEY = "f24"  # no program uses it. Shift would open the question about Sticky Keys after five times.
KEY_LIMIT_MS = 1000
WINDOW_LIMIT_S = 10
NOTEPAD = "notepad.exe"
SPOKEN = "scroll down three times"


def _measure(fn: Callable[[], object], rounds: int = ROUNDS) -> list[float]:
    times = []
    for _ in range(rounds):
        start = time.perf_counter()
        fn()
        times.append((time.perf_counter() - start) * 1000)
    return times


def _report(name: str, times: list[float], note: str = "") -> None:
    slowest = f"slowest {max(times):7.1f} ms" if len(times) > 1 else ""
    print(f"{name:<28} {statistics.median(times):7.1f} ms   {slowest:<18}   {note}".rstrip())


def _settle(surface: Surface) -> None:
    surface.mark()
    surface.settle()


def _bench_input(desktop: Desktop) -> None:
    """From SendInput until the key arrives in a window of our own. No other window ever gets a key."""
    import tkinter

    from .ui.window import new_root

    root = new_root()
    try:
        root.title("fastcursor bench")
        root.geometry("320x80")
        arrived = tkinter.BooleanVar(root)
        root.bind("<KeyPress>", lambda _: arrived.set(True))
        root.update()
        desktop.activate(WindowInfo(int(root.wm_frame(), 16), root.title(), "", os.getpid()))
        root.focus_force()
        root.update()

        def press() -> None:
            if window := desktop.foreground():  # None while our own window is in front
                raise ActionFailed(f'"{window.title}" came to the front, so no key was sent.')
            desktop.press(KEY)
            timer = root.after(KEY_LIMIT_MS, arrived.set, False)
            root.wait_variable(arrived)
            root.after_cancel(timer)
            if not arrived.get():
                raise ActionFailed("The key did not arrive within a second.")

        _report("Input: key to window", _measure(press), "SendInput to an own window")
    finally:
        root.destroy()


def _notepads(desktop: Desktop) -> list[WindowInfo]:
    return [w for w in desktop.windows() if w.app == NOTEPAD]


def _bench_windows(desktop: Desktop) -> None:
    """Reads Notepad, or the window in front when Notepad is open already. Never types: old tabs can come back."""
    desktop.start()
    app = next((a for a in desktop.apps() if a.name.casefold() == "notepad"), None)
    ours = bool(app) and not _notepads(desktop)
    desktop.begin_command()  # settle() sees changes only from here on
    try:
        if ours:
            desktop.launch(app)
            end = time.monotonic() + WINDOW_LIMIT_S
            while not ((window := desktop.foreground()) and window.app == NOTEPAD) and time.monotonic() < end:
                _settle(desktop)
        window = desktop.foreground()
        elements = f"{len(desktop.elements())} elements in {window.app if window else 'no window'}"
        _report("Windows: read a window", _measure(desktop.elements), elements)
        _report("Windows: picture of a window", _measure(desktop.screenshot))
        _report("Windows: settle", _measure(lambda: _settle(desktop)), "nothing changes, 50 ms is the minimum")
    finally:
        if ours:
            for window in _notepads(desktop):
                desktop.window_command(window, "close")
        desktop.end_command()


def _bench_chrome(settings: Settings) -> None:
    from .chrome import Chrome

    chrome = Chrome(settings.chrome_profile, settings.chrome_path)
    start = time.perf_counter()
    was_running = chrome.connect_running()
    try:
        if not was_running:
            chrome.start()
        ms = (time.perf_counter() - start) * 1000
        _report("Chrome: connect" if was_running else "Chrome: start", [ms])
        elements = f"{len(chrome.elements())} elements in the active tab"
        _report("Chrome: read a page", _measure(chrome.elements), elements)
        _report("Chrome: picture of a page", _measure(chrome.screenshot))
        _report("Chrome: settle", _measure(lambda: _settle(chrome)), "nothing changes, 50 ms is the minimum")
    finally:
        chrome.close() if was_running else chrome.quit()


def _bench_voice(settings: Settings) -> None:
    """Windows itself says a command into a file. The microphone is not used."""
    from .voice import Recognizer, installed

    if not installed(settings.speech_model):
        print("Voice: not measured, because the speech model is missing")
        return
    from .win.speech import speak

    recognizer = Recognizer(settings.speech_model)
    sound = speak(SPOKEN)
    start = time.perf_counter()
    heard = recognizer.text(sound)
    _report("Voice: load the model", [(time.perf_counter() - start) * 1000], "once, when fastcursor starts")
    _report("Voice: sound to text", _measure(lambda: recognizer.text(sound)), f'"{SPOKEN}" -> "{heard}"')


class _TimedUsage(Usage):
    """The backend counts a call at the moment it sends it. Before that, Claude Code starts."""

    sent = 0.0

    def add(self, tier: str) -> None:
        self.sent = time.perf_counter()
        super().add(tier)


def _bench_claude(settings: Settings) -> None:
    from .claude.sdk_backend import SdkBackend

    usage = _TimedUsage(settings.usage_file)
    backend = SdkBackend(settings, usage)
    try:
        start = time.perf_counter()
        reply = backend.ask(
            'Goal: save the file\nWindow: "Notepad"\n1 button "Save"\n2 button "Cancel"', tier="haiku", new=True
        )
        end = time.perf_counter()
    finally:
        backend.close()
    _report("Claude: start", [(usage.sent - start) * 1000], "fastcursor does this in advance")
    _report("Claude: one call", [(end - usage.sent) * 1000], f"{reply.model}, {usage.calls_today} calls today")


def run_bench(settings: Settings, claude: bool = True, make_desktop: Callable[[], Desktop] | None = None) -> int:
    """Returns 1 when a part could not be measured, else 0."""
    if make_desktop is None:
        from .win import create_desktop as make_desktop

    failed = False

    def attempt(name: str, part: Callable[[], None]) -> None:
        nonlocal failed
        try:
            part()
        except Exception as e:  # one broken part must not hide the others
            failed = True
            print(f"{name}: {describe(e)}")

    desktop = make_desktop()
    try:
        if games := sorted(settings.games & desktop.running_processes()):
            print(f"{games[0]} is running. The benchmark does not run next to a protected game.")
            return 1
        print(f"Measured now on {platform.node()}, {platform.platform()}. The numbers are only true for this computer.")
        print(f"Do not use the mouse or keyboard. Median and slowest of {ROUNDS} rounds:\n")
        # As in the app: tkinter has the main thread, and everything else one worker thread.
        attempt("Input", lambda: _bench_input(desktop))
        with ThreadPoolExecutor(1) as worker:
            attempt("Windows", worker.submit(_bench_windows, desktop).result)
            attempt("Chrome", worker.submit(_bench_chrome, settings).result)
            attempt("Voice", worker.submit(_bench_voice, settings).result)
            if claude:
                attempt("Claude", worker.submit(_bench_claude, settings).result)
    finally:
        desktop.close()
    return int(failed)
