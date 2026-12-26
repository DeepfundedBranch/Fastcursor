"""One hidden window on its own thread: hotkeys, the tray icon and a place to run message-bound calls."""

from __future__ import annotations

import contextlib
import ctypes
import io
import itertools
import logging
import queue
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future

from .. import keys as key_names
from ..errors import FastcursorError
from .input import resolve
from .winapi import (
    MSG,
    NOTIFYICONDATAW,
    WNDCLASSEXW,
    WNDPROC,
    AppendMenuW,
    CreateIconFromResourceEx,
    CreatePopupMenu,
    CreateWindowExW,
    DefWindowProcW,
    DestroyIcon,
    DestroyMenu,
    DestroyWindow,
    DispatchMessageW,
    EndMenu,
    GetMessageW,
    GetModuleHandleW,
    GetSystemMetrics,
    PostMessageW,
    RegisterClassExW,
    RegisterHotKey,
    RegisterWindowMessageW,
    SetForegroundWindow,
    Shell_NotifyIconW,
    TrackPopupMenu,
    TranslateMessage,
    UnregisterClassW,
    UnregisterHotKey,
    last_error,
)

log = logging.getLogger(__name__)

_WM_NULL, _WM_DESTROY, _WM_CONTEXTMENU, _WM_HOTKEY = 0x0000, 0x0002, 0x007B, 0x0312
_WM_CALL, _WM_TRAY = 0x8001, 0x8002  # WM_APP + n
_NIN_SELECT = 0x0400  # a left click on the tray icon
_MOD = {"alt": 1, "ctrl": 2, "shift": 4, "win": 8}
_MOD_NOREPEAT = 0x4000
_KEPT = 0x1000  # the first number for the keys of keep_key()
_ERROR_HOTKEY_ALREADY_REGISTERED = 1409
_NIM_ADD, _NIM_MODIFY, _NIM_DELETE, _NIM_SETVERSION = 0, 1, 2, 4
_NIF = 0x01 | 0x02 | 0x04 | 0x80  # MESSAGE | ICON | TIP | SHOWTIP
_NOTIFYICON_VERSION_4 = 4
_TPM = 0x0002 | 0x0080 | 0x0100  # RIGHTBUTTON | NONOTIFY | RETURNCMD
_SM_CXSMICON = 49

Menu = list[tuple[str | Callable[[], str], Callable[[], None]]]


