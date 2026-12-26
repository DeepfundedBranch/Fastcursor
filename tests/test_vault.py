import itertools
import os
import random
import shutil
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from fastcursor.errors import RouteError
from fastcursor.model import ACTIONS, CHROME, DIRECTIONS, WINDOWS, Route, Step, Target, stroke
from fastcursor.vault import RouteStore, dump, parse, safe_name

SEARCH = Route(
    "search youtube",
    "search {query} on youtube",
    [
        Step("open_app", text="Notepad"),
        Step("navigate", text="https://www.youtube.com"),
        Step("click", Target("edit", "Search", "search", "YouTube", surface=CHROME)),
        Step("type", Target("edit", "Search"), "{query}", replace=True),
        Step("key", text="enter"),
        Step("scroll", text="down", amount=3),
        Step("wait_for", Target("link", "Home")),
        Step("window", text="close"),
    ],
    ["youtube {query}"],
)
TEXT = """\
---
command: search {query} on youtube
also:
- youtube {query}
tags: [fastcursor]
---

## Steps

```yaml
- open_app: Notepad
- navigate: https://www.youtube.com
- click: {role: edit, name: Search, id: search, window: YouTube, in: chrome}
- type: "{query}"
  into: {role: edit, name: Search}
  replace: true
- key: enter
- scroll: down
  amount: 3
- wait_for: {role: link, name: Home}
- window: close
```
"""
NASTY = [
    "a", "yes", "no", "on", "null", "~", "", " ", "123", "0x1F", "1e3", "007", "1:30", "2024-01-01", "=", "<<",
    "  both sides  ", "tab\there", "two\nlines", "two\r\nlines\r", "\n", "a: b", "a #b", "# title", "- item",
    "---", "```", "```yaml\n- key: a\n```", "## Steps", "{", "}", "{ a: b }", "[1, 2]", "a, b", "it's", '"quoted"',
    "C:\\Users\\me", "50%", "%tag", "&anchor", "*alias", "!tag", "|", ">", "? q", "`x`", "@me", "\\n",
    "Grüße, Zoë", "日本語", "🎵 music", "\u200bzero width", "\ufeffbom", "\u2028", "\x85", "\xa0", "\x00\x1b\x7f",
    "\ud800", "x" * 5000, "word " * 1000,
]  # fmt: skip


def body(steps: str, command: str = "go", extra: str = "") -> str:
    return f"---\ncommand: {command}\n{extra}---\n\n## Steps\n\n```yaml\n{steps}\n```\n"


def round_trip(route: Route) -> Route:
    route.path = f"{route.name}.md"
    again = parse(dump(route), route.path)
    assert again == route
    assert parse(dump(route).replace("\n", "\r\n"), route.path) == route
    return again


# Format


def test_the_file_is_easy_to_read():
    assert dump(SEARCH) == TEXT
    assert parse(TEXT, "x/search youtube.md") == Route(
        SEARCH.name, SEARCH.template, SEARCH.steps, SEARCH.aliases, "x/search youtube.md"
    )


def test_the_example_in_the_guide_works():
    guide = (Path(__file__).parents[1] / "docs" / "ROUTES.md").read_text(encoding="utf-8")
    route = parse(guide.split("````markdown\n")[1].split("````")[0], "search youtube.md")
    assert route.template == SEARCH.template and route.aliases == SEARCH.aliases and len(route.steps) == 5


@pytest.mark.parametrize("text", NASTY)
def test_any_text_survives(text):
    steps = [Step("type", Target("edit", text or "x", text, text, text), text)]
    steps += [Step(a, text=text) for a in ("open_app", "switch_window") if text.strip()]
    steps += [Step("click", Target("button", text)), Step("wait_for", Target("", "x", window=text))]
    round_trip(Route("r", f"go {text.replace('{', '').replace('}', '')}"[:500], steps, ["also"]))


