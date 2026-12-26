"""Turns what the recorder saw into a route."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from urllib.parse import parse_qsl, quote, quote_plus, urlsplit

from . import keys, locate
from .errors import RouteError
from .interfaces import RouteForm
from .model import CHROME, DIRECTIONS, WINDOWS, RecordedEvent, Route, Step, Target, WindowInfo, params_in
from .safety import MEDIA_KEYS
from .vault import MAX_AMOUNT, dump, parse

_SWITCH_KEYS = [Step("key", text=k) for k in ("alt+tab", "alt+shift+tab", "alt+esc")]
_CLOSE_KEYS = ("alt+f4", "ctrl+w", "ctrl+q")
_SYSTEM_KEYS = MEDIA_KEYS | {"printscreen", "ctrl+esc", "ctrl+shift+esc", *(s.text for s in _SWITCH_KEYS)}
_WIN_KEYS_FOR_THE_WINDOW = (*DIRECTIONS, "v", "h", ".", ";")  # snap, paste, dictate, emoji


@dataclass(slots=True)
class Draft:
    steps: list[Step]
    typed: list[str]  # the texts that were typed, also in the address bar, without repeats


def _window_name(window: WindowInfo) -> str:
    """The part of the title that stays: "cats - YouTube - Google Chrome" -> "Google Chrome"."""
    return re.split(r" [-–—] ", window.title)[-1].strip() or window.app.removesuffix(".exe")


def _target(e: RecordedEvent) -> Target | None:
    point = (round(e.point[0], 4), round(e.point[1], 4)) if e.point else None
    if e.element:
        return locate.target_for(e.element, point)
    if point and e.window:
        return Target(window=e.window.title, app=e.window.app, point=point)
    return Target(point=point) if point else None


def _same_field(a: Target | None, b: Target | None) -> bool:
    if not a or not b or (a.surface, a.app, a.automation_id) != (b.surface, b.app, b.automation_id):
        return False
    return bool(a.automation_id) or (a.role, a.name) == (b.role, b.name)


def _is_address_bar(step: Step) -> bool:
    """A step that only puts the cursor into Chrome's address bar. A navigate step does not need it."""
    t = step.target
    if step.action == "click":
        return (t.app, t.surface) == ("chrome.exe", WINDOWS) and t.role in ("edit", "combobox")
    return step.action == "key" and step.text in ("ctrl+l", "alt+d")


def _goes_to_window(shortcut: str) -> bool:
    """False for keys that do the same whichever window is in front, such as Win or the volume keys."""
    if "win" in shortcut.split("+"):
        return keys.parse(shortcut)[1] in _WIN_KEYS_FOR_THE_WINDOW
    return shortcut not in _SYSTEM_KEYS


def draft(events: list[RecordedEvent]) -> Draft:
    steps: list[Step] = []
    typed: list[str] = []
    front = 0  # handle of the window that is in front here when the route runs, 0 when nothing says which one
    kind = ""
    for e in events:
        if e.element and e.element.password:
            continue
        previous, kind = kind, e.kind
        handle = e.window.handle if e.window else front
        moved = handle != front
        target, surface = _target(e), ""
        shortcut = keys.normal(e.keys) if e.kind == "key" else ""
        if e.kind == "scroll" and target and not (target.name or target.automation_id):
            target = None
        if moved and (_goes_to_window(shortcut) if shortcut else e.kind == "scroll" and not target):
            if e.element and e.element.surface == CHROME:
                surface = CHROME  # brings our Chrome to the front, a name could also mean another Chrome
            else:
                steps.append(Step("switch_window", text=_window_name(e.window)))
        last = steps[-1] if steps else Step("key")
        match e.kind:
            case "click" if last == Step("click", target, amount=e.amount - 1, button=e.button):
                last.amount = e.amount  # the first click of a double click came as its own event
            case "click" if target:
                steps.append(Step("click", target, amount=e.amount, button=e.button))
            case "text" if e.before != e.after:
                added = e.after.startswith(e.before)
                text = e.after[len(e.before) :] if added else e.after
                if (last.action, last.button) == ("click", "left") and _same_field(last.target, target):
                    if last.target.point:
                        target = None  # only the click can find this field, typing goes to the focus
                    else:
                        target = steps.pop().target
                steps.append(Step("type", target, text, replace=not added))
                typed.append(text)
            case "key":
                steps.append(Step("key", text=shortcut, surface=surface))
                if not _goes_to_window(shortcut):
                    handle = 0 if steps[-1] in _SWITCH_KEYS else front
            case "scroll":
                amount = e.amount
                if not moved and (last.action, last.text, last.target) == ("scroll", e.direction, target):
                    amount, surface = amount + last.amount, last.surface
                    steps.pop()
                while amount > 0:
                    steps.append(Step("scroll", target, e.direction, min(amount, MAX_AMOUNT), surface=surface))
                    amount -= MAX_AMOUNT
            case "window" if moved and previous in ("click", "key") and last not in _SWITCH_KEYS:
                # That click or key opened the window. After closing one, Windows picks the next: any can come.
                handle = 0 if previous == "key" and last.text in _CLOSE_KEYS else handle
            case "window" if moved:
                # The order of windows differs next time, so the name replaces Alt+Tab and windows in between.
                while steps and (steps[-1].action == "switch_window" or steps[-1] in _SWITCH_KEYS):
                    steps.pop()
                steps.append(Step("switch_window", text=_window_name(e.window)))
            case "navigate" if e.url.startswith(("http://", "https://")):
                # navigate brings our Chrome to the front itself.
                while steps and (steps[-1].action == "switch_window" or _is_address_bar(steps[-1])):
                    steps.pop()
                steps.append(Step("navigate", text=e.url))
                typed += [value for _, value in parse_qsl(urlsplit(e.url).query)]  # words typed as a search
            case _:
                continue  # no step, so nothing brings the window of this event to the front
        front = handle
    return Draft(steps, list(dict.fromkeys(t for t in typed if t.strip())))


