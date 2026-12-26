"""SendInput against a real window in another process."""

from __future__ import annotations

import ctypes
import sys
import time

import pytest

from fastcursor.errors import ActionFailed
from fastcursor.win import input as sent
from fastcursor.win import winapi
from fastcursor.win.message_thread import MessageThread

pytestmark = pytest.mark.windows
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

from tk_window import TkWindow  # noqa: E402


def pointer_reaches(place: tuple[int, int]) -> bool:
    end = time.monotonic() + 0.5
    while sent.cursor() != place and time.monotonic() < end:
        time.sleep(0.001)
    return sent.cursor() == place


@pytest.fixture(scope="module")
def shared():
    sent.set_dpi_awareness()
    window = TkWindow()
    yield window
    window.close()


@pytest.fixture
def window(shared):
    """Empty fields, no log, and the keyboard focus in the entry."""
    shared.start_in_entry()
    return shared


def test_struct_sizes():
    assert ctypes.sizeof(winapi.NOTIFYICONDATAW) == 976
    assert ctypes.sizeof(winapi.PROCESSENTRY32W) == 568


def test_pointer_lands_on_every_exact_pixel():
    width, height = winapi.GetSystemMetrics(0), winapi.GetSystemMetrics(1)
    places = [(x, height // 2) for x in range(width)] + [(width // 2, y) for y in range(height)]
    places += [(0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)]
    wrong, late = [], 0
    for place in places:
        sent._point_and_send(*place, [])
        late += sent.cursor() != place
        if len(wrong) < 10 and not pointer_reaches(place):
            wrong.append((place, sent.cursor()))
    print(f"the pointer was late {late} times")
    assert not wrong, f"on {width}x{height}: {wrong}"


@pytest.mark.parametrize("button, number", [("left", 1), ("middle", 2), ("right", 3)])
def test_click_hits_the_exact_pixel(window, button, number):
    left, top, right, bottom = window.state["rects"]["button"]
    corners = [(left, top), (right - 1, top), (left, bottom - 1), (right - 1, bottom - 1), window.center("button")]
    for corner in corners:
        sent.click(*corner, button=button)
        assert pointer_reaches(corner)
    expected = [["button", number, x, y, "button"] for x, y in corners]
    state = window.until(lambda s: len([e for e in s["log"] if e[0] == "button"]) >= len(corners))
    assert [e for e in state["log"] if e[0] == "button"] == expected


def test_double_click(window):
    sent.click(*window.center("button"), count=2)
    state = window.until(lambda s: ["double", "button"] in s["log"])
    assert ["double", "button"] in state["log"], state["log"]


def test_no_click_outside_of_all_screens():
    before = sent.cursor()
    with pytest.raises(ActionFailed, match="not on any screen"):
        sent.click(-5000, -5000)
    assert sent.cursor() == before


def test_wheel(window):
    sent.wheel("down", 3, *window.center("button"))
    # Tk can put steps that arrive together into one event.
    state = window.until(lambda s: sum(e[1] for e in s["log"] if e[0] == "wheel") == -360)
    assert sum(e[1] for e in state["log"] if e[0] == "wheel") == -360, state["log"]


@pytest.fixture
def edit():
    """A plain Windows text box of our own, with the focus. Returns a function that reads its text."""
    thread = MessageThread()
    thread.start()
    style = 0x90000000 | 0x00800000 | 0x0080  # POPUP | VISIBLE, BORDER, ES_AUTOHSCROLL
    box = thread.call(
        lambda: winapi.CreateWindowExW(8, "EDIT", "", style, 100, 400, 600, 40, None, None, None, None)
    )  # 8: always on top
    assert box, winapi.last_error()
    sent.click(300, 420)
    end = time.monotonic() + 5  # until then the keyboard still belongs to another window
    while winapi.GetForegroundWindow() != box and time.monotonic() < end:
        time.sleep(0.01)
    assert winapi.GetForegroundWindow() == box
    text = ctypes.create_unicode_buffer(5000)

    def read(length: int) -> str:
        end = time.monotonic() + 5
        while thread.call(lambda: winapi.GetWindowTextW(box, text, len(text))) < length and time.monotonic() < end:
            time.sleep(0.01)
        return text.value

    yield read
    thread.stop()


@pytest.mark.parametrize("text", ["zażółć gęślą jaźń € ñ 日本", "a😀b", "x" * 1500 + "y"])
def test_types_unicode(edit, text):
    sent.type_unicode(text)
    assert edit(len(text.encode("utf-16-le")) // 2) == text


def test_types_into_tk(window):
    # No Latin letters: Tk 8.6 posts the character code again as a key code, so "j" would become "j*".
    sent.type_unicode("żóćąę€")
    assert window.until(lambda s: len(s["entry"]) >= 6)["entry"] == "żóćąę€"


def test_tab_and_enter_are_keys(window):
    sent.type_unicode("żó\tąę\n")
    state = window.until(lambda s: ["key", "Return"] in s["log"])
    assert (state["entry"], state["password"], state["focus"]) == ("żó", "ąę", "password")
    assert ["key", "Return"] in state["log"], state["log"]


def test_press(window):
    for keys in ("a", "shift+b", "?", "@", "left", "x", "ctrl+home", "y"):
        sent.press(keys)
    state = window.until(lambda s: len(s["entry"]) >= 6)
    assert state["entry"] == "yaB?x@", state["log"]
    sent.press("ctrl+shift+end")
    sent.press("delete")
    assert window.until(lambda s: s["entry"] == "y")["entry"] == "y"


def test_no_key_stays_down(window):
    sent.press("ctrl+alt+shift+f8")
    assert sent.held_modifiers() == {}


def test_releases_modifiers_that_the_user_holds(window):
    control_down = sent._key(sent.VK["ctrl"])
    assert winapi.SendInput(1, ctypes.byref(control_down), ctypes.sizeof(control_down)) == 1
    assert sent.held_modifiers() == {sent.VK["ctrl"]: "ctrl"}
    sent.type_unicode("ż")
    assert sent.held_modifiers() == {}
    assert window.until(lambda s: s["entry"])["entry"] == "ż"


def test_unknown_key():
    with pytest.raises(ActionFailed, match="unknown key"):
        sent.press("ctrl+nokey")


def test_pointer_guard():
    set_cursor = ctypes.WinDLL("user32").SetCursorPos
    sent._point_and_send(300, 300, [])
    assert not sent.user_moved_pointer()
    set_cursor(305, 305)
    assert not sent.user_moved_pointer()
    set_cursor(340, 300)
    assert sent.user_moved_pointer()
    sent.reset_pointer()
    assert not sent.user_moved_pointer()
