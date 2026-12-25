"""Reading elements and using their patterns, on a real window of another program."""

from __future__ import annotations

import statistics
import sys
import time

import pytest

from fastcursor.errors import ActionFailed, Blocked, TargetNotFound
from fastcursor.model import Target

pytestmark = [pytest.mark.windows, pytest.mark.timeout(120)]
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

from conftest import until  # noqa: E402


def by_id(desktop) -> dict:
    return {e.automation_id: e for e in desktop.elements() if e.automation_id}


def test_elements_have_role_name_id_and_state(desktop, testapp):
    found = by_id(desktop)
    wanted = {
        "save": ("button", "Save"), "disabled": ("button", "Not now"), "name": ("edit", "Name"),
        "pin": ("edit", "PIN"), "check": ("checkbox", "Remember me"), "color": ("combobox", "Color"),
    }  # fmt: skip
    assert {id: (found[id].role, found[id].name) for id in wanted if id in found} == wanted
    assert found["notes"].role in ("edit", "document")
    assert found["save"].enabled and not found["disabled"].enabled
    assert found["save"].app == "powershell.exe" and found["save"].window == "fastcursor test app"
    assert not any(e.dialog or e.submits for e in found.values())


def test_rows_outside_of_the_visible_part_are_left_out(desktop, testapp):
    rows = [e.name for e in desktop.elements() if e.role == "listitem"]
    assert rows[:3] == ["Row 0", "Row 1", "Row 2"]
    assert 5 <= len(rows) < 20


def test_order_is_line_by_line(desktop, testapp):
    ids = [e.automation_id for e in desktop.elements()]
    order = ["save", "disabled", "ask", "name", "pin", "notes", "check", "color"]
    assert [id for id in ids if id in order] == order


def test_the_password_is_never_read(desktop, testapp):
    pin = by_id(desktop)["pin"]
    assert pin.password and pin.value == ""
    assert desktop.click(pin) == "focus"
    for focused in (desktop.focused(), desktop._focused_text()):
        assert focused.automation_id == "pin" and focused.password and focused.value == ""
    assert "hunter2" not in "".join(map(repr, desktop.elements()))


def test_find(desktop, testapp):
    find = lambda **target: desktop.find(Target(**target))  # noqa: E731
    assert find(automation_id="save").name == "Save"
    assert find(role="button", name="SAVE").automation_id == "save"
    assert find(role="button", name="delete all").automation_id == "ask"  # its name ends with dots
    assert find(name="Name").role == "edit"  # not the label next to it
    assert find(automation_id="pad").name == "Pad"
    assert find(role="button", name="Print") is None
    assert find(automation_id="print") is None


def test_refresh(desktop, testapp):
    name = testapp.find(id="name")
    assert desktop.type_text("before", name, replace=True)
    assert desktop.refresh(name).value == "before"
    vanish = testapp.find(id="vanish")
    desktop.click(vanish)
    assert testapp.logged("vanish")
    assert until(lambda: desktop.refresh(vanish) is None)
    with pytest.raises(TargetNotFound):
        desktop.click(vanish)
    with pytest.raises(TargetNotFound):
        desktop.click(vanish, "right")


def test_an_element_that_appears_later_is_found(desktop, testapp):
    desktop.click(testapp.find(id="later"))
    start = time.monotonic()
    late = testapp.find(role="button", name="Late", limit_s=3)
    assert time.monotonic() - start < 1.5
    desktop.click(late)
    assert testapp.logged("late")


def test_click_a_button(desktop, testapp):
    assert desktop.click(testapp.find(id="save")) != "send_input"
    assert testapp.logged("save")
    assert until(lambda: desktop.find(Target(automation_id="log")).name == "save")
    with pytest.raises(ActionFailed, match="disabled"):
        desktop.click(testapp.find(id="disabled"))


def test_click_a_checkbox(desktop, testapp):
    check = testapp.find(id="check")
    desktop.click(check)
    assert testapp.logged("check True")
    desktop.click(check)
    assert testapp.logged("check False")


