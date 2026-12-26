"""Windows behind the `Desktop` interface: puts the parts of this package together."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager
from typing import Any

from ..errors import ActionFailed, Blocked, NotAnswering, TargetNotFound
from ..interfaces import PICTURE_SIDE, Browser
from ..model import WINDOWS, AppEntry, Element, Monitor, RecordedEvent, Target, WindowInfo
from . import apps, processes, screen, speech, windows
from . import input as user_input
from .message_thread import MessageThread
from .recorder import Recorder
from .settle import SettleWatcher
from .uia import FIELDS, ITEMS, Layer, Uia, has_page, label

CHROMIUM_CLASS = "Chrome_WidgetWin_"  # Electron programs too: Discord, Slack, VS Code, Spotify
FIREFOX_CLASS = "MozillaWindowClass"
# Seconds until a page can be read. The first request makes Firefox load the service: 3 to 4.5 s in the cloud.
PAGE_WAIT_S = {CHROMIUM_CLASS: 1.0, FIREFOX_CLASS: 8.0}
ANSWER_S = 2.0
MOVE_AWAY_S = 0.2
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
        self._speaker = speech.Speaker()
        self._recorder = Recorder(self._element_at, self._focused_text, self.foreground)
        self._asked: set[int] = set()  # browser windows that had time to describe their page
        self._no_page: set[int] = set()  # those where it did not help
        self._closed = False

    # Life

    def start(self) -> None:
        self._thread.start()
        self._apps = self._apps or self._pool.submit(apps.installed)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.ExitStack() as last_first:  # every part ends, also when another one fails
            last_first.callback(self._pool.shutdown, wait=False, cancel_futures=True)
            last_first.callback(self._thread.stop)
            last_first.callback(self._settle.end)
            last_first.callback(user_input.let_go)
            last_first.callback(self._recorder.stop)
            last_first.callback(self._speaker.close)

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
        """Browsers describe the page only after a program has asked for it. Chromium stops when nobody asks any more.

        The first answer then holds little more than the title bar. So ask again until the page is there.
        """
        window = self.foreground()
        if not window:
            return []
        wait = _page_wait(window)
        end = time.monotonic() + wait
        found = self._read(window, max(wait, ANSWER_S))
        if not wait:
            return found
        self._asked.add(window.handle)
        while not has_page(found) and window.handle not in self._no_page:
            if time.monotonic() > end:
                self._no_page.add(window.handle)
                break
            time.sleep(0.02)
            found = self._read(window)
        if has_page(found):
            self._no_page.discard(window.handle)
        return found

    def _read(self, window: WindowInfo, limit: float = ANSWER_S) -> list[Element]:
        end = time.monotonic() + limit
        while True:
            try:
                return self.uia.elements(window, self._layers(window), windows.is_dialog(window.handle))
            except NotAnswering:
                if time.monotonic() > end:
                    raise
                time.sleep(0.01)

    def find(self, target: Target) -> Element | None:
        window = self.foreground()
        if not window:
            return None
        if window.handle not in self._asked and _page_wait(window):  # a route can be the first to ask for this page
            self.elements()
        return self._in_dialog(
            self.uia.find(target, window, self._layers(window), windows.is_dialog(window.handle)), window
        )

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
        return self.uia.in_dialog(element, window, windows.is_dialog(window.handle)) if element and window else element

    def screenshot(self, max_side: int = PICTURE_SIDE) -> bytes:
        with windows.out_of_pictures():
            return screen.screenshot(self._front().rect, max_side)

    def screen_pictures(self, max_side: int = PICTURE_SIDE) -> list[bytes]:
        monitors = sorted(screen.monitors(), key=lambda m: not m.primary)
        with windows.out_of_pictures():
            return [screen.screenshot(m.rect, max_side) for m in monitors]

    def _element_at(self, x: int, y: int) -> Element | None:
        window = windows.owner_at(x, y)
        return self.uia.element_at(x, y, window) if window else None

    def _front(self) -> WindowInfo:
        window = self.foreground()
        if not window or not window.rect:
            raise ActionFailed("No window is in front.")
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
            except ActionFailed:  # something covers the row, or it is scrolled out of sight
                if method := self.uia.click(element):
                    return method
                raise
        return self.uia.click(element) or self._real_click(element)

    def click_point(self, point: tuple[float, float], button: str = "left", count: int = 1) -> str:
        area = self._front().rect
        return self.click_at(
            int(area.left + point[0] * area.width), int(area.top + point[1] * area.height), button, count
        )

    def click_at(self, x: int, y: int, button: str = "left", count: int = 1) -> str:
        self._check_point(x, y)
        user_input.click(x, y, button, count)
        return "send_input"

    def _real_click(self, element: Element, button: str = "left", count: int = 1) -> str:
        user_input.click(*self.place(element), button, count)
        return "send_input"

    def place(self, element: Element, hold: bool = False, level: float | None = None) -> tuple[int, int]:
        fresh = self._fresh(element)
        if fresh.role == "slider" and (hold or level is not None):
            point = self.uia.knob(fresh, level)
            self._check_point(*point)
            return point
        point = fresh.rect.center
        if self._problem(fresh, point):  # only another part of it can be clicked
            point = self.uia.clickable_point(fresh)
            if problem := self._problem(fresh, point):
                raise ActionFailed(problem)
        return point

    def page_point(self, x: float, y: float, width: float, height: float) -> tuple[int, int]:
        for area in windows.pages(self._front().handle):
            across, down = area.width / width, area.height / height
            if abs(across - down) < 0.02 * across:  # else it is the area of the developer tools
                return round(area.left + x * across), round(area.top + y * down)
        raise ActionFailed("Windows does not tell where the page is on the screen.")

    def move_pointer(self, x: int, y: int, go_on: Callable[[], bool]) -> bool:
        return user_input.glide(x, y, go_on)

    def drag(
        self,
        start: tuple[int, int],
        end: tuple[int, int],
        go_on: Callable[[], bool],
        catch_up: Callable[[], None] | None = None,
    ) -> bool:
        for point in (end, start):
            self._check_point(*point)
        keep_up = self._keep_up()

        def program_catches_up() -> None:
            keep_up()
            if catch_up:
                catch_up()

        return user_input.drag(start, end, go_on, program_catches_up)

    def stroke(
        self,
        points: Sequence[tuple[int, int]],
        go_on: Callable[[], bool],
        catch_up: Callable[[], None] | None = None,
    ) -> bool:
        for point in points:
            self._check_point(*point)
        keep_up = self._keep_up()
        return user_input.stroke(points, go_on, keep_up, catch_up or keep_up)

    def _keep_up(self) -> Callable[[], None]:
        """For the window in front: returns when it has handled the mouse until now."""
        window = self._front()

        def wait() -> None:
            if not windows.catches_up(window.handle):
                raise ActionFailed(f'The window "{window.title}" does not answer to the mouse.')

        return wait

    def _problem(self, element: Element, point: tuple[int, int]) -> str:
        """Why a real click at this point would miss the element, else ""."""
        if obstacle := self._obstacle(*point):
            return obstacle
        if element.role in ITEMS and not self.uia.is_at(element, *point):  # half of a row can be scrolled away
            return f"{label(element)} is not completely visible."
        return ""

    def _fresh(self, element: Element) -> Element:
        fresh = self.uia.refresh(element)
        if not fresh:
            raise TargetNotFound(f"{label(element)} is no longer on the screen.")
        return fresh

    def _check_point(self, x: int, y: int) -> None:
        if obstacle := self._obstacle(x, y):
            raise ActionFailed(obstacle)

    def _obstacle(self, x: int, y: int) -> str:
        """Real input goes to whatever is under the pointer. "" when that is the window in front, else what is wrong.

        Our own windows, such as the status panel, make room.
        """
        if not windows.on_a_monitor(x, y):
            return f"The point {x}, {y} is not on a monitor."
        front, moved, end = self._front().handle, set(), time.monotonic() + MOVE_AWAY_S
        while windows.is_ours(there := windows.root_at(x, y)) and time.monotonic() < end:
            if there not in moved:
                windows.move_away(there, x, y)
                moved.add(there)
            time.sleep(0.005)
        if there == front or there in windows.popups(front):
            return ""
        return f'Another window ("{windows.title(there)}") covers the target.'

    def type_text(self, text: str, element: Element | None = None, replace: bool = False) -> str:
        if element:
            fresh = self._fresh(element)
            _refuse_password(fresh)
            # Chromium shows a text that was set, but the page gets no input event and would send nothing.
            if replace and not _is_chromium(self._front()) and self.uia.set_value(fresh, text):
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

    def apps(self, reload: bool = False) -> list[AppEntry]:
        """The list loads in the background after start(). When it takes long, the Start menu shortcuts have to do."""
        if not self._apps or (reload and self._apps.done()):
            self._apps = self._pool.submit(apps.installed)
        try:
            return self._apps.result(APPS_WAIT_S)
        except TimeoutError:
            return apps.start_menu()

    def launch(self, app: AppEntry) -> None:
        windows.claim_input()  # so that the new window may come to the front
        apps.launch(app)

    # Guards

    def running_processes(self) -> set[str]:
        return windows.running_processes()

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

    # The voice of Windows

    def say(self, text: str) -> None:
        self._speaker.say(text)

    def hush(self) -> None:
        self._speaker.hush()

    def beep(self) -> None:
        speech.beep()

    def spoke_until(self) -> float:
        return self._speaker.until()

    def screen_reader(self) -> bool:
        return processes.screen_reader()

    # Hotkeys, tray, recording

    def add_hotkey(self, keys: str, callback: Callable[[], None]) -> None:
        self._thread.add_hotkey(keys, callback)

    def keep_key(self, keys: str) -> AbstractContextManager[None]:
        return self._thread.keep_key(keys)

    def is_held(self, keys: str, any_key: bool = False) -> bool:
        return user_input.is_held(keys, any_key)

    def show_tray(self, tooltip: str, menu: list[tuple[str | Callable[[], str], Callable[[], None]]]) -> None:
        self._thread.show_tray(tooltip, menu)

    def start_recording(self, on_event: Callable[[RecordedEvent], None], browser: Browser | None) -> None:
        self._recorder.start(on_event, browser)

    def stop_recording(self) -> None:
        self._recorder.stop()


def _is_chromium(window: WindowInfo) -> bool:
    return windows.class_name(window.handle).startswith(CHROMIUM_CLASS)


def _page_wait(window: WindowInfo) -> float:
    name = windows.class_name(window.handle)
    return next((seconds for start, seconds in PAGE_WAIT_S.items() if name.startswith(start)), 0)


def _refuse_password(element: Element) -> None:
    if element.password:
        raise Blocked("This is a password field. fastcursor never types into one.")
