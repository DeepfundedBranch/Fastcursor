import pytest
from fakes import FakeBrowser, FakeDesktop, element

from fastcursor import commands, keys
from fastcursor.commands import parse
from fastcursor.model import AppEntry, Step, WindowInfo

APPS = [
    AppEntry(n, n)
    for n in (
        "Notepad", "Notepad++", "Google Chrome", "Chrome Remote Desktop", "Visual Studio Code", "Visual Studio 2022",
        "Spotify", "Battle.net", "Command Prompt", "Word", "WordPad", "The Sims 4", "Übersicht", "WizTree",
    )
]  # fmt: skip
WINDOWS = [
    WindowInfo(1, "cats - YouTube - Google Chrome", "chrome.exe", 4242),
    WindowInfo(2, "Untitled - Notepad", "notepad.exe", 100),
    WindowInfo(3, "main.py - fastcursor - Visual Studio Code", "code.exe", 200),
    WindowInfo(4, "notes - Notepad", "notepad.exe", 300),
]


def run(command, screen=None, **kw):
    return parse(command, FakeDesktop(screen, WINDOWS, APPS), **kw)


def only(command, **kw) -> Step:
    direct = run(command, **kw)
    assert direct and len(direct.steps) == 1, command
    return direct.steps[0]


@pytest.mark.parametrize(
    ("command", "app"),
    [
        ("open notepad", "Notepad"),
        ("  Please OPEN the  Notepad  app ", "Notepad"),
        ("launch notepad++", "Notepad++"),
        ("start note", "Notepad"),
        ("open chrome", "Google Chrome"),
        ("open vs code", "Visual Studio Code"),
        ("open visual studio code", "Visual Studio Code"),
        ("open prompt", "Command Prompt"),
        ("open spotfy", "Spotify"),
        ("Open WizTree", "WizTree"),
        ("open wiz tree", "WizTree"),
        ("Open whiz tree", "WizTree"),
        ("open battle net", "Battle.net"),
        ("opne notepad", "Notepad"),
        ("Lanuch the notepad app", "Notepad"),
        ("open word please", "Word"),
        ("open battle.net", "Battle.net"),
        ("open the sims 4", "The Sims 4"),
        ("open ÜBERSICHT", "Übersicht"),
    ],
)
def test_open_app(command, app):
    step = only(command)
    assert (step.action, step.text) == ("open_app", app)


@pytest.mark.parametrize(
    ("command", "url"),
    [
        ("open youtube.com", "https://youtube.com"),
        ("Open YouTube", "https://youtube.com"),
        ("go to gmail", "https://mail.google.com"),
        ("go to github.com/Foo/Bar?q=1#Top", "https://github.com/Foo/Bar?q=1#Top"),
        ("open HTTP://localhost:3000/x", "http://localhost:3000/x"),
        ("go to the example.co.uk:8080.", "https://example.co.uk:8080"),
        ("open spotify.com", "https://spotify.com"),
        ("go to münchen.de", "https://münchen.de"),
    ],
)
def test_navigate(command, url):
    step = only(command)
    assert (step.action, step.text) == ("navigate", url)


@pytest.mark.parametrize(
    "command",
    [
        "", "   ", "open", "type", "type ", "click", "press", "scroll", "lock", "close", "please",
        "open notepad and type hello",
        "open youtube.com and search cats",
        "open visual studio",  # two different apps
        "open photoshop",
        "open report.pdf",
        "open readme.md",
        "open javascript:alert(1)",
        "open file:///c:/x",
        "open https://",
        "go to work",
        "switch to photoshop",
        "scroll down 0",
        "scroll down 5000",
        "scroll down and click save",
        "press enter and then tab",
        "press ctrl+banana",
        "press the red button",
        "press tab 1000 times",
        "type hello and press enter",
        "type hello, then hit enter",
        "type hello and send it",
        "type cats into the search box",
        "save the file as notes",
        "copy the first line",
        "find cats",
        "opne work mail",
        "tyype hello",
        "prses delete",
        "clikc save",
        "clsoe window",
        "stat notepad please now",
    ],
)  # fmt: skip
def test_no_builtin(command):
    assert run(command) is None


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("switch to chrome", "cats - YouTube - Google Chrome"),
        ("switch to the notepad window", "Untitled - Notepad"),
        ("focus vs code", "main.py - fastcursor - Visual Studio Code"),
        ("focus on youtube", "cats - YouTube - Google Chrome"),
        ("switch to notes", "notes - Notepad"),
        ("switch to notpad", "Untitled - Notepad"),
        ("swicth to notes", "notes - Notepad"),
    ],
)
def test_switch_window(command, title):
    step = only(command)
    assert (step.action, step.text) == ("switch_window", title)


@pytest.mark.parametrize(
    ("command", "text"),
    [
        ("type Hello  World", "Hello  World"),
        ("please TYPE hi", "hi"),
        ("type rock and roll", "rock and roll"),
        ("type {name} ist schön 🎉", "{name} ist schön 🎉"),
        ("type open notepad", "open notepad"),
        ("type a\nb", "a\nb"),
        ('type "quoted"', '"quoted"'),
    ],
)
def test_type_keeps_the_text(command, text):
    assert only(command) == Step("type", text=text)


