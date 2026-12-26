"""Monitors and screenshots. All coordinates are physical pixels of the virtual desktop."""

from __future__ import annotations

import io
from ctypes import POINTER, Structure, byref, c_int, sizeof

from PIL import ImageGrab

from ..errors import ActionFailed
from ..model import Monitor, Rect
from .winapi import (
    _FUNCTYPE,
    BOOL,
    DWORD,
    HANDLE,
    LONG,
    LPARAM,
    POINT,
    RECT,
    UINT,
    MonitorFromPoint,
    _declare,
    _library,
    _user32,
)


class MONITORINFO(Structure):
    _fields_ = [("cbSize", DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", DWORD)]


MONITORENUMPROC = _FUNCTYPE(BOOL, HANDLE, HANDLE, POINTER(RECT), LPARAM)
EnumDisplayMonitors = _declare(
    _user32, "EnumDisplayMonitors", BOOL, HANDLE, POINTER(RECT), MONITORENUMPROC, LPARAM
)  # fmt: skip
GetMonitorInfoW = _declare(_user32, "GetMonitorInfoW", BOOL, HANDLE, POINTER(MONITORINFO))
GetThreadDpiAwarenessContext = _declare(_user32, "GetThreadDpiAwarenessContext", HANDLE)
GetAwarenessFromDpiAwarenessContext = _declare(_user32, "GetAwarenessFromDpiAwarenessContext", c_int, HANDLE)
GetDpiForMonitor = _declare(_library("shcore"), "GetDpiForMonitor", LONG, HANDLE, c_int, POINTER(UINT), POINTER(UINT))


def per_monitor_aware() -> bool:
    """Asks Windows, because a compatibility setting of the program can override what the program chose."""
    return GetAwarenessFromDpiAwarenessContext(GetThreadDpiAwarenessContext()) == 2


def work_area(x: int, y: int) -> Rect | None:
    """The monitor at a screen pixel, without the taskbar."""
    info = MONITORINFO(cbSize=sizeof(MONITORINFO))
    if not GetMonitorInfoW(MonitorFromPoint(POINT(x, y), 0), byref(info)):
        return None
    return Rect(info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom)


def monitors() -> list[Monitor]:
    found: list[Monitor] = []

    @MONITORENUMPROC
    def add(handle, _dc, _rect, _param):
        info, dpi_x, dpi_y = MONITORINFO(cbSize=sizeof(MONITORINFO)), UINT(96), UINT(96)
        GetMonitorInfoW(handle, byref(info))
        GetDpiForMonitor(handle, 0, byref(dpi_x), byref(dpi_y))
        r = info.rcMonitor
        found.append(Monitor(Rect(r.left, r.top, r.right, r.bottom), dpi_x.value / 96, bool(info.dwFlags & 1)))
        return True

    EnumDisplayMonitors(None, None, add, 0)
    return found


def screenshot(area: Rect, max_side: int) -> bytes:
    """JPEG of an area. Whatever covers the area is in the picture too."""
    try:
        # With all_screens the box counts from the main monitor, so a monitor on the left has negative numbers.
        image = ImageGrab.grab((area.left, area.top, area.right, area.bottom), all_screens=True)
    except (OSError, ValueError) as e:
        raise ActionFailed(f"Windows did not allow a screenshot: {e}") from e
    image.thumbnail((max_side, max_side))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=75)
    return out.getvalue()
