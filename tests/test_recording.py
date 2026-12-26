import pytest
from fakes import element

from fastcursor.errors import RouteError
from fastcursor.interfaces import RouteForm
from fastcursor.model import CHROME, RecordedEvent, Step, Target, WindowInfo, params_in
from fastcursor.recording import build_route, draft, suggest_params
from fastcursor.vault import dump, parse

NOTEPAD = WindowInfo(1, "a.txt - Notepad", "notepad.exe")
CHROME_WINDOW = WindowInfo(2, "cats - YouTube - Google Chrome", "chrome.exe")
PAINT = WindowInfo(3, "", "mspaint.exe")
SEARCH = element("edit", "Search", automation_id="search", window="YouTube", app="chrome.exe", surface=CHROME)
SAVE = element("button", "Save")
SECRET = element("edit", "Password", password=True)


def click(e=SAVE, **kw):
    return RecordedEvent("click", e, **kw)


def text(before, after, e=SEARCH):
    return RecordedEvent("text", e, before=before, after=after)


def key(keys, w=None):
    return RecordedEvent("key", window=w, keys=keys)


def scroll(direction, amount, e=None, w=None):
    return RecordedEvent("scroll", e, w, direction=direction, amount=amount)


def window(w):
    return RecordedEvent("window", window=w)


def steps(*events):
    return draft(list(events)).steps


# draft


def test_a_search_becomes_a_short_route():
    result = draft([click(SEARCH), text("", "cats"), key("Enter")])
    target = Target("edit", "Search", "search", "YouTube", "chrome.exe", CHROME)
    assert result.steps == [Step("type", target, "cats"), Step("key", text="enter")]
    assert result.typed == ["cats"]


def test_clicks():
    unnamed = element("pane", "")
    assert steps(click(button="right", point=(0.5, 0.5))) == [
        Step("click", Target("button", "Save", window=SAVE.window, app=SAVE.app), button="right")
    ]
    assert steps(click(unnamed, point=(1 / 3, 0.5)))[0].target.point == (0.3333, 0.5)
    assert steps(click(None, point=(0.1, 0.2), window=NOTEPAD)) == [
        Step("click", Target(window="a.txt - Notepad", app="notepad.exe", point=(0.1, 0.2)))
    ]
    assert steps(click(None)) == []


def test_a_double_click_replaces_the_first_click():
    assert [(s.action, s.amount) for s in steps(click(), click(amount=2))] == [("click", 2)]
    assert [(s.action, s.amount) for s in steps(click(amount=2))] == [("click", 2)]
    assert [s.amount for s in steps(click(), click(), click(amount=2))] == [1, 2]
    assert [s.amount for s in steps(click(SEARCH), click(amount=2))] == [1, 2]


@pytest.mark.parametrize(
    ("before", "after", "typed", "replace"),
    [("", "a", "a", False), ("a ", "a b", "b", False), ("old", "new", "new", True), ("abc", "ab", "ab", True),
     ("a", "", "", True)],
)  # fmt: skip
def test_typed_text_comes_from_the_field(before, after, typed, replace):
    (step,) = steps(text(before, after))
    assert (step.text, step.replace) == (typed, replace)


def test_edits_that_change_nothing_are_dropped():
    assert draft([text("a", "a")]) == draft([])


def test_password_fields_leave_no_trace():
    secret = RecordedEvent("key", SECRET, keys="x")
    result = draft([click(SECRET), text("", "hunter2", SECRET), secret, key("enter")])
    assert result.steps == [Step("key", text="enter")] and result.typed == []


def test_typing_keeps_a_click_that_goes_elsewhere():
    assert [s.action for s in steps(click(), text("", "a"))] == ["click", "type"]
    assert [s.action for s in steps(click(SEARCH, button="right"), text("", "a"))] == ["click", "type"]


def test_a_field_without_a_name_is_found_by_its_point():
    field = element("edit", "")
    result = steps(click(field, point=(0.5, 0.5)), text("", "a", field))
    assert [s.action for s in result] == ["click", "type"]
    assert result[0].target.point == (0.5, 0.5) and result[1].target is None


