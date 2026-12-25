"""Records what the user does, to make a route from it. The only place with low-level input hooks.

The hook thread only sorts events. A helper thread looks up elements, in the order of the events.
Windows waits for a hook before it delivers the input, so the hook thread gives the helper up to
80 ms: then the lookup sees the screen as it was before the click or key.
Typed characters are never stored. A field is read before and after typing instead, and nothing at
all is reported for a password field.
"""

from __future__ import annotations

import ctypes
import logging
import os
import queue
import re
import threading
import time
from collections.abc import Callable, Collection
from concurrent.futures import Future
from dataclasses import dataclass
from functools import partial
from operator import attrgetter
from urllib.parse import quote_plus

from .. import keys as key_names
from ..errors import FastcursorError
from ..interfaces import Browser
from ..model import CHROME, Element, RecordedEvent, Rect, WindowInfo
from . import windows
from .input import VK, VK_RMENU, VK_RWIN, held_modifiers
from .winapi import (
    HOOKPROC,
    KBDLLHOOKSTRUCT,
    MSG,
    MSLLHOOKSTRUCT,
    WINEVENTPROC,
    CallNextHookEx,
    DispatchMessageW,
    FindWindowExW,
    GetCurrentThreadId,
    GetDoubleClickTime,
    GetForegroundWindow,
    GetKeyboardLayout,
    GetMessageW,
    GetModuleHandleW,
    GetSystemMetrics,
    GetWindowThreadProcessId,
    IsWindowVisible,
    MapVirtualKeyExW,
    PostThreadMessageW,
    SetWindowsHookExW,
    SetWinEventHook,
    UnhookWindowsHookEx,
    UnhookWinEvent,
    last_error,
    process_of,
)

log = logging.getLogger(__name__)

_BUDGET_S = 0.08  # Windows removes a hook that often needs more than 300 ms
_STOP_LIMIT_S = 2.0
_KEY_TRAVEL_S = 0.03  # until the program has put the last character into the field

_WH_KEYBOARD_LL, _WH_MOUSE_LL = 13, 14
_WM_QUIT, _WM_MOUSEMOVE = 0x0012, 0x0200
_BUTTONS = {0x0201: "left", 0x0204: "right", 0x0207: "middle"}  # WM_xBUTTONDOWN
_WHEELS = {0x020A: ("down", "up"), 0x020E: ("left", "right")}  # negative, positive delta
_MOUSE_INJECTED, _KEY_INJECTED, _KEY_UP = 0x01, 0x10, 0x80
_EVENT_FOREGROUND, _EVENT_FOCUS = 0x0003, 0x8005
_MAPVK_VK_TO_CHAR = 2
_SM_CXDOUBLECLK, _SM_CYDOUBLECLK = 36, 37

TYPING = "typing"
_NAMES = {code: name for name, code in VK.items() if name not in key_names.MODIFIERS}
_WIN_KEYS = (VK["win"], VK_RWIN)
_LOCKS = (0x14, 0x90, 0x91)  # Caps Lock, Num Lock, Scroll Lock
_CHARACTERS = (0xE5, 0xE7)  # input methods and programs that send text without a real key
_IN_FIELD = ("left", "right", "home", "end", "delete", "insert")  # part of typing once it has started


def classify(vk: int, mods: Collection[str], altgr: bool, char: str, typing: bool) -> str | None:
    """TYPING, or the shortcut to record such as "ctrl+s", or None for a key that means nothing alone."""
    name = _NAMES.get(vk)
    if vk in _LOCKS or not (name or char or vk in _CHARACTERS):
        return None
    if altgr or not set(mods) - {"shift"}:
        if name is None or name in ("space", "backspace") or (typing and name in _IN_FIELD):
            return TYPING
        mods = {"shift"} & set(mods)
    return key_names.normal("+".join((*mods, name or char))) if name or char else None


def same_field(a: Element, b: Element | None) -> bool:
    """The name can change while typing, and the field can grow."""
    parts = attrgetter("surface", "role", "automation_id", "password")
    if b is None or parts(a) != parts(b):
        return False
    if not a.rect or not b.rect:
        return True
    return (
        a.rect.left < b.rect.right and b.rect.left < a.rect.right
        and a.rect.top < b.rect.bottom and b.rect.top < a.rect.bottom
    )  # fmt: skip


def typed_address(text: str) -> str:
    """What Chrome opens for this text in the address bar, "" for its own pages."""
    if re.match(r"https?://", text):
        return text
    if re.match(r"[a-z-]+:(//|\w+$)", text):  # chrome://settings, about:blank
        return ""
    if re.fullmatch(r"(localhost|[\w-]+(\.[\w-]+)+)(:\d+)?([/?#]\S*)?", text):
        return f"https://{text}"
    return "https://www.google.com/search?q=" + quote_plus(text)


