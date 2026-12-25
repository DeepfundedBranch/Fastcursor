import sys
import threading
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from fakes import FakeBrowser, FakeDesktop, FakeUI, element

from fastcursor.control import RunControl
from fastcursor.errors import Blocked, LimitReached, RouteError, Stopped
from fastcursor.interfaces import RouteForm
from fastcursor.model import AppEntry, Route, RunResult, Step, StepResult, Target
from fastcursor.router import Router


class FakeExecutor:
    """Runs everything. `fail_at` is the index of a step that ends the run with `outcome`."""

    def __init__(self):
        self.runs, self.fail_at, self.outcome, self.raises = [], None, "failed", None

    def run(self, steps, params, source, on_step):
        if self.raises:
            raise self.raises
        filled = [s.fill(params) for s in steps]
        self.runs.append((source, filled))
        results = []
        for i, step in enumerate(filled):
            on_step(i, step)
            if i == self.fail_at:
                results.append(StepResult(step, False, "It did not work."))
                return RunResult(False, self.outcome, results, "It did not work.")
            results.append(StepResult(step, True))
        return RunResult(True, "done", results)


class FakeAgent:
    def __init__(self, *steps, error=None):
        self.steps, self.error, self.calls = steps, error, []
        self.usage = SimpleNamespace(calls_today=7)

    def run(self, goal, status, done_steps):
        self.calls.append((goal, list(done_steps)))
        if self.error:
            raise self.error
        status.model = "claude-test"
        return RunResult(True, "done", [StepResult(s, True) for s in self.steps])


class FakeStore:
    def __init__(self, routes):
        self.routes, self.errors, self.changed, self.saved = routes, {}, False, []

    def refresh(self):
        return self.changed

    def save(self, route):
        self.saved.append(route)
        return Path(f"{route.name}.md")


class FakeStats:
    def __init__(self):
        self.records = []

    def record(self, name, ok, seconds):
        assert seconds >= 0
        self.records.append((name, ok))

    def rate(self, name):
        return 0.5

    def runs(self, name):
        return 0


SEARCH = Route(
    "Search", "search {query} on youtube", [Step("navigate", text="https://youtube.com"), Step("type", text="{query}")]
)
MAIL = Route("Mail", "open work mail", [Step("key", text="ctrl+m")])


def wait_for_forms():
    for thread in threading.enumerate():
        if thread.name == "save-form":
            thread.join(5)
            assert not thread.is_alive()


@pytest.fixture
def make(monkeypatch):
    recording = ModuleType("fastcursor.recording")
    recording.calls = []

    def suggest_params(command, typed):
        recording.calls.append((command, typed))
        used = {f"p{i}": t for i, t in enumerate(typed) if t in command}
        for name, text in used.items():
            command = command.replace(text, f"{{{name}}}", 1)
        return command, used

    recording.suggest_params = suggest_params
    recording.build_route = lambda form, steps: Route(form.name, form.template, list(steps))
    monkeypatch.setitem(sys.modules, "fastcursor.recording", recording)
    monkeypatch.setattr("fastcursor.recording", recording, raising=False)

    def _make(agent=None, ui=None, routes=(SEARCH, MAIL), screen=None):
        desktop = FakeDesktop(screen, apps=[AppEntry("Notepad", "n")])
        calls = desktop.calls = []
        desktop.begin_command = lambda: calls.append("begin")
        desktop.end_command = lambda: calls.append("end")
        router = Router(
            desktop, FakeBrowser(), FakeStore(list(routes)), FakeStats(), FakeExecutor(), agent, ui or FakeUI(),
            RunControl(),
        )  # fmt: skip
        router.recording = recording
        return router

    return _make


def test_builtin_first(make):
    router = make(FakeAgent(), routes=[Route("Mine", "open notepad", [Step("key", text="a")])])
    result = router.handle("open notepad")
    assert result.ok
    assert router.executor.runs == [("builtin", [Step("open_app", text="Notepad")])]
    assert router.desktop.calls == ["begin", "end"]
    last = router.ui.statuses[-1]
    assert (last.state, last.goal, last.step, last.step_number, last.step_total) == (
        "done", "open notepad", "Open Notepad", 1, 1,
    )  # fmt: skip
    assert last.message and last.started > 0 and last.calls_today == 7
    assert router.ui.statuses[0].state == "running"
    assert router.stats.records == [] and router.ui.asked == [] and router.ui.notes == []


def test_braces_in_a_builtin_stay_as_they_are(make):
    router = make(screen=[element("button", "{x} {y}")])
    assert router.handle("type {query} {{a}}").ok
    assert router.executor.runs[-1][1][0].text == "{query} {{a}}"
    assert router.handle("click {x} {y}").ok
    assert router.executor.runs[-1][1][0].target.name == "{x} {y}"