def test_scrolling_is_merged():
    result = steps(scroll("down", 2), scroll("down", 3), scroll("up", 1), key("a"), scroll("up", 90), scroll("up", 30))
    assert [(s.text, s.amount) for s in result] == [("down", 5), ("up", 1), ("a", 1), ("up", 100), ("up", 20)]


def test_windows():
    switch = Step("switch_window", text="Google Chrome")
    assert steps(window(NOTEPAD)) == [Step("switch_window", text="Notepad")]
    assert steps(window(PAINT)) == [Step("switch_window", text="mspaint")]
    assert steps(click(), window(CHROME_WINDOW))[1:] == []
    assert steps(key("enter"), window(CHROME_WINDOW))[1:] == []
    assert steps(text("", "a"), window(CHROME_WINDOW))[1:] == [switch]
    assert steps(RecordedEvent("text", SEARCH, CHROME_WINDOW, "", "a"), window(CHROME_WINDOW))[1:] == []
    assert steps(key("alt+tab"), window(PAINT), window(CHROME_WINDOW)) == [switch]
    assert steps(text("", "alt+tab"), window(CHROME_WINDOW))[1:] == [switch]


def short(*events):
    return [(s.action, s.text) for s in steps(*events)]


def test_keys_and_scrolls_name_their_window():
    new, down = ("key", "ctrl+n"), ("scroll", "down")
    to_notepad, to_chrome = ("switch_window", "Notepad"), ("switch_window", "Google Chrome")
    assert short(key("ctrl+n", NOTEPAD), scroll("down", 3, w=NOTEPAD)) == [to_notepad, new, down]
    assert short(scroll("down", 3, w=NOTEPAD), key("ctrl+n", NOTEPAD)) == [to_notepad, down, new]
    assert short(scroll("down", 1, w=NOTEPAD), scroll("down", 1, w=CHROME_WINDOW), key("ctrl+n", NOTEPAD)) == [
        to_notepad, down, to_chrome, down, to_notepad, new,
    ]  # fmt: skip
    assert short(window(NOTEPAD), key("ctrl+n", NOTEPAD)) == [to_notepad, new]
    assert short(click(window=NOTEPAD), key("ctrl+n", NOTEPAD)) == [("click", ""), new]
    assert short(click(window=NOTEPAD), key("ctrl+n", CHROME_WINDOW)) == [("click", ""), to_chrome, new]
    # The dialog that a click or key opened is in front already, and Alt+Tab would not show it.
    dialog = WindowInfo(9, "Save As", "notepad.exe")
    assert short(key("ctrl+s", NOTEPAD), window(dialog), key("enter", dialog)) == [
        to_notepad, ("key", "ctrl+s"), ("key", "enter"),
    ]  # fmt: skip


def test_steps_that_were_dropped_bring_no_window_to_the_front():
    secret = click(SECRET, window=NOTEPAD)
    assert short(secret, key("enter", NOTEPAD)) == [("switch_window", "Notepad"), ("key", "enter")]
    assert short(secret, window(CHROME_WINDOW)) == [("switch_window", "Google Chrome")]
    unread = RecordedEvent("text", SEARCH, NOTEPAD)
    assert short(unread, key("enter", NOTEPAD)) == [("switch_window", "Notepad"), ("key", "enter")]


def test_keys_for_windows_itself_need_no_window():
    start = WindowInfo(8, "Search", "searchhost.exe")
    assert short(key("win", NOTEPAD), window(start), key("enter", start)) == [("key", "win"), ("key", "enter")]
    assert short(key("volumeup", NOTEPAD), key("ctrl+n", NOTEPAD)) == [
        ("key", "volumeup"), ("switch_window", "Notepad"), ("key", "ctrl+n"),
    ]  # fmt: skip
    for own in ("win+left", "alt+f4", "esc"):
        assert short(key(own, NOTEPAD)) == [("switch_window", "Notepad"), ("key", own)]


