import threading
import time
from dataclasses import replace
from unittest.mock import Mock

import pytest
from fakes import FakeBrowser, FakeDesktop, FakeUI, element

from fastcursor.config import Settings
from fastcursor.control import RunControl
from fastcursor.errors import (
    ActionFailed,
    Blocked,
    Declined,
    NeedsHigherRights,
    NotAnswering,
    ProtectedApp,
    Stopped,
    TargetNotFound,
)
from fastcursor.executor import Executor
from fastcursor.model import CHROME, WINDOWS, AppEntry, Mark, Rect, Step, Target, WindowInfo

NOTEPAD = WindowInfo(1, "Untitled - Notepad", "notepad.exe", 1001, Rect(0, 0, 800, 600))
WORD = WindowInfo(2, "Report - Word", "winword.exe", 1002)
CHROME_WINDOW = WindowInfo(3, "Example - Google Chrome", "chrome.exe", 4242)
OK, SEND = Target("button", "OK"), Target("button", "Send")


class Log:
    def __init__(self):
        self.entries = []

    def write(self, source, result):
        self.entries.append((source, result))

    def event(self, name, **data):
        self.entries.append((name, data))


class Rig:
    """An executor with fakes around it."""

    def __init__(self, tmp_path, screen=(), page=(), windows=None, apps=(), confirm=True, limit=120):
        self.desktop = FakeDesktop(list(screen), windows or [NOTEPAD], list(apps))
        self.browser = FakeBrowser(list(page))
        self.ui, self.control, self.log = FakeUI(confirm), RunControl(), Log()
        self.settings = Settings(tmp_path, settle_limit_ms=limit, games=frozenset({"cs2.exe"}))
        self.executor = Executor(self.desktop, self.browser, self.ui, self.control, self.settings, self.log)

    def step(self, action, target=None, text="", element=None, source="route", window=None, **kw):
        return self.executor.run_step(Step(action, target, text, **kw), element, source, window)

    def later(self, seconds, action):
        threading.Timer(seconds, action).start()

    @property
    def actions(self):
        """What happened, without the window changes."""
        return [entry for entry in self.desktop.log + self.browser.log if entry[0] != "activate"]


@pytest.fixture
def make(tmp_path):
    return lambda **kw: Rig(tmp_path, **kw)


# Which surface


def test_active_is_the_browser_only_when_its_window_is_in_front(make):
    rig = make(windows=[CHROME_WINDOW, NOTEPAD])
    assert rig.executor.active() is rig.browser
    rig.desktop.activate(NOTEPAD)
    assert rig.executor.active() is rig.desktop
    rig.desktop.activate(CHROME_WINDOW)
    rig.browser.connected = False
    assert rig.executor.active() is rig.desktop


def test_keys_go_to_the_active_surface_or_the_named_one(make):
    rig = make(windows=[CHROME_WINDOW, NOTEPAD])
    rig.step("key", text="ctrl+c")
    assert rig.browser.log == [("key", "ctrl+c")]
    rig.step("key", text="ctrl+v", surface=WINDOWS)
    assert ("key", "ctrl+v") in rig.desktop.log


def test_chrome_step_starts_chrome_and_brings_it_to_the_front(make):
    rig = make(windows=[NOTEPAD, CHROME_WINDOW], page=[element("link", "News", surface=CHROME)])
    rig.browser.connected = False
    rig.step("click", Target("link", "News", surface=CHROME))
    assert rig.browser.connected
    assert rig.desktop.foreground() == CHROME_WINDOW
    assert rig.browser.log == [("click", "News", "left", 1)]


def test_chrome_shortcut_falls_back_to_real_keys_only_with_chrome_in_front(make):
    rig = make(windows=[CHROME_WINDOW])
    rig.browser.press = lambda keys: None
    rig.step("key", text="ctrl+t")
    assert rig.desktop.log == [("key", "ctrl+t")]

    rig = make()  # Chrome has no window here
    rig.browser.press = lambda keys: None
    with pytest.raises(ActionFailed):
        rig.step("key", text="ctrl+t", surface=CHROME)
    assert rig.desktop.log == []


def test_no_browser(make):
    rig = make(screen=[element("button", "OK")])
    executor = Executor(rig.desktop, None, rig.ui, rig.control, rig.settings, rig.log)
    executor.run_step(Step("click", OK))
    with pytest.raises(ActionFailed, match="Chrome"):
        executor.run_step(Step("navigate", text="https://example.com"))


def test_text_does_not_go_to_our_own_window(make, monkeypatch):
    monkeypatch.setattr("os.getpid", lambda: 77)
    box = WindowInfo(9, "fastcursor", "pythonw.exe", 77)
    rig = make(windows=[box, NOTEPAD])
    rig.later(0.03, lambda: rig.desktop.window_list.remove(box))
    rig.step("type", text="hello")
    assert rig.desktop.log == [("type", "", "hello", False)]
    rig.desktop.window_list.insert(0, box)
    with pytest.raises(ActionFailed, match="No other program"):
        rig.step("type", text="hello")


# Guards


def test_nothing_happens_next_to_a_protected_game(make):
    rig = make(screen=[element("button", "OK")])
    rig.desktop.processes.add("cs2.exe")
    with pytest.raises(ProtectedApp, match="cs2.exe"):
        rig.step("click", OK)
    rig.desktop.processes.clear()
    rig.desktop.d3d_fullscreen = True
    with pytest.raises(ProtectedApp):
        rig.step("click", OK)
    rig.desktop.d3d_fullscreen = False
    rig.desktop.window_list = [WindowInfo(5, "Counter-Strike 2", "cs2.exe")]
    with pytest.raises(ProtectedApp):
        rig.step("click", OK)
    assert rig.actions == []


def test_a_dictation_has_the_same_guards_but_no_pause_by_the_mouse(make, monkeypatch):
    rig = make(screen=[element("edit", "Text", focused=True)])
    monkeypatch.setattr(rig.desktop, "user_moved_pointer", lambda threshold: True)
    rig.executor.dictate("Dear Sam, new line. Bye.")
    assert len(rig.actions) == 3 and not rig.control.paused
    assert {source for source, _ in rig.log.entries} == {"dictation"}
    rig.desktop.processes.add("cs2.exe")
    with pytest.raises(ProtectedApp):
        rig.executor.dictate("Hello.")
    rig.desktop.processes.clear()
    rig.desktop.screen = [element("edit", "Password", focused=True, password=True)]
    with pytest.raises(Blocked, match="password"):
        rig.executor.dictate("Hello.")
    rig.desktop.screen = []
    with pytest.raises(ActionFailed, match="no text field"):
        rig.executor.dictate("Hello.")
    assert len(rig.actions) == 3


