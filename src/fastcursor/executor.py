"""Runs steps: guards, find, ask, act, wait. The only way to the mouse, the keyboard and the browser."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from functools import partial
from typing import NamedTuple

from rapidfuzz import fuzz

from . import dictation, locate, safety
from .config import ANTI_CHEATS, Settings
from .control import RunControl
from .errors import (
    ActionFailed,
    Blocked,
    Declined,
    FastcursorError,
    NeedsHigherRights,
    NotAnswering,
    ProtectedApp,
    Stopped,
    TargetNotFound,
)
from .guard import PointerGuard
from .interfaces import UI, Browser, Desktop, Surface
from .keys import normal
from .model import (
    CHROME,
    DIRECTIONS,
    AppEntry,
    Element,
    Mark,
    Rect,
    RunResult,
    Step,
    StepResult,
    Target,
    WindowInfo,
    drag_level,
    drag_way,
    stroke,
)
from .steplog import StepLog, scrub

LONG_LIMIT_MS = 10_000  # wait_for, and a program that starts
REUSE_MS = 500  # a program that is open already either opens another window by then, or uses the one it has
FOCUS_MS = 20  # the focus can be on its way after a change of the page
POLL_S = 0.01  # nothing reports "this element exists now", so look again this often
WINDOW_COMMANDS = ("minimize", "maximize", "restore", "close")
NO_WINDOW = ("open_app", "switch_window", "navigate")  # these do not touch the window in front
CHROME_NAMES = ("chrome", "google chrome")
STORE_APP_FRAME = "applicationframehost.exe"  # owns the windows of Store apps
MIN_APP = 85  # fuzz.ratio
MIN_TITLE = 80
# A stroke that begins on one of these would drag it, and drag has its own checks.
NOT_PAPER = safety.BUTTONS | {"link", "listitem", "treeitem", "tab", "slider"}
TOGGLES = {"checkbox", "switch", "togglebutton", "radio", "button", "menuitem"}  # their value is "checked" or the like


class _Opened(NamedTuple):
    """The first window of a program that open_app started. It can be a splash window."""

    window: WindowInfo
    before: set[int]  # handles of the windows that were there before


class Executor:
    """All calls come from the one worker thread."""

    def __init__(
        self,
        desktop: Desktop,
        browser: Browser | None,
        ui: UI,
        control: RunControl,
        settings: Settings,
        log: StepLog,
    ):
        self.control = control
        self._desktop, self._browser, self._ui, self._settings, self._log = desktop, browser, ui, settings, log
        self._pointer = PointerGuard(desktop, control, settings.mouse_pause_px)
        self._limit = settings.settle_limit_ms
        self._in_session = False
        # What a session remembers:
        self._window: WindowInfo | None = None  # in front after the last step
        self._opened: _Opened | None = None  # only for the step after open_app
        self._starting = False  # the first search after open_app has to wait for the program
        self._free: set[int] = set()  # windows in which Claude may use points without a question for each
        self._marked = False  # a circle or an area is on the screen

    # Public

    def active(self) -> Surface:
        """The page when the dedicated Chrome is in front, else the desktop."""
        return self._browser if self._is_browser(self._desktop.foreground()) else self._desktop

    @contextmanager
    def session(self, pause: bool = True) -> Iterator[None]:
        """Pause when the user moves the mouse. Hold it around several run_step() calls. Can be nested."""
        if self._in_session:
            yield
            return
        self._in_session = True
        self._window, self._opened, self._starting, self._free = None, None, False, set()
        try:
            with self._pointer if pause else nullcontext():
                yield
        finally:
            self._in_session = False

    def run_step(
        self,
        step: Step,
        element: Element | None = None,
        source: str = "route",
        window: WindowInfo | None = None,
        onto: Element | None = None,
    ) -> StepResult:
        """Run one step. Raises a FastcursorError when it fails.

        `window` is the window that the step was decided for. A step without a target fails when another one is in
        front. `onto` is the element to drop on, for a drag.
        """
        result, error = self._attempt(step, element, source, window, onto)
        self._log.write(source, result)
        if error:
            raise error
        return result

    def dictate(self, text: str) -> None:
        """Type what the user says. Raises a FastcursorError when it fails.

        Moving the mouse does not pause it: the user can be on the way to the next field.
        """
        with self.session(pause=False):
            for step in dictation.steps(text):
                self.run_step(step, source=dictation.SOURCE)

    def run(
        self,
        steps: Sequence[Step],
        params: Mapping[str, str] | None = None,
        source: str = "route",
        on_step: Callable[[int, Step], None] | None = None,
    ) -> RunResult:
        """Run steps until one fails. `on_step` gets the index, from 0, and the step with its values."""
        params = params or {}
        run = RunResult(ok=False, outcome="failed")
        try:
            filled = [step.fill(params) for step in steps]
        except KeyError as e:
            run.error = f"There is no value for {{{e.args[0]}}}."
            return run
        with self.session():
            for index, (step, template) in enumerate(zip(filled, steps, strict=True)):
                if on_step:
                    on_step(index, step)
                result, error = self._attempt(step, None, source)
                run.results.append(result)
                # The log gets {names}, not the values.
                private = scrub(result.error, [step.text, *params.values()]) if params else result.error
                self._log.write(source, replace(result, step=template, error=private))
                if error:
                    run.outcome, run.error = _outcome(error), str(error)
                    return run
        run.ok, run.outcome = True, "done"
        return run

    # One step

    def _attempt(
        self,
        step: Step,
        element: Element | None,
        source: str,
        window: WindowInfo | None = None,
        onto: Element | None = None,
    ) -> tuple[StepResult, FastcursorError | None]:
        if element and not step.target:
            step = replace(step, target=locate.target_for(element))
        result = StepResult(step, ok=False)
        start, error = time.perf_counter(), None
        try:
            with self.session():
                for part in _parts(step, element):
                    result.method = self._perform(part, element, onto, source, window, result.ms)
                    window = self._window  # the rest of a text belongs to the same window
            result.ok = True
        except FastcursorError as e:
            error = e
        except Exception as e:  # a bug or a COM error in a surface: the command fails, the app goes on
            error = ActionFailed(f"{type(e).__name__}: {e}")
            error.__cause__ = e
        result.error = str(error or "")
        result.ms["total"] = _ms(start)
        return result, error

    def _perform(
        self,
        step: Step,
        element: Element | None,
        onto: Element | None,
        source: str,
        window: WindowInfo | None,
        ms: dict[str, float],
    ) -> str:
        with _timed(ms, "guard"):
            paused = bool(self.control.checkpoint())
            self._guard()
            _validate(step)
            if self._marked:  # what it points at can move now
                self._ui.unmark(notes=False)
                self._marked = False
            front = self._desktop.foreground()
            opened, self._opened = self._opened, None
            if not step.target and step.action not in NO_WINDOW:
                front = self._right_window(front, window, paused, opened)
            if front:
                self._check_window(front)
        with _timed(ms, "find"):
            surface = self._surface(step, front)
            element = self._find(surface, step, step.target, element)
            if step.onto:
                onto = self._find(surface, step, step.onto, onto)
        if source == dictation.SOURCE and not (element and element.password) and not safety.takes_text(element, front):
            raise ActionFailed("Nothing was typed, because no text field has the keyboard focus. Click into one.")
        with _timed(ms, "confirm"):
            if step.target or (surface is self._browser and not self._is_browser(front)):
                front = self._desktop.foreground()  # finding the element can have changed it
            question = self._question(surface, step, element, onto, source, front)
            if question:
                self.ask(question, step.text if step.action == "type" else "")
        method, again = "", bool(question)
        while not method:  # it is "" when the user stopped the mouse on its way
            with _timed(ms, "confirm"):
                # A question, a pause and also the check after them take time. The last thing before the action is this
                # look at Stop and Pause.
                while self.control.checkpoint() or again:
                    element, onto = self._recheck(surface, step, element, onto, front, source, question)
                    again = False
            with _timed(ms, "act"):
                surface.mark()
                method, again = self._act(surface, step, element, onto), True
        if step.action != "wait_for" and not (step.action == "key" and normal(step.text) in safety.MEDIA_KEYS):
            with _timed(ms, "settle"):
                self._settle(surface)
        self._window = self._desktop.foreground()
        return method

    def allow_points(self, window: WindowInfo) -> None:
        """Ask once whether Claude may click and draw at places of this window that only its picture shows.

        Yes counts for the rest of the command. Everything that the rules do recognise still gets its own question.
        """
        if window.handle not in self._free:
            self.ask(
                f'Allow Claude to draw and click in "{window.title}" for this command?',
                "Claude only has a picture of this window. fastcursor cannot tell what it presses there.",
            )
            self._free.add(window.handle)

    def mark(self, mark: Mark, element: Element | None = None, area: tuple[float, ...] | None = None) -> None:
        """Show something to the user. `area` is a part of the window or page: left, top, right, bottom from 0 to 1.

        It presses nothing, so there is no question.
        """
        self.control.checkpoint()
        self._guard()
        if element or area:
            surface = self.active()
            if element:
                now = self._answer(lambda: _refresh(surface, element, locate.target_for(element))).rect
                if not now or not now.width or not now.height:
                    raise ActionFailed(f"{locate.target_for(element).describe()} has no place on the screen.")
                mark = replace(mark, rect=self._on_screen(surface, [now])[0])
            else:
                (left, top), (right, bottom) = self._pixels(surface, [area[:2], area[2:]])
                mark = replace(mark, rect=Rect(left, top, right, bottom))
            self._marked = True
        self._ui.mark(mark)
        self._log.event("mark", kind=mark.kind)

    def on_screen(self, elements: Sequence[Element]) -> list[Rect]:
        """Where these elements of active() are, in pixels of the screen. All of them need a `rect`."""
        return self._on_screen(self.active(), [e.rect for e in elements])

    def check_front(self) -> WindowInfo | None:
        """The program in front, after the checks for games and higher rights. Call this before you read the screen.

        None when no other program comes to the front.
        """
        self.control.checkpoint()
        front = self._until(self._other_program_in_front, self._limit)
        self._guard()
        if front:
            self._check_window(front)
        return front

    def _right_window(
        self, front: WindowInfo | None, decided: WindowInfo | None, paused: bool, opened: _Opened | None
    ) -> WindowInfo:
        """A step without a target acts on the window in front, so make sure that it is the right one."""
        wanted = decided or (self._window if paused else None)
        if opened and (not wanted or wanted.handle == opened.window.handle):
            if opened.window.handle not in {w.handle for w in (front, *self._desktop.windows()) if w}:
                return self._follow(opened)
        if not _is_other_program(front):  # for a moment after the command box closes
            front = self._until(self._other_program_in_front, self._limit)
            if not front:
                raise ActionFailed("No other program is in front.")
        if wanted and paused and front.handle != wanted.handle:  # the user clicked elsewhere during the pause
            self._activate(wanted)
            front = self._desktop.foreground()
        if wanted and (not front or front.handle != wanted.handle):
            raise ActionFailed("Another window came to the front.")
        return front

    def _follow(self, opened: _Opened) -> WindowInfo:
        """The splash window has closed. Go on in the window that comes after it."""
        window = self._until(lambda: self._new_window(opened.before, opened.before), LONG_LIMIT_MS)
        if not window:
            raise ActionFailed(f'"{opened.window.title}" has closed.')
        if not self._activate(window):
            raise ActionFailed(f'Windows did not bring "{window.title}" to the front.')
        return self._desktop.foreground() or window

    def _guard(self) -> None:
        if running := self._settings.games & self._desktop.running_processes():
            raise ProtectedApp(f"{min(running)} is running. fastcursor does nothing next to a protected game.")
        if self._desktop.fullscreen_game():
            raise ProtectedApp("A full-screen game is in front.")

    def _check_window(self, window: WindowInfo) -> None:
        if window.app in self._settings.games:
            raise ProtectedApp(f"{window.app} is a protected game.")
        if window.app in ANTI_CHEATS:
            raise ProtectedApp(f"{window.app} is anti-cheat software. fastcursor does nothing in its windows.")
        if reason := self._desktop.blocked_reason(window):
            raise NeedsHigherRights(reason)

    # Questions

    def _question(
        self,
        surface: Surface,
        step: Step,
        element: Element | None,
        onto: Element | None,
        source: str,
        window: WindowInfo | None,
    ) -> str | None:
        url = ""
        on_page = surface is self._browser or self._is_browser(window)
        if on_page and step.action in ("click", "drag", "draw", "type", "key"):
            url = self._browser.url()
        if step.action == "drag":
            [under] = self._under_pixels(surface, self._way(surface, step, element, onto)[1])
            return safety.check_drag(step, element, [onto, *under] if onto else under, window, url, source)
        free = window is not None and window.handle in self._free
        if step.action == "draw":
            start, *_, end = self._pixels(surface, stroke(step.text))
            at_start, at_end = self._under_pixels(surface, start, end)
            if held := next((e for e in at_start if e.role in NOT_PAPER), None):
                raise ActionFailed(f"The stroke begins on {locate.target_for(held).describe()}. Use drag for that.")
            return safety.check_stroke(step, at_end, window, url, source, free)
        hits = self._hits(surface, step, element, window)
        questions = (safety.check(step, e, window, url, source, free) for e in hits)
        return next(filter(None, questions), None)

    def _hits(
        self, surface: Surface, step: Step, element: Element | None, window: WindowInfo | None
    ) -> list[Element | None]:
        """Everything on the screen that the step can hit. The rules look at all of it."""
        if step.action not in ("click", "type", "key"):
            return [element]
        if step.action == "click" and element is None:
            known = self._under_point(surface, step.target, window)
            # Something unknown can be there too, after the known elements.
            return [*known, None] if surface is self._browser or not known else known
        if element and element.role in safety.BUTTONS and not safety.label(element) and element.rect:
            inside = [e for e in self._answer(surface.elements) if e.rect and element.rect.contains(*e.rect.center)]
            return [*(e for e in inside if safety.label(e)), element]
        if element and element.role in ("menu", "menuitem") and step.action == "key" and not safety.presses(step.text):
            return [
                element,
                *(e for e in self._answer(surface.elements) if e.role == "menuitem"),
            ]  # a letter chooses one of them
        return [element]

    def _under_point(self, surface: Surface, target: Target, window: WindowInfo | None) -> list[Element]:
        """What a click at a bare point can hit. On a page the pixels are unknown, so everything visible counts."""
        elements = self._answer(surface.elements)
        if surface is self._browser or not window or not window.rect:
            return elements
        x = int(window.rect.left + target.point[0] * window.rect.width)
        y = int(window.rect.top + target.point[1] * window.rect.height)
        return [e for e in elements if e.rect is None or e.rect.contains(x, y)]

    def _under_pixels(self, surface: Surface, *pixels: tuple[int, int]) -> list[list[Element]]:
        if surface is self._browser:
            return [[e] if (e := self._browser.element_at(*pixel)) else [] for pixel in pixels]
        elements = [e for e in self._answer(surface.elements) if e.rect]
        return [[e for e in elements if e.rect.contains(*pixel)] for pixel in pixels]

    def ask(self, question: str, detail: str = "") -> None:
        """Raises Declined when the user says No. The mouse is free to answer."""
        with self._pointer.suspended():
            yes = self._ui.confirm(question, detail)
        if self.control.stopped:
            raise Stopped("Stopped.")
        if not yes:
            raise Declined("You answered No.")

    def _recheck(
        self,
        surface: Surface,
        step: Step,
        element: Element | None,
        onto: Element | None,
        window: WindowInfo | None,
        source: str,
        question: str | None,
    ) -> tuple[Element | None, Element | None]:
        """After a question or a pause: go on only with the same window, the same element and the same question."""
        self._guard()
        if step.action in NO_WINDOW:
            return element, onto
        if window:
            self._activate(window)
        front = self._desktop.foreground()
        if window and (not front or front.handle != window.handle):
            raise ActionFailed(f'"{window.title}" is not in front any more.')
        if step.action == "key":
            element = self._focused(surface, step)
        elif element:
            element = self._answer(lambda: _refresh(surface, element, step.target))
        if onto:
            onto = self._answer(lambda: _refresh(surface, onto, step.onto))
        if self._question(surface, step, element, onto, source, front) != question:
            raise ActionFailed("The screen changed in the meantime.")
        return element, onto

    # Finding

    def _surface(self, step: Step, front: WindowInfo | None) -> Surface:
        if step.action in ("open_app", "switch_window", "window"):
            return self._desktop
        name = step.target.surface if step.target else step.surface
        if step.action != "navigate" and name != CHROME:
            return self._browser if not name and self._is_browser(front) else self._desktop
        if not self._browser:
            raise ActionFailed("The dedicated Chrome is not available.")
        if not self._is_browser(front):
            self._start_browser()
        return self._browser

    def _is_browser(self, window: WindowInfo | None) -> bool:
        """True for a window of the dedicated Chrome."""
        browser = self._browser
        return bool(browser and window and browser.running() and window.pid == browser.pid() != 0)

    def _other_program_in_front(self) -> WindowInfo | None:
        front = self._desktop.foreground()
        return front if _is_other_program(front) else None

    def _start_browser(self) -> None:
        """Connected and in front: the user sees what happens, and Chrome does not slow down a hidden page."""
        if not self._browser.running():
            self._browser.start()
        if pid := self._browser.pid():
            if window := next((w for w in self._desktop.windows() if w.pid == pid), None):
                self._activate(window)

    def _focused(self, surface: Surface, step: Step) -> Element | None:
        if step.action == "key" and safety.is_global(step.text):
            return None
        found = self._answer(surface.focused)
        if found is None and step.action == "key" and safety.presses(step.text):
            found = self._until(surface.focused, FOCUS_MS)
        return found

    def _find(self, surface: Surface, step: Step, target: Target | None, element: Element | None) -> Element | None:
        """The element to act on, once it is there and enabled. None when the step needs none."""
        if step.action == "key" or (step.action == "type" and not target):
            return self._focused(surface, step)
        if step.action in ("click", "drag", "draw", "wait_for") and not target:
            raise ActionFailed(f"{step.action} needs a target.")
        if not target or step.action in NO_WINDOW or step.action == "window":
            return None

        limit = LONG_LIMIT_MS if step.action == "wait_for" or self._starting else self._limit
        self._starting = False
        point_only = step.action != "wait_for" and _is_point(target)
        tried: set[int] = set()
        seen: Element | None = None

        def look() -> Element | bool | None:
            nonlocal seen
            in_front = surface is not self._desktop or self._show_window(target, tried)
            if element:
                seen = _refresh(surface, element, target)
            elif point_only:
                return in_front
            else:
                seen = surface.find(target) if in_front else None
            return seen if seen and seen.enabled else None

        if self._until(look, limit):
            return seen
        if seen:
            raise ActionFailed(f"{target.describe()} is disabled.")
        raise TargetNotFound(f"{target.describe()} is not on the screen.")

    def _until[T](self, look: Callable[[], T], limit_ms: float) -> T | None:
        """Repeat look() until it returns something. None when the time is over.

        A program that does not answer, for example because it starts, can answer the next time.
        """
        end = time.monotonic() + limit_ms / 1000
        while True:
            silent = None
            try:
                if found := look():
                    return found
            except NotAnswering as e:
                silent = e
            if time.monotonic() >= end:
                if silent:
                    raise silent
                return None
            time.sleep(POLL_S)  # waiting on a lock, such as that of the Stop button, takes 15.6 ms or more on Windows
            end += self.control.checkpoint()

    def _answer[T](self, read: Callable[[], T]) -> T:
        """What read() returns, also when that is nothing. Only a program that does not answer is asked again."""
        return self._until(lambda: (read(),), self._limit)[0]

    # Windows

    def _show_window(self, target: Target, tried: set[int]) -> bool:
        """True when a window that fits the target is in front. Brings each window to the front at most once."""
        front = self._desktop.foreground()
        fit = _fit(front, target) if front else 0
        if fit < 2:
            best = max(self._desktop.windows(), key=lambda w: _fit(w, target), default=None)
            best_fit = _fit(best, target) if best else 0
            # Titles change, so another window of the right app is better only when its title fits exactly.
            if best_fit and best.handle not in tried and (not fit or best_fit == 2):
                tried.add(best.handle)
                self._activate(best)
                front = self._desktop.foreground()
                fit = _fit(front, target) if front else 0
        return fit > 0

    def _activate(self, window: WindowInfo) -> bool:
        front = self._desktop.foreground()
        if front and front.handle == window.handle:
            return True
        self._check_window(window)
        self._desktop.mark()

        def in_front() -> bool:
            # A window with an open dialog shows the dialog instead, which has another handle.
            front = self._desktop.foreground()
            return front is not None and (front.handle == window.handle or front.pid == window.pid != 0)

        if not self._desktop.activate(window) or not self._until(in_front, self._limit):
            return False
        self._settle(self._desktop)
        return True

    def _settle(self, surface: Surface) -> None:
        surface.settle(self._settings.quiet_ms, self._limit, self.control.is_stopped)

    # Actions

    def _go_on(self) -> bool:
        return not (self.control.stopped or self.control.paused)

    def _pixel(self, surface: Surface, element: Element, **options) -> tuple[int, int] | None:
        """Where real input hits the element on the screen. None when the mouse is no use there."""
        if surface is not self._browser:
            return self._desktop.place(element, **options)
        place = self._browser.place(element, **options)
        return self._desktop.page_point(*place) if place else None

    def _on_screen(self, surface: Surface, rects: Sequence[Rect]) -> list[Rect]:
        """Elements of a page count from the corner of the page."""
        if surface is not self._browser or not rects:
            return list(rects)
        width, height = self._browser.size()
        corners = [p for r in rects for p in ((r.left / width, r.top / height), (r.right / width, r.bottom / height))]
        pixels = self._pixels(surface, corners)
        return [Rect(*start, *end) for start, end in zip(pixels[::2], pixels[1::2], strict=True)]

    def _pixels(self, surface: Surface, points: Sequence[tuple[float, float]]) -> list[tuple[int, int]]:
        """Points of the window or page, given as fractions, on the screen."""
        if surface is self._browser:
            width, height = self._browser.size()
            left, top = self._desktop.page_point(0, 0, width, height)
            right, bottom = self._desktop.page_point(width, height, width, height)
        else:
            front = self._desktop.foreground()
            if not front or not front.rect:
                raise ActionFailed("No window is in front.")
            left, top, right, bottom = front.rect.left, front.rect.top, front.rect.right, front.rect.bottom
        return [(int(left + x * (right - left)), int(top + y * (bottom - top))) for x, y in points]

    def _way(
        self, surface: Surface, step: Step, element: Element, onto: Element | None
    ) -> tuple[tuple[int, int], tuple[int, int]]:
        """From where to where a drag goes."""
        level = None if onto else drag_level(step.text)
        if level is not None and element.role != "slider":
            raise ActionFailed(f"{step.target.describe()} is not a slider.")
        end = self._pixel(surface, onto) if onto else None  # a page can scroll to show it
        start = self._pixel(surface, element, hold=True)
        if level is not None:
            end = self._pixel(surface, element, level=level)
        elif onto and end != self._pixel(surface, onto):
            raise ActionFailed("The two elements are not on the screen at the same time.")
        elif start and not onto:
            x, y = drag_way(step.text)
            end = start[0] + x, start[1] + y
        if not start or not end:
            raise ActionFailed("This cannot be dragged.")
        return start, end

    def _show_mouse(
        self, surface: Surface, step: Step, element: Element | None, onto: Element | None
    ) -> tuple[int, int] | None:
        """For the setting visible_mouse: move the pointer to the target.

        The result is the pixel to click at. None when only the direct way can work: something covers the element, or it
        has moved.
        """

        def look() -> tuple[int, int] | None:
            if step.action == "drag":
                return self._way(surface, step, element, onto)[0]
            if element:
                return self._pixel(surface, element)
            return self._point_pixel(surface, step.target) if step.action == "click" else None

        try:
            pixel = look()
            if pixel and self._desktop.move_pointer(*pixel, self._go_on) and look() == pixel:
                return pixel
        except ActionFailed:
            pass
        return None

    def _point_pixel(self, surface: Surface, target: Target) -> tuple[int, int] | None:
        front = self._desktop.foreground()
        if surface is self._browser or not front or not front.rect:
            return None
        return int(front.rect.left + target.point[0] * front.rect.width), int(
            front.rect.top + target.point[1] * front.rect.height
        )

    def _act(self, surface: Surface, step: Step, element: Element | None, onto: Element | None) -> str:
        """The name of the method. "" when the user stopped or paused before anything happened."""
        if self._settings.visible_mouse and step.action in ("click", "drag", "type", "scroll"):
            pixel = self._show_mouse(surface, step, element, onto)
            if not self._go_on():
                return ""
            surface.mark()
            if pixel and step.action == "click":
                return self._desktop.click_at(*pixel, step.button, step.amount)
        match step.action:
            case "drag" | "draw":
                page = surface is self._browser
                catch_up = partial(self._browser.catch_up, lambda: not self._go_on()) if page else None
                if step.action == "draw":
                    done = self._desktop.stroke(self._pixels(surface, stroke(step.text)), self._go_on, catch_up)
                else:
                    done = self._desktop.drag(*self._way(surface, step, element, onto), self._go_on, catch_up)
                surface.mark()  # what the drop changes comes after this moment
                return "send_input" if done else ""
            case "open_app":
                return self._open_app(step.text)
            case "switch_window":
                return self._switch_window(step.text)
            case "navigate":
                method = self._browser.navigate(step.text.strip(), stop=self.control.is_stopped)
                self.control.checkpoint()
                return method
            case "click" if element:
                return surface.click(element, step.button, step.amount)
            case "click":
                return surface.click_point(step.target.point, step.button, step.amount)
            case "type":
                return surface.type_text(step.text, element, step.replace)
            case "key":
                return self._press(surface, normal(step.text))
            case "scroll":
                return surface.scroll(step.text, step.amount, element)
            case "window":
                window = self._desktop.foreground()
                if not window or not self._desktop.window_command(window, step.text):
                    raise ActionFailed(f"Windows did not {step.text} the window.")
                return "window"
            case _:  # wait_for: finding the element was the whole step
                return "found"

    def _press(self, surface: Surface, keys: str) -> str:
        method = surface.press(keys)
        if method is None and surface is self._browser and self.active() is surface:
            method = self._desktop.press(keys)  # a shortcut of Chrome itself, not of the page
        if method is None:
            raise ActionFailed(f"{keys} cannot be pressed here.")
        return method

    def _open_app(self, name: str) -> str:
        if self._browser and name.strip().casefold() in CHROME_NAMES:
            self._start_browser()
            return "browser"
        app = _match_app(name, self._desktop.apps()) or _match_app(name, self._desktop.apps(reload=True))
        if app is None:
            raise TargetNotFound(f'There is no app "{name}".')
        windows = self._desktop.windows()
        known = {w.handle for w in windows}
        # The command box can still be in front. Then the newest other window gets the focus back, which is no news.
        old = {w.handle for w in (self._desktop.foreground(), *windows[:1]) if w}
        own = next((w for w in windows if _belongs(w, app)), None)
        self._desktop.launch(app)
        window = self._until(lambda: self._new_window(old, known), REUSE_MS if own else LONG_LIMIT_MS) or own
        if window is None:
            raise ActionFailed(f"{app.name} did not open a window.")
        if not self._activate(window):
            raise ActionFailed(f"{app.name} is open, but Windows did not bring it to the front.")
        self._starting = True
        self._opened = _Opened(window, known) if window.handle not in known else None
        return "launch"

    def _new_window(self, old: set[int], known: set[int]) -> WindowInfo | None:
        """A window that is in front and not `old`, or one that is open and not `known`."""
        front = self._desktop.foreground()
        if front and front.handle not in old:
            return front
        return next((w for w in self._desktop.windows() if w.handle not in known), None)

    def _switch_window(self, name: str) -> str:
        wanted = name.strip().casefold()
        windows = self._desktop.windows()
        window = max(windows, key=lambda w: _name_score(w, wanted), default=None)
        if window is None or _name_score(window, wanted) < MIN_TITLE:
            raise TargetNotFound(f'There is no window "{name}".')
        if not self._activate(window):
            raise ActionFailed(f'Windows did not bring "{window.title}" to the front.')
        return "activate"


def _validate(step: Step) -> None:
    match step.action:
        case "key" if step.target:
            raise ActionFailed(
                "A key goes to the element with the focus. Click the element in a step of its own first."
            )
        case "key":
            try:
                normal(step.text)
            except ValueError as e:
                raise ActionFailed(str(e)) from None
        case "drag" if _is_point(step.target) or _is_point(step.onto):
            raise ActionFailed("Only elements can be dragged.")
        case "drag" if not step.onto and drag_level(step.text) is None and not drag_way(step.text):
            raise ActionFailed(f"{step.text!r} is not a place to drag to.")
        case "draw" if not _is_point(step.target) or not stroke(step.text):
            raise ActionFailed(f"{step.text!r} is not a line that can be drawn.")
        case "scroll" if step.text not in DIRECTIONS:
            raise ActionFailed(f"{step.text!r} is not a direction.")
        case "window" if step.text not in WINDOW_COMMANDS:
            raise ActionFailed(f"{step.text!r} is not a window command.")


def _is_other_program(window: WindowInfo | None) -> bool:
    """Text must not go to our own window."""
    return window is not None and window.pid != os.getpid()


def _refresh(surface: Surface, chosen: Element, target: Target | None) -> Element:
    """Read the element again. A program can use the same row for another person, or the button for the reverse."""
    now = surface.refresh(chosen)
    if (
        now is None
        or locate.norm(now.name) != locate.norm(chosen.name)
        or not locate.role_fits(chosen.role, now.role)
        or (chosen.role in TOGGLES and now.value != chosen.value)
    ):
        raise TargetNotFound(f"{target.describe() if target else 'The field'} is gone or has changed.")
    return now


def _is_point(target: Target | None) -> bool:
    return target is not None and target.point is not None and not (target.name or target.automation_id)


def _parts(step: Step, element: Element | None) -> list[Step]:
    """Typing can hold a click at a bare point, and keys that move the focus or send: Tab and a final Enter.

    Each part becomes a step with its own checks. With an `element` there is no need to click at a point.
    """
    if step.action != "type":
        return [step]
    surface = step.target.surface if step.target else step.surface
    parts = []
    if _is_point(step.target) and not element:
        parts.append(Step("click", step.target))
        step = replace(step, target=None, surface=surface)
    text = step.text.rstrip("\r\n")
    first, *rest = text.split("\t")
    if first or step.target or step.replace:
        parts.append(replace(step, text=first))
    for part in rest:
        parts.append(Step("key", text="tab", surface=surface))
        if part:
            parts.append(Step("type", text=part, surface=surface))
    if text != step.text:
        parts.append(Step("key", text="enter", surface=surface))
    return parts


def _fit(window: WindowInfo, target: Target) -> float:
    """0: not the target's window. 1 to 2: it can be, and 2 means that the title fits exactly."""
    title, wanted = window.title.casefold(), target.window.casefold()
    score = 1.0 if wanted in title else fuzz.ratio(wanted, title) / 100
    if target.app and window.app == target.app:
        return 1 + score
    # The elements of a Store app name another process than its window, so there only the title can tell.
    if target.app and (window.app != STORE_APP_FRAME or not wanted):
        return 0
    return 1 + score if score * 100 >= MIN_TITLE else 0