def test_route_runs_with_its_values(make):
    router = make(FakeAgent())
    assert router.handle("Search Cats {a} & Dogs on YouTube").ok
    assert router.executor.runs == [
        ("route", [Step("navigate", text="https://youtube.com"), Step("type", text="Cats {a} & Dogs")])
    ]
    assert router.stats.records == [("Search", True)]
    assert router.agent.calls == [] and router.ui.asked == []


def test_a_template_sent_as_it_is_asks_for_the_value(make):
    router = make(FakeAgent())
    result = router.handle("search {query} on youtube")
    assert not result.ok and "{query}" in result.error
    assert router.executor.runs == [] and router.agent.calls == []


@pytest.mark.parametrize(("outcome", "counted"), [("failed", True), ("stopped", False), ("declined", False),
                                                  ("blocked", False)])  # fmt: skip
def test_only_real_failures_count(make, outcome, counted):
    router = make()
    router.executor.fail_at, router.executor.outcome = 0, outcome
    result = router.handle("open work mail")
    assert result.outcome == outcome
    assert router.stats.records == ([("Mail", False)] if counted else [])
    failed = outcome in ("failed", "blocked")
    assert router.ui.statuses[-1].state == ("failed" if failed else "stopped")
    assert router.ui.statuses[-1].message == "It did not work."
    assert router.ui.notes == (["It did not work."] if failed else [])
    assert router.ui.asked == []


def test_claude_can_continue_a_failed_route(make):
    ui = FakeUI(form=RouteForm("Search", SEARCH.template, {"p": "cats"}))
    old = Route("Search", SEARCH.template, SEARCH.steps, ["youtube {query}"], "/routes/Search.md")
    extra = Step("key", text="enter")
    router = make(FakeAgent(extra), ui, routes=[old])
    router.executor.fail_at = 1
    result = router.handle("search cats on youtube")
    first = Step("navigate", text="https://youtube.com")
    assert result.ok
    assert router.agent.calls == [("search cats on youtube", [first])]
    assert router.stats.records == [("Search", False)]
    wait_for_forms()
    kinds = [a[0] for a in ui.asked]
    assert kinds == ["confirm", "edit_route"]
    assert "It did not work." in ui.asked[0]
    # The repaired route replaces the old one.
    assert ui.asked[1][1:3] == ("Search", SEARCH.template) and ("query", "cats") in ui.asked[1][4]
    saved = router.store.saved[0]
    assert (saved.path, saved.aliases, saved.steps) == (old.path, old.aliases, [first, extra])


def test_claude_does_not_continue_without_a_yes(make):
    router = make(FakeAgent(), FakeUI(confirm=False))
    router.executor.fail_at = 0
    assert router.handle("open work mail").outcome == "failed"
    assert router.agent.calls == []


# Unsure

TWO = [
    Route("one", "play {song}", [Step("type", text="1{song}")]),
    Route("two", "play {tune}", [Step("key", text="b")]),
]


def test_asks_when_unsure(make):
    router = make(FakeAgent(), FakeUI(choice=1), routes=TWO)
    assert router.handle("play cats").ok
    kind, _, options = router.ui.asked[0]
    assert kind == "choose" and options == ["play cats", "play cats", "Ask Claude"]
    assert router.stats.records == [("two", True)]
    assert "waiting" in [s.state for s in router.ui.statuses]


def test_choice_of_claude_and_cancel(make):
    router = make(FakeAgent(), FakeUI(choice=2), routes=TWO)
    assert router.handle("play cats").ok
    assert router.agent.calls == [("play cats", [])]
    router = make(FakeAgent(), FakeUI(choice=None), routes=TWO)
    assert router.handle("play cats").outcome == "declined"
    assert router.agent.calls == [] and router.executor.runs == [] and router.ui.notes == []


def test_route_without_its_value_goes_to_claude(make):
    router = make(FakeAgent())
    router.handle("search on youtube")
    assert router.agent.calls == [("search on youtube", [])]
    assert router.executor.runs == []


# Claude


def test_think_goes_to_claude_unless_a_route_is_exact(make):
    router = make(FakeAgent(), routes=[Route("t", "think about {x}", [Step("key", text="a")]), *TWO])
    router.handle("Think  play cats")
    assert router.agent.calls == [("Think  play cats", [])]
    router.handle("think about cats")
    assert len(router.agent.calls) == 1 and router.stats.records == [("t", True)]


def test_claude_is_off(make):
    router = make()
    result = router.handle("do something else")
    assert result.outcome == "failed" and "Claude is off" in result.error
    assert router.ui.notes == [result.error]
    assert router.ui.statuses[-1].calls_today == 0