def test_anti_cheat_software_may_run_but_its_windows_are_left_alone(make):
    rig = make(screen=[element("button", "OK")])
    rig.desktop.processes |= {"vgc.exe", "vgtray.exe", "faceitservice.exe", "beservice.exe", "riotclientservices.exe"}
    rig.step("click", OK)
    assert len(rig.actions) == 1
    rig.desktop.window_list = [WindowInfo(5, "Vanguard", "vgtray.exe")]
    with pytest.raises(ProtectedApp, match="anti-cheat"):
        rig.step("click", OK)
    with pytest.raises(ProtectedApp, match="anti-cheat"):
        rig.step("window", text="close")
    assert len(rig.actions) == 1


def test_check_front(make, monkeypatch):
    monkeypatch.setattr("os.getpid", lambda: 77)
    box = WindowInfo(9, "fastcursor", "pythonw.exe", 77)
    rig = make(windows=[box, NOTEPAD])
    rig.later(0.03, lambda: rig.desktop.window_list.remove(box))
    assert rig.executor.check_front() == NOTEPAD  # waits until the command box has closed
    rig.desktop.window_list = [box]
    assert rig.executor.check_front() is None
    rig.control.stop()
    with pytest.raises(Stopped):
        rig.executor.check_front()


@pytest.mark.parametrize(
    "prepare, error",
    [
        (lambda d: d.processes.add("cs2.exe"), ProtectedApp),
        (lambda d: setattr(d, "d3d_fullscreen", True), ProtectedApp),
        (lambda d: d.window_list.insert(0, WindowInfo(5, "Counter-Strike 2", "cs2.exe")), ProtectedApp),
        (lambda d: setattr(d, "blocked", "It runs as administrator."), NeedsHigherRights),
        (lambda d: (d.window_list.clear(), d.processes.add("cs2.exe")), ProtectedApp),
    ],
)
def test_check_front_refuses_games_and_higher_rights(make, prepare, error):
    rig = make()
    prepare(rig.desktop)
    with pytest.raises(error):
        rig.executor.check_front()


def test_window_with_higher_rights(make):
    rig = make(screen=[element("button", "OK")])
    rig.desktop.blocked = "Task Manager runs as administrator."
    with pytest.raises(NeedsHigherRights, match="administrator"):
        rig.step("click", OK)
    assert rig.actions == []


def test_rights_are_checked_when_the_window_gets_the_focus_back(make):
    rig = make()
    rig.desktop.blocked = "Higher rights."
    front = iter([None, NOTEPAD, NOTEPAD])
    rig.desktop.foreground = lambda: next(front)
    with pytest.raises(NeedsHigherRights):
        rig.step("type", text="hello")
    assert rig.actions == []


def test_a_window_is_checked_before_it_comes_to_the_front(make):
    rig = make(windows=[NOTEPAD, WORD])
    rig.desktop.blocked_reason = lambda window: "Higher rights." if window == WORD else None
    with pytest.raises(NeedsHigherRights):
        rig.step("switch_window", text="word")
    assert rig.desktop.log == []


# Finding


def test_waits_for_an_element_that_appears_late(make):
    rig = make(limit=1000)
    rig.later(0.05, lambda: rig.desktop.screen.append(element("button", "OK")))
    result = rig.step("click", OK)
    assert rig.actions == [("click", "OK", "left", 1)]
    assert 40 <= result.ms["find"] < 500


def test_gives_up_after_the_limit(make):
    rig = make()
    with pytest.raises(TargetNotFound, match='button "OK" is not on the screen'):
        rig.step("click", OK)


def test_waits_until_the_element_is_enabled(make):
    button = element("button", "OK", enabled=False)
    rig = make(screen=[button])
    with pytest.raises(ActionFailed, match="disabled"):
        rig.step("click", OK)
    rig.later(0.03, lambda: setattr(button, "enabled", True))
    rig.step("click", OK)
    assert len(rig.actions) == 1


def test_wait_for_has_a_longer_limit(make):
    rig = make(limit=20)
    rig.later(0.1, lambda: rig.desktop.screen.append(element("text", "Finished")))
    assert rig.step("wait_for", Target("text", "Finished")).method == "found"
    assert rig.actions == []


def test_element_from_claude_is_read_again(make):
    button = element("button", "OK")
    rig = make(screen=[button])
    result = rig.step("click", element=button, source="claude")
    assert result.step.target.name == "OK"  # so that the step can be saved
    rig.desktop.screen.clear()
    with pytest.raises(TargetNotFound, match="gone"):
        rig.step("click", element=button, source="claude")
    assert len(rig.actions) == 1


@pytest.mark.parametrize(
    "role, now",
    [
        ("listitem", {"name": "Bob"}),  # rows that scroll reuse the same elements
        ("button", {"name": "Unmute"}),
        ("button", {"role": "edit"}),
        ("checkbox", {"value": "checked"}),
    ],
)
def test_an_element_that_is_another_one_now(make, role, now):
    chosen = element(role, "Mute")
    rig = make(screen=[chosen])
    rig.desktop.refresh = lambda e: replace(chosen, **now)
    with pytest.raises(TargetNotFound, match="has changed"):
        rig.step("click", element=chosen, source="claude")
    rig.desktop.refresh = lambda e: replace(chosen, name="&mute ", rect=Rect(5, 5, 9, 9))
    rig.step("click", element=chosen, source="claude")
    assert len(rig.actions) == 1


def test_an_element_that_changes_during_the_question(make):
    send = element("button", "Send")
    rig = make(screen=[send])
    during_question(rig, lambda: setattr(rig.desktop, "refresh", lambda e: replace(send, name="Send to all")))
    with pytest.raises(TargetNotFound, match="has changed"):
        rig.step("click", SEND)
    assert rig.actions == []


def busy(function, times):
    """The same function of a program that does not answer the first times."""
    left = iter(range(times))

    def ask(*args):
        if next(left, None) is not None:
            raise NotAnswering("The window does not answer.")
        return function(*args)

    return ask


@pytest.mark.parametrize("name, step", [("find", ("wait_for", OK)), ("find", ("click", OK)),
                                        ("focused", ("type", None, "hi")), ("focused", ("key", None, "enter")),
                                        ("elements", ("click", Target(point=(0.5, 0.5))))])  # fmt: skip
def test_a_program_that_does_not_answer_for_a_moment(make, name, step):
    rig = make(screen=[element("button", "OK", focused=True)])
    real = getattr(rig.desktop, name)
    setattr(rig.desktop, name, busy(real, 2))
    assert rig.step(*step).ok
    setattr(rig.desktop, name, busy(real, 10_000))
    rig.executor._limit = 50
    if step[0] != "wait_for":
        with pytest.raises(NotAnswering):
            rig.step(*step)


def test_a_wait_looks_often_and_ends_quickly_after_stop(make):
    rig = make(limit=300)
    rig.desktop.find = Mock(return_value=None)
    with pytest.raises(TargetNotFound):
        rig.step("click", OK)
    assert rig.desktop.find.call_count > 15
    rig.later(0.05, rig.control.stop)
    start = time.monotonic()
    with pytest.raises(Stopped):
        rig.step("wait_for", OK)
    assert time.monotonic() - start < 0.2


