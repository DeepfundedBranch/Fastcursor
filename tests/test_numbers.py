import pytest
from fakes import FakeBrowser, FakeDesktop, FakeUI, element

from fastcursor import numbers
from fastcursor.control import RunControl
from fastcursor.errors import FastcursorError
from fastcursor.executor import Executor
from fastcursor.model import CHROME, AppEntry, Rect, WindowInfo
from fastcursor.router import Router
from fastcursor.stats import RouteStats
from fastcursor.steplog import StepLog


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("7", 7), ("12", 12), ("twelve", 12), ("twenty", 20), ("Twenty-five", 25), ("twenty 5", 25), ("two", 2),
        ("to", 2), ("for", 4), ("one hundred", 100), ("one hundred and five", 105), ("two hundred thirty one", 231),
        ("nineteen", 19), ("", None), ("five twenty", None), ("twenty twelve", None), ("save", None),
        ("five save", None), ("hundred", None), ("²", None),
    ],
)  # fmt: skip
def test_number(text, value):
    assert numbers.number(text) == value


@pytest.mark.parametrize(
    ("text", "index"),
    [("two", 1), ("Number 2.", 1), ("the second one", 1), ("number one", 0), ("option three", 2), ("first", 0),
     ("cancel", None), ("zero", None)],
)  # fmt: skip
def test_place_in_a_list(text, index):
    assert numbers.place(text) == index


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


class Rig:
    def __init__(self, tmp_path):
        self.save, self.delete = element("button", "Save"), element("button", "Delete")
        self.off, self.field = element("button", "Off", enabled=False), element("edit", "Name")
        self.desktop = FakeDesktop(
            [element("text", "Hello"), self.save, self.off, self.field, self.delete, element("link", "", rect=None)],
            apps=[AppEntry("Paint", "paint")],
        )
        self.browser, self.ui, control = FakeBrowser(), FakeUI(), RunControl()
        from fastcursor.config import Settings
        from fastcursor.vault import RouteStore

        settings = Settings(tmp_path)
        self.executor = Executor(self.desktop, self.browser, self.ui, control, settings, StepLog(tmp_path / "logs"))
        self.router = Router(
            self.desktop, self.browser, RouteStore(tmp_path / "routes"), RouteStats(tmp_path / "stats.json"),
            self.executor, None, self.ui, control,
        )  # fmt: skip


def test_show_and_click(rig):
    result = rig.router.handle("Show numbers")
    assert result.ok and rig.ui.places == [rig.save.rect, rig.field.rect, rig.delete.rect]
    assert rig.ui.statuses[-1].message == "Say or type a number from 1 to 3."
    result = rig.router.handle("one")
    assert result.ok and rig.desktop.log == [("click", "Save", "left", 1)]
    assert len(rig.ui.places) == 3  # drawn again for the next click
    rig.router.handle("Double-click number 2.")
    rig.router.handle("right click 2")
    assert rig.desktop.log[1:] == [("click", "Name", "left", 2), ("click", "Name", "right", 1)]


def test_the_safety_rules_stay(rig):
    rig.ui.confirm_answer = False
    rig.router.handle("show numbers")
    result = rig.router.handle("3")
    assert result.outcome == "declined" and rig.desktop.log == []
    assert "Delete" in rig.ui.asked[0][1]


def test_a_wrong_number(rig):
    rig.router.handle("show numbers")
    result = rig.router.handle("click 9")
    assert not result.ok and result.error == "There is no number 9. The last one is 3."
    assert rig.desktop.log == [] and len(rig.ui.places) == 3


def test_other_commands_and_hide(rig):
    assert not rig.router.handle("2").ok  # there are no numbers yet
    rig.router.handle("show numbers")
    assert rig.router.handle("scroll down 3").ok and len(rig.ui.places) == 3
    assert rig.router.handle("hide numbers").ok and rig.ui.places == []
    assert rig.router.handle("scroll down 3").ok and rig.ui.places == []


def test_another_window_or_a_changed_one(rig):
    rig.router.handle("show numbers")
    rig.desktop.window_list.insert(0, WindowInfo(7, "Mail", "mail.exe", 700, Rect(0, 0, 500, 500)))
    result = rig.router.handle("1")
    assert not result.ok and "The window has changed" in result.error and rig.desktop.log == []
    assert len(rig.ui.places) == 3  # of the new window
    assert rig.router.handle("1").ok


def test_nothing_to_click(rig):
    rig.desktop.screen = [element("text", "Hello")]
    result = rig.router.handle("show numbers")
    assert not result.ok and "Nothing that can be clicked" in result.error and not rig.router.numbers.on


def test_a_failure_while_drawing_again_does_not_break_the_command(rig):
    rig.router.handle("show numbers")

    def broken():
        raise OSError("COM error")

    def scrolled(entry, _):
        rig.desktop.elements = broken

    rig.desktop.on_action = scrolled
    assert rig.router.handle("scroll down").ok and rig.ui.places == []


def test_a_page(rig):
    rig.desktop.window_list = [WindowInfo(5, "Example", "chrome.exe", 4242, Rect(900, 0, 1900, 800))]
    rig.browser.screen = [element("link", "Home", rect=Rect(10, 20, 50, 40), surface=CHROME)]
    rig.router.handle("show numbers")
    assert rig.ui.places == [Rect(1010, 120, 1050, 140)]
    rig.router.handle("number 1")
    assert rig.browser.log == [("click", "Home", "left", 1)]


def test_a_game_gets_no_numbers(rig):
    rig.desktop.d3d_fullscreen = True
    with pytest.raises(FastcursorError):
        rig.router.numbers.show()
    assert rig.ui.places == []
