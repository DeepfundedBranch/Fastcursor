"""A page in a real Firefox. It describes itself in another way than Chrome, and only after the first question."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import pytest

from fastcursor.errors import Blocked
from fastcursor.model import Target

FIREFOX = Path(r"C:\Program Files\Mozilla Firefox\firefox.exe")
pytestmark = [pytest.mark.windows, pytest.mark.timeout(120)]
if sys.platform != "win32" or not FIREFOX.is_file():
    pytest.skip("needs Windows and Firefox", allow_module_level=True)

from conftest import Program, until  # noqa: E402

PAGE = """<!doctype html><meta charset=utf-8><title>Test page</title><body style="font-size:20px">
<button onclick="say('button')">Press me</button> <a href="#x" onclick="say('link')">A link</a>
<label>Name <input id=name oninput="say('name '+this.value)"></label>
<label>Secret <input id=pin type=password oninput="say('pin')"></label>
<label><input type=checkbox onchange="say('check '+this.checked)">Remember</label>
<select aria-label=Color onchange="say('color '+this.value)"><option>Red<option>Green</select>
<div contenteditable role=textbox aria-label=Message oninput="say('message '+this.innerText)">old</div>
<button onclick="setTimeout(()=>say('confirm '+confirm('Delete all files?')),0)">Ask</button>
<button onclick="box.showModal()">Open box</button>
<dialog id=box aria-label="Account"><p>Close the account?</p>
<button onclick="box.close();say('yes')">Yes</button></dialog>
<script>
let last = Promise.resolve()  // one after the other: a request per letter is too much for the small server
function say(t){last = last.then(() => fetch('/log?'+encodeURIComponent(t)))}
</script>"""
SETTINGS = {
    "browser.shell.checkDefaultBrowser": False,
    "browser.aboutwelcome.enabled": False,
    "browser.startup.homepage_override.mstone": "ignore",
    "datareporting.policy.dataSubmissionEnabled": False,
    "termsofuse.bypassNotification": True,
}


@pytest.fixture(scope="module")
def page():
    """What the page reported, and its address."""
    log = []

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/log?"):
                log.append(unquote(self.path[5:]))
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE.encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield log, f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


@pytest.fixture(scope="module")
def firefox(desktop, page, tmp_path_factory):
    profile = tmp_path_factory.mktemp("firefox")
    lines = [f"user_pref({json.dumps(name)}, {json.dumps(value)});" for name, value in SETTINGS.items()]
    (profile / "user.js").write_text("\n".join(lines))
    program = Program(desktop, FIREFOX, "-no-remote", "-profile", profile, page[1])
    try:
        # The first process only starts the real one.
        found = lambda: next((w for w in desktop.windows() if w.app == "firefox.exe" and "Test page" in w.title), None)  # noqa: E731
        program.window = until(found, 60)
        assert program.window, f"no window: {desktop.windows()}"
        assert desktop.activate(program.window)
        yield program
    finally:
        pid = program.window.pid if program.window else program.process.pid
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)


@pytest.fixture
def act(desktop, firefox, page):
    log, _ = page
    log.clear()

    def act(role, name, do=desktop.click, says=""):
        element = until(lambda: desktop.find(Target(role=role, name=name)), 15)
        assert element, f"{name} is not there: {until(desktop.elements, 15)}"
        do(element)
        assert not says or until(lambda: says in log, 15), f"the page reported {log}"
        return element

    return act


def test_a_page_that_nobody_read_before(desktop, firefox):
    names = [e.name for e in until(desktop.elements, 15)]  # must be the first test
    assert {"Press me", "A link", "Name", "Ask"} <= set(names)


def test_click(act):
    act("button", "Press me", says="button")
    act("link", "A link", says="link")
    act("checkbox", "Remember", says="check true")


def test_choose_from_a_list(act):
    act("combobox", "Color")
    act("listitem", "Green", says="color Green")


def test_type_and_replace(desktop, act, page):
    act("edit", "Name", lambda e: desktop.type_text("first", e), says="name first")
    for text in ("second", "a third text", "4", "fifth"):
        act("edit", "Name", lambda e, text=text: desktop.type_text(text, e, replace=True), says=f"name {text}")
        act("edit", "Message", lambda e, text=text: desktop.type_text(text, e, replace=True), says=f"message {text}")


def test_nothing_goes_into_a_password_field(desktop, act, page):
    with pytest.raises(Blocked):
        act("edit", "Secret", lambda e: desktop.type_text("x", e))
    assert "pin" not in page[0]


@pytest.mark.parametrize("opens, button, question, says", [
    ("Ask", "OK", "Delete all files?", "confirm true"),
    ("Open box", "Yes", "Close the account?", "yes"),
])  # fmt: skip
def test_the_safety_rules_see_the_question_of_a_box(desktop, act, opens, button, question, says):
    act("button", opens)
    found = act("button", button, lambda e: None)
    assert question in found.dialog
    [listed] = [e for e in until(desktop.elements, 15) if e.role == "button" and e.name == button]
    assert question in listed.dialog
    focused = until(desktop.focused, 15)
    assert focused.name == button and question in focused.dialog
    act("button", button, says=says)