def test_bare_point(make):
    rig = make()
    target = Target("pane", window="Notepad", app="notepad.exe", point=(0.5, 0.25))
    rig.step("click", target, button="right")
    rig.step("type", target, "hi")
    assert rig.actions == [("click_point", (0.5, 0.25), "right", 1), ("click_point", (0.5, 0.25), "left", 1),
                           ("type", "", "hi", False)]  # fmt: skip


def test_bare_point_on_a_risky_button_asks(make):
    send = element("button", "Send", rect=Rect(390, 140, 410, 160))
    rig = make(screen=[send, element("button", "Delete", rect=Rect(0, 0, 10, 10))])
    rig.step("click", Target(point=(0.5, 0.25)))
    assert [q[1] for q in rig.ui.asked] == ['Send? Click button "Send" in Notepad.']
    rig.step("click", Target(point=(0.9, 0.9)))
    assert len(rig.ui.asked) == 1


def test_typing_at_a_bare_point_checks_the_click_first(make):
    send = element("button", "Send", rect=Rect(390, 140, 410, 160))
    rig = make(screen=[send], confirm=False)
    with pytest.raises(Declined):
        rig.step("type", Target(point=(0.5, 0.25)), "hello")
    assert [q[1] for q in rig.ui.asked] == ['Send? Click button "Send" in Notepad.']
    assert rig.actions == []


def test_typing_into_a_known_element_does_not_click_a_point(make):
    field = element("edit", "", rect=Rect(390, 140, 410, 160))
    rig = make(screen=[field])
    rig.step("type", Target("edit", point=(0.5, 0.25)), "hello", element=field)
    assert rig.actions == [("type", "", "hello", False)]


@pytest.mark.parametrize("source, asked", [("claude", 1), ("route", 0)])
def test_a_button_without_a_name(make, source, asked):
    button = element("button", "", rect=Rect(0, 0, 100, 40))
    rig = make(screen=[button, element("text", "Delete", rect=Rect(200, 0, 240, 20))])
    rig.step("click", element=button, source=source)
    assert len(rig.ui.asked) == asked
    rig.desktop.screen[1].rect = Rect(30, 10, 60, 30)
    rig.step("click", element=button, source=source)
    assert rig.ui.asked[-1][1] == 'Delete? Click text "Delete" in Notepad.'


def test_a_letter_in_an_open_menu(make):
    copy, delete = element("menuitem", "Copy", focused=True), element("menuitem", "Delete")
    rig = make(screen=[copy, delete])
    rig.step("key", text="c")
    assert rig.ui.asked == []
    rig.step("key", text="d")
    assert [q[1] for q in rig.ui.asked] == ['Delete? Press d on menuitem "Delete" in Notepad.']


def test_claude_asks_before_a_point_that_nothing_describes(make):
    known = element("checkbox", "Wrap", rect=Rect(390, 140, 410, 160))
    rig = make(screen=[known])
    rig.step("click", Target(point=(0.5, 0.25)), source="claude")
    assert rig.ui.asked == []
    rig.step("click", Target(point=(0.9, 0.9)), source="claude")
    assert [q[1] for q in rig.ui.asked] == ["Unknown target? Click a point in Notepad."]


def draw(rig, text="line 25 50, 75 50", source="claude", **kw):
    surface = kw.pop("surface", WINDOWS)
    return rig.step("draw", Target(window="Notepad", app="notepad.exe", point=(0.25, 0.5), surface=surface), text,
                    source=source, **kw)  # fmt: skip


def test_a_stroke_asks_once_for_the_window(make):
    rig = make()
    draw(rig)
    assert [q[1] for q in rig.ui.asked] == ["Unknown target? Draw a line in Notepad."]
    rig.ui.asked.clear()
    with rig.executor.session():
        for _ in range(3):
            rig.executor.allow_points(NOTEPAD)
            draw(rig)
            rig.step("click", Target(point=(0.9, 0.9)), source="claude")
            rig.step("key", text="enter", source="claude")
    [question] = rig.ui.asked
    assert question[1] == f'Allow Claude to draw and click in "{NOTEPAD.title}" for this command?'
    assert rig.actions[0] == ("stroke", (200, 300), (600, 300)) and len(rig.actions) == 10
    draw(rig)  # the next command
    assert len(rig.ui.asked) == 2


def test_no_to_drawing(make):
    rig = make(confirm=False)
    with rig.executor.session(), pytest.raises(Declined):
        rig.executor.allow_points(NOTEPAD)
    with pytest.raises(Declined):
        draw(rig)
    assert rig.actions == []


def test_known_risks_ask_also_in_a_window_for_drawing(make):
    delete = element("button", "Delete", rect=Rect(590, 290, 610, 310))
    rig = make(screen=[element("pane", "Canvas", rect=Rect(0, 0, 800, 600)), delete])
    with rig.executor.session():
        rig.executor.allow_points(NOTEPAD)
        rig.step("click", Target(point=(0.75, 0.5)), source="claude")
        draw(rig)  # the button goes up over Delete
    assert [q[1] for q in rig.ui.asked[1:]] == [
        'Delete? Click button "Delete" in Notepad.',
        "Delete? Draw a line in Notepad.",
    ]
    with pytest.raises(ActionFailed, match='begins on button "Delete". Use drag'):
        draw(rig, "curve 75 50, 10 10, 20 20")


def test_a_saved_drawing_does_not_ask(make):
    rig = make()
    draw(rig, source="route")
    assert rig.ui.asked == [] and rig.actions == [("stroke", (200, 300), (600, 300))]
    for wrong in ("circle 1 1", "line 1 1", "line 1 1, 300 1"):
        with pytest.raises(ActionFailed, match="not a line that can be drawn"):
            draw(rig, wrong)


def test_a_stroke_on_a_page(make):
    chrome = WindowInfo(5, "Page - Chrome", "chrome.exe", 4242, Rect(0, 0, 900, 700))
    rig = make(windows=[chrome])
    draw(rig, surface=CHROME)
    assert rig.actions[0][0] == "stroke" and rig.actions[0][1:] == ((1200, 400), (1600, 400))
    assert ("catch_up",) in rig.actions


def test_a_paused_stroke_starts_again(make):
    rig = make()
    pause = iter([rig.control.pause])
    rig.desktop.on_move = lambda: next(pause, lambda: None)()
    rig.later(0.1, rig.control.resume)
    draw(rig, source="route")
    assert rig.actions == [("stroke", (200, 300), (600, 300))]


# Marks


def test_marks_are_on_the_screen_until_the_next_action(make):
    button = element("button", "Save", rect=Rect(10, 20, 110, 50))
    rig = make(screen=[button])
    note, circle, area = Mark("note", "Read this"), Mark("circle", "Here"), Mark("highlight")
    rig.executor.mark(note)
    rig.executor.mark(circle, button)
    rig.executor.mark(area, area=(0.25, 0.5, 0.5, 0.75))
    assert rig.ui.marks == [note, replace(circle, rect=button.rect), replace(area, rect=Rect(200, 300, 400, 450))]
    assert rig.ui.asked == [] and rig.actions == []
    rig.step("key", text="a")
    assert rig.ui.marks == [note]
    assert [e[1]["kind"] for e in rig.log.entries if e[0] == "mark"] == ["note", "circle", "highlight"]


