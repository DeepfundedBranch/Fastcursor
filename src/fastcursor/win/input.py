"""Mouse and keyboard through SendInput, and the check whether the user moved the mouse."""

from __future__ import annotations

import ctypes
import itertools
import math
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future

from .. import keys as key_names
from ..errors import ActionFailed
from .winapi import (
    INPUT,
    KEYBDINPUT,
    MOUSEINPUT,
    POINT,
    GetAsyncKeyState,
    GetCursorPos,
    GetForegroundWindow,
    GetKeyboardLayout,
    GetSystemMetrics,
    GetWindowThreadProcessId,
    MapVirtualKeyW,
    MonitorFromPoint,
    SendInput,
    SetProcessDPIAware,
    SetProcessDpiAwarenessContext,
    VkKeyScanExW,
)

VK = {
    "ctrl": 0xA2, "alt": 0xA4, "shift": 0xA0, "win": 0x5B,  # the left ones
    "enter": 0x0D, "esc": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "printscreen": 0x2C, "pause": 0x13, "capslock": 0x14, "apps": 0x5D,
    "playpause": 0xB3, "nexttrack": 0xB0, "prevtrack": 0xB1,
    "volumeup": 0xAF, "volumedown": 0xAE, "volumemute": 0xAD,
    **{f"f{n}": 0x6F + n for n in range(1, 25)},
}  # fmt: skip
VK_RCONTROL, VK_RMENU, VK_RSHIFT, VK_RWIN = 0xA3, 0xA5, 0xA1, 0x5C
HELD = {
    "ctrl": (VK["ctrl"], VK_RCONTROL),
    "alt": (VK["alt"], VK_RMENU),
    "shift": (VK["shift"], VK_RSHIFT),
    "win": (VK["win"], VK_RWIN),
}
_EXTENDED = {VK_RCONTROL, VK_RMENU, VK_RWIN} | {
    VK[name]
    for name in "win apps up down left right home end insert delete pageup pagedown printscreen "
    "playpause nexttrack prevtrack volumeup volumedown volumemute".split()
}
_VK_UNUSED = 0xE8  # no key and no program uses this code
_LAYOUT_STATE = {"shift": 1, "ctrl": 2, "alt": 4}  # high byte of VkKeyScanExW

_KEYBOARD = 1  # INPUT.type, a mouse event is 0
_KEY_EXTENDED, _KEY_UP, _KEY_UNICODE = 1, 2, 4
_MOVE_TO = 0x0001 | 0x4000 | 0x8000  # MOVE | VIRTUALDESK | ABSOLUTE
_BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}  # down, up
_WHEELS = {"up": (0x0800, 120), "down": (0x0800, -120), "right": (0x1000, 120), "left": (0x1000, -120)}
_SM_SWAPBUTTON, _SM_XVIRTUALSCREEN, _SM_YVIRTUALSCREEN, _SM_CXVIRTUALSCREEN, _SM_CYVIRTUALSCREEN = 23, 76, 77, 78, 79
_CHUNK = 500  # events per SendInput call
_GLIDE_STEP_S = 0.008  # about 120 pictures per second
_GLIDE_S = (0.08, 0.2)  # for a short and for a long way
_LONG_WAY = 1500  # pixels
# Programs see a drag only when the pointer moves with the button down, and web browsers need some time to start one.
_DRAG_S, _DRAG_END_S = 0.35, 0.1
_STROKE_STEP = 24  # pixels between two movements: at most 3000 per second
_TURN = math.radians(15)

# Another thread watches the pointer, so each move and what it means for that thread belong together.
_pointer = threading.RLock()
# Where our own input left the pointer: the target, and what Windows reported right after it.
_left_at: tuple[tuple[int, int], ...] = ()
_held_from: tuple[int, int] | None = None  # where a drag began, while its button is down


def set_dpi_awareness() -> None:
    """Physical pixels on every monitor. Must run before the first window exists. Safe to repeat."""
    per_monitor_v2 = -4
    if not SetProcessDpiAwarenessContext(per_monitor_v2):  # fails when it is already set
        SetProcessDPIAware()


# Mouse


