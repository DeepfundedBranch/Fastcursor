"""Data types shared by every module. No logic that depends on a platform."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import quote

WINDOWS = "windows"
CHROME = "chrome"

ACTIONS = (
    "open_app", "switch_window", "navigate", "click", "drag", "draw", "type", "key", "scroll", "wait_for", "window",
)  # fmt: skip
DIRECTIONS = ("up", "down", "left", "right")
MAX_CORNERS = 60  # of one stroke
_INSIDE = 0.999  # 100 percent is already outside the window

_LEVEL = re.compile(r"(\d{1,3})%")
_WAY = re.compile(rf"({'|'.join(DIRECTIONS)}) (\d{{1,4}})")
_PLACE = r"(\d{1,3}(?:\.\d+)?) (\d{1,3}(?:\.\d+)?)"
_STROKE = re.compile(rf"(line|curve) ({_PLACE}(?:, {_PLACE}){{1,{MAX_CORNERS - 1}}})")
_CURVE_PARTS = 8  # straight parts between two points of a curve
_PARAM = re.compile(r"\{([a-z][a-z0-9_]*)\}")


def params_in(text: str) -> list[str]:
    """Names of the {parameters} in text, in order, without repeats."""
    return list(dict.fromkeys(_PARAM.findall(text)))


def fill(text: str, params: Mapping[str, str]) -> str:
    """Replace {name} with its value. Unknown names raise KeyError. Values are never expanded again."""
    return _PARAM.sub(lambda m: params[m[1]], text)


def drag_level(text: str) -> float | None:
    """0.7 for the end "70%" of a drag, which is a place on a slider. None for every other text."""
    match = _LEVEL.fullmatch(text)
    return int(match[1]) / 100 if match and int(match[1]) <= 100 else None


def drag_way(text: str) -> tuple[int, int] | None:
    """(200, 0) for the end "right 200" of a drag, in pixels of the screen. None for every other text."""
    match = _WAY.fullmatch(text)
    if not match or not (length := int(match[2])):
        return None
    x, y = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}[match[1]]
    return x * length, y * length


def stroke(text: str) -> list[tuple[float, float]]:
    """The way of the pointer for "line 10 20, 30 40" or "curve ...", as fractions of the window. [] for other text.

    A curve goes smoothly through its points. When the last point is the first one, it has no corner there either.
    """
    match = _STROKE.fullmatch(text)
    points = [tuple(float(n) / 100 for n in place.split()) for place in match[2].split(", ")] if match else []
    if any(n > 1 for point in points for n in point):
        return []
    if match and match[1] == "curve" and len(points) > 2:
        points = _smooth(points)
    return [(min(x, _INSIDE), min(y, _INSIDE)) for x, y in points]


def _smooth(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """A Catmull-Rom curve."""
    closed = points[0] == points[-1]
    row = [points[-2] if closed else points[0], *points, points[1] if closed else points[-1]]
    way = [points[0]]
    for i in range(1, len(points)):
        a, b, c, d = row[i - 1 : i + 3]
        for part in range(1, _CURVE_PARTS + 1):
            t = part / _CURVE_PARTS
            x, y = (
                (2 * q + (r - p) * t + (2 * p - 5 * q + 4 * r - s) * t**2 + (3 * q - p - 3 * r + s) * t**3) / 2
                for p, q, r, s in zip(a, b, c, d, strict=True)
            )
            way.append((max(0.0, min(1.0, x)), max(0.0, min(1.0, y))))
    return way


def drag_end(text: str) -> str:
    """The end of a drag in words, for the user."""
    return f"{text} pixels" if drag_way(text) else f"to {text}"


# Roles that show something or hold other elements. Nobody means them with "click".
PASSIVE = frozenset(
    "text statictext label image graphic heading group pane window titlebar toolbar statusbar separator "
    "list table region progressbar".split()
)


@dataclass(frozen=True, slots=True)
class Rect:
    """Physical screen pixels. The virtual desktop can have negative coordinates."""

    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


@dataclass(slots=True)
class Element:
    """One thing on the screen, as read from UI Automation or from a web page."""

    role: str  # lower case ARIA-like name: button, edit, link, checkbox, combobox, listitem, menuitem, tab, ...
    name: str
    automation_id: str = ""  # UI Automation AutomationId, or the DOM id
    window: str = ""  # window title, or page title
    app: str = ""  # process name in lower case, for example "notepad.exe"
    surface: str = WINDOWS
    rect: Rect | None = None  # screen pixels on Windows, viewport CSS pixels in Chrome
    enabled: bool = True
    focused: bool = False
    password: bool = False
    value: str = ""  # never filled for password fields
    submits: str = ""  # name of the button that Enter presses from here: the default of the form or dialog
    dialog: str = ""  # text of the dialog that the element is in, for the safety rules, else ""
    handle: Any = field(default=None, repr=False, compare=False)  # private to the surface that made it


@dataclass(frozen=True, slots=True)
class Target:
    """How a saved step finds its element again."""

    role: str = ""
    name: str = ""
    automation_id: str = ""
    window: str = ""
    app: str = ""
    surface: str = WINDOWS
    point: tuple[float, float] | None = None  # last resort: fraction (0..1) of the window or viewport

    def fill(self, params: Mapping[str, str]) -> Target:
        return replace(self, name=fill(self.name, params), window=fill(self.window, params))

    def describe(self) -> str:
        label = self.name or self.automation_id
        if label:
            return f'{self.role or "element"} "{label}"'
        if self.role:
            return self.role
        return f"point {self.point[0]:.0%}, {self.point[1]:.0%}" if self.point else "element"


@dataclass(slots=True)
class Step:
    """One action. The meaning of `text` depends on the action:

    open_app       app name                 switch_window  window title or app name
    navigate       http(s) address          type           the text to type
    key            keys, "ctrl+shift+t"     scroll         up, down, left or right
    window         minimize, maximize, restore or close (the active window)
    drag           where to, when it is no element: "70%" on a slider, or "right 200" in pixels
    draw           "line 10 20, 30 40" or "curve ...": points in percent of the window. The target names the window
    click, wait_for  not used
    `amount` is the number of clicks (click) or wheel notches (scroll).
    """

    action: str
    target: Target | None = None
    text: str = ""
    amount: int = 1
    button: str = "left"  # left, right or middle
    replace: bool = False  # type: replace the current content of the field
    surface: str = ""  # key and scroll: "" means whichever surface is active
    onto: Target | None = None  # drag: the element to drop on

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise ValueError(f"unknown action: {self.action!r}")

    def fill(self, params: Mapping[str, str]) -> Step:
        values = params
        if self.action == "navigate" and not self.text.startswith("{"):  # "{url}" is a whole address
            values = {name: quote(value, safe="") for name, value in params.items()}
        return replace(
            self,
            text=fill(self.text, values),
            target=self.target.fill(params) if self.target else None,
            onto=self.onto.fill(params) if self.onto else None,
        )

    def params(self) -> list[str]:
        targets = [part for t in (self.target, self.onto) if t for part in (t.name, t.window)]
        return params_in(" ".join((self.text, *targets)))

    def describe(self) -> str:
        """Short text for the status panel."""
        where = self.target.describe() if self.target else ""
        match self.action:
            case "open_app":
                return f"Open {self.text}"
            case "switch_window":
                return f"Switch to {self.text}"
            case "navigate":
                return f"Go to {self.text}"
            case "click":
                verb = {"right": "Right-click", "middle": "Middle-click"}.get(self.button, "Click")
                return f"{'Double-click' if self.amount == 2 else verb} {where}"
            case "drag":
                return f"Drag {where} {'onto ' + self.onto.describe() if self.onto else drag_end(self.text)}"
            case "draw":
                return f"Draw a {self.text.partition(' ')[0]}"
            case "type":
                shown = self.text if len(self.text) <= 40 else self.text[:39] + "…"
                return f'Type "{shown}"' + (f" in {where}" if where else "")
            case "key":
                return f"Press {self.text}"
            case "scroll":
                return f"Scroll {self.text}"
            case "window":
                return f"{self.text.capitalize()} the window"
            case _:
                return f"Wait for {where}"


@dataclass(frozen=True, slots=True)
class Mark:
    """Something that Claude shows to the user on top of all windows."""

    kind: str  # circle, highlight or note
    text: str = ""
    rect: Rect | None = None  # on the screen. A note without one has a fixed place


@dataclass(slots=True)
class Route:
    """A saved command. `template` can hold {parameters}: "search {query} on youtube"."""

    name: str
    template: str
    steps: list[Step]
    aliases: list[str] = field(default_factory=list)  # more templates with the same parameters
    path: str = ""  # file path, "" when not saved yet

    @property
    def params(self) -> list[str]:
        return params_in(self.template)

    @property
    def templates(self) -> list[str]:
        return [self.template, *self.aliases]


@dataclass(frozen=True, slots=True)
class WindowInfo:
    handle: int
    title: str
    app: str  # process name in lower case
    pid: int = 0
    rect: Rect | None = None


@dataclass(frozen=True, slots=True)
class AppEntry:
    name: str
    launch_id: str  # private to the desktop: an AppUserModelID


@dataclass(frozen=True, slots=True)
class Monitor:
    rect: Rect
    scale: float  # 1.0, 1.25, 1.5, ...
    primary: bool = False


@dataclass(slots=True)
class RecordedEvent:
    """What the recorder saw. Typed characters are never stored, only the field's text before and after."""

    kind: str  # click, text, key, scroll, window, navigate
    element: Element | None = None
    window: WindowInfo | None = None
    before: str = ""  # text: content of the field before typing
    after: str = ""  # text: content of the field after typing
    keys: str = ""  # key: "ctrl+s"
    direction: str = ""  # scroll
    amount: int = 1  # clicks or notches
    button: str = "left"
    point: tuple[float, float] | None = None  # click: fraction of the window or viewport
    url: str = ""  # navigate


@dataclass(slots=True)
class StepResult:
    step: Step
    ok: bool
    error: str = ""
    method: str = ""  # how it was done: invoke, set_value, send_input, cdp, ...
    ms: dict[str, float] = field(default_factory=dict)  # guard, find, confirm, act, settle, total


@dataclass(slots=True)
class RunResult:
    ok: bool
    outcome: str  # done, failed, stopped, declined, blocked
    results: list[StepResult] = field(default_factory=list)
    error: str = ""

    @property
    def steps(self) -> list[Step]:
        """The steps that worked, in order. This is what gets saved as a route."""
        return [r.step for r in self.results if r.ok]


@dataclass(slots=True)
class Status:
    """What the status panel shows. Only facts: no estimates and no invented progress."""

    goal: str = ""
    step: str = ""
    step_number: int = 0
    step_total: int = 0  # 0 when unknown
    model: str = ""  # "" when Claude is not in use
    calls_today: int = 0
    state: str = "idle"  # idle, running, paused, waiting, done, failed, stopped, recording
    message: str = ""
    started: float = 0.0  # time.monotonic()
