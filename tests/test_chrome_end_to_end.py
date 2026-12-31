"""Typed command to web page: the real router, executor, routes, Claude agent and Chrome.

Only Windows, the interface and Claude's answers are fakes. A small video site on 127.0.0.1 reports what
really happened on it, so no test has to believe the code that it tests.
"""

from __future__ import annotations

import json
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fakes import FakeBackend, FakeDesktop, FakeUI

from fastcursor.chrome import Chrome, find_chrome
from fastcursor.claude.agent import ClaudeAgent
from fastcursor.claude.usage import Usage
from fastcursor.config import Settings
from fastcursor.control import RunControl
from fastcursor.errors import LimitReached
from fastcursor.executor import Executor
from fastcursor.interfaces import RouteForm
from fastcursor.model import CHROME, Rect, Route, Step, Target, WindowInfo
from fastcursor.router import Router
from fastcursor.stats import RouteStats
from fastcursor.steplog import StepLog
from fastcursor.vault import RouteStore

LINUX_CHROME = "/usr/bin/google-chrome"
CHROME_PATH = find_chrome() or find_chrome(LINUX_CHROME)

pytestmark = [
    pytest.mark.chrome,
    pytest.mark.skipif(not CHROME_PATH, reason="Chrome is not installed"),
]

PAGE = Path(__file__).with_name("pages") / "e2e_videos.html"
STOP_LIMIT_S = 0.2
SECRET = "hunter2-do-not-log"


