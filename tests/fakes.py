"""Fakes for tests that run without Windows, Chrome or Claude."""

from __future__ import annotations

import itertools
from contextlib import contextmanager
from dataclasses import replace

from fastcursor import locate
from fastcursor.errors import ActionFailed, Blocked, ClaudeUnavailable
from fastcursor.interfaces import Reply, RouteForm
from fastcursor.model import CHROME, WINDOWS, AppEntry, Element, Mark, Monitor, Rect, Status, WindowInfo


class FakeSurface:
    """Elements live in `screen`. Actions are recorded in `log`. `on_action` can change the screen."""

    name = WINDOWS

    def __init__(self, screen: list[Element] | None = None):
        self.screen = screen or []
        self.log: list[tuple] = []
        self.on_action = lambda action, element: None
        self.fail_next = ""  # message of an ActionFailed to raise on the next action

    def _do(self, *entry, element=None) -> str:
        if self.fail_next:
            message, self.fail_next = self.fail_next, ""
            raise ActionFailed(message)
        self.log.append(entry)
        self.on_action(entry, element)
        return "fake"

    def elements(self):
        return list(self.screen)

    def find(self, target):
        return locate.best(target, self.elements())

    def refresh(self, element):
        return next((e for e in self.screen if e is element or e == element), None)

    def focused(self):
        return next((e for e in self.screen if e.focused), None)

    def click(self, element, button="left", count=1):
        return self._do("click", element.name, button, count, element=element)

    def click_point(self, point, button="left", count=1):
        return self._do("click_point", point, button, count)

    def type_text(self, text, element=None, replace=False):
        element = element or self.focused()
        if element and element.password:
            raise Blocked("This is a password field.")
        out = self._do("type", element.name if element else "", text, replace, element=element)
        if element:
            element.value = text if replace else element.value + text
        return out

    def press(self, keys):
        return self._do("key", keys)

    def scroll(self, direction, amount, element=None):
        return self._do("scroll", direction, amount)

    def mark(self):
        pass

    def settle(self, quiet_ms=50, limit_ms=2000, stop=None):
        return True

    def screenshot(self, max_side=1568):
        return b"\xff\xd8fake-jpeg"


class FakeDesktop(FakeSurface):
    def __init__(self, screen=None, windows=None, apps=None):
        super().__init__(screen)
        self.window_list = windows or [WindowInfo(1, "Untitled - Notepad", "notepad.exe", 100, Rect(0, 0, 800, 600))]
        self.app_list = apps or []
        self.processes = {"explorer.exe", "notepad.exe"}
        self.d3d_fullscreen = False
        self.blocked: str | None = None
        self.elevated = False
        self.moved = False
        self.covered, self.on_move = False, lambda: None
        self.hotkeys: dict[str, object] = {}
        self.held, self.kept, self.tray = False, "", ""
        self.recording = None
        self.closed = False
        self.said, self.reader, self.voice_until, self.beeps = [], False, 0.0, 0

    def start(self): ...

    def begin_command(self):
        self.moved = False

    def end_command(self): ...

    def close(self):
        self.closed, self.recording = True, None
        self.hotkeys.clear()

    def foreground(self):
        return self.window_list[0] if self.window_list else None

    def windows(self):
        return list(self.window_list)

    def activate(self, window):
        self.log.append(("activate", window.title))
        self.window_list.sort(key=lambda w: w.handle != window.handle)
        return True

    def window_command(self, window, command):
        self.log.append(("window", window.title, command))
        return True

    def apps(self, reload=False):
        return list(self.app_list)

    def launch(self, app: AppEntry):
        self.log.append(("launch", app.name))
        handle = 1 + max((w.handle for w in self.window_list), default=0)
        self.window_list.insert(0, WindowInfo(handle, app.name, app.name.lower() + ".exe", handle * 100))

    def running_processes(self):
        return set(self.processes)

    def fullscreen_game(self):
        return self.d3d_fullscreen

    def blocked_reason(self, window):
        return self.blocked

    def is_elevated(self):
        return self.elevated

    def reset_pointer(self):
        self.moved = False

    # The real mouse. `on_move` can stop or pause the command while the pointer moves.

    def place(self, element, hold=False, level=None):
        if self.covered:
            raise ActionFailed("Another window covers the target.")
        now = self.refresh(element)
        if level is None:
            return now.rect.center
        return round(now.rect.left + level * now.rect.width), now.rect.center[1]

    def page_point(self, x, y, width, height):
        return round(x) + 1000, round(y) + 100

    def move_pointer(self, x, y, go_on):
        self.log.append(("move", x, y))
        self.on_move()
        return go_on()

    def click_at(self, x, y, button="left", count=1):
        return self._do("click_at", x, y, button, count)

    def drag(self, start, end, go_on, catch_up=None):
        self.on_move()
        if not go_on():
            return False
        if catch_up:
            catch_up()
        self._do("drag", start, end)
        return True

    def stroke(self, points, go_on, catch_up=None):
        self.on_move()
        if not go_on():
            return False
        if catch_up:
            catch_up()
        self._do("stroke", *points)
        return True

    def screen_pictures(self, max_side=1568):
        return [b"\xff\xd8screen-1", b"\xff\xd8screen-2"]

    def user_moved_pointer(self, threshold=12):
        return self.moved

    def monitors(self):
        return [Monitor(Rect(0, 0, 2560, 1440), 1.0, True), Monitor(Rect(2560, 0, 4480, 1080), 1.0)]

    def add_hotkey(self, keys, callback):
        self.hotkeys[keys] = callback

    @contextmanager
    def keep_key(self, keys):
        self.kept = keys
        yield
        self.kept = ""

    def is_held(self, keys, any_key=False):
        return self.held

    def show_tray(self, tooltip, menu):
        self.tray, self.menu = tooltip, menu

    def say(self, text):
        self.said.append(text)

    def hush(self):
        self.said.append("")

    def beep(self):
        self.beeps += 1

    def spoke_until(self):
        return self.voice_until

    def screen_reader(self):
        return self.reader

    def start_recording(self, on_event, browser):
        self.recording = on_event

    def stop_recording(self):
        self.recording = None


