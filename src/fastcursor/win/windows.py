"""Top-level windows: list, identify, bring to the front. Nothing here waits long for another program."""

from __future__ import annotations

import ctypes
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import POINTER, byref, c_int, c_uint32, c_void_p, c_wchar_p

from ..model import Rect, WindowInfo
from . import processes, screen
from .winapi import (
    _FUNCTYPE,
    BOOL,
    DWORD,
    HANDLE,
    INPUT,
    LONG,
    LPARAM,
    LRESULT,
    POINT,
    RECT,
    UINT,
    ULONG_PTR,
    WPARAM,
    FindWindowExW,
    GetAncestor,
    GetClassNameW,
    GetForegroundWindow,
    GetWindowRect,
    GetWindowThreadProcessId,
    IsWindowVisible,
    MonitorFromPoint,
    PostMessageW,
    SendInput,
    SetForegroundWindow,
    WindowFromPoint,
    _declare,
    _library,
    _user32,
    process_of,
)

_dwmapi = _library("dwmapi")
WNDENUMPROC = _FUNCTYPE(BOOL, HANDLE, LPARAM)
EnumWindows = _declare(_user32, "EnumWindows", BOOL, WNDENUMPROC, LPARAM)
GetWindow = _declare(_user32, "GetWindow", HANDLE, HANDLE, UINT)
GetWindowLongW = _declare(_user32, "GetWindowLongW", LONG, HANDLE, c_int)
GetLastActivePopup = _declare(_user32, "GetLastActivePopup", HANDLE, HANDLE)
InternalGetWindowText = _declare(_user32, "InternalGetWindowText", c_int, HANDLE, c_wchar_p, c_int)
IsIconic = _declare(_user32, "IsIconic", BOOL, HANDLE)
IsWindowEnabled = _declare(_user32, "IsWindowEnabled", BOOL, HANDLE)
ShowWindowAsync = _declare(_user32, "ShowWindowAsync", BOOL, HANDLE, c_int)
GetDlgItem = _declare(_user32, "GetDlgItem", HANDLE, HANDLE, c_int)
SendMessageTimeoutW = _declare(
    _user32, "SendMessageTimeoutW", LRESULT, HANDLE, UINT, WPARAM, LPARAM, UINT, UINT, POINTER(ULONG_PTR)
)
SetWindowDisplayAffinity = _declare(_user32, "SetWindowDisplayAffinity", BOOL, HANDLE, DWORD)
SetWindowPos = _declare(_user32, "SetWindowPos", BOOL, HANDLE, HANDLE, c_int, c_int, c_int, c_int, UINT)
OpenInputDesktop = _declare(_user32, "OpenInputDesktop", HANDLE, DWORD, BOOL, DWORD)
CloseDesktop = _declare(_user32, "CloseDesktop", BOOL, HANDLE)
DwmGetWindowAttribute = _declare(_dwmapi, "DwmGetWindowAttribute", LONG, HANDLE, DWORD, c_void_p, DWORD)

DwmFlush = _declare(_dwmapi, "DwmFlush", LONG)

GWL_STYLE, GWL_EXSTYLE = -16, -20
WS_CAPTION = 0x00C00000
WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = 0x80, 0x40000, 0x08000000
ES_MULTILINE = 0x4
GW_OWNER = 4
DIALOG_CLASS = "#32770"
GA_ROOT, GA_ROOTOWNER = 2, 3
DWMWA_EXTENDED_FRAME_BOUNDS, DWMWA_CLOAKED = 9, 14
SW_RESTORE = 9
SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_ASYNCWINDOWPOS = 0x1, 0x4, 0x10, 0x4000
WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x0, 0x11
MARGIN = 12  # pixels between our own window and the edge of the monitor
WM_NULL, WM_CLOSE, WM_SYSCOMMAND, BM_CLICK = 0x0000, 0x0010, 0x0112, 0x00F5
CATCH_UP_S = 2.0
DM_GETDEFID, DC_HASDEFID = 0x0400, 0x534B
SMTO_ABORTIFHUNG = 0x2
_COMMANDS = {
    "minimize": (WM_SYSCOMMAND, 0xF020),
    "maximize": (WM_SYSCOMMAND, 0xF030),
    "restore": (WM_SYSCOMMAND, 0xF120),
    "close": (WM_CLOSE, 0),
}
# Menus and drop-down lists. Their windows do not always belong to the thread of the main window.
_POPUP_CLASSES = {"#32768", "ComboLBox", "Xaml_WindowedPopupClass", "Microsoft.UI.Content.PopupWindowSiteBridge"}
_TOOLTIPS = {"tooltips_class32"}
_OWN_PID = os.getpid()
_names: dict[int, str] = {}  # pid -> process name


# Facts about one window


def title(hwnd: int) -> str:
    """Reads the text that Windows stores. Never sends a message, so a hung program cannot block it."""
    buffer = ctypes.create_unicode_buffer(512)
    InternalGetWindowText(hwnd, buffer, len(buffer))
    return buffer.value


