"""Runs against a real Chrome or Chromium with pages from tests/pages, without a window."""

import functools
import http.server
import os
import re
import sys
import threading
import time
from pathlib import Path

import pytest

from fastcursor.chrome import Chrome, find_chrome
from fastcursor.chrome import browser as browser_module
from fastcursor.chrome.keymap import events, for_page
from fastcursor.chrome.launch import launch
from fastcursor.errors import ActionFailed, Blocked, Stopped
from fastcursor.locate import target_for
from fastcursor.model import CHROME, Target

pytestmark = pytest.mark.chrome

CHROMIUM = "" if sys.platform == "win32" else "/opt/pw-browsers/chromium"
ARGS = ["--headless=new", "--window-size=1000,800"]
if sys.platform != "win32" and os.geteuid() == 0:
    ARGS.append("--no-sandbox")


class Pages(http.server.SimpleHTTPRequestHandler):
    """tests/pages, plus addresses that answer late, never or with a file."""

    release = threading.Event()
    prerendered = threading.Event()

    def do_GET(self):
        if "prerender" in self.headers.get("Sec-Purpose", ""):
            self.prerendered.set()
        if self.path == "/slow":
            self.release.wait(10)
            self.path = "/second.html"
        elif self.path.startswith("/late"):
            time.sleep(0.25)
            self.path = "/second.html"
        elif self.path == "/file":
            self.send_response(200)
            self.send_header("Content-Disposition", "attachment; filename=x.bin")
            self.end_headers()
            return
        super().do_GET()

    def do_POST(self):
        """For beacons."""
        self.release.wait(10)
        self.send_response(204)
        self.end_headers()

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")  # so that every late answer is late
        super().end_headers()

    def log_message(self, *args): ...


@pytest.fixture(scope="module")
def site():
    handler = functools.partial(Pages, directory=str(Path(__file__).with_name("pages")))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    Pages.release.set()
    server.shutdown()


@pytest.fixture(scope="module")
def browser(tmp_path_factory):
    if not find_chrome(CHROMIUM):
        pytest.skip("no Chrome here")
    chrome = Chrome(tmp_path_factory.mktemp("chrome") / "profile", CHROMIUM, ARGS)
    chrome.start()
    yield chrome
    chrome.quit()
    assert not chrome.running()


@pytest.fixture
def page(browser, site):
    """The main page in a single tab."""
    browser.start()
    if browser._tab().dialog:
        browser.press("esc")
    while len(tabs := browser._strip(browser._tab())) > 1:
        browser._cdp.call("Target.closeTarget", {"targetId": tabs[-1].id})
        browser._cdp.wait(lambda tab=tabs[-1]: tab.closed, 5)
    browser.navigate(f"{site}/main.html")
    return browser


def find(chrome, name, role=""):
    element = chrome.find(Target(name=name, role=role))
    assert element, f"{name} not found"
    return element


def wait_for(chrome, name, limit=5):
    """For iframes: settle() does not wait for them."""
    end = time.monotonic() + limit
    while not chrome.find(Target(name=name)):
        assert time.monotonic() < end, f"{name} did not appear"
        time.sleep(0.02)


def js(chrome, script):
    """The value of a script in the page's own world."""
    answer = chrome._cdp.call("Runtime.evaluate", {"expression": script, "returnByValue": True}, chrome._tab().session)
    assert "exceptionDetails" not in answer, answer
    return answer["result"].get("value")


def log(chrome):
    return js(chrome, "document.getElementById('log').textContent")


def click(chrome, name, **options):
    element = find(chrome, name)
    chrome.mark()
    chrome.click(element, **options)
    assert chrome.settle()


# ---- reading


