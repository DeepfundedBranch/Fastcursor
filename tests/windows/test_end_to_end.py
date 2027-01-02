"""The whole app on a real Windows desktop: real windows, hotkeys, input, interface and Chrome. Only Claude is scripted.

Tk needs the main thread, so each test hands its story to `play`, which runs it on a second thread while the
interface works here. The app in a process of its own is this file started as a script.
"""

from __future__ import annotations

import ctypes
import io
import math
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageChops, ImageGrab

if __name__ == "__main__":  # started by AppProcess, without pytest and its paths
    sys.path[:0] = [str(Path(__file__).parents[1])]

from conftest import until
from fakes import FakeUI
from test_chrome_end_to_end import ScriptedClaude, Site

from fastcursor import app as app_module
from fastcursor import config
from fastcursor.app import TAP_S, App
from fastcursor.chrome import Chrome, find_chrome
from fastcursor.claude.usage import Usage
from fastcursor.errors import FastcursorError
from fastcursor.model import Element, Route, RunResult, Step, StepResult, stroke
from fastcursor.voice import RATE, Recognizer, Voice, installed
from fastcursor.win import create_desktop, processes, winapi
from fastcursor.win import input as sent

pytestmark = [pytest.mark.windows, pytest.mark.timeout(150)]
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

HOTKEY, STOP = "ctrl+shift+space", "ctrl+alt+end"
STORY_LIMIT_S = 90  # less than the pytest limit, which ends the whole test run
PARTS = ("guard", "find", "confirm", "act", "settle", "total")

timings: list[tuple[str, StepResult]] = []
facts: list[tuple[str, float]] = []  # what was measured, milliseconds
used: list[App] = []  # Tk aborts the process when Python forgets a Tk object on another thread, so keep them all


# What a person does: real input, not through the app


def move_mouse(x: int, y: int) -> None:
    ctypes.WinDLL("user32").SetCursorPos(x, y)


def click_mouse(x: int, y: int) -> None:
    move_mouse(x, y)
    down_up = (winapi.INPUT * 2)(
        winapi.INPUT(type=0, mi=winapi.MOUSEINPUT(dwFlags=0x0002)),
        winapi.INPUT(type=0, mi=winapi.MOUSEINPUT(dwFlags=0x0004)),
    )
    assert winapi.SendInput(2, down_up, ctypes.sizeof(winapi.INPUT)) == 2


def type_keys(text: str) -> None:
    """Small letters and spaces, key by key, after the shortest time in which a person can react."""
    time.sleep(0.1)
    for char in text:
        sent.press("space" if char == " " else char)


def wait_until(condition, what: str, limit: float = 10) -> float:
    """Returns the milliseconds that it took."""
    start = time.perf_counter()
    while not condition():
        assert time.perf_counter() - start < limit, f"{what}: did not happen within {limit} s"
        time.sleep(0.005)
    return (time.perf_counter() - start) * 1000


def hotkey_is_free(shortcut: str) -> bool:
    mods, vk = sent.resolve(shortcut)
    flags = sum({"alt": 1, "ctrl": 2, "shift": 4, "win": 8}[m] for m in mods)
    if not winapi.RegisterHotKey(None, 99, flags, vk):
        return False
    winapi.UnregisterHotKey(None, 99)
    return True


def pids(name: str) -> set[int]:
    return {pid for pid, process in processes.process_names().items() if process == name}


def same_lines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


# The app


def make_app(folder: Path, replies=(), browser: Chrome | None = None, make_ui=None, voice: Voice | None = None) -> App:
    """The same parts in the same order as app.build(), with a scripted Claude."""
    settings = config.load(folder / "data")
    desktop = create_desktop()
    if make_ui is None:
        from fastcursor.ui.tk_ui import TkUI as make_ui
    browser = browser or Chrome(settings.chrome_profile)
    app = App(settings, desktop, browser, ScriptedClaude(*replies), Usage(settings.usage_file), make_ui, voice)
    used.append(app)
    return app