def test_every_field_survives_in_many_combinations():
    rnd = random.Random(7)

    def target() -> Target:
        point = rnd.choice([None, (rnd.random(), rnd.random()), (0.0, 1.0), (1e-7, 0.5)])
        role, name, auto, window, app = (rnd.choice([*NASTY[:-2], "{query}", "x {query} y"]) for _ in range(5))
        return Target(role or "edit", name, auto, window, app, rnd.choice([WINDOWS, CHROME]), point)

    def step(action: str) -> Step:
        surface = rnd.choice(["", WINDOWS, CHROME])
        maybe = rnd.choice([None, target()])
        match action:
            case "click":
                return Step(action, target(), amount=rnd.randint(1, 100), button=rnd.choice(["left", "right"]))
            case "wait_for":
                return Step(action, target())
            case "draw":
                where = Target(window="Paint " + rnd.choice(NASTY), app="mspaint.exe", surface=surface or WINDOWS)
                text = rnd.choice(["line 10 20, 30.5 40", "curve 0 0, 50 50, 100 0"])
                return Step(action, replace(where, point=stroke(text)[0]), text)
            case "drag":
                what, onto = replace(target(), point=None), replace(target(), point=None)
                if rnd.random() < 0.5:
                    return Step(action, what, onto=onto)
                return Step(action, what, rnd.choice(["0%", "70%", "100%", "right 200", "up 1", "{query}"]))
            case "type":
                return Step(action, maybe, rnd.choice(NASTY), replace=rnd.random() < 0.5, surface=surface)
            case "key":
                return Step(action, text=rnd.choice(["enter", "ctrl+shift+t", "+", "ctrl++", "#", "{", "5", "win"]),
                            surface=surface)  # fmt: skip
            case "scroll":
                return Step(action, maybe, rnd.choice(DIRECTIONS), rnd.randint(1, 100), surface=surface)
            case "window":
                return Step(action, text=rnd.choice(["minimize", "maximize", "restore", "close"]))
            case "navigate":
                return Step(action, text="https://example.com/?q=" + rnd.choice(["{query}", "a b", "#x", "'\"", "ü"]))
            case _:
                return Step(action, text="x" + rnd.choice(NASTY))

    also = [[], ["look for {query}"], ["{query}: find", "a {query}"]]
    for _ in range(150):
        steps = [step(a) for a in rnd.choices(ACTIONS, k=rnd.randint(1, 12))]
        round_trip(Route("r", "find {query}", steps, rnd.choice(also)))


def test_handwritten_values_stay_text():
    steps = "- type: yes\n- type: 007\n- type: 2024-01-01\n- key: 5\n- type:"
    route = parse(body(steps, extra="also: run it\n"), "a.md")
    assert [s.text for s in route.steps] == ["yes", "007", "2024-01-01", "5", ""]
    assert route.aliases == ["run it"]


def test_obsidian_layout_is_accepted():
    text = '\ufeff---\ntags:\n  - fastcursor\naliases:\n  - Note\ncommand: "find {q}"\nalso:\n  - look for {q}\n---\n'
    text += 'Words.\n\n# Title\n## steps  \nUse with care.\n\n```yml\n- type: "{q}"  # comment\n```\n'
    text += "## More\n```yaml\n- key: a\n```\n"
    route = parse(text.replace("\n", "\r\n"), "f.md")
    assert (route.template, route.aliases) == ("find {q}", ["look for {q}"])
    assert route.steps == [Step("type", text="{q}")]


