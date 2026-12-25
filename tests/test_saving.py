import pytest
from fakes import FakeDesktop, FakeUI, element

from fastcursor.interfaces import RouteForm
from fastcursor.model import AppEntry, Route, Step
from fastcursor.saving import RouteSaver
from fastcursor.vault import RouteStore

STEPS = [Step("navigate", text="https://youtube.com/results?q=cats"), Step("type", text="note")]
TYPED = [("query", "cats"), ("value1", "note")]


@pytest.fixture
def save(tmp_path):
    """Runs RouteSaver.save() with one scripted form after the other. Returns the UI and the store."""
    store = RouteStore(tmp_path)
    store.load()

    def _save(*forms, confirm=True, steps=STEPS, old=None):
        ui = FakeUI(confirm=confirm)
        left = iter(forms)
        ui.edit_route = lambda *args: ui.asked.append(("edit_route", *args)) or next(left)
        desktop = FakeDesktop([element("button", "Save")], apps=[AppEntry("Spotify", "s")])
        desktop.elements = desktop.windows = None  # must not be called
        RouteSaver(ui, store, desktop).save(steps, "first", "search {query}", TYPED, old)
        assert next(left, None) is None, "a form was not shown"
        return ui

    _save.store = store
    return _save


def forms(ui):
    return [a[1:] for a in ui.asked if a[0] == "edit_route"]


def add(store, template, *aliases, name=""):
    store.save(Route(name or template, template, [Step("key", text="a")], list(aliases)))


def test_save_and_cancel(save):
    ui = save(RouteForm("Mine", "search {query}", {"query": "cats"}))
    assert ui.notes == ["Saved Mine.md."]
    assert forms(ui) == [("first", "search {query}", [s.describe() for s in STEPS], TYPED)]
    assert [s.text for s in save.store.routes[0].steps] == ["https://youtube.com/results?q={query}", "note"]
    assert save(None).notes == [] and len(save.store.routes) == 1


def test_the_form_comes_back_with_its_values_after_a_problem(save):
    ui = save(
        RouteForm("Bad", "find {what} {memo}", {"what": "dogs", "memo": "note"}),  # no step uses "dogs"
        RouteForm("Good", "find {memo}", {"memo": "note"}),
    )
    assert "what" in ui.notes[0] and ui.notes[1] == "Saved Good.md."
    assert forms(ui)[1][:2] == ("Bad", "find {what} {memo}")
    assert forms(ui)[1][3] == [("query", "cats"), ("memo", "note")]


def test_the_form_comes_back_when_the_file_cannot_be_written(save, monkeypatch):
    write = save.store.save
    results = iter([OSError("The disk is full."), None])

    def failing(route):
        if error := next(results):
            raise error
        return write(route)

    monkeypatch.setattr(save.store, "save", failing)
    form = RouteForm("Mine", "do it", {})
    ui = save(form, form)
    assert ui.notes == ["The disk is full.", "Saved Mine.md."]


def test_replaces_a_route_with_the_same_command(save):
    add(save.store, "search {text}  on YouTube", "youtube {text}", name="Old")
    form = RouteForm("New", "Search {query} on youtube", {"query": "cats"})
    ui = save(form)
    kind, question, detail = ui.asked[1]
    assert kind == "confirm" and question == 'Replace the route "Old"?' and "search {text}  on YouTube" in detail
    route = save.store.routes[0]
    assert len(save.store.routes) == 1 and route.path.endswith("Old.md")
    assert (route.template, route.aliases) == ("Search {query} on youtube", ["youtube {query}"])
    assert route.steps[0].action == "navigate"


def test_the_command_can_be_another_name_of_a_route(save):
    add(save.store, "open my mail", "show mail", name="Mail")
    save(RouteForm("New", "show mail", {}))
    route = save.store.routes[0]
    assert (route.template, route.aliases) == ("show mail", ["open my mail"])


def test_no_to_replacing_shows_the_form_again(save):
    add(save.store, "do it", name="Old")
    ui = save(RouteForm("New", "do it", {}), RouteForm("New", "do that", {}), confirm=False)
    assert forms(ui)[1][:2] == ("New", "do it")
    assert {r.template for r in save.store.routes} == {"do it", "do that"}
    assert save(RouteForm("New", "do it", {}), None, confirm=False).notes == []
    assert len(save.store.routes) == 2


def test_a_repaired_route_keeps_its_file_and_needs_no_question(save):
    add(save.store, "search {text}", "find {text}", name="Old")
    old = save.store.routes[0]
    ui = save(RouteForm("Old", "search {q}", {"q": "cats"}), old=old)
    assert [a[0] for a in ui.asked] == ["edit_route"]
    route = save.store.routes[0]
    assert (route.path, route.template, route.aliases) == (old.path, "search {q}", ["find {q}"])


@pytest.mark.parametrize(
    ("template", "params"),
    [("open spotify", {}), ("Copy", {}), ("type {text}", {"text": "note"}), ("open {app}", {"app": "spotify"}),
     ("scroll down {n}", {"n": "5"}), ("opne spotify", {})],
)  # fmt: skip
def test_a_command_that_is_built_in_cannot_be_saved(save, template, params):
    steps = [Step("type", text=text) for text in params.values()] or [Step("key", text="a")]
    ui = save(RouteForm("Mine", template, params), RouteForm("Mine", "my way", {}), steps=steps)
    assert "built-in command" in ui.notes[0] and "Change the command" in ui.notes[0]
    assert forms(ui)[1][:2] == ("Mine", template)
    assert [r.template for r in save.store.routes] == ["my way"]


def test_a_command_that_only_looks_built_in_can_be_saved(save):
    save(RouteForm("Mine", "open {place} in explorer", {"place": "note"}))
    save(RouteForm("Click", "click save", {}))  # built in only while such a button is on the screen
    assert len(save.store.routes) == 2
