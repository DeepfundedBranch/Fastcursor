"""`fastcursor doctor`: check everything the app needs, change nothing."""

from __future__ import annotations

import contextlib
import ctypes
import os
import platform
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

from .config import Settings
from .errors import FastcursorError
from .interfaces import Desktop

OK, NOTE, WARN, FAIL = "ok", "note", "warning", "PROBLEM"
WINDOWS_11 = 22000  # first build number


class Check(NamedTuple):
    state: str
    name: str
    detail: str


def _system(settings: Settings) -> Iterator[Check]:
    build = sys.getwindowsversion().build if sys.platform == "win32" else 0
    if build >= WINDOWS_11:
        yield Check(OK, "Windows", platform.platform())
    else:
        yield Check(WARN, "Windows", f"{platform.platform()}. fastcursor is made for Windows 11.")
    yield Check(OK, "Python", f"{platform.python_version()} in {sys.prefix}")


def _data(settings: Settings) -> Iterator[Check]:
    yield _writable("Data folder", settings.data_dir)


def _routes(settings: Settings) -> Iterator[Check]:
    from .vault import RouteStore

    folder = settings.routes_dir
    if not folder.is_dir():
        if settings.vault_dir:
            yield Check(FAIL, "Routes", f"{folder} does not exist. Correct vault_dir in settings.toml.")
        else:
            yield Check(OK, "Routes", f"none yet. They will be in {folder}")
        return
    yield _writable("Route folder", folder)
    store = RouteStore(folder)
    store.refresh()
    yield Check(OK, "Routes", f"{len(store.routes)} usable")
    for file, problem in store.errors.items():
        yield Check(WARN, "Routes", f"{file}: {problem}")


def _writable(name: str, folder: Path) -> Check:
    try:
        with tempfile.TemporaryFile(dir=folder, prefix=".fastcursor-"):
            return Check(OK, name, f"{folder}, writable")
    except OSError as e:
        return Check(FAIL, name, f"{folder} is not writable: {e.strerror}")


def _rights(settings: Settings, desktop: Desktop) -> Iterator[Check]:
    if desktop.is_elevated():
        yield Check(FAIL, "Rights", "this window runs as administrator. Use a normal window, also to start fastcursor.")
    else:
        yield Check(OK, "Rights", "normal user, not administrator")


def _games(settings: Settings, desktop: Desktop) -> Iterator[Check]:
    if running := sorted(settings.games & desktop.running_processes()):
        yield Check(WARN, "Protected games", f"{', '.join(running)} runs now, so fastcursor does not start")
    else:
        yield Check(OK, "Protected games", f"none of the {len(settings.games)} in the list runs now")


def _scaling(settings: Settings, desktop: Desktop) -> Iterator[Check]:
    if _per_monitor_aware():
        yield Check(OK, "Scaling", "per monitor. fastcursor works with real pixels.")
    else:
        yield Check(FAIL, "Scaling", "Windows gives scaled coordinates, so clicks can miss. "
                    f"Remove the high DPI setting in the compatibility properties of {sys.executable}.")  # fmt: skip
    for number, m in enumerate(desktop.monitors(), 1):
        size, place = f"{m.rect.width}x{m.rect.height}", f"at {m.rect.left}, {m.rect.top}"
        yield Check(OK, f"Monitor {number}", f"{size}, scale {m.scale:.0%}, {place}{', main' if m.primary else ''}")


def _per_monitor_aware() -> bool:
    """Asks Windows itself, because `win/` cannot see it when a compatibility setting overrides its request."""
    user32 = ctypes.WinDLL("user32")
    user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    context = ctypes.c_void_p(user32.GetThreadDpiAwarenessContext())
    return user32.GetAwarenessFromDpiAwarenessContext(context) == 2


def _hotkeys(settings: Settings, desktop: Desktop) -> Iterator[Check]:
    from .__main__ import LOCK_FILE
    from .app import SingleInstance

    try:
        SingleInstance(settings.data_dir / LOCK_FILE).release()
    except FastcursorError:
        yield Check(OK, "Hotkeys", "in use by fastcursor, which runs now")
        return
    desktop.start()
    for name in ("hotkey", "stop_hotkey"):
        keys = getattr(settings, name)
        try:
            desktop.add_hotkey(keys, lambda: None)
            yield Check(OK, "Hotkeys", f"{keys} is free")
        except FastcursorError as e:
            yield Check(FAIL, "Hotkeys", f"{e} Change {name} in settings.toml.")


