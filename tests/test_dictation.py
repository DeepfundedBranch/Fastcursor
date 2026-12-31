import pytest

from fastcursor import dictation, safety
from fastcursor.model import Element, WindowInfo


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("Hello there.", ["Hello there. "]),
        ("Dear Sam, new line. Thank you.", ["Dear Sam, ", "shift+enter", "Thank you. "]),
        ("New line.", ["shift+enter"]),
        ("new paragraph", ["shift+enter", "shift+enter"]),
        ("Bye. New paragraph, see you", ["Bye. ", "shift+enter", "shift+enter", "see you "]),
        ("We have a new line of products.", ["We have a new line of products. "]),
        ("This is a new line.", ["This is a new line. "]),
        ("", []),
    ],
)
def test_steps(said, expected):
    assert [s.text for s in dictation.steps(said)] == expected


@pytest.mark.parametrize(
    ("role", "app", "fits"),
    [
        ("edit", "notepad.exe", True),
        ("textbox", "chrome.exe", True),
        ("document", "winword.exe", True),
        ("document", "firefox.exe", False),  # the page itself, where letters are shortcuts
        ("button", "notepad.exe", False),
        ("pane", "blender.exe", False),
        ("", "", False),
    ],
)
def test_only_text_fields_take_a_dictation(role, app, fits):
    window = WindowInfo(1, "Window", app)
    assert safety.takes_text(Element(role, "x") if role else None, window) is fits
