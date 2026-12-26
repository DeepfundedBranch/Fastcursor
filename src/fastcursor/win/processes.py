"""Facts about running processes: names, rights, full-screen games."""

from __future__ import annotations

import ctypes
from functools import cache

from ..errors import FastcursorError
from .winapi import (
    DWORD,
    HANDLE,
    PROCESSENTRY32W,
    CloseHandle,
    CreateToolhelp32Snapshot,
    GetCurrentProcess,
    GetSidSubAuthority,
    GetSidSubAuthorityCount,
    GetTokenInformation,
    OpenProcess,
    OpenProcessToken,
    Process32FirstW,
    Process32NextW,
    SHQueryUserNotificationState,
    SystemParametersInfoW,
    last_error,
)

_TH32CS_SNAPPROCESS = 2
_INVALID_HANDLE = HANDLE(-1).value
_QUERY_LIMITED_INFORMATION, _TOKEN_QUERY, _TOKEN_INTEGRITY_LEVEL = 0x1000, 0x0008, 25
_ERROR_ACCESS_DENIED = 5
_GET_SCREEN_READER = 0x46  # SPI_GETSCREENREADER
_HIGH_INTEGRITY = 0x3000
_D3D_FULL_SCREEN = 3

HIGHER_RIGHTS = "This window runs with administrator rights. fastcursor does not, so Windows does not let it act here."


def process_names() -> dict[int, str]:
    """Process ID -> name in lower case. Reads one snapshot and opens no process."""
    snapshot = CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot == _INVALID_HANDLE:
        raise FastcursorError(f"Windows did not list the processes (error {last_error()}).")
    names = {}
    entry = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
    try:
        more = Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            names[entry.th32ProcessID] = entry.szExeFile.lower()
            more = Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        CloseHandle(snapshot)
    return names


def running_processes() -> set[str]:
    return set(process_names().values())


def fullscreen_game() -> bool:
    state = ctypes.c_int()
    return SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value == _D3D_FULL_SCREEN


def screen_reader() -> bool:
    """Narrator, NVDA, JAWS and others tell Windows that they run."""
    on = ctypes.c_int()
    return bool(SystemParametersInfoW(_GET_SCREEN_READER, 0, ctypes.byref(on), 0) and on.value)


@cache
def _own_integrity() -> int:
    return _integrity(GetCurrentProcess()) or 0


def is_elevated() -> bool:
    return _own_integrity() >= _HIGH_INTEGRITY


def blocked_reason(pid: int) -> str | None:
    """Why Windows will not let this process act on windows of that one, else None."""
    if not pid:
        return None
    process = OpenProcess(_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        # Any other error means that the process has ended.
        return HIGHER_RIGHTS if last_error() == _ERROR_ACCESS_DENIED else None
    try:
        level = _integrity(process)
    finally:
        CloseHandle(process)
    return HIGHER_RIGHTS if level is None or level > _own_integrity() else None


def _integrity(process: int) -> int | None:
    """Integrity level, 0x2000 for a normal program and 0x3000 for an administrator. None when denied."""
    token = HANDLE()
    if not OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        # TOKEN_MANDATORY_LABEL: a pointer to a SID, attributes, and then the SID itself.
        label, size = (ctypes.c_void_p * 16)(), DWORD()
        if not GetTokenInformation(
            token, _TOKEN_INTEGRITY_LEVEL, ctypes.byref(label), ctypes.sizeof(label), ctypes.byref(size)
        ):
            return None
        sid = label[0]
        return GetSidSubAuthority(sid, GetSidSubAuthorityCount(sid)[0] - 1)[0]
    finally:
        CloseHandle(token)