def test_a_mark_on_a_page(make):
    link = element("link", "More", rect=Rect(80, 60, 160, 120))
    rig = make(page=[link], windows=[WindowInfo(5, "Page - Chrome", "chrome.exe", 4242, Rect(0, 0, 900, 700))])
    rig.executor.mark(Mark("circle"), link)
    assert rig.ui.marks == [Mark("circle", rect=Rect(1080, 160, 1160, 220))]


def test_marks_that_are_not_possible(make):
    gone, empty = element("button", "Gone"), element("button", "Empty", rect=Rect(5, 5, 5, 5))
    rig = make(screen=[empty])
    with pytest.raises(TargetNotFound):
        rig.executor.mark(Mark("circle"), gone)
    with pytest.raises(ActionFailed, match="no place"):
        rig.executor.mark(Mark("circle"), empty)
    rig.desktop.d3d_fullscreen = True
    with pytest.raises(ProtectedApp):
        rig.executor.mark(Mark("note", "Hi"))
    assert rig.ui.marks == []


def test_click_without_a_target(make):
    with pytest.raises(ActionFailed, match="target"):
        make().step("click")


# Windows


def test_brings_the_window_of_the_target_to_the_front(make):
    rig = make(windows=[NOTEPAD, WORD], screen=[element("button", "OK")])
    rig.step("click", Target("button", "OK", window="Other name - Word", app="winword.exe"))
    assert rig.desktop.log == [("activate", "Report - Word"), ("click", "OK", "left", 1)]


def test_stays_in_the_right_app_unless_another_title_is_exact(make):
    second = WindowInfo(4, "Notes - Notepad", "notepad.exe")
    rig = make(windows=[NOTEPAD, second], screen=[element("button", "OK")])
    rig.step("click", Target("button", "OK", window="Old name - Notepad", app="notepad.exe"))
    assert rig.desktop.foreground() == NOTEPAD
    rig.step("click", Target("button", "OK", window="Notes - Notepad", app="notepad.exe"))
    assert rig.desktop.foreground() == second


def test_never_clicks_the_same_name_in_another_app(make):
    rig = make(screen=[element("button", "OK")])
    with pytest.raises(TargetNotFound):
        rig.step("click", Target("button", "OK", window="Report - Word", app="winword.exe"))
    assert rig.actions == []


def test_store_apps_are_known_by_their_title(make):
    calculator = WindowInfo(6, "Calculator", "applicationframehost.exe")
    rig = make(windows=[NOTEPAD, calculator], screen=[element("button", "Seven")])
    rig.step("click", Target("button", "Seven", window="Calculator", app="calculatorapp.exe"))
    assert rig.desktop.foreground() == calculator


def test_switch_window(make):
    rig = make(windows=[NOTEPAD, WORD, WindowInfo(4, "Inbox - me@example.com - Outlook", "olk.exe")])
    for name, title in (("outlook", "Inbox"), ("winword", "Report"), ("notepda", "Untitled"), ("Report - Word", "Rep")):
        rig.step("switch_window", text=name)
        assert rig.desktop.foreground().title.startswith(title)
    with pytest.raises(TargetNotFound):
        rig.step("switch_window", text="spotify")
    rig.desktop.activate = lambda window: False
    with pytest.raises(ActionFailed, match="front"):
        rig.step("switch_window", text="outlook")


def test_window_with_an_open_dialog_counts_as_in_front(make):
    dialog = WindowInfo(7, "Save As", "notepad.exe", 1001)
    rig = make(windows=[WORD, NOTEPAD])
    rig.desktop.activate = lambda window: rig.desktop.window_list.insert(0, dialog) or True
    assert rig.step("switch_window", text="notepad").ok


def test_window_commands(make):
    rig = make()
    rig.step("window", text="maximize")
    assert rig.actions == [("window", "Untitled - Notepad", "maximize")]
    rig.desktop.window_command = lambda window, command: False
    with pytest.raises(ActionFailed):
        rig.step("window", text="close")


# Apps and addresses


def test_open_app_by_exact_name_prefix_and_typo(make):
    apps = [AppEntry(n, n) for n in ("Word Viewer Tool", "Notepad++", "Notepad", "WordPad", "Spotify")]
    rig = make(apps=apps)
    for name in ("notepad", "word", "spotfy"):
        rig.step("open_app", text=name)
    assert [e[1] for e in rig.actions] == ["Notepad", "WordPad", "Spotify"]
    with pytest.raises(TargetNotFound, match="no app"):
        rig.step("open_app", text="photoshop")


def test_open_app_waits_for_its_window(make):
    rig = make(apps=[AppEntry("Paint", "p")])
    paint = WindowInfo(8, "Untitled - Paint", "mspaint.exe")
    rig.desktop.launch = lambda app: rig.later(0.05, lambda: rig.desktop.window_list.append(paint))
    rig.step("open_app", text="paint")
    assert rig.desktop.foreground() == paint


def test_open_app_ignores_the_window_that_gets_the_focus_back(make):
    box = WindowInfo(9, "fastcursor", "pythonw.exe", 77)
    rig = make(apps=[AppEntry("Paint", "p")], windows=[box, NOTEPAD])
    paint = WindowInfo(8, "Untitled - Paint", "mspaint.exe")
    rig.desktop.windows = lambda: [w for w in rig.desktop.window_list if w is not box]

    def launch(app):
        rig.desktop.window_list.remove(box)
        rig.later(0.05, lambda: rig.desktop.window_list.insert(0, paint))

    rig.desktop.launch = launch
    rig.step("open_app", text="paint")
    assert rig.desktop.foreground() == paint


@pytest.mark.parametrize("windows", [[NOTEPAD, WORD], [WORD, NOTEPAD]])
def test_open_app_that_is_open_already(make, windows):
    rig = make(apps=[AppEntry("Notepad", "n")], windows=list(windows), limit=2000)
    rig.desktop.launch = lambda app: None
    start = time.monotonic()
    rig.step("open_app", text="notepad")
    assert rig.desktop.foreground() == NOTEPAD and time.monotonic() - start < 1


def test_open_app_that_opens_a_second_window(make):
    rig = make(apps=[AppEntry("Notepad", "n")])
    second = WindowInfo(8, "Notes - Notepad", "notepad.exe")
    rig.desktop.launch = lambda app: rig.later(0.1, lambda: rig.desktop.window_list.insert(0, second))
    rig.step("open_app", text="notepad")
    assert rig.desktop.foreground() == second


