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
start()
window = wait_window(desktop)
desktop.activate(window)
begin = time.perf_counter()
found = desktop.elements()
print("first elements()", ms(begin), len(found), u.has_page(found), flush=True)


def act(what, role, name, do, expect):
    log.clear()
    s = time.perf_counter()
    try:
        element = desktop.find(Target(role=role, name=name))
        if not element:
            print("  ", what, "NOT FOUND", flush=True)
            return
        how = do(element)
        print(f"   {what}: {how} in {ms(s)}, heard {heard(expect)} {log}", flush=True)
    except Exception as e:
        print("  ", what, type(e).__name__, e, log, flush=True)


def chain(pointer):
    names = []
    while pointer and len(names) < 9:
        names.append((pointer.CurrentControlType, pointer.CurrentName, pointer.CurrentClassName, pointer.CurrentFrameworkId))
        pointer = uia._walker.GetParentElement(pointer)
    return names


act("type", "edit", "Name", lambda e: desktop.type_text("abc", e), "input abc")
act("replace", "edit", "Name", lambda e: desktop.type_text("second", e, True), "input second")
act("replace rich", "edit", "Message", lambda e: desktop.type_text("new text", e, True), "rich new text")
for _ in range(2):
    act("combobox", "combobox", "Color", desktop.click, "nothing")
    time.sleep(0.4)
    print("   popups", [(windows.class_name(h), windows.rect(h)) for h in windows.popups(window.handle)])
    from ctypes import wintypes
    for e in desktop.elements():
        if e.role != "listitem" or e.name not in ("Red", "Green"):
            continue
        x, y = e.rect.center
        at = uia._api.ElementFromPoint(wintypes.POINT(x, y))
        print("   item", e.name, e.rect, "obstacle", repr(desktop._obstacle(x, y)), "is_at", uia.is_at(e, x, y), "root", windows.class_name(windows.root_at(x, y)))
        print("      at the point:", chain(at))
        print("      the item:    ", chain(e.handle))
    act("Green", "listitem", "Green", desktop.click, "color Green")
    time.sleep(0.5)
    print("   popups after", [(windows.class_name(h), windows.rect(h)) for h in windows.popups(window.handle)], log)
    desktop.press("esc")
    time.sleep(0.4)
    log.clear()
    e = desktop.find(Target(role="combobox", name="Color"))
    print("   value now", e.value)
    act("combobox by click", "combobox", "Color", desktop._real_click, "nothing")
    green = desktop.find(Target(role="listitem", name="Red"))
    if green:
        x, y = green.rect.center
        from fastcursor.win import input as user_input
        user_input.click(x, y, "left", 1)
        print("   raw click on Red:", heard("color Red"), log)
    desktop.press("esc")
act("alert", "button", "Ask", desktop.click, "nothing")
time.sleep(1)
front = desktop.foreground()
print("   front", front, "popups", [windows.class_name(h) for h in windows.popups(front.handle)])
for e in desktop.elements():
    if e.rect.top > 84:
        print("     ", e.role, repr(e.name), e.rect, repr(e.dialog), repr(e.submits), e.focused)
focus = desktop.focused()
print("   focused", focus)
if focus:
    print("   around it", [(p.CurrentControlType, p.CurrentName, p.CurrentIsDialog if hasattr(p, "CurrentIsDialog") else "?") for p in [focus.handle]], chain(focus.handle))
act("OK", "button", "OK", desktop.click, "nothing")
time.sleep(0.5)
print("   alert gone", not any(e.name == "OK" for e in desktop.elements()))
desktop.press("ctrl+t")
time.sleep(1)
begin = time.perf_counter()
print("   new tab", len(desktop.elements()), ms(begin), windows.title(window.handle))
kill()
sys.stdout.flush()
os._exit(0)
