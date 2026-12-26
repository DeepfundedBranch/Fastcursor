"""Numbers on everything that can be clicked in the window in front: "show numbers", then "5".

For everyone who cannot use a mouse, and for things whose name is not known or hard to say. The numbers stay until
"hide numbers": after each command they are drawn again. A click by number has the same safety rules as any other.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from .errors import FastcursorError
from .interfaces import UI, Desktop
from .locate import target_for
from .model import PASSIVE, Element, Step, WindowInfo
from .own import simple

if TYPE_CHECKING:
    from .executor import Executor

log = logging.getLogger(__name__)

SHOW = {"show numbers", "show the numbers", "numbers", "number everything", "numbers on"}
HIDE = {"hide numbers", "hide the numbers", "no numbers", "numbers off", "remove numbers"}
HINT = "Say or type a number from 1 to"
MAX = 250
MIN_SIDE = 4  # pixels

_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
_ONES = (_ONES + "seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_SOUNDS_LIKE = {"to": 2, "too": 2, "for": 4, "fore": 4, "ate": 8, "won": 1}
_CLICK = re.compile(
    r"(?:(?:(left|right|middle|double) )?(?:click|press|tap|choose|select|open)(?: on)? )?(?:the )?(?:number )?(.+)"
)
_PLACE = "first second third fourth fifth sixth seventh eighth ninth".split()
_ORDINAL = re.compile(rf"(?:the )?({'|'.join(_PLACE)})(?: one| option)?")
_CONTAINERS = frozenset("tree menu menubar tablist datagrid header scrollbar thumb tooltip appbar".split())


def number(text: str) -> int | None:
    """ "12", "twelve", "one hundred and five", "twenty-five". None when it is something else."""
    words = text.casefold().replace("-", " ").replace(" and ", " ").split()
    if len(words) == 1:
        word = words[0]
        if word.isascii() and word.isdigit():
            return int(word)
        if word in _SOUNDS_LIKE:
            return _SOUNDS_LIKE[word]
    if not words:
        return None
    total, last = 0, 1000  # each part must be smaller than the one before it: "twenty five", but not "five twenty"
    for word in words:
        if word == "hundred" and 0 < total < 10:
            total, last = total * 100, 100
            continue
        if word in _TENS:
            value, size = (_TENS.index(word) + 2) * 10, 20
        elif word in _ONES or (word.isascii() and word.isdigit() and int(word) < 100):
            value = _ONES.index(word) if word in _ONES else int(word)
            size = 10 if value >= 10 else 1
        else:
            return None
        if size >= last or (size == 10 and last == 20):
            return None
        total, last = total + value, size
    return total


def place(text: str) -> int | None:
    """In a short list, counted from 0: "two", "number 2", "the second one"."""
    text = simple(text)
    if m := _ORDINAL.fullmatch(text):
        return _PLACE.index(m[1])
    n = number(re.sub("^(number|option) ", "", text))
    return n - 1 if n else None


class Numbers:
    def __init__(self, desktop: Desktop, executor: Executor, ui: UI):
        self._desktop, self._executor, self._ui = desktop, executor, ui
        self.on = False
        self._elements: list[Element] = []
        self._window: WindowInfo | None = None

    def show(self) -> int:
        """Returns how many there are."""
        self.on = True
        self._window = self._executor.check_front()
        found = [e for e in self._executor.active().elements() if self._window and e.enabled and _useful(e)]
        self._elements = found[:MAX]
        self._ui.numbers(self._executor.on_screen(self._elements))
        return len(self._elements)

    def again(self) -> None:
        """After a command, when they were taken away for it."""
        if self.on and not self._elements:
            try:
                self.show()
            except Exception as e:  # the command itself is done, and it must not fail because of this
                log.warning("No new numbers: %s", e)
                self.clear()

    def clear(self) -> None:
        """They count no more, because the window can change now."""
        if self._elements:
            self._elements = []
            self._ui.numbers([])

    def hide(self) -> None:
        self.on = False
        self.clear()

    def step(self, command: str) -> tuple[Step, Element, WindowInfo] | None:
        """What "5", "click 5" or "right click number 5" means now. None when the command has no number."""
        m = _CLICK.fullmatch(simple(command)) if self._elements else None
        n = number(m[2]) if m else None
        if n is None:
            return None
        if not 1 <= n <= len(self._elements):
            raise FastcursorError(f"There is no number {n}. The last one is {len(self._elements)}.")
        front, then = self._desktop.foreground(), self._window
        if not front or (front.handle, front.rect) != (then.handle, then.rect):
            self.clear()
            raise FastcursorError("The window has changed, and the numbers with it. Look at the new ones.")
        element, kind = self._elements[n - 1], m[1] or "left"
        button, count = ("left", 2) if kind == "double" else (kind, 1)
        return Step("click", target_for(element), amount=count, button=button), element, self._window


def _useful(element: Element) -> bool:
    size = min(element.rect.width, element.rect.height) if element.rect else 0
    return size >= MIN_SIDE and element.role not in PASSIVE | _CONTAINERS
