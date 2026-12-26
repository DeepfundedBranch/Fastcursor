"""UI Automation: read a whole window in one call, and act on elements without the mouse.

One `Uia` object serves every thread. COM runs in its multithreaded mode here, so objects may move
between threads and no thread has to set up COM itself. The pure functions at the top have no
Windows calls and are tested on every system.
"""

from __future__ import annotations

import ctypes
import os
import re
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from ctypes import wintypes
from functools import reduce
from typing import Any

from .. import locate
from ..errors import ActionFailed, NotAnswering, TargetNotFound
from ..model import Element, Rect, Target, WindowInfo
from . import windows

try:
    from _ctypes import COMError
except ImportError:  # not Windows: only the pure functions work

    class COMError(Exception):
        hresult = 0


# UI Automation control types, 50000 + index
_ROLE_NAMES = (
    "button calendar checkbox combobox edit link image listitem list menu menubar menuitem progressbar radio "
    "scrollbar slider spinner statusbar tablist tab text toolbar tooltip tree treeitem custom group thumb "
    "datagrid dataitem document splitbutton window pane header headeritem table titlebar separator "
    "semanticzoom appbar"
).split()
ROLES = {50000 + i: name for i, name in enumerate(_ROLE_NAMES)}
CONTROL_TYPES = {name: number for number, name in ROLES.items()}

FIELDS = frozenset({"edit", "document"})
ITEMS = frozenset({"listitem", "treeitem", "dataitem"})
INTERACTIVE = FIELDS | ITEMS | frozenset(
    "button checkbox combobox link menuitem radio slider spinner tab splitbutton headeritem".split()
)  # fmt: skip
_WITH_VALUE = FIELDS | {"combobox", "spinner", "slider"}
# These get keyboard focus or a default action in some toolkits, but nobody means them with "click".
_CONTAINERS = frozenset(
    "window pane titlebar scrollbar thumb separator menubar menu toolbar tablist statusbar appbar".split()
)
_SCROLL_BAR_PART = re.compile(r"(Up|Down|UpPage|DownPage)Button|(Vertical|Horizontal)(Small|Large)(De|In)crease")
_BUTTONS = frozenset({"button", "splitbutton", "link", "menuitem"})  # Enter presses these themselves
_SAME_LINE = 10  # pixels

# Property IDs
_RECT, _PID, _TYPE, _NAME, _FOCUSED, _FOCUSABLE, _ENABLED, _ID = 30001, 30002, 30003, 30005, 30008, 30009, 30010, 30011
_CONTROL, _PASSWORD, _HWND, _OFFSCREEN = 30016, 30019, 30020, 30022
_CAN_INVOKE, _VALUE, _READ_ONLY, _SCROLLS_X, _SCROLLS_Y, _EXPANDED = 30031, 30045, 30046, 30057, 30058, 30070
_FRAMEWORK, _STATE, _DEFAULT_ACTION, _IS_DIALOG = 30024, 30096, 30100, 30174
_TYPE_NAME, _WEB_ROLE = 30004, 30101
_LEVEL, _LEVEL_MIN, _LEVEL_MAX = 30047, 30049, 30050
_READ_FAST = (_RECT, _PID, _TYPE, _NAME, _FOCUSED, _ENABLED, _ID, _PASSWORD, _HWND, _OFFSCREEN)
_READ = (*_READ_FAST, _VALUE, _IS_DIALOG, _FRAMEWORK, _TYPE_NAME, _WEB_ROLE)  # the value can be a whole document