def test_the_window_after_a_closed_one_or_alt_tab_is_not_taken_for_granted():
    switch = ("switch_window", "Google Chrome")
    closed = short(key("alt+f4", NOTEPAD), window(CHROME_WINDOW), key("ctrl+n", CHROME_WINDOW))
    assert closed[2:] == [switch, ("key", "ctrl+n")]
    back = short(click(window=NOTEPAD), key("alt+tab", NOTEPAD), key("ctrl+n", NOTEPAD))
    assert back[2:] == [("switch_window", "Notepad"), ("key", "ctrl+n")]
    assert short(click(window=NOTEPAD), key("alt+tab", NOTEPAD), window(CHROME_WINDOW), key("a", CHROME_WINDOW)) == [
        ("click", ""), switch, ("key", "a"),
    ]  # fmt: skip


def test_a_scroll_keeps_its_target():
    channels = element("list", "Channels", automation_id="chan", window="Discord", app="discord.exe")
    discord = WindowInfo(4, "Discord", "discord.exe")
    target = Target("list", "Channels", "chan", "Discord", "discord.exe")
    assert steps(scroll("down", 2, channels, discord), scroll("down", 1, channels, discord)) == [
        Step("scroll", target, "down", 3)
    ]
    assert short(scroll("down", 2, channels, discord), scroll("down", 1, SAVE, NOTEPAD)) == [("scroll", "down")] * 2
    unnamed = element("pane", "")
    assert steps(scroll("down", 2, unnamed, NOTEPAD)) == [
        Step("switch_window", text="Notepad"), Step("scroll", text="down", amount=2),
    ]  # fmt: skip


def test_a_page_of_our_chrome_is_named_by_its_surface():
    page = element("generic", "", surface=CHROME)
    assert steps(scroll("down", 2, page, CHROME_WINDOW), scroll("down", 1, page, CHROME_WINDOW)) == [
        Step("scroll", text="down", amount=3, surface=CHROME)
    ]
    assert steps(RecordedEvent("key", page, CHROME_WINDOW, keys="space")) == [Step("key", text="space", surface=CHROME)]


def test_navigation():
    events = [RecordedEvent("navigate", url=u) for u in ("https://a.b/c", "chrome://newtab/", "about:blank")]
    assert steps(*events) == [Step("navigate", text="https://a.b/c")]
    typed = RecordedEvent("navigate", window=CHROME_WINDOW, url="https://a.b/c")
    assert steps(key("ctrl+l", CHROME_WINDOW), typed) == [Step("navigate", text="https://a.b/c")]


@pytest.mark.parametrize("opened", [key("ctrl+l"), click(element("edit", "Address and search bar", app="chrome.exe"))])
def test_a_search_in_the_address_bar_is_one_step(opened):
    url = "https://www.google.com/search?q=lofi+beats"
    result = draft([click(), opened, RecordedEvent("navigate", url=url)])
    assert [s.action for s in result.steps] == ["click", "navigate"] and result.typed == ["lofi beats"]
    route = build_route(RouteForm("g", "google {query}", {"query": "lofi beats"}), result.steps)
    assert route.steps[1].text == "https://www.google.com/search?q={query}"


# suggest_params


@pytest.mark.parametrize(
    ("command", "typed", "template", "params"),
    [
        ("search lofi beats on youtube", ["lofi beats"], "search {query} on youtube", {"query": "lofi beats"}),
        ("Find Cats", ["cats"], "Find {query}", {"query": "cats"}),
        ("write hello in notepad", ["hello"], "write {text} in notepad", {"text": "hello"}),
        ("mail bob saying hi", ["hi", "Bob"], "mail {text} saying {text2}", {"text": "Bob", "text2": "hi"}),
        ("search lofi and lofi beats", ["lofi", "lofi beats"], "search {text} and {text2}",
         {"text": "lofi", "text2": "lofi beats"}),
        ("write a  b now", [" a b "], "write {text} now", {"text": "a b"}),
        ("save the file", ["a", "", "  ", "av"], "save the file", {}),
        ("say hi hi", ["hi"], "say {text} hi", {"text": "hi"}),
        ("write {x} now", ["cats"], "write x now", {}),
        ("write {x} now", ["{x}"], "write {text} now", {"text": "{x}"}),
        ("write text2 text", ["text", "text2"], "write {text} {text2}", {"text": "text2", "text2": "text"}),
        ("add c++ (now)", ["c++", "(now)"], "add {text} {text2}", {"text": "c++", "text2": "(now)"}),
        ("hello", ["hello"], "hello", {}),
    ],
)  # fmt: skip
def test_suggest_params(command, typed, template, params):
    assert suggest_params(command, typed) == (template, params)
    assert params_in(template) == list(params)


