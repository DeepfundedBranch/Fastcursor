import pytest

from fastcursor import keys


@pytest.mark.parametrize(
    "text, normal",
    [
        ("Ctrl+Shift+T", "ctrl+shift+t"),
        ("shift+control+t", "ctrl+shift+t"),
        ("Return", "enter"),
        ("win", "win"),
        ("ctrl++", "ctrl++"),
        ("+", "+"),
        ("ctrl+page down", "ctrl+pagedown"),
        ("alt + f4", "alt+f4"),
        ("ż", "ż"),
    ],
)
def test_normal(text, normal):
    assert keys.normal(text) == normal
    assert keys.normal(normal) == normal


@pytest.mark.parametrize("text", ["", "ctrl+", "foo", "t+ctrl", "ctrl+foo", "f25", "hello+a"])
def test_bad_keys(text):
    with pytest.raises(ValueError):
        keys.parse(text)
