"""Dragging and the visible mouse: the executor with the real mouse, on real programs and on a page in Chrome."""

from __future__ import annotations

import functools
import http.server
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fakes import FakeUI

from fastcursor import safety
from fastcursor.chrome import Chrome, find_chrome
from fastcursor.config import Settings
from fastcursor.control import RunControl
from fastcursor.errors import Stopped
from fastcursor.executor import Executor
from fastcursor.model import CHROME, Step, Target
from fastcursor.steplog import StepLog

pytestmark = [pytest.mark.windows, pytest.mark.timeout(120)]
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

from conftest import until  # noqa: E402

from fastcursor.win import input as sent  # noqa: E402

PARCEL, SHELF = Target(automation_id="parcel"), Target(automation_id="shelf")


@pytest.fixture
def rig(desktop, tmp_path, monkeypatch):
    log = StepLog(tmp_path / "logs")
    monkeypatch.setattr(safety, "_SHELLS", frozenset())  # the test window belongs to PowerShell

    def make(browser=None, visible=False) -> Executor:
        settings = Settings(tmp_path, visible_mouse=visible)
        executor = Executor(desktop, browser, FakeUI(confirm=False), RunControl(), settings, log)
        desktop.begin_command()
        return executor

    yield make
    desktop.end_command()
    log.close()
    assert not sent.GetAsyncKeyState(1) & 0x8000, "the left button is still down"


class Trail:
    """Where the pointer was, as seen from outside."""

    def __enter__(self):
        self.places, self._go = [], True
        self._thread = threading.Thread(target=self._watch)
        self._thread.start()
        return self

    def _watch(self):
        while self._go:
            if not self.places or self.places[-1] != sent.cursor():
                self.places.append(sent.cursor())
            time.sleep(0.002)

    def __exit__(self, *_):
        self._go = False
        self._thread.join()


def push_mouse(x: int, y: int) -> None:
    """What a hand does: a movement, not a place."""
    sent._send([sent._mouse(0x0001, x, y)])


def during_the_drag(act) -> threading.Thread:
    """Calls act() when the left button is down and the pointer is on its way."""

    def wait():
        until(lambda: sent.GetAsyncKeyState(1) & 0x8000, 20)
        start = sent.cursor()
        until(lambda: abs(sent.cursor()[0] - start[0]) > 10, 2)
        act()

    thread = threading.Thread(target=wait)
    thread.start()
    return thread


# Windows programs


def test_drag_and_drop(rig, testapp, show):
    result = rig().run_step(Step("drag", PARCEL, onto=SHELF))
    assert testapp.logged("dropped parcel") and testapp.logged("drag ended Move"), testapp.lines
    show(f"drag and drop: {result.ms}")


def volume_of(testapp) -> int:
    """What the program itself says, from 0 to 200."""
    return next((int(line.split()[1]) for line in reversed(testapp.lines) if line.startswith("volume ")), -1)


@pytest.mark.parametrize("level", [70, 0, 100, 30])
def test_slider_to_a_level(rig, desktop, testapp, show, level):
    volume = testapp.find("slider", "Volume")
    show(f"{volume.rect}, value {volume.value}, knob at {desktop.uia.knob(volume)}")
    rig().run_step(Step("drag", Target("slider", "Volume"), f"{level}%"))
    until(lambda: abs(volume_of(testapp) - 2 * level) <= 10, 2)
    show(f"{level}% became {volume_of(testapp) / 2}%")
    assert abs(volume_of(testapp) - 2 * level) <= 10


def test_slider_by_pixels(rig, testapp):
    executor = rig()
    executor.run_step(Step("drag", Target("slider", "Volume"), "20%"))
    before = volume_of(testapp)
    executor.run_step(Step("drag", Target("slider", "Volume"), "right 60"))
    assert until(lambda: 35 < volume_of(testapp) - before < 65, 2), testapp.lines


def test_stop_drops_nothing(rig, testapp):
    executor = rig()
    start = testapp.find(id="parcel").rect.center
    during_the_drag(executor.control.stop)
    with pytest.raises(Stopped):
        executor.run_step(Step("drag", PARCEL, onto=SHELF))
    assert testapp.logged("drag ended None") and "dropped parcel" not in testapp.lines, testapp.lines
    assert until(lambda: sent.cursor() == start, 1)


def test_a_hand_on_the_mouse_pauses_and_the_drag_starts_again(rig, testapp):
    executor = rig()
    states = []
    executor.control.on_change = states.append

    def hand():
        for _ in range(6):
            push_mouse(0, 8)
            time.sleep(0.01)
        until(lambda: executor.control.paused, 1)
        time.sleep(0.2)
        assert "dropped parcel" not in testapp.lines
        executor.control.resume()

    person = during_the_drag(hand)
    executor.run_step(Step("drag", PARCEL, onto=SHELF))
    person.join()
    assert states == ["paused", "running"]
    assert testapp.logged("dropped parcel"), testapp.lines


