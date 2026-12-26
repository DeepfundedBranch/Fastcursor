"""Find Chrome, start it detached, and find the DevTools address of a Chrome that already runs."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from ..errors import ActionFailed

START_LIMIT_S = 20
_PORT_FILE = "DevToolsActivePort"
_FLAGS = (
    "--remote-debugging-port=0",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-backgrounding-occluded-windows",  # a page behind another window must stay awake and "visible"
    "--hide-crash-restore-bubble",  # Windows ends Chrome hard at shutdown; the bubble would cover the page
)


def find_chrome(chrome_path: str = "") -> str | None:
    """Full path of the browser, or None. A given path is the only one that counts."""
    if chrome_path:
        return chrome_path if Path(chrome_path).is_file() else None
    if sys.platform != "win32":
        return None
    folders = (os.environ.get(name) for name in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData"))
    usual = [Path(folder, "Google", "Chrome", "Application", "chrome.exe") for folder in folders if folder]
    return next((str(path) for path in [*_registered(), *usual] if Path(path).is_file()), None)


def _registered() -> list[str]:
    import winreg

    paths = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            key = winreg.QueryValue(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe")
            paths.append(key.strip('"'))
        except OSError:  # not registered in this hive
            continue
    return paths


def endpoint(profile: Path) -> tuple[int, str] | None:
    """Port and path of the browser WebSocket, as Chrome wrote them into the profile. They can be stale."""
    try:
        port, path = (profile / _PORT_FILE).read_text(encoding="ascii").split()
        return int(port), path
    except (OSError, ValueError):  # not there, locked, or only half written
        return None


def launch(chrome_path: str, profile: Path, extra_args: Sequence[str]) -> tuple[subprocess.Popen, tuple[int, str]]:
    """Start Chrome so that it outlives this process. Returns when DevTools listens."""
    exe = find_chrome(chrome_path)
    if not exe:
        raise ActionFailed(f"Chrome was not found{f' at {chrome_path}' if chrome_path else ''}.")
    profile.mkdir(parents=True, exist_ok=True)
    (profile / _PORT_FILE).unlink(missing_ok=True)
    if sys.platform == "win32":
        detach = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        detach = {"start_new_session": True}
    process = subprocess.Popen(
        [exe, f"--user-data-dir={profile.resolve()}", *_FLAGS, *extra_args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **detach,
    )
    end = time.monotonic() + START_LIMIT_S
    while not (found := endpoint(profile)):
        if process.poll() is not None:  # it gave the job to a running Chrome, or restarts itself after an update
            end = min(end, time.monotonic() + 3)
        if time.monotonic() > end:
            raise ActionFailed(
                "Chrome started without remote control. Close every Chrome window that uses the fastcursor profile."
            )
        time.sleep(0.01)
    return process, found
