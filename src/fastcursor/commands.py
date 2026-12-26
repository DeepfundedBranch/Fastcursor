"""Built-in commands. They need no route file and no Claude, so they start at once."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from rapidfuzz import fuzz

from . import keys, locate
from .interfaces import Browser, Desktop
from .model import AppEntry, Element, Step, Target, WindowInfo, drag_level, drag_way


@dataclass(frozen=True, slots=True)
class Direct:
    label: str  # also a command: the command box offers it as a suggestion
    steps: list[Step]


_SHORTCUTS = {
    "copy": "ctrl+c",
    "paste": "ctrl+v",
    "cut": "ctrl+x",
    "undo": "ctrl+z",
    "redo": "ctrl+y",
    "save": "ctrl+s",
    "select all": "ctrl+a",
    "find": "ctrl+f",
    "new tab|open new tab": "ctrl+t",
    "close tab": "ctrl+w",
    "reopen tab|reopen closed tab": "ctrl+shift+t",
    "next tab": "ctrl+tab",
    "previous tab": "ctrl+shift+tab",
    "back|go back": "alt+left",
    "forward|go forward": "alt+right",
    "refresh|reload|refresh page|reload page": "f5",
    "new window|open new window": "ctrl+n",
    "zoom in": "ctrl++",
    "zoom out": "ctrl+-",
    "reset zoom|normal zoom": "ctrl+0",
    "magnifier|open magnifier|start magnifier|turn on magnifier": "win++",
    "close magnifier|stop magnifier|turn off magnifier": "win+esc",
    "show desktop": "win+d",
    "mute|unmute": "volumemute",
    "play/pause|play|pause|play pause": "playpause",
    "next track|next song": "nexttrack",
    "previous track|previous song": "prevtrack",
    "task view": "win+tab",
    "screenshot|take screenshot": "shift+win+s",
    "fullscreen|full screen": "f11",
    "scroll to top|go to top": "ctrl+home",
    "scroll to bottom|go to bottom": "ctrl+end",
}
_WINDOW = {
    "minimize|minimize window|minimise|minimise window": "minimize",
    "maximize|maximize window|maximise|maximise window": "maximize",
    "restore window": "restore",
    "close window": "close",
}


def _table(action: str, rows: dict[str, str]) -> dict[str, Direct]:
    """One entry for each spelling. The first spelling is the label."""
    return {
        name: Direct(names.split("|")[0].capitalize(), [Step(action, text=text)])
        for names, text in rows.items()
        for name in names.split("|")
    }


_FIXED = _table("key", _SHORTCUTS) | _table("window", _WINDOW)
# A typo in these verbs is corrected. Not in "press" or "click", which can delete or close something.
_HARMLESS = ("open", "launch", "start", "switch", "focus", "scroll", "volume", "minimize", "maximize")
_FILLER = {"please", "the", "this", "that", "it", "a"}

# Short names that people use for apps whose Start menu name is longer.
_APP_ALIASES = {
    "chrome": "google chrome",
    "edge": "microsoft edge",
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "explorer": "file explorer",
    "cmd": "command prompt",
}
# "open youtube" means the website, unless an app has this name.
_SITES = {
    "youtube": "youtube.com", "gmail": "mail.google.com", "google": "google.com", "google maps": "google.com/maps",
    "github": "github.com", "reddit": "reddit.com", "wikipedia": "wikipedia.org", "twitch": "twitch.tv",
    "netflix": "netflix.com", "chatgpt": "chatgpt.com", "claude": "claude.ai", "twitter": "x.com",
}  # fmt: skip
_STRONG = 82  # fuzz.ratio: one typo in a word of six letters

_DOMAIN = re.compile(r"(?:[\w-]+\.)+([^\W\d_]{2,})((?::\d+)?(?:[/?#]\S*)?)")
# "open report.pdf" means a file, although it looks like a domain.
_FILE_TYPES = frozenset(
    "txt pdf doc docx xls xlsx ppt pptx csv zip rar exe msi bat py js ts json md png jpg jpeg gif mp3 mp4 mov "
    "html htm xml log ini lnk".split()
)

_TYPE = re.compile(r"\s*(?:please\s+)?type\s(.*\S.*)", re.IGNORECASE | re.DOTALL)
# Text that goes on with an instruction: "hello and press enter", "hello into the search box".
_TYPE_MORE = re.compile(
    r"\b(?:and|then)\s+(?:then\s+)?(?:(?:press|hit|click|type|open|scroll|switch\s+to)\s|(?:send|submit|save|search)(?:\s+it)?$)"
    r"|\s(?:in|into)\s+(?:the\s+)?(?:\S+\s+){0,3}(?:box|field|bar|input)$",
    re.IGNORECASE,
)
_ROLE_WORDS = {
    "button": "button", "link": "link", "tab": "tab", "checkbox": "checkbox", "menu item": "menuitem",
    "field": "edit", "box": "edit", "slider": "slider", "file": "listitem", "folder": "listitem",
}  # fmt: skip
_DRAG_LEVEL = re.compile(r"(.+) to (\d{1,3}) ?(?:%|percent)", re.IGNORECASE)
_DRAG_WAY = re.compile(  # "the map left 200", "the map 200 pixels to the left"
    r"(.+?) (?:(\d{1,4}) ?(?:pixels?|px) (?:to the )?(left|right|up|down)"
    r"|(?:to the )?(left|right|up|down)(?: by)? (\d{1,4})(?: ?(?:pixels?|px))?)",
    re.IGNORECASE,
)
_DRAG_TO = re.compile(r" (?:on)?to (?:the )?| into (?:the )?", re.IGNORECASE)
_ROLE = re.compile(rf"(.+) ({'|'.join(_ROLE_WORDS)})", re.IGNORECASE)


def parse(
    command: str, desktop: Desktop, browser: Browser | None = None, check: Callable[[], object] | None = None
) -> Direct | None:
    """The built-in command in the text. None when there is none, or when the text asks for more.

    `check` is called before the screen is read, which only a click and a drag need. It raises when that is not allowed.
    """
    if m := _TYPE.fullmatch(command):
        text = m[1]
        return None if _TYPE_MORE.search(text.rstrip()) else _direct(Step("type", text=text))
    text = re.sub(r"^please | please$", "", " ".join(command.split()), flags=re.IGNORECASE)
    if direct := _find(text, desktop, browser, check):
        return direct
    first, _, rest = text.partition(" ")
    verb = next((v for v in _HARMLESS if locate.typo(v, first.casefold())), None)  # "opne notepad"
    return _find(f"{verb} {rest}".strip(), desktop, browser, check) if verb else None


def _find(text: str, desktop: Desktop, browser: Browser | None, check: Callable[[], object] | None) -> Direct | None:
    if fixed := _FIXED.get(" ".join(w for w in text.casefold().rstrip(".!").split() if w not in _FILLER)):
        return fixed
    for pattern, handler in _PATTERNS:
        if m := pattern.fullmatch(text):
            if check and handler in (_click, _drag):
                check()
            return handler(m, desktop, browser)
    return None


def _direct(step: Step) -> Direct:
    return Direct(step.describe(), [step])


def _open(m: re.Match, desktop: Desktop, browser: Browser | None) -> Direct | None:
    url = _url(m[1])
    # An app such as Battle.net can have the name of a domain. Only its exact name wins over the address.
    if app := find_app(m[1], desktop.apps(), exact=bool(url)):
        return _direct(Step("open_app", text=app))
    return _go_to(m, desktop, browser)


def _go_to(m: re.Match, desktop: Desktop, browser: Browser | None) -> Direct | None:
    url = _url(m[1]) or _url(_SITES.get(m[1].casefold(), ""))
    return _direct(Step("navigate", text=url)) if url else None


def _switch(m: re.Match, desktop: Desktop, browser: Browser | None) -> Direct | None:
    window = _find_window(m[1], desktop.windows())
    return _direct(Step("switch_window", text=window.title or window.app)) if window else None


def _scroll(m: re.Match, desktop: Desktop, browser: Browser | None) -> Direct | None:
    amount = int(m[2] or 5)
    if not 1 <= amount <= 100:
        return None
    label = f"Scroll {m[1].lower()}" + (f" {amount}" if m[2] else "")
    return Direct(label, [Step("scroll", text=m[1].lower(), amount=amount)])


def _repeat(m: re.Match, desktop: Desktop, browser: Browser | None) -> Direct | None:
    """Volume keys and page keys. One volume key press is only 2 points, so the default is 5 presses."""
    kind, direction = m[1].lower(), m[2].lower()
    times = int(m[3] or (5 if kind == "volume" else 1))
    return _press_times(kind + direction, times, f"{kind} {direction}" + (f" {times}" if m[3] else ""))


def _press(m: re.Match, desktop: Desktop, browser: Browser | None) -> Direct | None:
    # "page down" is a key, "ctrl shift t" and "ctrl-shift-t" are shortcuts
    for text in (m[1], m[1].replace(" ", "+"), re.sub("[ -]", "+", m[1])):
        try:
            shortcut = keys.normal(text)
        except ValueError:
            continue
        return _press_times(shortcut, int(m[2] or 1), f"press {shortcut}" + (f" {m[2]} times" if m[2] else ""))
    return None


def _press_times(shortcut: str, times: int, label: str) -> Direct | None:
    if not 1 <= times <= 50:
        return None
    return Direct(label.capitalize(), [Step("key", text=shortcut) for _ in range(times)])


def _click(m: re.Match, desktop: Desktop, browser: Browser | None) -> Direct | None:
    kind, name = (m[1] or "left").lower(), m[2]
    element = _named(name, _enabled(desktop, browser))
    if not element:
        return None
    button = "left" if kind == "double" else kind
    return _direct(Step("click", target=locate.target_for(element), amount=2 if kind == "double" else 1, button=button))


def _drag(m: re.Match, desktop: Desktop, browser: Browser | None) -> Direct | None:
    elements = _enabled(desktop, browser)
    if end := _DRAG_LEVEL.fullmatch(m[1]):
        element = _named(end[1], [e for e in elements if e.role == "slider"])
        level = f"{int(end[2])}%"
        return (
            _direct(Step("drag", locate.target_for(element), level))
            if element and drag_level(level) is not None
            else None
        )
    if end := _DRAG_WAY.fullmatch(m[1]):
        element, way = _named(end[1], elements), f"{(end[3] or end[4]).lower()} {int(end[2] or end[5])}"
        return _direct(Step("drag", locate.target_for(element), way)) if element and drag_way(way) else None
    # A name can hold the word "to" itself.
    for word in _DRAG_TO.finditer(m[1]):
        element, onto = _named(m[1][: word.start()], elements), _named(m[1][word.end() :], elements)
        if element and onto and element is not onto:
            return _direct(Step("drag", locate.target_for(element), onto=locate.target_for(onto)))
    return None


def _enabled(desktop: Desktop, browser: Browser | None) -> list[Element]:
    return [e for e in _active(desktop, browser).elements() if e.enabled]


def _named(name: str, elements: list[Element]) -> Element | None:
    """The one element that the user means, None when there is none or more than one."""
    short = re.sub("^the ", "", name, flags=re.IGNORECASE)
    targets = [Target(name=name), Target(name=short)]
    if role := _ROLE.fullmatch(short):
        targets.append(Target(name=role[1], role=_ROLE_WORDS[role[2].lower()]))
    for target in targets:
        scores = [(s, e) for e in elements if (s := locate.score(target, e))]
        if scores:
            top = max(s for s, _ in scores)
            fits = [e for s, e in scores if s == top]
            # An exact name wins over similar names. A name with a typo must have no similar name next to it.
            if len(fits) > 1 or (top < locate.EXACT and len(_similar_names(target.name, elements)) > 1):
                return None
            return fits[0]
    return None


def _similar_names(name: str, elements: list[Element]) -> list[Element]:
    wanted = locate.norm(name)
    return [e for e in elements if fuzz.ratio(wanted, locate.norm(e.name)) >= _STRONG]


_Handler = Callable[[re.Match, Desktop, Browser | None], Direct | None]
_COUNT = r"(?: (?:by )?(\d+)(?: times?)?)?"
_PATTERNS: list[tuple[re.Pattern, _Handler]] = [
    (re.compile(pattern, re.IGNORECASE), handler)
    for pattern, handler in (
        (r"(?:open|launch|start) (?:the )?(.+?)(?: app)?", _open),
        (r"go to (?:the )?(\S+)", _go_to),
        (r"(?:switch to|focus)(?: on)? (?:the )?(.+?)(?: window| app)?", _switch),
        (rf"scroll (up|down|left|right){_COUNT}", _scroll),
        (rf"(volume|page) (up|down){_COUNT}", _repeat),
        (r"(?:press|hit) (?:the )?(.+?)(?: key)?(?: (\d+) times)?", _press),
        (r"(?:(left|right|middle|double)[- ]?)?click (?:on )?(.+)", _click),
        (r"(?:drag|slide) (?:and drop )?(.+)", _drag),
    )
]


def _active(desktop: Desktop, browser: Browser | None) -> Desktop | Browser:
    """The page when the dedicated Chrome is in front, else the desktop."""
    if browser and browser.running():
        window = desktop.foreground()
        if window and window.pid and window.pid == browser.pid():
            return browser
    return desktop


def _url(text: str) -> str:
    """An http(s) address for text that is an address or a domain, else ""."""
    text = text.rstrip(".")
    if re.fullmatch(r"https?://[^\s/]\S*", text, re.IGNORECASE):
        scheme, rest = text.split("://", 1)
        return f"{scheme.lower()}://{rest}"
    m = _DOMAIN.fullmatch(text)
    if not m or (m[1].lower() in _FILE_TYPES and not m[2]):
        return ""
    return f"https://{text}"


def _has_word(wanted: str, text: str) -> bool:
    return f" {wanted} " in f" {text} "


def find_app(name: str, apps: list[AppEntry], exact: bool = False) -> str | None:
    """The installed app with this name: exact, then prefix, then whole words, then a typo."""
    names = {a.name.casefold(): a.name for a in apps}
    for alias, full in _APP_ALIASES.items():
        if full in names:
            names.setdefault(alias, names[full])
    wanted = name.casefold()
    if exact or wanted in names:
        return names.get(wanted)
    tests: tuple[Callable[[str], bool], ...] = (
        lambda n: len(wanted) > 1 and n.startswith(wanted),
        lambda n: _has_word(wanted, n),
        lambda n: fuzz.ratio(wanted, n) >= _STRONG,
    )
    for test in tests:
        if fits := {full for n, full in names.items() if test(n)}:
            # "note" means Notepad, not Notepad++. But "visual studio" could mean two different apps.
            shortest = min(fits, key=len)
            return shortest if all(f.startswith(shortest) for f in fits) else None
    return None


def _find_window(name: str, windows: list[WindowInfo]) -> WindowInfo | None:
    """The most recent window that fits, by app name first and then by title."""
    wanted = name.casefold()
    names = {wanted, _APP_ALIASES.get(wanted, wanted)}
    rows = [(w, w.app.removesuffix(".exe"), w.title.casefold()) for w in windows]
    tests: tuple[Callable[[str, str], bool], ...] = (
        lambda app, title: app in names or title in names,
        lambda app, title: any(_has_word(n, title) for n in names),
        lambda app, title: any(fuzz.ratio(wanted, part) >= _STRONG for part in (app, *title.split(" - "))),
    )
    for test in tests:
        for window, app, title in rows:
            if test(app, title):
                return window
    return None