def _word(text: str) -> str:
    """A pattern for text that is not part of a longer word. Any white space matches any other."""
    pattern = r"\s+".join(map(re.escape, text.split()))
    return (r"(?<!\w)" if text[0].isalnum() else "") + pattern + (r"(?!\w)" if text[-1].isalnum() else "")


def _find(text: str, words: list[str]) -> list[tuple[int, re.Match[str]]]:
    """(index of the word, match) for every place where one of the words is, without overlaps."""
    pattern = "|".join(f"({w})" for w in words)
    return [(m.lastindex - 1, m) for m in re.finditer(pattern, text)] if words else []


def _swap(text: str, words: list[str], found: Callable[[int, str], str], rest: Callable[[str], str]) -> str:
    """One pass over text: found(index, match) replaces each word, rest(part) handles the text in between."""
    out, end = [], 0
    for i, m in _find(text, words):
        out += [rest(text[end : m.start()]), found(i, m[0])]
        end = m.end()
    return "".join((*out, rest(text[end:])))


def suggest_params(command: str, typed: list[str]) -> tuple[str, dict[str, str]]:
    """("search {query} on youtube", {"query": "cats"}) for the command "search cats on youtube".

    Braces that the user wrote are left out of the template, so they never make a parameter.
    """
    texts = sorted({t.strip(): None for t in typed if t.strip()}, key=len, reverse=True)  # longest first
    words = [f"(?i:{_word(t)})" for t in texts]
    order = list(dict.fromkeys(i for i, _ in _find(command, words)))

    single = len(order) == 1 and re.match(r"\s*(search|find|google)\b", command, re.I)
    names = {i: "query" if single else f"text{n if n > 1 else ''}" for n, i in enumerate(order, 1)}
    unused = dict(names)

    def found(i: int, match: str) -> str:
        return f"{{{unused.pop(i)}}}" if i in unused else match

    def rest(part: str) -> str:
        return re.sub("[{}]", "", part)

    template = _swap(command, words, found, rest)
    if not re.search(r"\w", re.sub(r"\{\w+\}", "", template)):
        return rest(command), {}  # a command that is only a parameter would match everything
    return template, {name: texts[i] for i, name in names.items()}


def build_route(form: RouteForm, steps: list[Step]) -> Route:
    """The route to save. In the steps, each typed value of the form becomes its {parameter}.

    There is no way to write a literal "{word}" in a route, so recorded text with one raises RouteError,
    unless it is part of a value that becomes a parameter.
    """
    wanted = params_in(form.template)
    values = {n: v.strip() for n, v in form.params.items() if n in wanted and v.strip()}
    pairs = sorted(((v, n) for n, v in values.items()), key=lambda p: -len(p[0]))
    name = form.name.strip() or form.template

    def literal(part: str) -> str:
        if params_in(part):
            raise RouteError(
                f'"{name}" cannot be saved: the recorded text has {{{params_in(part)[0]}}} in it, '
                "and a route would read that as a parameter."
            )
        return part

    def swap(text: str, words: list[tuple[str, str]]) -> str:
        return _swap(text, [w for w, _ in words], lambda i, _: f"{{{words[i][1]}}}", literal)

    plain = [(_word(v), n) for v, n in pairs]
    in_url = [("|".join([*map(_word, _encoded(v)), w]), n) for (v, n), (w, _) in zip(pairs, plain, strict=True)]

    def place(target: Target | None) -> Target | None:
        return target and replace(target, name=swap(target.name, plain), window=swap(target.window, plain))

    def convert(step: Step) -> Step:
        text = step.text
        if step.action == "navigate":
            host = re.match(r"\w+://[^/?#]*", text)  # never a parameter: it decides which site opens
            split = host.end() if host else 0
            text = literal(text[:split]) + swap(text[split:], in_url)
        else:
            text = swap(text, plain if step.action == "type" else [])
        return replace(step, text=text, target=place(step.target), onto=place(step.onto))

    route = Route(name, form.template.strip(), [convert(s) for s in steps])
    used = {p for s in route.steps for p in s.params()}
    if missing := [p for p in wanted if p not in used]:
        raise RouteError(
            f'"{name}" cannot be saved: the command has {{{missing[0]}}}, but no step uses the text it stands for.'
        )
    return replace(parse(dump(route), f"{name}.md"), name=name, path="")


def _encoded(value: str) -> set[str]:
    """The ways a browser writes the value inside an address."""
    return {encode(value, safe=safe) for encode in (quote, quote_plus) for safe in ("", "!'()*")}