PATTERNS = {
    "Invoke": 10000, "Value": 10002, "Scroll": 10004, "ExpandCollapse": 10005, "SelectionItem": 10010,
    "Text": 10014, "Toggle": 10015, "LegacyIAccessible": 10018,
}  # fmt: skip
# Measured on Windows Server 2025: Windows Forms, and the menus of Qt, handle a click inside the call. If that opens a
# dialog, UI Automation cannot read it until it closes. Classic menus often do not open at all, and the call hangs.
# So use a real click there. The menus of these frameworks are fine:
_GOOD_MENUS = ("XAML", "WPF", "Chrome")
# Firefox 162 does not set the dialog property. Its own boxes have the web role, others only the type name, and that is
# in the language of Firefox. Not for other programs: classic ones call every group of controls a dialog.
_FIREFOX = "Gecko"
_FIREFOX_DIALOG = ((_WEB_ROLE, "dialog"), (_WEB_ROLE, "alertdialog"), (_TYPE_NAME, "dialog"))
_CLICK_PATTERNS = ("Invoke", "SelectionItem", "Toggle", "ExpandCollapse", "LegacyIAccessible")
_DESCENDANTS = 4
_IGNORE_CASE = 1
_SMALL_BACK, _NO_SCROLL, _SMALL_FORWARD = 1, 2, 4
_LINES_PER_NOTCH = 3
_STATE_DEFAULT = 0x100

# Errors
_FAIL, _NOT_ENABLED, _NOT_AVAILABLE = 0x80004005, 0x80040200, 0x80040201
_TIMEOUTS = {0x80131505, 0x800705B4}  # of UI Automation, and of Windows while a folder window opens
_GONE = {_NOT_AVAILABLE, 0x800706BA, 0x800706BE, 0x80010007, 0x80010012, 0x80010108}  # or its program ended
_UNSUPPORTED = {0x80040204, 0x80131509, 0x80004001}  # not supported, invalid operation, not implemented

# The first is the limit for finding a window. One that is busy or just closes gives no answer, so ask it again soon.
CONNECT_MS, CALL_MS = 500, 2000
FOCUS_S = 0.3
KNOB_PX = 20
MAX_ELEMENTS = 2000  # per window. Nobody can use more, and reading them takes time.
MAX_TEXT, MAX_VALUE, MAX_DIALOG = 100_000, 4000, 300  # characters

Layer = tuple[int, Rect | None]  # a window and its visible frame


# Pure logic


def visible(elements: Iterable[Element], frame: Rect | None) -> list[Element]:
    """Elements with a size that lie at least partly inside the window."""

    def inside(r: Rect | None) -> bool:
        if not r or r.width <= 0 or r.height <= 0:
            return False
        return not frame or (
            r.left < frame.right and r.right > frame.left and r.top < frame.bottom and r.bottom > frame.top
        )

    return [e for e in elements if inside(e.rect)]


def useful(elements: Iterable[Element]) -> list[Element]:
    """Without containers, parts of scroll bars and repetitions."""

    def wanted(e: Element) -> bool:
        if e.role in _CONTAINERS or _SCROLL_BAR_PART.fullmatch(e.automation_id):
            return False
        return e.role in INTERACTIVE or bool(e.name or e.automation_id)

    return once(filter(wanted, elements))


def once(elements: Iterable[Element]) -> list[Element]:
    """Windows can list an open menu a second time, as a part of the window. A wrapper repeats its only button."""
    kept: dict[Any, Element] = {}
    for e in elements:
        key = (e.name, e.rect)
        if key not in kept or (e.role in INTERACTIVE and kept[key].role not in INTERACTIVE):
            kept[key] = e
    return list(kept.values())


def reading_order(elements: Iterable[Element]) -> list[Element]:
    """Line by line. Controls of one line rarely start at exactly the same height, so compare their middles."""

    def middle(e: Element) -> int:
        return e.rect.top + min(e.rect.height, 40) // 2  # a tall list belongs where it starts

    lines: list[list[Element]] = []
    for e in sorted(elements, key=middle):
        if lines and middle(e) - middle(lines[-1][0]) <= _SAME_LINE:
            lines[-1].append(e)
        else:
            lines.append([e])
    return [e for line in lines for e in sorted(line, key=lambda e: e.rect.left)]


def name_rows(elements: Iterable[Element], texts: Iterable[Element]) -> None:
    """Web pages and Electron programs have list rows without a name. Call them by the first text inside."""
    texts = reading_order(texts)
    for row in elements:
        if row.role in ITEMS and not row.name:
            row.name = next((t.name for t in texts if t.name and row.rect.contains(*t.rect.center)), "")


