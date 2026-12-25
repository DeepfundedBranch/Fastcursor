import pytest

from fastcursor.model import Step, Target, fill, params_in


def test_fill_does_not_expand_values_again():
    assert fill("a {x} b", {"x": "{y}", "y": "no"}) == "a {y} b"


def test_missing_parameter():
    with pytest.raises(KeyError):
        fill("{x}", {})


def test_params_are_unique_and_in_order():
    assert params_in("{b} {a} {b} {Not} {}") == ["b", "a"]


def test_step_fills_text_and_target():
    step = Step("click", Target("link", "{song}", window="Player"), text="").fill({"song": "Intro"})
    assert step.target.name == "Intro"


def test_unknown_action():
    with pytest.raises(ValueError):
        Step("shell", text="calc")


def test_values_in_an_address_are_encoded():
    search = Step("navigate", text="https://example.com/results?q={query}&lang=en")
    assert search.fill({"query": "black & white #1"}).text == (
        "https://example.com/results?q=black%20%26%20white%20%231&lang=en"
    )
    assert Step("navigate", text="{url}").fill({"url": "https://a.b/c?d=e"}).text == "https://a.b/c?d=e"
