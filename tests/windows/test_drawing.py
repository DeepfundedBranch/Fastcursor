"""Strokes with the real mouse on a drawing program and on a page, and pictures of the screen."""

from __future__ import annotations

import io
import itertools
import json
import math
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from fastcursor.errors import Stopped
from fastcursor.model import CHROME, Rect, Step, Target, stroke

pytestmark = [pytest.mark.windows, pytest.mark.timeout(150)]
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

from conftest import Program, until  # noqa: E402
from test_mouse import chrome, during_the_drag, rig, said, site  # noqa: E402, F401

SHAPES = [
    "line 20 30, 70 30, 70 70, 20 70, 20 30",
    "line 25 75, 45 25, 65 75",
    "curve 50 30, 65 50, 50 70, 35 50, 50 30",
]


def far_from(way, point) -> float:
    """The distance of a point from a line through several places."""

    def one(a, b) -> float:
        (ax, ay), (bx, by), (x, y) = a, b, point
        length = (bx - ax) ** 2 + (by - ay) ** 2
        part = max(0, min(1, ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / length)) if length else 0
        return math.dist(point, (ax + part * (bx - ax), ay + part * (by - ay)))

    return min(one(a, b) for a, b in itertools.pairwise(way))


def check(drawn, wanted) -> tuple[float, float]:
    """How far the drawing is from the shape, and the corners of the shape from the drawing."""
    outside = max(far_from(wanted, point) for point in drawn)
    missed = max(far_from(drawn, point) for point in wanted)
    return round(outside, 1), round(missed, 1)


def pixels(text: str, area: Rect) -> list[tuple[float, float]]:
    return [(area.left + x * area.width, area.top + y * area.height) for x, y in stroke(text)]


@pytest.fixture
def paper(desktop):
    """The window of a drawing program that needs `delay` seconds for each movement."""
    programs = []

    def start(delay: float) -> Program:
        script = Path(__file__).with_name("draw_window.py")
        program = Program(desktop, sys.executable, script, str(delay)).wait_for_window()
        programs.append(program)
        assert desktop.activate(program.window)
        return program

    yield start
    for program in programs:
        program.end()


@pytest.mark.parametrize("delay", [0, 0.03])
def test_a_stroke_hits_every_corner(rig, desktop, paper, show, delay):  # noqa: F811
    program, executor = paper(delay), rig()
    area = desktop.foreground().rect
    for n, shape in enumerate(SHAPES, 1):
        target = Target(window="fastcursor drawing", point=(0.2, 0.3))
        start = time.perf_counter()
        result = executor.run_step(Step("draw", target, shape))
        assert result.method == "send_input"
        assert until(lambda n=n: len(program.lines) == n), program.lines
        outside, missed = check(json.loads(program.lines[-1]), pixels(shape, area))
        show(f"{shape[:12]}… with {delay} s: {time.perf_counter() - start:.2f} s, {outside} and {missed} pixels off")
        assert outside <= 2 and missed <= 2


def test_a_stroke_on_a_page(rig, chrome, site, show):  # noqa: F811
    executor = rig(chrome)
    executor.run_step(Step("navigate", text=f"{site}/draw.html"))
    width, height = chrome.size()
    for n, shape in enumerate(SHAPES, 1):
        start = time.perf_counter()
        executor.run_step(Step("draw", Target(point=(0.2, 0.3), surface=CHROME), shape))
        assert until(lambda n=n: len(json.loads(said(chrome))) == n), said(chrome)
        drawn = json.loads(said(chrome))[-1]
        outside, missed = check(drawn, pixels(shape, Rect(0, 0, round(width), round(height))))
        show(f"{shape[:12]}… on a page: {time.perf_counter() - start:.2f} s, {outside} and {missed} pixels off")
        assert outside <= 4 and missed <= 4


def test_stop_ends_a_stroke_on_the_way(rig, desktop, paper):  # noqa: F811
    program, executor = paper(0), rig()
    during_the_drag(executor.control.stop)
    with pytest.raises(Stopped):
        executor.run_step(Step("draw", Target(window="fastcursor drawing", point=(0.2, 0.3)), SHAPES[0]))
    assert until(lambda: len(program.lines) == 1)
    assert len(json.loads(program.lines[0])) < 60


def test_a_picture_of_each_monitor(desktop):
    pictures = [Image.open(io.BytesIO(picture)) for picture in desktop.screen_pictures(5000)]
    main, *others = sorted(desktop.monitors(), key=lambda m: not m.primary)
    assert [p.size for p in pictures] == [(m.rect.width, m.rect.height) for m in (main, *others)]