class Player:
    """What the stories use: gives commands, and sees what the app says and what is on the screen."""

    def __init__(self, app: App):
        self.app, self.ui, self.desktop = app, app.ui, app.desktop
        self.notes: list[str] = []
        self.statuses: list = []
        self._ended: list[tuple[str, RunResult | Exception]] = []
        self._taken = 0
        self.notepad = 0
        app.router.handle = self._watched(app.router.handle)
        app.ui.notify = self._copied(app.ui.notify, lambda text, error=False: self.notes.append(text))
        app.ui.status = self._copied(app.ui.status, lambda status: self.statuses.append(replace(status)))

    def _watched(self, handle):
        def watched(command: str, *more) -> RunResult:
            result: RunResult | Exception = RuntimeError("no result")
            try:
                result = handle(command, *more)
                timings.extend((command, step) for step in result.results)
                return result
            except Exception as e:
                result = e
                raise
            finally:
                self._ended.append((command, result))

        return watched

    @staticmethod
    def _copied(method, keep):
        def copied(*args, **options):
            keep(*args, **options)
            return method(*args, **options)

        return copied

    def run(self, command: str, limit: float = 30) -> RunResult:
        self.app.submit(command)
        return self.end(limit)

    def end(self, limit: float = 30) -> RunResult:
        """The result of the command that runs now."""
        what = f"the end of the command (last status {self.statuses[-1:]}, messages {self.notes})"
        wait_until(lambda: len(self._ended) > self._taken and not self.app._busy.is_set(), what, limit)
        _, result = self._ended[self._taken]
        self._taken += 1
        if isinstance(result, Exception):
            raise result
        return result

    def done(self, command: str) -> RunResult:
        result = self.run(command)
        assert (result.outcome, result.error) == ("done", ""), f"{command!r}: {result}"
        return result

    def step_number(self) -> int:
        return self.statuses[-1].step_number if self.statuses else 0

    # Our own windows

    def on_tk(self, fn):
        answer: Future = Future()

        def work() -> None:
            try:
                answer.set_result(fn())
            except Exception as e:
                answer.set_exception(e)

        self.ui.call(work)
        return answer.result(10)

    def front_is(self, window) -> bool:
        return window.visible and winapi.GetForegroundWindow() == window.handle

    def fill_form(self, command: str = "") -> None:
        """Answer the form that saves a route, with the keyboard."""
        wait_until(lambda: self.front_is(self.ui._form), "the save form in front")
        if command:
            type_keys(command)
        question = self.ui._form._question
        wait_until(lambda: self.on_tk(lambda: question.template.strip()), "a command in the save form")
        time.sleep(0.4)  # the dialog ignores the keyboard in its first moment
        sent.press("enter")
        wait_until(lambda: not self.ui._form.visible, "the save form closed")

    # Notepad

    def editor(self) -> Element | None:
        return next((e for e in self.desktop.elements() if e.role in ("edit", "document")), None)

    def text(self) -> str:
        """What the editor in front holds."""
        # focused() leaves out long texts, because every key press asks it. A slow Notepad is asked again.
        [focused] = until(lambda: (self.desktop._focused_text(),))
        return same_lines(focused.value) if focused else ""

    def wait_for_text(self, text: str) -> None:
        end = time.monotonic() + 5
        while (now := self.text()) != text and time.monotonic() < end:
            time.sleep(0.02)
        assert now == text

    def clear(self) -> None:
        sent.press("ctrl+a")
        sent.press("delete")
        self.wait_for_text("")

    def notepad_is_in_front(self) -> bool:
        """The one that open_notepad() started, which need not be the only one."""
        return winapi.GetForegroundWindow() == self.notepad

    def open_notepad(self) -> None:
        """Without the app's own command, so that a problem there does not end the other stories."""
        before = {w.handle for w in self.desktop.windows()}
        subprocess.Popen(["notepad.exe"])

        def window():
            found = (w for w in self.desktop.windows() if w.app == "notepad.exe" and w.handle not in before)
            return next(found, None)

        wait_until(window, "a Notepad window")
        self.notepad = window().handle
        self.desktop.activate(window())
        wait_until(self.notepad_is_in_front, "Notepad in front")
        wait_until(self.desktop.focused, "the keyboard focus in Notepad")


def describe_screen(player: Player) -> None:
    """The log is all that is left of a failed run, so it has to say what was on the screen."""

    def say(what: str, read) -> None:
        try:
            print(f"{what}: {read()}")
        except Exception as e:
            print(f"{what}: {type(e).__name__}: {e}")

    desktop, front = player.desktop, winapi.GetForegroundWindow()
    print("---- when the test failed")
    say("window in front", lambda: f"{front} {desktop.foreground() or 'one of our own windows, or none'}")
    say("windows", lambda: "".join(f"\n  {w}" for w in desktop.windows()))
    say("focused", desktop.focused)
    say("focused in our own windows", lambda: repr(player.on_tk(player.ui._root.focus_get)))
    say("pointer", sent.cursor)
    say("commands so far", lambda: "".join(f"\n  {c!r}: {r}" for c, r in player._ended))
    say("messages", lambda: player.notes)
    say("last status", lambda: player.statuses[-1:])
    say("control", lambda: f"paused {player.app.control.paused}, stopped {player.app.control.stopped}")
    say("last prompt", lambda: player.app.backend.calls[-1:])
    say("first 40 elements", lambda: "".join(f"\n  {e}" for e in desktop.elements()[:40]))


