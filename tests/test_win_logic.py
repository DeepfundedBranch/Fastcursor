"""The parts of fastcursor.win that need no Windows. The rest is tested in tests/windows on a real desktop.

UI Automation is replaced here by a small tree of `Node`s with the same methods as the COM objects.
"""

from __future__ import annotations

import ctypes
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest

from fastcursor import locate
from fastcursor.errors import ActionFailed, Blocked, NotAnswering, TargetNotFound
from fastcursor.model import Element, Rect, Target, WindowInfo
from fastcursor.win import apps, desktop, screen, uia, windows

FRAME = Rect(0, 0, 800, 600)
WINDOW = WindowInfo(1, "Test", "test.exe", 10, FRAME)
MENU, MULTILINE, OURS = 2, 88, 77  # window handles of an open menu, a classic editor and our own window


# A fake of UI Automation


def com_error(code: int) -> uia.COMError:
    error = uia.COMError(code - (1 << 32), "", (None,) * 5)
    error.hresult = code - (1 << 32)
    return error


class Node:
    """An element, a pointer to it and its cached copy at the same time."""

    def __init__(self, role, name="", id="", at=(10, 10, 90, 30), children=(), patterns=None):
        self.role, self.patterns, self.children, self.parent = role, patterns or {}, list(children), None
        for child in self.children:
            child.parent = self
        self.props = {
            uia._TYPE: uia.CONTROL_TYPES[role], uia._NAME: name, uia._ID: id, uia._ENABLED: True,
            uia._CONTROL: True, uia._OFFSCREEN: False, uia._PASSWORD: False, uia._FOCUSED: False, uia._VALUE: "",
            uia._CAN_INVOKE: "Invoke" in self.patterns, uia._FOCUSABLE: False, uia._HWND: None, uia._PID: 10,
            uia._IS_DIALOG: False, uia._STATE: 0, uia._FRAMEWORK: "Win32",
        }  # fmt: skip
        self.at, self.log, self.error, self.app = at, [], None, None

    CachedName = property(lambda s: s.props[uia._NAME] or None)  # COM gives None for an empty string
    CachedAutomationId = property(lambda s: s.props[uia._ID] or None)
    CachedControlType = property(lambda s: s.props[uia._TYPE])
    CachedIsEnabled = property(lambda s: int(s.props[uia._ENABLED]))
    CachedIsOffscreen = property(lambda s: int(s.props[uia._OFFSCREEN]))
    CachedIsPassword = property(lambda s: int(s.props[uia._PASSWORD]))
    CachedHasKeyboardFocus = property(lambda s: int(s.props[uia._FOCUSED]))
    CachedProcessId = property(lambda s: s.props[uia._PID])
    CachedNativeWindowHandle = property(lambda s: s.props[uia._HWND])
    CachedBoundingRectangle = property(
        lambda s: SimpleNamespace(left=s.at[0], top=s.at[1], right=s.at[2], bottom=s.at[3])
    )

    def GetCachedPropertyValue(self, number):
        assert not (number == uia._VALUE and self.props[uia._PASSWORD]), "read the value of a password field"
        return self.props.get(number)

    GetCurrentPropertyValue = GetCachedPropertyValue

    def BuildUpdatedCache(self, request):
        if self.error:
            raise self.error
        return self

    def GetCachedPattern(self, number):
        name = next(n for n, i in uia.PATTERNS.items() if i == number)
        methods = self.patterns.get(name)
        return methods and SimpleNamespace(QueryInterface=lambda _: SimpleNamespace(**methods))

    GetCurrentPattern = GetCachedPattern

    def GetClickablePoint(self):
        return SimpleNamespace(x=self.at[0] + 1, y=self.at[1] + 1), 1

    def SetFocus(self):
        self.app.focus = self

    def FindAllBuildCache(self, scope, condition, request):
        assert scope == uia._DESCENDANTS
        found = [n for n in self.walk() if n is not self and condition(n)]
        return SimpleNamespace(Length=len(found), GetElement=found.__getitem__) if found else None

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


class Program:
    """Stands for IUIAutomation. `trees` maps a window handle to its root node."""

    def __init__(self, trees: dict[int, Node]):
        self.trees, self.focus, self.reads = trees, None, 0
        for root in trees.values():
            for node in root.walk():
                node.app = self
        self.ControlViewWalker = SimpleNamespace(GetParentElement=lambda n: n.parent)

    def CreateCacheRequest(self):
        return SimpleNamespace(AddProperty=lambda n: None, AddPattern=lambda n: None)

    def CreateTreeWalker(self, condition):
        def parent(node, request):
            node = node.parent
            while node and not condition(node):
                node = node.parent
            return node

        return SimpleNamespace(GetParentElementBuildCache=parent)

    def CreatePropertyCondition(self, prop, value):
        return lambda node: node.props.get(prop) == value

    def CreatePropertyConditionEx(self, prop, value, flags):
        assert flags == 1
        return lambda node: node.props[prop].casefold() == value.casefold()

    def CreateAndCondition(self, a, b):
        return lambda node: a(node) and b(node)

    def CreateOrCondition(self, a, b):
        return lambda node: a(node) or b(node)

    def ElementFromHandle(self, hwnd):
        self.reads += 1
        if hwnd not in self.trees:
            raise com_error(uia._NOT_AVAILABLE)
        return self.trees[hwnd]

    def ElementFromPoint(self, point):
        def inside(node):
            left, top, right, bottom = node.at
            return left <= point.x < right and top <= point.y < bottom

        return [node for root in self.trees.values() for node in root.walk() if inside(node)][-1]

    def GetFocusedElement(self):
        return self.focus

    def GetFocusedElementBuildCache(self, request):
        return self.focus

    def CompareElements(self, a, b):
        return int(a is b)