def test_elements(page):
    elements = page.elements()
    names = [e.name for e in elements]
    assert names[:9] == [
        "Save all", "Disabled one", "Close", "Send message", "Counter", "Second page", "New tab", "Picture link",
        "Div button",
    ]  # fmt: skip
    assert "Plain div" in names  # only the mouse pointer shows that it can be clicked
    assert not [n for n in names if n.startswith("Hidden") or n in ("Covered", "Far away")]
    by_name = {e.name: e for e in elements}
    assert len(by_name) == len(names)

    save = by_name["Save all"]
    assert (save.role, save.automation_id, save.surface, save.app) == ("button", "save", CHROME, "chrome.exe")
    assert save.window == "Main page"
    assert save.enabled and not by_name["Disabled one"].enabled
    assert 0 < save.rect.left < save.rect.right < 200 and save.rect.height > 10

    roles = {n: by_name[n].role for n in ("Second page", "Full name", "Notes", "Editor", "Country", "I agree")}
    assert list(roles.values()) == ["link", "edit", "edit", "edit", "combobox", "checkbox"]
    assert by_name["E-mail"].value == "old@example.com"
    assert by_name["Country"].value == "Germany [options: Germany, Austria, Switzerland]"
    assert by_name["Search here"].automation_id == "search"
    assert by_name["Styled box"].rect.width > 20  # the label, not the hidden input
    assert by_name["Shadow field"].role == "edit"


def test_passwords_are_never_read(page):
    fields = {e.name: e for e in page.elements() if e.password}
    assert set(fields) == {"Password", "Code", "Shown password", "Shadow password"}
    assert not any(e.value for e in fields.values())
    js(page, "document.getElementById('shown').type = 'text'")  # a "show password" button
    shown = find(page, "Shown password")
    assert shown.password and not shown.value


def test_submit_button_of_a_field(page, site):
    page.navigate(f"{site}/forms.html")
    assert {e.name: e.submits for e in page.elements() if e.role in ("edit", "combobox") and "Inner" not in e.name} == {
        "Amount": "Place order", "Size": "Place order", "Remark": "", "Coupon": "Place order", "Card": "",
        "Query": "Go", "Words": "Site search", "First": "", "Second": "", "Loose": "",
    }  # fmt: skip
    page.click(find(page, "Amount"))
    assert page.focused().submits == "Place order"
    js(page, "document.querySelectorAll('#order button')[1].textContent = 'Buy now'")
    assert page.refresh(find(page, "Coupon")).submits == "Buy now"


def test_text_of_the_dialog_around_an_element(page, site):
    page.navigate(f"{site}/forms.html")
    wait_for(page, "Inside other")
    dialogs = {e.name: e.dialog for e in page.elements()}
    assert dialogs["OK"] == "Permanently delete 214 photos? OK"
    assert dialogs["Yes"] == "Shadow title Slotted warning Yes"
    assert dialogs["Inside other"] == "Around the frame"
    assert dialogs["Amount"] == dialogs["Loose"] == ""


def test_scan_of_a_frame_takes_few_calls(page, site):
    page.navigate(f"{site}/frames.html")
    wait_for(page, "Inside other")
    before = next(page._cdp._ids)
    page.elements()
    assert next(page._cdp._ids) - before <= 4


def test_find_by_saved_target(page):
    save = find(page, "Save all")
    assert page.find(target_for(save)).handle == save.handle
    assert page.find(Target(name="Nothing like this")) is None
    assert page.find(Target(name="Covered")) is None


def test_find_scrolls_to_far_elements(page):
    far = find(page, "Far away")
    assert js(page, "scrollY") > 500
    assert 0 <= far.rect.top < 800
    page.click(far)
    assert log(page) == "far"


def test_refresh(page, site):
    save = find(page, "Save all")
    assert page.refresh(save) == save
    js(page, "document.getElementById('save').disabled = true")
    assert page.refresh(save).enabled is False
    js(page, "document.getElementById('save').style.display = 'none'")
    assert page.refresh(save) is None
    close = find(page, "Close")
    page.navigate(f"{site}/main.html")
    assert page.refresh(close) is None
    with pytest.raises(ActionFailed, match="no longer"):
        page.click(close)


def test_focused(page):
    assert page.focused() is None
    page.click(find(page, "Search here"))
    assert page.focused().automation_id == "search"
    page.click(find(page, "Shadow field"))
    assert page.focused().name == "Shadow field"
    assert find(page, "Shadow field").focused
    assert page.focused().window == "Main page"


def test_url_and_title(page, site):
    assert page.url() == f"{site}/main.html"
    assert page.title() == "Main page"


def test_screenshot(page):
    import io

    from PIL import Image

    image = Image.open(io.BytesIO(page.screenshot(400)))
    assert image.format == "JPEG" and max(image.size) in (399, 400)


def test_screenshot_shows_the_scrolled_part(page, site):
    import io

    from PIL import Image

    page.navigate(f"{site}/scroll.html")
    js(page, "scrollTo({top: 1e6, behavior: 'instant'})")
    red, _, blue = Image.open(io.BytesIO(page.screenshot(200))).convert("RGB").getpixel((150, 100))
    assert blue > 180 > 80 > red


