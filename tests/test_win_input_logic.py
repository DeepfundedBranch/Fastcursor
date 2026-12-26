"""The parts of fastcursor.win that need no Windows: numbers, event lists, and the logic of the recorder."""

from __future__ import annotations

import ctypes
import itertools
import math
import threading
import time
from types import SimpleNamespace

import pytest

from fastcursor.errors import ActionFailed
from fastcursor.model import CHROME, Element, Rect, WindowInfo
from fastcursor.win import input as sent
from fastcursor.win import recorder, winapi
from fastcursor.win.recorder import TYPING, Recorder, classify, fraction, same_field, typed_address
from fastcursor.win.settle import SettleWatcher

# Struct layouts


@pytest.mark.parametrize(
    "struct, size",
    [("INPUT", 40), ("MSLLHOOKSTRUCT", 32), ("KBDLLHOOKSTRUCT", 24), ("MSG", 48), ("WNDCLASSEXW", 80)],
)
def test_struct_sizes(struct, size):
    assert ctypes.sizeof(getattr(winapi, struct)) == size


# Mouse


@pytest.mark.parametrize(
    "origin, size",
    [(0, 1024), (0, 768), (0, 4480), (0, 1440), (-1920, 4480), (-1080, 2520), (-3840, 7680), (0, 1), (-7, 11520)],
)
def test_every_pixel_survives_the_rounding(origin, size):
    for pixel in range(origin, origin + size):
        n = sent.normalise(pixel, origin, size)
        assert 0 <= n <= 65535
        assert n * size // 65536 + origin == pixel
        assert n * size // 65535 + origin == pixel  # the scale that the documentation suggests


