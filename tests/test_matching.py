import random
import time

import pytest

from fastcursor.matching import match
from fastcursor.model import Route, Step


class Stats:
    def __init__(self, **data):
        self.data = data

    def rate(self, name):
        return self.data.get(name, (0.5, 0))[0]

    def runs(self, name):
        return self.data.get(name, (0.5, 0))[1]


def route(template, *aliases, name=""):
    return Route(name or template, template, [Step("key", text="enter")], list(aliases))


YOUTUBE = route("search {query} on youtube", "youtube {query}")
GOOGLE = route("search {query} on google")
PLAY = route("play {song}")
SPOTIFY = route("play {song} on spotify")
SEND = route("send {text} to {person}")
MESSAGE = route("message {person} {text}")
MAIL = route("open work mail")
LIGHTS_ON = route("turn on lights")
LIGHTS_OFF = route("turn off lights")
SUBSCRIBE = route("subscribe to {channel}")
ALL = [YOUTUBE, GOOGLE, PLAY, SPOTIFY, SEND, MESSAGE, MAIL, LIGHTS_ON, LIGHTS_OFF, SUBSCRIBE]


def sure(command, routes=ALL):
    found = match(command, routes, Stats())
    assert found.sure, f"{command!r}: {found.maybe}"
    assert found.maybe == []
    return found.sure


@pytest.mark.parametrize(
    ("command", "expected", "params"),
    [
        ("search cats on youtube", YOUTUBE, {"query": "cats"}),
        ("  SEARCH Cats  &  Dogs! on YouTube ", YOUTUBE, {"query": "Cats  &  Dogs!"}),
        ("youtube ÜBER straße 🎉", YOUTUBE, {"query": "ÜBER straße 🎉"}),
        ("search {query} {x} on google", GOOGLE, {"query": "{query} {x}"}),
        ("search how to search on google on youtube", YOUTUBE, {"query": "how to search on google"}),
        ("search cats on youtube on youtube", YOUTUBE, {"query": "cats on youtube"}),
        ("play thriller", PLAY, {"song": "thriller"}),
        ("play dancing on the ceiling on spotify", SPOTIFY, {"song": "dancing on the ceiling"}),
        ("send go to hell to Bob", SEND, {"text": "go to hell", "person": "Bob"}),
        ("search for Cats on youtube", YOUTUBE, {"query": "Cats"}),
        ("search foreign cats on youtube", YOUTUBE, {"query": "foreign cats"}),
        ("play for you", PLAY, {"song": "for you"}),
        ("message Bob see you\nat 5", MESSAGE, {"person": "Bob", "text": "see you\nat 5"}),
        ("Open Work Mail", MAIL, {}),
    ],
)
def test_exact(command, expected, params):
    found = sure(command)
    assert (found.route, found.params, found.score) == (expected, params, 100)


@pytest.mark.parametrize(
    ("command", "expected", "params"),
    [
        # typos
        ("serch Cats on youtbe", YOUTUBE, {"query": "Cats"}),
        ("serch how to search on youtbe", YOUTUBE, {"query": "how to search"}),
        ("serach thriller on google", GOOGLE, {"query": "thriller"}),
        ("mesage Bob hi there", MESSAGE, {"person": "Bob", "text": "hi there"}),
        ("opne work mail", MAIL, {}),
        # another word order
        ("on youtube search cats", YOUTUBE, {"query": "cats"}),
        ("youtube search for cats", YOUTUBE, {"query": "cats"}),
        ("search youtube for funny cats", YOUTUBE, {"query": "funny cats"}),
        ("on youtube serch how to search", YOUTUBE, {"query": "how to search"}),
        ("to Bob send hello", SEND, {"text": "hello", "person": "Bob"}),
        # small words that are missing, different or too many
        ("search cats youtube", YOUTUBE, {"query": "cats"}),
        ("search cats in youtube", YOUTUBE, {"query": "cats"}),
        ("search how to search youtube", YOUTUBE, {"query": "how to search"}),
        ("can you search cats on youtube please", YOUTUBE, {"query": "cats"}),
        ("open my work mail", MAIL, {}),
    ],
)
def test_sure_fuzzy(command, expected, params):
    found = sure(command)
    assert (found.route, found.params) == (expected, params)
    assert found.score < 100


@pytest.mark.parametrize(
    "command",
    ["", "   ", "search", "search cats on bing", "unsubscribe from cats", "unsubscibe to cats", "cats", "{query}",
     "open work mail and reply to Bob", "send hello Bob", "turn right"],
)  # fmt: skip
def test_nothing_fits(command):
    found = match(command, ALL, Stats())
    assert found.sure is None and found.maybe == []


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("export report", [("export report as pdf", {}), ("export report as csv", {}), ("export report as png", {})]),
        ("the report", [("export report as pdf", {}), ("export report as csv", {}), ("export report as png", {})]),
        ("youtube lofi", [("search {query} on youtube", {"query": "lofi"})]),
        ("play thriller", [("play {song} on spotify", {"song": "thriller"})]),
        ("open youtube", []),
        ("what should I play", []),
        ("don't play thriller", []),
        ("play thriller and then close it", []),
        ("play thriller on radio", []),
        ("export report to Bob", []),
        ("send hello Bob", []),
        ("on the", []),
    ],
)
def test_asks_when_a_part_fits(command, expected):
    templates = [f"export report as {kind}" for kind in ("pdf", "csv", "png", "svg")]
    routes = [route(t) for t in (*templates, "search {query} on youtube", SPOTIFY.template, SEND.template)]
    found = match(command, routes, Stats())
    assert found.sure is None
    assert [(m.route.template, m.params) for m in found.maybe] == expected