def normalise(pixel: int, origin: int, size: int) -> int:
    """Pixel to the 0..65535 scale of SendInput over the whole virtual desktop.

    Windows maps back with n * size // 65536. The middle of the pixel survives that rounding.
    """
    return (2 * (pixel - origin) + 1) * 65536 // (2 * size)


def click(x: int, y: int, button: str = "left", count: int = 1) -> None:
    down, up = _button(button)
    _point_and_send(x, y, [_mouse(down), _mouse(up)] * count)


def _button(name: str) -> tuple[int, int]:
    if name != "middle" and GetSystemMetrics(_SM_SWAPBUTTON):  # SendInput means the physical buttons
        name = "right" if name == "left" else "left"
    return _BUTTONS[name]


def glide(x: int, y: int, go_on: Callable[[], bool]) -> bool:
    """Move the pointer visibly. False when go_on() said no on the way."""
    if not (way := math.dist(cursor(), (x, y))):
        return go_on()
    short, long = _GLIDE_S
    return _glide(x, y, go_on, short + (long - short) * min(1, way / _LONG_WAY))


def drag(start: tuple[int, int], end: tuple[int, int], go_on: Callable[[], bool], catch_up: Callable[[], None]) -> bool:
    """Hold the left button from one point to the other. When go_on() says no, the pointer goes back first and the
    button goes up there, so that nothing is dropped on the way. Then the answer is False.

    catch_up() returns when the program has handled the mouse until now. For a slow program, the button could otherwise
    go up before the drag has begun, or before the target has said that it takes the thing.
    """
    global _held_from
    for point in (start, end):
        _check_on_screen(*point)
    if not go_on():
        return False
    try:
        with _pointer:
            _held_from = start
            _point_and_send(*start, [_mouse(_button("left")[0])])
        aside = tuple(e + (s > e) - (s < e) for s, e in zip(start, end, strict=True))  # one pixel back
        for seconds in (_DRAG_S, _DRAG_END_S):  # the second time, the pointer stays at the end
            if not _glide(*end, go_on, seconds):
                return False
            ready = _in_background(catch_up)
            while not ready.done():  # like a hand that is never quite still: Windows handles a drag only on movements
                if not (_glide(*aside, go_on, _GLIDE_STEP_S) and _glide(*end, go_on, _GLIDE_STEP_S)):
                    return False
            ready.result()
        with _pointer:
            if not _held_from:  # the app closes
                return False
            _point_and_send(*end, [_mouse(_button("left")[1])])
            _held_from = None
        return True
    finally:
        let_go()


def stroke(
    points: Sequence[tuple[int, int]],
    go_on: Callable[[], bool],
    keep_up: Callable[[], None],
    show: Callable[[], None],
) -> bool:
    """Hold the left button along the points. When go_on() says no, the button goes up on the way: going back to the
    start would draw one more line. Then the answer is False.

    A slow program only sees where the pointer is when it looks, and would cut the corners. keep_up() returns when it
    has seen the last movement. show() can take longer, so it is only for the start, the turns and the end.
    """
    global _held_from
    for point in points:
        _check_on_screen(*point)
    if not go_on():
        return False
    try:
        with _pointer:
            _held_from = points[0]
            _point_and_send(*points[0], [_mouse(_button("left")[0])])
        if not _follow(_along(points, keep_up, show), go_on):
            return False
        with _pointer:
            if not _held_from:  # the app closes
                return False
            _point_and_send(*points[-1], [_mouse(_button("left")[1])])
            _held_from = None
        return True
    finally:
        let_go()


def _along(
    points: Sequence[tuple[int, int]], keep_up: Callable[[], None], show: Callable[[], None]
) -> Iterator[tuple[int, int]]:
    global _held_from
    show()
    turned, before = 0.0, None  # since the last show(), and the direction
    for start, end in itertools.pairwise(points):
        if start == end:
            continue
        direction = math.atan2(end[1] - start[1], end[0] - start[0])
        turned += abs(math.remainder(direction - before, math.tau)) if before is not None else 0
        before = direction
        if turned >= _TURN:
            show()
            turned = 0.0
        steps = math.ceil(math.dist(start, end) / _STROKE_STEP)
        for n in range(1, steps + 1):
            place = tuple(round(s + (e - s) * n / steps) for s, e in zip(start, end, strict=True))
            with _pointer:
                if not _held_from:  # the app closes
                    return
                _held_from = place
            yield place
            keep_up()
            time.sleep(_GLIDE_STEP_S)
    show()


