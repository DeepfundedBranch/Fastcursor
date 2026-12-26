import math

import pytest

from fastcursor.model import Step, Target, drag_level, drag_way, fill, params_in, stroke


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


def test_the_way_of_a_stroke():
    assert stroke("line 10 20, 30.5 40") == [(0.1, 0.2), (0.305, 0.4)]
    assert stroke("line 0 0, 100 100") == [(0, 0), (0.999, 0.999)]
    assert stroke("curve 0 0, 50 50") == [(0, 0), (0.5, 0.5)]
    for wrong in (
        "",
        "10 20, 30 40",
        "line 10 20",
        "line 10 20 30 40",
        "line 1 1, 101 1",
        "curve 1 1, -2 2",
        "line {a}",
    ):
        assert stroke(wrong) == []
    assert Step("draw", Target(point=(0, 0)), "curve 0 0, 50 50").describe() == "Draw a curve"


def test_a_curve_goes_smoothly_through_its_points():
    circle = [(50, 20), (80, 50), (50, 80), (20, 50), (50, 20)]
    way = stroke("curve " + ", ".join(f"{x} {y}" for x, y in circle))
    assert len(way) == 33 and math.dist(way[0], way[-1]) < 1e-9
    for x, y in circle:
        assert (x / 100, y / 100) in [(round(a, 9), round(b, 9)) for a, b in way]
    assert all(0.26 < math.dist(p, (0.5, 0.5)) < 0.31 for p in way)  # nearly round, also where it closes
    assert all(0 <= n < 1 for p in stroke("curve 0 0, 100 0, 0 50, 100 100, 0 100") for n in p)