def class_name(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    GetClassNameW(hwnd, buffer, len(buffer))
    return buffer.value


def rect(hwnd: int) -> Rect | None:
    """The visible frame in physical pixels, without the invisible resize border."""
    r = RECT()
    if DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, byref(r), ctypes.sizeof(r)) != 0:
        if not GetWindowRect(hwnd, byref(r)):
            return None
    return Rect(r.left, r.top, r.right, r.bottom)


def is_multiline_edit(hwnd: int) -> bool:
    return "edit" in class_name(hwnd).lower() and bool(GetWindowLongW(hwnd, GWL_STYLE) & ES_MULTILINE)


def is_open(hwnd: int) -> bool:
    return bool(IsWindowVisible(hwnd))


def is_button(hwnd: int) -> bool:
    """A push button that is a window of its own: a classic one or one of Windows Forms."""
    name = class_name(hwnd).lower() if hwnd else ""
    return name == "button" or (name.startswith("windowsforms") and ".button." in name)


def press_button(hwnd: int) -> bool:
    """Posted, so nothing waits for a dialog that the button opens."""
    return bool(PostMessageW(hwnd, BM_CLICK, 0, 0))


def catches_up(hwnd: int) -> bool:
    """Wait until the program has handled the last mouse events. False when it does not answer within 2 seconds.

    A sent message overtakes the mouse events that wait. But the program handles at least one of them before the next
    message, and all movements that wait are one event.
    """
    end, answer = time.monotonic() + CATCH_UP_S, ULONG_PTR()
    for _ in range(3):
        left = max(1, round((end - time.monotonic()) * 1000))
        if not SendMessageTimeoutW(hwnd, WM_NULL, 0, 0, SMTO_ABORTIFHUNG, left, byref(answer)):
            return False
    return True


def is_dialog(hwnd: int) -> bool:
    """A standard dialog, or a window that blocks its owner until it closes: many programs draw their own dialogs."""
    owner = GetWindow(hwnd, GW_OWNER)
    return class_name(hwnd) == DIALOG_CLASS or bool(owner and IsWindowVisible(owner) and not IsWindowEnabled(owner))


def default_button(dialog: int) -> str:
    """The button that Enter presses in a standard dialog. "" when it has none that can be read this way."""
    if class_name(dialog) != DIALOG_CLASS:  # the message means something else to other windows
        return ""
    answer = ULONG_PTR()
    if not SendMessageTimeoutW(dialog, DM_GETDEFID, 0, 0, SMTO_ABORTIFHUNG, 200, byref(answer)):
        return ""
    if answer.value >> 16 & 0xFFFF != DC_HASDEFID:
        return ""
    button = GetDlgItem(dialog, answer.value & 0xFFFF)
    return title(button).replace("&", "") if button else ""


def info(hwnd: int) -> WindowInfo:
    pid = process_of(hwnd)
    if class_name(hwnd) == "ApplicationFrameWindow":  # a frame process holds the windows of Store apps
        core = FindWindowExW(hwnd, None, "Windows.UI.Core.CoreWindow", None)
        pid = process_of(core) if core else pid
    return WindowInfo(hwnd, title(hwnd), _process_name(pid), pid, rect(hwnd))


def _process_name(pid: int) -> str:
    if pid and pid not in _names:
        running_processes()
    return _names.get(pid, "")


def running_processes() -> set[str]:
    """Every step asks this, so the names stay right even when Windows uses a process ID again."""
    global _names
    _names = processes.process_names()
    return set(_names.values())


# Which windows


def foreground_handle() -> int:
    return GetForegroundWindow() or 0


def foreground() -> WindowInfo | None:
    """The window in front. None when there is none, or when it is one of our own."""
    return _not_ours(foreground_handle())


def owner_at(x: int, y: int) -> WindowInfo | None:
    """The program window at a screen pixel. For a menu this is the window that opened it. None for our own."""
    root = root_at(x, y)
    return _not_ours(GetAncestor(root, GA_ROOTOWNER) or root) if root else None


def is_ours(hwnd: int) -> bool:
    return process_of(hwnd) == _OWN_PID


def _not_ours(hwnd: int) -> WindowInfo | None:
    return info(hwnd) if hwnd and not is_ours(hwnd) else None


def app_windows() -> list[WindowInfo]:
    """What Alt+Tab shows, most recent first. Not our own windows."""
    front = foreground_handle()  # a window that is always on top would come before it
    return [info(hwnd) for hwnd in sorted(_top_level(), key=lambda hwnd: hwnd != front) if _in_alt_tab(hwnd)]


def popups(front: int) -> list[int]:
    """Open menus and drop-down lists of the window in front, topmost first.

    They are windows of their own, above the main one, without a title bar. The taskbar is one too,
    and belongs to the same process as every Explorer window, so the process alone proves nothing.
    """
    thread, pid = _thread_and_pid(front)
    found = []
    for hwnd in _top_level():
        if hwnd == front:
            break
        if not _on_screen(hwnd) or GetWindowLongW(hwnd, GWL_STYLE) & WS_CAPTION == WS_CAPTION:
            continue
        name, (its_thread, its_pid) = class_name(hwnd), _thread_and_pid(hwnd)
        related = (
            its_thread == thread
            or GetAncestor(hwnd, GA_ROOTOWNER) == front
            or (its_pid == pid and name in _POPUP_CLASSES)
        )
        bounds = rect(hwnd)
        if related and name not in _TOOLTIPS and bounds and bounds.width > 1 and bounds.height > 1:
            found.append(hwnd)
    return found


