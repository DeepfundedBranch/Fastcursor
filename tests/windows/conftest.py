"""Fixtures for the tests of the whole `Desktop` on real programs, and a look at the screen when a test fails."""

from __future__ import annotations

import base64
import contextlib
import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from fastcursor.errors import NotAnswering
from fastcursor.model import Target
from fastcursor.win import create_desktop, windows

if sys.platform != "win32":
    collect_ignore_glob = ["test_*.py"]

POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows"), r"System32\WindowsPowerShell\v1.0\powershell.exe")


def until(condition, limit_s: float = 5.0):
    """Ask again until the answer is true. Returns the last answer in any case."""
    end = time.monotonic() + limit_s
    while True:
        try:
            if (answer := condition()) or time.monotonic() > end:
                return answer
        except NotAnswering:  # the app asks again too
            if time.monotonic() > end:
                raise
        time.sleep(0.01)


class Program:
    """A program that this test started, with its window."""

    def __init__(self, desktop, *command: str | Path):
        self.desktop, self.window, self.lines = desktop, None, []
        self.process = subprocess.Popen(
            [str(part) for part in command],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8-sig", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.append(line.rstrip())

    def wait_for_window(self, limit_s: float = 40):
        self.window = until(self._find_window, limit_s)
        assert self.window, f"no window. Exit code {self.process.poll()}, output: {self.lines}"
        return self

    def _find_window(self):
        return next((w for w in self.desktop.windows() if w.pid == self.process.pid), None)

    def to_front(self) -> None:
        """In front, without open menus or dialogs and with an empty log."""
        assert self.desktop.activate(self.window), f"in front is {self.desktop.foreground()}"

        def closed() -> bool:
            front = self.desktop.foreground()
            if front and front.handle == self.window.handle and not windows.popups(front.handle):
                return True
            self.desktop.press("esc")
            return False

        assert until(closed), f"in front is {self.desktop.foreground()}"
        self.lines.clear()

    def logged(self, text: str, limit_s: float = 5.0) -> bool:
        return until(lambda: text in self.lines, limit_s)

    def find(self, role: str = "", name: str = "", id: str = "", limit_s: float = 5.0):
        """Waits, because a window can be visible before it is complete."""
        target = Target(role=role, name=name, automation_id=id)
        found = until(lambda: self.desktop.find(target), limit_s)
        assert found, f"{target.describe()} not found"
        return found

    def end(self) -> None:
        self.process.kill()
        self.process.wait(10)
        self._reader.join(5)


@pytest.fixture(scope="module")
def desktop():
    desktop = create_desktop()
    desktop.start()
    yield desktop
    desktop.close()


@pytest.fixture(scope="module")
def start_testapp(desktop):
    """start_testapp(*arguments) starts testapp.ps1 and waits for its window. It ends after the last test."""
    with contextlib.ExitStack() as stack:

        def start(*arguments: str) -> Program:
            script = Path(__file__).with_name("testapp.ps1")
            options = ("-NoProfile", "-ExecutionPolicy", "Bypass", "-STA", "-File")
            program = Program(desktop, POWERSHELL, *options, script, *arguments)
            stack.callback(program.end)
            assert program.logged("ready", 40), f"exit code {program.process.poll()}, output: {program.lines}"
            return program.wait_for_window()

        yield start


@pytest.fixture(scope="module")
def shared_testapp(start_testapp):
    return start_testapp()


@pytest.fixture
def testapp(shared_testapp):
    shared_testapp.to_front()
    return shared_testapp


@pytest.fixture
def notepad(desktop):
    program = Program(desktop, "notepad.exe")
    try:
        program.wait_for_window().to_front()
        yield program
    finally:
        program.end()


@pytest.fixture
def show(capsys):
    """print() that also reaches the log of a test that passes."""

    def show(*values) -> None:
        with capsys.disabled():
            print("\n   ", *values, end="", flush=True)

    return show


@pytest.fixture
def picture(show):
    """Puts a picture into the log, as text, when the run is for looking at it."""

    def picture(name: str, image) -> None:
        if os.environ.get("FASTCURSOR_TEST_PICTURES"):
            out = io.BytesIO()
            image.convert("RGB").save(out, "JPEG", quality=60)
            show(f"PICTURE {name} {base64.b64encode(out.getvalue()).decode()}")

    return picture


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.when == "call" and report.failed and (desktop := item.funcargs.get("desktop")):
        with contextlib.suppress(Exception):  # the failure of the test matters, not one in here
            report.sections.append(("The screen when the test failed", describe(desktop, item.funcargs)))
    return report


def describe(desktop, fixtures) -> str:
    lines = [f"in front: {desktop.foreground()}", *(f"window: {w}" for w in desktop.windows())]
    lines += [f"log of {name}: {p.lines}" for name, p in fixtures.items() if isinstance(p, Program)]
    front = windows.foreground_handle()
    lines += [f"popup: {h} {windows.class_name(h)} {windows.rect(h)}" for h in windows.popups(front)]
    try:
        lines += [f"focused: {desktop.focused()}", *map(str, desktop.elements())]
    except Exception as e:
        lines.append(f"elements() failed: {e!r}")
    return "\n".join(lines)