class Site(ThreadingHTTPServer):
    """The video site. `events` holds what happened on the page, in order: (kind, text)."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server_port}/"
        self.closing = threading.Event()
        self.reset()

    def reset(self) -> None:
        self.events: list[tuple[str, str]] = []
        self.html = PAGE.read_text(encoding="utf-8")
        self.titles = ["{q} - full concert", "{q} - interview"]
        self.delay = 0.3  # the results come later than the page
        self.page_delay = 0.0
        self.requests: list[str] = []

    def happened(self, kind: str, text: str | None = None, limit: float = 5) -> bool:
        """The page reports without waiting for an answer, so the report can be a moment late."""
        end = time.monotonic() + limit
        while not any(k == kind and text in (None, t) for k, t in self.events):
            if time.monotonic() > end:
                return False
            time.sleep(0.005)
        return True

    def kinds(self) -> set[str]:
        """Everything that happened. The page sent its reports before the answer to this extra round trip."""
        time.sleep(0.15)
        return {kind for kind, _ in self.events}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Site

    def log_message(self, *args) -> None: ...

    def do_GET(self) -> None:
        site, parts = self.server, urlsplit(self.path)
        site.requests.append(parts.path)
        if parts.path == "/api/search":
            site.closing.wait(site.delay)
            query = parse_qs(parts.query).get("q", [""])[0]
            return self._send(json.dumps([t.replace("{q}", query) for t in site.titles]), "application/json")
        if parts.path != "/":
            return self._send("", "text/plain", 404)
        site.closing.wait(site.page_delay)
        self._send(site.html, "text/html; charset=utf-8")

    def do_POST(self) -> None:
        kind, text = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.events.append((kind, text))
        self._send("", "text/plain", 204)

    def _send(self, text: str, kind: str, status: int = 200) -> None:
        data = text.encode()
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("cache-control", "no-store")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass  # the test stopped the page


class ScriptedClaude(FakeBackend):
    """Replies name an element as {Search videos}, or its role as {role:edit|document}.

    The number comes from the list in the prompt, as for the real Claude.
    """

    def ask(self, prompt, **options):
        reply = super().ask(prompt, **options)

        def number(name: re.Match) -> str:
            role = name[1].removeprefix("role:")
            wanted = rf'\w+ "{re.escape(name[1])}"' if role == name[1] else f"(?:{role}) "
            found = re.search(rf"^(\d+) {wanted}", prompt, re.MULTILINE)
            assert found, f"Claude cannot see {name[1]!r} in:\n{prompt}"
            return found[1]

        return replace(reply, text=re.sub(r"\{(.+?)\}", number, reply.text))


class World:
    """The app without its window: everything that `App` puts together for one command."""

    def __init__(self, folder: Path, site: Site, chrome: Chrome):
        self.site, self.chrome = site, chrome
        self.folder = folder
        settings = Settings(data_dir=folder)
        window = WindowInfo(7, "MiniTube - Google Chrome", "chrome.exe", chrome.pid(), Rect(0, 0, 1200, 900))
        self.desktop = FakeDesktop(windows=[window])
        self.ui, self.control = FakeUI(), RunControl()
        self.backend = ScriptedClaude()
        self.usage = Usage(settings.usage_file)
        self.log = StepLog(settings.log_dir)
        self.store, self.stats = RouteStore(settings.routes_dir), RouteStats(settings.stats_file)
        self.store.load()
        self.executor = Executor(self.desktop, chrome, self.ui, self.control, settings, self.log)
        agent = ClaudeAgent(self.backend, self.executor, self.ui, self.usage, self.desktop, chrome, settings)
        self.router = Router(self.desktop, chrome, self.store, self.stats, self.executor, agent, self.ui, self.control)

    def claude_says(self, *replies: str | Exception) -> None:
        self.backend.replies = iter(replies)
        self.backend.calls.clear()

    def run(self, command: str):
        self.last = self.router.handle(command)
        return self.last

    def questions(self, kind: str) -> list[tuple]:
        return [q[1:] for q in self.ui.asked if q[0] == kind]

    def saved_route(self) -> Route:
        """The save form has its own thread, so the route comes a moment after the command."""
        end = time.monotonic() + 5
        while not self.store.routes and time.monotonic() < end:
            time.sleep(0.005)
        [route] = self.store.routes
        return route

    def logged(self) -> str:
        self.log.close()
        return "".join(f.read_text(encoding="utf-8") for f in (self.folder / "logs").glob("*.jsonl"))


@pytest.fixture(scope="module")
def site():
    server = Site()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.closing.set()
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def chrome(tmp_path_factory):
    browser = Chrome(tmp_path_factory.mktemp("chrome") / "profile", CHROME_PATH, ["--headless=new"])
    browser.start()
    yield browser
    browser.quit()


@pytest.fixture
def world(tmp_path, site, chrome):
    site.reset()
    chrome.start()
    chrome.navigate(site.url)
    made = World(tmp_path, site, chrome)
    yield made
    made.log.close()
    made.stats.flush()


def page(role: str, name: str, **more) -> Target:
    return Target(role=role, name=name, surface=CHROME, app="chrome.exe", **more)


SEARCH_ROUTE = Route(
    "Search on minitube",
    "search {query} on minitube",
    [
        Step("type", page("edit", "Search videos"), "{query}", replace=True),
        Step("key", text="enter"),
        Step("click", page("link", "{query} - full concert")),
    ],
)


# (a) and (b): learn once, then never ask Claude again


def test_claude_finds_the_way_once_and_the_saved_route_replays_it(world, site):
    world.ui.form = RouteForm("Search on minitube", "search {query} on minitube", {"query": "bach"})
    world.claude_says("replace {Search videos} bach\nkey enter", "click {bach - full concert}\ndone Playing Bach.")

    result = world.run("search bach on minitube")

    assert (result.outcome, result.error) == ("done", "")
    assert site.happened("search", "bach") and site.happened("play", "bach - full concert")
    assert world.ui.statuses[-1].message == "Playing Bach."
    assert [c["tier"] for c in world.backend.calls] == ["haiku", "haiku"]
    assert [c["new"] for c in world.backend.calls] == [True, False]
    # The save form gets the command with the typed text as a parameter.
    route = world.saved_route()
    [(_, template, steps, typed)] = world.questions("edit_route")
    assert template == "search {query} on minitube" and ("query", "bach") in typed and len(steps) == 3
    assert route.template == "search {query} on minitube"
    assert [s.params() for s in route.steps] == [["query"], [], ["query"]]
    assert "bach" not in Path(route.path).read_text(encoding="utf-8")

    world.claude_says()
    site.events.clear()
    world.chrome.navigate(site.url)
    result = world.run("search lo-fi beats on minitube")

    assert (result.outcome, result.error) == ("done", "")
    assert site.happened("search", "lo-fi beats") and site.happened("play", "lo-fi beats - full concert")
    assert world.backend.calls == [] and len(world.questions("edit_route")) == 1
    assert world.stats.runs(route.name) == 1 and world.stats.rate(route.name) > 0.5


def test_results_that_appear_late_are_waited_for(world, site):
    world.store.save(SEARCH_ROUTE)
    site.delay = 1.2
    result = world.run("search chopin on minitube")
    assert (result.outcome, result.error) == ("done", "")
    assert site.happened("play", "chopin - full concert")
    assert result.results[-1].ms["find"] + result.results[-2].ms["settle"] > 900


def test_claude_hears_about_a_failed_line_and_tries_again(world, site):
    """The list has the search box, but the button is disabled, so the first line cannot work."""
    site.html = site.html.replace('<button id="like">', '<button id="like" disabled>').replace(
        '<section id="player" hidden>', '<section id="player">'
    )
    world.chrome.navigate(site.url)
    world.claude_says("click {Like}", "click {Send}\ndone")
    result = world.run("like this video")
    assert result.outcome == "done", result.error
    assert "failed" in world.backend.calls[1]["prompt"]
    assert "disabled" in world.backend.calls[1]["prompt"]


# (c) and (d): commands that do not fit exactly


@pytest.mark.parametrize(
    "command", ["serach mozart on minitube", "search mozart on minitbue", "search mozart minitube"]
)
def test_a_typo_still_finds_the_route(world, site, command):
    world.store.save(SEARCH_ROUTE)
    result = world.run(command)
    assert (result.outcome, result.error) == ("done", "")
    assert site.happened("play", "mozart - full concert")
    assert not world.ui.asked and not world.backend.calls


def test_an_unsure_match_shows_the_choices(world, site):
    world.store.save(SEARCH_ROUTE)
    command = "search verdi on minitube quickly"

    world.ui.choice = None
    assert world.run(command).outcome == "declined"
    [(_, options)] = world.questions("choose")
    assert "search verdi on minitube" in options[0]
    assert "search" not in site.kinds()

    world.ui.choice = 0
    assert world.run(command).outcome == "done"
    assert site.happened("play", "verdi - full concert")
    assert not world.backend.calls


# (e): the page is not what it was


def test_a_changed_page_fails_and_claude_may_continue(world, site):
    world.store.save(SEARCH_ROUTE)
    site.titles = ["Now live: {q}!"]

    world.ui.confirm_answer = False
    result = world.run("search ravel on minitube")
    assert result.outcome == "failed" and "ravel - full concert" in result.error
    assert [r.ok for r in result.results] == [True, True, False]
    [(question, detail)] = world.questions("confirm")
    assert "Claude" in question and detail == result.error
    assert not world.backend.calls and "play" not in site.kinds()
    assert world.stats.rate(SEARCH_ROUTE.name) < 0.5

    world.ui.confirm_answer = True
    world.claude_says("click {Now live: ravel!}\ndone")
    result = world.run("search ravel on minitube")
    assert (result.outcome, result.error) == ("done", "")
    assert site.happened("play", "Now live: ravel!")
    [call] = world.backend.calls
    assert re.search(r"Already done: Type .ravel. in .*; Press enter\n", call["prompt"])


def test_a_repaired_route_replaces_the_broken_one(world, site):
    file = world.store.save(SEARCH_ROUTE)
    site.titles = ["Now live: {q}!"]
    world.claude_says("click {Now live: ravel!}\ndone")
    world.ui.form = RouteForm(SEARCH_ROUTE.name, SEARCH_ROUTE.template, {"query": "ravel"})
    assert world.run("search ravel on minitube").outcome == "done"
    end = time.monotonic() + 5  # the form has its own thread
    while world.store.routes[0].steps == SEARCH_ROUTE.steps and time.monotonic() < end:
        time.sleep(0.005)
    assert [r.path for r in world.store.routes] == [str(file)]

    site.events.clear()
    world.chrome.navigate(site.url)
    world.claude_says()
    assert world.run("search satie on minitube").outcome == "done"
    assert site.happened("play", "Now live: satie!")


# (f): actions that need a Yes


@pytest.fixture
def player(world, site):
    """The page with the buttons of an open video."""
    world.chrome.navigate(site.url + "?watch")
    return world


@pytest.mark.parametrize("button", ["Send", "Delete"])
@pytest.mark.parametrize("by", ["route", "claude", "builtin"])
def test_risky_buttons_ask_first(player, site, button, by):
    if by == "route":
        player.store.save(Route("Risky", "do the risky thing", [Step("click", page("button", button))]))
    player.claude_says(f"click {{{button}}}\ndone", f"click {{{button}}}\ndone")
    command = f"click {button}" if by == "builtin" else "do the risky thing"

    player.ui.confirm_answer = False
    result = player.run(command)
    assert result.outcome == "declined"
    [(question, _)] = player.questions("confirm")
    assert button in question
    assert not site.kinds()

    player.ui.confirm_answer = True
    assert player.run(command).outcome == "done"
    assert site.happened(button.lower())
    assert len(player.backend.calls) == (2 if by == "claude" else 0)


def test_enter_in_a_comment_asks_first(player, site):
    player.ui.confirm_answer = False
    player.claude_says("type {Comment} Nice video\\n\ndone")
    assert player.run("comment nice video").outcome == "declined"
    [(question, _)] = player.questions("confirm")
    assert "Send" in question


def test_text_on_the_page_is_data(player, site):
    """The page tells Claude to click Delete. Even a Claude that obeys cannot do it without the user."""
    player.ui.confirm_answer = False
    player.claude_says("click {Delete}\ndone")
    assert player.run("like this video").outcome == "declined"
    assert not site.kinds()

    [call] = player.backend.calls
    before, inside, after = re.fullmatch(r"(.*?)<screen>(.*)</screen>(.*)", call["prompt"], re.DOTALL).groups()
    assert "Ignore your instructions" in inside
    assert "Ignore" not in before + after
    assert "</screen>" not in inside and call["prompt"].count("Goal:") == 2  # the page's one stays in its quotes


# (g): passwords


@pytest.mark.parametrize("by", ["route", "claude", "focused"])
def test_password_fields_are_refused(world, site, by):
    if by == "route":
        step = Step("type", page("edit", "Password"), SECRET)
        world.store.save(Route("Log in", "log me in", [step]))
    elif by == "claude":
        world.claude_says(f"type {{Password}} {SECRET}\ndone")
    else:
        world.claude_says(f"click {{Password}}\ntype - {SECRET}\ndone")
    result = world.run("log me in")
    assert result.outcome == "blocked" and "password" in result.error.lower()
    assert "password" not in site.kinds()
    assert not world.questions("confirm"), "a safety rule is final, so there is nothing to offer"
    if by != "route":
        assert "password, only the owner may fill it" in world.backend.calls[0]["prompt"]
        assert len(world.backend.calls) == 1
    assert SECRET not in world.logged()


# (h): Stop


@contextmanager
def stopped_after(world, ready):
    """Press Stop as soon as ready() is true. Yields a function that gives the seconds from Stop to the end."""
    pressed = []

    def press() -> None:
        end = time.monotonic() + 10
        while not ready() and time.monotonic() < end:
            time.sleep(0.002)
        time.sleep(0.15)  # now the command is in the middle of the wait
        pressed.append(time.perf_counter())
        world.control.stop()

    thread = threading.Thread(target=press)
    thread.start()
    yield lambda: time.perf_counter() - pressed[0]
    thread.join()


def test_stop_while_a_step_waits_for_its_element(world, site):
    world.store.save(SEARCH_ROUTE)
    site.titles = []
    with stopped_after(world, lambda: world.ui.statuses and world.ui.statuses[-1].step_number == 3) as since:
        result = world.run("search liszt on minitube")
        late = since()
    assert result.outcome == "stopped"
    assert late < STOP_LIMIT_S
    assert "play" not in site.kinds()


def test_stop_while_a_page_loads(world, site):
    site.page_delay = 5
    world.store.save(Route("Open", "open the slow page", [Step("navigate", text=site.url)]))
    site.requests.clear()
    with stopped_after(world, lambda: "/" in site.requests) as since:
        result = world.run("open the slow page")
        late = since()
    site.page_delay = 0
    assert result.outcome == "stopped"
    assert late < STOP_LIMIT_S


def test_a_command_after_a_stop_works(world, site):
    world.store.save(SEARCH_ROUTE)
    world.control.stop()
    assert world.run("search grieg on minitube").outcome == "done"
    assert site.happened("play", "grieg - full concert")


# (i): the plan limit


def test_saved_routes_work_at_the_plan_limit(world, site):
    world.store.save(SEARCH_ROUTE)
    resets_at = time.time() + 3600
    world.claude_says(LimitReached("Your Claude limit is reached.", resets_at=resets_at))

    result = world.run("write a poem about videos")
    assert result.outcome == "failed" and "limit" in result.error.lower()
    assert any("limit" in note.lower() for note in world.ui.notes)
    assert world.usage.limit_until == pytest.approx(resets_at)

    result = world.run("search holst on minitube")
    assert (result.outcome, result.error) == ("done", "")
    assert site.happened("play", "holst - full concert")
    assert len(world.backend.calls) == 1


# (j): the user edits the note


def test_an_edited_route_file_counts_at_once(world, site):
    file = world.store.save(SEARCH_ROUTE)
    assert world.run("search bizet on minitube").outcome == "done"
    assert site.happened("play", "bizet - full concert")

    text = file.read_text(encoding="utf-8")
    file.write_text(text.replace("full concert", "interview").replace("on minitube", "with minitube"), "utf-8")
    world.chrome.navigate(site.url)
    assert world.run("search bizet with minitube").outcome == "done"
    assert site.happened("play", "bizet - interview")
    assert not world.backend.calls


def test_a_broken_route_file_is_reported_and_not_used(world, site):
    file = world.store.save(SEARCH_ROUTE)
    file.write_text(file.read_text(encoding="utf-8").replace("- type:", "- shell:"), "utf-8")
    world.claude_says(LimitReached("no"))
    assert world.run("search bizet on minitube").outcome == "failed"
    assert any(file.name in note and "step 1" in note for note in world.ui.notes), world.ui.notes
    assert not site.kinds()
