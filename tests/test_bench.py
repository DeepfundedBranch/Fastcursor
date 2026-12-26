import os
import sys
import time
import tkinter
from pathlib import Path

import claude_agent_sdk
import pytest
from fakes import FakeBackend, FakeBrowser, FakeDesktop, element
from stub_api import Answer, StubApi, clean_env

import fastcursor.chrome
from fastcursor import bench, config
from fastcursor.claude import sdk_backend
from fastcursor.errors import ActionFailed, ClaudeUnavailable
from fastcursor.model import AppEntry, WindowInfo
from fastcursor.ui.window import new_root

TERMINAL = WindowInfo(1, "PowerShell", "windowsterminal.exe", 100)


class Desktop(FakeDesktop):
    """The benchmark's own window is in front after activate(), as on Windows. A key goes into that window."""

    def __init__(self, **kw):
        super().__init__([element("edit", "Text editor")], [TERMINAL], [AppEntry("Notepad", "notepad")], **kw)
        self.own_window = False

    def activate(self, window):
        self.own_window = True
        return True

    def foreground(self):
        return None if self.own_window else super().foreground()

    def launch(self, app):
        self.own_window = False
        super().launch(app)

    def press(self, keys):
        assert self.foreground() is None, "a key went to a window of the user"
        tkinter._default_root.after(1, tkinter._default_root.event_generate, "<KeyPress>")
        return super().press(keys)

    def window_command(self, window, command):
        self.window_list.remove(window)
        return super().window_command(window, command)


class Chrome(FakeBrowser):
    was_running = False
    ended = ""

    def __init__(self, *args):
        super().__init__([element("link", "Home")])
        Chrome.last = self

    def connect_running(self):
        return self.was_running

    def quit(self):
        self.ended = "quit"

    def close(self):
        self.ended = "close"


class Backend(FakeBackend):
    def __init__(self, settings, usage):
        super().__init__("click 1")
        self.usage = usage

    def ask(self, *args, tier, **kw):
        self.usage.add(tier)
        return super().ask(*args, tier=tier, **kw)


@pytest.fixture
def settings(tmp_path):
    return config.load(tmp_path / "data")


@pytest.fixture
def run(settings, monkeypatch, capsys):
    monkeypatch.setattr(fastcursor.chrome, "Chrome", Chrome)
    monkeypatch.setattr(sdk_backend, "SdkBackend", Backend)
    monkeypatch.setattr(bench, "WINDOW_LIMIT_S", 0.2)
    monkeypatch.setattr(bench, "KEY_LIMIT_MS", 100)

    def _run(desktop, **kw):
        code = bench.run_bench(settings, make_desktop=lambda: desktop, **kw)
        assert desktop.closed
        return code, capsys.readouterr().out

    return _run


@pytest.fixture
def screen():
    try:
        new_root().destroy()
    except tkinter.TclError as error:
        if sys.platform == "win32":  # there is always a screen, so this is a real problem
            raise
        pytest.skip(f"no screen: {error}")


def test_everything_is_measured_and_closed(run, screen):
    desktop = Desktop()
    code, out = run(desktop)
    assert code == 0, out
    parts = (
        "Input: key to window, Windows: read a window, Windows: picture of a window, Windows: settle, Chrome: start, "
        "Chrome: read a page, Chrome: picture of a page, Chrome: settle, Claude: start, Claude: one call"
    )
    for line in parts.split(", "):
        assert line in out
    assert "The numbers are only true for this computer." in out and "1 elements in notepad.exe" in out
    assert "fake-haiku, 1 calls today" in out and "Voice: not measured" in out
    assert desktop.windows() == [TERMINAL]
    assert Chrome.last.ended == "quit"
    assert desktop.log.count(("key", bench.KEY)) == bench.ROUNDS
    assert not [entry for entry in desktop.log if entry[0] == "type"]
    assert tkinter._default_root is None


def test_without_claude(run, screen):
    code, out = run(Desktop(), claude=False)
    assert code == 0 and "Claude" not in out