def print_threads() -> None:
    names = {t.ident: t.name for t in threading.enumerate()}
    for ident, frame in sys._current_frames().items():
        print(f"---- thread {names.get(ident, ident)}")
        print("".join(traceback.format_stack(frame)[-6:]))


@pytest.fixture
def play(tmp_path, monkeypatch):
    """play(app, story): run the app until story(player) has ended, then raise what went wrong in it."""
    forced_exits: list[int] = []
    # The real one would end the test run with success.
    monkeypatch.setattr(app_module, "os", SimpleNamespace(name=os.name, _exit=forced_exits.append))
    notepads = pids("notepad.exe")

    def _play(app: App, story) -> None:
        player, problems, over = Player(app), [], threading.Event()

        def tell() -> None:
            try:
                story(player)
            except BaseException as e:
                problems.append(e)
                describe_screen(player)
            finally:
                over.set()
                app.close()

        def rescue() -> None:
            if not over.wait(STORY_LIMIT_S):
                print_threads()
                problems.append(AssertionError(f"the story did not end within {STORY_LIMIT_S} s"))
                app.close()
            if not left.wait(10):
                print_threads()
                problems.append(AssertionError("the interface did not end after close()"))
                app.ui._root.after(0, app.ui._root.quit)

        left = threading.Event()
        started = time.perf_counter()
        try:
            app.start(allow_elevated=True)
        except BaseException:
            app.desktop.close()  # otherwise the hotkeys are missing in all other tests
            raise
        facts.append(("Start of the app", (time.perf_counter() - started) * 1000))
        teller = threading.Thread(target=tell, name="story", daemon=True)
        threading.Thread(target=rescue, name="rescue", daemon=True).start()
        teller.start()
        try:
            app.run()
        except Exception as e:
            problems.append(e)
            traceback.print_exc()
        left.set()
        teller.join(10)
        if problems:
            raise problems[0]
        assert not forced_exits, f"close() took longer than {app_module.EXIT_LIMIT_S} s"

    yield _play
    for pid in pids("notepad.exe") - notepads:
        os.kill(pid, signal.SIGTERM)


@pytest.fixture(scope="module", autouse=True)
def report(request):
    """One table at the end of the module, visible although the tests passed."""
    yield
    lines = ["", "STEP TIMINGS IN MILLISECONDS - cloud runner, not your PC", ""]
    lines.append(f"{'command':<26} {'step':<34} {'method':<14}" + "".join(f"{p:>9}" for p in PARTS))
    for command, result in timings:
        step = f"{result.step.describe()}{'' if result.ok else ' (FAILED)'}"
        cells = "".join(f"{result.ms[p]:9.1f}" if p in result.ms else f"{'-':>9}" for p in PARTS)
        lines.append(f"{command[:25]:<26} {step[:33]:<34} {result.method[:13]:<14}{cells}")
    lines += ["", *(f"{what:<76} {ms:8.0f}" for what, ms in facts), ""]
    with request.config.pluginmanager.getplugin("capturemanager").global_and_fixture_disabled():
        print(*(line.encode("ascii", "replace").decode() for line in lines), sep="\n")


# Stories


class ForTyping(Voice):
    """Voice commands are on, and the real microphone is used. The test computer has none."""

    def available(self) -> bool:
        return True

    def load(self) -> None: ...