def test_a_file_into_a_folder(rig, desktop, tmp_path, show):
    """In the real Explorer."""
    place = tmp_path / "fastcursor files"
    (place / "Archive").mkdir(parents=True)
    (place / "report.txt").write_text("x")
    subprocess.Popen(["explorer.exe", str(place)])
    window = until(lambda: next((w for w in desktop.windows() if w.title.startswith(place.name)), None), 30)
    assert window, desktop.windows()
    try:
        assert desktop.activate(window)
        listed = until(lambda: [e for e in desktop.elements() if e.role == "listitem"], 15)
        names = [e.name for e in listed]
        [file] = [n for n in names if n.startswith("report")]
        step = Step("drag", Target("listitem", file), onto=Target("listitem", "Archive"))
        result = rig().run_step(step)
        assert until(lambda: (place / "Archive" / "report.txt").exists(), 10), list(place.rglob("*"))
        show(f"file into a folder: {result.ms}")
    finally:
        desktop.window_command(window, "close")


# The visible mouse


def test_the_pointer_moves_to_the_button_and_clicks(rig, testapp, show):
    executor = rig(visible=True)
    sent._point_and_send(testapp.window.rect.right - 20, testapp.window.rect.top + 200, [])
    button = testapp.find("button", "Save")
    with Trail() as trail:
        result = executor.run_step(Step("click", Target("button", "Save")))
    assert result.method == "send_input" and testapp.logged("save")
    assert trail.places[-1] == button.rect.center and len(trail.places) > 5, trail.places
    show(f"visible click: {result.ms}, {len(trail.places)} places")
    rig(visible=False).run_step(Step("click", Target("button", "Save")))
    assert sent.cursor() == button.rect.center  # the direct way leaves the pointer alone


# A page in Chrome


@pytest.fixture(scope="module")
def chrome(tmp_path_factory):
    if not find_chrome():
        pytest.skip("Chrome is not installed")
    chrome = Chrome(tmp_path_factory.mktemp("chrome") / "profile")
    yield chrome
    chrome.quit()


@pytest.fixture(scope="module")
def site():
    handler = functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(Path(__file__).parents[1] / "pages")
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def on_page(name: str, role: str = "") -> Target:
    return Target(role, name, surface=CHROME)


def said(chrome) -> str:
    world = chrome._tab().world
    return chrome._run(world, "document.getElementById('log').textContent")["value"]


@pytest.fixture
def zoom(chrome):
    """zoom(1.5) makes the page larger, with the keys of the browser."""
    ratio = lambda: chrome._run(chrome._tab().world, "devicePixelRatio")["value"]  # noqa: E731

    def to(wanted: float) -> None:
        while (before := ratio()) < wanted:
            sent.press("ctrl++")
            assert until(lambda: ratio() > before), f"the zoom stays at {before}"
        assert ratio() == wanted

    yield to
    sent.press("ctrl+0")
    until(lambda: ratio() == 1)


@pytest.mark.parametrize("size", [1, 1.5])
def test_drag_on_a_page(rig, chrome, site, show, zoom, size):
    executor = rig(chrome)
    executor.run_step(Step("navigate", text=f"{site}/drag.html"))
    zoom(size)
    executor.run_step(Step("drag", on_page("Card"), onto=on_page("Done list")))
    assert until(lambda: said(chrome) == "dropped card"), said(chrome)
    executor.run_step(Step("drag", on_page("Volume", "slider"), "70%"))
    assert until(lambda: abs(int(said(chrome).removeprefix("volume ")) - 140) <= 6), said(chrome)
    executor.run_step(Step("drag", on_page("Brightness"), "50%"))
    assert until(lambda: abs(int(said(chrome).removeprefix("brightness ")) - 50) <= 4), said(chrome)
    show(f"at {size:.0%} the last level is {said(chrome)}")


def test_drag_on_a_page_that_is_busy(rig, chrome, site, show):
    """It answers nothing for longer than the whole movement."""
    executor = rig(chrome)
    executor.run_step(Step("navigate", text=f"{site}/drag.html"))
    busy = "() => { const end = performance.now() + 900; while (performance.now() < end); }"
    chrome._run(chrome._tab().world, f"document.addEventListener('pointerdown', {busy}, {{once: true}})")
    result = executor.run_step(Step("drag", on_page("Card"), onto=on_page("Done list")))
    assert until(lambda: said(chrome) == "dropped card"), said(chrome)
    show(f"drag on a busy page: {result.ms}")


def test_visible_click_on_a_page(rig, chrome, site, show):
    executor = rig(chrome, visible=True)
    executor.run_step(Step("navigate", text=f"{site}/main.html"))
    with Trail() as trail:
        result = executor.run_step(Step("click", on_page("Counter")))
    assert result.method == "send_input" and until(lambda: said(chrome) == "click 1"), said(chrome)
    executor.run_step(Step("click", on_page("Counter"), button="right"))
    assert until(lambda: said(chrome) == "right"), said(chrome)
    show(f"visible click on a page: {result.ms}, {len(trail.places)} places")
