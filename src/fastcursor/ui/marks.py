"""What is on top of all windows: circles, coloured areas and texts from Claude, and the numbers for clicks by voice.

Every click goes through them.
"""

from __future__ import annotations

import sys
import tkinter as tk
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import chain

from ..model import Mark, Rect
from . import win_style
from .panel import reading_ms
from .window import ACCENT, BACKGROUND, BLACK, RED, TEXT, Fonts, Window, fit

SHOW_MS = 9000  # and the time to read the texts
LOOK_MS = 200
PAD, EDGE, GAP = 8, 5, 8  # pixels at 100 % scaling: around what is shown, the line, and to its text
MIN_SIZE, CORNER = 28, 40  # of what is circled, and the largest round corner
TEXT_WIDTH = 360
NOTE_TOP = 64  # below the sign for listening
YELLOW = "#ffe100"
_CLEAR = "#010203"  # Windows leaves out everything in this colour


@dataclass(slots=True)
class _Text:
    lines: str
    box: Rect
    scale: float


class Layer(Window):
    """One window around everything that it shows, empty in between."""

    def __init__(self, root: tk.Tk, fonts: Fonts, alpha: float = 1.0):
        super().__init__(root, fonts, takes_focus=False)
        self.top.configure(highlightthickness=0, bg=_CLEAR)
        self.canvas = tk.Canvas(self.top, bg=_CLEAR, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        if sys.platform == "win32":
            self.top.attributes("-transparentcolor", _CLEAR, "-alpha", alpha)

    def warm(self) -> None:
        super().warm()
        win_style.click_through(self.handle)

    def rebuild(self) -> None: ...  # the canvas is drawn anew each time

    def place(self, area: Rect) -> None:
        """Show the window. From here on the canvas has the coordinates of the screen."""
        self.canvas.configure(scrollregion=(area.left, area.top, area.right, area.bottom))
        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)
        self.top.geometry(f"{area.width}x{area.height}")
        self.show(area.left, area.top)


