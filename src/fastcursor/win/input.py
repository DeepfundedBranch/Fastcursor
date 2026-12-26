"""Mouse and keyboard through SendInput, and the check whether the user moved the mouse."""

from __future__ import annotations

import ctypes
import math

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

# Where our own input left the pointer: the target, and what Windows reported right after it.
_left_at: tuple[tuple[int, int], ...] = ()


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
    if button != "middle" and GetSystemMetrics(_SM_SWAPBUTTON):  # SendInput means the physical buttons
        button = "right" if button == "left" else "left"
    down, up = _BUTTONS[button]
    _point_and_send(x, y, [_mouse(down), _mouse(up)] * count)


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
    place = _position()
    _left_at = (place,) if place else ()


def user_moved_pointer(threshold: int = 12) -> bool:
    now = _position()  # None while the secure desktop is in front
    return bool(now and _left_at) and all(math.dist(now, place) >= threshold for place in _left_at)


def _position() -> tuple[int, int] | None:
    point = POINT()
    return (point.x, point.y) if GetCursorPos(ctypes.byref(point)) else None


def _point_and_send(x: int, y: int, events: list[INPUT]) -> None:
    global _left_at
    if not MonitorFromPoint(POINT(x, y), 0):  # MONITOR_DEFAULTTONULL
        raise ActionFailed(f"The point {x}, {y} is not on any screen.")
    left, top = GetSystemMetrics(_SM_XVIRTUALSCREEN), GetSystemMetrics(_SM_YVIRTUALSCREEN)
    width, height = GetSystemMetrics(_SM_CXVIRTUALSCREEN), GetSystemMetrics(_SM_CYVIRTUALSCREEN)
    move = _mouse(_MOVE_TO, normalise(x, left, width), normalise(y, top, height))
    _left_at = (*_left_at, (x, y))  # before the move: another thread may be watching the pointer
    _send([move, *events])
    _left_at = ((x, y), _position() or (x, y))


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


def is_held(keys: str) -> bool:
    """True while the last key of the shortcut is physically down."""
    return bool(GetAsyncKeyState(resolve(keys)[1]) & 0x8000)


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