# Untrusted input


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("just a note", "command"),
        ("---\ncommand: go\n---\n- key: a\n", "## Steps"),
        ("---\ncommand: go\n---\n## Steps\n```yaml\n- key: a\n", "## Steps"),
        ("---\ncommand: a: b\n---\n", "line 2 is not valid"),
        (body("- key: a\n- type: a: b"), "line 9 is not valid"),
        (body("key: a"), "must be a list"),
        (body(""), "must be a list"),
        (body("- enter"), "step 1: a step must look like"),
        (body("- key: a\n- run: calc.exe"), "step 2: a step needs exactly one action"),
        (body("- key: a\n  type: b"), "exactly one action"),
        (body("- key: a\n  shell: calc"), "unknown key|does not know the key 'shell'"),
        (body("- key: enter\n  into: {role: edit, name: Search}"), 'step 1: key cannot have "into"'),
        (body("- open_app: x\n  amount: 2"), "does not know the key 'amount'"),
        (body("- open_app: ' '"), "needs a name"),
        (body("- key: ctrl+foo"), "unknown key 'foo'"),
        (body("- navigate: javascript:alert(1)"), "https://"),
        (body("- navigate: file:///C:/x"), "https://"),
        (body("- navigate: ' https://a.b'"), "https://"),
        (body("- navigate: '{url}'", "go {url}"), "https://"),
        (body("- navigate: https://"), "https://"),
        (body("- scroll: sideways"), "up, down, left or right"),
        (body("- scroll: down\n  amount: 0"), "from 1 to 100"),
        (body("- scroll: down\n  amount: 101"), "from 1 to 100"),
        (body("- scroll: down\n  amount: [1]"), "from 1 to 100"),
        (body("- window: explode"), "minimize, maximize"),
        (body("- click: Save"), "must look like"),
        (body("- click: {}"), "needs a role"),
        (body("- click: {window: x}"), "needs a role"),
        (body("- wait_for: {point: [0.1, 0.1]}"), "needs a role"),
        (body("- click: {role: [a]}"), "plain text"),
        (body("- click: {name: a, colour: red}"), "unknown key 'colour'"),
        (body("- click: {name: a, in: firefox}"), "windows or chrome"),
        (body("- click: {name: a, point: [0.5]}"), "two numbers"),
        (body("- click: {name: a, point: [0.5, 2]}"), "two numbers"),
        (body("- click: {name: a, point: [0.5, nan]}"), "two numbers"),
        (body("- click: {name: a, point: '01'}"), "two numbers"),
        (body("- drag: {name: a}"), 'drag needs "to"'),
        (body("- drag: {name: a}\n  to: 101%"), "a level such as 70%"),
        (body("- drag: {name: a}\n  to: right 0"), "a way such as right 200"),
        (body("- drag: {name: a}\n  to: [b]"), "plain text"),
        (body("- drag: {name: a}\n  to: {point: [0.5, 0.5]}"), "to needs a role"),
        (body("- drag: {point: [0.5, 0.5]}\n  to: 70%"), "drag needs a role"),
        (body("- drag: {name: a}\n  to: '{far}'"), "the steps use {far}"),
        (body("- click: {name: a}\n  button: any"), "left, right or middle"),
        (body("- type: a\n  replace: maybe"), "true or false"),
        (body("- type: a\n  in: [windows]"), "windows or chrome"),
        (body("- type: {query}", "go {query}"), "needs quotes"),
        (body(f"- type: {'x' * 10_001}"), "longer than 10000"),
        (body("\n".join(["- key: a"] * 201)), "more than 200 steps"),
        (body('- type: "{query}"'), "the steps use {query}"),
        (body("- click: {name: '{query}'}"), "the steps use {query}"),
        (body('- type: "{query}"', "go {query}", 'also: ["go {query}", run]\n'), 'command "run" does not have it'),
        (body("- key: a", "go {Query}"), "small letters"),
        (body("- key: a", "go {q} {q}"), "only once"),
        (body("- key: a", '"{q}"'), "at least one word"),
        (body("- key: a", '""'), "at least one word"),
        (body("- key: a", "[a, b]"), "command must be plain text"),
        (body("- key: a", extra="also: {a: b}\n"), "also must be a list"),
        (body("- !!python/object/apply:os.system [calc]"), "step 1"),
        (body('- type: "\\UFFFFFFFF"'), "not valid"),
        (body("[" * 5000), "not valid"),
        (body("- &a [x, x]\n- [*a, *a]"), "step 1"),
        (body("- key: a") + "x" * 300_000, "too large"),
    ],
)  # fmt: skip
def test_bad_files_are_refused_in_plain_words(text, problem):
    with pytest.raises(RouteError, match=problem) as e:
        parse(text, "folder/my route.md")
    assert str(e.value).startswith("my route.md: ") and len(str(e.value)) < 400