class MessageThread:
    """Hotkey and menu callbacks run on a second thread, so a slow one never blocks the messages."""

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._window: int | None = None
        self._window_proc = WNDPROC(self._on_message)  # Windows keeps only a bare pointer to it
        self._calls: queue.SimpleQueue[tuple[Callable, Future]] = queue.SimpleQueue()
        self._callbacks: queue.SimpleQueue[Callable[[], None] | None] = queue.SimpleQueue()
        self._hotkeys: dict[int, Callable[[], None]] = {}
        self._tray: NOTIFYICONDATAW | None = None
        self._menu: Menu = []
        self._taskbar_created = 0

    def start(self) -> None:
        if self._thread:
            return
        ready: Future[None] = Future()
        self._thread = threading.Thread(target=self._run, args=(ready,), name="messages", daemon=True)
        self._thread.start()
        ready.result()
        threading.Thread(target=self._run_callbacks, name="callbacks", daemon=True).start()

    def stop(self) -> None:
        """Remove the hotkeys and the icon, and end the thread. Safe to call twice and from a callback."""
        thread, self._thread = self._thread, None
        if not thread:
            return
        with contextlib.suppress(FastcursorError):  # the window is gone already
            self._post(self._close)
        self._callbacks.put(None)
        if thread is not threading.current_thread():
            thread.join()

    def call[T](self, fn: Callable[[], T]) -> T:
        """Run fn on the message thread and return its result."""
        if threading.current_thread() is self._thread:
            return fn()
        return self._post(fn).result()

    def add_hotkey(self, keys: str, callback: Callable[[], None]) -> None:
        mods, vk = resolve(keys)
        flags = sum(_MOD[m] for m in mods) | _MOD_NOREPEAT

        def register() -> None:
            number = len(self._hotkeys) + 1
            if RegisterHotKey(self._window, number, flags, vk):
                self._hotkeys[number] = callback
                return
            error, name = last_error(), key_names.normal(keys)
            if error == _ERROR_HOTKEY_ALREADY_REGISTERED:
                raise FastcursorError(f"Another program already uses the hotkey {name}.")
            raise FastcursorError(f"Windows refused the hotkey {name} (error {error}).")

        self.call(register)

    @contextlib.contextmanager
    def keep_key(self, keys: str) -> Iterator[None]:
        """Until the end of the block, the last key of this shortcut reaches no program.

        A key that is held repeats. When Ctrl or Shift comes up first, the program in front would get the rest alone:
        spaces in a text, or a press on a button.
        """
        mods, vk = resolve(keys)
        fewer = [some for count in range(len(mods)) for some in itertools.combinations(mods, count)]
        numbers = range(_KEPT, _KEPT + len(fewer))

        def register() -> None:  # Windows refuses one that another program has, and then the key goes there anyway
            for number, some in zip(numbers, fewer, strict=True):
                RegisterHotKey(self._window, number, sum(_MOD[m] for m in some) | _MOD_NOREPEAT, vk)

        def unregister() -> None:
            for number in numbers:
                UnregisterHotKey(self._window, number)

        self.call(register)
        try:
            yield
        finally:
            with contextlib.suppress(FastcursorError):  # the thread ended, and its hotkeys with it
                self.call(unregister)

    def show_tray(self, tooltip: str, menu: Menu) -> None:
        def show() -> None:
            self._menu = menu
            if not self._tray:
                self._tray = NOTIFYICONDATAW(
                    cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self._window, uID=1, uFlags=_NIF,
                    uCallbackMessage=_WM_TRAY, hIcon=_make_icon(), uVersion=_NOTIFYICON_VERSION_4,
                )  # fmt: skip
            self._tray.szTip = tooltip[:127]
            self._add_icon()

        self.call(show)

    def _post(self, fn: Callable) -> Future:
        if self._window:
            result: Future = Future()
            self._calls.put((fn, result))
            # Post to the window, not to the thread: an open menu has its own loop, which drops thread messages.
            if PostMessageW(self._window, _WM_CALL, 0, 0):
                return result
        raise FastcursorError("The message thread does not run.")

    # On the message thread

    def _run(self, ready: Future) -> None:
        instance = GetModuleHandleW(None)
        name = f"fastcursor-{id(self)}"
        cls = WNDCLASSEXW(
            cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=self._window_proc, hInstance=instance, lpszClassName=name
        )
        try:
            self._taskbar_created = RegisterWindowMessageW("TaskbarCreated")
            RegisterClassExW(ctypes.byref(cls))
            # Not a message-only window: those do not get the TaskbarCreated broadcast.
            self._window = CreateWindowExW(0, name, "fastcursor", 0, 0, 0, 0, 0, None, None, instance, None)
            if not self._window:
                raise FastcursorError(f"Windows refused the hidden window (error {last_error()}).")
        except BaseException as e:
            self._thread = None
            ready.set_exception(e)
            return
        ready.set_result(None)
        message = MSG()
        while self._window and GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            TranslateMessage(ctypes.byref(message))
            DispatchMessageW(ctypes.byref(message))
        UnregisterClassW(name, instance)
        while not self._calls.empty():
            self._calls.get()[1].set_exception(FastcursorError("The message thread ended."))

    def _on_message(self, window: int, message: int, wparam: int, lparam: int) -> int:
        try:
            if message == _WM_CALL:
                self._run_calls()
            elif message == _WM_HOTKEY:
                if callback := self._hotkeys.get(wparam):  # None for a key that is only kept
                    self._callbacks.put(callback)
            elif message == _WM_TRAY:
                if lparam & 0xFFFF in (_WM_CONTEXTMENU, _NIN_SELECT):
                    self._open_menu(wparam)
            elif message == self._taskbar_created and self._tray:
                self._add_icon()  # Explorer restarted
            elif message == _WM_DESTROY:
                self._clean_up()
            else:
                return DefWindowProcW(window, message, wparam, lparam)
        except Exception:
            log.exception("window message %#x failed", message)
        return 0

    def _run_calls(self) -> None:
        while not self._calls.empty():
            fn, result = self._calls.get()
            try:
                result.set_result(fn())
            except BaseException as e:
                result.set_exception(e)

    def _add_icon(self) -> None:
        data = ctypes.byref(self._tray)
        # This fails while Explorer is starting. Then TaskbarCreated brings us here again.
        if Shell_NotifyIconW(_NIM_ADD, data):
            Shell_NotifyIconW(_NIM_SETVERSION, data)
        else:
            Shell_NotifyIconW(_NIM_MODIFY, data)

    def _open_menu(self, position: int) -> None:
        x, y = ctypes.c_int16(position & 0xFFFF).value, ctypes.c_int16(position >> 16 & 0xFFFF).value
        popup = CreatePopupMenu()
        for number, (label, _) in enumerate(self._menu, 1):
            AppendMenuW(popup, 0, number, label() if callable(label) else label)
        # Without the next two calls around the menu it stays open after a click somewhere else.
        SetForegroundWindow(self._window)
        choice = TrackPopupMenu(popup, _TPM, x, y, 0, self._window, None)
        PostMessageW(self._window, _WM_NULL, 0, 0)
        DestroyMenu(popup)
        if choice:
            self._callbacks.put(self._menu[choice - 1][1])

    def _close(self) -> None:
        EndMenu()
        DestroyWindow(self._window)

    def _clean_up(self) -> None:
        for number in self._hotkeys:
            UnregisterHotKey(self._window, number)
        self._hotkeys.clear()
        if self._tray:
            Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(self._tray))
            DestroyIcon(self._tray.hIcon)
            self._tray = None
        self._window = None  # this ends the message loop

    # On the callback thread

    def _run_callbacks(self) -> None:
        while callback := self._callbacks.get():
            try:
                callback()
            except Exception:
                log.exception("a hotkey or menu command failed")


def _make_icon() -> int | None:
    """A white pointer on a blue square, drawn in memory."""
    from PIL import Image, ImageDraw

    size = GetSystemMetrics(_SM_CXSMICON) or 16
    big = Image.new("RGBA", (160, 160))
    draw = ImageDraw.Draw(big)
    draw.rounded_rectangle((0, 0, 159, 159), 36, fill="#2563eb")
    draw.polygon([(48, 26), (48, 122), (71, 100), (87, 136), (105, 128), (89, 93), (120, 90)], fill="white")
    png = io.BytesIO()
    big.resize((size, size), Image.Resampling.LANCZOS).save(png, "PNG")
    data = png.getvalue()
    return CreateIconFromResourceEx(data, len(data), True, 0x00030000, size, size, 0)