@pytest.fixture
def make(monkeypatch):
    """make(*nodes, menu=[...]) -> (Uia, layers)"""
    with ThreadPoolExecutor(4) as pool:

        def build(*nodes, menu=None):
            trees = {WINDOW.handle: Node("window", "Test", children=nodes)}
            if menu:
                trees = {MENU: Node("menu", children=menu), **trees}
            program = Program(trees)
            program.menu_open = True
            monkeypatch.setattr(uia, "_connect", lambda: (SimpleNamespace(**_INTERFACES), program))
            facts = {"is_multiline_edit": lambda hwnd: hwnd == MULTILINE, "default_button": lambda hwnd: "Save",
                     "is_button": windows.is_button, "press_button": windows.press_button,
                     "is_open": lambda hwnd: hwnd != MENU or program.menu_open}  # fmt: skip
            monkeypatch.setattr(uia, "windows", SimpleNamespace(**facts))
            return uia.Uia(pool, lambda: program.focus), [(hwnd, FRAME) for hwnd in trees]

        yield build


TIMEOUT = min(uia._TIMEOUTS)
_INTERFACES = {f"IUIAutomation{name}Pattern": None for name in uia.PATTERNS}


def element(role, name="", at=(10, 10, 90, 30), **kw):
    return Element(role, name, rect=Rect(*at), **kw)


def logs(node, text):
    return lambda *args: node.log.append(text)


# Pure functions


def test_roles_follow_the_numbers_of_the_control_types():
    known = {50000: "button", 50004: "edit", 50005: "link", 50007: "listitem", 50011: "menuitem", 50013: "radio",
             50018: "tablist", 50019: "tab", 50020: "text", 50024: "treeitem", 50029: "dataitem", 50030: "document",
             50031: "splitbutton", 50033: "pane", 50040: "appbar"}  # fmt: skip
    assert {number: uia.ROLES[number] for number in known} == known
    assert uia.INTERACTIVE <= uia.CONTROL_TYPES.keys() and uia._CONTAINERS <= uia.CONTROL_TYPES.keys()


def test_reading_order_goes_line_by_line():
    names = [
        element("button", "right", (300, 10, 380, 40)),
        element("list", "tall list", (10, 100, 200, 500)),
        element("edit", "left", (10, 14, 200, 34)),  # a bit lower than its neighbour, but the same line
        element("button", "next to the list", (210, 105, 300, 135)),
        element("button", "bottom", (10, 510, 90, 530)),
    ]
    order = [e.name for e in uia.reading_order(names)]
    assert order == ["left", "right", "tall list", "next to the list", "bottom"]


def test_visible_drops_what_has_no_size_or_lies_outside():
    inside, edge = element("button", "a"), element("button", "b", (-50, 0, 10, 20))
    gone = [element("button", "c", (0, 0, 0, 0)), element("button", "d", (900, 10, 950, 30))]
    assert uia.visible([inside, edge, *gone], FRAME) == [inside, edge]
    assert uia.visible([Element("button", "no rect")], None) == []


def test_useful_drops_containers_scroll_bars_and_wrappers():
    keep = [element("button", "Save"), element("edit"), element("custom", "Card", (1, 1, 5, 5))]
    noise = [
        element("pane", "Toolbar"),
        element("custom"),  # focusable, but nobody could name it
        element("button", "Page down", automation_id="DownPageButton"),
    ]
    assert uia.useful([*noise, *keep]) == keep
    wrapper, button = element("group", "Save"), element("button", "Save")
    assert uia.useful([wrapper, button]) == [button]


def test_same_text_ignores_the_kind_of_line_end():
    assert uia.same_text("a\r\nb\rc", "a\nb\nc") and not uia.same_text("a", "b")


def test_struct_sizes():
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(apps.SHELLEXECUTEINFOW) == 112
    assert ctypes.sizeof(screen.MONITORINFO) == 40


