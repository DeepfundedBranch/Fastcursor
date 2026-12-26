"""Real input, windows and programs through the whole `Desktop`, with the test window and with Notepad."""

from __future__ import annotations

import io
import os
import signal
import sys
import time

import pytest
from PIL import Image

from fastcursor.errors import ActionFailed
from fastcursor.model import AppEntry, Target
from fastcursor.win import screen, winapi, windows

pytestmark = [pytest.mark.windows, pytest.mark.timeout(120)]
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

from conftest import until  # noqa: E402

TEXT = "Zażółć gęślą jaźń, 東京 😀 {ctrl} +^%~"


# The mouse


def test_a_click_on_a_row_tells_the_program(desktop, testapp):
    assert desktop.click(testapp.find(role="listitem", name="Row 3")) == "send_input"
    assert testapp.logged("row Row 3")


def test_right_click_on_a_row_opens_its_menu(desktop, testapp):
    assert desktop.click(testapp.find(role="listitem", name="Row 4"), "right") == "send_input"
    assert testapp.logged("menu on Row 4")
    mute = testapp.find(role="menuitem", name="Mute")
    assert [e.name for e in desktop.elements()[:2]] == ["Profile", "Mute"]
    desktop.click(mute)
    assert testapp.logged("menu Mute")


def test_middle_and_double_click(desktop, testapp):
    pad = testapp.find(id="pad")
    desktop.click(pad, "middle")
    assert testapp.logged("click Middle")
    desktop.click(pad, "left", 2)
    assert testapp.logged("double Left")


def test_click_a_point_of_the_window(desktop, testapp):
    frame, (x, y) = desktop.foreground().rect, testapp.find(id="pad").rect.center
    desktop.click_point(((x - frame.left) / frame.width, (y - frame.top) / frame.height))
    assert testapp.logged("click Left")