def test_element_at(page):
    save = find(page, "Save all")
    x, y = save.rect.center
    side = js(page, "(outerWidth - innerWidth) / 2")
    left, top = js(page, "screenX") + side, js(page, "screenY + outerHeight - innerHeight") - side
    found = page.element_at(int(left + x), int(top + y))
    assert (found.automation_id, found.window) == ("save", "Main page")
    assert page.element_at(int(left + x), int(top + 5)) is None


def press_and_release(chrome, place):
    chrome._mouse(chrome._tab(), place[0], place[1], "left", 1)


def test_the_place_for_the_real_mouse(page, site):
    page.navigate(f"{site}/drag.html")
    size = tuple(js(page, "[innerWidth, innerHeight]"))
    card = find(page, "Card")
    x, y, *rest = page.place(card)
    assert card.rect.contains(round(x), round(y)) and tuple(rest) == size

    volume = find(page, "Volume", "slider")
    for level in (0, 0.25, 0.7, 1):  # the browser moves the knob to the pixel that was clicked
        press_and_release(page, page.place(volume, level=level))
        value = int(js(page, "document.getElementById('volume').value"))
        assert abs(value - level * 200) <= 2, (level, value)
        assert abs(page.place(volume, hold=True)[0] - page.place(volume, level=level)[0]) <= 2

    bass = find(page, "Bass", "slider")
    press_and_release(page, page.place(bass, level=0.8))
    assert abs(int(js(page, "document.getElementById('tall').value")) - 80) <= 3


def test_a_slider_that_is_only_a_knob(page, site):
    page.navigate(f"{site}/drag.html")
    knob = find(page, "Brightness")
    left = js(page, "document.getElementById('rail').getBoundingClientRect().left")
    assert page.place(knob, hold=True)[0] == left + 10
    assert page.place(knob, level=0.5)[0] == left + 150 and page.place(knob, level=1)[0] == left + 290


def test_no_place_for_the_mouse(page):
    save = find(page, "Save all")
    js(page, "document.body.insertAdjacentHTML('beforeend', '<div id=veil style=\"position:fixed;inset:0\"></div>')")
    with pytest.raises(ActionFailed, match="covered"):
        page.place(save)


def test_catch_up_waits_for_a_busy_page(page, monkeypatch):
    start = time.perf_counter()
    page.catch_up()
    assert time.perf_counter() - start < 0.4
    busy = "setTimeout(() => {{ const end = performance.now() + {}; while (performance.now() < end); }})"
    js(page, busy.format(400))
    start = time.perf_counter()
    page.catch_up()
    assert time.perf_counter() - start > 0.3
    monkeypatch.setattr(browser_module, "CATCH_UP_S", 0.1)
    js(page, busy.format(400))
    with pytest.raises(ActionFailed, match="does not respond"):
        page.catch_up()


# ---- mouse


def test_click(page):
    click(page, "Save all")
    assert log(page) == "save"
    click(page, "Counter", count=2)
    assert log(page) == "click 2"
    click(page, "Counter", button="right")
    assert log(page) == "right"
    click(page, "Counter", button="middle")
    assert log(page) == "middle"
    click(page, "Shadow button")
    assert log(page) == "shadow"


def test_click_checkboxes(page):
    click(page, "I agree")
    assert log(page) == "agree true"
    assert find(page, "I agree").value == "checked"
    click(page, "Styled box")
    assert log(page) == "styled true"


def test_click_disabled_or_covered(page):
    with pytest.raises(ActionFailed, match="disabled"):
        page.click(find(page, "Disabled one"))
    save = find(page, "Save all")
    js(page, "document.body.insertAdjacentHTML('beforeend', '<div id=veil style=\"position:fixed;inset:0\"></div>')")
    assert page.elements() == []
    with pytest.raises(ActionFailed, match="covered"):
        page.click(save)


def test_click_point(page):
    x, y = find(page, "Save all").rect.center
    width, height = js(page, "[innerWidth, innerHeight]")
    page.click_point((x / width, y / height))
    assert log(page) == "save"


# ---- keyboard