def _name_score(window: WindowInfo, wanted: str) -> float:
    """How well a window title or app name fits, 0 to 100."""
    title, app = window.title.casefold(), window.app.removesuffix(".exe")
    if wanted in (title, app):
        return 100
    return max(fuzz.token_set_ratio(wanted, title) * 0.95, fuzz.ratio(wanted, app) * 0.95)


def _belongs(window: WindowInfo, app: AppEntry) -> bool:
    """True for "#general - Discord" and for any title of discord.exe, but not for "Discord - Google Chrome"."""
    last = re.split(r" [-–—|] ", window.title.casefold())[-1]
    return app.name.casefold() in (last, window.app.removesuffix(".exe"))


def _match_app(name: str, apps: list[AppEntry]) -> AppEntry | None:
    """Exact name, then the shortest name that starts with it, then a similar one."""
    wanted = name.strip().casefold()
    starts = [a for a in apps if wanted and a.name.casefold().startswith(wanted)]
    if starts:
        return min(starts, key=lambda a: len(a.name))
    score, app = max(((fuzz.ratio(wanted, a.name.casefold()), a) for a in apps), key=lambda s: s[0], default=(0, None))
    return app if score >= MIN_APP else None


def _outcome(error: FastcursorError) -> str:
    for kind, outcome in ((Stopped, "stopped"), (Declined, "declined"), (Blocked, "blocked")):
        if isinstance(error, kind):
            return outcome
    return "failed"


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


@contextmanager
def _timed(ms: dict[str, float], name: str) -> Iterator[None]:
    start = time.perf_counter()
    try:
        yield
    finally:
        ms[name] = round(ms.get(name, 0) + _ms(start), 1)
