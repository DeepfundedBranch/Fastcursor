"""Shortcuts as DevTools key events, and the shortcuts that belong to the browser window."""

from __future__ import annotations

from ..keys import parse

# These act on the browser window. DevTools cannot send them there, so the caller must use real input.
_BROWSER = frozenset(
    "f1 f3 f6 f7 f10 f11 f12 capslock pause "
    "ctrl+l ctrl+n ctrl+p ctrl+f ctrl+g ctrl+h ctrl+j ctrl+d ctrl+o ctrl+s ctrl+u ctrl+k ctrl+e "
    "ctrl++ ctrl+= ctrl+- ctrl+0 "
    "ctrl+shift+n ctrl+shift+t ctrl+shift+w ctrl+shift+a ctrl+shift+b ctrl+shift+d ctrl+shift+g ctrl+shift+i "
    "ctrl+shift+j ctrl+shift+c ctrl+shift+o ctrl+shift+m ctrl+shift+delete ctrl+shift+q "
    "alt+f4 alt+d alt+e alt+f alt+home alt+space alt+tab ctrl+esc ctrl+shift+esc shift+esc shift+f6 shift+f3".split()
)
_BITS = {"alt": 1, "ctrl": 2, "win": 4, "shift": 8}

# name -> (DOM key, virtual key code); the DOM code is the key itself unless _CODES says otherwise
_NAMED = {
    "enter": ("Enter", 13), "esc": ("Escape", 27), "tab": ("Tab", 9), "space": (" ", 32),
    "backspace": ("Backspace", 8), "delete": ("Delete", 46), "insert": ("Insert", 45),
    "home": ("Home", 36), "end": ("End", 35), "pageup": ("PageUp", 33), "pagedown": ("PageDown", 34),
    "up": ("ArrowUp", 38), "down": ("ArrowDown", 40), "left": ("ArrowLeft", 37), "right": ("ArrowRight", 39),
    "apps": ("ContextMenu", 93), "ctrl": ("Control", 17), "alt": ("Alt", 18), "shift": ("Shift", 16),
} | {f"f{n}": (f"F{n}", 111 + n) for n in range(1, 25)}  # fmt: skip
_CODES = {"space": "Space", "ctrl": "ControlLeft", "alt": "AltLeft", "shift": "ShiftLeft"}

# US layout: character -> (DOM code, virtual key code, the character with Shift)
_SIGNS = {digit: (f"Digit{digit}", ord(digit), sign) for digit, sign in zip("1234567890", "!@#$%^&*()", strict=True)}
_SIGNS |= {
    "-": ("Minus", 189, "_"), "=": ("Equal", 187, "+"), "[": ("BracketLeft", 219, "{"),
    "]": ("BracketRight", 221, "}"), "\\": ("Backslash", 220, "|"), ";": ("Semicolon", 186, ":"),
    "'": ("Quote", 222, '"'), ",": ("Comma", 188, "<"), ".": ("Period", 190, ">"),
    "/": ("Slash", 191, "?"), "`": ("Backquote", 192, "~"),
}  # fmt: skip
_SHIFTED = {sign: char for char, (_, _, sign) in _SIGNS.items()}

# What the keys do in a text field. Chrome does not derive it from the event alone on every platform.
_EDITING = {
    "ctrl+a": "selectAll", "ctrl+c": "copy", "ctrl+x": "cut", "ctrl+v": "paste",
    "ctrl+z": "undo", "ctrl+y": "redo", "ctrl+shift+z": "redo",
}  # fmt: skip


def for_page(keys: str) -> bool:
    """False when the shortcut belongs to the browser window or to Windows."""
    mods, key = parse(keys)
    media = key.startswith(("volume", "print", "play", "next", "prev"))
    return not ("win" in (*mods, key) or media or "+".join((*mods, key)) in _BROWSER)


def inserts_text(keys: str) -> bool:
    """True when the shortcut puts text into a field."""
    mods, key = parse(keys)
    typed = (len(key) == 1 or key == "space") and "ctrl" not in mods and "alt" not in mods
    return typed or "+".join((*mods, key)) in ("ctrl+v", "ctrl+shift+v", "shift+insert")


def events(keys: str) -> list[dict]:
    """Parameters of Input.dispatchKeyEvent: key down, then key up."""
    mods, key = parse(keys)
    text = ""
    if key in _NAMED:
        name, number = _NAMED[key]
        code = _CODES.get(key, name)
        text = {"enter": "\r", "space": " "}.get(key, "")
    else:
        if key in _SHIFTED:
            mods, key = tuple({*mods, "shift"}), _SHIFTED[key]
        code, number, shifted = _SIGNS.get(key, ("", 0, key.upper()))
        if key.isascii() and key.isalpha():
            code, number = f"Key{key.upper()}", ord(key.upper())
        name = text = shifted if "shift" in mods else key
    if "ctrl" in mods or "alt" in mods:
        text = ""
    event = {
        "key": name,
        "code": code,
        "windowsVirtualKeyCode": number,
        "modifiers": sum(_BITS[mod] for mod in mods),
    }
    down = event | {"type": "keyDown" if text else "rawKeyDown"}
    if text:
        down |= {"text": text, "unmodifiedText": text}
    if command := _EDITING.get("+".join((*parse(keys)[0], key))):
        down["commands"] = [command]
    return [down, event | {"type": "keyUp"}]