def test_parse_the_app_list():
    rows = [
        {"Name": "Notepad", "AppID": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"},
        {"Name": "Übersicht", "AppID": r"{6D809377-6AF0-444B-8957-A3773F02200E}\x\x.exe"},
        {"Name": "notepad", "AppID": "second one"},
        {"Name": "Uninstall Foo", "AppID": "danger"},
        {"Name": None, "AppID": "x"},
    ]
    found = apps.parse(json.dumps(rows))
    assert [a.name for a in found] == ["Notepad", "Übersicht"]
    assert apps.parse(json.dumps(rows[0])) == found[:1]
    assert apps.parse("  ") == []
    with pytest.raises(ValueError):
        apps.parse("Get-StartApps : not recognized")


# Reading


def test_elements_are_sorted_and_menus_come_first(make):
    reader, layers = make(
        Node("text", "Just a label"),
        Node("button", "B", at=(200, 10, 280, 30)),
        Node("button", "A", at=(10, 10, 90, 30)),
        menu=[Node("menuitem", "Open")],
    )
    assert [e.name for e in reader.elements(WINDOW, layers)] == ["Open", "A", "B"]


def test_a_menu_that_is_also_listed_inside_the_window_counts_once(make):
    reader, layers = make(
        Node("menuitem", "Open"), Node("button", "A", at=(10, 40, 90, 60)), menu=[Node("menuitem", "Open")]
    )
    assert [e.name for e in reader.elements(WINDOW, layers)] == ["Open", "A"]


def test_text_is_read_in_dialogs_and_when_there_is_nothing_else(make):
    reader, layers = make(Node("text", "Delete the file?"), Node("button", "Yes", at=(10, 50, 90, 70)))
    assert [e.role for e in reader.elements(WINDOW, layers)] == ["button"]
    assert [e.role for e in reader.elements(WINDOW, layers, is_dialog=True)] == ["text", "button"]
    reader, layers = make(Node("text", "Loading"))
    assert [e.name for e in reader.elements(WINDOW, layers)] == ["Loading"]


def test_a_row_without_a_name_is_called_by_its_first_text(make):
    row = Node("listitem", at=(0, 100, 300, 140))
    texts = [Node("text", "Playing chess", at=(50, 120, 150, 138)), Node("text", "Anna", at=(50, 101, 90, 118))]
    reader, layers = make(row, *texts, Node("text", "elsewhere", at=(0, 0, 50, 20)))
    [found] = reader.elements(WINDOW, layers)
    assert (found.role, found.name) == ("listitem", "Anna")
    assert reader.find(Target(role="listitem", name="Anna"), WINDOW, layers, False) == found
    assert reader.refresh(found).name == "Anna"


def test_the_window_is_a_dialog(make):
    reader, layers = make(
        Node("text", "Save  the\nfile?", at=(10, 10, 90, 30)),
        Node("edit", "File name", at=(10, 40, 90, 60)),
        Node("button", "Cancel", at=(10, 70, 90, 90)),
    )
    _, field, cancel = reader.elements(WINDOW, layers, is_dialog=True)
    assert field.dialog == cancel.dialog == "Test Save the file?"
    assert field.submits == "Save" and cancel.submits == ""  # Enter on a button presses that button
    [plain, _] = reader.elements(WINDOW, layers)
    assert plain.dialog == plain.submits == ""
    assert reader.in_dialog(plain, WINDOW, is_dialog=True) == field


@pytest.mark.parametrize("marks", [
    {uia._IS_DIALOG: True},
    {uia._FRAMEWORK: "Gecko", uia._WEB_ROLE: "dialog"},
    {uia._FRAMEWORK: "Gecko", uia._TYPE_NAME: "dialog"},
])  # fmt: skip
def test_a_dialog_inside_the_window(make, marks):
    field, ok = Node("edit", "Reason", at=(210, 230, 290, 250)), Node("button", "OK", at=(210, 260, 290, 280))
    ok.props[uia._STATE] = 0x100
    text = Node("text", "Delete the message? " + "x" * 400, at=(210, 205, 290, 225))
    dialog = Node("group", "Sure?", at=(200, 200, 300, 300), children=[text, field, ok])
    dialog.props |= marks
    behind = Node("button", "Behind")
    reader, layers = make(behind, dialog)
    found = {e.name: e for e in reader.elements(WINDOW, layers)}
    assert found.keys() == {"Behind", "Reason", "OK"}
    assert found["OK"].dialog == found["Reason"].dialog
    assert found["OK"].dialog.startswith("Sure? Delete the message? xx") and len(found["OK"].dialog) == 300
    assert found["Reason"].submits == "OK" and found["OK"].submits == "" == found["Behind"].dialog
    for name in found:
        alone = reader.find(Target(name=name), WINDOW, layers, False)
        assert reader.in_dialog(alone, WINDOW, is_dialog=False) == found[name]
    dialog.FindAllBuildCache = lambda *a: (_ for _ in ()).throw(com_error(uia._NOT_AVAILABLE))
    assert reader.in_dialog(found["OK"], WINDOW, is_dialog=False) is None  # it closed
    assert reader.elements(WINDOW, layers)[0].dialog == ""


def test_a_group_of_a_classic_program_is_no_dialog(make):
    page = Node("pane", "Options", at=(200, 200, 300, 300), children=[Node("button", "OK", at=(210, 260, 290, 280))])
    page.props[uia._TYPE_NAME] = "dialog"
    reader, layers = make(page)
    assert reader.elements(WINDOW, layers)[0].dialog == ""


def test_focused_reads_long_text_only_for_the_recorder(make):
    line, editor, page = Node("edit", "Name"), Node("edit", "Notes"), Node("document", "Page")
    editor.props[uia._HWND] = MULTILINE
    reader, _ = make(line, editor, page)
    for node in (line, editor, page):
        node.props[uia._VALUE] = "x" * 5000
    lengths = {}
    for node in (line, editor, page):
        node.app.focus = node
        lengths[node.CachedName] = [len(reader.focused(WINDOW, text).value) for text in (False, True)]
    assert lengths == {"Name": [uia.MAX_VALUE, 5000], "Notes": [0, 5000], "Page": [0, 5000]}


def test_password_values_are_never_read(make):
    secret = Node("edit", "Password")
    secret.props.update({uia._PASSWORD: True, uia._VALUE: "secret"})  # Node raises when somebody reads the value
    reader, layers = make(secret)
    [found] = reader.elements(WINDOW, layers)
    assert found.password and found.value == ""
    secret.app.focus = secret
    assert reader.focused(WINDOW).value == reader.focused(WINDOW, text=True).value == ""


def test_find_prefers_the_id_then_the_name(make):
    reader, layers = make(
        Node("text", "Name", at=(10, 10, 50, 30)),
        Node("edit", "Name", id="name", at=(60, 10, 200, 30)),
        Node("button", "Save", id="save", at=(10, 50, 90, 70)),
        Node("button", "Save as…", at=(100, 50, 190, 70)),
        Node("text", "ready", id="status", at=(10, 90, 90, 110)),
    )
    find = lambda **kw: reader.find(Target(**kw), WINDOW, layers, False)  # noqa: E731
    assert find(automation_id="save", role="button", name="Speichern").name == "Save"
    assert find(name="name").role == "edit"  # not the label in front of it
    assert find(role="text", name="Name").role == "text"
    assert find(automation_id="status").name == "ready"
    assert find(role="button", name="Save as").name == "Save as…"  # only equal after locate.norm, so the slow way
    assert find(role="button", name="Print") is None
    assert find(automation_id="nothing") is None


def test_find_agrees_with_locate_best(make):
    twins = [Node("button", "Delete", at=(10, y, 90, y + 20)) for y in (300, 100, 200)]
    reader, layers = make(*twins)
    target = Target(role="button", name="delete")
    assert reader.find(target, WINDOW, layers, False).rect.top == 100
    assert locate.best(target, reader.elements(WINDOW, layers)).rect.top == 100


def test_a_menu_that_closes_while_it_is_read_is_no_error(make):
    reader, layers = make(Node("button", "A"))
    assert [e.name for e in reader.elements(WINDOW, [(99, FRAME), *layers])] == ["A"]


def test_refresh(make):
    node = Node("button", "A")
    reader, layers = make(node)
    [found] = reader.elements(WINDOW, layers)
    node.props[uia._NAME] = "B"
    assert reader.refresh(found).name == "B"
    node.props[uia._OFFSCREEN] = True
    assert reader.refresh(found) is None
    node.props[uia._OFFSCREEN], node.error = False, com_error(uia._NOT_AVAILABLE)
    assert reader.refresh(found) is None
    for code in (*uia._TIMEOUTS, uia._FAIL):
        node.error = com_error(code)
        with pytest.raises(NotAnswering, match="does not answer"):
            reader.refresh(found)


def test_a_menu_that_closes_while_it_is_read(make):
    reader, layers = make(Node("button", "A"), menu=[Node("menuitem", "Copy")])
    program, element_of = reader._api, reader._api.ElementFromHandle

    def closing(hwnd):
        if hwnd == MENU:
            raise com_error(TIMEOUT)
        return element_of(hwnd)

    program.ElementFromHandle = closing
    with pytest.raises(NotAnswering):
        reader.elements(WINDOW, layers)
    program.menu_open = False
    assert [e.name for e in reader.elements(WINDOW, layers)] == ["A"]


def test_reading_a_busy_window_is_tried_again(pc, monkeypatch):
    answers = iter([NotAnswering("busy"), NotAnswering("busy"), ["ready"]])

    def read(*_):
        if isinstance(answer := next(answers), Exception):
            raise answer
        return answer

    pc.fake.elements = read
    assert pc.elements() == ["ready"]
    pc.fake.elements = lambda *_: (_ for _ in ()).throw(NotAnswering("busy"))
    monkeypatch.setattr(desktop, "ANSWER_S", 0.05)
    with pytest.raises(NotAnswering):
        pc.elements()


def test_a_busy_program_is_not_the_same_as_no_focus(make):
    reader, layers = make(Node("button", "A"))
    program = reader._api

    def fails(code):
        def answer(request):
            raise com_error(code)

        return answer

    program.GetFocusedElementBuildCache = fails(uia._FAIL)
    assert reader.focused(WINDOW) is None
    program.GetFocusedElementBuildCache = fails(TIMEOUT)
    with pytest.raises(NotAnswering):
        reader.focused(WINDOW)


# Acting


def click(make, node):
    reader, layers = make(node)
    return reader.click(reader.elements(WINDOW, layers)[0])


def with_patterns(role, **patterns):
    node = Node(role, "X", patterns=patterns)
    for name, methods in patterns.items():
        patterns[name] = {method: logs(node, f"{name}.{method}") for method in methods}
    return node


ALL = {
    "Invoke": ["Invoke"], "SelectionItem": ["Select"], "Toggle": ["Toggle"],
    "ExpandCollapse": ["Expand", "Collapse"], "LegacyIAccessible": ["DoDefaultAction"],
}  # fmt: skip


@pytest.mark.parametrize(
    ("role", "names", "state", "method"),
    [
        ("button", ALL, 0, "invoke"),
        ("listitem", ALL, 0, "select"),
        ("tab", ["SelectionItem"], 0, "select"),
        ("checkbox", ["Toggle", "ExpandCollapse"], 0, "toggle"),
        ("combobox", ["ExpandCollapse"], 0, "expand"),
        ("combobox", ["ExpandCollapse"], 1, "collapse"),
        ("treeitem", ["ExpandCollapse"], 3, None),
        ("button", ["LegacyIAccessible"], 0, None),  # without a default action
        ("button", [], 0, None),
    ],
)
def test_click_picks_the_pattern_that_fits(make, role, names, state, method):
    node = with_patterns(role, **{name: ALL[name] for name in names})
    node.props[uia._EXPANDED] = state
    assert click(make, node) == method
    assert len(node.log) == (1 if method else 0)


def test_click_uses_the_default_action_when_there_is_one(make):
    node = with_patterns("button", LegacyIAccessible=["DoDefaultAction"])
    node.props[uia._DEFAULT_ACTION] = "Press"
    assert click(make, node) == "default_action"


def test_a_click_that_opens_a_dialog_keeps_the_program_readable(make, monkeypatch):
    pressed = []
    monkeypatch.setattr(windows, "class_name", lambda hwnd: "WindowsForms10.BUTTON.app.0.1" if hwnd == 5 else "Other")
    monkeypatch.setattr(windows, "PostMessageW", lambda *a: pressed.append(a) or 1)
    button = with_patterns("button", Invoke=["Invoke"])
    button.props[uia._HWND] = 5
    assert click(make, button) == "button_message" and pressed == [(5, windows.BM_CLICK, 0, 0)]
    assert button.log == []
    # None: a real click has to do it.
    for role, framework, how in (
        ("link", "WinForm", None), ("button", "Qt", "invoke"),
        ("menuitem", "", None), ("menuitem", "Win32", None), ("menuitem", "Qt", None),
        ("menuitem", "XAML", "invoke"), ("menuitem", "WPF", "invoke"), ("menuitem", "Chrome", "invoke"),
    ):  # fmt: skip
        item = with_patterns(role, Invoke=["Invoke"], ExpandCollapse=["Expand"])
        item.props[uia._FRAMEWORK] = framework
        item.props[uia._EXPANDED] = 3
        assert (click(make, item), item.log) == (how, ["Invoke.Invoke"] if how else [])


def test_click_does_not_wait_for_the_dialog_that_it_opened(make):
    closed = threading.Event()

    def opens_a_dialog():
        node.app.focus = "dialog"  # `on_top` of the fixture reads this
        closed.wait(5)

    node = Node("button", "Delete…", patterns={"Invoke": {"Invoke": opens_a_dialog}})
    try:
        assert click(make, node) == "invoke"
        assert not closed.is_set()
    finally:
        closed.set()


def test_errors_of_a_click(make):
    def fail(code):
        def action():
            raise com_error(code)

        return Node("button", "X", patterns={"Invoke": {"Invoke": action}})

    assert click(make, fail(TIMEOUT)) == "invoke"
    assert click(make, fail(uia._NOT_AVAILABLE)) == "invoke"  # it closed its own window
    assert click(make, fail(0x80040204)) is None  # not supported after all, so a real click has to do it
    with pytest.raises(ActionFailed, match="0x80004005") as error:
        click(make, fail(uia._FAIL))
    assert not isinstance(error.value, NotAnswering)  # a second try could click twice
    disabled = with_patterns("button", Invoke=["Invoke"])
    disabled.props[uia._ENABLED] = False
    with pytest.raises(ActionFailed, match="disabled"):
        click(make, disabled)
    gone = Node("button", "X")
    reader, layers = make(gone)
    [found] = reader.elements(WINDOW, layers)
    gone.error = com_error(uia._NOT_AVAILABLE)
    with pytest.raises(TargetNotFound):
        reader.click(found)


def test_set_value(make):
    state = SimpleNamespace(CurrentValue="old")
    node = Node("edit", "Name")
    node.GetCachedPattern = lambda n: n == uia.PATTERNS["Value"] and SimpleNamespace(QueryInterface=lambda _: state)
    state.SetValue = lambda text: setattr(state, "CurrentValue", text.replace("\n", "\r\n"))
    node.props.update({uia._READ_ONLY: False, uia._HWND: 77})
    reader, layers = make(node)
    [found] = reader.elements(WINDOW, layers)
    assert reader.set_value(found, "a\nb") and state.CurrentValue == "a\r\nb"
    node.props[uia._HWND] = MULTILINE
    assert not reader.set_value(found, "x") and state.CurrentValue == "a\r\nb"
    node.props.update({uia._HWND: None, uia._FRAMEWORK: "Chrome"})
    assert not reader.set_value(found, "x") and state.CurrentValue == "a\r\nb"
    node.props[uia._FRAMEWORK] = "WPF"
    state.SetValue = lambda text: None  # a field that ignores it
    assert not reader.set_value(found, "x")
    node.props[uia._READ_ONLY] = True
    assert not reader.set_value(found, "x")


def test_focus_counts_when_a_part_of_the_element_has_it(make):
    inner = Node("edit", "inner")
    outer, other = Node("combobox", "outer", children=[inner]), Node("button", "other", at=(10, 50, 90, 70))
    reader, layers = make(outer, other)
    found = {e.name: e for e in reader.elements(WINDOW, layers)}
    inner.app.focus = inner
    assert reader._has_focus(found["outer"].handle) and not reader._has_focus(found["other"].handle)
    assert reader.focus(found["other"]) and inner.app.focus is other


def test_which_row_is_at_a_point(make):
    text = Node("text", "Anna", at=(20, 12, 60, 28))
    row, toolbar = Node("listitem", "Anna", children=[text]), Node("toolbar", at=(0, 25, 100, 60))
    reader, layers = make(row, toolbar)
    [found] = reader.elements(WINDOW, layers)
    assert reader.is_at(found, 30, 20) and reader.is_at(found, 80, 15)
    assert not reader.is_at(found, 30, 27)  # the toolbar lies over the lower edge of the row


@pytest.mark.parametrize(("direction", "amounts"), [("down", (2, 4)), ("up", (2, 1)), ("right", (4, 2))])
def test_scroll_takes_the_largest_area(make, direction, amounts):
    calls = []
    small, large = Node("list", "small", at=(0, 0, 50, 50)), Node("list", "large", at=(0, 100, 500, 500))
    for node in (small, large):
        node.props.update({uia._SCROLLS_X: True, uia._SCROLLS_Y: True})
        node.patterns = {"Scroll": {"Scroll": lambda *a, node=node: calls.append((node, a))}}
    row = Node("listitem", "row", at=(0, 0, 40, 10))
    small.children, row.parent = [row], small
    reader, layers = make(small, large)
    assert reader.scroll(direction, 2, None, WINDOW.handle)
    assert calls == [(large, amounts)] * 6
    calls.clear()
    [found] = [e for e in reader.elements(WINDOW, layers) if e.name == "row"]
    assert reader.scroll(direction, 1, found, WINDOW.handle) and calls[0][0] is small


# Putting it together


CHROMIUM = "Chrome_WidgetWin_1"


@pytest.fixture
def pc(monkeypatch):
    """A WindowsDesktop with recorded input, one window in front and no Windows below it."""
    me = object.__new__(desktop.WindowsDesktop)
    me.calls, me.fresh, me.top, me.browser, me._asked, me._no_page = [], None, WINDOW.handle, "", set(), set()
    log = lambda name: lambda *a: me.calls.append((name, *a))  # noqa: E731
    fake = SimpleNamespace(
        refresh=lambda e: me.fresh or e, click=lambda e: "invoke", focus=lambda e: True, focused=lambda w: None,
        clickable_point=lambda e: (e.rect.left, e.rect.top), set_value=lambda e, text: False,
        scroll=lambda *a: False, elements=lambda *a: [], in_dialog=lambda e, w, is_dialog: e,
        is_at=lambda e, x, y: True,
    )  # fmt: skip
    monkeypatch.setattr(desktop.WindowsDesktop, "uia", fake)
    inputs = {name: log(name) for name in ("click", "press", "type_unicode", "wheel", "reset_pointer")}
    monkeypatch.setattr(desktop, "user_input", SimpleNamespace(**inputs))
    monkeypatch.setattr(desktop, "windows", SimpleNamespace(
        foreground=lambda: WINDOW, on_a_monitor=lambda x, y: x < 5000, popups=lambda h: [MENU],
        root_at=lambda x, y: me.top, title=lambda h: "Cover", rect=lambda h: FRAME, is_ours=lambda h: h == OURS,
        class_name=lambda h: me.browser or "Notepad", is_dialog=lambda h: False,
    ))  # fmt: skip
    me.fake = fake
    return me


def test_click_uses_the_mouse_only_where_it_has_to(pc):
    assert pc.click(element("button")) == "invoke" and pc.calls == []
    assert pc.click(element("edit")) == "focus" and pc.calls == []
    assert pc.click(element("listitem", "Anna"), "right") == "send_input"
    assert pc.click(element("listitem", "Anna")) == "send_input"
    assert pc.click(element("button"), "left", 2) == "send_input"
    middle = (50, 20)
    assert pc.calls == [("click", *middle, "right", 1), ("click", *middle, "left", 1), ("click", *middle, "left", 2)]


def test_our_own_window_makes_room_for_a_click(pc):
    def move_away(handle, x, y):
        pc.calls.append(("move_away", handle, x, y))
        pc.top = WINDOW.handle

    desktop.windows.move_away, pc.top = move_away, OURS
    pc.click(element("button"), "right")
    assert pc.calls == [("move_away", OURS, 50, 20), ("click", 50, 20, "right", 1)]
    pc.calls.clear()
    desktop.windows.move_away, pc.top = lambda *a: pc.calls.append("move_away"), OURS  # it stays
    with pytest.raises(ActionFailed, match="covers"):
        pc.click(element("button"), "right")
    assert set(pc.calls) == {"move_away"}


def test_our_own_window_moves_to_the_farthest_corner(monkeypatch):
    moves = []
    monkeypatch.setattr(windows, "rect", lambda hwnd: Rect(700, 500, 900, 600))
    monkeypatch.setattr(windows.screen, "work_area", lambda x, y: Rect(-1000, 0, 1000, 700))
    monkeypatch.setattr(windows, "SetWindowPos", lambda *a: moves.append(a[2:4]))
    for point in ((800, 550), (-900, 10), (-900, 600)):
        windows.move_away(OURS, *point)
    assert moves == [(-988, 12), (788, 588), (788, 12)]


def test_a_row_that_is_half_hidden(pc):
    row, corner = element("listitem", "Anna"), (10, 10)
    pc.fake.is_at = lambda e, x, y: (x, y) == corner  # what clickable_point() of the fixture returns
    assert pc.click(row) == "send_input" and pc.calls == [("click", *corner, "left", 1)]
    pc.calls.clear()
    pc.fake.is_at = lambda e, x, y: False
    assert pc.click(row) == "invoke"
    with pytest.raises(ActionFailed, match="not completely visible"):
        pc.click(row, "right")
    assert pc.calls == []


def test_click_never_goes_to_another_window(pc):
    pc.top = 99
    with pytest.raises(ActionFailed, match="Cover"):
        pc.click(element("button"), "right")
    with pytest.raises(ActionFailed):
        pc.click_point((0.5, 0.5))
    assert pc.click(element("listitem")) == "invoke"  # a covered row still has its patterns
    with pytest.raises(ActionFailed, match="monitor"):
        pc.click(element("button", at=(9000, 0, 9010, 10)), "right")
    assert pc.calls == []


def test_type_text(pc):
    field, secret = element("edit", "Name"), element("edit", "PIN", password=True)
    with pytest.raises(ActionFailed, match="keyboard focus"):
        pc.type_text("x")
    pc.fake.focused = lambda w: field
    assert pc.type_text("hi") == "send_input" and pc.calls == [("type_unicode", "hi")]
    pc.calls.clear()
    pc.type_text("", field, replace=True)
    assert [c[1] for c in pc.calls] == ["ctrl+home", "ctrl+shift+end", "delete", ""]
    pc.fake.set_value = lambda *a: True
    assert pc.type_text("new", field, replace=True) == "set_value"
    pc.browser = CHROMIUM  # a web page gets no input event from set_value
    assert pc.type_text("new", field, replace=True) == "send_input"
    pc.calls.clear()
    for target in (secret, field, None):  # the field itself, or whatever got the focus instead
        pc.fake.focused = lambda w: secret
        with pytest.raises(Blocked):
            pc.type_text("1234", target)
    assert pc.calls == []


def test_a_command_never_starts_in_our_own_window(pc):
    minimized, other, older = (replace(WINDOW, handle=handle) for handle in (5, 6, 7))
    activated, front = [], None
    pc._settle = SimpleNamespace(begin=lambda: None)
    fake = desktop.windows
    fake.foreground_handle, fake.foreground = lambda: 4, lambda: front
    fake.app_windows, fake.IsIconic = lambda: [minimized, other, older], lambda handle: handle == minimized.handle
    fake.activate = activated.append
    pc.begin_command()
    assert activated == [other.handle]
    front = WINDOW  # another program is in front already
    pc.begin_command()
    fake.foreground_handle, front = lambda: 0, None  # the lock screen
    pc.begin_command()
    assert activated == [other.handle]


def test_program_names_follow_the_last_process_list(monkeypatch):
    names = {7: "notepad.exe"}
    monkeypatch.setattr(windows, "_names", {})
    monkeypatch.setattr(windows.processes, "process_names", lambda: dict(names))
    assert windows._process_name(7) == "notepad.exe"
    names[7] = "discord.exe"  # Windows used the ID again
    assert windows.running_processes() == {"discord.exe"}
    assert windows._process_name(7) == "discord.exe"


def test_apps_can_be_loaded_again(monkeypatch):
    lists = iter([["old"], ["new"]])
    monkeypatch.setattr(desktop.apps, "installed", lambda: next(lists))
    me = object.__new__(desktop.WindowsDesktop)
    me._apps = None
    with ThreadPoolExecutor(1) as me._pool:
        assert me.apps() == me.apps() == ["old"]
        assert me.apps(reload=True) == me.apps() == ["new"]


def test_a_chromium_window_without_its_page_is_read_again(pc, monkeypatch):
    title_bar, page = element("button", "Close", (700, 0, 750, 20)), element("document", "App", (0, 30, 800, 600))
    content = element("button", "Mute", (10, 100, 90, 130))
    empty, full, reads = [title_bar, page], [title_bar, page, content], []
    pc.fake.elements = lambda *a: reads.append(1) or next(answers)
    answers = iter([[title_bar], full])
    assert pc.elements() == [title_bar] and len(reads) == 1  # another kind of program
    pc.browser = CHROMIUM
    for _ in range(2):  # Chromium can stop describing the page, and then it takes time again
        answers = iter([[title_bar], empty, full])
        assert pc.elements() == full
    monkeypatch.setitem(desktop.PAGE_WAIT_S, desktop.CHROMIUM_CLASS, 0.05)
    answers = iter([empty] * 1000)
    assert pc.elements() == empty
    reads.clear()
    assert pc.elements() == empty and len(reads) == 1  # waiting did not help, so not again
    answers = iter([full, empty, full])
    assert pc.elements() == full == pc.elements()  # until it has a page again


def test_the_first_search_waits_until_firefox_describes_its_page(pc):
    button = element("button", "Play", (10, 100, 90, 130))
    page = [element("document", "Site", (0, 30, 800, 600)), button]
    answers = iter([NotAnswering("starts"), [], page])

    def read(*_):
        if isinstance(answer := next(answers), Exception):
            raise answer
        pc.found = button if answer is page else None
        return answer

    pc.fake.elements, pc.fake.find = read, lambda *_: pc.found
    pc.browser = "MozillaWindowClass"
    assert pc.find(Target("Play")) is button
    assert pc.find(Target("Play")) is button  # does not read the whole window again


# Sliders


def test_the_knob_of_a_slider():
    flat, tall = Rect(100, 10, 316, 30), Rect(10, 100, 30, 316)
    assert uia.knob_point(flat, 0) == (110, 20) and uia.knob_point(flat, 1) == (306, 20)
    assert uia.knob_point(flat, 0.5) == (208, 20)
    assert uia.knob_point(tall, 0) == (20, 306) and uia.knob_point(tall, 1) == (20, 110)  # the bottom is the lowest

    knob = Rect(100, 10, 116, 30)  # at the left end
    assert uia.knob_point(flat, 0.5, knob, 0) == (208, 20) and uia.knob_point(flat, 1, knob, 0) == (308, 20)
    assert uia.knob_point(flat, 1, knob, 1) == (108, 20)  # from right to left
    top = Rect(10, 100, 30, 116)
    assert uia.knob_point(tall, 1, top, 0) == (20, 308)  # this one begins at the top
    assert uia.knob_point(tall, 0, Rect(10, 200, 30, 216), 0.5) == (20, 308)  # in the middle nothing tells it


def test_the_level_of_a_classic_slider(make):
    reader, _ = make()
    reader._api.first = None

    def slider(value, low=0, now=0, high=0):
        numbers = {uia._LEVEL_MIN: low, uia._LEVEL: now, uia._LEVEL_MAX: high}
        handle = SimpleNamespace(GetCurrentPropertyValue=numbers.get, FindFirstBuildCache=lambda *a: None)
        return Element("slider", "Volume", value=value, rect=Rect(0, 0, 120, 20), handle=handle)

    assert reader.knob(slider("5", 0, 5, 10)) == (60, 10)  # it tells its range
    assert reader.knob(slider("50")) == (60, 10) and reader.knob(slider("50"), 1) == (110, 10)
    with pytest.raises(ActionFailed, match="level"):
        reader.knob(slider("loud"))


def test_waiting_for_a_slow_program(monkeypatch):
    asked, answers = [], iter([1, 1, 1, 1, 0])
    monkeypatch.setattr(windows, "SendMessageTimeoutW", lambda *a: asked.append((a[0], a[1], a[5])) or next(answers))
    assert windows.catches_up(7) and [a[:2] for a in asked] == [(7, 0)] * 3 and all(0 < a[2] <= 2000 for a in asked)
    assert not windows.catches_up(7) and len(asked) == 5


def test_the_place_for_the_mouse(pc):
    asked = []
    pc.fake.knob = lambda e, level: asked.append(level) or (40, 20)
    slider = element("slider")
    assert pc.place(slider) == (50, 20) and asked == []
    assert pc.place(slider, hold=True) == pc.place(slider, level=0.7) == (40, 20) and asked == [None, 0.7]
    desktop.user_input.drag = lambda start, end, go_on, catch_up: catch_up() or pc.calls.append((start, end)) or True
    desktop.windows.catches_up, order = lambda h: order.append(h) or len(order) < 2, []
    assert pc.drag((5, 5), (9, 9), lambda: True, lambda: order.append("page")) and order == [WINDOW.handle, "page"]
    with pytest.raises(ActionFailed, match="nothing was dropped"):
        pc.drag((5, 5), (9, 9), lambda: True)
    assert pc.calls.pop() == ((5, 5), (9, 9))
    pc.top = 5
    with pytest.raises(ActionFailed, match="covers"):
        pc.place(slider, hold=True)
    with pytest.raises(ActionFailed, match="covers"):
        pc.drag((5, 5), (9, 9), lambda: True)
    with pytest.raises(ActionFailed, match="covers"):
        pc.click_at(5, 5)
    assert pc.calls == []


def test_the_place_of_a_page(pc):
    tools, page = Rect(0, 100, 900, 200), Rect(-200, 100, 1000, 700)
    desktop.windows.pages = lambda h: [tools, page]
    assert pc.page_point(10, 20, 800, 400) == (-185, 130)  # 150 %
    desktop.windows.pages = lambda h: [tools]
    with pytest.raises(ActionFailed, match="where the page is"):
        pc.page_point(10, 20, 800, 400)
