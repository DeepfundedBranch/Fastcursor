"""Lets Claude reach a goal that no built-in command and no saved route covers.

Haiku starts. After two failures Sonnet takes over in the same conversation. When Sonnet fails
twice too, Opus writes one short plan and Sonnet carries it out. A command that starts with
"think" gets the plan first.
"""

from __future__ import annotations

import re
import time

from ..errors import Blocked, ClaudeUnavailable, Declined, FastcursorError, LimitReached, Stopped
from ..interfaces import UI, Backend, Browser, Desktop, Surface
from ..model import CHROME, Element, RunResult, Status, Step, StepResult
from . import prompt
from .usage import Usage

MAX_CALLS = 15
MAX_FAILURES = 2  # per model

_THINK = re.compile(r"think\b[\s:,.-]*", re.IGNORECASE)


class _GaveUp(FastcursorError):
    """Every model failed, or the command needed too many calls."""


class ClaudeAgent:
    """`executor` needs run_step, session, active and control (see executor.py)."""

    def __init__(self, backend: Backend, executor, ui: UI, usage: Usage, desktop: Desktop, browser: Browser):
        self.backend, self.executor, self.ui, self.usage = backend, executor, ui, usage
        self.desktop, self.browser = desktop, browser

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

    def run(self, done_steps: list[Step]) -> str:
        """Returns Claude's last message. Raises when the goal is not reached."""
        text = f"Goal: {prompt.clean(self.goal, 2000)}"
        if done_steps:
            text += "\nAlready done: " + "; ".join(prompt.clean(s.describe(), 100) for s in done_steps)
        if self.plan_first:
            text = self._plan(text)
        want_image, last = False, None
        while True:
            surface, elements, screen, picture = self._look()
            image = None
            if want_image or not elements:
                image, text = surface.screenshot(), f"{text}\n{prompt.SCREENSHOT}".lstrip()
            want_image = False
            reply = self._ask(f"{text}\n{screen}", self.tier, image)
            try:
                if (screen, reply) == last:
                    raise prompt.BadReply("The screen did not change after these lines. Try another way.")
                last = (screen, reply)
                decision = prompt.parse(reply, elements, picture if image else None)
            except prompt.BadReply as e:
                text = self._failed(str(e))
                continue

            text, failure = self._act(decision)
            if failure:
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
        surface = self.executor.active()
        elements = prompt.pick(surface.elements(), self.goal)
        window = self.agent.desktop.foreground()
        app, title, area, url = (window.app, window.title, window.rect, "") if window else ("", "", None, "")
        if surface.name == CHROME:  # its elements count from the corner of the page, not of the window
            title, area, url = self.agent.browser.title(), None, self.agent.browser.url()
        picture = prompt.Picture(title, app, surface.name, area)
        return surface, elements, prompt.screen(elements, app, title, url), picture

    def _ask(self, text: str, tier: str, image: bytes | None = None) -> str:
        if self.calls == MAX_CALLS:
            raise _GaveUp(f"Claude did not finish in {MAX_CALLS} calls.")
        control = self.executor.control
        control.checkpoint()
        model = self.status.model if tier in self.status.model else tier
        self._show(state="waiting", step="", model=model)
        self.calls += 1
        first = self.calls == 1
        reply = self.agent.backend.ask(text, tier=tier, new=first, image=image, stop=control.is_stopped)
        control.checkpoint()
        self._show(state="running", model=reply.model)
        return reply.text

    def _act(self, decision: prompt.Decision) -> tuple[str, str]:
        """Run the actions up to the first failure. Returns the report for Claude and the failure."""
        actions = decision.actions
        for i, action in enumerate(actions):
            self._show(step=action.step.describe(), step_number=self.status.step_number + 1)
            try:
                self.results.append(self.executor.run_step(action.step, element=action.element, source="claude"))
            except (Stopped, Declined, Blocked):
                raise
            except FastcursorError as e:
                self.results.append(StepResult(action.step, False, str(e)))
                failure = prompt.clean(str(e), 200)
                left = len(actions) - i - 1
                return f"Line {i + 1} failed: {failure}\nLines that worked: {i}. Lines skipped: {left}.", failure
        if decision.cut:
            return f"The first {len(actions)} lines worked. The rest was not run. Go on with the new list.", ""
        return "All lines worked. The goal is not marked as done yet.", ""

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