def dialog_text(title: str, texts: Iterable[Element]) -> str:
    return " ".join(" ".join([title, *(t.name for t in reading_order(texts))]).split())[:MAX_DIALOG]


def tell(elements: Iterable[Element], text: str, default: str) -> None:
    """Tell elements what the dialog around them says, and which button Enter presses there."""
    for e in elements:
        e.dialog, e.submits = text, "" if e.role in _BUTTONS else default


def has_page(elements: Iterable[Element]) -> bool:
    """True when a web page and something on it can be read."""
    elements = list(elements)
    pages = [e for e in elements if e.role == "document"]
    return any(e is not page and page.rect.contains(*e.rect.center) for page in pages for e in elements)


def same_text(a: str, b: str) -> bool:
    """Every toolkit has its own line ends."""
    return a.replace("\r\n", "\n").replace("\r", "\n") == b.replace("\r\n", "\n").replace("\r", "\n")


def knob_point(track: Rect, level: float, knob: Rect | None = None, now: float = 0.0) -> tuple[int, int]:
    """Where the middle of a slider's knob is at `level` (0 to 1).

    `knob` and `now` are the knob and the level at this moment. They tell which end is the lowest level: some vertical
    sliders begin at the top. Without a knob, it is as wide as the slider is high.
    """
    flat = track.width >= track.height
    first, length = (track.left, track.width) if flat else (track.top, track.height)
    size = min((knob.width if flat else knob.height) if knob else min(track.width, track.height, KNOB_PX), length)

    def at(part: float) -> int:
        return round(first + size / 2 + part * (length - size))

    reverse = not flat
    if knob:
        middle = knob.center[0 if flat else 1]
        there, mirrored = abs(at(now) - middle), abs(at(1 - now) - middle)
        reverse = mirrored < there if there != mirrored else reverse
    place = at(1 - level if reverse else level)
    x, y = track.center
    return (place, y) if flat else (x, place)


def label(element: Element) -> str:
    return f'{element.role} "{element.name or element.automation_id}"'


# UI Automation


def _connect() -> tuple[Any, Any]:
    """Load comtypes and make the client. Takes a few hundred milliseconds, on first use a few seconds.

    comtypes sets up COM on the thread that imports it. That must never be the tkinter thread, which
    needs the other COM mode.
    """
    sys.coinit_flags = 0  # COINIT_MULTITHREADED
    import comtypes
    from comtypes.client import GetModule

    # Keeps the multithreaded mode alive, and gives it to every thread that did not choose a mode.
    ctypes.OleDLL("ole32").CoIncrementMTAUsage(ctypes.byref(ctypes.c_void_p()))
    types = GetModule("UIAutomationCore.dll")
    api = comtypes.CoCreateInstance(types.CUIAutomation8._reg_clsid_, types.IUIAutomation2)
    api.ConnectionTimeout, api.TransactionTimeout = CONNECT_MS, CALL_MS
    return types, api


def _code(error: COMError) -> int:
    return error.hresult & 0xFFFFFFFF


@contextmanager
def _readable(what: str, acts: bool = False) -> Iterator[None]:
    """Turns COM errors into messages for the user.

    A read can simply be tried again. An action that failed cannot (`acts`): it may have worked all the same.
    """
    try:
        yield
    except COMError as e:
        code = _code(e)
        if code in _GONE:
            raise TargetNotFound(f"{what} is no longer on the screen.") from e
        if code == _NOT_ENABLED:
            raise ActionFailed(f"{what} is disabled.") from e
        if code in _TIMEOUTS or (code == _FAIL and not acts):
            raise (ActionFailed if acts else NotAnswering)(f"{what} does not answer.") from e
        raise ActionFailed(f"{what} does not work: Windows error 0x{code:08X}.") from e


def _marks_dialog(pointer: Any) -> bool:
    """True for a part of a page or a program that looks like a dialog window."""
    get = pointer.GetCachedPropertyValue
    return bool(get(_IS_DIALOG)) or (
        get(_FRAMEWORK) == _FIREFOX and any(get(prop) == value for prop, value in _FIREFOX_DIALOG)
    )


