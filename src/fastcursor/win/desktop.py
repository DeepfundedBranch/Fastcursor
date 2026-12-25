"""Windows behind the `Desktop` interface: puts the parts of this package together."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from ..errors import ActionFailed, Blocked, TargetNotFound
from ..interfaces import Browser
from ..model import WINDOWS, AppEntry, Element, Monitor, RecordedEvent, Target, WindowInfo
from . import apps, processes, screen, windows
from . import input as user_input
from .message_thread import MessageThread
from .recorder import Recorder
from .settle import SettleWatcher
from .uia import FIELDS, ITEMS, Layer, Uia, has_page, label

DIALOG_CLASS = "#32770"
CHROMIUM_CLASS = "Chrome_WidgetWin_"  # Electron programs too: Discord, Slack, VS Code, Spotify
CHROMIUM_WAIT_S = 1.0
APPS_WAIT_S = 8


class WindowsDesktop:
    """Create it before tkinter: the DPI mode of a process is fixed as soon as it has a window."""

    name = WINDOWS

    def __init__(self) -> None:
        user_input.set_dpi_awareness()
        self._pool = ThreadPoolExecutor(8, "fastcursor-win")
        self._uia: Future[Uia] = self._pool.submit(Uia, self._pool, self._on_top)
        self._apps: Future[list[AppEntry]] | None = None
        self._thread = MessageThread()
        self._settle = SettleWatcher(self._thread)
        self._recorder = Recorder(self._element_at, self._focused_text, self.foreground)
        self._seen: set[int] = set()  # windows that were read before
        self._closed = False

    # Life

    def start(self) -> None:
        self._thread.start()
        self._apps = self._apps or self._pool.submit(apps.installed)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._recorder.stop()
        finally:
            try:
                self._settle.end()
            finally:
                self._thread.stop()
                self._pool.shutdown(wait=False, cancel_futures=True)

    def begin_command(self) -> None:
        # The form that saves a route can still be open and in front. Keys and text must not go into it.
        if windows.foreground_handle() and not self.foreground():
            others = (window for window in self.windows() if not windows.IsIconic(window.handle))
            if window := next(others, None):
                self.activate(window)
        user_input.reset_pointer()
        self._settle.begin()

    def end_command(self) -> None:
        self._settle.end()

    def mark(self) -> None:
        self._settle.mark()

    def settle(self, quiet_ms: int = 50, limit_ms: int = 2000, stop: Callable[[], bool] | None = None) -> bool:
        return self._settle.wait(quiet_ms, limit_ms, stop)

    # Reading

    @property
    def uia(self) -> Uia:
        return self._uia.result()

    def elements(self) -> list[Element]:
        window = self._readable_window()
        return self.uia.elements(window, self._layers(window), _is_dialog(window)) if window else []

    def find(self, target: Target) -> Element | None:
        window = self._readable_window()
        if not window:
            return None
        return self._in_dialog(self.uia.find(target, window, self._layers(window), _is_dialog(window)), window)

    def refresh(self, element: Element) -> Element | None:
        return self._in_dialog(self.uia.refresh(element), self.foreground())

    def focused(self) -> Element | None:
        window = self.foreground()
        return self._in_dialog(self.uia.focused(window), window) if window else None

    def _focused_text(self) -> Element | None:
        """With the whole text of the field, for the recorder."""
        window = self.foreground()
        return self.uia.focused(window, text=True) if window else None

    def _in_dialog(self, element: Element | None, window: WindowInfo | None) -> Element | None:
        return self.uia.in_dialog(element, window, _is_dialog(window)) if element and window else element

    def screenshot(self, max_side: int = 1280) -> bytes:
        return screen.screenshot(self._front().rect, max_side)

    def _element_at(self, x: int, y: int) -> Element | None:
        window = windows.owner_at(x, y)
        return self.uia.element_at(x, y, window) if window else None

    def _front(self) -> WindowInfo:
        window = self.foreground()
        if not window or not window.rect:
            raise ActionFailed("No window is in front.")
        return window

    def _readable_window(self) -> WindowInfo | None:
        """The window in front, once it has something to read.

        Chromium describes the page only after a program has asked for it, so the first answer holds
        little more than the title bar. Ask again until the page is there, once per window.
        """
        window = self.foreground()
        if window and window.handle not in self._seen:
            self._seen.add(window.handle)
            if windows.class_name(window.handle).startswith(CHROMIUM_CLASS):
                end = time.monotonic() + CHROMIUM_WAIT_S
                while not has_page(self.uia.elements(window, self._layers(window))) and time.monotonic() < end:
                    time.sleep(0.02)
        return window

    @staticmethod
    def _layers(window: WindowInfo) -> list[Layer]:
        """Open menus first, then the window itself."""
        menus = [(popup, windows.rect(popup)) for popup in windows.popups(window.handle)]
        return [*menus, (window.handle, window.rect)]

    @staticmethod
    def _on_top() -> Any:
        front = windows.foreground_handle()
        return front, windows.popups(front)

    # Acting

    def click(self, element: Element, button: str = "left", count: int = 1) -> str:
        if button != "left" or count != 1:
            return self._real_click(element, button, count)
        if element.role in FIELDS:
            return "focus" if self.uia.focus(element) else self._real_click(element)
        if element.role in ITEMS:
            # Select() does not tell every program about the change, and Invoke() opens files in Explorer.
            # Only a real click does what a click does here.
            try:
                return self._real_click(element)
            except ActionFailed:  # something covers the row
                if method := self.uia.click(element):
                    return method
                raise
        return self.uia.click(element) or self._real_click(element)

    def click_point(self, point: tuple[float, float], button: str = "left", count: int = 1) -> str:
        area = self._front().rect
        return self._click_at(
            int(area.left + point[0] * area.width), int(area.top + point[1] * area.height), button, count
        )

    def _real_click(self, element: Element, button: str = "left", count: int = 1) -> str:
        fresh = self._fresh(element)
        point = fresh.rect.center
        if self._obstacle(*point):  # only another part of it can be clicked
            point = self.uia.clickable_point(fresh)
        return self._click_at(*point, button, count)

    def _fresh(self, element: Element) -> Element:
        fresh = self.uia.refresh(element)
        if not fresh:
            raise TargetNotFound(f"{label(element)} is no longer on the screen.")
        return fresh

    def _click_at(self, x: int, y: int, button: str, count: int) -> str:
        self._check_point(x, y)
        user_input.click(x, y, button, count)
        return "send_input"

    def _check_point(self, x: int, y: int) -> None:
        if obstacle := self._obstacle(x, y):
            raise ActionFailed(obstacle)

    def _obstacle(self, x: int, y: int) -> str:
        """Real input goes to whatever is under the pointer. "" when that is the window in front, else what is wrong."""
        if not windows.on_a_monitor(x, y):
            return f"The point {x}, {y} is not on a monitor."
        front, there = self._front().handle, windows.root_at(x, y)
        if there == front or there in windows.popups(front):
            return ""
        return f'Another window ("{windows.title(there)}") covers the target.'

    def type_text(self, text: str, element: Element | None = None, replace: bool = False) -> str:
        if element:
            fresh = self._fresh(element)
            _refuse_password(fresh)
            if replace and self.uia.set_value(fresh, text):
                return "set_value"
            if not self.uia.focus(fresh):
                self._real_click(fresh)
                if not self.uia.focus(fresh):
                    raise ActionFailed(f"{label(fresh)} does not take the keyboard focus.")
        focused = self.uia.focused(self._front())  # read right before typing: this is where the text will go
        if not focused:
            raise ActionFailed("Nothing has the keyboard focus.")
        _refuse_password(focused)
        if replace:
            user_input.press("ctrl+home")  # unlike ctrl+a, these two work in every text field
            user_input.press("ctrl+shift+end")
            if not text:
                user_input.press("delete")
        user_input.type_unicode(text)
        return "send_input"

    def press(self, keys: str) -> str:
        user_input.press(keys)
        return "send_input"

    def scroll(self, direction: str, amount: int, element: Element | None = None) -> str:
        window = self._front()
        if self.uia.scroll(direction, amount, element, window.handle):
            return "scroll_pattern"
        x, y = (element.rect if element and element.rect else window.rect).center
        self._check_point(x, y)
        user_input.wheel(direction, amount, x, y)
        return "send_input"

    # Windows and apps

    def foreground(self) -> WindowInfo | None:
        """None also when one of our own windows is in front."""
        return windows.foreground()

    def windows(self) -> list[WindowInfo]:
        return windows.app_windows()

    def activate(self, window: WindowInfo) -> bool:
        return windows.activate(window.handle)

    def window_command(self, window: WindowInfo, command: str) -> bool:
        return windows.command(window.handle, command)

    def apps(self) -> list[AppEntry]:
        """The list loads in the background after start(). When it takes long, the Start menu shortcuts have to do."""
        self._apps = self._apps or self._pool.submit(apps.installed)
        try:
            return self._apps.result(APPS_WAIT_S)
        except TimeoutError:
            return apps.start_menu()

    def launch(self, app: AppEntry) -> None:
        windows.claim_input()  # so that the new window may come to the front
        apps.launch(app)

    # Guards

    def running_processes(self) -> set[str]:
        return processes.running_processes()

    def fullscreen_game(self) -> bool:
        return processes.fullscreen_game()

    def blocked_reason(self, window: WindowInfo) -> str | None:
        if windows.secure_desktop():
            return "Windows shows the lock screen or asks for administrator rights."
        return processes.blocked_reason(window.pid)

    def is_elevated(self) -> bool:
        return processes.is_elevated()

    def reset_pointer(self) -> None:
        user_input.reset_pointer()

    def user_moved_pointer(self, threshold: int = 12) -> bool:
        return user_input.user_moved_pointer(threshold)

    def monitors(self) -> list[Monitor]:
        return screen.monitors()

    # Hotkeys, tray, recording

    def add_hotkey(self, keys: str, callback: Callable[[], None]) -> None:
        self._thread.add_hotkey(keys, callback)

    def show_tray(self, tooltip: str, menu: list[tuple[str, Callable[[], None]]]) -> None:
        self._thread.show_tray(tooltip, menu)

    def start_recording(self, on_event: Callable[[RecordedEvent], None], browser: Browser | None) -> None:
        self._recorder.start(on_event, browser)

    def stop_recording(self) -> None:
        self._recorder.stop()


def _is_dialog(window: WindowInfo) -> bool:
    """The text of a message box says what its buttons mean, so it is read as well."""
    return windows.class_name(window.handle) == DIALOG_CLASS


def _refuse_password(element: Element) -> None:
    if element.password:
        raise Blocked("This is a password field. fastcursor never types into one.")