@pytest.mark.parametrize("name", ["Full name", "Notes", "Editor", "Shadow field"])
def test_type(page, name):
    field = find(page, name)
    page.type_text("Grüße 👋 ", field)
    page.type_text("日本", field)
    assert page.refresh(field).value.strip() == "Grüße 👋 日本"
    page.type_text("new", field, replace=True)
    assert page.refresh(field).value == "new"
    page.type_text("", field, replace=True)
    assert page.refresh(field).value.strip() == ""


def test_type_fires_events_and_appends(page):
    page.type_text("Ann", find(page, "Full name"))
    assert log(page) == "input Ann"
    assert js(page, "focusCount") == 1
    page.type_text(".org", find(page, "E-mail"))
    assert find(page, "E-mail").value == "old@example.com.org"
    page.type_text("!")  # into the focused field
    assert find(page, "E-mail").value == "old@example.com.org!"


def test_type_lines(page):
    page.type_text("one\ntwo", find(page, "Notes"))
    assert js(page, "document.getElementById('notes').value") == "one\ntwo"
    page.type_text("one\ntwo", find(page, "Editor"))
    assert re.fullmatch("one\n+two", js(page, "document.getElementById('editor').innerText").strip())
    with pytest.raises(ActionFailed, match="one line"):
        page.type_text("one\ntwo", find(page, "Full name"))
    assert find(page, "Full name").value == ""


@pytest.mark.parametrize("name", ["Password", "Code", "Shadow password"])
def test_type_refuses_passwords(page, name):
    field = find(page, name)
    with pytest.raises(Blocked):
        page.type_text("x", field)
    page.click(field)
    with pytest.raises(Blocked):
        page.type_text("x")
    for keys in ("x", "shift+x", "space", "ctrl+v"):
        with pytest.raises(Blocked):
            page.press(keys)
    page.press("tab")
    page.press("shift+tab")
    assert page.focused().password


def test_type_needs_a_text_field(page):
    for name in ("Save all", "Fixed", "I agree"):
        with pytest.raises(ActionFailed):
            page.type_text("x", find(page, name))
    js(page, "document.activeElement.blur()")
    with pytest.raises(ActionFailed, match="focus"):
        page.type_text("x")


def test_select_and_date(page):
    country = find(page, "Country")
    page.type_text("austria", country)
    assert log(page) == "country at"
    page.type_text("Switz", country)
    assert page.refresh(country).value.startswith("Switzerland")
    with pytest.raises(ActionFailed, match="Germany, Austria"):
        page.type_text("France", country)
    page.type_text("2026-12-24", find(page, "Day"))
    assert find(page, "Day").value == "2026-12-24"
    with pytest.raises(ActionFailed, match="does not fit"):
        page.type_text("tomorrow", find(page, "Day"))


def test_press(page):
    record = "seen.push([e.key, e.code, e.keyCode, e.ctrlKey, e.shiftKey].join(' '))"
    js(page, f"window.seen = []; addEventListener('keydown', e => {record})")
    page.click(find(page, "Notes"))
    for keys in ("a", "shift+b", "?", "space", "enter", "z", "f2", "ctrl+enter"):
        assert page.press(keys) == "cdp"
    assert js(page, "document.getElementById('notes').value") == "aB? \nz"
    assert js(page, "seen") == [
        "a KeyA 65 false false", "B KeyB 66 false true", "? Slash 191 false true", "  Space 32 false false",
        "Enter Enter 13 false false", "z KeyZ 90 false false", "F2 F2 113 false false", "Enter Enter 13 true false",
    ]  # fmt: skip


def test_press_edits(page):
    page.type_text("one two", find(page, "Full name"))
    for keys in ("ctrl+shift+left", "backspace", "home", "x"):
        page.press(keys)
    assert find(page, "Full name").value == "xone "
    page.press("ctrl+a")
    page.press("y")
    assert find(page, "Full name").value == "y"
    page.press("ctrl+z")
    assert find(page, "Full name").value == "xone "
    for keys in ("ctrl+a", "ctrl+x", "ctrl+v", "ctrl+v"):
        page.press(keys)
    assert find(page, "Full name").value == "xone xone "


def test_press_leaves_browser_keys_to_the_caller(page):
    for keys in ("ctrl+l", "ctrl+n", "ctrl+shift+n", "ctrl+shift+t", "f11", "f12", "alt+f4", "win+e", "win", "ctrl+p"):
        assert page.press(keys) is None
    assert for_page("ctrl+b") and for_page("shift+tab") and not for_page("ctrl+=") and not for_page("volumeup")
    assert events("ctrl+shift+a")[0]["modifiers"] == 10 and "text" not in events("ctrl+a")[0]