@pytest.mark.parametrize(
    "title, app", [("Discord - Google Chrome", "chrome.exe"), ("a.txt - Discord++", "discord++.exe")]
)
def test_a_window_of_another_app_with_the_same_word(make, monkeypatch, title, app):
    monkeypatch.setattr("fastcursor.executor.REUSE_MS", 10)
    rig = make(apps=[AppEntry("Discord", "d")], windows=[WindowInfo(4, title, app)])
    rig.desktop.launch = lambda app: rig.later(0.1, lambda: rig.desktop.window_list.insert(0, DISCORD))
    rig.step("open_app", text="discord")
    assert rig.desktop.foreground() == DISCORD


def test_open_app_that_was_just_installed(make):
    rig = make(apps=[AppEntry("Paint", "p")])
    reads = []

    def apps(reload=False):
        reads.append(reload)
        return [AppEntry("Paint", "p"), AppEntry("Discord", "d")][: 1 + reload]

    rig.desktop.apps = apps
    rig.step("open_app", text="paint")
    assert reads == [False]
    rig.step("open_app", text="discord")
    assert reads == [False, False, True]


DISCORD = WindowInfo(21, "#general - Discord", "discord.exe", 900)


@pytest.fixture
def splash(make):
    """Discord shows a small window first. The real one comes later than the usual limit."""
    rig = make(apps=[AppEntry("Discord", "d")], windows=[NOTEPAD], limit=60)

    def launch(app):
        rig.desktop.window_list.insert(0, WindowInfo(20, "Discord Updater", "discord.exe", 899))
        rig.later(0.2, lambda: rig.desktop.window_list.pop(0))  # for a moment Notepad is in front again
        rig.later(0.4, ready)

    def ready():
        rig.desktop.window_list.append(DISCORD)
        rig.desktop.screen = [element("button", "Mute", focused=True, app="discord.exe")]

    rig.desktop.launch = launch
    return rig


def test_the_step_after_open_app_waits_for_the_program(splash):
    mute = Target("button", "Mute", app="discord.exe")
    run = splash.executor.run([Step("open_app", text="discord"), Step("click", mute), Step("click", OK)])
    assert splash.actions == [("click", "Mute", "left", 1)]
    assert not run.ok and run.results[2].ms["find"] < 1000  # only the first search waits longer


@pytest.mark.parametrize("pause", [False, True])
def test_text_after_open_app_goes_to_the_window_that_replaces_the_splash_window(splash, pause):
    fronts = []
    splash.desktop.on_action = lambda *_: fronts.append(splash.desktop.foreground())

    def on_step(index, step):
        if index == 1:
            time.sleep(0.25)  # the splash window has closed
            if pause:
                splash.control.pause()
                splash.later(0.05, splash.control.resume)

    run = splash.executor.run([Step("open_app", text="discord"), Step("type", text="hi")], on_step=on_step)
    assert run.ok and fronts == [DISCORD]


def test_claude_can_go_on_after_a_splash_window(splash):
    with splash.executor.session():
        splash.step("open_app", text="discord", source="claude")
        first = splash.desktop.foreground()
        time.sleep(0.25)
        splash.step("key", text="ctrl+k", source="claude", window=first)
        assert splash.desktop.foreground() == DISCORD
        with pytest.raises(ActionFailed, match="Another window"):  # only the first step
            splash.step("key", text="ctrl+k", source="claude", window=first)


def test_a_program_that_closes_after_its_first_window(make, monkeypatch):
    monkeypatch.setattr("fastcursor.executor.LONG_LIMIT_MS", 100)
    rig = make(apps=[AppEntry("Paint", "p")])
    with rig.executor.session():
        rig.step("open_app", text="paint")
        rig.desktop.window_list.pop(0)
        with pytest.raises(ActionFailed, match='"Paint" has closed'):
            rig.step("type", text="hi")
    assert rig.actions == [("launch", "Paint")]


def test_stop_while_an_app_starts(make):
    rig = make(apps=[AppEntry("Paint", "p")])
    rig.desktop.launch = lambda app: rig.later(0.03, rig.control.stop)
    start = time.monotonic()
    with pytest.raises(Stopped):
        rig.step("open_app", text="paint")
    assert time.monotonic() - start < 1


def test_open_chrome_starts_the_dedicated_one(make):
    rig = make(apps=[AppEntry("Google Chrome", "c")])
    rig.browser.connected = False
    rig.step("open_app", text="Google Chrome")
    assert rig.browser.connected and rig.actions == []


def test_navigate(make):
    rig = make()
    rig.browser.connected = False
    rig.step("navigate", text="https://example.com/a")
    assert rig.browser.connected and rig.browser.log == [("navigate", "https://example.com/a")]
    with pytest.raises(Blocked):
        rig.step("navigate", text="file:///c:/")
    assert len(rig.actions) == 1


# Typing, keys, scrolling


def test_type_into_the_target_and_into_the_focus(make):
    field = element("edit", "Name", focused=True)
    rig = make(screen=[field])
    rig.step("type", Target("edit", "Name"), "Anna", replace=True)
    rig.step("type", text=" B")
    assert field.value == "Anna B"


def test_password_field_is_blocked(make):
    rig = make(screen=[element("edit", "Password", password=True, focused=True)])
    for target in (Target("edit", "Password"), None):
        with pytest.raises(Blocked, match="password"):
            rig.step("type", target, "secret")
    assert rig.actions == []


def test_enter_at_the_end_of_a_text_is_a_key_press_with_its_own_question(make):
    chat = WindowInfo(1, "Anna - WhatsApp", "whatsapp.exe")
    field = element("edit", "Type a message", focused=True, window="Anna - WhatsApp", app="whatsapp.exe")
    rig = make(screen=[field], windows=[chat])
    result = rig.step("type", text="hello\r\n")
    assert rig.actions == [("type", "Type a message", "hello", False), ("key", "enter")]
    assert [q[1] for q in rig.ui.asked] == ['Send? Press enter on edit "Type a message" in WhatsApp.']
    assert result.step.text == "hello\r\n"

    rig = make(screen=[field], windows=[chat], confirm=False)
    with pytest.raises(Declined):
        rig.step("type", text="hello\n")
    assert rig.actions == [("type", "Type a message", "hello", False)]


def test_text_after_a_tab_is_checked_again(make):
    user = element("edit", "User", focused=True)
    password = element("edit", "Password", password=True)
    rig = make(screen=[user, password])

    def tab(entry, _):
        if entry == ("key", "tab"):
            user.focused, password.focused = False, True

    rig.desktop.on_action = tab
    with pytest.raises(Blocked, match="password"):
        rig.step("type", Target("edit", "User"), "anna\tsecret\n")
    assert rig.actions == [("type", "User", "anna", False), ("key", "tab")]


def test_tabs_between_fields(make):
    rig = make()
    rig.step("type", text="\ta\t\tb\n")
    assert [e[1] if e[0] == "key" else e[2] for e in rig.actions] == ["tab", "a", "tab", "tab", "b", "enter"]


@pytest.mark.parametrize("action, text", [("key", "ctrl+banana"), ("scroll", "sideways"), ("window", "explode")])
def test_wrong_text(make, action, text):
    rig = make()
    with pytest.raises(ActionFailed):
        rig.step(action, text=text)
    assert rig.actions == []


