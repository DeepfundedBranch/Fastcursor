"""The borders between the core and everything that touches the outside world.

`Desktop` is the one interface that hides Windows. Linux support would be a second
implementation of it. Nothing outside `fastcursor.win` may call the Windows API.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from .model import AppEntry, Element, Mark, Monitor, RecordedEvent, Rect, Status, Target, WindowInfo

PICTURE_SIDE = 1568  # pixels


class Surface(Protocol):
    """Something with elements to act on: the Windows desktop, or the page in Chrome.

    Actions return a short name of the method they used, for the log. They raise ActionFailed
    when they cannot act, Blocked when a safety rule forbids it. They never wait a fixed time.
    All calls come from one worker thread.
    """

    name: str  # model.WINDOWS or model.CHROME

    def elements(self) -> list[Element]:
        """Visible, useful elements of the active window or page, in reading order."""

    def find(self, target: Target) -> Element | None:
        """One attempt to find the target now. The executor does the waiting."""

    def refresh(self, element: Element) -> Element | None:
        """Read this element again. None when it no longer exists or is not visible."""

    def focused(self) -> Element | None: ...

    def click(self, element: Element, button: str = "left", count: int = 1) -> str: ...

    def click_point(self, point: tuple[float, float], button: str = "left", count: int = 1) -> str:
        """Click at a fraction of the active window or viewport. Last resort."""

    def type_text(self, text: str, element: Element | None = None, replace: bool = False) -> str:
        """Type into the element, or into the focused one. Must refuse password fields (Blocked)."""

    def press(self, keys: str) -> str | None:
        """Press a shortcut such as "ctrl+shift+t". None when this surface cannot do it itself."""

    def scroll(self, direction: str, amount: int, element: Element | None = None) -> str: ...

    def mark(self) -> None:
        """Called right before an action, so that settle() counts changes from this moment."""

    def settle(self, quiet_ms: int = 50, limit_ms: int = 2000, stop: Callable[[], bool] | None = None) -> bool:
        """Wait until nothing changed for quiet_ms. False when limit_ms passed first."""

    def screenshot(self, max_side: int = PICTURE_SIDE) -> bytes:
        """JPEG of the active window or viewport."""


class Browser(Surface, Protocol):
    """The dedicated Chrome, over the Chrome DevTools Protocol."""

    def start(self) -> None:
        """Connect to the dedicated Chrome. Launch it when it does not run. Safe to call again."""

    def connect_running(self) -> bool:
        """Connect when the dedicated Chrome is open already. Never launches it."""

    def running(self) -> bool:
        """True when connected now. Fast: no network call that can block."""

    def pid(self) -> int:
        """Process ID of the dedicated Chrome, 0 when unknown."""

    def navigate(self, url: str, stop: Callable[[], bool] | None = None) -> str:
        """Open an http(s) address in the active tab. Returns after the document is ready to read."""

    def url(self) -> str: ...

    def title(self) -> str: ...

    def loading(self) -> bool:
        """True while the page waits for data that it asked for since mark(). Fast: no round trip.

        Chrome starts to report requests with the first call, so call it before the action too.
        """

    def place(
        self, element: Element, hold: bool = False, level: float | None = None
    ) -> tuple[float, float, float, float] | None:
        """Where real input hits the element: x, y, and the size of the viewport, all in CSS pixels.

        `hold` and `level` as in Desktop.place(). None for a message box of the page, which only click() can answer.
        """

    def size(self) -> tuple[float, float]:
        """Width and height of the viewport in CSS pixels."""

    def catch_up(self, stop: Callable[[], bool] | None = None) -> None:
        """Wait until the page has handled the real input until now. Raises ActionFailed after 2 seconds."""

    def element_at(self, x: int, y: int) -> Element | None:
        """The page element at a physical screen pixel. For recording."""

    def close(self) -> None:
        """Disconnect. Leaves Chrome open."""


class Desktop(Surface, Protocol):
    """Windows, hidden behind one interface."""

    def start(self) -> None:
        """Start the message thread and load the app list. Installs no hook."""

    def close(self) -> None:
        """Remove every hook, hotkey and tray icon. Safe to call twice."""

    def begin_command(self) -> None:
        """A command starts: take the pointer baseline and start listening for interface changes."""

    def end_command(self) -> None:
        """The command ended: stop listening, so that an idle app watches nothing."""

    # The real mouse
    def place(self, element: Element, hold: bool = False, level: float | None = None) -> tuple[int, int]:
        """The screen pixel where real input hits the element. Raises ActionFailed when something covers it.

        For a slider: `hold` gives the middle of its knob, and `level` (0 to 1) where the knob is at that level.
        """

    def page_point(self, x: float, y: float, width: float, height: float) -> tuple[int, int]:
        """The screen pixel of a point of the page in front. All four numbers are CSS pixels."""

    def move_pointer(self, x: int, y: int, go_on: Callable[[], bool]) -> bool:
        """Move the pointer visibly. False when go_on() said no on the way."""

    def click_at(self, x: int, y: int, button: str = "left", count: int = 1) -> str:
        """A real click at a pixel of the window in front."""

    def drag(
        self,
        start: tuple[int, int],
        end: tuple[int, int],
        go_on: Callable[[], bool],
        catch_up: Callable[[], None] | None = None,
    ) -> bool:
        """Hold the left button from one pixel to the other, both in the window in front.

        When go_on() says no, the pointer returns to the start before the button goes up. Then the answer is False.
        The button also waits until the program has handled the movement. For a page, `catch_up` is Browser.catch_up().
        """

    def stroke(
        self,
        points: Sequence[tuple[int, int]],
        go_on: Callable[[], bool],
        catch_up: Callable[[], None] | None = None,
    ) -> bool:
        """Hold the left button along these pixels of the window in front, as a pen does.

        When go_on() says no, the button goes up on the way. Then the answer is False. `catch_up` as in drag().
        """

    # Windows and apps
    def foreground(self) -> WindowInfo | None:
        """The window in front. None for our own windows and for the secure desktop."""

    def windows(self) -> list[WindowInfo]:
        """Windows that Alt+Tab would show, most recent first. Not our own windows."""

    def activate(self, window: WindowInfo) -> bool: ...

    def window_command(self, window: WindowInfo, command: str) -> bool:
        """minimize, maximize, restore or close (a polite WM_CLOSE)."""

    def apps(self, reload: bool = False) -> list[AppEntry]:
        """The programs that launch() can start. `reload` reads the list again, for example after an installation."""

    def launch(self, app: AppEntry) -> None: ...

    # Guards
    def running_processes(self) -> set[str]:
        """Process names in lower case. Must not open a handle to any process."""

    def fullscreen_game(self) -> bool:
        """True when a full-screen Direct3D program is in front."""

    def blocked_reason(self, window: WindowInfo) -> str | None:
        """Why this app must not act on the window (higher rights, secure desktop), else None."""

    def is_elevated(self) -> bool: ...

    def reset_pointer(self) -> None:
        """Take the current pointer position as the baseline."""

    def user_moved_pointer(self, threshold: int = 12) -> bool:
        """True when the pointer is not where the baseline or our own last input left it. No hook."""

    def monitors(self) -> list[Monitor]: ...

    def screen_pictures(self, max_side: int = PICTURE_SIDE) -> list[bytes]:
        """One JPEG per monitor, the main one first."""

    # The voice of Windows
    def say(self, text: str) -> None:
        """Read the text aloud, after what is being read. Returns at once."""

    def hush(self) -> None:
        """Stop reading aloud, and forget what was waiting."""

    def beep(self) -> None:
        """A short tone: the microphone is on. Returns at once."""

    def spoke_until(self) -> float:
        """The time.monotonic() at which the voice ended. In the future while it speaks."""

    def screen_reader(self) -> bool:
        """True while a program such as Narrator or NVDA reads the screen."""

    # Hotkeys, tray, recording
    def add_hotkey(self, keys: str, callback: Callable[[], None]) -> None:
        """RegisterHotKey. Raises FastcursorError when another program owns the keys."""

    def keep_key(self, keys: str) -> AbstractContextManager[None]:
        """Inside this block, the last key of the hotkey reaches no program, also when Ctrl or Shift comes up first."""

    def is_held(self, keys: str, any_key: bool = False) -> bool:
        """True while the last key of the hotkey is down, or with `any_key` also Ctrl, Shift and so on. No hook."""

    def show_tray(self, tooltip: str, menu: list[tuple[str | Callable[[], str], Callable[[], None]]]) -> None:
        """A function as a label is called each time that the menu opens."""

    def start_recording(self, on_event: Callable[[RecordedEvent], None], browser: Browser | None) -> None:
        """Install the low-level hooks. The only place in the app that does."""

    def stop_recording(self) -> None:
        """Remove the low-level hooks."""


class UI(Protocol):
    """What the core needs from the interface. Every method can be called from any thread.

    Questions can also be answered by voice, see answer() in ui/tk_ui.py.
    """

    def confirm(self, question: str, detail: str = "", saving: bool = False) -> bool:
        """Blocks until answered. No is the default, and the answer after Stop.

        `saving`: the question belongs to the save form. Stop does not answer it, because Stop is about commands.
        """

    def choose(self, question: str, options: list[str]) -> int | None: ...

    def notify(self, text: str, error: bool = False) -> None: ...

    def status(self, status: Status) -> None: ...

    def mark(self, mark: Mark) -> None:
        """Show it on top of all windows for some seconds. It lets every click through."""

    def numbers(self, places: Sequence[Rect]) -> None:
        """Show 1, 2, 3 and so on at these places of the screen. None at all for an empty list."""

    def unmark(self, notes: bool = True) -> None:
        """Take the marks away. Without `notes`, a note that belongs to no place stays."""

    def edit_route(self, name: str, template: str, steps: list[str], typed: list[tuple[str, str]]) -> RouteForm | None:
        """Show the save form. `typed` is (suggested parameter name, text that was typed)."""


@dataclass(slots=True)
class RouteForm:
    name: str
    template: str
    params: dict[str, str]  # parameter name -> typed text that it replaces


@dataclass(frozen=True, slots=True)
class Reply:
    text: str
    model: str  # the model that answered, for the status panel
    seconds: float = 0.0


class Backend(Protocol):
    """One conversation with Claude. Swappable: the fake one replays a script."""

    def warm(self) -> None:
        """Start a session in the background. Never raises and never calls the model."""

    def ask(
        self,
        prompt: str,
        *,
        tier: str,  # "haiku", "sonnet" or "opus"
        new: bool = False,  # start a new conversation (use the warm one)
        images: Sequence[bytes] = (),  # JPEG
        stop: Callable[[], bool] | None = None,
    ) -> Reply:
        """Send one message, return the whole reply. Raises ClaudeUnavailable, LimitReached or Stopped."""

    def close(self) -> None: ...
