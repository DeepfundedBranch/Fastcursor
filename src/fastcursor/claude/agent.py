"""Lets Claude reach a goal that no built-in command and no saved route covers.

Haiku starts. After two failures Sonnet takes over in the same conversation. When Sonnet fails
twice too, Opus writes one short plan and Sonnet carries it out. A command that starts with
"think" gets the plan first.
"""

from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

from ..errors import ActionFailed, Blocked, ClaudeUnavailable, Declined, FastcursorError, LimitReached, Stopped
from ..interfaces import UI, Backend, Browser, Desktop, Surface
from ..model import CHROME, Element, RunResult, Status, Step, StepResult, WindowInfo
from ..steplog import StepLog
from . import prompt
from .usage import Usage

MAX_CALLS = 15
MAX_FAILURES = 2  # per model
MAX_WINDOW_CHANGES = 3  # in a row
LOADING_LIMIT_S = 1.5

# Websites that Claude may open without a question. Not whole domains: script.google.com runs anyone's programs.
KNOWN_SITES = {"google.com", "youtube.com", "duckduckgo.com", "bing.com", "wikipedia.org", "en.wikipedia.org"}
_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "ac", "edu"}  # as in example.co.uk

_THINK = re.compile(r"think\b[\s:,.-]*", re.IGNORECASE)


class _GaveUp(FastcursorError):
    """Every model failed, or the command needed too many calls."""


class ClaudeAgent:
    """`executor` needs run_step, check_front, ask, session, active and control (see executor.py)."""

    def __init__(
        self,
        backend: Backend,
        executor,
        ui: UI,
        usage: Usage,
        desktop: Desktop,
        browser: Browser,
        log: StepLog | None = None,
    ):
        self.backend, self.executor, self.ui, self.usage = backend, executor, ui, usage
        self.desktop, self.browser, self.log = desktop, browser, log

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
        self.window_changes = 0  # replies in a row that another window cut short
        self.sites = set(KNOWN_SITES)  # and those that this command has already been on

    def run(self, done_steps: list[Step]) -> str:
        """Returns Claude's last message. Raises when the goal is not reached."""
        text = f"Goal: {self.goal}"
        if done_steps:
            text += "\n" + prompt.data("Already done", *(s.describe() for s in done_steps))
        if self.plan_first:
            text = self._plan(text)
        want_image, last = False, None
        while True:
            surface, elements, screen, picture = self._look()
            image = None
            if self.window and (want_image or not elements):
                image, text = surface.screenshot(), f"{text}\n{prompt.SCREENSHOT}".lstrip()
            want_image = False
            reply = self._ask(f"{text}\n{screen}", self.tier, image)
            try:
                if (screen, reply) == last:
                    raise prompt.BadReply("The screen did not change after these lines.")
                last = (screen, reply)
                decision = prompt.parse(reply, elements, picture if image else None)
            except prompt.BadReply as e:
                text = self._failed(str(e), f"No line was run. Try another way.\n{prompt.data('Error', str(e))}")
                continue

            text, failure = self._act(decision)
            if self.window_changes:
                last = None  # the same answer can be right once the window is back
            elif failure:
                text = self._failed(failure, text)
            elif decision.end == "done":
                if decision.message or any(r.ok for r in self.results):
                    return decision.message
                text = self._failed("Nothing was done. After done, write a message.")
            elif decision.end == "fail":
                text = self._failed(decision.message or "Claude sees no way.", "Try another way.")
            elif decision.end == "look":
                want_image = True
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

    def _ask(self, text: str, tier: str, image: bytes | None = None) -> str:
        if self.calls == MAX_CALLS:
            raise _GaveUp(f"Claude did not finish in {MAX_CALLS} calls.")
        control = self.executor.control
        control.checkpoint()
        model = self.status.model if tier in self.status.model else tier
        self._show(state="waiting", step="", model=model)
        self.calls += 1
        first = self.calls == 1
        start, reply = time.perf_counter(), None
        try:
            reply = self.agent.backend.ask(text, tier=tier, new=first, image=image, stop=control.is_stopped)
        finally:
            if self.agent.log:
                self.agent.log.event("claude", tier=tier, model=reply.model if reply else "", ok=bool(reply),
                                     image=bool(image), ms=round((time.perf_counter() - start) * 1000, 1))  # fmt: skip
        control.checkpoint()
        self._show(state="running", model=reply.model)
        return reply.text

    def _act(self, decision: prompt.Decision) -> tuple[str, str]:
        """Run the actions up to the first failure. Returns the report for Claude and the failure."""
        actions = decision.actions
        changes, self.window_changes = self.window_changes, 0
        for i, action in enumerate(actions):
            step = action.step
            self._show(step=step.describe(), step_number=self.status.step_number + 1)
            try:
                # The executor checks again right before it acts. After "open" only the executor can tell: many programs
                # show a small window first, and it follows them to the real one.
                started = i and actions[i - 1].step.action == "open_app"
                if not started and self._window_changed(step):
                    raise ActionFailed("Another window came to the front.")
                if step.action == "navigate":
                    self._check_site(step.text)
                self.agent.browser.loading()  # from the first call on, Chrome reports what the page asks for
                self.results.append(self.executor.run_step(step, action.element, "claude", self.window, action.onto))
            except (Stopped, Declined, Blocked):
                raise
            except FastcursorError as e:
                self.results.append(StepResult(step, False, str(e)))
                text = f"Line {i + 1} failed. Lines that worked: {i}. Lines skipped: {len(actions) - i - 1}."
                text += "\n" + prompt.data("Error", str(e))
                if self._window_changed(step):
                    self.window_changes = changes + 1
                    if self.window_changes > MAX_WINDOW_CHANGES:
                        raise _GaveUp("Other windows keep coming to the front.") from e
                    text += "\nThis was not your mistake. If the new window is the wrong one, switch back first."
                return text, str(e)
            self.window = self.agent.desktop.foreground() or self.window  # the step can have opened another one
        if decision.cut:
            return f"The first {len(actions)} lines worked. The rest was not run. Go on with the new list.", ""
        return "All lines worked. The goal is not marked as done yet.", ""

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
        _, _, screen, _ = self._look()
        self._ask(f"{text}\n{screen}\n{prompt.PLAN_REQUEST}", "opus")
        return prompt.PLAN_START

    def _show(self, **changes) -> None:
        for name, value in changes.items():
            setattr(self.status, name, value)
        self.status.calls_today = self.agent.usage.calls_today
        self.agent.ui.status(self.status)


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
