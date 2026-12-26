"""One-time measurement: how Firefox answers UI Automation. Deleted after the run."""
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import unquote

from fastcursor.model import Target
from fastcursor.win import create_desktop, windows
from fastcursor.win import uia as u

PAGE = """<!doctype html><meta charset=utf-8><title>probe page</title><body style="font-size:20px">
<h1>Hello</h1><p>Some plain text</p>
<button onclick="say('button')">Press me</button> <a href="#x" onclick="say('link')">A link</a>
<label>Name <input id=name oninput="say('input '+this.value)" onchange="say('change '+this.value)"></label>
<label>Secret <input id=pin type=password oninput="say('pin')"></label>
<label><input type=checkbox id=check onchange="say('check '+this.checked)">Remember</label>
<select id=color aria-label=Color onchange="say('color '+this.value)"><option>Red<option>Green</select>
<div id=rich contenteditable role=textbox aria-label=Message style="border:1px solid" oninput="say('rich '+this.innerText)">old</div>
<div role=menuitem tabindex=0 onclick="say('item')">Page item</div>
<ul role=listbox aria-label=People><li role=option onclick="say('row Anna')">Anna<li role=option onclick="say('row Ben')">Ben</ul>
<button onclick="setTimeout(()=>alert('Sure?'),0)">Ask</button>
<script>function say(t){fetch('/log?'+encodeURIComponent(t))}</script>"""
log = []


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/log?"):
            log.append(unquote(self.path[5:]))
        body = PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


server = HTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_port}/"
exe = r"C:\Program Files\Mozilla Firefox\firefox.exe"
print("firefox", Path(exe).is_file(), subprocess.run([exe, "--version"], capture_output=True, text=True).stdout.strip())
PREFS = {
    "browser.shell.checkDefaultBrowser": False, "browser.aboutwelcome.enabled": False, "datareporting.policy.dataSubmissionEnabled": False,
    "browser.startup.homepage_override.mstone": "ignore", "startup.homepage_welcome_url": "", "termsofuse.bypassNotification": True,
    "browser.startup.page": 0, "trailhead.firstrun.didSeeAboutWelcome": True,
}
CLIENT = """
import time
from fastcursor.win import create_desktop
from fastcursor.win.uia import has_page
d = create_desktop(); d.start(); d.uia
t = time.perf_counter()
for i in range(6):
    s = time.perf_counter()
    try: r = d._read(d.foreground()); text = f"{len(r)} elements page {has_page(r)}"
    except Exception as e: text = f"{type(e).__name__} {e}"
    print(f"   client read {i}: {(time.perf_counter() - s) * 1000:.0f} ms, at {(time.perf_counter() - t) * 1000:.0f}, {text}")
    time.sleep(0.05)
import os, sys; sys.stdout.flush(); os._exit(0)
"""


def start():
    profile = Path(tempfile.mkdtemp())
    lines = [f"user_pref({k!r}, {str(v).lower() if isinstance(v, bool) else repr(v)});".replace("'", '"') for k, v in PREFS.items()]
    (profile / "user.js").write_text("\n".join(lines))
    return subprocess.Popen([exe, "-no-remote", "-profile", str(profile), url])


def wait_window(desktop):
    end = time.monotonic() + 40
    while time.monotonic() < end:
        if w := next((w for w in desktop.windows() if w.app == "firefox.exe" and "probe page" in w.title), None):
            return w
        time.sleep(0.02)
    print("no window", desktop.windows())
    os._exit(1)


def ms(start):
    return f"{(time.perf_counter() - start) * 1000:.0f} ms"