@pytest.mark.timeout(10)
@pytest.mark.parametrize(
    "line", ["## Steps\n", "```yaml\n", "## Steps\n```yaml\n", "## Steps\nx\n", "\n", "- key: a\n"]
)
def test_a_hostile_file_cannot_block_the_app(line):
    text = "---\ncommand: go\n---\n## Steps\n```yaml\n" + line * (290_000 // len(line))
    with pytest.raises(RouteError):
        parse(text, "a.md")


# Store


@pytest.fixture
def store(tmp_path):
    store = RouteStore(tmp_path / "vault" / "routes")
    store.load()
    return store


def names(store):
    return [r.name for r in store.routes]


def test_load_creates_the_folder_and_reads_only_routes(store):
    assert store.folder.is_dir() and store.routes == [] and store.errors == {}
    files = {
        "a.md": TEXT, "sub/b.MD": TEXT, ".obsidian/c.md": TEXT, ".hidden.md": TEXT, "d.txt": TEXT,
        "note.md": "# No properties", "other.md": "---\ntitle: a: b\n---\n", "bad.md": body("- run: x"),
    }  # fmt: skip
    for name, text in files.items():
        (store.folder / name).parent.mkdir(exist_ok=True)
        (store.folder / name).write_text(text)
    (store.folder / "latin.md").write_bytes(b"---\ncommand: caf\xe9\n---\n")
    store.load()
    assert names(store) == ["a", "b"]
    assert store.errors.keys() == {"bad.md", "latin.md"}
    assert "exactly one action" in store.errors["bad.md"]


def test_a_folder_that_cannot_be_made_is_reported(tmp_path):
    (tmp_path / "file").write_text("")
    with pytest.raises(RouteError, match="cannot be opened"):
        RouteStore(tmp_path / "file" / "routes").load()


def test_refresh_sees_edits_and_replaces_the_list(store):
    path = store.save(SEARCH)
    before = store.routes
    assert store.refresh() is False and store.routes is before

    path.write_text(TEXT.replace("Notepad", "Paint"))
    assert store.refresh() is True
    assert store.routes[0].steps[0].text == "Paint" and before[0].steps[0].text == "Notepad"

    path.write_text(TEXT.replace("open_app", "run"))
    assert store.refresh() is True
    assert store.routes == [] and "step 1" in store.errors[path.name]

    path.write_text(TEXT)
    assert store.refresh() is True
    assert names(store) == ["search youtube"] and store.errors == {}

    (store.folder / "note.md").write_text("words")
    assert store.refresh() is False
    path.unlink()
    assert store.refresh() is True and store.routes == []


def test_a_folder_that_disappears_is_an_error(store):
    store.save(SEARCH)
    shutil.rmtree(store.folder)
    assert store.refresh() is True
    assert store.routes == [] and "cannot be read" in store.errors["."]
    store.load()
    assert store.errors == {}


def test_refresh_reads_only_changed_files(store, monkeypatch):
    store.save(SEARCH)
    other = store.save(Route("other", "other", [Step("key", text="a")]))
    read = []
    original = RouteStore._read
    monkeypatch.setattr(RouteStore, "_read", staticmethod(lambda p, s: read.append(p) or original(p, s)))
    os.utime(other, ns=(1, 1))
    store.refresh()
    store.refresh()
    assert read == [str(other)]


def test_save_never_overwrites_another_route(store):
    paths = [store.save(Route("a: b?", f"go {n}", [Step("key", text="a")])) for n in ("one", "two", "three")]
    assert [p.name for p in paths] == ["a b.md", "a b 2.md", "a b 3.md"]
    assert {r.template for r in store.routes} == {"go one", "go two", "go three"}
    assert sorted(p.name for p in store.folder.iterdir()) == sorted(p.name for p in paths)


def test_save_keeps_what_the_user_wrote(store):
    path = store.folder / "mine.md"
    old = (
        "---\ntitle: My route  # comment\ncommand: old\nalso:\n  - older\naliases:\n  - Note\ntags: [fastcursor, me]\n"
        "---\nFree text with `code`.\n\n## Steps\nRead this.\n\n```yaml\n- key: a\n```\n\n"
        "## Links\n[[Other]]\n```yaml\n- x\n```\n"
    )
    path.write_text(old.replace("\n", "\r\n"), newline="")
    store.refresh()
    route = store.routes[0]
    new = Route(route.name, "new {x}", [Step("type", text="{x}")], path=route.path)
    assert store.save(new) == path
    assert path.read_bytes().decode() == (
        old.replace("command: old\nalso:\n  - older\n", "command: new {x}\n").replace("- key: a", '- type: "{x}"')
    ).replace("\n", "\r\n")
    assert store.routes == [new]


def test_save_repairs_a_file_without_our_parts(store):
    path = store.folder / "mine.md"
    path.write_text("Only words.\n")
    assert store.save(Route("mine", "go", [Step("key", text="a")], path=str(path))) == path
    assert path.read_text() == "---\ncommand: go\n---\nOnly words.\n\n## Steps\n\n```yaml\n- key: a\n```\n"


def test_save_refuses_what_it_could_not_read_again(store):
    with pytest.raises(RouteError, match="at least one word"):
        store.save(Route("x", "{all}", [Step("key", text="a")]))
    with pytest.raises(RouteError, match="step 1"):
        store.save(Route("x", "go", [Step("scroll", text="down", amount=0)]))
    path = store.folder / "odd.md"
    path.write_text('---\n"command": go\n---\n' + body("- key: a").split("---\n")[2])
    text = path.read_text()
    with pytest.raises(RouteError, match="unusual layout"):
        store.save(Route("odd", "run", [Step("key", text="a")], path=str(path)))
    assert path.read_text() == text
    assert [p.name for p in store.folder.iterdir()] == ["odd.md"]


def test_a_failed_write_leaves_the_old_file(store, monkeypatch):
    path = store.save(SEARCH)
    before = path.read_text()

    def fail(*args):
        raise PermissionError("in use")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(RouteError, match="could not be saved"):
        store.save(Route("x", "go", [Step("key", text="a")], path=str(path)))
    assert path.read_text() == before and len(list(store.folder.iterdir())) == 1


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("search youtube", "search youtube"), ('a<b>c:"d"/e\\f|g?h*', "a b c d e f g h"), ("dots... ", "dots"),
        ("..", "route"), ("", "route"), ("CON", "_CON"), ("con.txt", "_con.txt"), ("lpt1", "_lpt1"), ("COM¹", "_COM¹"),
        ("console", "console"), ("a\x00\nb", "a b"), ("../../x", "x"), ("x" * 300, "x" * 100),
        ("Grüße 日本", "Grüße 日本"),
    ],
)  # fmt: skip
def test_safe_name(name, expected):
    assert safe_name(name) == expected


