import pytest

from fastcursor.model import Step, Target, drag_level, drag_way, fill, params_in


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


def test_the_end_of_a_drag():
    assert [drag_level(t) for t in ("0%", "70%", "100%", "101%", "70", "right 200")] == [0, 0.7, 1, None, None, None]
    assert drag_way("right 200") == (200, 0) and drag_way("up 5") == (0, -5)
    assert not any(map(drag_way, ("right 0", "right", "200", "70%", "right 10000", "Right 5")))


def test_a_drag_with_parameters():
    file, folder = Target("listitem", "{file}"), Target("listitem", "Box", window="{place}")
    step = Step("drag", file, onto=folder)
    assert step.params() == ["file", "place"]
    done = step.fill({"file": "a.txt", "place": "Home"})
    assert (done.target.name, done.onto.window) == ("a.txt", "Home")
    assert done.describe() == 'Drag listitem "a.txt" onto listitem "Box"'
    assert Step("drag", Target("slider", "Volume"), "{level}%").fill({"level": "70"}).text == "70%"
    assert Step("drag", Target("slider", "Volume"), "70%").describe() == 'Drag slider "Volume" to 70%'
    assert Step("drag", Target("image", "Map"), "left 90").describe() == 'Drag image "Map" left 90 pixels'