class Marks:
    """They go away after a while, and when the window that they belong to moves or is not in front any more."""

    def __init__(self, root: tk.Tk, fonts: Fonts):
        self._root, self._fonts = root, fonts
        self._areas, self._lines = Layer(root, fonts, alpha=0.35), Layer(root, fonts)
        self.layers = self._areas, self._lines
        self._marks: list[Mark] = []
        self._front: tuple[int, Rect | None] = 0, None
        self._timers: list[str] = []

    @property
    def shown(self) -> list[Mark]:
        return list(self._marks)

    def add(self, mark: Mark) -> None:
        if not any(m.rect for m in self._marks):
            self._front = _front()
        self._marks.append(mark)
        self._draw()
        self._cancel()
        time = SHOW_MS + reading_ms(" ".join(m.text for m in self._marks))
        self._timers = [self._root.after(time, self.clear), self._root.after(LOOK_MS, self._look)]

    def clear(self, notes: bool = True) -> None:
        """Without `notes`, those that belong to no place stay."""
        if not self._marks:
            return
        self._marks = [] if notes else [m for m in self._marks if not m.rect]
        self._draw()
        if not self._marks:
            self._cancel()

    def _cancel(self) -> None:
        for timer in self._timers:
            self._root.after_cancel(timer)
        self._timers = []

    def _look(self) -> None:
        if any(m.rect for m in self._marks) and _front() != self._front:
            self.clear(notes=False)
        if self._marks:
            self._timers[1:] = [self._root.after(LOOK_MS, self._look)]

    # Drawing

    def _draw(self) -> None:
        for layer in self.layers:
            layer.canvas.delete("all")
        areas = [m.rect for m in self._marks if m.kind == "highlight"]
        for r in areas:
            self._areas.canvas.create_rectangle(r.left, r.top, r.right, r.bottom, fill=YELLOW, width=0)
        self._show(self._areas, areas)

        used: list[Rect] = []
        notes = 0
        for mark in self._marks:
            shape = self._circle(mark.rect) if mark.kind == "circle" else mark.rect
            if shape:
                used.append(shape)
            if mark.text:
                text = self._text(mark, shape, notes, used)
                notes = notes if shape else text.box.bottom
                self._write(text)
                used.append(text.box)
        self._show(self._lines, used)
        if areas:
            self._lines.top.lift()  # the last window that came up is on top, and no text may be under a colour

    def _show(self, layer: Layer, parts: list[Rect]) -> None:
        if not parts:
            layer.hide()
            return
        layer.place(_around(parts))

    def _circle(self, rect: Rect) -> Rect:
        """Draws it around the area. An ellipse does not fit around long or large things: they get round corners."""
        work, scale = self._monitor(rect)
        x, y = rect.center
        wide, high = (max(size, MIN_SIZE * scale) for size in (rect.width, rect.height))
        a, b = (size / 2**0.5 + PAD * scale for size in (wide, high))  # an ellipse through the corners
        fits = work.contains(int(x - a), int(y - b)) and work.contains(int(x + a), int(y + b))
        flat = max(wide, high) > 3 * min(wide, high) or not fits
        if flat:
            a, b = (size / 2 + PAD * scale for size in (wide, high))
        canvas = self._lines.canvas
        for colour, width in ((TEXT, EDGE + 4), (RED, EDGE)):  # the white line shows it on a red ground too
            options = {"outline": colour, "width": round(width * scale)}
            if flat:
                canvas.create_polygon(
                    *_round_corners(x, y, a, b, min(a, b, CORNER * scale)), fill="", smooth=True, **options
                )
            else:
                canvas.create_oval(x - a, y - b, x + a, y + b, **options)
        edge = (EDGE + 4) * scale / 2
        return Rect(*map(round, (x - a - edge, y - b - edge, x + a + edge, y + b + edge)))

    def _text(self, mark: Mark, shape: Rect | None, notes: int, used: list[Rect]) -> _Text:
        """Below what it belongs to, or on another side when there is no room. A note without a place is at the top."""
        work, scale = self._monitor(shape)
        font, pad, gap = self._fonts.get(round(16 * scale)), round(10 * scale), round(GAP * scale)
        lines = fit(font, mark.text, round(TEXT_WIDTH * scale), 8)
        width = max(map(font.measure, (*lines.splitlines(), "Claude"))) + 2 * pad
        head = self._fonts.get(round(12 * scale), True).metrics("linespace")
        height = head + font.metrics("linespace") * len(lines.splitlines()) + 2 * pad
        if not shape:
            x, y = work.left + (work.width - width) // 2, max(work.top + round(NOTE_TOP * scale), notes + gap)
            return _Text(lines, Rect(x, y, x + width, y + height), scale)
        x, y = (middle - size // 2 for middle, size in zip(shape.center, (width, height), strict=True))
        x = max(work.left + gap, min(x, work.right - width - gap))
        sides = [
            (x, shape.bottom + gap),
            (x, shape.top - gap - height),
            (shape.right + gap, y),
            (shape.left - gap - width, y),
        ]
        boxes = [Rect(x, y, x + width, y + height) for x, y in sides]
        boxes = [b for b in boxes if work.contains(b.left, b.top) and work.contains(b.right, b.bottom)]
        inside = work.bottom - height - gap  # the area fills the screen
        first = next(iter(boxes), Rect(x, inside, x + width, inside + height))
        return _Text(lines, next((b for b in boxes if not any(_overlap(b, u) for u in used)), first), scale)

    def _write(self, text: _Text) -> None:
        """Always with this frame and this name, so that nobody takes it for a message of Windows or of a program."""
        canvas, box, scale = self._lines.canvas, text.box, text.scale
        pad, small = round(10 * scale), self._fonts.get(round(12 * scale), True)
        canvas.create_rectangle(
            box.left, box.top, box.right, box.bottom, fill=BACKGROUND, outline=ACCENT, width=round(2 * scale)
        )
        x, y = box.left + pad, box.top + pad
        canvas.create_text(x, y, text="Claude", font=small, fill=ACCENT, anchor="nw")
        canvas.create_text(x, y + small.metrics("linespace"), text=text.lines, font=self._fonts.get(round(16 * scale)),
                           fill=TEXT, anchor="nw")  # fmt: skip

    def _monitor(self, rect: Rect | None) -> tuple[Rect, float]:
        return self._fonts.monitor_at(*(rect.center if rect else (0, 0)))


class Numbers:
    """1, 2, 3 and so on at what can be clicked. They go away when their window moves or another one comes."""

    def __init__(self, root: tk.Tk, fonts: Fonts):
        self._root, self._fonts = root, fonts
        self.layer = Layer(root, fonts)
        self._front: tuple[int, Rect | None] = 0, None
        self._timer = ""
        self.boxes: list[Rect] = []

    def show(self, places: Sequence[Rect]) -> None:
        if self._timer:
            self._root.after_cancel(self._timer)
            self._timer = ""
        canvas, self.boxes = self.layer.canvas, []
        canvas.delete("all")
        if not places:
            self.layer.hide()
            return
        for number, place in enumerate(places, 1):
            self._write(str(number), place)
        self.layer.place(_around(self.boxes))
        self._front = _front()
        self._timer = self._root.after(LOOK_MS, self._look)

    def _write(self, text: str, place: Rect) -> None:
        """At the left edge, in the middle of its height. A number moves right when another one is there."""
        work, scale = self._fonts.monitor_at(*place.center)
        font, pad = self._fonts.get(round(13 * scale), True), round(3 * scale)
        width, height = font.measure(text) + 2 * pad, font.metrics("linespace")
        x = max(work.left, min(place.left, work.right - width))
        y = max(work.top, min(place.center[1] - height // 2, work.bottom - height))
        while (
            any(_overlap(Rect(x, y, x + width, y + height), box) for box in self.boxes) and x + 2 * width < work.right
        ):
            x += width + 1
        self.boxes.append(Rect(x, y, x + width, y + height))
        canvas = self.layer.canvas
        canvas.create_rectangle(x, y, x + width, y + height, fill=YELLOW, outline=BLACK, width=max(round(scale), 1))
        canvas.create_text(x + width // 2, y + height // 2, text=text, font=font, fill=BLACK)

    def _look(self) -> None:
        self._timer = ""
        if _front() != self._front:
            self.show([])
        else:
            self._timer = self._root.after(LOOK_MS, self._look)


def _around(parts: Sequence[Rect]) -> Rect:
    return Rect(
        min(r.left for r in parts) - EDGE,
        min(r.top for r in parts) - EDGE,
        max(r.right for r in parts) + EDGE,
        max(r.bottom for r in parts) + EDGE,
    )


def _overlap(a: Rect, b: Rect) -> bool:
    return a.left < b.right and b.left < a.right and a.top < b.bottom and b.top < a.bottom


def _front() -> tuple[int, Rect | None]:
    handle = win_style.foreground()
    return handle, win_style.rect(handle)


def _round_corners(x: float, y: float, a: float, b: float, r: float) -> list[float]:
    """The corners of a smooth polygon. Two equal ones make a real corner, so each side has its own two points."""
    corners = [
        (x - a + r, y - b), (x + a - r, y - b), (x + a, y - b), (x + a, y - b + r),
        (x + a, y + b - r), (x + a, y + b), (x + a - r, y + b), (x - a + r, y + b),
        (x - a, y + b), (x - a, y + b - r), (x - a, y - b + r), (x - a, y - b),
    ]  # fmt: skip
    return list(chain.from_iterable(corners))