def test_parts_are_ranked_by_success():
    routes = [route(f"export report as {i}x", name=str(i)) for i in range(99)]
    found = match("export report", routes, Stats(**{"70": (0.9, 9), "80": (0.8, 9)}))
    assert [m.route.name for m in found.maybe] == ["70", "80", "0"]


def test_no_routes():
    assert match("play cats", [], Stats()).maybe == []


@pytest.mark.parametrize("command", ["turn lights", "open work mail Bob", "opem work mail", "ply thriller on spotify"])
def test_asks_when_a_word_differs(command):
    found = match(command, ALL, Stats())
    assert found.sure is None and found.maybe


@pytest.mark.parametrize(
    ("command", "template"),
    [
        ("move files from documents to downloads", "move files from downloads to documents"),
        ("translate english to polish", "translate polish to english"),
        ("translate english polish", "translate polish english"),
        ("translate hi from polish to english", "translate {text} from english to polish"),
        ("send photos to dad from mom", "send photos to mom from dad"),
        ("copy notes from laptop to phone", "copy {what} from phone to laptop"),
        ("switch from dark to light mode", "switch from light to dark mode"),
        ("message martina", "message martin"),
        ("message martin hello", "message martina {text}"),
        ("message marcin", "message martin"),
        ("turn on lights", "turn on light"),
    ],
)
def test_asks_when_it_could_mean_something_else(command, template):
    found = match(command, [route(template)], Stats())
    assert found.sure is None and found.maybe


@pytest.mark.parametrize(
    ("command", "template"),
    [
        ("delete backup 202512", "delete backup 202511"),
        ("open invoice 20252", "open invoice 20251"),
        ("transfer 10000 to savings", "transfer 1000 to savings"),
        ("reply hello there", "replay {song}"),
        ("replay despacito", "reply {text}"),
        ("contact Bob about lunch", "contract {person} about {topic}"),
        ("clone my repo", "close my repo"),
        ("unmute bob", "mute bob"),
        ("undelete old logs", "delete old logs"),
        ("don't send invoice", "send invoice"),
        ("what is the best youtube search", "search {query} on youtube"),
    ],
)
def test_never_sure_of_another_command(command, template):
    assert match(command, [route(template)], Stats()).sure is None


def test_a_word_of_another_route_is_not_a_typo():
    routes = [route("message marina {text}"), route("call martina")]
    assert match("message martina hi", routes, Stats()).sure is None


def test_another_number_leaves_the_general_route_sure():
    routes = [route("delete backup {n}"), route("delete backup 202511")]
    assert sure("delete backup 202512", routes).params == {"n": "202512"}


def test_two_routes_that_tie_are_never_sure():
    one, two = route("play {song}", name="one"), route("play {song}", name="two")
    found = match("play cats", [one, two], Stats())
    assert found.sure is None
    assert {m.route.name for m in found.maybe} == {"one", "two"}
    found = match("opne mail", [route("open mail", name="one"), route("open mails", name="two")], Stats())
    assert found.sure is None and len(found.maybe) == 2


@pytest.mark.parametrize("command", ["play thriller on spotfy", "play thriller on spotifu"])
def test_asks_when_a_general_route_is_exact_but_a_specific_one_has_a_typo(command):
    found = match(command, ALL, Stats())
    assert found.sure is None
    assert {m.route.name for m in found.maybe} == {PLAY.name, SPOTIFY.name}


def test_missing_value_is_absent():
    found = match("search on youtube", [YOUTUBE], Stats())
    assert found.sure is None
    assert found.maybe[0].params == {} and not found.maybe[0].complete


def test_alias_without_the_parameter_is_not_sure():
    found = match("youtube", [route("search {query} on youtube", "youtube")], Stats())
    assert found.sure is None and not found.maybe[0].complete


def test_maybe_prefers_routes_that_worked():
    routes = [route("open {x}", name=n) for n in ("new", "good", "bad", "often good")]
    stats = Stats(good=(0.75, 2), bad=(0.1, 8), **{"often good": (0.75, 30)})
    assert [m.route.name for m in match("open it", routes, stats).maybe] == ["often good", "good", "new"]


def test_sign_characters_make_another_word():
    found = match("open c# docs", [route("open c++ docs")], Stats())
    assert found.sure is None


@pytest.mark.parametrize("command", ["what should I play", "how does search on youtube work"])
def test_a_sentence_with_the_same_words_is_not_sure(command):
    assert match(command, ALL, Stats()).sure is None


def test_value_next_to_other_characters():
    routes = [route("set size {n}px"), route("note {title}: {text}")]
    assert sure("set size 12px", routes).params == {"n": "12"}
    assert sure("note Shopping list: milk: 2", routes).params == {"title": "Shopping list: milk", "text": "2"}
    assert match("set size 12", routes, Stats()).sure is None


def test_fast_with_500_routes():
    rng = random.Random(1)
    words = ["".join(rng.choices("abcdefghijklmnoprstuvw", k=6)) for _ in range(300)]
    verbs = ["search", "open", "play", "send"]
    routes = ALL + [
        route(f"{rng.choice(verbs)} {{q}} on {rng.choice(words)} {rng.choice(words)}", f"{rng.choice(words)} {{q}}")
        for _ in range(490)
    ]
    match("warm up", routes, Stats())
    commands = ("serch cats on youtbe", "search " + "some long text " * 100 + "on youtube", "search cats on nothing")
    for command in commands:
        start = time.perf_counter()
        found = match(command, routes, Stats()).sure
        assert (found and found.route) is (None if "nothing" in command else YOUTUBE)
        assert time.perf_counter() - start < 0.025