class Windows:
    """Records what goes to SendInput. The pointer moves like the real one."""

    def __init__(self, monkeypatch):
        self.events: list = []
        self.sizes: list[int] = []
        self.accept = True
        self.held: set[int] = set()
        self.place: tuple[int, int] | None = (5, 5)
        self.metrics = {23: 0, 76: -1920, 77: 0, 78: 4480, 79: 1440}
        self.layout = {"a": 0x41, "?": 0x1BF, "@": 0x632, "ą": 0x641}
        for name, fake in {
            "SendInput": self.send,
            "GetCursorPos": self.cursor,
            "GetSystemMetrics": self.metrics.get,
            "GetAsyncKeyState": lambda vk: -0x8000 if vk in self.held else 0,
            "GetForegroundWindow": lambda: 1,
            "GetWindowThreadProcessId": lambda window, pid: 1,
            "GetKeyboardLayout": lambda thread: 1,
            "MapVirtualKeyW": lambda vk, kind: vk + 1,
            "VkKeyScanExW": lambda char, layout: self.layout.get(char, -1),
            "MonitorFromPoint": lambda point, flags: -1920 <= point.x < 2560 and 0 <= point.y < 1440,
        }.items():
            monkeypatch.setattr(sent, name, fake)
        monkeypatch.setattr(sent, "_left_at", ())
        monkeypatch.setattr(sent, "_held_from", None)
        self.trail: list = []  # every place of the pointer
        self.now = 0.0
        self.on_sleep = lambda: None
        monkeypatch.setattr(sent, "time", SimpleNamespace(perf_counter=lambda: self.now, sleep=self.sleep))

    def sleep(self, seconds):
        self.now += seconds
        self.on_sleep()

    def send(self, count, events, size):
        assert size == 40 and len(events) == count
        if not self.accept:
            return 0
        self.sizes.append(count)
        for e in events:
            if e.type == 1:
                self.events.append((e.ki.wVk, e.ki.wScan, e.ki.dwFlags))
            else:
                self.events.append((e.mi.dwFlags, ctypes.c_int32(e.mi.mouseData).value))
                if e.mi.dwFlags & 0x8000 and self.place:
                    self.place = (e.mi.dx * 4480 // 65536 - 1920, e.mi.dy * 1440 // 65536)
                    self.trail.append(self.place)
        return count

    def cursor(self, pointer):
        if self.place:
            pointer._obj.x, pointer._obj.y = self.place
        return bool(self.place)


@pytest.fixture
def win(monkeypatch):
    return Windows(monkeypatch)


MOVE = (0xC001, 0)


def test_click_is_one_piece(win):
    sent.click(-1920, 1439, count=2)
    assert win.events == [MOVE, (2, 0), (4, 0), (2, 0), (4, 0)]
    assert win.sizes == [5]
    assert sent.cursor() == (-1920, 1439)


def test_swapped_buttons(win):
    win.metrics[23] = 1
    sent.click(0, 0)
    sent.click(0, 0, "right")
    sent.click(0, 0, "middle")
    assert [e[0] for e in win.events if e != MOVE] == [8, 16, 2, 4, 32, 64]


def test_no_click_outside_of_the_monitors(win):
    with pytest.raises(ActionFailed, match="2560, 0"):
        sent.click(2560, 0)
    assert win.events == []


def test_wheel(win):
    sent.wheel("down", 2)
    sent.wheel("right", 1, 10, 10)
    assert win.events == [(0x800, -120), (0x800, -120), MOVE, (0x1000, 120)]


def yes():
    return True


def test_glide_is_visible_and_ends_on_the_pixel(win):
    assert sent.glide(1505, 1000, yes)
    assert win.trail[-1] == (1505, 1000) and win.trail == sorted(win.trail)
    assert 20 < len(win.trail) < 40 and 0.15 < win.now < 0.25
    assert not sent.user_moved_pointer(1)
    before = win.now
    assert sent.glide(1505, 1000, yes) and win.now == before  # it is there already


def test_the_user_who_moves_the_mouse_during_a_glide_is_seen(win):
    seen = []

    def push():
        win.place = (win.place[0], win.place[1] + 3)  # a slow hand: 3 pixels per step
        seen.append(sent.user_moved_pointer(12))

    win.on_sleep = push
    assert not sent.glide(1505, 5, lambda: not any(seen))
    assert len(seen) == 4
    win.on_sleep = lambda: seen.append(sent.user_moved_pointer(1))  # nobody moves it
    seen.clear()
    assert sent.glide(5, 5, yes) and not any(seen)


def test_a_late_pointer_is_not_the_user(win, monkeypatch):
    """Windows can report the old place for a moment."""
    real, seen = [(5, 5), (5, 5)], []
    monkeypatch.setattr(sent, "_position", lambda: real[-2])
    monkeypatch.setattr(sent, "_send", lambda events: real.append((events[0].mi.dx * 4480 // 65536 - 1920, 5)))
    win.on_sleep = lambda: seen.append(sent.user_moved_pointer(12))
    assert sent.glide(1505, 5, yes) and not any(seen)
    assert real[-1] == (1505, 5)


DOWN, UP = (2, 0), (4, 0)


def test_drag(win):
    waits = []
    assert sent.drag((100, 100), (900, 300), yes, lambda: waits.append((win.now, win.trail[-1])))
    (moved, there), (rested, still_there) = waits
    assert {there, still_there} <= {(900, 300), (899, 299)} and 0.3 < moved < rested - 0.05
    assert win.events[:2] == [MOVE, DOWN] and win.events[-2:] == [MOVE, UP]
    assert [e for e in win.events if e != MOVE] == [DOWN, UP]
    assert win.trail[0] == (100, 100) and win.trail[-1] == (900, 300) and len(win.trail) > 30
    assert 0.4 < win.now < 0.6
    sent.let_go()  # nothing is held any more
    assert win.events[-1] == UP and win.events.count(UP) == 1


def test_a_stopped_drag_goes_back_before_it_lets_go(win):
    assert not sent.drag((100, 100), (900, 300), lambda: win.now < 0.2, yes)
    assert win.trail[-1] == (100, 100) and max(win.trail) > (300, 0)
    assert win.events[-2:] == [MOVE, UP]
    win.events.clear()
    assert not sent.drag((100, 100), (900, 300), lambda: False, yes)  # stopped before it began
    assert win.events == []
    with pytest.raises(ActionFailed, match="not on any screen"):
        sent.drag((100, 100), (9000, 300), yes, yes)
    assert win.events == []


def test_the_app_that_closes_ends_the_drag(win):
    win.on_sleep = lambda: win.now > 0.2 and sent.let_go()
    assert not sent.drag((100, 100), (900, 300), yes, yes)
    assert [e for e in win.events if e != MOVE] == [DOWN, UP]
    assert win.trail[-1] != (900, 300) or win.events[-1] == MOVE


def test_an_error_during_a_drag_lets_go(win):
    def broken():
        if win.now > 0.2:
            raise RuntimeError("bug")
        return True

    with pytest.raises(RuntimeError):
        sent.drag((100, 100), (900, 300), broken, yes)
    assert win.events[-1] == UP and win.trail[-1] == (100, 100)


def test_a_program_that_does_not_answer_gets_nothing(win):
    def silent():
        count = win.events.count(MOVE)
        while win.events.count(MOVE) < count + 10:  # the pointer keeps moving, and the button is still down
            time.sleep(0.001)
        assert UP not in win.events
        raise ActionFailed("The window does not answer.")

    with pytest.raises(ActionFailed, match="answer"):
        sent.drag((100, 100), (900, 300), yes, silent)
    assert win.events[-1] == UP and win.trail[-1] == (100, 100)
    stopped = []
    assert not sent.drag((100, 100), (900, 300), lambda: not stopped, lambda: stopped.append(1) or time.sleep(0.2))
    assert win.events[-1] == UP and win.trail[-1] == (100, 100)


def test_stroke_goes_through_every_corner(win):
    kept, shown = [], []
    points = [(100, 100), (900, 100), (900, 100), (900, 300), (100, 101)]
    assert sent.stroke(points, yes, lambda: kept.append(win.place), lambda: shown.append(win.place))
    assert win.events[:2] == [MOVE, DOWN] and win.events[-2:] == [MOVE, UP]
    assert [e for e in win.events if e != MOVE] == [DOWN, UP]
    assert all(point in win.trail for point in points)
    assert max(math.dist(a, b) for a, b in itertools.pairwise(win.trail)) < 26
    assert all(x == 900 or y == 100 for x, y in win.trail[: win.trail.index((900, 300))])  # no short cuts
    assert len(kept) > 60 and shown == [(100, 100), (900, 100), (900, 300), (100, 101)]


def test_a_small_curve_is_quick(win):
    points = [(round(500 + 90 * math.cos(n / 10)), round(500 + 90 * math.sin(n / 10))) for n in range(64)]
    shown = []
    assert sent.stroke(points, yes, yes, lambda: shown.append(win.place))
    assert win.now < 0.8 and 15 < len(shown) < 30


def test_a_stopped_stroke_ends_where_it_is(win):
    assert not sent.stroke([(100, 100), (900, 100)], lambda: win.now < 0.1, yes, yes)
    assert win.events[-2:] == [MOVE, UP] and 200 < win.trail[-1][0] < 600
    win.events.clear()
    assert not sent.stroke([(100, 100), (900, 100)], lambda: False, yes, yes)
    with pytest.raises(ActionFailed, match="not on any screen"):
        sent.stroke([(100, 100), (9000, 100)], yes, yes, yes)
    assert win.events == []


def test_the_app_that_closes_and_an_error_end_the_stroke(win):
    win.on_sleep = lambda: win.now > 0.1 and sent.let_go()
    assert not sent.stroke([(100, 100), (900, 100)], yes, yes, yes)
    assert win.events[-1] == UP and win.events.count(UP) == 1

    def silent():
        raise ActionFailed("The window does not answer.")

    with pytest.raises(ActionFailed, match="answer"):
        sent.stroke([(100, 100), (900, 100)], yes, silent, yes)
    assert win.events[-1] == UP


def test_the_user_who_moves_the_mouse_during_a_stroke_is_seen(win):
    seen = []

    def pushed():
        if 0.05 < win.now < 0.15:
            win.place = (win.place[0], win.place[1] + 5)
        seen.append(sent.user_moved_pointer())

    win.on_sleep = pushed
    assert not sent.stroke([(100, 100), (900, 100)], lambda: not any(seen), yes, yes)
    assert win.events[-1] == UP


def test_pointer_guard(win):
    assert not sent.user_moved_pointer()  # no baseline yet
    sent.reset_pointer()
    win.place = (13, 13)
    assert not sent.user_moved_pointer(12)
    win.place = (17, 5)
    assert sent.user_moved_pointer(12)
    sent.click(500, 500)
    assert not sent.user_moved_pointer()
    win.place = (600, 500)
    assert sent.user_moved_pointer()
    win.place = None  # secure desktop
    assert not sent.user_moved_pointer()
    with pytest.raises(ActionFailed):
        sent.cursor()


def test_pointer_guard_during_our_own_move(win, monkeypatch):
    """Another thread can look while SendInput runs, and Windows can report the new place late."""
    seen = []
    monkeypatch.setattr(sent, "SendInput", lambda *a: (win.send(*a), seen.append(sent.user_moved_pointer()))[0])
    sent.reset_pointer()
    sent.click(900, 900)
    monkeypatch.setattr(sent, "_position", lambda: (900, 900))  # late
    sent.click(100, 100)
    seen.append(sent.user_moved_pointer())
    monkeypatch.setattr(sent, "_position", lambda: (100, 100))
    seen.append(sent.user_moved_pointer())
    assert seen == [False] * 4


# Keyboard


def test_type_unicode(win):
    sent.type_unicode("ż😀\r\n\t")
    assert win.events == [
        (0, 0x17C, 4), (0, 0x17C, 6),
        (0, 0xD83D, 4), (0, 0xD83D, 6), (0, 0xDE00, 4), (0, 0xDE00, 6),
        (0x0D, 0x0E, 0), (0x0D, 0x0E, 2), (0x09, 0x0A, 0), (0x09, 0x0A, 2),
    ]  # fmt: skip


def test_long_text_goes_in_chunks(win):
    sent.type_unicode("x" * 600)
    assert win.sizes == [500, 500, 200]


def test_empty_text_sends_nothing(win):
    sent.type_unicode("")
    assert win.sizes == []


def test_shortcut_order_and_flags(win):
    sent.press("shift+ctrl+a")
    assert [(vk, flags) for vk, _, flags in win.events] == [
        (0xA2, 0), (0xA0, 0), (0x41, 0), (0x41, 2), (0xA0, 2), (0xA2, 2),
    ]  # fmt: skip


@pytest.mark.parametrize("key", ["left", "home", "delete", "pagedown", "win", "apps", "volumeup", "printscreen"])
def test_extended_keys(win, key):
    sent.press(key)
    assert [flags for *_, flags in win.events] == [1, 3]


@pytest.mark.parametrize("key", ["enter", "esc", "f5", "a", "backspace", "ctrl", "shift"])
def test_plain_keys(win, key):
    sent.press(key)
    assert [flags for *_, flags in win.events] == [0, 2]


@pytest.mark.parametrize(
    "keys, mods, vk",
    [
        ("?", ("shift",), 0xBF),
        ("@", ("ctrl", "alt"), 0x32),  # AltGr
        ("ctrl+ą", ("ctrl", "alt"), 0x41),
        ("ctrl+?", ("ctrl", "shift"), 0xBF),
        ("ctrl+c", ("ctrl",), 0x43),  # a layout without Latin letters
        ("alt+f4", ("alt",), 0x73),
        ("win", (), 0x5B),
    ],
)
def test_resolve(win, keys, mods, vk):
    assert sent.resolve(keys) == (mods, vk)


@pytest.mark.parametrize("keys", ["é", "😀", "ctrl+nokey", ""])
def test_resolve_unknown(win, keys):
    with pytest.raises(ActionFailed):
        sent.resolve(keys)


def test_held_modifiers_go_up_first(win):
    win.held = {0xA2, 0xA1}
    sent.type_unicode("a")
    assert win.events[:2] == [(0xA2, 0xA3, 2), (0xA1, 0xA2, 2)]
    win.events.clear()
    win.held = {0xA5}  # a lone Alt would open the menu of the window, so another key comes first
    sent.press("a")
    assert [(vk, flags) for vk, _, flags in win.events[:3]] == [(0xE8, 0), (0xE8, 2), (0xA5, 3)]


def test_blocked_input(win):
    win.accept = False
    with pytest.raises(ActionFailed, match="Windows blocked the input"):
        sent.press("a")


# Waiting for quiet


def test_wait_counts_from_the_later_of_mark_and_change():
    watcher = SettleWatcher(None)
    assert watcher.wait(20, 1000)  # nothing ever happened
    watcher.mark()
    start = time.perf_counter()
    timer = threading.Timer(0.03, lambda: setattr(watcher, "_changed", time.perf_counter()))
    timer.start()
    assert watcher.wait(50, 1000)
    assert 0.079 <= time.perf_counter() - start < 0.3


def test_wait_limit_and_stop():
    watcher = SettleWatcher(None)
    watcher.mark()
    start = time.perf_counter()
    assert not watcher.wait(500, 60)
    assert 0.06 <= time.perf_counter() - start < 0.3
    assert not watcher.wait(500, 5000, lambda: True)


# Recorder: sorting keys

CTRL, SHIFT, ALT, WIN = {"ctrl"}, {"shift"}, {"alt"}, {"win"}


@pytest.mark.parametrize(
    "vk, mods, altgr, char, typing, expected",
    [
        (0x41, set(), False, "a", False, TYPING),
        (0x41, SHIFT, False, "a", False, TYPING),
        (0x41, CTRL | ALT, True, "a", False, TYPING),  # AltGr
        (0x41, CTRL | ALT, False, "a", False, "ctrl+alt+a"),
        (0x41, CTRL | SHIFT, False, "a", True, "ctrl+shift+a"),
        (0xBB, CTRL, False, "+", False, "ctrl++"),
        (0x08, set(), False, "", False, TYPING),
        (0x08, CTRL, False, "", True, "ctrl+backspace"),
        (0x20, set(), False, " ", False, TYPING),
        (0x20, CTRL, False, " ", False, "ctrl+space"),
        (0x25, set(), False, "", True, TYPING),  # left
        (0x25, set(), False, "", False, "left"),
        (0x23, SHIFT, False, "", False, "shift+end"),
        (0x28, set(), False, "", True, "down"),
        (0x0D, set(), False, "", True, "enter"),
        (0x09, SHIFT, False, "", True, "shift+tab"),
        (0x09, ALT, False, "", False, "alt+tab"),
        (0x44, WIN, False, "d", False, "win+d"),
        (0x74, set(), False, "", False, "f5"),
        (0xE7, set(), False, "", False, TYPING),  # text from a program
        (0x14, set(), False, "", True, None),  # Caps Lock
        (0xA2, CTRL, False, "", True, None),
        (0xA0, SHIFT, False, "", False, None),
        (0xFF, set(), False, "", False, None),
    ],
)
def test_classify(vk, mods, altgr, char, typing, expected):
    assert classify(vk, mods, altgr, char, typing) == expected


def test_same_field():
    a = Element("edit", "Name", "id", rect=Rect(10, 10, 100, 30))
    assert same_field(a, Element("edit", "Other name", "id", rect=Rect(10, 0, 100, 30)))
    assert not same_field(a, Element("edit", "Name", "id", rect=Rect(10, 40, 100, 60)))
    assert not same_field(a, Element("edit", "Name", "id", rect=a.rect, password=True))
    assert not same_field(a, Element("button", "Name", "id", rect=a.rect))
    assert same_field(a, Element("edit", "Name", "id"))
    assert not same_field(a, None)


@pytest.mark.parametrize(
    "text, url",
    [
        ("youtube.com", "https://youtube.com"),
        ("youtube.com/watch?v=1", "https://youtube.com/watch?v=1"),
        ("http://a.b/c d", "http://a.b/c d"),
        ("localhost:8000/x", "https://localhost:8000/x"),
        ("cute cats", "https://www.google.com/search?q=cute+cats"),
        ("zażółć", "https://www.google.com/search?q=za%C5%BC%C3%B3%C5%82%C4%87"),
        ("chrome://settings", ""),
        ("about:blank", ""),
    ],
)
def test_typed_address(text, url):
    assert typed_address(text) == url


def test_fraction():
    assert fraction(Rect(-100, 0, 100, 50), 0, 25) == (0.5, 0.5)
    assert fraction(None, 1, 1) is None
    assert fraction(Rect(0, 0, 0, 0), 1, 1) is None


# Recorder: events, with simulated hooks

APP, OTHER, OWN = 100, 200, 300  # windows


class Screen:
    """One app with a field, a password field and a button. Typing changes the field after the hook returns."""

    def __init__(self, monkeypatch):
        self.front = APP
        self.focus = "field"
        self.field = ""
        self.ms = 0
        self.mods: dict[int, str] = {}
        self.events: list = []
        self.slow = threading.Event()  # set: lookups take longer than the hook waits
        infos = {
            APP: WindowInfo(APP, "App", "app.exe", 1, Rect(0, 0, 200, 100)),
            OTHER: WindowInfo(OTHER, "Other", "other.exe", 2, Rect(200, 0, 400, 100)),
        }
        for name, fake in {
            "GetForegroundWindow": lambda: self.front,
            "process_of": lambda window: {APP: 1, OTHER: 2, OWN: recorder.os.getpid()}[window],
            "GetDoubleClickTime": lambda: 200,
            "GetSystemMetrics": lambda index: 4,
            "GetWindowThreadProcessId": lambda window, pid: 1,
            "GetKeyboardLayout": lambda thread: 1,
            "MapVirtualKeyExW": lambda vk, kind, layout: vk if 0x20 <= vk < 0x60 else 0,
            "held_modifiers": lambda: self.mods,
            "PostThreadMessageW": lambda *a: True,
        }.items():
            monkeypatch.setattr(recorder, name, fake)
        monkeypatch.setattr(recorder.windows, "owner_at", lambda x, y: infos.get(x // 200 * 100 + 100))
        monkeypatch.setattr(Recorder, "_listen", lambda self, ready: ready.set_result(None))
        self.recorder = Recorder(self.element_at, self.focused, lambda: infos.get(self.front))
        self.recorder.start(self.events.append, None)

    def element(self, name: str) -> Element:
        if self.slow.is_set():
            time.sleep(0.12)
        top = {"field": 0, "password": 20, "button": 40}[name]
        value = self.field if name == "field" else ""
        role = "button" if name == "button" else "edit"
        return Element(role, name, rect=Rect(0, top, 200, top + 20), value=value, password=name == "password")

    def element_at(self, x, y):
        return self.element(("field", "password", "button")[min(y // 20, 2)])

    def focused(self):
        return self.element(self.focus)

    def key(self, vk: int, **state):
        self.recorder._keyboard(winapi.KBDLLHOOKSTRUCT(vk, 0, state.get("flags", 0), 0, 0))

    def type(self, text: str):
        for char in text:
            self.key(ord(char.upper()))
            if self.focus == "field":
                self.field += char

    def click(self, x: int, y: int, message: int = 0x201, later: int = 1000):
        self.ms += later
        self.recorder._mouse(message, winapi.MSLLHOOKSTRUCT(winapi.POINT(x, y), 0, 0, self.ms, 0))

    def wheel(self, delta: int, x: int = 5, y: int = 5):
        data = (delta & 0xFFFF) << 16
        self.recorder._mouse(0x20A, winapi.MSLLHOOKSTRUCT(winapi.POINT(x, y), data, 0, 0, 0))

    def stop(self) -> list[tuple]:
        self.recorder.stop()
        what = {
            "click": lambda e: (e.element.name, e.button, e.amount),
            "text": lambda e: (e.element.name, e.before, e.after),
            "key": lambda e: (e.keys,),
            "scroll": lambda e: (e.direction, e.amount),
            "window": lambda e: (e.window.title,),
        }
        return [(e.kind, *what[e.kind](e)) for e in self.events]


@pytest.fixture
def screen(monkeypatch):
    screen = Screen(monkeypatch)
    yield screen
    screen.recorder.stop()


def test_text_ends_before_the_next_event(screen):
    screen.field = "old "
    screen.type("new")
    screen.key(0x0D)
    screen.type("x")
    screen.click(5, 50)
    assert screen.stop() == [
        ("text", "field", "old ", "old new"),
        ("key", "enter"),
        ("text", "field", "old new", "old newx"),
        ("click", "button", "left", 1),
    ]
    assert screen.events[3].point == (0.025, 0.5)


def test_click_joins_double_clicks(screen):
    screen.click(5, 50)
    screen.click(6, 51, later=150)
    screen.click(6, 51, later=500)  # too late
    screen.click(9, 51, later=100)  # too far away
    screen.click(9, 51, 0x204, later=100)  # another button
    assert [e[2:] for e in screen.stop()] == [("left", 2), ("left", 1), ("left", 1), ("right", 1)]


def test_first_click_of_a_double_click_activates_the_window(screen):
    screen.click(205, 50)
    screen.front = OTHER
    screen.recorder._on_change(0, 3, OTHER, 0, 0, 0, 0)
    screen.click(205, 50, later=100)
    assert screen.stop() == [("click", "button", "left", 2), ("window", "Other")]


def test_click_does_not_wait_for_the_next_event(screen):
    screen.click(5, 50)
    end = time.monotonic() + 2
    while not screen.events and time.monotonic() < end:
        time.sleep(0.01)
    assert len(screen.events) == 1


def test_scroll_adds_up(screen):
    for delta in (-40, -40, -40, -120, 120):
        screen.wheel(delta)
    assert screen.stop() == [("scroll", "down", 2), ("scroll", "up", 1)]


def test_nothing_from_a_password_field(screen):
    screen.type("user")
    screen.key(0x09)
    screen.focus = "password"
    screen.type("secret")
    screen.mods = {0xA2: "ctrl"}
    screen.key(0x41)
    screen.mods = {}
    screen.key(0x0D)
    screen.type("again")
    screen.click(5, 50)
    assert screen.stop() == [("text", "field", "", "user"), ("key", "tab"), ("click", "button", "left", 1)]


def test_text_that_cannot_be_read(screen):
    screen.recorder._focused = lambda: None
    screen.type("ab")
    screen.recorder.stop()
    event = screen.events[0]
    assert (event.kind, event.element, event.before, event.after) == ("text", None, "", "")


def test_a_late_read_is_not_trusted(screen):
    """After 80 ms the first character can be in the field already, so "before" would be wrong."""
    screen.slow.set()
    screen.type("a")
    screen.slow.clear()
    screen.type("b")
    assert screen.stop() == [("text", "field", "", "")]


def test_focus_that_moves_by_itself(screen):
    screen.type("12")
    screen.focus = "button"
    screen.recorder._on_change(0, 0x8005, APP, 0, 0, 0, 0)
    screen.key(0x0D)
    assert screen.stop() == [("text", "field", "", "12"), ("key", "enter")]


def test_own_windows_are_ignored(screen):
    screen.type("a")
    screen.click(405, 5)  # our panel: ends the typing, is not an event itself
    screen.front = OWN
    screen.key(0x0D)
    screen.wheel(120, 405)
    screen.recorder._on_change(0, 3, OWN, 0, 0, 0, 0)
    assert screen.stop() == [("text", "field", "", "a")]


def test_window_change_is_reported_once(screen):
    screen.front = OTHER
    screen.recorder._on_change(0, 3, OTHER, 0, 0, 0, 0)
    screen.recorder._on_change(0, 3, OTHER, 0, 0, 0, 0)
    assert screen.stop() == [("window", "Other")]


def test_win_key_alone(screen):
    screen.key(0x5B)
    screen.key(0x5B, flags=0x80)
    screen.key(0x5B)
    screen.mods = {0x5B: "win"}
    screen.key(0x44)
    screen.key(0x5B, flags=0x80)
    assert screen.stop() == [("key", "win"), ("key", "win+d")]


def test_injected_input_is_ignored(screen):
    screen.key(0x41, flags=0x10)
    screen.recorder._mouse(0x201, winapi.MSLLHOOKSTRUCT(winapi.POINT(5, 5), 0, 1, 0, 0))
    assert screen.stop() == []


class Page:
    """Our Chrome. Everything above y=20 belongs to the browser itself: here "field" is the address bar."""

    def __init__(self, screen):
        self.screen = screen

    def pid(self):
        return 1

    def element_at(self, x, y):
        return Element("link", "Page link", surface=CHROME) if y > 20 else None

    def focused(self):  # the page names its own element, also while the address bar has the focus
        return Element("edit", "Search", surface=CHROME, value=self.screen.page_text)


@pytest.fixture
def chrome(screen, monkeypatch):
    monkeypatch.setattr(recorder.windows, "page", lambda root: Rect(0, 20, 200, 120))
    screen.page_text = ""
    screen.recorder._browser = Page(screen)
    return screen


def test_address_bar_of_our_chrome(chrome):
    chrome.type("cats.com")
    chrome.key(0x0D)
    chrome.click(50, 70)
    chrome.click(50, 5)
    chrome.recorder.stop()
    assert [(e.kind, e.url or e.element.name) for e in chrome.events] == [
        ("navigate", "https://cats.com"),
        ("click", "Page link"),
        ("click", "field"),
    ]
    assert chrome.events[1].point == (0.25, 0.5)  # of the page, not of the window


def test_field_in_a_page_of_our_chrome(chrome):
    chrome.focus = "button"  # what UI Automation says about the page does not matter
    chrome.type("a")
    chrome.page_text = "a"
    chrome.key(0x0D)
    assert chrome.stop() == [("text", "Search", "", "a"), ("key", "enter")]
