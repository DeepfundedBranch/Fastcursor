"""The few Windows calls that our own tkinter windows need. Elsewhere only fastcursor.win may call the Windows API.

On other systems the functions do nothing, or describe one unscaled screen, so that the interface can be tested there.
"""

from __future__ import annotations

import sys
import tkinter as tk

from ..model import Rect

if sys.platform == "win32":
    import ctypes
    import winreg
    from ctypes import wintypes as w

    from ..win.windows import claim_input

    GA_ROOT = 2
    GWL_EXSTYLE, GWLP_WNDPROC = -20, -4
    WM_MOUSEACTIVATE, MA_NOACTIVATE = 0x21, 3
    WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x20, 0x80, 0x80000, 0x08000000
    MONITOR_DEFAULTTONEAREST = 2
    SPI_GETMESSAGEDURATION = 0x2016
    DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND = 20, 33, 2

    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]

    def _bind(dll, name: str, result, *args):
        function = getattr(dll, name)
        function.restype, function.argtypes = result, args
        return function

    # Own WinDLL objects: the argtypes set here must not change those of other modules.
    _user32, _shcore, _dwmapi = ctypes.WinDLL("user32"), ctypes.WinDLL("shcore"), ctypes.WinDLL("dwmapi")

    _get_foreground = _bind(_user32, "GetForegroundWindow", w.HWND)
    _window_rect = _bind(_user32, "GetWindowRect", w.BOOL, w.HWND, w.LPRECT)
    _set_foreground = _bind(_user32, "SetForegroundWindow", w.BOOL, w.HWND)
    _ancestor = _bind(_user32, "GetAncestor", w.HWND, w.HWND, w.UINT)
    _get_long = _bind(_user32, "GetWindowLongPtrW", ctypes.c_ssize_t, w.HWND, ctypes.c_int)
    _set_long = _bind(_user32, "SetWindowLongPtrW", ctypes.c_ssize_t, w.HWND, ctypes.c_int, ctypes.c_ssize_t)
    _call_proc = _bind(
        _user32, "CallWindowProcW", ctypes.c_ssize_t, ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM
    )
    _system_parameter = _bind(_user32, "SystemParametersInfoW", w.BOOL, w.UINT, w.UINT, ctypes.c_void_p, w.UINT)
    _procs: list = []  # Windows calls these for as long as the windows exist
    _monitor_at = _bind(_user32, "MonitorFromPoint", w.HMONITOR, w.POINT, w.DWORD)
    _monitor_info = _bind(_user32, "GetMonitorInfoW", w.BOOL, w.HMONITOR, ctypes.POINTER(MONITORINFO))
    _monitor_dpi = _bind(
        _shcore, "GetDpiForMonitor", ctypes.c_long, w.HMONITOR, ctypes.c_int, w.LPUINT, w.LPUINT
    )  # fmt: skip
    _dwm_set = _bind(_dwmapi, "DwmSetWindowAttribute", ctypes.c_long, w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD)

    def text_scale() -> float:
        """What the user chose in Windows under Accessibility, Text size: 1.0 to 2.25."""
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Accessibility") as key:
                return min(max(winreg.QueryValueEx(key, "TextScaleFactor")[0] / 100, 1.0), 2.25)
        except (OSError, TypeError):  # it only exists after the first change
            return 1.0

    def message_ms() -> int:
        """How long messages stay at least: Accessibility, Visual effects, Dismiss notifications after."""
        seconds = w.ULONG()
        return seconds.value * 1000 if _system_parameter(SPI_GETMESSAGEDURATION, 0, ctypes.byref(seconds), 0) else 0

    def monitor_at(window: tk.Misc, x: int, y: int) -> tuple[Rect, float]:
        """Work area (without the taskbar) and scale of the monitor at, or nearest to, a screen point."""
        monitor = _monitor_at(w.POINT(x, y), MONITOR_DEFAULTTONEAREST)
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        _monitor_info(monitor, info)
        dpi, unused = w.UINT(96), w.UINT()
        _monitor_dpi(monitor, 0, dpi, unused)  # 0: the scale that the user chose
        work = info.rcWork
        return Rect(work.left, work.top, work.right, work.bottom), dpi.value / 96

    def handle(window: tk.Misc) -> int:
        """The real top-level window. Tk puts its own window inside it, and creates it at the first show."""
        return _ancestor(window.winfo_id(), GA_ROOT) or 0

    def foreground() -> int:
        return _get_foreground() or 0

    def rect(hwnd: int) -> Rect | None:
        r = w.RECT()
        return Rect(r.left, r.top, r.right, r.bottom) if _window_rect(hwnd, r) else None

    def click_through(hwnd: int) -> None:
        """The mouse does not see the window at all: clicks and the wheel go to what is below it."""
        style = _get_long(hwnd, GWL_EXSTYLE)
        _set_long(hwnd, GWL_EXSTYLE, style | WS_EX_TRANSPARENT | WS_EX_LAYERED)

    def activate(hwnd: int) -> None:
        """Bring a window to the front and give it the keyboard."""
        front = foreground()
        if not hwnd or front == hwnd or _set_foreground(hwnd):
            return
        claim_input()  # Windows refuses this when the user last worked in another program
        _set_foreground(hwnd)

    def never_activate(hwnd: int) -> None:
        """Clicks on the window work, but the keyboard stays with the program in front."""
        style = _get_long(hwnd, GWL_EXSTYLE)
        _set_long(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        tk_proc = _get_long(hwnd, GWLP_WNDPROC)

        @WNDPROC
        def proc(window, message, wparam, lparam):
            if message == WM_MOUSEACTIVATE:  # Tk answers "activate" here, whatever the style says
                return MA_NOACTIVATE
            return _call_proc(tk_proc, window, message, wparam, lparam)

        _procs.append(proc)
        _set_long(hwnd, GWLP_WNDPROC, ctypes.cast(proc, ctypes.c_void_p).value)

    def decorate(hwnd: int) -> None:
        """Round corners and a dark title bar. Windows 10 ignores what it does not know."""
        for attribute, value in ((DWMWA_USE_IMMERSIVE_DARK_MODE, 1), (DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND)):
            _dwm_set(hwnd, attribute, ctypes.byref(ctypes.c_int(value)), 4)

else:

    def text_scale() -> float:
        return 1.0

    def message_ms() -> int:
        return 0

    def monitor_at(window: tk.Misc, x: int, y: int) -> tuple[Rect, float]:
        return Rect(0, 0, window.winfo_screenwidth(), window.winfo_screenheight()), 1.0

    def handle(window: tk.Misc) -> int:
        return 0

    def foreground() -> int:
        return 0

    def rect(hwnd: int) -> Rect | None:
        return None

    def click_through(hwnd: int) -> None: ...

    def activate(hwnd: int) -> None: ...

    def never_activate(hwnd: int) -> None: ...

    def decorate(hwnd: int) -> None: ...