def test_readers_always_see_a_whole_list(store):
    store.save(SEARCH)
    seen, stop = set(), threading.Event()

    def read():
        while not stop.is_set():
            seen.update((len(store.routes), r.name) for r in store.routes)

    reader = threading.Thread(target=read)
    reader.start()
    for n in itertools.islice(itertools.count(), 20):
        store.save(Route(f"r{n}", f"go {n}", [Step("key", text="a")]))
    stop.set()
    reader.join()
    assert len(store.routes) == 21 and seen


def test_a_drawing():
    step = Step("draw", Target(window="Paint", app="mspaint.exe", point=(0.1, 0.2)), "curve 10 20, 30 40")
    text = dump(Route("r", "draw it", [step]))
    assert "- draw: curve 10 20, 30 40\n  into: {window: Paint, app: mspaint.exe}\n" in text
    assert parse(text, "r.md").steps == [step]


@pytest.mark.parametrize(
    "step, problem",
    [
        ("- draw: line 10 20", "2 to 60 points"),
        ("- draw: line 10 20, 300 20\n  into: {window: Paint}", "2 to 60 points"),
        ("- draw: line 10 20, 30 20", 'needs "into"'),
        ("- draw: line 10 20, 30 20\n  into: {}", 'needs "into"'),
        ("- draw: line 10 20, 30 20\n  into: {role: button}", 'needs "into"'),
        ("- draw: line 10 20, 30 20\n  into: {window: P}\n  amount: 2", "amount"),
    ],
)
def test_bad_drawings(step, problem):
    with pytest.raises(RouteError, match=problem):
        parse(f"---\ncommand: draw it\n---\n\n## Steps\n\n```yaml\n{step}\n```\n", "r.md")
