import pytest

from fastcursor import own
from fastcursor.config import Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(tmp_path)


@pytest.mark.parametrize(
    ("command", "name", "value"),
    [
        ("Turn on hands-free, please.", "hands_free", True),
        ("turn hands free off", "hands_free", False),
        ("Hands-free off", "hands_free", False),
        ("stop listening", "hands_free", False),
        ("read aloud on", "read_aloud", "on"),
        ("Read answers aloud", "read_aloud", "on"),
        ("turn off reading aloud", "read_aloud", "off"),
        ("visible mouse on", "visible_mouse", True),
        ("screenshots off", "always_look", False),
        ("turn on screenshots", "always_look", True),
        ("Dictation on.", "dictation", True),
        ("Turn off dictation", "dictation", False),
        ("Start dictating.", "dictation", True),
        ("Stop dictation.", "dictation", False),
        ("Bigger text.", "text_size", 125),
        ("normal text", "text_size", 0),
    ],
)
def test_changes(settings, command, name, value):
    change = own.change(command, settings, 100)
    assert (change.name, change.value) == (name, value) and change.message


@pytest.mark.parametrize("command", ["read this page aloud", "turn on the light", "open settings", "", "on", "text"])
def test_other_commands_are_no_settings(settings, command):
    assert own.change(command, settings, 100) is None


@pytest.mark.parametrize(
    ("size", "command", "new"),
    [(100, "bigger", 125), (110, "bigger", 125), (225, "bigger", 225), (125, "smaller", 100), (100, "smaller", 100),
     (160, "smaller", 150)],
)  # fmt: skip
def test_the_text_size_goes_in_steps(settings, size, command, new):
    assert own.change(f"{command} text", settings, size).value == new


def test_help_fits_the_settings(settings):
    settings.wake_word = "hey claude, jarvis"
    assert own.help_text(settings, voice=True).startswith('Say "hey claude" first')
    assert own.help_text(settings, voice=False).startswith("Examples:")
    settings.hands_free = False
    assert own.help_text(settings, voice=True).startswith("Examples:")
