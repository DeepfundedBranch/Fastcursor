"""Commands about fastcursor itself, typed or spoken. Nobody has to edit a file or find a menu for them."""

from __future__ import annotations

import re
from typing import NamedTuple

from .config import Settings

HELP = {"help", "what can i say", "what can you do", "show commands", "show help", "show all commands"}
SAVE = {"save this command", "save that command", "save the command", "save command", "save the last command"}
SIZES = 100, 125, 150, 175, 200, 225  # percent

_SWITCHES = {
    "hands free|handsfree|hands free mode|hands free listening": "hands_free",
    "read aloud|reading aloud|reading": "read_aloud",
    "visible mouse|visible mouse pointer": "visible_mouse",
    "screenshots|pictures|always look": "always_look",
    "dictation|dictation mode|dictating": "dictation",
}
_PHRASES = {
    "start listening|keep listening": ("hands_free", True),
    "stop listening|microphone off|turn off the microphone|turn the microphone off": ("hands_free", False),
    "start dictation|start dictating": ("dictation", True),
    "stop dictation|stop dictating|end dictation|stop the dictation": ("dictation", False),
    "read answers aloud|read everything aloud|read aloud|talk to me": ("read_aloud", "on"),
    "stop reading aloud|stop reading|stop talking to me": ("read_aloud", "off"),
    "show the mouse|show the mouse pointer": ("visible_mouse", True),
    "bigger text|larger text": ("text_size", 1),
    "smaller text": ("text_size", -1),
    "normal text|normal text size": ("text_size", 0),
}
_NAMES = {name: setting for names, setting in _SWITCHES.items() for name in names.split("|")}
_FIXED = {name: change for names, change in _PHRASES.items() for name in names.split("|")}
_SWITCH = re.compile(r"(?:turn |switch )?(?:(on|off) (.+)|(.+) (on|off))")


class Change(NamedTuple):
    name: str  # of the setting, or "dictation", which is no setting in the file: it is off after every start
    value: bool | int | str
    message: str


def simple(command: str) -> str:
    """ "Turn on hands-free, please." -> "turn on hands free" """
    words = re.findall(r"[\w']+", command.casefold().replace("-", " "))
    return " ".join(w for w in words if w != "please")


def change(command: str, settings: Settings, size: int) -> Change | None:
    """The setting that the command changes. `size` is the size of the text now, in percent."""
    text = simple(command)
    if found := _FIXED.get(text):
        name, value = found
    elif (m := _SWITCH.fullmatch(text)) and (name := _NAMES.get(m[2] or m[3])):
        value = (m[1] or m[4]) == "on"
        if name == "read_aloud":
            value = "on" if value else "off"
    else:
        return None
    if name == "text_size":
        if value:
            others = [s for s in SIZES if (s - size) * value > 0] or [SIZES[-1] if value > 0 else SIZES[0]]
            value = min(others, key=lambda s: abs(s - size))
        return Change(
            name, value, f"The text is at {value} %." if value else "The text has the size from Windows again."
        )
    return Change(name, value, _message(name, value, settings))


def _message(name: str, value: bool | str, settings: Settings) -> str:
    if name == "hands_free":
        if value:
            return f'Hands-free is on. Say "{first_wake_word(settings)}" and then a command.'
        return f"Hands-free is off. Hold {settings.voice_hotkey} to speak, or turn it on again in the tray menu."
    if name == "dictation":
        if value:
            return 'Dictation is on. Click into a text field and speak. Say "stop dictation" to end it.'
        return "Dictation is off."
    if name == "read_aloud":
        return "Questions, answers and errors are read aloud." if value == "on" else "Nothing is read aloud."
    if name == "always_look":
        return (
            "Claude sees the window in front with every question."
            if value
            else "Claude gets a picture only when needed."
        )
    return "The mouse pointer moves visibly." if value else "Buttons are pressed directly again."


def first_wake_word(settings: Settings) -> str:
    return settings.wake_word.split(",")[0].strip()


def help_text(settings: Settings, voice: bool) -> str:
    start = f'Say "{first_wake_word(settings)}" first, or tap the keys. ' if voice and settings.hands_free else ""
    return f"""\
{start}Examples:
"open notepad", "switch to chrome", "go to youtube.com"
"click save", "type hello", "press enter", "scroll down"
"show numbers", then "5" clicks number 5. "hide numbers" ends it
"stop", "pause", "continue", "undo", "zoom in"
"dictation on" types all that you say, "stop dictation" ends it
"read aloud on", "bigger text", "hands free off"
Everything else goes to Claude: "what does this page say?\""""
