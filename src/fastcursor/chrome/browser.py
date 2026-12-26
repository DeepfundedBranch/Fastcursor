"""The `Browser` surface: reads and controls the pages of the dedicated Chrome."""

from __future__ import annotations

import base64
import json
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from websockets.exceptions import WebSocketException

from .. import locate
from ..errors import ActionFailed, Blocked, Stopped
from ..interfaces import PICTURE_SIDE
from ..keys import normal
from ..model import CHROME, Element, Rect, Target
from . import keymap, launch
from .cdp import CALL_LIMIT_S, Connection, ProtocolError

NAVIGATE_LIMIT_S = 15.0
FRAME_LIMIT_S = 0.5
OPEN_LIMIT_S = 0.5  # a window that the popup blocker stops never comes, and neither does a mailto: page
CATCH_UP_S = 2.0
_WORLD = "fastcursor"
# The timer is for a page that does not draw. It still shows that the page is not busy any more.
_NEXT_PICTURE = """new Promise(done => {
    requestAnimationFrame(() => requestAnimationFrame(() => done()));
    setTimeout(done, 500);
})"""
_PAGE_JS = Path(__file__).with_name("page.js").read_text(encoding="utf-8")
_TABS = [{"type": "page"}]
_FRAMES = [{"type": "iframe"}]
_DATA = ("XHR", "Fetch", "Document")  # what a page waits for; not images, media, beacons or open streams
_BUTTONS = {"left": 1, "right": 2, "middle": 4}

type Stop = Callable[[], bool] | None


class PageGone(ActionFailed):
    """The document was replaced while it was read."""


class DialogOpen(ActionFailed):
    """A JavaScript dialog blocks the page."""

    def __init__(self, dialog: dict):
        super().__init__(f'The page shows a dialog: "{dialog["message"]}". Click OK or Cancel first.')


@dataclass(eq=False, slots=True)
class Tab:
    id: str
    session: str
    url: str = ""
    opener: str = ""
    world: World = field(init=False)
    frames: dict[tuple[World, int], World] = field(default_factory=dict)  # by <iframe>: iframes from other sites
    sessions: dict[str, str] = field(default_factory=dict)  # frame ID -> session, for frames with their own process
    new: bool = False  # not known yet whether it is in front
    opening_until: float = 0  # the page asked for a window or a document, and Chrome has not reacted yet
    dialog: dict | None = None
    navigating: float = 0  # when the navigation started that has not arrived yet
    ready: bool = True  # DOMContentLoaded
    loaders: set[str] = field(default_factory=set)  # documents that arrived since navigate() began
    focus: bool = False  # the page is told that it has the focus
    watched: bool = False  # Chrome reports the requests of the page
    requests: dict[str, Request] = field(default_factory=dict)  # that still run
    crashed: bool = False
    closed: bool = False


class Request(NamedTuple):
    frame: str
    loader: str
    started: float  # time.monotonic()


@dataclass(eq=False, slots=True)
class World:
    """page.js in one document: a page, or an iframe from another site."""

    tab: Tab
    session: str
    frame: str
    context: Future
    owner: tuple[World, int] | None = None  # where the <iframe> is


class Place(NamedTuple):
    """Where a world is in the viewport."""

    dx: int
    dy: int
    clip: list[float] | None  # the visible part, in coordinates of the world; None means all of it
    dialog: str  # text of the dialog around the <iframe>