# ---- scrolling


def test_scroll(page, site):
    page.navigate(f"{site}/scroll.html")
    assert page.scroll("up", 3) == "at_end"
    assert page.scroll("down", 3) == "cdp"
    assert js(page, "scrollY") == 300
    page.scroll("up", 9)
    pane = find(page, "In pane")
    page.scroll("down", 2, pane)
    assert js(page, "[scrollY, document.getElementById('pane').scrollTop]") == [0, 200]
    page.scroll("down", 50, pane)
    page.scroll("down", 1, pane)  # the pane is at its end, so the page moves, as with a real wheel
    assert js(page, "scrollY") == 100


# ---- waiting


def test_settle_is_quick_when_nothing_happens(page):
    page.settle()
    start = time.perf_counter()
    page.mark()
    assert page.settle()
    assert 0.045 < time.perf_counter() - start < 0.2


def test_settle_waits_for_late_changes(page):
    click(page, "Late change")
    assert log(page) == "later"


def test_settle_waits_for_navigation(page, site):
    click(page, "Late navigation")
    assert page.url() == f"{site}/second.html"
    assert [e.name for e in page.elements()] == ["Back", "Only here"]


def test_settle_ignores_script_animation(page):
    page.mark()
    page.click(find(page, "Animate"))
    assert page.settle(limit_ms=1000)


def test_settle_limit_and_stop(page):
    js(page, "setInterval(() => log(String(performance.now())), 10); 0")
    start = time.perf_counter()
    page.mark()
    assert not page.settle(limit_ms=200)
    assert time.perf_counter() - start < 0.5
    with pytest.raises(Stopped):
        page.settle(stop=lambda: time.perf_counter() - start > 0.3)
    assert time.perf_counter() - start < 1


def test_loading(page):
    """True from the request until its answer, and only for data."""
    assert not page.loading()  # starts to watch
    for request in (
        "fetch('/late').then(r => r.text())",
        "const x = new XMLHttpRequest(); x.open('GET', '/late'); x.send()",
        "document.querySelector('iframe').contentWindow.fetch('/late').then(r => r.text())",
    ):
        js(page, "document.querySelector('iframe') || document.body.append(document.createElement('iframe')); 0")
        page.mark()
        js(page, f"{{ {request}; 0 }}")
        assert page.settle()
        assert page.loading(), request
        start = time.monotonic()
        while page.loading():
            assert time.monotonic() - start < 2, request
            time.sleep(0.005)
        assert time.monotonic() - start > 0.05


def test_loading_ignores_what_nobody_waits_for(page):
    assert not page.loading()
    Pages.release.clear()
    page.mark()
    js(page, "fetch('/slow').catch(() => 0); 0")
    page.settle()
    assert page.loading()
    page.mark()  # the request runs since before this action
    js(page, "navigator.sendBeacon('/beacon', 'x'); new Image().src = '/slow?image'; 0")
    page.settle()
    assert not page.loading()
    js(page, "const f = document.body.appendChild(document.createElement('iframe')); f.src = '/slow?frame'; 0")
    page._cdp.wait(page.loading, 1)
    assert page.loading()
    js(page, "document.querySelector('iframe').remove()")
    page._cdp.wait(lambda: not page.loading(), 1)
    assert not page.loading()
    js(page, "fetch('/slow').catch(() => 0); setTimeout(() => alert('x'), 20); 0")
    page._cdp.wait(lambda: page._tab().dialog, 1)
    assert not page.loading()
    page.press("esc")
    assert page.loading()
    Pages.release.set()


def test_loading_a_document(page, site):
    assert not page.loading()
    page.mark()
    js(page, "location.href = '/late'")
    assert page._cdp.wait(page.loading, 1)
    assert page.settle()
    assert page.url() == f"{site}/late"
    page._cdp.wait(lambda: not page.loading(), 1)
    assert not page.loading()
    page.navigate(f"{site}/frames.html")
    wait_for(page, "Inside other")
    page._cdp.wait(lambda: not page.loading(), 1)
    assert not page.loading()
    js(page, "document.querySelectorAll('iframe')[1].src += '&again'; 0")  # another site, in its own process
    time.sleep(0.3)
    assert not page.loading()