def heard(text, limit=2.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if any(text in line for line in log):
            return True
        time.sleep(0.01)
    return False


def limit():
    print("time is over", flush=True)
    kill()
    os._exit(0)


def kill():
    subprocess.run(["taskkill", "/F", "/IM", "firefox.exe"], capture_output=True)


timer = threading.Timer(170, limit)
timer.daemon = True
timer.start()
desktop = create_desktop()
desktop.start()
uia = desktop.uia

print("A. a fresh client on a Firefox that nobody has asked before", flush=True)
start()
window = wait_window(desktop)
desktop.activate(window)
time.sleep(3)
for i in range(2):
    print(subprocess.run([sys.executable, "-c", CLIENT], capture_output=True, text=True).stdout, flush=True)
kill()
time.sleep(1)

print("B. this client, from the start of Firefox", flush=True)
start()
window = wait_window(desktop)
desktop.activate(window)
print("class", windows.class_name(window.handle), "dialog", windows.is_dialog(window.handle))
begin, last = time.perf_counter(), None
while time.perf_counter() - begin < 5:
    s = time.perf_counter()
    try:
        found = uia.elements(window, desktop._layers(window), False)
        state = f"{len(found)} elements, page {u.has_page(found)}"
    except Exception as e:
        state = f"{type(e).__name__} {e}"
    if state != last:
        print(f"  at {ms(begin)}: {state} (read {ms(s)})", flush=True)
        last = state
    time.sleep(0.02)
times = []
for _ in range(10):
    s = time.perf_counter()
    found = desktop.elements()
    times.append(ms(s))
print("  later reads", times)
for e in found:
    print("   ", e.role, repr(e.name), repr(e.automation_id), e.rect, "value", repr(e.value), "password", e.password, "enabled", e.enabled, "focused", e.focused)


def act(what, role, name, do, expect):
    log.clear()
    s = time.perf_counter()
    try:
        element = desktop.find(Target(role=role, name=name))
        if not element:
            print("  ", what, "NOT FOUND", flush=True)
            return
        pointer = element.handle.BuildUpdatedCache(uia._click_cache)
        framework = pointer.GetCachedPropertyValue(u._FRAMEWORK)
        patterns = [p for p in u.PATTERNS if p in (*u._CLICK_PATTERNS, "Value") and uia._pattern(pointer.GetCachedPattern, p)]
        found_ms, s = ms(s), time.perf_counter()
        how = do(element)
        print(f"   {what}: {element.role} framework {framework!r} {patterns} find {found_ms}, {how} in {ms(s)}, heard {heard(expect)} {log}", flush=True)
    except Exception as e:
        print("  ", what, type(e).__name__, e, log, flush=True)


print("C. actions")
act("button", "button", "Press me", desktop.click, "button")
act("link", "link", "A link", desktop.click, "link")
act("checkbox", "checkbox", "Remember", desktop.click, "check true")
act("page menu item", "menuitem", "Page item", desktop.click, "item")
act("row", "listitem", "Ben", desktop.click, "row Ben")
act("type", "edit", "Name", lambda e: desktop.type_text("abc", e), "input abc")
act("replace", "edit", "Name", lambda e: desktop.type_text("second", e, True), "input second")
act("replace rich", "edit", "Message", lambda e: desktop.type_text("new text", e, True), "rich new text")
act("raw SetValue input", "edit", "Name", lambda e: uia.set_value(e, "raw"), "input raw")
act("raw SetValue rich", "edit", "Message", lambda e: uia.set_value(e, "raw rich"), "rich raw rich")
print("   focused", desktop.focused())
act("password", "edit", "Secret", lambda e: desktop.type_text("x", e), "pin")
act("combobox", "combobox", "Color", desktop.click, "nothing")
print("   popups", [(windows.class_name(h), windows.rect(h)) for h in windows.popups(window.handle)])
try:
    found = desktop.elements()
    print("   first with open list", [(e.role, e.name) for e in found[:6]])
    green = desktop.find(Target(role="listitem", name="Green"))
    print("   Green", green and desktop.click(green), heard("color Green"), log)
except Exception as e:
    print("   combobox", type(e).__name__, e)
desktop.press("esc")
act("address bar", "", "Search with Google or enter address", desktop.click, "nothing")
act("app menu", "button", "Open application menu", desktop.click, "nothing")
time.sleep(0.5)
print("   popups", [(windows.class_name(h), windows.rect(h)) for h in windows.popups(window.handle)])
print("   first", [(e.role, e.name) for e in desktop.elements()[:12]])
desktop.press("esc")
time.sleep(0.3)
act("alert", "button", "Ask", desktop.click, "nothing")
print("   dialog", [(e.role, e.name, e.dialog, e.submits) for e in desktop.elements() if e.dialog or e.role == "text"][:8], desktop.foreground())
kill()
sys.stdout.flush()
os._exit(0)