def page(root: int) -> Rect | None:
    """The part of a Chrome window that shows the page."""
    return next(iter(pages(root)), None)


def pages(root: int) -> list[Rect]:
    """More than one when the developer tools are open in the same window."""
    child, found = None, []
    while child := FindWindowExW(root, child, "Chrome_RenderWidgetHostHWND", None):
        if IsWindowVisible(child) and (area := rect(child)):
            found.append(area)
    return found


def root_at(x: int, y: int) -> int:
    """The top-level window under a screen pixel, 0 when there is none."""
    hwnd = WindowFromPoint(POINT(x, y))
    return (GetAncestor(hwnd, GA_ROOT) or 0) if hwnd else 0


def on_a_monitor(x: int, y: int) -> bool:
    return bool(MonitorFromPoint(POINT(x, y), 0))


def secure_desktop() -> bool:
    """True while Windows shows the lock screen or a UAC question. Only Windows itself may open that desktop."""
    desktop = OpenInputDesktop(0, False, 0x0001)
    if desktop:
        CloseDesktop(desktop)
    return not desktop


def _top_level() -> list[int]:
    found: list[int] = []

    @WNDENUMPROC
    def add(hwnd, _):
        found.append(hwnd)
        return True

    EnumWindows(add, 0)
    return found


def _on_screen(hwnd: int) -> bool:
    if not IsWindowVisible(hwnd):
        return False
    cloaked = c_uint32()  # hidden from the user all the same: other virtual desktops, suspended Store apps
    DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, byref(cloaked), 4)
    return not cloaked.value


def _in_alt_tab(hwnd: int) -> bool:
    if not _on_screen(hwnd) or not title(hwnd) or is_ours(hwnd):
        return False
    style = GetWindowLongW(hwnd, GWL_EXSTYLE)
    if style & WS_EX_APPWINDOW:
        return True
    owner = GetWindow(hwnd, GW_OWNER)
    return not style & (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) and not (owner and IsWindowVisible(owner))


def _thread_and_pid(hwnd: int) -> tuple[int, int]:
    pid = DWORD()
    return GetWindowThreadProcessId(hwnd, byref(pid)), pid.value


# Actions


def claim_input() -> None:
    """Windows only lets the program that made the last input event choose the window in front.

    An empty mouse event makes that us. It moves and clicks nothing. PowerToys does the same.
    """
    SendInput(1, byref(INPUT()), ctypes.sizeof(INPUT))


def activate(hwnd: int, limit_s: float = 0.5) -> bool:
    """Bring a window to the front. True when it is there."""
    if IsIconic(hwnd):
        ShowWindowAsync(hwnd, SW_RESTORE)
    if not IsWindowEnabled(hwnd):  # it has an open dialog, which must get the keyboard instead
        hwnd = GetLastActivePopup(hwnd) or hwnd
    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        claim_input()
        SetForegroundWindow(hwnd)
        if _until(lambda: GetForegroundWindow() == hwnd and not IsIconic(hwnd), 0.1):
            return True
    return False


@contextmanager
def out_of_pictures() -> Iterator[None]:
    """Our own windows are on top, but the pictures for Claude show what is below them. The user goes on seeing them."""
    own = [hwnd for hwnd in _top_level() if is_ours(hwnd) and IsWindowVisible(hwnd)]
    try:
        for hwnd in own:
            SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        if own:
            DwmFlush()  # it counts from the next picture on that Windows puts together
        yield
    finally:
        for hwnd in own:
            SetWindowDisplayAffinity(hwnd, WDA_NONE)


def move_away(hwnd: int, x: int, y: int) -> None:
    """Ask a window of our own to go to the corner of the monitor that is farthest from a screen pixel."""
    box, area = rect(hwnd), screen.work_area(x, y)
    if box and area:
        left, right = area.left + MARGIN, area.right - MARGIN - box.width
        top, bottom = area.top + MARGIN, area.bottom - MARGIN - box.height
        place = (left if x > area.center[0] else right), (top if y > area.center[1] else bottom)
        flags = SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS
        SetWindowPos(hwnd, None, *place, 0, 0, flags)


def command(hwnd: int, name: str) -> bool:
    """The same messages that the buttons in the title bar send. Posted, so nothing waits for the program."""
    message, wparam = _COMMANDS[name]
    return bool(PostMessageW(hwnd, message, wparam, 0))


def _until(condition: Callable[[], bool], limit_s: float) -> bool:
    end = time.monotonic() + limit_s
    while not condition():
        if time.monotonic() >= end:
            return False
        time.sleep(0.002)
    return True