# build_route


def form(template="search {query} on youtube", **params):
    return RouteForm("My route", template, params or {"query": "lofi beats"})


def test_values_become_parameters():
    route = build_route(
        form(),
        [
            Step("navigate", text="https://www.youtube.com/results?search_query=lofi+beats&x=1"),
            Step("navigate", text="https://a.b/lofi%20beats#lofi beats"),
            Step("type", Target("edit", "Search"), "lofi beats"),
            Step("type", Target("edit", "Note"), "the lofi beats, Lofi beats, lofi beatsy\n"),
            Step("click", Target("link", "lofi beats live", window="lofi beats - YouTube")),
            Step("open_app", text="lofi beats"),
        ],
    )
    assert (route.name, route.template, route.path) == ("My route", "search {query} on youtube", "")
    assert [s.text for s in route.steps] == [
        "https://www.youtube.com/results?search_query={query}&x=1",
        "https://a.b/{query}#{query}",
        "{query}",
        "the {query}, Lofi beats, lofi beatsy\n",
        "",
        "lofi beats",
    ]
    assert route.steps[4].target == Target("link", "{query} live", window="{query} - YouTube")
    assert parse(dump(route), "My route.md").steps == route.steps


def test_the_longest_value_wins_and_values_are_not_replaced_twice():
    route = build_route(
        form("mail {text} and {query}", text="query", query="query two"), [Step("type", text="query two, query")]
    )
    assert route.steps[0].text == "{query}, {text}"


def test_the_site_never_becomes_a_parameter():
    steps = [Step("navigate", text="https://youtube.com/"), Step("type", text="youtube")]
    route = build_route(form("search {query}", query="youtube"), steps)
    assert [s.text for s in route.steps] == ["https://youtube.com/", "{query}"]


@pytest.mark.parametrize("value", ["it's (ok)!", "ü & ö", "50% off", "a/b?c=d", "c++", "日本 語"])
def test_encoded_values_in_an_address(value):
    from urllib.parse import quote, quote_plus

    steps = [
        Step("navigate", text=f"https://a.b/?q={encoded}&z=1")
        for encoded in (quote(value, safe=""), quote_plus(value), quote(value, safe="!'()*"))
    ]
    route = build_route(form("search {query}", query=value), steps)
    assert {s.text for s in route.steps} == {"https://a.b/?q={query}&z=1"}


def test_a_value_that_is_not_in_the_command_stays_text():
    route = build_route(form("write hello", text="hello"), [Step("type", text="hello")])
    assert route.steps[0].text == "hello" and route.params == []


def test_braces_in_recorded_text():
    route = build_route(form("write {text}", text="{name}"), [Step("type", text="{name} { x } {A}")])
    assert route.steps[0].text == "{text} { x } {A}"
    assert route.steps[0].fill({"text": "{name}"}).text == "{name} { x } {A}"

    for step in (
        Step("type", text="dear {name}, lofi beats"),
        Step("type", text="lofi beats {query}"),
        Step("switch_window", text="{x}"),
        Step("click", Target("button", "{x}")),
        Step("navigate", text="https://{x}.com/lofi beats"),
    ):
        with pytest.raises(RouteError, match="read that as a parameter"):
            build_route(form(), [Step("type", text="lofi beats"), step])


@pytest.mark.parametrize(
    ("template", "steps", "problem"),
    [
        ("search {query}", [Step("type", text="other")], "no step uses"),
        ("search {other}", [Step("type", text="lofi beats")], "no step uses"),
        ("{query}", [Step("type", text="lofi beats")], "at least one word"),
        ("search {Query}", [Step("type", text="lofi beats")], "small letters"),
        ("go", [], "must be a list"),
        ("go", [Step("click")], "click needs"),
    ],
)
def test_a_route_that_cannot_work_is_refused(template, steps, problem):
    with pytest.raises(RouteError, match=problem):
        build_route(form(template), steps)


def test_an_empty_name_uses_the_command():
    assert build_route(RouteForm(" ", "go now", {}), [Step("key", text="a")]).name == "go now"
