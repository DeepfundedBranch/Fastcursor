"""Names of keys and shortcuts. The same text works for hotkeys, routes, Claude and both surfaces."""

from __future__ import annotations

MODIFIERS = ("ctrl", "alt", "shift", "win")

_ALIASES = {
    "control": "ctrl", "strg": "ctrl", "windows": "win", "meta": "win", "super": "win", "cmd": "win",
    "return": "enter", "escape": "esc", "del": "delete", "ins": "insert", "bksp": "backspace",
    "pgup": "pageup", "pgdn": "pagedown", "pgdown": "pagedown", "page up": "pageup", "page down": "pagedown",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "spacebar": "space", " ": "space", "plus": "+", "minus": "-",
    "prtsc": "printscreen", "play": "playpause", "mute": "volumemute",
}  # fmt: skip

NAMED = frozenset(
    "enter esc tab space backspace delete insert home end pageup pagedown up down left right "
    "printscreen pause capslock apps playpause nexttrack prevtrack volumeup volumedown volumemute".split()
) | {f"f{n}" for n in range(1, 25)}


def parse(keys: str) -> tuple[tuple[str, ...], str]:
    """ "Ctrl+Shift+T" -> (("ctrl", "shift"), "t"). A lone modifier such as "win" is the key itself.

    Raises ValueError for anything that is not a known key or a single character.
    """
    text = keys.strip().casefold()
    if text.endswith("++"):
        parts = [*text[:-2].split("+"), "+"]
    elif text == "+":
        parts = ["+"]
    else:
        parts = text.split("+")
    parts = [_ALIASES.get(p.strip() or p, p.strip()) for p in parts]
    *mods, key = parts
    for mod in mods:
        if mod not in MODIFIERS:
            raise ValueError(f"{keys!r}: {mod!r} is not a modifier key")
    if key not in NAMED and key not in MODIFIERS and len(key) != 1:
        raise ValueError(f"{keys!r}: unknown key {key!r}")
    return tuple(m for m in MODIFIERS if m in mods), key


def normal(keys: str) -> str:
    """The one spelling used in route files and in safety rules: "ctrl+shift+t"."""
    mods, key = parse(keys)
    return "+".join((*mods, key))