@pytest.mark.parametrize("voice", [None, ForTyping(SimpleNamespace(words=lambda sound: ""))], ids=["typing", "tap"])
def test_hotkey_opens_the_box_and_a_typed_command_opens_notepad(tmp_path, play, voice):
    def story(p: Player) -> None:
        start = time.perf_counter()
        apps = p.desktop.apps()
        facts.append((f"List of {len(apps)} apps after the start", (time.perf_counter() - start) * 1000))
        known = pids("notepad.exe")
        sent.press(HOTKEY)
        facts.append((f"{'Tap of the talk key' if voice else 'Hotkey'} until the command box has the keyboard",
                      wait_until(lambda: p.front_is(p.ui._box), "the command box in front")))  # fmt: skip
        type_keys("open notepad")
        wait_until(lambda: p.on_tk(p.ui._box._text.get) == "open notepad", "the text in the command box")
        sent.press("enter")
        result = p.end()
        assert (result.outcome, result.error) == ("done", "")
        assert [s.action for s in result.steps] == ["open_app"]
        front = p.desktop.foreground()
        assert front and front.app == "notepad.exe"
        assert pids("notepad.exe") - known, "no new process"
        assert not p.app.backend.calls

        # The keyboard is where the user expects it.
        assert p.done("type Grüße, 123").results[0].method == "send_input"
        p.wait_for_text("Grüße, 123")

    play(make_app(tmp_path, voice=voice), story)


SPEECH_MODEL = Path(os.environ.get("FASTCURSOR_TEST_SPEECH_MODEL", "no model"))


class Room:
    """A microphone that hears what say() plays, and otherwise silence. `quiet` is set after the last word."""

    heard_until = 0.0

    def __init__(self):
        self._sounds: queue.SimpleQueue = queue.SimpleQueue()
        self.quiet = threading.Event()

    def say(self, text: str) -> None:
        from fastcursor.win.speech import speak

        sound = speak(text)
        self.quiet.clear()
        self._sounds.put(sound)

    @contextmanager
    def stream(self, received):
        over = threading.Event()

        def play() -> None:
            block, step, rest = 800, 0.05, np.zeros(0, np.float32)
            while not over.wait(step / 2):  # twice as fast as a real one
                if len(rest) < block and not self._sounds.empty():
                    rest = np.concatenate([rest, self._sounds.get(), np.zeros(RATE, np.float32)])
                now, rest = rest[:block], rest[block:]
                received(np.pad(now, (0, block - len(now))))
                if not len(rest) and self._sounds.empty():
                    self.quiet.set()

        threading.Thread(target=play, name="room", daemon=True).start()
        try:
            yield self
        finally:
            over.set()

    def now(self) -> float:
        return 0.0

    def alive(self) -> bool:
        return True


@pytest.mark.skipif(not installed(SPEECH_MODEL), reason="needs the speech model")
@pytest.mark.timeout(180)
def test_without_hands(tmp_path, play, picture):
    """No key and no mouse: open a program, write, click by number, and answer a question."""

    def story(p: Player) -> None:
        known = pids("notepad.exe")
        room.say("Hey Jarvis, open notepad")
        result = p.end(60)  # the model is still loading
        assert (result.outcome, result.error) == ("done", "") and pids("notepad.exe") - known
        p.notepad = winapi.GetForegroundWindow()
        room.say("open paint")  # not for us
        room.say("Hey Jarvis, type hello world")
        assert p.end().outcome == "done"
        p.wait_for_text("hello world")

        room.say("Hey Jarvis, show numbers")
        assert p.end().outcome == "done"
        wait_until(lambda: p.ui._numbers.layer.visible, "the numbers")
        time.sleep(0.3)
        picture("numbers", ImageGrab.grab())
        names = [e.name for e in p.app.router.numbers._elements]
        before = p.desktop.foreground().rect
        room.say(f"Hey Jarvis, click {names.index('Maximize') + 1}")
        result = p.end()
        assert (result.outcome, result.error) == ("done", ""), names
        wait_until(lambda: p.desktop.foreground().rect.width > before.width, "a larger window")
        room.say("Hey Jarvis, hide numbers")
        assert p.end().outcome == "done"
        wait_until(lambda: not p.ui._numbers.layer.visible, "no numbers")

        # Notepad asks whether to save. This answer can lose a text, so the app asks too.
        room.say("Hey Jarvis, close window")
        p.end()
        wait_until(lambda: any(e.name == "Don't Save" for e in p.desktop.elements()), "the question of Notepad")
        room.say("Hey Jarvis, click don't save")
        wait_until(lambda: p.front_is(p.ui._dialog), "the question of the app")
        time.sleep(0.5)  # it is drawn
        picture("question", ImageGrab.grab())
        room.say("yes")  # a voice in the room
        room.say("Hey Jarvis, no")
        assert p.end().outcome == "declined"
        assert pids("notepad.exe") - known and p.app.backend.calls == []

    room = Room()
    play(make_app(tmp_path, voice=Voice(Recognizer(SPEECH_MODEL), room)), story)