def test_a_click_on_a_covered_target(desktop, testapp, start_testapp):
    """It goes to the part that is visible, and never to the other window."""
    pad = testapp.find(id="pad")
    x, y = pad.rect.center

    def cover(width):
        return start_testapp("-CoverX", str(x), "-CoverY", str(y), "-CoverWidth", str(width))

    half = cover(pad.rect.width // 2)
    try:
        testapp.to_front()
        desktop.click(pad, "right")
        assert testapp.logged("click Right")
    finally:
        half.end()
    whole = cover(pad.rect.width + 40)
    try:
        testapp.to_front()
        with pytest.raises(ActionFailed, match="Cover"):
            desktop.click(pad, "right")
        assert not testapp.logged("click Right", 0.3)
    finally:
        whole.end()


def test_scroll(desktop, testapp, show):
    rows = testapp.find(id="rows")
    visible = lambda: [e.name for e in desktop.elements() if e.role == "listitem"]  # noqa: E731
    top = visible()[0]
    show(f"scroll: {desktop.scroll('down', 2, rows)}")
    assert until(lambda: visible()[0] != top)
    desktop.scroll("down", 50, rows)
    assert until(lambda: "Row 99" in visible())
    desktop.scroll("up", 50, rows)
    assert until(lambda: "Row 0" in visible())


# Text


def test_type_into_a_field(desktop, testapp):
    name = testapp.find(id="name")
    desktop.type_text("", name, replace=True)
    assert desktop.type_text(TEXT, name) == "send_input"
    assert until(lambda: desktop.focused().value == TEXT), desktop.focused()


def test_replace_several_lines(desktop, testapp):
    text = lambda: desktop._focused_text().value  # noqa: E731
    notes = testapp.find(id="notes")
    desktop.type_text("old\nlines", notes)
    assert until(lambda: "lines" in text())
    assert desktop.focused().value == "", "focused() must not read a long text"
    desktop.type_text("new\nlines", notes, replace=True)
    assert until(lambda: text().split() == ["new", "lines"]), text()
    desktop.type_text("", notes, replace=True)
    assert until(lambda: text() == ""), text()


# Notepad


def editor(notepad):
    roles = ("document", "edit")  # depends on the version of Windows
    find = lambda: next(filter(None, (notepad.desktop.find(Target(role=r)) for r in roles)), None)  # noqa: E731
    found = until(find)
    assert found, "Notepad has no text field"
    return found


def test_notepad(desktop, notepad):
    text = lambda: desktop._focused_text().value  # noqa: E731
    field = editor(notepad)
    assert desktop.type_text(TEXT, field) == "send_input"
    assert until(lambda: text() == TEXT), text()

    desktop.click(notepad.find(role="menuitem", name="Edit"))
    desktop.click(notepad.find(role="menuitem", name="Select All"))
    assert until(lambda: not desktop.find(Target(role="menuitem", name="Select All"))), "the menu is still open"
    desktop.press("delete")
    assert until(lambda: text() == ""), text()

    desktop.type_text("first", field)
    desktop.type_text("second", field, replace=True)
    assert until(lambda: text() == "second"), text()

    # It must ask whether to save, so replacing the text may not hide the change from it.
    assert desktop.window_command(desktop.foreground(), "close")
    dont_save = notepad.find(role="button", name="Don't Save")
    assert desktop.foreground().handle != notepad.window.handle
    assert "save" in dont_save.dialog.lower()
    desktop.click(dont_save)
    assert until(lambda: notepad.process.poll() is not None), "Notepad is still open"


def test_enter_in_a_file_dialog_presses_its_default_button(desktop, notepad):
    desktop.press("ctrl+o")
    assert until(lambda: (front := desktop.foreground()) and front.title == "Open")
    field = until(lambda: (e := desktop.focused()) and e.role in ("edit", "combobox") and e)
    assert field, desktop.focused()
    assert field.submits == "Open" and field.dialog.startswith("Open")
    # While the dialog still loads the folder, Esc only stops that.
    assert until(lambda: desktop.foreground().handle == notepad.window.handle or desktop.press("esc"))


# Windows


def test_activate(desktop, testapp, notepad, show):
    for program in (testapp, notepad, testapp, notepad):
        start = time.perf_counter()
        assert desktop.activate(program.window)
        show(f"activate(): {(time.perf_counter() - start) * 1000:.0f} ms")
        assert desktop.foreground().handle == program.window.handle
        assert desktop.windows()[0].handle == program.window.handle
        assert desktop.blocked_reason(program.window) is None


def test_a_command_never_starts_in_our_own_window(desktop, notepad):
    visible = 0x10CF0000  # WS_OVERLAPPEDWINDOW | WS_VISIBLE
    own = winapi.CreateWindowExW(0, "Static", "ours", visible, 50, 50, 300, 200, None, None, None, None)
    try:
        assert windows.activate(own) and desktop.foreground() is None
        desktop.begin_command()
        assert desktop.foreground().handle == notepad.window.handle
    finally:
        desktop.end_command()
        winapi.DestroyWindow(own)


def test_our_own_panel_makes_room_for_a_click(desktop, notepad):
    x, y = desktop.foreground().rect.center
    top, visible = 0x08000008, 0x90000000  # WS_EX_TOPMOST | WS_EX_NOACTIVATE, WS_POPUP | WS_VISIBLE
    own = winapi.CreateWindowExW(top, "Button", "panel", visible, x - 50, y - 30, 100, 60, None, None, None, None)
    try:
        assert desktop.activate(notepad.window) and windows.root_at(x, y) == own
        assert desktop.click_point((0.5, 0.5)) == "send_input"
        assert not windows.rect(own).contains(x, y)
        assert (windows.rect(own).width, windows.rect(own).height) == (100, 60)
        assert desktop.foreground().handle == notepad.window.handle
    finally:
        winapi.DestroyWindow(own)


def test_window_commands(desktop, notepad):
    before = desktop.foreground().rect
    assert desktop.window_command(notepad.window, "maximize")
    assert until(lambda: desktop.foreground().rect.width > before.width)
    assert desktop.window_command(notepad.window, "restore")
    assert until(lambda: desktop.foreground().rect == before)
    assert desktop.window_command(notepad.window, "minimize")
    assert until(lambda: windows.IsIconic(notepad.window.handle))
    assert desktop.activate(notepad.window)
    assert until(lambda: desktop.foreground().rect == before)
    assert desktop.window_command(notepad.window, "close")
    assert until(lambda: notepad.process.poll() is not None)


def test_monitors_and_screenshot(desktop, notepad):
    assert screen.per_monitor_aware()
    [main] = [m for m in desktop.monitors() if m.primary]
    assert main.rect.left == main.rect.top == 0 and main.scale >= 1
    rect = desktop.foreground().rect
    full = Image.open(io.BytesIO(desktop.screenshot(5000)))
    assert full.format == "JPEG" and full.size == (rect.width, rect.height)
    assert len(full.convert("L").getcolors()) > 10, "the picture is empty"
    assert max(Image.open(io.BytesIO(desktop.screenshot(200))).size) == 200


# Programs


def test_start_a_program(desktop, show):
    start = time.perf_counter()
    apps = desktop.apps()
    show(f"{len(apps)} programs, waited {time.perf_counter() - start:.1f} s: {', '.join(a.name for a in apps[:15])}")
    assert all(a.name and a.launch_id for a in apps)
    assert {a.name for a in desktop.apps(reload=True)} == {a.name for a in apps}
    [notepad] = [a for a in apps if a.name == "Notepad"]
    old = {w.handle for w in desktop.windows()}
    desktop.launch(notepad)
    new = until(lambda: [w for w in desktop.windows() if w.app == "notepad.exe" and w.handle not in old], 15)
    assert new, "Notepad did not open"
    try:
        assert until(lambda: (front := desktop.foreground()) and front.handle == new[0].handle), "it is not in front"
    finally:
        os.kill(new[0].pid, signal.SIGTERM)


def test_a_program_that_does_not_exist(desktop):
    with pytest.raises(ActionFailed, match="Nonsense did not start"):
        desktop.launch(AppEntry("Nonsense", "no.such.program!App"))
