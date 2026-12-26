"""Lets Claude reach a goal that no built-in command and no saved route covers.

Haiku starts. After two failures Sonnet takes over in the same conversation. When Sonnet fails
twice too, Opus writes one short plan and Sonnet carries it out. A command that starts with
"think" gets the plan first.
"""

from __future__ import annotations

import io
import re
import time
from collections.abc import Sequence
from urllib.parse import urlsplit

from PIL import Image, ImageChops

from ..config import Settings
from ..errors import ActionFailed, Blocked, ClaudeUnavailable, Declined, FastcursorError, LimitReached, Stopped
from ..interfaces import UI, Backend, Browser, Desktop, Surface
from ..model import CHROME, Element, RunResult, Status, Step, StepResult, WindowInfo
from ..steplog import StepLog
from . import prompt
from .usage import Usage

MAX_CALLS = 15
# Pixels of the longer side of a picture. The larger models can see more, and they come when the first one has failed.
SIDES = {"haiku": 1568, "sonnet": 2576, "opus": 2576}
MAX_DRAW_CALLS = 40  # once the user has allowed clicks and strokes in a window that only a picture shows
MAX_FAILURES = 2  # per model
MAX_WINDOW_CHANGES = 3  # in a row
LOADING_LIMIT_S = 1.5
CHANGE, FEW = 12, 4  # of 256 levels of grey, and of 64 x 64 parts of a picture

# Websites that Claude may open without a question. Not whole domains: script.google.com runs anyone's programs.
KNOWN_SITES = {"google.com", "youtube.com", "duckduckgo.com", "bing.com", "wikipedia.org", "en.wikipedia.org"}
_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "ac", "edu"}  # as in example.co.uk

_THINK = re.compile(r"think\b[\s:,.-]*", re.IGNORECASE)


class _GaveUp(FastcursorError):
    """Every model failed, or the command needed too many calls."""


class ClaudeAgent:
    """`executor` needs run_step, check_front, ask, allow_points, mark, session, active and control.

    See executor.py.
    """

    def __init__(
        self,
        backend: Backend,
        executor,
        ui: UI,
        usage: Usage,
        desktop: Desktop,
        browser: Browser,
        settings: Settings,
        log: StepLog | None = None,
    ):
        self.backend, self.executor, self.ui, self.usage = backend, executor, ui, usage
        self.desktop, self.browser, self.settings, self.log = desktop, browser, settings, log

    def run(self, goal: str, status: Status | None = None, done_steps: list[Step] | None = None) -> RunResult:
        """`done_steps` are the steps of a broken route that already worked. The result holds only new steps.

        The last message of Claude, for example an answer, ends up in `status.message`.
        """
        status = status or Status(goal=goal, started=time.monotonic())
        results: list[StepResult] = []
        outcome = "failed"
        try:
            with self.executor.session():
                message = _Conversation(self, goal, status, results).run(done_steps or [])
            outcome = "done"
        except Stopped as e:
            outcome, message = "stopped", str(e)
        except Declined as e:
            outcome, message = "declined", str(e)
        except Blocked as e:  # a safety rule is final: no other model gets to try
            outcome, message = "blocked", str(e)
        except ClaudeUnavailable as e:
            message = f"{e} Saved routes and built-in commands still work."
            if isinstance(e, LimitReached) and e.resets_at:
                self.usage.set_limit(e.resets_at)
        except FastcursorError as e:
            message = str(e)
        finally:
            self.backend.warm()
        status.state = outcome if outcome in ("done", "stopped") else "failed"
        status.message, status.calls_today = message, self.usage.calls_today
        self.ui.status(status)
        ok = outcome == "done"
        return RunResult(ok, outcome, results, "" if ok else message)