def test_a_key_with_a_target_is_refused(make):
    rig = make(screen=[element("edit", "Search")])
    with pytest.raises(ActionFailed, match="Click the element"):
        rig.step("key", Target("edit", "Search"), "enter")
    assert rig.actions == []


def test_scroll(make):
    rig = make()
    rig.step("scroll", text="down", amount=3)
    assert rig.actions == [("scroll", "down", 3)]


# Questions


@pytest.mark.parametrize("source", ["route", "claude", "builtin"])
def test_asks_before_a_risky_click(make, source):
    rig = make(screen=[element("button", "Send")])
    rig.step("click", SEND, source=source)
    assert rig.ui.asked == [("confirm", 'Send? Click button "Send" in Notepad.', "")]
    assert rig.actions == [("click", "Send", "left", 1)]


def test_enter_with_a_focus_that_comes_late(make):
    ok = element("button", "OK")
    rig = make(screen=[ok])
    reads = iter([None, ok])
    rig.desktop.focused = lambda: next(reads)
    rig.step("key", text="enter", source="claude")
    assert rig.ui.asked == [] and rig.actions == [("key", "enter")]


@pytest.mark.parametrize("source, asked", [("claude", 1), ("route", 1), ("builtin", 0)])
def test_enter_without_a_focus(make, source, asked):
    rig = make()
    rig.step("key", text="enter", source=source)
    assert len(rig.ui.asked) == asked and rig.actions == [("key", "enter")]


def test_no_means_no(make):
    rig = make(screen=[element("button", "Send")], confirm=False)
    with pytest.raises(Declined):
        rig.step("click", SEND)
    assert rig.actions == []


def test_text_for_a_command_line_is_shown_but_claude_may_not(make):
    rig = make(windows=[WindowInfo(1, "Terminal", "windowsterminal.exe")])
    rig.step("type", text="dir")
    assert rig.ui.asked == [("confirm", "Use a command line? Type 3 characters in Terminal.", "dir")]
    with pytest.raises(Blocked, match="command line"):
        rig.step("type", text="dir", source="claude")
    assert len(rig.actions) == 1


def during_question(rig, action):
    def confirm(question, detail=""):
        action()
        return True

    rig.ui.confirm = confirm


def test_element_that_vanishes_during_the_question(make):
    rig = make(screen=[element("button", "Send")])
    during_question(rig, rig.desktop.screen.clear)
    with pytest.raises(TargetNotFound, match="gone"):
        rig.step("click", SEND)
    assert rig.actions == []


def test_window_that_lost_the_front_during_the_question_comes_back(make):
    rig = make(screen=[element("button", "Send")], windows=[NOTEPAD, WORD])
    during_question(rig, lambda: rig.desktop.activate(WORD))
    rig.step("click", SEND)
    assert rig.desktop.foreground() == NOTEPAD and len(rig.actions) == 1


def test_window_that_closed_during_the_question(make):
    rig = make(screen=[element("button", "Send")], windows=[NOTEPAD, WORD])
    rig.desktop.activate = lambda window: window in rig.desktop.window_list
    during_question(rig, lambda: rig.desktop.window_list.remove(NOTEPAD))
    with pytest.raises(ActionFailed, match="front"):
        rig.step("click", SEND)
    assert rig.actions == []


def test_focus_that_moved_during_the_question(make):
    delete, ok = element("button", "Delete", focused=True), element("button", "OK")
    rig = make(screen=[delete, ok])

    def move():
        delete.focused, ok.focused = False, True

    during_question(rig, move)
    with pytest.raises(ActionFailed, match="changed"):
        rig.step("key", text="enter")
    assert rig.actions == []


def test_pause_right_after_yes(make):
    send = element("button", "Send")
    rig = make(screen=[send], windows=[NOTEPAD, WORD])
    paused = []

    def resume():
        paused.append(list(rig.actions))
        rig.desktop.screen.clear()
        rig.control.resume()

    during_question(rig, lambda: (rig.control.pause(), rig.later(0.05, resume)))
    with pytest.raises(TargetNotFound, match="gone"):
        rig.step("click", SEND)
    assert paused == [[]] and rig.actions == []


@pytest.mark.parametrize("press", ["stop", "pause"])
def test_stop_and_pause_during_the_check_after_yes(make, press):
    rig = make(screen=[element("button", "Send")])
    checks, stopped_at = iter(range(9)), []

    def refresh(e):  # the last thing that the check after a question reads
        if next(checks) == 0:
            getattr(rig.control, press)()
            rig.later(0.05, lambda: (stopped_at.append(list(rig.actions)), rig.control.resume()))
        return e

    rig.desktop.refresh = refresh
    if press == "stop":
        with pytest.raises(Stopped):
            rig.step("click", SEND)
        assert rig.actions == []
    else:
        rig.step("click", SEND)
        assert stopped_at == [[]] and len(rig.actions) == 1
        assert next(checks) == 2  # read again after the pause


def test_game_that_starts_during_the_question(make):
    rig = make(screen=[element("button", "Send")])
    during_question(rig, lambda: rig.desktop.processes.add("cs2.exe"))
    with pytest.raises(ProtectedApp):
        rig.step("click", SEND)
    assert rig.actions == []


def test_stop_during_the_question(make):
    rig = make(screen=[element("button", "Send")])
    during_question(rig, rig.control.stop)
    with pytest.raises(Stopped):
        rig.step("click", SEND)
    assert rig.actions == []


def test_ask(make):
    rig = make()
    rig.executor.ask("Open example.org?", "https://example.org/a")
    assert rig.ui.asked == [("confirm", "Open example.org?", "https://example.org/a")]
    with pytest.raises(Declined):
        make(confirm=False).executor.ask("Open example.org?")
    during_question(rig, rig.control.stop)
    with pytest.raises(Stopped):
        rig.executor.ask("Open example.org?")


def test_the_mouse_answers_the_question_without_a_pause(make):
    rig = make(screen=[element("button", "Send")])

    def move():
        rig.desktop.moved = True
        time.sleep(0.05)

    during_question(rig, move)
    rig.step("click", SEND)
    assert len(rig.actions) == 1 and not rig.control.paused


# Stop and pause


def test_stop_ends_a_wait(make):
    rig = make()
    rig.later(0.03, rig.control.stop)
    start = time.monotonic()
    with pytest.raises(Stopped):
        rig.step("wait_for", OK)
    assert time.monotonic() - start < 1


def test_mouse_movement_pauses_until_resume(make):
    rig = make(limit=300)
    rig.later(0.02, lambda: setattr(rig.desktop, "moved", True))
    seen = []

    def resume():
        seen.append(rig.control.paused)
        rig.desktop.screen.append(element("button", "OK"))
        rig.control.resume()

    rig.later(0.5, resume)  # later than the limit: a pause does not use up the time
    rig.step("click", OK)
    assert seen == [True] and len(rig.actions) == 1