def test_no_key_when_another_window_comes_to_the_front(run, screen):
    desktop = Desktop()
    desktop.activate = lambda window: False
    code, out = run(desktop)
    assert code == 1 and 'Input: "PowerShell" came to the front, so no key was sent.' in out
    assert not [entry for entry in desktop.log if entry[0] == "key"]
    assert "Windows: read a window" in out and "Chrome: read a page" in out


def test_a_key_that_never_arrives_does_not_hang(run, screen):
    desktop = Desktop()
    desktop.press = lambda keys: "lost"
    code, out = run(desktop)
    assert code == 1 and "Input: The key did not arrive within a second." in out


@pytest.fixture
def without_input(monkeypatch):
    monkeypatch.setattr(bench, "_bench_input", lambda desktop: None)


def test_an_open_notepad_of_the_user_stays_untouched(run, without_input):
    desktop = Desktop()
    desktop.window_list.append(WindowInfo(7, "my notes - Notepad", "notepad.exe", 700))
    code, out = run(desktop)
    assert code == 0 and "elements in windowsterminal.exe" in out
    assert len(desktop.windows()) == 2 and desktop.log == []


def test_notepad_is_closed_after_a_problem(run, without_input):
    desktop = Desktop()
    desktop.elements = lambda: 1 / 0
    code, out = run(desktop)
    assert code == 1 and "Windows: ZeroDivisionError" in out and desktop.windows() == [TERMINAL]


def test_notepad_that_does_not_open(run, without_input):
    desktop = Desktop()
    desktop.launch = lambda app: None
    code, out = run(desktop)
    assert code == 0 and "elements in windowsterminal.exe" in out


def test_chrome_that_ran_before_stays_open(run, without_input, monkeypatch):
    monkeypatch.setattr(Chrome, "was_running", True)
    code, out = run(Desktop())
    assert code == 0 and "Chrome: connect" in out and Chrome.last.ended == "close"


def test_chrome_problem_does_not_hide_claude(run, without_input, monkeypatch):
    def start(self):
        raise ActionFailed("Chrome was not found.")

    monkeypatch.setattr(Chrome, "start", start)
    code, out = run(Desktop())
    assert code == 1 and "Chrome: Chrome was not found.\n" in out and "Claude: one call" in out
    assert Chrome.last.ended == "quit"


def test_claude_problem(run, without_input, monkeypatch):
    def ask(*args, **kw):
        raise ClaudeUnavailable("Claude Code is not logged in.")

    monkeypatch.setattr(Backend, "ask", ask)
    code, out = run(Desktop())
    assert code == 1 and "Claude: Claude Code is not logged in.\n" in out


def test_not_next_to_a_protected_game(run):
    desktop = Desktop()
    desktop.processes.add("cs2.exe")
    code, out = run(desktop)
    assert code == 1 and "cs2.exe is running" in out and desktop.log == []


def test_claude_start_and_answer_are_separate_with_the_real_cli(settings, tmp_path, monkeypatch, capsys):
    """The split needs the backend to count a call at the moment it sends it."""
    cli = Path(claude_agent_sdk.__file__).parent / "_bundled" / ("claude.exe" if os.name == "nt" else "claude")
    if not cli.exists():
        pytest.skip("this claude-agent-sdk wheel has no CLI")
    for name in os.environ:
        if name.upper().startswith(("ANTHROPIC", "CLAUDE")):
            monkeypatch.delenv(name)
    (tmp_path / "home").mkdir()
    settings.claude_path = str(cli)
    real = sdk_backend.SdkBackend
    with StubApi(Answer("click 1", delay=0.5)) as api:
        env = clean_env(api.url, str(tmp_path / "home"))
        monkeypatch.setattr(sdk_backend, "SdkBackend", lambda settings, usage: real(settings, usage, env))
        begin = time.perf_counter()
        bench._bench_claude(settings)
        total = (time.perf_counter() - begin) * 1000
    start, call = (float(line.split(" ms")[0].split()[-1]) for line in capsys.readouterr().out.splitlines())
    assert call >= 500 and start > 50 and start + call < total