@pytest.mark.skipif(not installed(SPEECH_MODEL), reason="needs the speech model")
def test_dictation(tmp_path, play, picture):
    """Everything that is said goes into Notepad, until the user ends it. The button of a dialog gets nothing."""

    def story(p: Player) -> None:
        room.say("Hey Jarvis, open notepad")
        assert p.end(60).outcome == "done"
        p.notepad = winapi.GetForegroundWindow()
        room.say("Hey Jarvis, dictation on")
        wait_until(lambda: p.ui._dictating.visible, "the sign")
        room.say("The weather is nice today.")
        wait_until(lambda: "nice today" in p.text(), "the first sentence")
        picture("dictating", ImageGrab.grab())
        room.say("New line.")
        room.say("We will open the window at seven. Hey Jarvis, stop dictation.")
        wait_until(lambda: "open the window at" in p.text(), "the last sentence")
        wait_until(lambda: not p.ui._dictating.visible, "no sign")
        room.say("nobody should read this")
        assert room.quiet.wait(20)
        time.sleep(2)  # the model would be ready by then
        text = p.text()
        print("Dictated:", repr(text))
        assert len(text.strip().splitlines()) == 2 and "nobody" not in text and "Jarvis" not in text
        assert p.app.backend.calls == []

    room = Room()
    play(make_app(tmp_path, voice=Voice(Recognizer(SPEECH_MODEL), room)), story)


@pytest.mark.skipif(not installed(SPEECH_MODEL), reason="needs the speech model")
def test_a_spoken_command_opens_notepad(tmp_path, play):
    """The real key, the real model and the voice of Windows. Only the microphone is replaced."""

    def story(p: Player) -> None:
        known = pids("notepad.exe")
        p.app.voice.recognizer.words(np.zeros(RATE, np.float32))  # the model is loaded
        wait_until(lambda: p.app.ears.open, "the microphone")
        held = [sent.VK[name] for name in HOTKEY.split("+")]
        sent._send([sent._key(code) for code in held])
        try:
            wait_until(lambda: p.ui._listening.visible, "the sign for the microphone")
            time.sleep(TAP_S)
            assert p.ui._listening.visible and not p.app._busy.is_set()
            room.say("open notepad")  # without the wake word, because the key is down
            assert room.quiet.wait(10)
        finally:
            sent._send([sent._key(code, up=True) for code in held])
        start = time.perf_counter()
        wait_until(p.app._busy.is_set, "the start of the spoken command")
        facts.append(("Voice key up until the command starts", (time.perf_counter() - start) * 1000))
        result = p.end()
        assert (result.outcome, result.error) == ("done", "")
        assert not p.ui._listening.visible and pids("notepad.exe") - known
        assert p.statuses[-1].goal.casefold() == "open notepad"

    room = Room()
    play(make_app(tmp_path, voice=Voice(Recognizer(SPEECH_MODEL), room)), story)


def test_claude_types_unicode_and_the_saved_route_replays_it(tmp_path, play):
    first, second = "zażółć gęślą jaźń € 日本 😀", "łódź №2 ✓"

    def story(p: Player) -> None:
        p.open_notepad()
        p.app.submit(f"write {first} in notepad")
        p.fill_form()
        result = p.end()
        assert (result.outcome, result.error) == ("done", "")
        p.wait_for_text(first)
        [call] = p.app.backend.calls
        assert "app notepad.exe" in call["prompt"]
        wait_until(lambda: p.app.store.routes, "the saved route")  # the form has its own thread
        [route] = p.app.store.routes
        assert route.template == "write {text} in notepad" and route.steps[0].text == "{text}"
        assert first not in Path(route.path).read_text(encoding="utf-8")

        # The replay brings its window back first.
        p.done("minimize window")
        wait_until(lambda: not p.notepad_is_in_front(), "Notepad minimized")
        p.done(f"write {second} in notepad")
        p.wait_for_text(second)
        assert len(p.app.backend.calls) == 1

    play(make_app(tmp_path, [f"replace {{role:edit|document}} {first}\ndone Written."]), story)


LETTERS = "abcdefghijklmnopqrstuvwxyz0123456789"


def fill_the_page(p: Player) -> None:
    """Start a command with many short steps, and return in the middle of it."""
    p.app.store.save(Route("Fill the page", "fill the page", [Step("type", text=c) for c in LETTERS]))
    move_mouse(980, 60)
    p.open_notepad()
    p.app.submit("fill the page")
    wait_until(lambda: p.step_number() >= 5, "the fifth step")