def _reading(settings: Settings, desktop: Desktop) -> Iterator[Check]:
    start = time.perf_counter()
    count, window = len(desktop.elements()), desktop.foreground()
    ms = (time.perf_counter() - start) * 1000
    title = f'"{window.title}"' if window else "no window"
    yield Check(OK if count else WARN, "UI Automation", f"{count} elements in {title}, first read {ms:.0f} ms")


def _apps(settings: Settings, desktop: Desktop) -> Iterator[Check]:
    count = len(desktop.apps())
    yield Check(OK if count else WARN, "Apps", f"{count} found that fastcursor can open")


def _chrome(settings: Settings) -> Iterator[Check]:
    from .chrome import find_chrome

    if path := find_chrome(settings.chrome_path):
        yield Check(OK, "Chrome", path)
    else:
        yield Check(FAIL, "Chrome", "not found. Install Chrome, or correct chrome_path in settings.toml.")


def _claude(settings: Settings) -> Iterator[Check]:
    from .claude.sdk_backend import auth_status, find_claude, paid_credentials
    from .claude.usage import Usage

    usage = Usage(settings.usage_file)
    if until := usage.limit_until:
        again = time.strftime("%d %B, %H:%M", time.localtime(until))
        yield Check(WARN, "Claude limit", f"the plan limit is reached. fastcursor calls Claude again after {again}.")
    else:
        yield Check(OK, "Claude limit", f"not reached. Calls today: {usage.calls_today}")
    yield Check(NOTE, "Paid usage", "fastcursor cannot see the settings of your account. Turn usage credits off at "
                "claude.ai, Settings, Usage. Then Claude stops at the plan limit.")  # fmt: skip
    if names := paid_credentials(os.environ):
        yield Check(FAIL, "Claude login", f"environment variables for paid usage are set: {', '.join(names)}. "
                    "fastcursor does not call Claude until you remove them.")  # fmt: skip
        return
    yield Check(OK, "Claude Code", find_claude(settings) or "the copy inside the Agent SDK")
    status = auth_status(settings)
    method = status.get("authMethod")
    if not status["loggedIn"]:
        yield Check(FAIL, "Claude login", "not logged in. Run 'claude' in a terminal and log in with your plan.")
    elif method in ("claude.ai", "oauth_token"):
        yield Check(OK, "Claude login", f"{method}, plan: {status.get('subscriptionType') or 'not reported'}")
    else:
        yield Check(FAIL, "Claude login", f"{method} is paid usage. Run 'claude auth login' and choose your plan.")


def run_doctor(settings: Settings, make_desktop: Callable[[], Desktop] | None = None) -> int:
    """Returns 1 when there is a problem that stops fastcursor or Claude, else 0."""
    failed = False

    def show(name: str, checks: Iterable[Check]) -> None:
        nonlocal failed
        try:
            for check in checks:
                failed |= check.state == FAIL
                print(f"[{check.state:^7}] {check.name}: {check.detail}")
        except Exception as e:  # one broken part must not hide the others
            failed = True
            print(f"[{FAIL}] {name}: {describe(e)}")

    show("System", _system(settings))
    show("Data folder", _data(settings))
    show("Routes", _routes(settings))
    try:
        if make_desktop is None:
            from .win import create_desktop as make_desktop
        desktop = make_desktop()
    except Exception as e:
        show("Windows", [Check(FAIL, "Windows", describe(e))])
    else:
        show("Rights", _rights(settings, desktop))
        show("Protected games", _games(settings, desktop))
        show("Scaling", _scaling(settings, desktop))
        show("Hotkeys", _hotkeys(settings, desktop))
        show("UI Automation", _reading(settings, desktop))
        show("Apps", _apps(settings, desktop))
        with contextlib.suppress(Exception):  # the process ends soon anyway
            desktop.close()
    show("Chrome", _chrome(settings))
    show("Claude", _claude(settings))
    print("\nProblems found. Correct the lines with PROBLEM." if failed else "\nReady.")
    return int(failed)


def describe(error: Exception) -> str:
    """Our own errors are written for the user, all others need their type."""
    return str(error) if isinstance(error, FastcursorError) else f"{type(error).__name__}: {error}"