def test_loading_in_a_new_tab(page):
    assert not page.loading()
    page.mark()
    js(page, "document.querySelector('a[target]').href = '/late'")
    page.click(find(page, "New tab"))
    assert page._cdp.wait(page.loading, 1)
    assert page.settle()
    assert page.title() == "Second page"
    page._cdp.wait(lambda: not page.loading(), 1)
    assert not page.loading()


# ---- dialogs


def test_alert(page):
    click(page, "Alert")
    assert [(e.role, e.name) for e in page.elements()] == [("dialog", "Hello there"), ("button", "OK")]
    assert page.url()
    with pytest.raises(ActionFailed, match="Hello there"):
        page.press("enter")
    ok = find(page, "OK")
    assert ok.dialog == "Hello there"
    assert page.refresh(ok) is ok
    page.click(ok)
    page.settle()
    assert page.refresh(ok) is None
    assert log(page) == "after alert"


def test_confirm_is_never_accepted_by_itself(page):
    click(page, "Confirm")
    assert [e.name for e in page.elements()] == ["Delete everything?", "OK", "Cancel"]
    page.click(find(page, "Cancel"))
    page.settle()
    assert log(page) == "confirmed false"
    click(page, "Confirm")
    page.press("esc")
    page.settle()
    assert log(page) == "confirmed false"
    click(page, "Confirm")
    page.click(find(page, "OK"))
    page.settle()
    assert log(page) == "confirmed true"


def test_prompt(page):
    click(page, "Prompt")
    page.type_text("Alice", find(page, "Answer"), replace=True)
    page.click(find(page, "OK"))
    page.settle()
    assert log(page) == "answer Alice"


def test_leave_page_question(page, site):
    js(page, "onbeforeunload = e => e.preventDefault(); 0")
    page.click(find(page, "Full name"))  # Chrome asks only after the user did something
    with pytest.raises(ActionFailed, match="Leave this page"):
        page.navigate(f"{site}/second.html")
    page.click(find(page, "Cancel"))
    assert page.url() == f"{site}/main.html"
    js(page, "onbeforeunload = null")


# ---- navigation


def test_navigate(page, site):
    page.navigate(f"{site}/second.html")
    assert find(page, "Only here")
    for url in ("file:///etc/passwd", "javascript:alert(1)", "chrome://settings", "example.com"):
        with pytest.raises(Blocked):
            page.navigate(url)
    with pytest.raises(ActionFailed, match="ERR_"):
        page.navigate("http://127.0.0.1:9/")
    page.navigate(f"{site}/main.html")
    start = time.perf_counter()
    page.navigate(f"{site}/main.html#notes")
    assert time.perf_counter() - start < 1
    assert page.url().endswith("#notes")
    assert page.navigate(f"{site}/file") == "download"


def test_navigate_can_be_stopped(page, site):
    Pages.release.clear()
    start = time.perf_counter()
    with pytest.raises(Stopped):
        page.navigate(f"{site}/slow", stop=lambda: time.perf_counter() - start > 0.2)
    assert time.perf_counter() - start < 0.5
    Pages.release.set()
    assert page.url() == f"{site}/main.html"
    assert find(page, "Save all")


def test_history_and_reload(page, site):
    page.navigate(f"{site}/second.html")
    for keys, title in (("alt+left", "Main page"), ("alt+right", "Second page"), ("f5", "Second page")):
        page.mark()
        page.press(keys)
        assert page.settle()
        assert page.title() == title
        assert page.elements()


# ---- tabs


def test_new_tab_becomes_active(page, site):
    click(page, "New tab")
    assert page.url() == f"{site}/second.html"
    assert find(page, "Only here")
    page.press("ctrl+shift+tab")
    assert page.title() == "Main page"
    page.press("ctrl+2")
    assert page.title() == "Second page"
    page.press("ctrl+w")
    page.settle()
    assert page.title() == "Main page"
    assert find(page, "Save all")
    page.press("ctrl+t")
    page.settle()
    assert page.url().startswith("chrome://new")


def test_popup_that_closes_itself(page):
    click(page, "Popup")
    assert page.title() == "Second page"
    js(page, "document.getElementById('only').onclick = () => close(); 0")
    page.click(find(page, "Only here"))
    page._cdp.wait(lambda: len(page._tabs) == 1, 2)
    page.settle()
    assert page.title() == "Main page"
    click(page, "Save all")
    assert log(page) == "save"