class FakeBrowser(FakeSurface):
    name = CHROME

    def __init__(self, screen=None, page_url="https://example.com/"):
        super().__init__(screen)
        self.page_url, self.connected = page_url, True

    def start(self):
        self.connected = True

    def connect_running(self):
        return self.connected

    def running(self):
        return self.connected

    def pid(self):
        return 4242

    def navigate(self, url, stop=None):
        self.page_url = url
        return self._do("navigate", url)

    def url(self):
        return self.page_url

    def title(self):
        return "Example"

    def loading(self):
        return False

    def place(self, element, hold=False, level=None):
        x, y = element.rect.center
        return (x if level is None else element.rect.left + level * element.rect.width), y, 800, 600

    def size(self):
        return 800, 600

    def catch_up(self, stop=None):
        self.log.append(("catch_up",))

    def element_at(self, x, y):  # from the screen, see FakeDesktop.page_point()
        x, y = x - 1000, y - 100
        return next((e for e in self.screen if e.rect and e.rect.contains(x, y)), None)

    def close(self):
        self.connected = False


class FakeUI:
    """Answers from scripts. `asked` keeps every question."""

    def __init__(self, confirm=True, choice=0, form: RouteForm | None = None):
        self.confirm_answer, self.choice, self.form = confirm, choice, form
        self.asked: list[tuple] = []
        self.notes: list[str] = []
        self.statuses: list[Status] = []
        self.marks: list[Mark] = []
        self.places: list[Rect] = []

    def confirm(self, question, detail="", saving=False):
        self.asked.append(("confirm", question, detail))
        return self.confirm_answer

    def choose(self, question, options):
        self.asked.append(("choose", question, options))
        return self.choice

    def notify(self, text, error=False):
        self.notes.append(text)

    def status(self, status):
        self.statuses.append(replace(status))

    def mark(self, mark):
        self.marks.append(mark)

    def numbers(self, places):
        self.places = list(places)

    def unmark(self, notes=True):
        self.marks = [] if notes else [m for m in self.marks if not m.rect]

    def edit_route(self, name, template, steps, typed):
        self.asked.append(("edit_route", name, template, steps, typed))
        return self.form


class FakeBackend:
    """Claude with scripted replies. An item can be text, or an exception to raise."""

    def __init__(self, *replies):
        self.replies = iter(replies)
        self.calls: list[dict] = []
        self.warmed = 0

    def warm(self):
        self.warmed += 1

    def ask(self, prompt, *, tier, new=False, images=(), stop=None):
        self.calls.append({"prompt": prompt, "tier": tier, "new": new, "images": list(images)})
        reply = next(self.replies, None)
        if reply is None:
            raise ClaudeUnavailable("The script has no more replies.")
        if isinstance(reply, Exception):
            raise reply
        return Reply(reply, f"fake-{tier}", 0.01)

    def close(self): ...


_ids = itertools.count(1)


def element(role, name, **kw) -> Element:
    n = next(_ids)
    kw.setdefault("rect", Rect(10, 30 * n, 110, 30 * n + 20))
    kw.setdefault("window", "Untitled - Notepad")
    kw.setdefault("app", "notepad.exe")
    return Element(role, name, handle=n, **kw)