def test_after_a_pause_the_element_is_read_again(make):
    rig = make(screen=[element("button", "OK")])
    checks = iter([0, 1.5])
    rig.control.checkpoint = lambda: next(checks)

    def url():  # read right after the element was found
        rig.desktop.screen.clear()
        return ""

    rig.desktop.window_list, rig.browser.url = [CHROME_WINDOW], url
    with pytest.raises(TargetNotFound, match="gone"):
        rig.step("click", OK)
    assert rig.actions == []


def test_after_a_pause_the_text_still_goes_to_the_same_window(make):
    rig = make(windows=[NOTEPAD, WORD])

    def click_elsewhere():
        rig.desktop.activate(WORD)
        rig.control.resume()

    def on_step(index, step):
        if index == 1:
            rig.control.pause()
            rig.later(0.03, click_elsewhere)

    run = rig.executor.run([Step("type", text="a"), Step("type", text="b")], on_step=on_step)
    assert run.ok and rig.desktop.foreground() == NOTEPAD


@pytest.mark.parametrize("step", [("type", "hi"), ("key", "ctrl+s"), ("scroll", "down"), ("window", "close")])
def test_a_step_without_a_target_stays_in_the_window_it_was_decided_for(make, step):
    action, text = step
    rig = make(windows=[WORD, NOTEPAD])
    with pytest.raises(ActionFailed, match="Another window came to the front"):
        rig.step(action, text=text, window=NOTEPAD)
    assert rig.desktop.log == []
    rig.step(action, text=text, window=WORD)
    assert len(rig.desktop.log) == 1


def test_the_rest_of_a_text_does_not_follow_a_new_window(make):
    rig = make(windows=[NOTEPAD, WORD])
    settle = rig.desktop.settle
    rig.desktop.settle = lambda *a: rig.control.pause() or settle()  # the user pauses after the first part

    def click_elsewhere():
        rig.desktop.activate(WORD)
        rig.desktop.activate = lambda window: False  # Windows refuses to bring Notepad back
        rig.desktop.settle = settle
        rig.control.resume()

    rig.later(0.05, click_elsewhere)
    with pytest.raises(ActionFailed, match="Another window came to the front"):
        rig.step("type", text="a\tb", window=NOTEPAD)
    assert rig.actions == [("type", "", "a", False)]


def test_a_key_for_chrome_is_checked_in_chrome(make):
    rig = make(windows=[NOTEPAD, CHROME_WINDOW], page=[element("button", "Send", focused=True, surface=CHROME)])
    rig.step("key", text="enter", surface=CHROME)
    assert [q[1] for q in rig.ui.asked] == ['Send? Press enter on button "Send" in example.com.']
    assert rig.browser.log == [("key", "enter")] and rig.desktop.foreground() == CHROME_WINDOW


def test_session_is_reentrant(make):
    rig = make(screen=[element("button", "OK")])
    with rig.executor.session():
        guard = rig.executor._pointer._thread
        rig.step("click", OK)
        assert rig.executor._pointer._thread is guard and guard.is_alive()
    assert not guard.is_alive()


# Speed


def test_no_settle_after_a_wait_and_after_media_keys(make):
    rig = make(screen=[element("button", "OK")])
    settled = []
    rig.desktop.settle = lambda *_: settled.append(1)
    assert "settle" not in rig.step("wait_for", OK).ms
    rig.step("key", text="volumeup")
    assert settled == []
    rig.step("key", text="ctrl+s")
    rig.step("click", OK)
    assert len(settled) == 2


@pytest.mark.parametrize("step, limit", [(("click", OK), 4), (("type", None, "hello"), 2)])
def test_a_step_reads_the_window_and_the_processes_only_a_few_times(make, step, limit):
    rig = make(screen=[element("button", "OK")])
    foreground, processes = Mock(wraps=rig.desktop.foreground), Mock(wraps=rig.desktop.running_processes)
    rig.desktop.foreground, rig.desktop.running_processes = foreground, processes
    rig.step(*step)
    assert foreground.call_count <= limit and processes.call_count == 1


# Results and the log


def test_times_method_and_log(make):
    rig = make(screen=[element("button", "OK")])
    result = rig.step("click", OK, source="claude")
    assert (result.ok, result.method, result.error) == (True, "fake", "")
    assert list(result.ms) == ["guard", "find", "confirm", "act", "settle", "total"]
    assert rig.log.entries == [("claude", result)]


def test_a_failed_step_is_in_the_log_too(make):
    rig = make()
    with pytest.raises(TargetNotFound):
        rig.step("click", OK)
    [(_, result)] = rig.log.entries
    assert not result.ok and "OK" in result.error and result.ms["find"] >= 100


def test_unexpected_errors_become_a_failed_action(make):
    rig = make(screen=[element("button", "OK")])

    def click(*_):
        raise OSError("COM is gone")

    rig.desktop.click = click
    with pytest.raises(ActionFailed, match="OSError: COM is gone") as e:
        rig.step("click", OK)
    assert isinstance(e.value.__cause__, OSError)
    assert rig.log.entries[0][1].error == "OSError: COM is gone"


# Routes


def test_run_fills_the_parameters(make):
    rig = make(screen=[element("edit", "Search"), element("link", "cats")])
    seen = []
    steps = [Step("type", Target("edit", "Search"), "{query}"), Step("click", Target("link", "{query}"))]
    run = rig.executor.run(steps, {"query": "cats"}, on_step=lambda i, s: seen.append((i, s.text)))
    assert (run.ok, run.outcome, run.error) == (True, "done", "")
    assert rig.actions == [("type", "Search", "cats", False), ("click", "cats", "left", 1)]
    assert seen == [(0, "cats"), (1, "")]
    assert [s.text for s in run.steps] == ["cats", ""]


def test_parameter_values_do_not_reach_the_log(make):
    rig = make(screen=[element("edit", "Search")])
    steps = [Step("type", Target("edit", "Search"), "{query}"), Step("click", Target("link", "{query}"))]
    run = rig.executor.run(steps, {"query": "my secret"})
    assert "my secret" in run.error
    assert "secret" not in str(rig.log.entries)


def test_missing_parameter_stops_before_any_action(make):
    rig = make(screen=[element("button", "OK")])
    run = rig.executor.run([Step("click", OK), Step("type", text="{query}")])
    assert (run.outcome, run.results, rig.actions) == ("failed", [], [])
    assert "{query}" in run.error


@pytest.mark.parametrize(
    "prepare, outcome",
    [
        (lambda rig: setattr(rig.desktop, "fail_next", "It did not work."), "failed"),
        (lambda rig: setattr(rig.ui, "confirm_answer", False), "declined"),
        (lambda rig: rig.desktop.processes.add("cs2.exe"), "blocked"),
        (lambda rig: rig.control.stop(), "stopped"),
    ],
)
def test_no_step_runs_after_a_failure(make, prepare, outcome):
    rig = make(screen=[element("button", "OK"), element("button", "Send")])
    prepare(rig)
    run = rig.executor.run([Step("click", SEND), Step("click", OK)])
    assert (run.ok, run.outcome, len(run.results), run.steps) == (False, outcome, 1, [])
    assert run.error and rig.actions == []