class Chrome:
    """Runs on a profile of its own, because Chrome 136 and later refuse remote control of the default profile."""

    name = CHROME

    def __init__(self, profile_dir: Path, chrome_path: str = "", extra_args: Sequence[str] = ()):
        self._profile, self._path, self._args = Path(profile_dir), chrome_path, extra_args
        self._cdp: Connection | None = None
        self._process: subprocess.Popen | None = None
        self._pid = 0
        self._tabs: dict[str, Tab] = {}  # by session, in the order of the tab strip
        self._active: Tab | None = None
        self._started = False  # the tabs that were open at the start are known
        self._marked = float("inf")  # time of the last mark()
        self._watching = False  # loading() is in use
        self._connecting = threading.RLock()  # the app looks for a running Chrome in the background

    # ---- connection

    def start(self) -> None:
        with self._connecting:
            if self.connect_running():
                return
            self._process, address = launch.launch(self._path, self._profile, self._args)
            if not self._connect(address):
                raise ActionFailed("Chrome started, but does not accept the connection.")

    def connect_running(self) -> bool:
        """Connect when the dedicated Chrome runs. Never launches it."""
        if self.running():
            return True
        with self._connecting:
            if self.running():
                return True
            address = launch.endpoint(self._profile)
            return bool(address) and self._connect(address)

    def _connect(self, address: tuple[int, str]) -> bool:
        self._tabs, self._active, self._started = {}, None, False
        try:
            self._cdp = Connection(*address, self._on_event, self._on_idle)
        except (OSError, WebSocketException):  # nothing listens, or another program took the port
            return False
        self._cdp.call(
            "Target.setAutoAttach",
            {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True, "filter": _TABS},
        )
        processes = self._cdp.call("SystemInfo.getProcessInfo")["processInfo"]
        self._pid = next((p["id"] for p in processes if p["type"] == "browser"), 0)
        self._cdp.wait(lambda: self._active, 1)
        self._started = True
        return True

    def running(self) -> bool:
        return self._cdp is not None and self._cdp.alive

    def pid(self) -> int:
        return self._pid if self.running() else 0

    def close(self) -> None:
        if self._cdp:
            self._cdp.close()

    def quit(self) -> None:
        """Close Chrome itself."""
        if self.connect_running():
            self._cdp.send("Browser.close")
            self._cdp.wait(lambda: not self._cdp.alive, 10)
            self.close()
        if self._process:
            try:
                self._process.wait(10)
            except subprocess.TimeoutExpired:
                self._process.kill()
            self._process = None

    # ---- events, in the reader thread: they must not wait for answers

    def _on_event(self, session: str, method: str, params: dict) -> None:
        if method == "Target.attachedToTarget":
            self._attached(session, params["sessionId"], params["targetInfo"])
            return
        if method == "Target.detachedFromTarget":
            gone = params["sessionId"]
            tab = self._tabs.pop(gone, None)
            if tab and tab.session != gone:
                tab.sessions = {frame: other for frame, other in tab.sessions.items() if other != gone}
            elif tab:
                tab.closed = True
                if tab is self._active:
                    # Another tab reports that it came to the front, but not when its window was visible all the time.
                    self._active = self._by_id(tab.opener)
            return
        if not (tab := self._tabs.get(session)):
            return
        main = session == tab.session
        match method:
            case "Page.frameRequestedNavigation" if main and params["frameId"] == tab.world.frame:
                if params["disposition"] == "currentTab":
                    tab.opening_until = time.monotonic() + OPEN_LIMIT_S
            case "Page.frameStartedNavigating" if main and params["frameId"] == tab.world.frame:
                tab.opening_until = 0
                same = params["navigationType"] in ("sameDocument", "historySameDocument")
                tab.navigating = 0 if same else time.monotonic()
            case "Page.frameStoppedLoading" if main and params["frameId"] == tab.world.frame:
                tab.navigating = 0
            case "Page.frameNavigated":
                frame = params["frame"]
                top = not frame.get("parentId")
                self._forget(tab, lambda r: (top or r.frame == frame["id"]) and r.loader != frame["loaderId"])
                if main and top:
                    tab.navigating, tab.crashed = 0, False
                    tab.ready = params.get("type") == "BackForwardCacheRestore"
                    tab.loaders.add(frame["loaderId"])
                    tab.url = frame["url"] + frame.get("urlFragment", "")
                    self._new_world(tab, frame["id"])
                else:
                    tab.frames = {key: w for key, w in tab.frames.items() if w.frame != frame["id"]}
            case "Page.frameDetached":
                self._forget(tab, lambda r: r.frame == params["frameId"])
            case "Network.requestWillBeSent" if params.get("type") in _DATA:
                # A redirect repeats the event. It must not make an old request new.
                if "redirectResponse" not in params:
                    request = Request(params.get("frameId", ""), params["loaderId"], time.monotonic())
                    tab.requests[params["requestId"]] = request
            case "Network.loadingFinished" | "Network.loadingFailed":
                tab.requests.pop(params["requestId"], None)
            case "Page.navigatedWithinDocument" if main and params["frameId"] == tab.world.frame:
                tab.url = params["url"]
            case "Page.domContentEventFired" if main:
                tab.ready = True
            case "Page.windowOpen":
                tab.opening_until = time.monotonic() + OPEN_LIMIT_S
            case "Page.javascriptDialogOpening":
                message = params["message"] or "Leave this page? Changes you made may not be saved."
                tab.dialog = {"message": message, "type": params["type"], "text": params.get("defaultPrompt", "")}
                if tab.new:  # it cannot answer now, and Chrome shows the tab together with its dialog
                    tab.new = False
                    self._activate(tab)
            case "Page.javascriptDialogClosed":
                tab.dialog = None
            case "Inspector.targetCrashed" if main:
                tab.crashed, tab.navigating, tab.new = True, 0, False

    def _attached(self, parent: str, session: str, info: dict) -> None:
        if info["type"] == "iframe":
            if tab := self._tabs.get(parent):
                tab.sessions[info["targetId"]] = session
                self._tabs[session] = tab
                self._prepare(session)
            return
        if info.get("subtype"):  # a prerendered page is not a tab yet
            return
        for tab in self._tabs.values():
            tab.opening_until = 0
        tab = Tab(info["targetId"], session, info["url"], info.get("openerId", ""), new=self._started)
        self._tabs[session] = tab
        self._watch_requests(tab, tab.new)
        self._prepare(session)
        self._cdp.send("Inspector.enable", session=session)
        self._new_world(tab, tab.id)

    def _prepare(self, session: str) -> None:
        self._cdp.send("Page.enable", session=session)
        self._install(session)
        attach = {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True, "filter": _FRAMES}
        self._cdp.send("Target.setAutoAttach", attach, session)
        # A window that a script opened waits for this, although waitForDebuggerOnStart is false.
        self._cdp.send("Runtime.runIfWaitingForDebugger", session=session)

    def _install(self, session: str) -> None:
        """Run page.js in the documents that are there, and in every new one before its own scripts."""
        script = {"source": _PAGE_JS, "worldName": _WORLD, "runImmediately": True}
        self._cdp.send("Page.addScriptToEvaluateOnNewDocument", script, session)

    def _context(self, session: str, frame: str) -> Future:
        return self._cdp.send("Page.createIsolatedWorld", {"frameId": frame, "worldName": _WORLD}, session)

    def _new_world(self, tab: Tab, frame: str) -> None:
        world = tab.world = World(tab, tab.session, frame, self._context(tab.session, frame))
        tab.frames = {}
        world.context.add_done_callback(lambda _: self._watch_front(world, now=tab.new or not self._started))

    def _watch_front(self, world: World, now: bool) -> None:
        """Keep one call open that the page answers when its tab comes to the front. This needs no polling
        and no Runtime.enable, which slows pages down and which some sites take for a bot."""
        tab = world.tab
        if world.context.exception() or tab.world is not world:
            return
        params = {
            "expression": f"fc.front({json.dumps(now)})",
            "contextId": world.context.result()["executionContextId"],
            "awaitPromise": True,
            "returnByValue": True,
        }

        def arrived(answer: Future) -> None:
            if answer.exception() or tab.world is not world:
                return
            state = answer.result()["result"]["value"]
            if state["focus"] or state["focus"] is False and (self._started or not self._active):  # None: hidden
                self._activate(tab)
            if now:  # the events of a new tab can start too late for its first document
                tab.url, tab.ready, tab.new = state["url"], state["ready"], False
            self._watch_front(world, now=False)

        self._cdp.send("Runtime.evaluate", params, world.session).add_done_callback(arrived)

    def _activate(self, tab: Tab) -> None:
        if tab is not self._active and not tab.closed:
            if self._active:
                self._set_focus(self._active, False)
            self._active = tab

    def _set_focus(self, tab: Tab, on: bool) -> None:
        """Without this, a page in a window that is not in front gets no focus events and no fast timers."""
        if tab.focus != on:
            tab.focus = on
            self._cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": on}, tab.session)
        self._watch_requests(tab, on)

    def _watch_requests(self, tab: Tab, on: bool) -> None:
        on = on and self._watching
        if tab.watched != on:
            tab.watched, tab.requests = on, {}
            options = {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0} if on else {}
            self._cdp.send("Network.enable" if on else "Network.disable", options, tab.session)

    @staticmethod
    def _forget(tab: Tab, gone: Callable[[Request], bool]) -> None:
        """Requests of a document that went away can end without an event."""
        tab.requests = {number: r for number, r in tab.requests.items() if not gone(r)}

    def _on_idle(self) -> None:
        """Let the pages see again when the user is elsewhere, for example for notifications, and stop watching."""
        self._watching = False
        for tab in list(self._tabs.values()):
            self._set_focus(tab, False)

    # ---- the active page

    def _tab(self) -> Tab:
        if not self.connect_running():
            raise ActionFailed("Chrome is not running.")
        if not self._active:
            self._cdp.wait(lambda: self._active or not self._tabs, 0.5)
        if not self._active:
            if tabs := list(self._tabs.values()):
                self._activate(tabs[-1])
            else:
                self._open_tab("about:blank")
        return self._active

    def _by_id(self, target: str) -> Tab | None:
        return next((tab for tab in list(self._tabs.values()) if tab.id == target), None)

    def _open_tab(self, url: str) -> None:
        new = self._cdp.call("Target.createTarget", {"url": url})["targetId"]
        self._bring_to_front(new)

    def _bring_to_front(self, target: str) -> None:
        """The tab is in front already, or will be in a moment. Its own report can come too late for the next step."""
        if not self._cdp.wait(lambda: self._by_id(target), CALL_LIMIT_S):
            raise ActionFailed("Chrome did not show the tab.")
        self._activate(self._by_id(target))

    def _answer(self, tab: Tab, future: Future, limit: float = CALL_LIMIT_S, stop: Stop = None) -> dict:
        """Wait for an answer of the active page. A dialog, a crash or a closed tab means that there will be none.
        A tab that is not in front any more has slow timers and does not matter."""
        self._cdp.wait(lambda: future.done() or tab.dialog or tab.crashed or tab is not self._active, limit, stop)
        if future.done():
            return future.result()
        if tab.dialog:
            raise DialogOpen(tab.dialog)
        if tab.crashed:
            raise ActionFailed("This tab crashed. Reload it with F5.")
        if tab is not self._active:
            raise PageGone("The tab was closed, or another one came to the front.")
        raise ActionFailed("The page does not respond.")

    def _run(self, world: World, script: str, limit: float = CALL_LIMIT_S, stop: Stop = None, **options) -> dict:
        """Runtime.evaluate in the world of page.js."""
        tab = world.tab
        try:
            context = self._answer(tab, world.context, limit, stop)["executionContextId"]
            params = {"expression": script, "contextId": context, "returnByValue": True, "userGesture": True} | options
            answer = self._answer(tab, self._cdp.send("Runtime.evaluate", params, world.session), limit, stop)
        except ProtocolError as e:  # every reason means the same: this context does not exist any more
            tab.frames.pop(world.owner, None)
            raise PageGone("The page changed while it was read.") from e
        if details := answer.get("exceptionDetails"):
            raise ActionFailed(f"page.js: {details.get('exception', details).get('description', details['text'])}")
        return answer["result"]

    def _ask(self, world: World, script: str) -> Any:
        """The value of an expression. {error: ...} and {blocked: ...} from page.js become exceptions."""
        value = self._run(world, script).get("value")
        if isinstance(value, dict):
            if "blocked" in value:
                raise Blocked(value["blocked"])
            if "error" in value:
                raise ActionFailed(value["error"])
        return value

    def _read[T](self, read: Callable[[World], T]) -> T:
        """Read the active page. Try again when a navigation replaces it in the middle."""
        end = time.monotonic() + CALL_LIMIT_S
        while True:
            world = self._tab().world
            try:
                return read(world)
            except PageGone:
                if time.monotonic() > end:
                    raise
                self._next_world(world)

    def _next_world(self, world: World) -> None:
        """After PageGone: wait for the document that replaces this one."""
        tab = world.tab
        if self._cdp.wait(lambda: tab.world is not world or tab is not self._active, 0.3):
            return
        try:  # a page that was prerendered before we connected takes over without an event
            tree = self._answer(tab, self._cdp.send("Page.getFrameTree", session=tab.session))
        except ProtocolError as e:
            raise ActionFailed(f"Chrome lost the page: {e}") from e
        frame = tree["frameTree"]["frame"]
        tab.url = frame["url"] + frame.get("urlFragment", "")
        tab.navigating, tab.ready = 0, True
        self._install(tab.session)
        self._new_world(tab, frame["id"])

    # ---- reading

    def url(self) -> str:
        return self._tab().url

    def title(self) -> str:
        tab = self._tab()
        return self._cdp.call("Target.getTargetInfo", {"targetId": tab.id})["targetInfo"]["title"]

    def elements(self) -> list[Element]:
        tab = self._tab()
        return self._dialog_elements(tab) if tab.dialog else self._read(self._scan)

    def _scan(self, world: World, everything: bool = False) -> list[Element]:
        place = self._place(world)
        limit = FRAME_LIMIT_S if world.owner else CALL_LIMIT_S
        page = self._run(world, f"fc.scan({json.dumps(everything)}, {json.dumps(place.clip)})", limit)["value"]
        elements = [self._element(world, row, page["title"], place) for row in page["rows"]]
        for number, index in reversed(page["frames"]):
            try:
                inner = self._scan(self._inner_world(world, number), everything)
            except ActionFailed:  # an iframe that loads right now, or hangs, must not hide the page around it
                world.tab.frames.pop((world, number), None)
                continue
            elements[index:index] = inner
        return elements

    def _element(self, world: World, row: list, title: str, place: Place | None = None) -> Element:
        number, role, name, dom_id, (left, top, right, bottom), enabled, focused, password, value, submits, dialog = row
        dx, dy, _, around = place or self._place(world)
        return Element(
            role=role,
            name=name,
            automation_id=dom_id,
            window=title,
            app="chrome.exe",
            surface=CHROME,
            rect=Rect(left + dx, top + dy, right + dx, bottom + dy),
            enabled=enabled,
            focused=focused,
            password=password,
            value=value,
            submits=submits,
            dialog=dialog or around,
            handle=(world, number),
        )

    def _place(self, world: World) -> Place:
        if not world.owner:
            return Place(0, 0, None, "")
        parent, number = world.owner
        outer = self._place(parent)
        found = self._run(parent, f"fc.frame({number}, {json.dumps(outer.clip)})")["value"]
        if not found:
            raise PageGone("The frame is no longer on the page.")
        x, y, clip, dialog = found
        return Place(round(outer.dx + x), round(outer.dy + y), clip, dialog or outer.dialog)

    def _inner_world(self, parent: World, number: int) -> World:
        """The world of an iframe from another site."""
        tab = parent.tab
        if world := tab.frames.get((parent, number)):
            return world
        try:
            node = self._run(parent, f"fc.nodeOf({number})", returnByValue=False)
            if "objectId" not in node:
                raise PageGone("The frame is no longer on the page.")
            described = self._cdp.send("DOM.describeNode", {"objectId": node["objectId"]}, parent.session)
            frame = self._answer(tab, described)["node"]["frameId"]
        except ProtocolError as e:
            raise PageGone("The frame is no longer on the page.") from e
        session = tab.sessions.get(frame, parent.session)
        world = World(tab, session, frame, self._context(session, frame), (parent, number))
        tab.frames[parent, number] = world
        return world

    def _dialog_elements(self, tab: Tab) -> list[Element]:
        dialog = tab.dialog
        kind, text = dialog["type"], " ".join(dialog["message"].split())[:300]
        parts = [("dialog", dialog["message"], "")]
        if kind == "prompt":
            parts.append(("edit", "Answer", dialog["text"]))
        parts += [("button", "OK", "")] + ([("button", "Cancel", "")] if kind != "alert" else [])
        return [
            Element(role, name, app="chrome.exe", surface=CHROME, value=value, dialog=text, handle=(dialog, name))
            for role, name, value in parts
        ]

    def find(self, target: Target) -> Element | None:
        tab = self._tab()
        if tab.dialog:
            return locate.best(target, self._dialog_elements(tab))
        return self._read(lambda world: self._find(world, target))

    def _find(self, world: World, target: Target) -> Element | None:
        if found := locate.best(target, self._scan(world)):
            return found
        found = locate.best(target, self._scan(world, everything=True))
        if not found:
            return None
        world, number = found.handle
        self._run(world, f"fc.reveal({number})")
        row = self._run(world, f"fc.reachable({number}, {json.dumps(self._place(world).clip)})").get("value")
        return self._element(world, row, found.window) if row else None

    def refresh(self, element: Element) -> Element | None:
        world, number = element.handle
        tab = self._tab()
        if isinstance(world, dict):
            return element if world is tab.dialog else None
        if not self._valid(world, tab):
            return None
        try:
            row = self._run(world, f"fc.refresh({number})").get("value")
            return self._element(world, row, element.window) if row else None
        except PageGone:
            return None

    def _valid(self, world: World, tab: Tab) -> bool:
        """Numbers of contexts and nodes repeat in other documents, so the world must be the current one."""
        return world is (tab.frames.get(world.owner) if world.owner else tab.world)

    def _world(self, element: Element) -> tuple[World, int]:
        world, number = element.handle
        if not self._valid(world, self._tab()):
            raise ActionFailed(f'"{element.name}" is no longer on the page.')
        return world, number

    def focused(self) -> Element | None:
        if self._tab().dialog:
            return None
        return self._read(self._focused)

    def _focused(self, world: World) -> Element | None:
        found = self._run(world, "fc.focused()").get("value")
        if not found:
            return None
        if "frame" in found:
            return self._focused(self._inner_world(world, found["frame"]))
        return self._element(world, found["row"], found["title"])

    def size(self) -> tuple[float, float]:
        width, height = self._read(lambda world: self._run(world, "[innerWidth, innerHeight]")["value"])
        return width, height

    def catch_up(self, stop: Stop = None) -> None:
        """Chrome gives the movements of the mouse to a page right before the page draws its next picture."""
        self._run(self._tab().world, _NEXT_PICTURE, CATCH_UP_S, stop, awaitPromise=True)

    def element_at(self, x: int, y: int) -> Element | None:
        """Exact when all monitors have the same scaling. Otherwise Chrome's own coordinates have small gaps."""
        if self._tab().dialog:
            return None

        def read(world: World) -> Element | None:
            found = self._run(world, f"fc.at({x}, {y})").get("value")
            return self._element(world, found["row"], found["title"]) if found else None

        return self._read(read)

    def screenshot(self, max_side: int = PICTURE_SIDE) -> bytes:
        tab = self._tab()
        x, y, width, height, ratio = self._read(
            lambda world: self._run(world, "[scrollX, scrollY, innerWidth, innerHeight, devicePixelRatio]")["value"]
        )
        scale = min(1, max_side / (max(width, height) * ratio))
        params = {
            "format": "jpeg",
            "quality": 75,
            "optimizeForSpeed": True,
            "clip": {"x": x, "y": y, "width": width, "height": height, "scale": scale},
        }
        return base64.b64decode(
            self._answer(tab, self._cdp.send("Page.captureScreenshot", params, tab.session))["data"]
        )

    # ---- acting

    def click(self, element: Element, button: str = "left", count: int = 1) -> str:
        if isinstance(element.handle[0], dict):
            return self._answer_dialog(element)
        world, number = self._world(element)
        point, found = self._aim(world, number)
        if point:
            return self._mouse(world.tab, *point, button, count)
        if not found["around"] or button != "left":
            raise ActionFailed(_covered(element, found))
        self._set_focus(world.tab, True)
        for _ in range(count):
            self._run(world, f"fc.press({number})")
        return "js_click"

    def _aim(self, world: World, number: int) -> tuple[tuple[float, float] | None, dict]:
        """A point of the viewport where a click hits the element, None when there is none. And what page.js said."""
        for _ in range(2):
            place = self._place(world)
            found = self._ask(world, f"fc.target({number}, {json.dumps(place.clip)})")
            if "point" in found:
                x, y = found["point"]
                return (x + place.dx, y + place.dy), found
            self._run(world, f"fc.reveal({number})")
        return None, found

    def place(
        self, element: Element, hold: bool = False, level: float | None = None
    ) -> tuple[float, float, float, float] | None:
        if isinstance(element.handle[0], dict):
            return None
        world, number = self._world(element)
        point, found = self._aim(world, number)
        if not point:
            raise ActionFailed(_covered(element, found))
        if element.role == "slider" and (hold or level is not None):
            x, y = self._ask(world, f"fc.knob({number}, {json.dumps(level)})")["point"]
            place = self._place(world)
            point = x + place.dx, y + place.dy
        width, height = self._read(lambda top: self._run(top, "[innerWidth, innerHeight]")["value"])
        return *point, width, height

    def click_point(self, point: tuple[float, float], button: str = "left", count: int = 1) -> str:
        width, height = self.size()
        return self._mouse(self._tab(), point[0] * width, point[1] * height, button, count)

    def _mouse(self, tab: Tab, x: float, y: float, button: str, count: int) -> str:
        self._set_focus(tab, True)
        at = {"x": x, "y": y}
        events = [at | {"type": "mouseMoved"}]
        for number in range(1, count + 1):
            press = at | {"button": button, "clickCount": number}
            events += [
                press | {"type": "mousePressed", "buttons": _BUTTONS[button]},
                press | {"type": "mouseReleased", "buttons": 0},
            ]
        return self._input(tab, [("Input.dispatchMouseEvent", event) for event in events])

    def _input(self, tab: Tab, calls: list[tuple[str, dict]]) -> str:
        """Send input events in one go. They worked when the page answered, showed a dialog, or went away."""
        futures = [self._cdp.send(method, params, tab.session) for method, params in calls]
        for future in futures:
            try:
                self._answer(tab, future)
            except (DialogOpen, PageGone):
                break
            except ProtocolError as e:
                if not tab.closed and not tab.navigating:
                    raise ActionFailed(f"Chrome refused the input: {e}") from e
        return "cdp"

    def _answer_dialog(self, element: Element) -> str:
        tab = self._tab()
        dialog, part = element.handle
        if dialog is not tab.dialog:
            raise ActionFailed("The dialog is no longer open.")
        if part not in ("OK", "Cancel"):
            raise ActionFailed("Click OK or Cancel.")
        answer = {"accept": part == "OK", "promptText": dialog["text"]}
        self._cdp.call("Page.handleJavaScriptDialog", answer, tab.session)
        self._cdp.wait(lambda: tab.dialog is not dialog, CALL_LIMIT_S)
        return "cdp"

    def type_text(self, text: str, element: Element | None = None, replace: bool = False) -> str:
        tab = self._tab()
        if tab.dialog:
            if not element or element.handle != (tab.dialog, "Answer"):
                raise DialogOpen(tab.dialog)
            tab.dialog["text"] = text if replace else tab.dialog["text"] + text
            return "cdp"
        world, number = self._world(element) if element else (tab.world, 0)
        self._set_focus(tab, True)
        while "frame" in (field := self._ask(world, f"fc.prepare({number}, {json.dumps(text)})")):
            world, number = self._inner_world(world, field["frame"]), 0
        if field.get("done"):
            return "set_value"
        calls = []
        if replace and field["filled"]:
            calls += self._keys("ctrl+a") + ([] if text else self._keys("backspace"))
        elif field["filled"] and field["fresh"]:
            calls += self._keys("ctrl+end")
        if text:
            calls.append(("Input.insertText", {"text": text}))
        return self._input(tab, calls)

    @staticmethod
    def _keys(keys: str) -> list[tuple[str, dict]]:
        return [("Input.dispatchKeyEvent", event) for event in keymap.events(keys)]

    def press(self, keys: str) -> str | None:
        keys = normal(keys)
        tab = self._tab()
        if tab.dialog:
            if keys == "esc":  # Enter would accept a question that nobody read
                return self._answer_dialog(self._dialog_elements(tab)[-1])
            raise DialogOpen(tab.dialog)
        if self._browser_key(tab, keys):
            return "cdp"
        if not keymap.for_page(keys):
            return None
        self._set_focus(tab, True)
        if keymap.inserts_text(keys) and (field := self._read(self._focused)) and field.password:
            raise Blocked("This is a password field.")
        return self._input(tab, self._keys(keys))

    def _browser_key(self, tab: Tab, keys: str) -> bool:
        """Shortcuts of the browser window that DevTools has a call for."""
        match keys:
            case "ctrl+t":
                self._open_tab("chrome://newtab/")
            case "ctrl+w" | "ctrl+f4":
                self._cdp.call("Target.closeTarget", {"targetId": tab.id})
                self._cdp.wait(lambda: tab.closed or tab.dialog or not self._cdp.alive, CALL_LIMIT_S)
            case "ctrl+tab" | "ctrl+pagedown":
                self._switch_tab(tab, 1)
            case "ctrl+shift+tab" | "ctrl+pageup":
                self._switch_tab(tab, -1)
            case "f5" | "ctrl+r":
                self._reload(tab, False)
            case "ctrl+shift+r" | "ctrl+f5" | "shift+f5":
                self._reload(tab, True)
            case "alt+left":
                self._history(tab, -1)
            case "alt+right":
                self._history(tab, 1)
            case _ if keys.startswith("ctrl+") and keys[5:] in tuple("123456789"):
                tabs = self._strip(tab)
                number = int(keys[5:])
                if number == 9 or number <= len(tabs):
                    self._show(tabs[-1 if number == 9 else number - 1])
            case _:
                return False
        return True

    def _strip(self, tab: Tab) -> list[Tab]:
        """The tabs of this window. Chrome does not tell their order, so it is the order they were opened in,
        with a tab that a page opened next to that page. A tab that was dragged is in the wrong place."""
        ordered: list[Tab] = []
        for other in list(self._tabs.values()):
            if other in ordered:  # an iframe with its own session
                continue
            place = next((i for i, t in enumerate(ordered) if t.id == other.opener), None)
            if place is None:
                ordered.append(other)
                continue
            while place + 1 < len(ordered) and ordered[place + 1].opener == other.opener:
                place += 1
            ordered.insert(place + 1, other)
        windows = [self._cdp.send("Browser.getWindowForTarget", {"targetId": t.id}) for t in ordered]
        self._cdp.wait(lambda: all(w.done() for w in windows), CALL_LIMIT_S)
        ids = {t.id: w.result()["windowId"] for t, w in zip(ordered, windows, strict=True) if not w.exception(0)}
        return [t for t in ordered if ids.get(t.id) == ids.get(tab.id)]

    def _switch_tab(self, tab: Tab, step: int) -> None:
        tabs = self._strip(tab)
        self._show(tabs[(tabs.index(tab) + step) % len(tabs)])

    def _show(self, tab: Tab) -> None:
        self._cdp.call("Target.activateTarget", {"targetId": tab.id})
        self._bring_to_front(tab.id)

    def _reload(self, tab: Tab, ignore_cache: bool) -> None:
        self._cdp.call("Page.reload", {"ignoreCache": ignore_cache}, tab.session)

    def _history(self, tab: Tab, step: int) -> None:
        history = self._cdp.call("Page.getNavigationHistory", session=tab.session)
        index = history["currentIndex"] + step
        if not 0 <= index < len(history["entries"]):
            raise ActionFailed(f"There is no {'next' if step > 0 else 'previous'} page.")
        self._cdp.call("Page.navigateToHistoryEntry", {"entryId": history["entries"][index]["id"]}, tab.session)

    def scroll(self, direction: str, amount: int, element: Element | None = None) -> str:
        world, number = self._world(element) if element else (self._tab().world, 0)
        dx, dy = {"up": (0, -100), "down": (0, 100), "left": (-100, 0), "right": (100, 0)}[direction]
        moved = self._run(world, f"fc.scroll({number}, {dx * amount}, {dy * amount})")["value"]
        return "cdp" if moved else "at_end"

    def navigate(self, url: str, stop: Stop = None) -> str:
        if urlsplit(url).scheme.lower() not in ("http", "https"):
            raise Blocked(f"Only http and https addresses can be opened, not {url!r}.")
        tab = self._tab()
        end = time.monotonic() + NAVIGATE_LIMIT_S
        tab.loaders = set()
        tab.crashed = False  # a new document gets a new process
        future = self._cdp.send("Page.navigate", {"url": url}, tab.session)
        try:
            answer = self._answer(tab, future, NAVIGATE_LIMIT_S, stop)
            if answer.get("isDownload"):
                return "download"
            if error := answer.get("errorText"):
                raise ActionFailed(f"{url} did not open: {error}")
            if not (loader := answer.get("loaderId")):  # only the #fragment changed
                tab.url = url
                return "cdp"
            arrived = lambda: tab.dialog or tab.closed or tab.ready and loader in tab.loaders  # noqa: E731
            if not self._cdp.wait(arrived, end - time.monotonic(), stop):
                raise ActionFailed(f"{url} did not load within {NAVIGATE_LIMIT_S:.0f} s.")
        except Stopped:
            stopped = self._cdp.send("Page.stopLoading", session=tab.session)
            self._cdp.wait(stopped.done, 0.2)  # else the page could still open afterwards
            raise
        return "cdp"

    # ---- waiting for the page

    def loading(self) -> bool:
        """True while the active page waits for data or a document that it asked for since mark(). Never blocks.
        False for work that starts later, for example a search that waits until the user stops typing.

        To watch requests delays a page that loads hundreds of files by 50 to 100 ms. So it starts with the first
        call, which does not know older requests, and ends after an idle minute. Call this before mark() too."""
        tab = self._active
        if not self.running() or not tab:
            return False
        if not self._watching:
            self._watching = True
            self._watch_requests(tab, True)
        if tab.dialog or tab.crashed:
            return False
        # A new tab is not active before its first document arrives, and that request has no event of its own.
        started = [t.navigating for t in list(self._tabs.values()) if t is tab or t.new]
        started += [request.started for request in list(tab.requests.values())]
        return max(started, default=0) > self._marked

    def mark(self) -> None:
        self._marked = time.monotonic()
        tab = self._active
        if not self.running() or not tab or tab.dialog or not tab.world.context.done():
            return  # a document that is not there yet counts from its start
        self._set_focus(tab, True)
        if not tab.world.context.exception():
            params = {"expression": "fc.mark()", "contextId": tab.world.context.result()["executionContextId"]}
            self._cdp.send("Runtime.evaluate", params, tab.world.session)

    def settle(self, quiet_ms: int = 50, limit_ms: int = 2000, stop: Stop = None) -> bool:
        """A dialog, and a Chrome that was closed by the action, count as settled."""
        end = time.monotonic() + limit_ms / 1000
        while (left := end - time.monotonic()) > 0:
            if not self.running():
                return True
            tab = self._tab()
            if not self._cdp.wait(lambda t=tab: not self._busy(t), left, stop):
                return False
            if tab.dialog or tab.crashed:
                return True
            if tab is not self._active:
                continue
            world = tab.world
            try:
                left = max(0.0, end - time.monotonic())
                script = f"fc.quiet({quiet_ms}, {left * 1000})"
                quiet = self._run(world, script, left + 0.5, stop, awaitPromise=True)["value"]
            except DialogOpen:
                return True
            except PageGone:
                self._next_world(world)
                continue
            if not quiet:
                return False
            if tab is self._active and tab.world is world and not self._busy(tab):
                return True
        return False

    def _busy(self, tab: Tab) -> bool:
        """A document or a new tab is on its way."""
        if tab.dialog or tab.crashed or tab.closed:
            return False
        opening = time.monotonic() < tab.opening_until or any(t.new for t in list(self._tabs.values()))
        return opening or tab.navigating > 0 or not tab.ready


def _covered(element: Element, found: dict) -> str:
    return f'"{element.name}" is covered by "{found["by"]}".'
