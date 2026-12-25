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


@pytest.mark.parametrize(
    "saved, now",
    [
        ("Mute @Martin", "Unmute @Martin"),
        ("Mute @Martin", "Mute @Marcin"),
        ("Mute conversation", "Unmute conversation"),
        ("Subscribe", "Unsubscribe"),
        ("Block user", "Unblock user"),
        ("Archive conversation", "Unarchive conversation"),
        ("Select all messages", "Deselect all messages"),
        ("Enable notifications", "Disable notifications"),
        ("Accept all changes in this file", "Except all changes in this file"),
        ("Following", "Follow"),
        ("Import all the bookmarks", "Export all the bookmarks"),
        ("Lock this computer now", "Unlock this computer now"),
        ("Maximize this very long window title", "Minimize this very long window title"),
        ("Turn on two-factor authentication", "Turn off two-factor authentication"),
        ("Invoice 2025-11.pdf", "Invoice 2025-12.pdf"),
        ("Transfer 1000 PLN", "Transfer 10000 PLN"),
        ("Save as draft", "Save a draft"),
        ("Save all as draft", "Save all draft"),
        ("Martin", "Martina"),
        ("Martina", "Marina"),
        ("Marina Kowalska", "Martina Kowalska"),
        ("Close this folder", "Clone this folder"),
    ],
)
def test_another_label_is_not_a_typo(saved, now):
    for wanted, name in ((saved, now), (now, saved)):
        assert locate.best(Target("button", wanted), [element("button", name)]) is None


def test_a_typo_in_a_plain_label_is_found_when_it_is_the_only_one():
    one, two = element("button", "Download all files"), element("button", "Download all filse")
    assert locate.best(Target("button", "Downlod all files"), [one]) is one
    assert locate.best(Target("button", "Downlod all files"), [one, two]) is None


@pytest.mark.parametrize(
    "saved, now",
    [
        ("Mute", "Unmute"),
        ("Connect", "Disconnect"),
        ("Activate", "Deactivate"),
        ("Enable sync", "Disable sync"),
        ("Follow", "Following"),
        ("Subscribe", "Subscribed"),
        ("Play (k)", "Pause (k)"),
        ("Turn on captions", "Turn off captions"),
        ("Share", "Stop sharing"),
        ("Bookmark", "Remove bookmark"),
        ("Add to favorites", "Remove from favorites"),
        ("Repost", "Undo repost"),
        ("Sign in", "Sign out"),
        ("Pokaż hasło", "Ukryj hasło"),
    ],
)
def test_a_toggle_that_changed_is_not_found_by_its_id(saved, now):
    for wanted, name in ((saved, now), (now, saved)):
        assert (
            locate.best(Target("button", wanted, "toggle"), [element("button", name, automation_id="toggle")]) is None
        )


@pytest.mark.parametrize(
    "saved, now",
    [("Save", "Speichern"), ("Cancel", "Abbrechen"), ("Save", "Save changes"), ("Inbox (3)", "Inbox (4)"),
     ("1 comment", "2 comments"), ("Lock", "Lock")],
)  # fmt: skip
def test_a_renamed_button_is_found_by_its_id(saved, now):
    button = element("button", now, automation_id="it")
    assert locate.best(Target("button", saved, "it"), [button]) is button


def test_a_row_that_is_gone_is_not_replaced_by_another_row():
    rows = [element("listitem", n, automation_id="row") for n in ("Alpha", "Beta 2")]
    assert locate.best(Target("listitem", "Beta 1", "row"), rows) is None
