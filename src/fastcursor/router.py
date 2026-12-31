"""One typed command from start to end: a built-in, else a saved route, else Claude."""

from __future__ import annotations

import re
import threading
import time
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit

from . import commands, matching, numbers, recording
from .control import RunControl
from .errors import Blocked, ClaudeUnavailable, Declined, FastcursorError, Stopped
from .interfaces import UI, Browser, Desktop
from .matching import RouteMatch
from .model import RunResult, Status, Step, fill, params_in
from .saving import AppsOnly, RouteSaver

if TYPE_CHECKING:
    from .claude.agent import ClaudeAgent
    from .executor import Executor
    from .stats import RouteStats
    from .vault import RouteStore

_THINK = re.compile(r"\s*think\b[\s:,.-]*", re.IGNORECASE)
_STATES = {"done": "done", "stopped": "stopped", "declined": "stopped"}  # every other outcome is a failure


class Router:
    def __init__(
        self,
        desktop: Desktop,
        browser: Browser | None,
        store: RouteStore,
        stats: RouteStats,
        executor: Executor,
        agent: ClaudeAgent | None,
        ui: UI,
        control: RunControl,
    ):
        self.desktop, self.browser, self.store, self.stats = desktop, browser, store, stats
        self.executor, self.agent, self.ui, self.control = executor, agent, ui, control
        self.saver = RouteSaver(ui, store, desktop)
        self.numbers = numbers.Numbers(desktop, executor, ui)
        self._status = Status()
        self._offer: tuple[list[Step], RouteMatch | None] | None = None  # what to save after this command
        self._last: tuple[str, list[Step], RouteMatch | None] | None = None  # what save_last() saves

    def handle(self, command: str, spoken: bool = False) -> RunResult:
        """Run one command. Everything that goes wrong on purpose is in the result and on the screen."""
        self.control.begin()
        self._status = Status(goal=command.strip(), started=time.monotonic())
        self._show("running")
        result = RunResult(False, "failed", error="Something unexpected went wrong.")
        self._offer = None
        try:
            self.desktop.begin_command()
            result = self._run(command)
        except FastcursorError as e:
            result = RunResult(False, _outcome(e), error=str(e))
        finally:  # also after a bug, or the panel would say "Running" for ever
            self.numbers.again()
            self.desktop.end_command()
            self._show(_STATES.get(result.outcome, "failed"), result.error or self._status.message or "Done.")
        if result.outcome in ("failed", "blocked"):
            self.ui.notify(result.error, error=True)
        if self._offer and result.ok:
            self._last = command, *self._offer
            if spoken:  # a form in front of the next spoken command is no help to someone without a keyboard
                self.ui.notify('To keep this, say "save this command". Then it works without Claude.')
            else:
                self.save_last()
        return result

    def dictate(self, text: str) -> None:
        """Type it into the focused field. The panel stays away, because this comes with every sentence."""
        self.control.begin()
        try:
            self.desktop.begin_command()
            self.executor.dictate(text)
        except Stopped:
            pass
        except FastcursorError as e:
            self.ui.notify(str(e), error=True)
        finally:
            self.desktop.end_command()

    def save_last(self) -> bool:
        """Show the form for the last command that Claude carried out. False when there is none."""
        last, self._last = self._last, None
        if last:
            # The form waits for the user, so it must not hold up the next command.
            threading.Thread(target=self._offer_save, args=last, name="save-form", daemon=True).start()
        return bool(last)

    def suggest(self, text: str) -> list[str]:
        """At most 3 commands for the command box while the user types. Reads only the apps and the routes."""
        text = " ".join(text.split())
        if not text:
            return []
        labels = []
        direct = commands.parse(text, AppsOnly(self.desktop))
        if direct and direct.steps[0].action != "type":
            labels.append(direct.label)
        routes = self.store.routes
        found = matching.match(text, routes, self.stats)
        fits = [found.sure] if found.sure else found.maybe
        labels += [_filled(m) for m in fits]
        others = [r for r in routes if all(r is not m.route for m in fits)]
        for route in sorted(others, key=lambda r: (-self.stats.rate(r.name), -self.stats.runs(r.name))):
            labels += filter(None, (_complete(t, text) for t in route.templates))
        return list(dict.fromkeys(labels))[:3]

    # The three ways to run a command

    def _run(self, command: str) -> RunResult:
        if not command.strip():
            raise FastcursorError("The command is empty.")
        if result := self._by_number(command):
            return result
        think = _THINK.match(command)
        if not think and (direct := commands.parse(command, self.desktop, self.browser, self.executor.check_front)):
            # Braces that the user typed are text, not parameters, so each one stands for itself.
            braces = {name: f"{{{name}}}" for step in direct.steps for name in step.params()}
            return self._execute(direct.steps, braces, "builtin")

        if self.store.refresh():
            for file, problem in self.store.errors.items():
                self.ui.notify(f"{file}: {problem}", error=True)
        found = matching.match(command, self.store.routes, self.stats)
        if found.sure and (not think or found.sure.score == 100):
            return self._run_route(command, found.sure)
        usable = [m for m in found.maybe if m.complete]
        if usable and not think:
            options = [_filled(m) for m in usable] + (["Ask Claude"] if self.agent else [])
            self._show("waiting")
            choice = self.ui.choose("Which one do you mean?", options)
            self._show("running")
            if choice is None:
                raise Declined("Cancelled.")
            if choice < len(usable):
                return self._run_route(command, usable[choice])
        return self._ask_claude(command, [])

    def _by_number(self, command: str) -> RunResult | None:
        """ "show numbers", "hide numbers" and "5"."""
        text = numbers.simple(command)
        if text in numbers.SHOW:
            count = self.numbers.show()
            if not count:
                self.numbers.hide()
                raise FastcursorError("Nothing that can be clicked was found in this window.")
            self._status.message = f"{numbers.HINT} {count}."
            return RunResult(True, "done")
        found = self.numbers.step(command)
        self.numbers.clear()
        if text in numbers.HIDE:
            self.numbers.hide()
            return RunResult(True, "done")
        if not found:
            return None
        step, element, window = found
        self._status.step_total = self._status.step_number = 1
        self._status.step = step.describe()
        self._show("running")
        return RunResult(True, "done", [self.executor.run_step(step, element, "builtin", window)])

    def _run_route(self, command: str, match: RouteMatch) -> RunResult:
        route = match.route
        for name, value in match.params.items():
            if value == f"{{{name}}}":  # a suggestion from the command box, sent as it was
                raise FastcursorError(f"Write your own text in place of {value}.")
        start = time.monotonic()
        result = self._execute(route.steps, match.params, "route")
        if result.outcome in ("done", "failed"):
            self.stats.record(route.name, result.ok, time.monotonic() - start)
        if result.outcome != "failed" or not self.agent:
            return result
        if self.agent.usage.limited():
            result.error += " Claude cannot continue, because the limit of your Claude plan is reached."
            return result
        self._show("waiting")
        if not self.ui.confirm(f'"{route.name}" stopped. May Claude continue from here?', result.error):
            return result
        return self._ask_claude(command, result.steps, match)

    def _ask_claude(self, command: str, done: list[Step], repaired: RouteMatch | None = None) -> RunResult:
        if not self.agent:
            raise ClaudeUnavailable("No built-in command or saved route fits, and Claude is off.")
        status = self._status
        status.step, status.step_number, status.step_total = "", 0, 0
        self._show("running")
        result = self.agent.run(command, status, done)
        if result.steps:
            self._offer = done + result.steps, repaired
        return result

    def _execute(self, steps: list[Step], params: dict[str, str], source: str) -> RunResult:
        self._status.step_total = len(steps)

        def on_step(index: int, step: Step) -> None:
            self._status.step, self._status.step_number = step.describe(), index + 1
            self._show("running")

        return self.executor.run(steps, params, source, on_step)

    def _show(self, state: str, message: str = "") -> None:
        self._status.state, self._status.message = state, message
        self._status.calls_today = self.agent.usage.calls_today if self.agent else 0
        self.ui.status(self._status)

    # Saving what Claude did

    def _offer_save(self, command: str, steps: list[Step], repaired: RouteMatch | None) -> None:
        command = _THINK.sub("", command.strip(), count=1)
        typed = list(dict.fromkeys(s.text.strip() for s in steps if s.action == "type" and s.text.strip()))
        if repaired:
            name, template, params = repaired.route.name, repaired.route.template, repaired.params
        else:
            # Claude often opens a search address at once, so its values count as typed too.
            addresses = [urlsplit(s.text).query for s in steps if s.action == "navigate"]
            values = [value for query in addresses for _, value in parse_qsl(query)]
            template, params = recording.suggest_params(command, typed + values)
            name = re.sub("[{}]", "", template)
        rest = [t for t in typed if t not in params.values()]
        pairs = [*params.items(), *((f"value{n}", t) for n, t in enumerate(rest, 1))]
        old = repaired.route if repaired else None
        self.saver.save(steps, name, template, pairs, old)


def _outcome(error: FastcursorError) -> str:
    for kind, outcome in ((Stopped, "stopped"), (Declined, "declined"), (Blocked, "blocked")):
        if isinstance(error, kind):
            return outcome
    return "failed"


def _filled(match: RouteMatch) -> str:
    """The template with the values that are known."""
    template = match.route.template
    return fill(template, {name: f"{{{name}}}" for name in params_in(template)} | match.params)


def _complete(template: str, text: str) -> str | None:
    """What the template makes of a command that is not finished: "search cats on you" -> "search cats on youtube"."""
    names = params_in(template)
    start, _, end = template.partition(f"{{{names[0]}}}") if names else (template, "", "")
    if start.casefold().startswith(text.casefold()):
        return template
    if not names or not start.strip() or not text.casefold().startswith(start.casefold()):
        return None
    value = text[len(start) :]
    overlap = next(i for i in range(len(value) + 1) if end.casefold().startswith(value[i:].casefold()))
    return start + value[:overlap] + end