def test_tab_that_the_user_opens_or_selects(page):
    first = page._tab()
    page._cdp.call("Target.createTarget", {"url": "about:blank"})
    page._cdp.wait(lambda: page._tab() is not first, 2)
    assert page.url() == "about:blank"
    page.mark()
    page._cdp.call("Target.activateTarget", {"targetId": first.id})
    page._cdp.wait(lambda: page._active is first, 2)
    assert page.title() == "Main page"


def test_crashed_tab(page, site):
    page._cdp.send("Page.crash", session=page._tab().session)
    page._cdp.wait(lambda: page._tab().crashed, 5)
    with pytest.raises(ActionFailed, match="crashed"):
        page.elements()
    page.navigate(f"{site}/main.html")
    click(page, "Save all")
    assert log(page) == "save"


# ---- frames


def test_frames(page, site):
    page.navigate(f"{site}/frames.html")
    wait_for(page, "Inside other")
    names = [e.name for e in page.elements()]
    assert names == [
        "Outside", "Inside same", "Inner field same", "Inner password same",
        "Inside other", "Inner field other", "Inner password other",
    ]  # fmt: skip
    for which in ("same", "other"):
        page.click(find(page, f"Inside {which}"))
        page.settle()
        assert find(page, f"Inside {which}!")
        field = find(page, f"Inner field {which}")
        page.type_text("abc", field)
        page.type_text("d")
        assert page.refresh(field).value == "abcd"
        page.press("e")
        assert page.focused().value == "abcde"
        page.click(find(page, f"Inner password {which}"))
        for act in (page.type_text, page.press):
            with pytest.raises(Blocked):
                act("x")


# ---- connection


def test_reconnect(page, site):
    save = find(page, "Save all")
    page._cdp._ws.close_socket()
    page._cdp.wait(lambda: not page._cdp.alive, 5)
    assert not page.running() and page.pid() == 0
    assert page.title() == "Main page"
    assert page.running() and page.pid() > 0
    assert page.refresh(save) is None
    click(page, "Save all")
    assert log(page) == "save"


def test_idle_connection_is_silent(page):
    page.mark()
    page.settle()
    sent = next(page._cdp._ids)
    page._cdp.wait(lambda: False, 0.2)
    assert next(page._cdp._ids) == sent + 1


def test_idle_page_gets_its_real_focus_back(page, monkeypatch):
    page._on_idle()
    page.focused()  # waits for the document, without which mark() does nothing
    page.mark()
    assert page._tab().focus and not page._tab().watched  # routes do not pay for loading()
    page.loading()
    assert page._tab().watched
    js(page, "setInterval(() => fetch('/second.html'), 20); 0")  # messages from the page do not count as use
    monkeypatch.setattr("fastcursor.chrome.cdp.IDLE_S", 0.1)
    page._cdp.wait(lambda: not page._active.watched, 2)
    assert not page._active.focus and not page._active.watched


def test_page_that_was_prerendered_before_the_connection(tmp_path, site):
    chrome = Chrome(tmp_path, CHROMIUM, [*ARGS, f"{site}/prerender.html"])
    chrome._process, _ = launch(CHROMIUM, tmp_path, chrome._args)
    try:
        Pages.prerendered.wait(3)  # Chrome can decide against it, and then this is a normal link
        chrome.start()
        chrome.click(find(chrome, "Next"))
        chrome.settle(limit_ms=300)
        assert find(chrome, "Only here")
        assert chrome.url() == f"{site}/second.html"
    finally:
        chrome.quit()


def test_second_program_connects_to_the_same_chrome(page):
    other = Chrome(page._profile, "does not exist")
    assert other.connect_running()
    other.start()
    assert (other.pid(), other.url()) == (page.pid(), page.url())
    other.close()
    assert not other.running() and page.running()


def test_not_running(tmp_path):
    chrome = Chrome(tmp_path, str(tmp_path / "missing.exe"))
    assert not chrome.connect_running() and not chrome.running() and chrome.pid() == 0
    with pytest.raises(ActionFailed, match="not running"):
        chrome.elements()
    with pytest.raises(ActionFailed, match="not found"):
        chrome.start()
    (tmp_path / "DevToolsActivePort").write_text("9\n/devtools/browser/old")
    assert not chrome.connect_running()
    chrome.quit()