def test_offers_to_save_what_claude_did(make):
    steps = (
        Step("navigate", text="https://example.com/find?q=cats&hl=xx"),
        Step("type", Target("edit", "Note"), "secret note"),
        Step("key", text="enter"),
    )
    ui = FakeUI(form=RouteForm("My search", "find {p1}", {"p1": "cats"}))
    router = make(FakeAgent(*steps), ui)
    result = router.handle("think find cats")
    assert result.ok and result.steps == list(steps)
    wait_for_forms()
    assert router.recording.calls == [("find cats", ["secret note", "cats", "xx"])]
    _, name, template, shown, typed = ui.asked[0]
    assert (name, template) == ("find p1", "find {p1}")
    assert shown == [s.describe() for s in steps]
    assert typed == [("p1", "cats"), ("value1", "secret note")]
    assert router.store.saved[0].name == "My search"
    assert ui.notes == ["Saved My search.md."]
    assert ui.statuses[-1].state == "done" and ui.statuses[-1].model == "claude-test"


def test_no_offer_without_steps_or_without_a_form(make):
    router = make(FakeAgent())
    router.handle("what is this")
    wait_for_forms()
    assert router.ui.asked == []
    router = make(FakeAgent(Step("key", text="a")))
    assert router.handle("do it").ok
    wait_for_forms()
    assert router.store.saved == [] and router.ui.notes == []


def test_a_route_that_cannot_be_saved_does_not_change_the_result(make):
    router = make(FakeAgent(Step("key", text="a")), FakeUI(form=RouteForm("x", "x", {})))

    def save(route):
        raise RouteError("x.md could not be saved.")

    router.store.save = save
    assert router.handle("do it").ok
    wait_for_forms()
    assert router.ui.notes == ["x.md could not be saved."]


def test_an_open_form_does_not_block_the_next_command(make):
    router = make(FakeAgent(Step("key", text="a")))
    opened, close, shown = threading.Event(), threading.Event(), []

    def edit_route(name, *_):
        shown.append(name)
        opened.set()
        assert close.wait(5)
        return RouteForm(name, name, {})

    router.ui.edit_route = edit_route
    assert router.handle("do one").ok
    assert opened.wait(5)
    assert router.handle("copy").ok
    assert router.handle("do two").ok
    assert shown == ["do one"] and router.store.saved == []  # the second form waits for the first
    close.set()
    wait_for_forms()
    assert shown == ["do one", "do two"]
    assert [r.name for r in router.store.saved] == ["do one", "do two"]


@pytest.mark.parametrize(
    ("error", "outcome", "state"),
    [(LimitReached("The limit is reached."), "failed", "failed"), (Stopped("Stopped."), "stopped", "stopped"),
     (Blocked("No."), "blocked", "failed")],
)  # fmt: skip
def test_errors_become_results(make, error, outcome, state):
    router = make(FakeAgent(error=error))
    result = router.handle("do it")
    assert (result.ok, result.outcome, result.error) == (False, outcome, str(error))
    assert router.ui.statuses[-1].state == state and router.ui.statuses[-1].message == str(error)
    assert router.desktop.calls == ["begin", "end"]


def test_a_bug_does_not_leave_the_panel_running(make):
    router = make()
    router.executor.raises = KeyError("bug")
    with pytest.raises(KeyError):
        router.handle("copy")
    assert router.ui.statuses[-1].state == "failed" and router.desktop.calls == ["begin", "end"]


def test_empty_command(make):
    router = make(FakeAgent())
    assert router.handle("  ").outcome == "failed"
    assert router.agent.calls == []


def test_a_new_command_starts_after_a_stop(make):
    router = make()
    router.control.stop()
    assert router.handle("copy").ok and not router.control.stopped


def test_reports_a_route_file_that_broke(make):
    router = make()
    router.store.changed, router.store.errors = True, {"a.md": "the file is empty"}
    router.handle("open work mail")
    assert router.ui.notes == ["a.md: the file is empty"]


# Suggestions


@pytest.mark.parametrize(
    ("text", "labels"),
    [
        ("", []),
        ("open note", ["Open Notepad"]),
        ("volume up 8", ["Volume up 8"]),
        ("sea", ["search {query} on youtube"]),
        ("Search cats", ["search cats on youtube"]),
        ("search cats on you", ["search cats on youtube"]),
        ("search cats on youtube", ["search cats on youtube"]),
        ("serch {a} on youtbe", ["search {a} on youtube"]),
        ("open work", ["open work mail"]),
        ("type hello", []),
        ("zzz", []),
    ],
)
def test_suggest(make, text, labels):
    router = make()
    router.desktop.elements = router.desktop.windows = router.desktop.foreground = None  # must not be called
    assert router.suggest(text) == labels


def test_suggest_at_most_three(make):
    routes = [Route(f"r{i}", f"go to place {i}", [Step("key", text="a")]) for i in range(9)]
    assert len(make(routes=routes).suggest("go")) == 3
