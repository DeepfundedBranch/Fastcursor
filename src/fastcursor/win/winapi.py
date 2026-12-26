"""ctypes declarations for input, messages, hooks and processes. No logic.

The types have a fixed width, so sizes and pure logic can be tested on Linux too. There every
function raises when it is called.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import POINTER, Structure, Union, c_int, c_int32, c_size_t, c_ssize_t, c_uint8, c_uint16, c_uint32
from ctypes import c_void_p as HANDLE
from ctypes import c_wchar as WCHAR
from ctypes import c_wchar_p as LPCWSTR

DWORD = UINT = c_uint32
LONG = BOOL = c_int32
WPARAM = ULONG_PTR = c_size_t
LPARAM = LRESULT = c_ssize_t

_FUNCTYPE = ctypes.WINFUNCTYPE if sys.platform == "win32" else ctypes.CFUNCTYPE
WNDPROC = _FUNCTYPE(LRESULT, HANDLE, UINT, WPARAM, LPARAM)
HOOKPROC = _FUNCTYPE(LRESULT, c_int, WPARAM, LPARAM)
# hook, event, hwnd, object id, child id, thread, time
WINEVENTPROC = _FUNCTYPE(None, HANDLE, DWORD, HANDLE, LONG, LONG, DWORD, DWORD)


class POINT(Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class MSG(Structure):
    _fields_ = [
        ("hwnd", HANDLE), ("message", UINT), ("wParam", WPARAM), ("lParam", LPARAM),
        ("time", DWORD), ("pt", POINT), ("lPrivate", DWORD),
    ]  # fmt: skip


class MOUSEINPUT(Structure):
    _fields_ = [
        ("dx", LONG), ("dy", LONG), ("mouseData", DWORD), ("dwFlags", DWORD),
        ("time", DWORD), ("dwExtraInfo", ULONG_PTR),
    ]  # fmt: skip


class KEYBDINPUT(Structure):
    _fields_ = [
        ("wVk", c_uint16), ("wScan", c_uint16), ("dwFlags", DWORD), ("time", DWORD), ("dwExtraInfo", ULONG_PTR),
    ]  # fmt: skip


class _INPUTUNION(Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", DWORD), ("u", _INPUTUNION)]


class MSLLHOOKSTRUCT(Structure):
    _fields_ = [
        ("pt", POINT), ("mouseData", DWORD), ("flags", DWORD), ("time", DWORD), ("dwExtraInfo", ULONG_PTR),
    ]  # fmt: skip


class KBDLLHOOKSTRUCT(Structure):
    _fields_ = [
        ("vkCode", DWORD), ("scanCode", DWORD), ("flags", DWORD), ("time", DWORD), ("dwExtraInfo", ULONG_PTR),
    ]  # fmt: skip


class WNDCLASSEXW(Structure):
    _fields_ = [
        ("cbSize", UINT), ("style", UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", c_int), ("cbWndExtra", c_int),
        ("hInstance", HANDLE), ("hIcon", HANDLE), ("hCursor", HANDLE), ("hbrBackground", HANDLE),
        ("lpszMenuName", LPCWSTR), ("lpszClassName", LPCWSTR), ("hIconSm", HANDLE),
    ]  # fmt: skip


class NOTIFYICONDATAW(Structure):
    _fields_ = [
        ("cbSize", DWORD), ("hWnd", HANDLE), ("uID", UINT), ("uFlags", UINT), ("uCallbackMessage", UINT),
        ("hIcon", HANDLE), ("szTip", WCHAR * 128), ("dwState", DWORD), ("dwStateMask", DWORD),
        ("szInfo", WCHAR * 256), ("uVersion", UINT), ("szInfoTitle", WCHAR * 64), ("dwInfoFlags", DWORD),
        ("guidItem", c_uint8 * 16), ("hBalloonIcon", HANDLE),
    ]  # fmt: skip


class PROCESSENTRY32W(Structure):
    _fields_ = [
        ("dwSize", DWORD), ("cntUsage", DWORD), ("th32ProcessID", DWORD), ("th32DefaultHeapID", ULONG_PTR),
        ("th32ModuleID", DWORD), ("cntThreads", DWORD), ("th32ParentProcessID", DWORD), ("pcPriClassBase", LONG),
        ("dwFlags", DWORD), ("szExeFile", WCHAR * 260),
    ]  # fmt: skip


class RECT(Structure):
    _fields_ = [("left", LONG), ("top", LONG), ("right", LONG), ("bottom", LONG)]


def _library(name: str):
    return ctypes.WinDLL(name, use_last_error=True) if sys.platform == "win32" else None


def _declare(library, name: str, restype, *argtypes):
    if library is None:

        def missing(*args):
            raise OSError(f"{name} needs Windows")

        return missing
    function = getattr(library, name)
    function.restype, function.argtypes = restype, argtypes
    return function


def last_error() -> int:
    """GetLastError of the last call on this thread."""
    return ctypes.get_last_error()


_user32 = _library("user32")
_kernel32 = _library("kernel32")
_shell32 = _library("shell32")
_advapi32 = _library("advapi32")

# Input
SendInput = _declare(_user32, "SendInput", UINT, UINT, POINTER(INPUT), c_int)
GetCursorPos = _declare(_user32, "GetCursorPos", BOOL, POINTER(POINT))
GetSystemMetrics = _declare(_user32, "GetSystemMetrics", c_int, c_int)
GetAsyncKeyState = _declare(_user32, "GetAsyncKeyState", ctypes.c_int16, c_int)
GetKeyboardLayout = _declare(_user32, "GetKeyboardLayout", HANDLE, DWORD)
VkKeyScanExW = _declare(_user32, "VkKeyScanExW", ctypes.c_int16, WCHAR, HANDLE)
MapVirtualKeyW = _declare(_user32, "MapVirtualKeyW", UINT, UINT, UINT)
MapVirtualKeyExW = _declare(_user32, "MapVirtualKeyExW", UINT, UINT, UINT, HANDLE)
MonitorFromPoint = _declare(_user32, "MonitorFromPoint", HANDLE, POINT, DWORD)
SystemParametersInfoW = _declare(_user32, "SystemParametersInfoW", BOOL, UINT, UINT, HANDLE, UINT)
GetDoubleClickTime = _declare(_user32, "GetDoubleClickTime", UINT)
SetProcessDpiAwarenessContext = _declare(_user32, "SetProcessDpiAwarenessContext", BOOL, HANDLE)
SetProcessDPIAware = _declare(_user32, "SetProcessDPIAware", BOOL)

# Windows
GetForegroundWindow = _declare(_user32, "GetForegroundWindow", HANDLE)
SetForegroundWindow = _declare(_user32, "SetForegroundWindow", BOOL, HANDLE)
GetWindowThreadProcessId = _declare(_user32, "GetWindowThreadProcessId", DWORD, HANDLE, POINTER(DWORD))
GetAncestor = _declare(_user32, "GetAncestor", HANDLE, HANDLE, UINT)
WindowFromPoint = _declare(_user32, "WindowFromPoint", HANDLE, POINT)
GetClassNameW = _declare(_user32, "GetClassNameW", c_int, HANDLE, ctypes.c_wchar_p, c_int)
GetWindowTextW = _declare(_user32, "GetWindowTextW", c_int, HANDLE, ctypes.c_wchar_p, c_int)
GetWindowRect = _declare(_user32, "GetWindowRect", BOOL, HANDLE, POINTER(RECT))
FindWindowExW = _declare(_user32, "FindWindowExW", HANDLE, HANDLE, HANDLE, LPCWSTR, LPCWSTR)
IsWindowVisible = _declare(_user32, "IsWindowVisible", BOOL, HANDLE)
RegisterClassExW = _declare(_user32, "RegisterClassExW", c_uint16, POINTER(WNDCLASSEXW))
UnregisterClassW = _declare(_user32, "UnregisterClassW", BOOL, LPCWSTR, HANDLE)
CreateWindowExW = _declare(
    _user32, "CreateWindowExW", HANDLE,
    DWORD, LPCWSTR, LPCWSTR, DWORD, c_int, c_int, c_int, c_int, HANDLE, HANDLE, HANDLE, HANDLE,
)  # fmt: skip
DestroyWindow = _declare(_user32, "DestroyWindow", BOOL, HANDLE)

# Messages
DefWindowProcW = _declare(_user32, "DefWindowProcW", LRESULT, HANDLE, UINT, WPARAM, LPARAM)
GetMessageW = _declare(_user32, "GetMessageW", c_int, POINTER(MSG), HANDLE, UINT, UINT)
TranslateMessage = _declare(_user32, "TranslateMessage", BOOL, POINTER(MSG))
DispatchMessageW = _declare(_user32, "DispatchMessageW", LRESULT, POINTER(MSG))
PostMessageW = _declare(_user32, "PostMessageW", BOOL, HANDLE, UINT, WPARAM, LPARAM)
PostThreadMessageW = _declare(_user32, "PostThreadMessageW", BOOL, DWORD, UINT, WPARAM, LPARAM)
RegisterWindowMessageW = _declare(_user32, "RegisterWindowMessageW", UINT, LPCWSTR)
RegisterHotKey = _declare(_user32, "RegisterHotKey", BOOL, HANDLE, c_int, UINT, UINT)
UnregisterHotKey = _declare(_user32, "UnregisterHotKey", BOOL, HANDLE, c_int)

# Tray
CreatePopupMenu = _declare(_user32, "CreatePopupMenu", HANDLE)
AppendMenuW = _declare(_user32, "AppendMenuW", BOOL, HANDLE, UINT, ULONG_PTR, LPCWSTR)
TrackPopupMenu = _declare(
    _user32, "TrackPopupMenu", c_int, HANDLE, UINT, c_int, c_int, c_int, HANDLE, HANDLE
)  # fmt: skip
EndMenu = _declare(_user32, "EndMenu", BOOL)
DestroyMenu = _declare(_user32, "DestroyMenu", BOOL, HANDLE)
CreateIconFromResourceEx = _declare(
    _user32, "CreateIconFromResourceEx", HANDLE, ctypes.c_char_p, DWORD, BOOL, DWORD, c_int, c_int, UINT
)
DestroyIcon = _declare(_user32, "DestroyIcon", BOOL, HANDLE)
Shell_NotifyIconW = _declare(_shell32, "Shell_NotifyIconW", BOOL, DWORD, POINTER(NOTIFYICONDATAW))

# Hooks
SetWindowsHookExW = _declare(_user32, "SetWindowsHookExW", HANDLE, c_int, HOOKPROC, HANDLE, DWORD)
CallNextHookEx = _declare(_user32, "CallNextHookEx", LRESULT, HANDLE, c_int, WPARAM, LPARAM)
UnhookWindowsHookEx = _declare(_user32, "UnhookWindowsHookEx", BOOL, HANDLE)
SetWinEventHook = _declare(_user32, "SetWinEventHook", HANDLE, DWORD, DWORD, HANDLE, WINEVENTPROC, DWORD, DWORD, DWORD)
UnhookWinEvent = _declare(_user32, "UnhookWinEvent", BOOL, HANDLE)

# Processes
GetModuleHandleW = _declare(_kernel32, "GetModuleHandleW", HANDLE, LPCWSTR)
GetCurrentThreadId = _declare(_kernel32, "GetCurrentThreadId", DWORD)
GetCurrentProcess = _declare(_kernel32, "GetCurrentProcess", HANDLE)
CreateToolhelp32Snapshot = _declare(_kernel32, "CreateToolhelp32Snapshot", HANDLE, DWORD, DWORD)
Process32FirstW = _declare(_kernel32, "Process32FirstW", BOOL, HANDLE, POINTER(PROCESSENTRY32W))
Process32NextW = _declare(_kernel32, "Process32NextW", BOOL, HANDLE, POINTER(PROCESSENTRY32W))
OpenProcess = _declare(_kernel32, "OpenProcess", HANDLE, DWORD, BOOL, DWORD)
CloseHandle = _declare(_kernel32, "CloseHandle", BOOL, HANDLE)
OpenProcessToken = _declare(_advapi32, "OpenProcessToken", BOOL, HANDLE, DWORD, POINTER(HANDLE))
GetTokenInformation = _declare(_advapi32, "GetTokenInformation", BOOL, HANDLE, c_int, HANDLE, DWORD, POINTER(DWORD))
GetSidSubAuthorityCount = _declare(_advapi32, "GetSidSubAuthorityCount", POINTER(c_uint8), HANDLE)
GetSidSubAuthority = _declare(_advapi32, "GetSidSubAuthority", POINTER(DWORD), HANDLE, DWORD)
SHQueryUserNotificationState = _declare(_shell32, "SHQueryUserNotificationState", c_int32, POINTER(c_int))


def process_of(hwnd: int | None) -> int:
    """Process ID that owns the window, 0 when the window is gone."""
    pid = DWORD()
    GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value