def _in_background(work: Callable[[], None]) -> Future[None]:
    answer: Future[None] = Future()

    def run() -> None:
        try:
            answer.set_result(work())
        except Exception as error:
            answer.set_exception(error)

    threading.Thread(target=run, name="drag", daemon=True).start()
    return answer


def let_go() -> None:
    """End a drag that is still on its way: back to its start, and the button up."""
    global _held_from
    with _pointer:
        if _held_from:
            _point_and_send(*_held_from, [_mouse(_button("left")[1])])
            _held_from = None


def _glide(x: int, y: int, go_on: Callable[[], bool], seconds: float) -> bool:
    _check_on_screen(x, y)
    return _follow(_eased(cursor(), (x, y), seconds), go_on)


def _eased(start: tuple[int, int], end: tuple[int, int], seconds: float) -> Iterator[tuple[int, int]]:
    begin = time.perf_counter()
    while True:
        passed = time.perf_counter() - begin
        part = min(1.0, passed / seconds)
        part = part * part * (3 - 2 * part)  # slow at both ends
        yield round(start[0] + (end[0] - start[0]) * part), round(start[1] + (end[1] - start[1]) * part)
        if passed >= seconds:
            return
        time.sleep(_GLIDE_STEP_S)


def _follow(way: Iterator[tuple[int, int]], go_on: Callable[[], bool]) -> bool:
    """Move the pointer from place to place. `way` also does the waiting. False when go_on() said no on the way.

    What the user moves in the meantime is added to the way and not to `_left_at`: the pointer guard must see it.
    """
    global _left_at
    came_from = cursor()
    planned, aside = deque([came_from], 3), (0, 0)  # the last places of the way
    sent = deque([came_from], 3)  # and where the pointer went, with the movement of the user
    for place in way:
        if not go_on():
            return False
        with _pointer:
            now = cursor()
            if now not in sent:  # an older place means that the last moves have not arrived yet
                aside = (now[0] - planned[-1][0], now[1] - planned[-1][1])
            planned.append(place)
            sent.append((place[0] + aside[0], place[1] + aside[1]))
            _left_at = tuple(planned)
            _send([_move(*sent[-1])])
    return go_on()


def wheel(direction: str, amount: int, x: int | None = None, y: int | None = None) -> None:
    flag, delta = _WHEELS[direction]
    events = [_mouse(flag, data=delta)] * amount
    if x is None or y is None:
        _send(events)
    else:
        _point_and_send(x, y, events)


def cursor() -> tuple[int, int]:
    if (place := _position()) is None:
        raise ActionFailed("Windows does not tell where the pointer is. Is the screen locked?")
    return place


def reset_pointer() -> None:
    """Take the current pointer position as the baseline."""
    global _left_at
    with _pointer:
        place = _position()
        _left_at = (place,) if place else ()


def user_moved_pointer(threshold: int = 12) -> bool:
    with _pointer:
        now = _position()  # None while the secure desktop is in front
        return bool(now and _left_at) and all(math.dist(now, place) >= threshold for place in _left_at)


def _position() -> tuple[int, int] | None:
    point = POINT()
    return (point.x, point.y) if GetCursorPos(ctypes.byref(point)) else None


def _point_and_send(x: int, y: int, events: list[INPUT]) -> None:
    global _left_at
    _check_on_screen(x, y)
    with _pointer:
        _left_at = (*_left_at, (x, y))
        _send([_move(x, y), *events])
        _left_at = ((x, y), _position() or (x, y))


def _check_on_screen(x: int, y: int) -> None:
    if not MonitorFromPoint(POINT(x, y), 0):  # MONITOR_DEFAULTTONULL
        raise ActionFailed(f"The point {x}, {y} is not on any screen.")


def _move(x: int, y: int) -> INPUT:
    left, top = GetSystemMetrics(_SM_XVIRTUALSCREEN), GetSystemMetrics(_SM_YVIRTUALSCREEN)
    width, height = GetSystemMetrics(_SM_CXVIRTUALSCREEN), GetSystemMetrics(_SM_CYVIRTUALSCREEN)
    return _mouse(_MOVE_TO, normalise(x, left, width), normalise(y, top, height))