def fraction(area: Rect | None, x: int, y: int) -> tuple[float, float] | None:
    if not area or not area.contains(x, y):
        return None
    return (x - area.left) / area.width, (y - area.top) / area.height


@dataclass(slots=True)
class _Typing:
    """A run of character keys in one field."""

    field: Element | None
    window: WindowInfo | None
    readable: bool  # False when the first character can be part of field.value already


class Recorder:
    def __init__(
        self,
        element_at: Callable[[int, int], Element | None],
        focused: Callable[[], Element | None],
        foreground: Callable[[], WindowInfo | None],
        accept_injected: bool = False,  # for tests, which can only send injected input
    ):
        self._element_at, self._focused, self._foreground = element_at, focused, foreground
        self._accept_injected = accept_injected
        # Windows keeps only bare pointers to these.
        self._mouse_proc = HOOKPROC(self._on_mouse)
        self._keyboard_proc = HOOKPROC(self._on_keyboard)
        self._change_proc = WINEVENTPROC(self._on_change)
        self._hook_thread: threading.Thread | None = None
        self._helper: threading.Thread | None = None
        self._hook_thread_id = 0
        self._active = False

    @property
    def active(self) -> bool:
        """True while the hooks are installed."""
        return self._active

    def start(self, on_event: Callable[[RecordedEvent], None], browser: Browser | None) -> None:
        self.stop()
        self._on_event, self._browser = on_event, browser
        self._jobs: queue.SimpleQueue[tuple[Callable[[], None], threading.Event] | None] = queue.SimpleQueue()
        self._typing: _Typing | None = None
        self._held: list[RecordedEvent] = []  # a click or scroll that can still grow, and window events after it
        self._held_until = 0.0
        self._last_down = (0, 0, 0)  # x, y, time of the last click
        self._notches = 0.0
        self._front = 0  # handle of the last window that was reported or was in front at the start
        self._last_character = 0.0  # time.perf_counter()
        self._win_alone = False
        self._ask(self._remember_front)
        ready: Future[None] = Future()
        self._helper = threading.Thread(target=self._work, name="recorder lookups", daemon=True)
        self._hook_thread = threading.Thread(target=self._listen, args=(ready,), name="recorder hooks", daemon=True)
        self._helper.start()
        self._hook_thread.start()
        try:
            ready.result()
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        """Remove the hooks first, then finish what is in the queue. Safe to call twice and from on_event."""
        hook_thread, self._hook_thread = self._hook_thread, None
        if not hook_thread:
            return
        PostThreadMessageW(self._hook_thread_id, _WM_QUIT, 0, 0)
        hook_thread.join()
        self._ask(self._finish)
        self._jobs.put(None)
        if self._helper is not threading.current_thread():
            self._helper.join(_STOP_LIMIT_S)

    # Hook thread: sort the events and pass them on. Never swallow one.

    def _listen(self, ready: Future) -> None:
        hooks: list[int] = []
        changes: list[int] = []
        message = MSG()
        try:
            self._hook_thread_id = GetCurrentThreadId()
            module = GetModuleHandleW(None)
            for kind, proc in ((_WH_MOUSE_LL, self._mouse_proc), (_WH_KEYBOARD_LL, self._keyboard_proc)):
                hook = SetWindowsHookExW(kind, proc, module, 0)
                if not hook:
                    raise FastcursorError(f"Windows refused the recording (error {last_error()}).")
                hooks.append(hook)
            for event in (_EVENT_FOREGROUND, _EVENT_FOCUS):
                changes.append(SetWinEventHook(event, event, None, self._change_proc, 0, 0, 0))
            self._active = True
            ready.set_result(None)
            while GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                DispatchMessageW(ctypes.byref(message))
        except BaseException as e:
            if ready.done():
                log.exception("the recording ended")
            else:
                ready.set_exception(e)
        finally:
            for hook in hooks:
                UnhookWindowsHookEx(hook)
            for change in changes:
                UnhookWinEvent(change)
            self._active = False

    def _on_mouse(self, code: int, message: int, address: int) -> int:
        if code == 0 and message != _WM_MOUSEMOVE:
            try:
                self._mouse(message, MSLLHOOKSTRUCT.from_address(address))
            except Exception:
                log.exception("mouse hook")
        return CallNextHookEx(None, code, message, address)

    def _on_keyboard(self, code: int, message: int, address: int) -> int:
        if code == 0:
            try:
                self._keyboard(KBDLLHOOKSTRUCT.from_address(address))
            except Exception:
                log.exception("keyboard hook")
        return CallNextHookEx(None, code, message, address)

    def _mouse(self, message: int, info: MSLLHOOKSTRUCT) -> None:
        if info.flags & _MOUSE_INJECTED and not self._accept_injected:
            return
        x, y = info.pt.x, info.pt.y
        if button := _BUTTONS.get(message):
            self._win_alone = False
            self._ask(partial(self._click, button, x, y, info.time), wait=True)
        elif message in _WHEELS:
            delta = ctypes.c_int16(info.mouseData >> 16).value
            self._ask(partial(self._scroll, _WHEELS[message][delta > 0], abs(delta) / 120, x, y))

    def _keyboard(self, info: KBDLLHOOKSTRUCT) -> None:
        if info.flags & _KEY_INJECTED and not self._accept_injected:
            return
        vk, up = info.vkCode, info.flags & _KEY_UP
        if vk in _WIN_KEYS:  # alone it opens Start, but only when it goes up
            if up and self._win_alone:
                self._ask(partial(self._key, "win"), wait=True)
            self._win_alone = not up
            return
        if up:
            return
        self._win_alone = False
        front = GetForegroundWindow()
        if process_of(front) == os.getpid():
            return
        held = held_modifiers()
        mods = set(held.values())
        layout = GetKeyboardLayout(GetWindowThreadProcessId(front, None))
        char = chr(MapVirtualKeyExW(vk, _MAPVK_VK_TO_CHAR, layout) & 0xFFFF).lower()
        altgr = VK_RMENU in held and "ctrl" in mods
        keys = classify(vk, mods, altgr, char if char.isprintable() else "", self._typing is not None)
        if keys == TYPING:
            if self._typing is None:
                self._ask(partial(self._begin_typing, time.perf_counter()), wait=True)
            self._last_character = time.perf_counter()
        elif keys:
            self._ask(partial(self._key, keys), wait=True)

    def _on_change(self, _hook, event: int, _window, _obj: int, _child: int, _thread: int, _ms: int) -> None:
        if event == _EVENT_FOREGROUND:
            self._ask(self._front_changed)
        elif self._typing:
            self._ask(self._focus_changed)

    def _ask(self, job: Callable[[], None], wait: bool = False) -> None:
        done = threading.Event()
        self._jobs.put((job, done))
        if wait:
            done.wait(_BUDGET_S)

    # Helper thread: one job after the other, in the order of the input

    def _work(self) -> None:
        while True:
            wait = max(0.0, self._held_until - time.perf_counter()) if self._held else None
            try:
                item = self._jobs.get(timeout=wait)
            except queue.Empty:
                self._flush()
                continue
            if item is None:
                return
            job, done = item
            try:
                job()
            except Exception:
                log.exception("recorder")
            finally:
                done.set()

    def _click(self, button: str, x: int, y: int, ms: int) -> None:
        last_x, last_y, last_ms = self._last_down
        self._last_down = (x, y, ms)
        if (
            self._held and self._held[0].kind == "click" and self._held[0].button == button
            and abs(x - last_x) <= GetSystemMetrics(_SM_CXDOUBLECLK) // 2
            and abs(y - last_y) <= GetSystemMetrics(_SM_CYDOUBLECLK) // 2
            and (ms - last_ms) & 0xFFFFFFFF <= GetDoubleClickTime()
        ):  # fmt: skip
            self._held[0].amount += 1
            self._keep_open()
            return
        if self._typing:
            self._end_typing(self._focus())
        window = windows.owner_at(x, y)
        if not window:  # one of our own
            return
        element = self._element_under(window, x, y)
        area = _page(window.handle) if element and element.surface == CHROME else window.rect
        self._hold(RecordedEvent("click", element, window, button=button, point=fraction(area, x, y)))

    def _scroll(self, direction: str, notches: float, x: int, y: int) -> None:
        if self._held and self._held[0].kind == "scroll" and self._held[0].direction == direction:
            self._notches += notches  # a touchpad sends many small parts of a notch
            self._held[0].amount = max(1, round(self._notches))
            self._keep_open()
            return
        if self._typing:
            self._end_typing(self._focus())
        window = windows.owner_at(x, y)
        if not window:
            return
        self._notches = notches
        element, amount = self._element_under(window, x, y), max(1, round(notches))
        self._hold(RecordedEvent("scroll", element, window, direction=direction, amount=amount))

    def _key(self, keys: str) -> None:
        focus = self._focus()
        if any(e and e.password for e in (focus, self._typing and self._typing.field)):
            self._typing = None
            return
        if keys == "enter" and (url := self._address(focus)):
            self._typing = None
            self._emit(RecordedEvent("navigate", window=self._foreground(), url=url))
            return
        self._end_typing(focus)
        self._emit(RecordedEvent("key", focus, self._foreground(), keys=keys))  # focus tells whose window it is

    def _begin_typing(self, asked: float) -> None:
        if self._typing:
            return
        self._flush()
        field = self._focus()
        in_time = time.perf_counter() - asked < _BUDGET_S
        self._typing = _Typing(field, self._foreground(), in_time)

    def _end_typing(self, focus: Element | None) -> None:
        """Emit the text before and after. Both are "" when the text could not be read reliably."""
        typing, self._typing = self._typing, None
        if not typing or (typing.field and typing.field.password):
            return
        field, before, after = typing.field, "", ""
        if field and typing.readable:
            if not same_field(field, focus) and field.rect and field.surface != CHROME:
                focus = _attempt(self._element_at, *field.rect.center)  # the focus moved on by itself
            if same_field(field, focus):
                before, after = field.value, focus.value
        self._emit(RecordedEvent("text", field, typing.window, before=before, after=after))

    def _focus_changed(self) -> None:
        if self._typing and self._typing.field:
            focus = self._focus()
            if not same_field(self._typing.field, focus):
                self._end_typing(focus)

    def _front_changed(self) -> None:
        self._focus_changed()
        window = self._foreground()  # None for our own windows
        if not window or not window.title or window.handle == self._front:
            return
        self._front = window.handle
        event = RecordedEvent("window", window=window)
        if self._held:
            self._held.append(event)  # the first click of a double click can bring the window to the front
        else:
            self._emit(event)
        self._wake_up()

    def _remember_front(self) -> None:
        window = self._foreground()
        self._front = window.handle if window else 0
        self._wake_up()

    def _wake_up(self) -> None:
        """Chromium builds its accessibility tree after the first question. Ask now, not at the first key."""
        _attempt(self._focused)

    def _finish(self) -> None:
        if self._typing:
            self._end_typing(self._focus())
        self._flush()

    # Events go out in order: what is held goes first.

    def _hold(self, event: RecordedEvent) -> None:
        self._flush()
        self._held = [event]
        self._keep_open()

    def _keep_open(self) -> None:
        self._held_until = time.perf_counter() + GetDoubleClickTime() / 1000

    def _flush(self) -> None:
        held, self._held = self._held, []
        for event in held:
            self._deliver(event)

    def _emit(self, event: RecordedEvent) -> None:
        self._flush()
        self._deliver(event)

    def _deliver(self, event: RecordedEvent) -> None:
        try:
            self._on_event(event)
        except Exception:
            log.exception("on_event")

    # Lookups

    def _is_browser(self, pid: int) -> bool:
        return self._browser is not None and pid == self._browser.pid() != 0

    def _element_under(self, window: WindowInfo, x: int, y: int) -> Element | None:
        """In our Chrome the page itself knows best. Tabs and the toolbar are not part of the page."""
        element = _attempt(self._browser.element_at, x, y) if self._is_browser(window.pid) else None
        return element or _attempt(self._element_at, x, y)

    def _focus(self) -> Element | None:
        if self._typing:
            time.sleep(max(0.0, self._last_character + _KEY_TRAVEL_S - time.perf_counter()))
        element, front = _attempt(self._focused), GetForegroundWindow()
        if self._is_browser(process_of(front)) and not _above_page(front, element):
            # The page still names its own element while the address bar has the focus, so it is asked second.
            element = _attempt(self._browser.focused) or element
        return element

    def _address(self, focus: Element | None) -> str:
        """The address that Enter opens when the focus is in the address bar of our Chrome, else ""."""
        front = GetForegroundWindow()
        if focus and focus.value and self._is_browser(process_of(front)) and _above_page(front, focus):
            return typed_address(focus.value.strip())
        return ""


def _attempt[T](read: Callable[..., T], *args) -> T | None:
    """An element that cannot be read is a gap in the recording, not a reason to end it."""
    try:
        return read(*args)
    except Exception as e:
        log.debug("lookup failed: %s", e)
        return None


def _page(root: int) -> Rect | None:
    """The part of a Chrome window that shows the page."""
    child = None
    while child := FindWindowExW(root, child, "Chrome_RenderWidgetHostHWND", None):
        if IsWindowVisible(child):
            return windows.rect(child)
    return None


def _above_page(root: int, element: Element | None) -> bool:
    """True for the address bar. "Find in page" lies on top of the page."""
    page = _page(root)
    return bool(page and element and element.surface != CHROME and element.rect and element.rect.bottom <= page.top)