class _Conversation:
    """One command, from the first message to the last action."""

    def __init__(self, agent: ClaudeAgent, goal: str, status: Status, results: list[StepResult]):
        self.agent, self.executor, self.status, self.results = agent, agent.executor, status, results
        spoken = _THINK.match(goal)
        self.goal = goal[spoken.end() :] if spoken else goal
        self.plan_first = bool(spoken and self.goal)
        if not self.goal:
            self.goal = goal
        self.tier, self.planned, self.calls, self.failures = "haiku", False, 0, 0
        self.window: WindowInfo | None = None  # what Claude's lines are meant for
        self.pictured: WindowInfo | None = None  # the window of the last screenshot
        self.unseen: set[int] = set()  # windows in which Claude has clicked at something that only the picture shows
        self.drawing, self.shown = False, False  # the user has allowed points in a window; a mark was shown
        self.window_changes = 0  # replies in a row that another window cut short
        self.sites = set(KNOWN_SITES)  # and those that this command has already been on

    def run(self, done_steps: list[Step]) -> str:
        """Returns Claude's last message. Raises when the goal is not reached."""
        text = f"Goal: {self.goal}"
        if done_steps:
            text += "\n" + prompt.data("Already done", *(s.describe() for s in done_steps))
        if self.plan_first:
            text = self._plan(text)
        wanted, last, again = "", None, False  # wanted: "" or "look" or "screens"
        while True:
            if again and last and last[2]:  # Claude waits for something, and saw a picture already
                self._wait_for_change(last[2])
            again = False
            surface, elements, screen, picture = self._look()
            images: list[bytes] = []
            if wanted == "screens":
                images, text = (
                    self.agent.desktop.screen_pictures(SIDES[self.tier]),
                    f"{text}\n{prompt.SCREENS}".lstrip(),
                )
            elif self.window and (self.agent.settings.always_look or wanted or not elements):
                images, text = [surface.screenshot(SIDES[self.tier])], f"{text}\n{prompt.SCREENSHOT}".lstrip()
            self.pictured = self.window if images and wanted != "screens" else None
            wanted = ""
            reply = self._ask(f"{text}\n{screen}", self.tier, images)
            try:
                if last and last[:2] == (screen, reply) and _alike(last[2], images, exact=not elements):
                    wanted = "look"
                    raise prompt.BadReply("The screen did not change after these lines.")
                last = (screen, reply, images)
                decision = prompt.parse(reply, elements, picture if self.pictured else None)
            except prompt.BadReply as e:
                wanted = "look" if isinstance(e, prompt.NoPicture) else wanted
                text = self._failed(str(e), f"No line was run. Try another way.\n{prompt.data('Error', str(e))}")
                continue

            text, failure = self._act(decision)
            if self.window_changes:
                last = None  # the same answer can be right once the window is back
            elif failure:
                text, wanted = self._failed(failure, text), "look"  # the list was not enough to get it right
            elif decision.end == "done":
                if decision.message or self.shown or any(r.ok for r in self.results):
                    return decision.message
                text = self._failed("Nothing was done. After done, write a message.")
            elif decision.end == "fail":
                text = self._failed(decision.message or "Claude sees no way.", "Try another way.")
            elif decision.end or decision.pointed:
                wanted = decision.end or "look"
                again = decision.end == "look" and not decision.actions
                text = text if decision.actions else ""

    def _look(self) -> tuple[Surface, list[Element], str, prompt.Picture]:
        # Before the elements: nothing of a game or a window with higher rights may be read, and a change while reading
        # is noticed.
        front = self.executor.check_front()
        surface = self.executor.active()
        if surface.name == CHROME:
            self._wait_for_data()
        # Without a window in front there is only our own one, or the lock screen. Claude can still open a program.
        elements = prompt.pick(surface.elements(), self.goal) if front else []
        self.window = window = front
        app, title, area, url = (window.app, window.title, window.rect, "") if window else ("", "", None, "")
        if surface.name == CHROME:  # its elements count from the corner of the page, not of the window
            title, area, url = self.agent.browser.title(), None, self.agent.browser.url()
            self.sites.add(_site(url))
        picture = prompt.Picture(title, app, surface.name, area)
        return surface, elements, prompt.screen(elements, app, title, url), picture

    def _wait_for_change(self, seen: list[bytes]) -> None:
        """A program that is still busy. Another picture of the same thing would cost a whole call."""
        end = time.monotonic() + LOADING_LIMIT_S
        while self.pictured and self.executor.check_front() and time.monotonic() < end:
            self.executor.control.checkpoint()
            if not _alike(seen, [self.executor.active().screenshot(SIDES[self.tier])], exact=False):
                break
            time.sleep(0.05)

    def _wait_for_data(self) -> None:
        """A page can be quiet while its search results are on the way. Reading it too early costs a whole call."""
        page, control = self.agent.browser, self.executor.control
        end, waited = time.monotonic() + LOADING_LIMIT_S, False
        while page.loading() and time.monotonic() < end:
            control.checkpoint()
            time.sleep(0.01)
            waited = True
        if waited:
            page.mark()  # from here on: time for the page to show the data
            page.settle(limit_ms=500, stop=control.is_stopped)

    def _ask(self, text: str, tier: str, images: Sequence[bytes] = ()) -> str:
        if self.calls == (limit := MAX_DRAW_CALLS if self.drawing else MAX_CALLS):
            raise _GaveUp(f"Claude did not finish in {limit} calls.")
        control = self.executor.control
        control.checkpoint()
        model = self.status.model if tier in self.status.model else tier
        seen = "the window" if self.pictured else "the whole screen"
        self._show(state="waiting", step=f"Claude looks at a picture of {seen}" if images else "", model=model)
        self.calls += 1
        first = self.calls == 1
        start, reply = time.perf_counter(), None
        try:
            reply = self.agent.backend.ask(text, tier=tier, new=first, images=images, stop=control.is_stopped)
        finally:
            if self.agent.log:
                self.agent.log.event("claude", tier=tier, model=reply.model if reply else "", ok=bool(reply),
                                     image=bool(images), ms=round((time.perf_counter() - start) * 1000, 1))  # fmt: skip
        control.checkpoint()
        self._show(state="running", step="", model=reply.model)
        return reply.text

    def _act(self, decision: prompt.Decision) -> tuple[str, str]:
        """Run the actions up to the first failure. Returns the report for Claude and the failure."""
        actions = decision.actions
        changes, self.window_changes = self.window_changes, 0
        self._allow_points([a.step for a in actions if a.blind])
        for i, action in enumerate(actions):
            step = action.step
            if step:
                self._show(step=step.describe(), step_number=self.status.step_number + 1)
            try:
                if not step:
                    self.executor.mark(action.mark, action.element, action.area)
                    self.shown = True
                    continue
                # The executor checks again right before it acts. After "open" only the executor can tell: many programs
                # show a small window first, and it follows them to the real one.
                before = actions[i - 1].step if i else None
                started = before and before.action == "open_app"
                if not started and self._window_changed(step):
                    raise ActionFailed("Another window came to the front.")
                if action.blind and not self._still_pictured():
                    raise ActionFailed("The window is not where the screenshot shows it.")
                if step.action == "navigate":
                    self._check_site(step.text)
                self.agent.browser.loading()  # from the first call on, Chrome reports what the page asks for
                self.results.append(self.executor.run_step(step, action.element, "claude", self.window, action.onto))
            except (Stopped, Declined, Blocked):
                raise
            except FastcursorError as e:
                if step:
                    self.results.append(StepResult(step, False, str(e)))
                text = f"Line {i + 1} failed. Lines that worked: {i}. Lines skipped: {len(actions) - i - 1}."
                text += "\n" + prompt.data("Error", str(e))
                if step and self._window_changed(step):
                    self.window_changes = changes + 1
                    if self.window_changes > MAX_WINDOW_CHANGES:
                        raise _GaveUp("Other windows keep coming to the front.") from e
                    text += "\nThis was not your mistake. If the new window is the wrong one, switch back first."
                return text, str(e)
            self.window = self.agent.desktop.foreground() or self.window  # the step can have opened another one
        if decision.cut:
            return f"The first {len(actions)} lines worked. The rest was not run. Go on with the new list.", ""
        return "All lines worked. The goal is not marked as done yet.", ""

    def _allow_points(self, steps: list[Step]) -> None:
        """One question for the whole window. A single click at a point gets its own question from the executor."""
        window = self.pictured
        if not steps or not window:
            return
        if len(steps) > 1 or steps[0].action == "draw" or window.handle in self.unseen:
            self.executor.allow_points(window)
            self.drawing = True
        self.unseen.add(window.handle)

    def _still_pictured(self) -> bool:
        front, then = self.agent.desktop.foreground(), self.pictured
        return bool(front and then) and (front.handle, front.rect) == (then.handle, then.rect)

    def _check_site(self, url: str) -> None:
        """Ask before a website that the user has not named.

        Text on a page could talk Claude into an address that carries what is on the screen to a stranger.
        """
        site = _site(url)
        if site not in self.sites and not _named(site, self.goal):
            self.executor.ask(f"Claude wants to open {site or 'an unknown address'}. Allow it?", url)
        self.sites.add(site)

    def _window_changed(self, step: Step) -> bool:
        """True when this step would act on a window that Claude has not read."""
        if step.target or step.action not in ("type", "key", "scroll"):
            return False
        front = self.agent.desktop.foreground()
        return front is not None and (self.window is None or front.handle != self.window.handle)

    def _failed(self, reason: str, text: str = "") -> str:
        """Count a failure and choose who goes on. Returns the start of the next message."""
        text = text or reason
        self.failures += 1
        if self.failures < MAX_FAILURES:
            return text
        self.failures = 0
        if self.tier == "haiku":
            self.tier = "sonnet"
            return text
        if self.planned:
            worked = sum(r.ok for r in self.results)
            raise _GaveUp(f"Claude could not finish this. {worked} steps worked. Last problem: {reason}")
        return self._plan(text)

    def _plan(self, text: str) -> str:
        """Ask the strongest model for a short plan. It stays in the conversation for the next model."""
        self.planned = True
        surface, _, screen, _ = self._look()
        self.pictured = self.window
        images = [surface.screenshot(SIDES["opus"])] if self.window else []
        self._ask(f"{text}\n{screen}\n{prompt.PLAN_REQUEST}", "opus", images)
        return prompt.PLAN_START

    def _show(self, **changes) -> None:
        for name, value in changes.items():
            setattr(self.status, name, value)
        self.status.calls_today = self.agent.usage.calls_today
        self.agent.ui.status(self.status)


def _alike(old: list[bytes], new: list[bytes], exact: bool) -> bool:
    """Did nothing happen between these pictures? A cursor that blinks does not count, unless `exact`."""
    if not old or old == new:
        return True
    if exact or len(old) != len(new):
        return False
    try:
        small = [[Image.open(io.BytesIO(p)).convert("L").resize((64, 64)) for p in pictures] for pictures in (old, new)]
    except OSError:
        return False
    return all(sum(ImageChops.difference(*pair).histogram()[CHANGE:]) <= FEW for pair in zip(*small, strict=True))


def _site(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").removeprefix("www.")
    except ValueError:
        return ""


def _named(site: str, goal: str) -> bool:
    """True when the goal has the name of the site: "allegro" for allegro.pl, but not for allegro.example.com."""
    parts = site.split(".")
    if len(parts) > 2 and parts[-2] in _SECOND_LEVEL:
        parts.pop()
    name = parts[-2] if len(parts) > 1 else site
    goal = goal.casefold()
    return name in re.findall(r"\w+", goal) or (len(name) > 3 and name in re.sub(r"[\W_]", "", goal))