def _mouse(flags: int, x: int = 0, y: int = 0, data: int = 0) -> INPUT:
    return INPUT(type=0, mi=MOUSEINPUT(x, y, data & 0xFFFFFFFF, flags, 0, 0))


# Keyboard


def type_unicode(text: str) -> None:
    """Type characters without any key of the keyboard layout. "\\n" is Enter and "\\t" is Tab."""
    events: list[INPUT] = []
    for char in text.replace("\r\n", "\n"):
        if char in "\r\n\t":
            vk = VK["tab" if char == "\t" else "enter"]
            events += (_key(vk), _key(vk, up=True))
            continue
        units = char.encode("utf-16-le", "surrogatepass")  # two units outside the basic plane
        for i in range(0, len(units), 2):
            unit = int.from_bytes(units[i : i + 2], "little")
            events += (_unicode(unit), _unicode(unit, up=True))
    _send(events)


def press(keys: str) -> None:
    """Press a key or a shortcut such as "ctrl+shift+t"."""
    mods, vk = resolve(keys)
    codes = [*(VK[m] for m in mods), vk]
    _send([*(_key(code) for code in codes), *(_key(code, up=True) for code in reversed(codes))])


def resolve(keys: str) -> tuple[tuple[str, ...], int]:
    """Modifiers and virtual key, for the keyboard layout of the window in front."""
    try:
        mods, key = key_names.parse(keys)
    except ValueError as e:
        raise ActionFailed(str(e)) from e
    if key in VK:
        return mods, VK[key]
    layout = GetKeyboardLayout(GetWindowThreadProcessId(GetForegroundWindow(), None))
    code = VkKeyScanExW(key, layout) if ord(key) < 0x10000 else -1
    if code == -1:
        if key.isascii() and key.isalnum():  # a Cyrillic layout still means Ctrl+C with the C key
            return mods, ord(key.upper())
        raise ActionFailed(f'This keyboard layout has no key for "{key}".')
    state = code >> 8
    return tuple(m for m in key_names.MODIFIERS if m in mods or state & _LAYOUT_STATE.get(m, 0)), code & 0xFF


def is_held(keys: str, any_key: bool = False) -> bool:
    """True while the last key of the shortcut is physically down. With `any_key`, each of its keys counts."""
    mods, vk = resolve(keys)
    return bool(GetAsyncKeyState(vk) & 0x8000) or (
        any_key and not held_modifiers().keys().isdisjoint(code for name in mods for code in HELD[name])
    )


def _key(vk: int, up: bool = False) -> INPUT:
    flags = (_KEY_EXTENDED if vk in _EXTENDED else 0) | (_KEY_UP if up else 0)
    return INPUT(type=_KEYBOARD, ki=KEYBDINPUT(vk, MapVirtualKeyW(vk, 0), flags, 0, 0))


def _unicode(unit: int, up: bool = False) -> INPUT:
    return INPUT(type=_KEYBOARD, ki=KEYBDINPUT(0, unit, _KEY_UNICODE | (_KEY_UP if up else 0), 0, 0))


def held_modifiers() -> dict[int, str]:
    """Virtual key -> name of the modifier keys that are down now."""
    return {vk: name for name, codes in HELD.items() for vk in codes if GetAsyncKeyState(vk) & 0x8000}


def _release_modifiers() -> list[INPUT]:
    """Key-ups for modifiers that the user still holds, for example from the hotkey.

    A lone Alt or Win opens a menu when it goes up. A key in between prevents that.
    """
    held = held_modifiers()
    between = [_key(_VK_UNUSED), _key(_VK_UNUSED, up=True)] if {"alt", "win"} & set(held.values()) else []
    return between + [_key(vk, up=True) for vk in held]


def _send(events: list[INPUT]) -> None:
    """The events of one chunk arrive in one piece: no other input can get in between."""
    if not events:
        return
    events = _release_modifiers() + events
    for i in range(0, len(events), _CHUNK):
        part = events[i : i + _CHUNK]
        if SendInput(len(part), (INPUT * len(part))(*part), ctypes.sizeof(INPUT)) != len(part):
            raise ActionFailed("Windows blocked the input. The window in front may have administrator rights.")