def test_a_button_that_opens_a_dialog_returns_at_once(desktop, testapp, show):
    ask = testapp.find(id="ask")
    start = time.perf_counter()
    how = desktop.click(ask)
    took = time.perf_counter() - start
    show(f"click that opens a dialog: {took * 1000:.0f} ms, {how}")
    assert took < 1.5
    dialog = until(lambda: (front := desktop.foreground()) and front.title == "Question" and front)
    assert dialog, "the dialog is not in front"
    said = "Question Delete everything?"
    assert "Delete everything?" in [e.name for e in desktop.elements() if e.role == "text"]
    assert {e.dialog for e in desktop.elements()} == {said}
    assert desktop.focused().dialog == said
    no = testapp.find(role="button", name="No")
    assert no.dialog == desktop.refresh(no).dialog == said and no.submits == ""
    desktop.click(no)
    assert testapp.logged("answer No")


def test_a_dialog_that_a_program_draws_itself(desktop, testapp):
    desktop.click(testapp.find(id="own"))
    dialog = until(lambda: (front := desktop.foreground()) and front.title == "Clean up" and front)
    assert dialog, "the dialog is not in front"
    ok, note = testapp.find(role="button", name="OK"), testapp.find(role="edit", name="Note")
    assert "Erase the old files?" in ok.dialog and note.dialog == ok.dialog
    assert note.submits == ""  # Windows Forms does not tell. The safety rules then expect "OK".
    desktop.click(ok)
    assert testapp.logged("own dialog OK")


def test_choose_from_a_combo_box(desktop, testapp):
    desktop.click(testapp.find(id="color"))
    blue = testapp.find(role="listitem", name="Blue")
    desktop.click(blue)
    assert testapp.logged("color Blue")
    assert until(lambda: by_id(desktop)["color"].value == "Blue")


def test_menu(desktop, testapp):
    desktop.click(testapp.find(role="menuitem", name="File"))
    new = testapp.find(role="menuitem", name="New thing")
    assert {e.name: e.enabled for e in desktop.elements() if e.name.endswith(" thing")} == {
        "New thing": True, "Old thing": False,
    }  # fmt: skip
    desktop.click(new)
    assert testapp.logged("new thing")


def test_set_value(desktop, testapp):
    name = testapp.find(id="name")
    for text in ("Zażółć gęślą 東京 😀", "", "second"):
        assert desktop.type_text(text, name, replace=True) == "set_value"
        assert desktop.refresh(name).value == text


def test_nothing_goes_into_a_password_field(desktop, testapp):
    pin = testapp.find(id="pin")
    for replace in (False, True):
        with pytest.raises(Blocked):
            desktop.type_text("x", pin, replace)
    desktop.click(pin)
    with pytest.raises(Blocked):
        desktop.type_text("x")
    assert not testapp.logged("PIN changed", 0.3)


def test_element_under_the_pointer(desktop, testapp):
    save = testapp.find(id="save")
    assert desktop.uia.element_at(*save.rect.center, testapp.window).automation_id == "save"
    row = testapp.find(role="listitem", name="Row 2")
    assert desktop.uia.element_at(*row.rect.center, testapp.window).name == "Row 2"


def test_speed(desktop, testapp, show):
    save = testapp.find(id="save")
    calls = {
        "elements()": desktop.elements,
        "find by ID": lambda: desktop.find(Target(automation_id="save")),
        "find by name": lambda: desktop.find(Target(role="button", name="Save")),
        "find what is not there": lambda: desktop.find(Target(role="button", name="Print")),
        "refresh()": lambda: desktop.refresh(save),
        "focused()": desktop.focused,
        "foreground()": desktop.foreground,
        "windows()": desktop.windows,
    }
    for name, call in calls.items():
        times = []
        for _ in range(20):
            start = time.perf_counter()
            call()
            times.append((time.perf_counter() - start) * 1000)
        show(f"{name}: median {statistics.median(times):.1f} ms, worst {max(times):.1f} ms")
    show(f"{len(desktop.elements())} elements")