class Uia:
    """Make it on a background thread, then use it from any thread.

    `on_top` returns something that changes when a dialog or a menu opens.
    """

    def __init__(self, pool: ThreadPoolExecutor, on_top: Callable[[], Any]):
        self._types, self._api = _connect()
        self._pool, self._on_top = pool, on_top
        self._walker = self._api.ControlViewWalker

        self._cache = self._cache_request(_READ)
        self._focus_cache = self._cache_request(_READ_FAST)
        self._dialog_cache = self._cache_request((*_READ, _STATE))
        self._click_cache = self._cache_request(
            (_ENABLED, _HWND, _READ_ONLY, _EXPANDED, _DEFAULT_ACTION, _FRAMEWORK), (*_CLICK_PATTERNS, "Value")
        )
        self._visible = self._all(self._is(_CONTROL, True), self._is(_OFFSCREEN, False))
        actionable = self._any(
            *(self._is(_TYPE, CONTROL_TYPES[role]) for role in sorted(INTERACTIVE)),
            self._is(_FOCUSABLE, True),
            self._is(_CAN_INVOKE, True),
        )
        self._actionable = self._all(self._visible, actionable)
        text = self._is(_TYPE, CONTROL_TYPES["text"])
        in_firefox = self._any(*(self._is(prop, value) for prop, value in _FIREFOX_DIALOG))
        dialog = self._any(self._is(_IS_DIALOG, True), self._all(self._is(_FRAMEWORK, _FIREFOX), in_firefox))
        self._texts = self._all(self._visible, text)
        self._listed = self._all(self._visible, self._any(actionable, dialog))
        self._listed_or_text = self._all(self._visible, self._any(actionable, dialog, text))
        question = self._all(self._is(_FRAMEWORK, _FIREFOX), self._is(_TYPE, CONTROL_TYPES["group"]))
        button = self._is(_TYPE, CONTROL_TYPES["button"])
        self._dialog_parts = self._all(self._visible, self._any(text, button, question))
        self._dialogs = self._api.CreateTreeWalker(dialog)

    def _cache_request(self, properties: Sequence[int], patterns: Sequence[str] = ()) -> Any:
        # The default mode "full" keeps the connection to the real element, so patterns work later.
        request = self._api.CreateCacheRequest()
        for number in properties:
            request.AddProperty(number)
        for name in patterns:
            request.AddPattern(PATTERNS[name])
        return request

    def _is(self, prop: int, value: Any) -> Any:
        return self._api.CreatePropertyCondition(prop, value)

    def _all(self, *conditions: Any) -> Any:
        return reduce(self._api.CreateAndCondition, conditions)

    def _any(self, *conditions: Any) -> Any:
        return reduce(self._api.CreateOrCondition, conditions)

    # Reading

    def elements(self, window: WindowInfo, layers: Sequence[Layer], is_dialog: bool = False) -> list[Element]:
        """Everything a user can act on, in reading order, layer by layer.

        Plain text only counts in a dialog, or when there is nothing else. `is_dialog`: the window is one.
        """
        found = self._list(window, layers, is_dialog)
        if is_dialog:
            self._tell(found, window)
        return found

    def _tell(self, elements: list[Element], window: WindowInfo, root: Any = None) -> None:
        with _readable(f'The window "{window.title}"'):
            try:
                tell(elements, *self._describe(window, root))
            except COMError as e:
                if _code(e) not in _GONE:  # else it just closed
                    raise

    def _list(self, window: WindowInfo, layers: Sequence[Layer], with_text: bool) -> list[Element]:
        condition = self._listed_or_text if with_text else self._listed
        found, dialogs = [], []
        for layer in layers:
            read = []
            for e in self._read(window, layer, condition):
                (dialogs if e.role not in INTERACTIVE and _marks_dialog(e.handle) else read).append(e)
            if any(e.role in ITEMS and not e.name for e in read):
                name_rows(read, self._read(window, layer, self._texts))
            found += reading_order(useful(read))
        found = once(found)
        for dialog in dialogs:  # not a window, but a part of the page or the program that looks like one
            self._tell([e for e in found if dialog.rect.contains(*e.rect.center)], window, dialog.handle)
        return found if found or with_text else self._list(window, layers, with_text=True)

    def find(self, target: Target, window: WindowInfo, layers: Sequence[Layer], is_dialog: bool) -> Element | None:
        """What locate.best() would choose from elements(), but without reading everything when a name or ID fits.

        Unlike elements(), this also finds texts and containers, when the target has their ID or role.
        """
        special = bool(target.role) and target.role not in INTERACTIVE
        exact = []
        if target.automation_id:
            exact.append(self._all(self._visible, self._is(_ID, target.automation_id)))
        if target.name:
            name = self._api.CreatePropertyConditionEx(_NAME, target.name.strip(), _IGNORE_CASE)
            exact.append(self._all(self._visible if special else self._actionable, name))
        if exact:
            for_name, for_id = [], []
            for layer in layers:
                found = reading_order(self._read(window, layer, self._any(*exact)))
                for_id += [e for e in found if target.automation_id and e.automation_id == target.automation_id]
                for_name += found if special else useful(found)
            best = locate.best(target, once(for_id)) or locate.best(target, for_name)
            if best and locate.score(target, best) >= locate.EXACT:
                return best
            if not target.name:
                return None  # the ID was the only thing known about it
        return locate.best(target, self._list(window, layers, is_dialog or special))

    def refresh(self, element: Element) -> Element | None:
        try:
            pointer = element.handle.BuildUpdatedCache(self._cache)
        except COMError as e:
            if _code(e) in _GONE:
                return None
            with _readable(label(element)):
                raise
        fresh = self._element(pointer, element.window, element.app)
        fresh.name = fresh.name or element.name  # from name_rows()
        return fresh if not pointer.CachedIsOffscreen and visible([fresh], None) else None

    def in_dialog(self, element: Element, window: WindowInfo, is_dialog: bool) -> Element | None:
        """Fill in `dialog` and `submits`, which the safety rules ask about. None when the element is gone."""
        try:
            # Not NormalizeElement: that is an error when there is no dialog around the element.
            root = None if is_dialog else self._dialogs.GetParentElementBuildCache(element.handle, self._dialog_cache)
            if is_dialog or root:
                tell([element], *self._describe(window, root))
        except COMError as e:
            if _code(e) in _GONE:
                return None
            with _readable(label(element)):
                raise
        return element

    def _describe(self, window: WindowInfo, root: Any = None) -> tuple[str, str]:
        """The text of a dialog and the name of its default button. Without `root` the whole window is the dialog."""
        title = root.CachedName or "" if root else window.title
        pointer = root or self._api.ElementFromHandle(window.handle)
        parts = self._find_all(pointer, self._dialog_parts, self._dialog_cache, window)
        default = "" if root else windows.default_button(window.handle)
        for e in parts:
            if not default and e.role == "button" and (e.handle.GetCachedPropertyValue(_STATE) or 0) & _STATE_DEFAULT:
                default = e.name
        buttons = {e.name for e in parts if e.role == "button"}  # Firefox repeats their names as groups
        return dialog_text(title, [e for e in parts if e.role != "button" and e.name not in buttons]), default

    def focused(self, window: WindowInfo, text: bool = False) -> Element | None:
        """The element with the keyboard focus. Every key press asks for it, so it has long text only with `text`."""
        try:
            pointer = self._api.GetFocusedElementBuildCache(self._focus_cache)
        except COMError as e:
            if _code(e) in _TIMEOUTS:  # not the same as "nothing": the safety rules must know where a key goes
                raise NotAnswering(f'The window "{window.title}" does not answer.') from e
            return None  # nothing has the focus, or it is moving right now
        if not pointer or pointer.CachedProcessId == os.getpid():
            return None
        element = self._element(pointer, window.title, window.app, with_value=False)
        if element.password or element.role not in _WITH_VALUE:
            return element
        if text:
            element.value = (self._value(pointer) or self._text(pointer))[:MAX_TEXT]
        elif element.role != "document" and not windows.is_multiline_edit(pointer.CachedNativeWindowHandle or 0):
            element.value = self._value(pointer)[:MAX_VALUE]
        return element

    def element_at(self, x: int, y: int, window: WindowInfo) -> Element | None:
        """The element a user means with a click here: not the text inside a button, but the button."""
        try:
            pointer = self._api.ElementFromPointBuildCache(wintypes.POINT(x, y), self._cache)
            first = None
            for _ in range(4):
                if not pointer or pointer.CachedProcessId == os.getpid():
                    break
                element = self._element(pointer, window.title, window.app)
                first = first or element
                if element.role in INTERACTIVE - {"edit"} or element.focused:
                    element.name = element.name or first.name
                    return element
                pointer = self._walker.GetParentElementBuildCache(pointer, self._cache)
            return first
        except COMError:  # it closed because of the click
            return None

    def _read(self, window: WindowInfo, layer: Layer, condition: Any) -> list[Element]:
        """One call to the other program, whatever the number of elements."""
        hwnd, frame = layer
        with _readable(f'The window "{window.title}"'):
            try:
                found = self._find_all(self._api.ElementFromHandle(hwnd), condition, self._cache, window)
            except COMError as e:
                closed = _code(e) in _GONE or (hwnd != window.handle and not windows.is_open(hwnd))
                if closed:  # a menu, just now
                    return []
                raise
        return visible(found, frame)

    def _find_all(self, root: Any, condition: Any, cache: Any, window: WindowInfo) -> list[Element]:
        found = root.FindAllBuildCache(_DESCENDANTS, condition, cache)
        count = min(found.Length, MAX_ELEMENTS) if found else 0
        return [self._element(found.GetElement(i), window.title, window.app) for i in range(count)]

    def _element(self, pointer: Any, window: str, app: str, with_value: bool = True) -> Element:
        """Only reads cached values, so this never waits for the other program."""
        r = pointer.CachedBoundingRectangle
        role = ROLES.get(pointer.CachedControlType, "custom")
        password = bool(pointer.CachedIsPassword)
        value = pointer.GetCachedPropertyValue(_VALUE) if with_value and role in _WITH_VALUE and not password else ""
        return Element(
            role=role,
            name=(pointer.CachedName or "").strip(),
            automation_id=pointer.CachedAutomationId or "",
            window=window,
            app=app,
            rect=Rect(r.left, r.top, r.right, r.bottom),
            enabled=bool(pointer.CachedIsEnabled),
            focused=bool(pointer.CachedHasKeyboardFocus),
            password=password,
            value=value[:MAX_VALUE] if isinstance(value, str) else "",
            handle=pointer,
        )

    def _value(self, pointer: Any) -> str:
        try:
            value = pointer.GetCurrentPropertyValue(_VALUE)
        except COMError:
            return ""
        return value if isinstance(value, str) else ""

    def _text(self, pointer: Any) -> str:
        """The text of an editor that has no value, such as the Notepad of Windows 11."""
        try:
            pattern = self._pattern(pointer.GetCurrentPattern, "Text")
            return (pattern.DocumentRange.GetText(MAX_TEXT) or "") if pattern else ""
        except COMError:
            return ""

    def _pattern(self, get: Callable[[int], Any], name: str) -> Any:
        """A control pattern through GetCurrentPattern or GetCachedPattern, None when the element has none."""
        try:
            found = get(PATTERNS[name])
        except COMError as e:
            if _code(e) in _UNSUPPORTED:
                return None
            raise
        return found.QueryInterface(getattr(self._types, f"IUIAutomation{name}Pattern")) if found else None

    # Acting

    def click(self, element: Element) -> str | None:
        """A left click without the mouse. None when the element offers nothing that fits."""
        with _readable(label(element), acts=True):
            pointer = element.handle.BuildUpdatedCache(self._click_cache)
            if not pointer.CachedIsEnabled:
                raise ActionFailed(f"{label(element)} is disabled.")
            for name, action in self._click_actions(pointer, element.role):
                if self._run(action):
                    return name
        return None

    def _click_actions(self, pointer: Any, role: str) -> Iterator[tuple[str, Callable[[], None]]]:
        patterns = {name: self._pattern(pointer.GetCachedPattern, name) for name in _CLICK_PATTERNS}
        framework, hwnd = pointer.GetCachedPropertyValue(_FRAMEWORK), pointer.CachedNativeWindowHandle or 0
        if role == "menuitem" and framework not in _GOOD_MENUS:
            return
        if role == "button" and windows.is_button(hwnd):
            yield "button_message", lambda: windows.press_button(hwnd)
        if framework == "WinForm":
            patterns["Invoke"] = patterns["LegacyIAccessible"] = None
        if role in ITEMS and patterns["SelectionItem"]:
            yield "select", patterns["SelectionItem"].Select
        if patterns["Invoke"]:
            yield "invoke", patterns["Invoke"].Invoke
        if patterns["SelectionItem"]:
            yield "select", patterns["SelectionItem"].Select
        if patterns["Toggle"]:
            yield "toggle", patterns["Toggle"].Toggle
        if patterns["ExpandCollapse"]:
            state = pointer.GetCachedPropertyValue(_EXPANDED)  # 0 closed, 1 open, 2 partly open, 3 has no children
            if state == 1:
                yield "collapse", patterns["ExpandCollapse"].Collapse
            elif state != 3:
                yield "expand", patterns["ExpandCollapse"].Expand
        if patterns["LegacyIAccessible"] and pointer.GetCachedPropertyValue(_DEFAULT_ACTION):
            yield "default_action", patterns["LegacyIAccessible"].DoDefaultAction

    def _run(self, action: Callable[[], None]) -> bool:
        """Call a pattern method. False when the element does not support it after all.

        A button that opens a dialog can keep Invoke waiting until the dialog closes. So the call runs on
        another thread, and a new window on top means that it worked. Without a new window the call ends
        after CALL_MS. The click has arrived by then, so a timeout counts as done as well. The same is
        true for an element that is gone after the call: "Close" removes its own button.
        """
        before = self._on_top()
        end = time.monotonic() + 2 * CALL_MS / 1000
        call = self._pool.submit(action)
        while True:
            try:
                call.result(timeout=0.005)
                return True
            except TimeoutError:
                if self._on_top() != before or time.monotonic() > end:
                    return True
            except COMError as e:
                if _code(e) in _UNSUPPORTED:
                    return False
                if _code(e) in _GONE or _code(e) in _TIMEOUTS:
                    return True
                raise

    def set_value(self, element: Element, text: str) -> bool:
        """Replace the whole text in one call. False when the field cannot do that or did not take it."""
        with _readable(label(element), acts=True):
            pointer = element.handle.BuildUpdatedCache(self._click_cache)
            pattern = self._pattern(pointer.GetCachedPattern, "Value")
            if not pattern or pointer.GetCachedPropertyValue(_READ_ONLY):
                return False
            # A web page in Chromium shows the text but gets no input event, so Discord would send nothing.
            # Firefox changes the text only after the call, so nobody knows whether it took it.
            if pointer.GetCachedPropertyValue(_FRAMEWORK) in ("Chrome", _FIREFOX):
                return False
            # It clears the "changed" mark of a classic editor, and Notepad would then close without saving.
            if windows.is_multiline_edit(pointer.CachedNativeWindowHandle or 0):
                return False
            return self._run(lambda: pattern.SetValue(text)) and same_text(pattern.CurrentValue or "", text)

    def focus(self, element: Element) -> bool:
        """Give the element the keyboard focus. True once it has it."""
        if self._has_focus(element.handle):
            return True
        try:
            element.handle.SetFocus()
        except COMError as e:
            if _code(e) in _GONE:
                with _readable(label(element)):
                    raise
            return False
        end = time.monotonic() + FOCUS_S
        while not self._has_focus(element.handle):
            if time.monotonic() > end:
                return False
            time.sleep(0.005)
        return True

    def _has_focus(self, pointer: Any) -> bool:
        """True when the element, or something inside it, has the keyboard focus. A combo box gives it to its field."""
        try:
            return self._is_inside(self._api.GetFocusedElement(), pointer, 4)
        except COMError:  # the focus is moving right now
            return False

    def is_at(self, element: Element, x: int, y: int) -> bool:
        """True when a screen pixel shows the element or something inside it."""
        try:
            return self._is_inside(self._api.ElementFromPoint(wintypes.POINT(x, y)), element.handle, 10)
        except COMError:
            return False

    def _is_inside(self, node: Any, pointer: Any, levels: int) -> bool:
        for _ in range(levels):
            if not node:
                break
            if self._api.CompareElements(node, pointer):
                return True
            node = self._walker.GetParentElement(node)
        return False

    def clickable_point(self, element: Element) -> tuple[int, int]:
        try:
            point, found = element.handle.GetClickablePoint()
            if found and element.rect.contains(point.x, point.y):
                return point.x, point.y
        except COMError:  # it has none. The caller checks what is at the middle.
            pass
        return element.rect.center

    def knob(self, slider: Element, level: float | None = None) -> tuple[int, int]:
        """The middle of the slider's knob, now or at another level (0 to 1)."""
        with _readable(label(slider)):
            low, now, high = (slider.handle.GetCurrentPropertyValue(p) for p in (_LEVEL_MIN, _LEVEL, _LEVEL_MAX))
            found = slider.handle.FindFirstBuildCache(
                _DESCENDANTS, self._is(_TYPE, CONTROL_TYPES["thumb"]), self._cache
            )
        knob = self._element(found, slider.window, slider.app).rect if found else None
        if knob and (knob.width <= 0 or knob.height <= 0):
            knob = None
        if level is None and knob:
            return knob.center
        if not all(isinstance(n, (int, float)) for n in (low, now, high)) or high <= low:
            try:
                low, now, high = 0, float(slider.value), 100  # the sliders of classic programs give a percentage
            except ValueError:
                raise ActionFailed(f"{label(slider)} does not tell its level.") from None
        now = min(1.0, max(0.0, (now - low) / (high - low)))
        return knob_point(slider.rect, now if level is None else level, knob, now)

    def scroll(self, direction: str, notches: int, element: Element | None, hwnd: int) -> bool:
        """Scroll the element, what it is in, or else the largest area that scrolls. False when nothing can."""
        prop = _SCROLLS_Y if direction in ("up", "down") else _SCROLLS_X
        step = _SMALL_FORWARD if direction in ("down", "right") else _SMALL_BACK
        amounts = (_NO_SCROLL, step) if prop == _SCROLLS_Y else (step, _NO_SCROLL)
        with _readable("The window", acts=True):
            pointer = self._scroll_area(prop, element, hwnd)
            pattern = pointer and self._pattern(pointer.GetCurrentPattern, "Scroll")
            if not pattern:
                return False
            for i in range(notches * _LINES_PER_NOTCH):
                try:
                    pattern.Scroll(*amounts)
                except COMError as e:
                    if _code(e) in _UNSUPPORTED:  # some programs report the end this way
                        return i > 0
                    raise
        return True

    def _scroll_area(self, prop: int, element: Element | None, hwnd: int) -> Any:
        node = element.handle if element else None
        while node:
            if node.GetCurrentPropertyValue(prop):
                return node
            node = self._walker.GetParentElement(node)
        condition = self._all(self._visible, self._is(prop, True))
        found = self._api.ElementFromHandle(hwnd).FindAllBuildCache(_DESCENDANTS, condition, self._cache)
        areas = [found.GetElement(i) for i in range(found.Length)] if found else []

        def size(pointer: Any) -> int:
            r = pointer.CachedBoundingRectangle
            return (r.right - r.left) * (r.bottom - r.top)

        return max(areas, key=size, default=None)
