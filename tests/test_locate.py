import pytest
from fakes import element

from fastcursor import locate
from fastcursor.model import Target


@pytest.mark.parametrize(
    "auto, kept",
    [
        ("saveButton", True),
        ("search-input", True),
        ("num7Button", True),
        ("", False),
        ("1", False),
        ("132456", False),
        ("radix-:r1a:", False),
        ("item_98231", False),
        ("a3f9c2d1e0", False),
    ],
)
def test_generated_ids_are_not_saved(auto, kept):
    assert locate.stable_id(auto) == (auto if kept else "")


def test_point_is_saved_only_as_a_last_resort():
    assert locate.target_for(element("button", "Save"), (0.5, 0.5)).point is None
    assert locate.target_for(element("pane", " ", automation_id="123456"), (0.5, 0.5)).point == (0.5, 0.5)


def test_exact_name_beats_similar_name():
    save, save_as = element("button", "Save"), element("button", "Save as")
    assert locate.best(Target("button", "Save"), [save_as, save]) is save


def test_automation_id_survives_a_new_name():
    ok, other = element("button", "Speichern", automation_id="save"), element("button", "Save")
    assert locate.best(Target("button", "Save", "save"), [other, ok]) is ok


def test_same_id_on_every_row_uses_the_name():
    rows = [element("listitem", n, automation_id="row") for n in ("Alpha", "Beta", "Gamma")]
    assert locate.best(Target("listitem", "Beta", "row"), rows) is rows[1]


def test_unrelated_elements_do_not_match():
    screen = [element("button", "Delete"), element("edit", "Save")]
    assert locate.best(Target("button", "Save"), screen) is None


def test_ampersand_shortcut_and_dots_do_not_matter():
    item = element("menuitem", "&Save As...\tCtrl+Shift+S")
    assert locate.best(Target("menuitem", "Save as"), [item]) is item


def test_role_alone_must_be_unique():
    one, two = element("document", ""), element("document", "")
    assert locate.best(Target("document"), [one]) is one
    assert locate.best(Target("document"), [one, two]) is None


def test_link_can_become_a_button():
    button = element("button", "Sign in")
    assert locate.best(Target("link", "Sign in"), [button]) is button