@pytest.mark.parametrize(
    ("command", "shortcut"),
    [
        ("copy", "ctrl+c"),
        ("copy that please", "ctrl+c"),
        ("undo", "ctrl+z"),
        ("select all", "ctrl+a"),
        ("open a new tab", "ctrl+t"),
        ("close this tab", "ctrl+w"),
        ("reopen the closed tab", "ctrl+shift+t"),
        ("go back", "alt+left"),
        ("refresh the page.", "f5"),
        ("show desktop", "win+d"),
        ("play/pause", "playpause"),
        ("take a screenshot", "shift+win+s"),
        ("full screen", "f11"),
        ("scroll to the top", "ctrl+home"),
        ("page down", "pagedown"),
        ("press Ctrl+Shift+T", "ctrl+shift+t"),
        ("press ctrl shift t", "ctrl+shift+t"),
        ("Press Ctrl-Shift-T", "ctrl+shift+t"),
        ("press -", "-"),
        ("press the enter key", "enter"),
        ("press page down", "pagedown"),
        ("hit esc", "esc"),
        ("press +", "+"),
        ("press 5", "5"),
    ],
)
def test_keys(command, shortcut):
    assert only(command) == Step("key", text=shortcut)


def test_every_fixed_shortcut_is_a_real_key():
    for direct in commands._FIXED.values():
        for step in direct.steps:
            assert step.action == "window" or keys.normal(step.text) == step.text


@pytest.mark.parametrize(
    ("command", "key", "times"),
    [
        ("volume up", "volumeup", 5),
        ("volume down 3", "volumedown", 3),
        ("page up 2 times", "pageup", 2),
        ("press tab 3 times", "tab", 3),
    ],
)
def test_repeated_keys(command, key, times):
    assert run(command).steps == [Step("key", text=key)] * times


@pytest.mark.parametrize(
    ("command", "what"),
    [("minimize", "minimize"), ("Maximize the window", "maximize"), ("restore window", "restore"),
     ("close this window", "close")],
)  # fmt: skip
def test_window(command, what):
    assert only(command) == Step("window", text=what)


def test_scroll():
    assert only("scroll down") == Step("scroll", text="down", amount=5)
    assert only("Scroll UP by 12 times") == Step("scroll", text="up", amount=12)


@pytest.mark.parametrize(
    "command",
    ["open notepad", "volume up 3", "scroll down 8", "scroll down", "press tab 3 times", "page up", "copy", "minimize",
     "go to youtube.com", "press ctrl s"],
)  # fmt: skip
def test_label_is_the_same_command(command):
    direct = run(command)
    assert run(direct.label) == direct


# Click


def test_click_kinds():
    screen = [element("button", "Save"), element("button", "Cancel")]
    step = only("click save", screen=screen)
    assert (step.action, step.target.role, step.target.name) == ("click", "button", "Save")
    assert (step.amount, step.button) == (1, "left")
    assert only("double-click on the Save", screen=screen).amount == 2
    assert only("right click cancel", screen=screen).button == "right"
    assert only("click the save button", screen=screen).target.name == "Save"


def test_click_needs_exactly_one_strong_match():
    assert run("click save", [element("button", "Save"), element("link", "Save")]) is None
    assert only("click save link", screen=[element("button", "Save"), element("link", "Save")]).target.role == "link"
    assert run("click save", [element("button", "Discard")]) is None
    assert run("click save and then close", [element("button", "Save"), element("button", "Close")]) is None
    assert run("click save", [element("button", "Save", enabled=False)]) is None


def test_click_exact_name_wins_over_a_similar_one():
    screen = [element("button", "Download all files"), element("button", "Download all file")]
    assert only("click download all files", screen=screen).target.name == "Download all files"
    assert only("click downlod all files", screen=screen[:1]).target.name == "Download all files"
    assert run("click downlod all files", screen) is None


def test_click_name_that_starts_with_the():
    screen = [element("link", "The Verge"), element("link", "Verge")]
    assert only("click the verge", screen=screen).target.name == "The Verge"


def test_click_uses_the_page_only_when_chrome_is_in_front():
    page = FakeBrowser([element("link", "Sign in", surface="chrome", app="", window="")])
    desktop = FakeDesktop([element("button", "Reload")], WINDOWS, APPS)
    assert parse("click sign in", desktop, page).steps[0].target.surface == "chrome"
    assert parse("click reload", desktop, page) is None
    page.connected = False
    assert parse("click reload", desktop, page) is not None
    page.connected = True
    desktop.window_list.reverse()
    assert parse("click sign in", desktop, page) is None


def test_drag():
    screen = [
        element("slider", "Volume"), element("listitem", "Report"), element("listitem", "Intro to art"),
        element("listitem", "Old files"), element("listitem", "Notes"), element("link", "Notes"),
    ]  # fmt: skip
    for said, text in {
        "drag volume to 70%": "70%", "slide the volume slider to 70 percent.": "70%", "drag Volume to 0 %": "0%",
        "drag volume right 100": "right 100", "drag volume left by 90 pixels": "left 90",
        "drag volume 40 pixels to the left": "left 40", "drag volume 40 px down": "down 40",
    }.items():  # fmt: skip
        step = only(said.rstrip("."), screen=screen)
        assert (step.action, step.target.name, step.text, step.onto) == ("drag", "Volume", text, None), said
    for said, what, onto in (
        ("drag report to old files", "Report", "Old files"),
        ("drag the report file into the old files folder", "Report", "Old files"),
        ("drag and drop report onto old files", "Report", "Old files"),
        ("drag intro to art to old files", "Intro to art", "Old files"),
    ):
        step = only(said, screen=screen)
        assert (step.target.name, step.text, step.onto.name) == (what, "", onto), said
    for said in (
        "drag report to 70%", "drag volume to 170%", "drag volume right 0", "drag report", "drag report to report",
        "drag notes to old files", "drag report to nowhere", "drag report to old files and close the window",
    ):  # fmt: skip
        assert run(said, screen) is None, said