def colour(x: int, y: int) -> tuple[int, int, int]:
    return ImageGrab.grab((x, y, x + 1, y + 1), include_layered_windows=True).getpixel((0, 0))[:3]


def test_marks_on_notepad(tmp_path, play, picture):
    where = "{role:edit|document}"
    reply = f"circle {where} Type here\nhighlight {where}\nnote First type a name, then save.\ndone"

    def story(p) -> None:
        p.open_notepad()
        front, editor = p.desktop.foreground(), p.editor().rect
        x, y = editor.center
        before = colour(x, y)
        without = Image.open(io.BytesIO(p.desktop.screenshot()))
        p.done("where do i type")
        layers = p.ui._marks.layers
        wait_until(lambda: all(layer.visible for layer in layers), "the marks on the screen")
        wait_until(lambda: colour(x, y) != before, "the coloured area on the screen")
        red, green, blue = colour(x, y)
        assert before == (255, 255, 255) and red > 240 and green > 230 and blue < 200, (red, green, blue)
        picture("marks", ImageGrab.grab(include_layered_windows=True))
        # The marks are no part of what Claude sees of the program.
        now = Image.open(io.BytesIO(p.desktop.screenshot()))
        different = ImageChops.difference(without, now).convert("L").point(lambda v: 255 * (v > 40))
        assert different.histogram()[255] < 60, different.getbbox()  # the cursor blinks
        assert colour(x, y) != before

        # They are on top, and the mouse does not see them.
        assert winapi.GetForegroundWindow() == front.handle
        assert p.desktop.click_point((0.5, 0.5)) == "send_input"
        assert winapi.GetForegroundWindow() == front.handle and p.ui._marks.shown
        type_keys("ab")
        p.wait_for_text("ab")

        # Everything that belongs to a place goes with the window.
        p.desktop.window_command(front, "minimize")
        wait_until(lambda: [m.kind for m in p.ui._marks.shown] == ["note"], "the marks of the window gone")
        p.app.submit("something else")
        p.end()
        wait_until(lambda: not p.ui._marks.shown, "the note gone")

    play(make_app(tmp_path, [reply, "fail no"]), story)


@pytest.mark.skipif(not shutil.which("mspaint"), reason="Paint is not installed")
def test_a_drawing_in_paint(tmp_path, play, picture):
    house = [
        "look",
        "draw 15 75, 15 50, 40 50, 40 75, 15 75\ndraw 12 50, 27 32, 43 50\n"
        "curve 50 30, 54 36, 50 42, 46 36, 50 30\nlook",
        "done Drawn.",
    ]

    def story(p) -> None:
        p.app.submit("open paint")
        p.end(60)
        p.desktop.window_command(p.desktop.foreground(), "maximize")
        time.sleep(1)
        before = Image.open(io.BytesIO(p.desktop.screenshot()))
        p.app.submit("draw a house")
        wait_until(lambda: p.front_is(p.ui._dialog), "the question about drawing", 30)
        assert "draw and click" in p.on_tk(lambda: p.ui._dialog._question._question)
        time.sleep(0.4)
        sent.press("y")
        p.fill_form()
        result = p.end(60)
        wait_until(lambda: p.desktop.foreground() and p.desktop.foreground().app == "mspaint.exe", "Paint in front")
        after = Image.open(io.BytesIO(p.desktop.screenshot()))
        picture("paint", after)
        assert (result.outcome, result.error) == ("done", "")
        changed = [
            (x, y) for x in range(after.width) for y in range(after.height)
            if sum(abs(a - b) for a, b in zip(before.getpixel((x, y)), after.getpixel((x, y)), strict=True)) > 200
        ]  # fmt: skip
        for shape in house[1].replace("draw", "line").splitlines()[:3]:
            way = [(x * after.width, y * after.height) for x, y in stroke(shape)]
            assert all(min(math.dist(point, c) for c in changed) < 4 for point in way), shape

        # The saved drawing needs neither Claude nor a question.
        wait_until(lambda: p.app.store.routes, "the saved route")
        calls = len(p.app.backend.calls)
        result = p.done("draw a house")
        assert [r.step.action for r in result.results] == ["draw"] * 3
        assert len(p.app.backend.calls) == calls

    play(make_app(tmp_path, house), story)