def test_stop_between_two_steps(make):
    rig = make(screen=[element("button", "OK")])
    rig.desktop.on_action = lambda entry, e: rig.control.stop()
    run = rig.executor.run([Step("click", OK)] * 3)
    assert (run.outcome, len(run.steps), len(rig.actions)) == ("stopped", 1, 1)


# The real mouse


FILE, FOLDER, VOLUME = Target("listitem", "a.txt"), Target("listitem", "Box"), Target("slider", "Volume")


def files(surface=WINDOWS):
    rects = Rect(10, 10, 110, 30), Rect(10, 110, 110, 130), Rect(200, 10, 400, 30)
    kinds = ("listitem", "a.txt"), ("listitem", "Box"), ("slider", "Volume")
    return [element(*kind, rect=rect, surface=surface) for kind, rect in zip(kinds, rects, strict=True)]


def test_drag(make):
    rig = make(screen=files())
    assert rig.step("drag", FILE, onto=FOLDER).method == "send_input"
    rig.step("drag", FILE, "right 200")
    rig.step("drag", VOLUME, "70%")
    assert rig.actions == [
        ("drag", (60, 20), (60, 120)), ("drag", (60, 20), (260, 20)), ("drag", (300, 20), (340, 20)),
    ]  # fmt: skip


def test_drag_on_a_page_uses_the_same_mouse(make):
    page = files(CHROME)
    rig = make(page=page, windows=[CHROME_WINDOW])
    rig.step("drag", replace(FILE, surface=CHROME), onto=replace(FOLDER, surface=CHROME))
    rig.step("drag", element=page[2], text="70%")
    assert rig.desktop.log == [("drag", (1060, 120), (1060, 220)), ("drag", (1300, 120), (1340, 120))]
    assert rig.browser.log.count(("catch_up",)) == 2  # the button waits for the page


@pytest.mark.parametrize(
    "kw, message",
    [
        ({"target": FILE, "text": "70%"}, "not a slider"),
        ({"target": FILE, "text": "away"}, "not a place"),
        ({"text": "70%"}, "needs a target"),
        ({"target": Target(point=(0.5, 0.5)), "text": "up 5"}, "Only elements"),
        ({"target": FILE, "onto": Target(point=(0.5, 0.5))}, "Only elements"),
    ],
)
def test_drags_that_make_no_sense(make, kw, message):
    rig = make(screen=files())
    with pytest.raises(ActionFailed, match=message):
        rig.step("drag", **kw)
    assert rig.actions == []


def test_a_drag_needs_both_elements(make):
    rig = make(screen=files()[:1], limit=30)
    with pytest.raises(TargetNotFound, match="Box"):
        rig.step("drag", FILE, onto=FOLDER)
    assert rig.actions == []


def test_dropping_on_the_bin_asks(make):
    screen = [*files(), element("listitem", "Recycle Bin", rect=Rect(10, 200, 110, 220))]
    rig = make(screen=screen, confirm=False)
    for end in ({"onto": Target("listitem", "Recycle Bin")}, {"text": "down 190"}):
        with pytest.raises(Declined):
            rig.step("drag", FILE, **end)
    assert rig.actions == [] and len(rig.ui.asked) == 2
    rig.ui.confirm_answer = True
    rig.step("drag", FILE, text="down 190")
    assert rig.actions == [("drag", (60, 20), (60, 210))]


def test_a_drag_that_the_user_interrupts_starts_again_after_resume(make):
    rig = make(screen=files())

    def grab():
        rig.desktop.on_move = lambda: None
        rig.control.pause()
        rig.later(0.03, rig.control.resume)

    rig.desktop.on_move = grab
    rig.step("drag", FILE, onto=FOLDER)
    assert rig.actions == [("drag", (60, 20), (60, 120))]
    rig.desktop.on_move = rig.control.stop
    with pytest.raises(Stopped):
        rig.step("drag", FILE, onto=FOLDER)
    assert len(rig.actions) == 1


@pytest.fixture
def visible(make):
    def _make(**kw):
        rig = make(**kw)
        rig.settings.visible_mouse = True
        return rig

    return _make


def test_visible_mouse(visible):
    rig = visible(screen=[*files(), element("edit", "Name", rect=Rect(0, 300, 100, 320))])
    rig.step("click", FILE, button="right")
    rig.step("click", Target(point=(0.5, 0.5)))
    rig.step("type", Target("edit", "Name"), "hello")
    rig.step("drag", VOLUME, "70%")
    rig.step("scroll", text="down")
    rig.step("key", text="ctrl+c")
    assert rig.actions == [
        ("move", 60, 20), ("click_at", 60, 20, "right", 1),
        ("move", 400, 300), ("click_at", 400, 300, "left", 1),
        ("move", 50, 310), ("type", "Name", "hello", False),
        ("move", 300, 20), ("drag", (300, 20), (340, 20)),
        ("scroll", "down", 1), ("key", "ctrl+c"),
    ]  # fmt: skip


def test_visible_mouse_on_a_page(visible):
    rig = visible(page=files(CHROME), windows=[CHROME_WINDOW])
    rig.step("click", replace(FILE, surface=CHROME), amount=2)
    assert rig.actions == [("move", 1060, 120), ("click_at", 1060, 120, "left", 2)]
    rig.browser.place = lambda element: None  # a message box of the page
    rig.step("click", replace(FILE, surface=CHROME))
    assert rig.actions[2:] == [("click", "a.txt", "left", 1)]


def test_the_direct_way_when_the_mouse_cannot_hit_the_element(visible):
    rig = visible(screen=files())
    rig.desktop.covered = True
    rig.step("click", FILE)
    assert rig.actions == [("click", "a.txt", "left", 1)]
    rig.desktop.covered = False
    rig.desktop.on_move = lambda: setattr(rig.desktop.screen[0], "rect", Rect(10, 50, 110, 70))  # it moves away
    rig.step("click", FILE)
    assert rig.actions[1:] == [("move", 60, 20), ("click", "a.txt", "left", 1)]


def test_no_click_when_the_user_takes_the_mouse(visible):
    rig = visible(screen=files())
    rig.desktop.on_move = rig.control.stop
    with pytest.raises(Stopped):
        rig.step("click", FILE)
    assert rig.actions == [("move", 60, 20)]
    rig = visible(screen=files())

    def grab():
        rig.desktop.on_move = lambda: None
        rig.control.pause()
        rig.desktop.screen.pop(0)  # the file is gone when the user goes on
        rig.later(0.03, rig.control.resume)

    rig.desktop.on_move = grab
    with pytest.raises((ActionFailed, TargetNotFound)):
        rig.step("click", FILE)
    assert rig.actions == [("move", 60, 20)]
