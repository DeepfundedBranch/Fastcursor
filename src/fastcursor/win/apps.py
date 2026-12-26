"""The list of installed programs, and starting one of them."""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from ctypes import POINTER, Structure, byref, c_int, sizeof
from ctypes import c_wchar_p as LPCWSTR
from pathlib import Path

from ..errors import ActionFailed
from ..model import AppEntry
from .winapi import BOOL, DWORD, HANDLE, LONG, _declare, _library, _shell32, last_error

# Get-StartApps lists desktop and Store programs, each with the AppUserModelID that starts it.
_LIST = (
    "$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
    "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"
)
_LIST_LIMIT_S = 30
_UNINSTALLER = re.compile(r"\b(un|de)install", re.IGNORECASE)  # nothing should start one by a similar name


class SHELLEXECUTEINFOW(Structure):
    _fields_ = [
        ("cbSize", DWORD), ("fMask", DWORD), ("hwnd", HANDLE), ("lpVerb", LPCWSTR), ("lpFile", LPCWSTR),
        ("lpParameters", LPCWSTR), ("lpDirectory", LPCWSTR), ("nShow", c_int), ("hInstApp", HANDLE),
        ("lpIDList", HANDLE), ("lpClass", LPCWSTR), ("hkeyClass", HANDLE), ("dwHotKey", DWORD),
        ("hIcon", HANDLE), ("hProcess", HANDLE),
    ]  # fmt: skip


ShellExecuteExW = _declare(_shell32, "ShellExecuteExW", BOOL, POINTER(SHELLEXECUTEINFOW))
CoInitializeEx = _declare(_library("ole32"), "CoInitializeEx", LONG, HANDLE, DWORD)
CoUninitialize = _declare(_library("ole32"), "CoUninitialize", None)
SEE_MASK_NOASYNC, SEE_MASK_FLAG_NO_UI = 0x100, 0x400
COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE = 0x2, 0x4
SW_SHOWNORMAL = 1


def installed() -> list[AppEntry]:
    """Takes a second or two, so call it in the background."""
    shell = Path(os.environ.get("SystemRoot", r"C:\Windows"), r"System32\WindowsPowerShell\v1.0\powershell.exe")
    try:
        answer = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", _LIST],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=_LIST_LIMIT_S,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip
        found = parse(answer.stdout.decode("utf-8-sig", "replace"))
    except (OSError, subprocess.SubprocessError, ValueError):
        found = []  # PowerShell is blocked or broken here. The Start menu still has the desktop programs.
    return found or start_menu()


def parse(text: str) -> list[AppEntry]:
    """Read the JSON from Get-StartApps. One program alone comes as an object, not as a list."""
    rows = json.loads(text) if text.strip() else []
    return _unique((row["Name"], row["AppID"]) for row in ([rows] if isinstance(rows, dict) else rows))


def start_menu() -> list[AppEntry]:
    """Desktop programs only, from the shortcuts in the Start menu."""
    folders = (Path(os.environ[v], r"Microsoft\Windows\Start Menu\Programs") for v in ("ProgramData", "APPDATA"))
    return _unique((link.stem, str(link)) for folder in folders for link in sorted(folder.rglob("*.lnk")))


def _unique(rows: Iterable[tuple[str, str]]) -> list[AppEntry]:
    apps: dict[str, AppEntry] = {}
    for name, launch_id in rows:
        if name and launch_id and not _UNINSTALLER.search(name):
            apps.setdefault(name.casefold(), AppEntry(name.strip(), launch_id))
    return list(apps.values())


def launch(app: AppEntry) -> None:
    """Start the program the way the Start menu does. It gets the same rights as fastcursor."""
    file = app.launch_id if app.launch_id.lower().endswith(".lnk") else rf"shell:AppsFolder\{app.launch_id}"
    with ThreadPoolExecutor(1) as thread:  # the shell wants a thread with its own kind of COM
        error = thread.submit(_open, file).result()
    if error:
        raise ActionFailed(f"{app.name} did not start: {ctypes.FormatError(error).strip()}")


def _open(file: str) -> int:
    """Returns a Windows error code, 0 when it worked."""
    CoInitializeEx(None, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE)
    try:
        info = SHELLEXECUTEINFOW(
            cbSize=sizeof(SHELLEXECUTEINFOW), fMask=SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI,
            lpFile=file, nShow=SW_SHOWNORMAL,
        )  # fmt: skip
        return 0 if ShellExecuteExW(byref(info)) else last_error() or 1
    finally:
        CoUninitialize()