def test_moving_the_mouse_pauses_and_resume_continues(tmp_path, play):
    def story(p: Player) -> None:
        fill_the_page(p)
        move_mouse(860, 200)
        facts.append(("Mouse movement until the pause", wait_until(lambda: p.app.control.paused, "the pause", 2)))
        time.sleep(0.3)  # the step that was under way ends
        text = p.text()
        time.sleep(0.5)
        assert p.text() == text and 4 <= len(text) < len(LETTERS), "the command went on during the pause"

        # A click on Resume, as a person does it: the panel must not take the keyboard from Notepad.
        button = p.ui._panel._pause
        wait_until(lambda: p.on_tk(lambda: button.winfo_viewable() and button["text"]) == "Resume", "a Resume button")
        click_mouse(*p.on_tk(lambda: (button.winfo_rootx() + button.winfo_width() // 2,
                                      button.winfo_rooty() + button.winfo_height() // 2)))  # fmt: skip
        wait_until(lambda: not p.app.control.paused, "the click on Resume")
        result = p.end()
        assert (result.outcome, result.error) == ("done", "")
        p.wait_for_text(LETTERS)

    play(make_app(tmp_path), story)


def test_the_stop_hotkey_stops(tmp_path, play):
    def story(p: Player) -> None:
        fill_the_page(p)
        start = time.perf_counter()
        sent.press(STOP)
        result = p.end(5)
        ms = (time.perf_counter() - start) * 1000
        facts.append(("Stop hotkey until the command ended", ms))
        assert result.outcome == "stopped"
        assert ms < 1000
        text = p.text()
        assert LETTERS.startswith(text) and len(text) < len(LETTERS)
        # Stop is for one command, not for the app.
        p.clear()
        p.done("type again")
        p.wait_for_text("again")

    play(make_app(tmp_path), story)


def test_a_recording_becomes_a_route_that_replays(tmp_path, play):
    def story(p: Player) -> None:
        p.open_notepad()
        p.app.submit("record route")
        wait_until(lambda: p.desktop._recorder.active, "the recording")
        assert not hotkey_is_free(STOP)
        click_mouse(*p.editor().rect.center)
        sent.type_unicode("from the recorder")
        p.wait_for_text("from the recorder")
        sent.press("ctrl+a")
        sent.press(STOP)
        wait_until(lambda: not p.desktop._recorder.active, "the end of the recording")
        p.fill_form("jot it down")
        wait_until(lambda: p.app.store.routes, "the saved route")

        [route] = p.app.store.routes
        print(Path(route.path).read_text(encoding="utf-8"))
        assert route.template == "jot it down"
        assert [s.text for s in route.steps if s.action == "type"] == ["from the recorder"]
        pressed = [s.text for s in route.steps if s.action == "key"]
        assert pressed == ["ctrl+a"], "only the user's own keys, not the hotkey that ended the recording"

        wait_until(p.notepad_is_in_front, "Notepad in front again")
        p.clear()
        p.done("jot it down")
        p.wait_for_text("from the recorder")
        assert not p.app.backend.calls

    app = make_app(tmp_path)
    app.desktop._recorder._accept_injected = True  # a test has no real hands
    play(app, story)


@pytest.mark.skipif(not find_chrome(), reason="Chrome is not installed")
def test_chrome_and_notepad_take_turns(tmp_path, play):
    site = Site()
    threading.Thread(target=site.serve_forever, daemon=True).start()
    site.delay = 0
    chrome = Chrome(tmp_path / "profile")

    def story(p: Player) -> None:
        p.open_notepad()
        start = time.perf_counter()
        p.done(f"go to {site.url}")
        facts.append(("Start of Chrome and the first page", (time.perf_counter() - start) * 1000))
        front = p.desktop.foreground()
        assert front and front.pid == chrome.pid(), "the dedicated Chrome is not in front"
        assert p.app.executor.active() is chrome

        p.app.submit("search bach on minitube")
        p.fill_form()
        result = p.end()
        assert (result.outcome, result.error) == ("done", "")
        assert site.happened("play", "bach - full concert")

        p.done("switch to notepad")
        assert p.app.executor.active() is p.desktop
        p.done("type notes")
        p.wait_for_text("notes")

        # From Notepad: the route brings the page to the front itself. Shortcuts go to the browser window.
        p.done(f"go to {site.url}")
        p.done("switch to notepad")
        site.events.clear()
        p.done("search satie on minitube")
        assert site.happened("play", "satie - full concert")
        assert p.app.executor.active() is chrome
        assert len(p.app.backend.calls) == 2

    replies = ["replace {Search videos} bach\nkey enter", "click {bach - full concert}\ndone"]
    try:
        play(make_app(tmp_path, replies, chrome), story)
    finally:
        chrome.quit()
        site.closing.set()
        site.shutdown()
        site.server_close()


# Next to a game


@pytest.fixture
def start_game(tmp_path):
    """start_game() runs a harmless Windows program under the name of a game. It waits for input for ever."""
    exe = tmp_path / "game" / "cs2.exe"
    exe.parent.mkdir()
    shutil.copy(Path(os.environ["SystemRoot"], "System32", "findstr.exe"), exe)
    games: list[subprocess.Popen] = []

    def _start() -> None:
        quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        game = subprocess.Popen([str(exe), "x"], stdin=subprocess.PIPE, creationflags=0x08000000, **quiet)
        games.append(game)
        wait_until(lambda: "cs2.exe" in processes.running_processes(), "the game in the process list")
        assert game.poll() is None, "the program that plays the game ended"

    yield _start
    for game in games:
        game.kill()
        game.wait()
        game.stdin.close()


class AppProcess:
    """The app in a process of its own, as at home."""

    def __init__(self, folder: Path):
        self.process = subprocess.Popen(
            [sys.executable, __file__, str(folder)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
            env=os.environ | {"PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"},
        )  # fmt: skip
        self.lines: list[str] = []
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.append(line.rstrip())

    def said(self, text: str) -> bool:
        return any(text in line for line in self.lines)

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        self._reader.join(5)
        self.process.stdout.close()


def main(folder: Path) -> None:
    app = make_app(folder)
    app.start(allow_elevated=True)

    def record() -> None:
        app.start_recording()
        print("recording" if app.desktop._recorder.active else "no recording")

    app.ui.call(record)
    app.run()
    print(f"closed, hooks {'left' if app.desktop._recorder.active or app.desktop._settle._hooks else 'gone'}")


def test_a_game_ends_the_app_completely(tmp_path, start_game):
    """In the worst moment: during a recording, when the low-level hooks are installed."""
    app = AppProcess(tmp_path)
    try:
        wait_until(lambda: app.said("recording") or app.process.poll() is not None, "the recording", 40)
        assert app.said("recording") and not app.said("no recording"), app.lines
        assert not hotkey_is_free(HOTKEY) and not hotkey_is_free(STOP)
        assert app.process.pid in processes.process_names()

        start = time.perf_counter()
        start_game()
        wait_until(lambda: app.process.poll() is not None, "the end of the app", 15)
        ms = (time.perf_counter() - start) * 1000
        facts.append(("Start of a game until the app is gone", ms))
        wait_until(lambda: app.said("closed"), "the last line of the app", 2)
        assert app.said("closed, hooks gone"), app.lines
        assert app.process.returncode == 0, app.lines
        assert ms < 5000
        assert hotkey_is_free(HOTKEY) and hotkey_is_free(STOP)
        assert app.process.pid not in processes.process_names()
    except BaseException:
        print("the app said:", *app.lines, sep="\n  ")
        raise
    finally:
        app.close()


def test_the_app_does_not_start_next_to_a_game(tmp_path, start_game):
    start_game()
    app = make_app(tmp_path, make_ui=lambda *_: FakeUI())
    try:
        with pytest.raises(FastcursorError, match="cs2.exe"):
            app.start(allow_elevated=True)
        assert hotkey_is_free(HOTKEY) and hotkey_is_free(STOP)
        assert not app.desktop._recorder.active
    finally:
        app.close()


def test_quit_leaves_nothing_behind(tmp_path, play):
    before = set(threading.enumerate())
    app = make_app(tmp_path)

    def story(p: Player) -> None:
        assert not hotkey_is_free(HOTKEY) and not hotkey_is_free(STOP)
        p.app.submit("quit fastcursor")

    play(app, story)
    assert hotkey_is_free(HOTKEY) and hotkey_is_free(STOP)

    def threads() -> list[str]:
        ours = re.compile("messages|callbacks|guard|worker|recorder|log|pointer|fastcursor-win")
        return [t.name for t in threading.enumerate() if t not in before and ours.match(t.name)]

    end = time.monotonic() + 5
    while threads() and time.monotonic() < end:
        time.sleep(0.02)
    assert not threads()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
