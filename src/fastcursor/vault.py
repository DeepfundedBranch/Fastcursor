"""Route files: one Markdown file per saved command, made to be read and edited in Obsidian.

docs/ROUTES.md describes the format. The files are untrusted data: only known actions, known keys and
checked values are accepted.
"""

from __future__ import annotations

import contextlib
import itertools
import math
import os
import re
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from . import keys
from .errors import RouteError
from .model import (
    ACTIONS,
    CHROME,
    DIRECTIONS,
    MAX_CORNERS,
    WINDOWS,
    Route,
    Step,
    Target,
    drag_level,
    drag_way,
    fill,
    params_in,
    stroke,
)

MAX_STEPS = 200
MAX_TEXT = 10_000
MAX_AMOUNT = 100
MAX_TEMPLATE = 500
MAX_FILE = 300_000

_COMMANDS = ("minimize", "maximize", "restore", "close")
_BUTTONS = ("left", "right", "middle")
_SURFACES = (WINDOWS, CHROME)
_OPTIONS = {  # keys that an action can have next to its own
    "click": ("button", "amount"),
    "drag": ("to",),
    "type": ("into", "replace", "in"),
    "key": ("in",),
    "scroll": ("amount", "into", "in"),
    "draw": ("into",),
}
_ON_TARGET = ("click", "drag", "wait_for")  # actions with a target instead of a text
_TARGET = {"role": "role", "name": "name", "id": "automation_id", "window": "window", "app": "app", "in": "surface"}

_FRONT = re.compile(r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|\Z)", re.M | re.S)
_COMMAND = re.compile(r"^command[ \t]*:.*\n(?:[ \t-].*\n)*", re.M)
_ALSO = re.compile(r"^also[ \t]*:.*\n(?:[ \t-].*\n)*", re.M)
_STEPS = re.compile(  # the heading, other text without a heading, the block
    r"^##[ \t]+steps[ \t]*\n(?:(?!#{1,6}[ \t]).*\n)*?```ya?ml[ \t]*\n((?:(?!```).*\n)*)```[ \t]*$", re.M | re.I
)
_NEW_FILE = "---\ntags: [fastcursor]\n---\n"


# Writing


class _Inline(dict):
    """A mapping written on one line: {role: edit, name: Search}."""


class _Dumper(yaml.SafeDumper):
    def choose_scalar_style(self) -> str:
        return super().choose_scalar_style() and '"'  # plain when possible, else always double quotes


_Dumper.add_representer(_Inline, lambda d, data: d.represent_mapping("tag:yaml.org,2002:map", data, flow_style=True))


def _to_yaml(data: Any) -> str:
    return yaml.dump(
        data, Dumper=_Dumper, allow_unicode=True, sort_keys=False, default_flow_style=False, width=math.inf
    )


def _target_data(target: Target) -> _Inline:
    data = _Inline({key: getattr(target, attr) for key, attr in _TARGET.items() if getattr(target, attr)})
    if target.surface == WINDOWS:
        del data["in"]
    if target.point:
        data["point"] = list(target.point)
    return data


def _step_data(step: Step) -> dict[str, Any]:
    """Only the fields that mean something for the action, and only when they are not the default."""
    target = _target_data(step.target) if step.target else _Inline()
    if step.action == "draw":
        target.pop("point", None)  # it is the first one of the line
    options = {  # key -> (value, default)
        "into": (target, {}),
        "button": (step.button, "left"),
        "amount": (step.amount, 1),
        "replace": (step.replace, False),
        "in": (step.surface, ""),
        "to": (_target_data(step.onto) if step.onto else step.text, None),
    }
    data = {step.action: target if step.action in _ON_TARGET else step.text}
    for key in _OPTIONS.get(step.action, ()):
        value, default = options[key]
        if value != default:
            data[key] = value
    return data


def _merge(text: str, route: Route) -> str:
    """Put the route into the text of a file. Everything else in the file stays as it is."""
    front, body = _split(text)
    head = _to_yaml({"command": route.template} | ({"also": list(route.aliases)} if route.aliases else {}))
    front, found = _COMMAND.subn(lambda _: head, _ALSO.sub("", front), count=1)
    if not found:
        front = head + front
    steps = _to_yaml([_step_data(s) for s in route.steps])
    if block := _STEPS.search(body):
        body = body[: block.start(1)] + steps + body[block.end(1) :]
    else:
        body = f"{body.rstrip()}\n\n".lstrip("\n") if body.strip() else "\n"
        body += f"## Steps\n\n```yaml\n{steps}```\n"
    return f"---\n{front}---\n{body}"


def dump(route: Route) -> str:
    """The text of a new route file."""
    return _merge(_NEW_FILE, route)


# Reading. The helpers raise ValueError with the problem in plain words, parse() adds the file name.


def _split(text: str) -> tuple[str, str]:
    """(properties, rest of the note)"""
    text = text.removeprefix("\ufeff").replace("\r\n", "\n")
    match = _FRONT.match(text)
    return (match[1], text[match.end() :]) if match else ("", text)


def _from_yaml(text: str, first_line: int) -> Any:
    """BaseLoader makes only text, lists and mappings, so `type: yes` and `type: 007` stay what the user wrote."""
    try:
        return yaml.load(text, Loader=yaml.BaseLoader)
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError) as e:
        mark = getattr(e, "problem_mark", None)
        where = f"line {first_line + mark.line}" if mark else "the YAML text"
        raise ValueError(
            f"{where} is not valid: {getattr(e, 'problem', None) or 'cannot be read'}. "
            "Text with special characters such as : # { or quotes needs double quotes around it"
        ) from e


def _text(value: Any, key: str, limit: int = MAX_TEXT) -> str:
    if not isinstance(value, str):
        raise ValueError(f'{key} must be plain text. Text with braces needs quotes: "{{query}}"')
    if len(value) > limit:
        raise ValueError(f"{key} is longer than {limit} characters")
    return value


def _one_of(value: Any, key: str, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ValueError(f"{key} must be {', '.join(allowed[:-1])} or {allowed[-1]}")
    return value


def _point(value: Any) -> tuple[float, float]:
    with contextlib.suppress(TypeError, ValueError):
        x, y = map(float, value)
        if isinstance(value, list) and 0 <= x <= 1 and 0 <= y <= 1:
            return x, y
    raise ValueError("point must be two numbers from 0 to 1, for example [0.5, 0.25]")


def _read_target(data: Any, key: str) -> Target:
    if not isinstance(data, dict):
        raise ValueError(f"{key} must look like {{role: button, name: Save}}")
    if unknown := data.keys() - _TARGET.keys() - {"point"}:
        raise ValueError(f"{key} has the unknown key {min(unknown)!r}. Known: {', '.join(_TARGET)}, point")
    values = {_TARGET[k]: _text(v, k) for k, v in data.items() if k != "point"}
    _one_of(values.get("surface", WINDOWS), "in", _SURFACES)
    target = Target(**values, point=_point(data["point"]) if "point" in data else None)
    if not (target.role or target.name or target.automation_id or (target.point and key in ("click", "into"))):
        raise ValueError(f"{key} needs a role, a name or an id")
    return target


def _read_drag(data: dict) -> Step:
    """`to` is the element to drop on, or a text: "70%" of a slider, or "right 200" in pixels."""
    end = data.get("to")
    target = _read_target(data["drag"], "drag")
    if isinstance(end, dict):
        return Step("drag", target, onto=_read_target(end, "to"))
    text = " ".join(_text(end or "", "to").split()).lower()
    if not (params_in(text) or drag_level(text) is not None or drag_way(text)):
        raise ValueError('drag needs "to": an element, a level such as 70%, or a way such as right 200')
    return Step("drag", target, text)


def _read_draw(data: dict) -> Step:
    text = " ".join(_text(data["draw"], "draw").split())
    if not (way := stroke(text)):
        raise ValueError(
            f"draw needs line or curve and 2 to {MAX_CORNERS} points in percent of the window: line 10 20, 60 20"
        )
    window = data.get("into")
    if not isinstance(window, dict) or not window or window.keys() - {"window", "app", "in"}:
        raise ValueError('draw needs "into" with the window: {window: Paint, app: mspaint.exe}')
    return Step("draw", _read_target(window | {"point": list(map(str, way[0]))}, "into"), text)


def _action_text(action: str, value: Any) -> str:
    text = _text(value, action)
    match action:
        case "key":
            return keys.normal(text)
        case "scroll":
            return _one_of(text, action, DIRECTIONS)
        case "window":
            return _one_of(text, action, _COMMANDS)
        case "navigate" if not re.match(r"https?://[^\s/?#]", text, re.I):
            raise ValueError("navigate needs an address that starts with https:// or http://")
        case "open_app" | "switch_window" if not text.strip():
            raise ValueError(f"{action} needs a name")
    return text


def _read_step(data: Any) -> Step:
    if not isinstance(data, dict):
        raise ValueError('a step must look like "- key: enter"')
    found = [k for k in data if k in ACTIONS]
    if len(found) != 1:
        raise ValueError(f"a step needs exactly one action: {', '.join(ACTIONS)}")
    action = found[0]
    options = _OPTIONS.get(action, ())
    if action == "key" and "into" in data:
        raise ValueError('key cannot have "into": keys go to the field that has the focus. Add a click step before it')
    if unknown := data.keys() - {action, *options}:
        known = f"It can have {', '.join(options)}" if options else "It can have no other keys"
        raise ValueError(f"{action} does not know the key {min(unknown)!r}. {known}")

    if action == "drag":
        return _read_drag(data)
    if action == "draw":
        return _read_draw(data)
    amount = data.get("amount", "1")
    if not (isinstance(amount, str) and re.fullmatch("[0-9]{1,3}", amount) and 1 <= int(amount) <= MAX_AMOUNT):
        raise ValueError(f"amount must be a whole number from 1 to {MAX_AMOUNT}")
    where = action if action in _ON_TARGET else "into"
    return Step(
        action,
        target=_read_target(data[where], where) if where in data else None,
        text="" if action in _ON_TARGET else _action_text(action, data[action]),
        amount=int(amount),
        button=_one_of(data.get("button", "left"), "button", _BUTTONS),
        replace=_one_of(data.get("replace", "false"), "replace", ("true", "false")) == "true",
        surface=_one_of(data["in"], "in", _SURFACES) if "in" in data else "",
    )


def _check_template(template: str, used: set[str]) -> None:
    names = params_in(template)
    if template.count("{") != len(names) or template.count("}") != len(names):
        raise ValueError(f'"{template}": write a parameter as {{query}}, in small letters and only once per command')
    if not any(map(str.isalnum, fill(template, dict.fromkeys(names, "")))):
        raise ValueError(f'"{template}" needs at least one word that is not a parameter')
    if missing := used - set(names):
        raise ValueError(f'the steps use {{{min(missing)}}}, but the command "{template}" does not have it')


def _read_route(text: str, path: str | os.PathLike[str]) -> Route:
    if len(text) > MAX_FILE:
        raise ValueError("the file is too large")
    front, body = _split(text)
    head = _from_yaml(front, 2)
    if not isinstance(head, dict) or "command" not in head:
        raise ValueError('the properties at the top need a line such as "command: open my notes"')
    also = head.get("also") or []
    if isinstance(also, str):
        also = [also]
    if not isinstance(also, list):
        raise ValueError("also must be a list of commands, each in double quotes")
    aliases = [_text(a, "also", MAX_TEMPLATE) for a in also]

    block = _STEPS.search(body)
    if not block:
        raise ValueError('there is no "## Steps" heading with a ```yaml block below it')
    data = _from_yaml(block[1], text.count("\n") - body.count("\n", block.start(1)) + 1)
    if not isinstance(data, list) or not data:
        raise ValueError('the steps must be a list with lines such as "- key: enter"')
    if len(data) > MAX_STEPS:
        raise ValueError(f"there are more than {MAX_STEPS} steps")
    steps = []
    for number, item in enumerate(data, 1):
        try:
            steps.append(_read_step(item))
        except ValueError as e:
            raise ValueError(f"step {number}: {e}") from e

    route = Route(Path(path).stem, _text(head["command"], "command", MAX_TEMPLATE), steps, aliases, str(path))
    used = {name for step in steps for name in step.params()}
    for template in route.templates:
        _check_template(template, used)
    return route


def parse(text: str, path: str | os.PathLike[str]) -> Route:
    """Read and check a route. Raises RouteError with the file name and the problem."""
    try:
        return _read_route(text, path)
    except ValueError as e:
        raise RouteError(f"{Path(path).name}: {e}.") from e


# Files


def read_text(path: Path) -> tuple[str, str]:
    """(text, line ending). The ending is kept when the file is written again."""
    with open(path, encoding="utf-8-sig") as f:
        return f.read(), "\r\n" if f.newlines == "\r\n" else "\n"


def write_atomic(path: Path, text: str, newline: str = "\n") -> None:
    """A crash leaves the old file or the new file, never half a file."""
    temp = path.with_name(f".{path.name}.tmp")
    try:
        with open(temp, "w", encoding="utf-8", newline=newline) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


_RESERVED = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9¹²³])\s*(\.|$)", re.I)


def safe_name(name: str) -> str:
    """A file name (without .md) that Windows accepts."""
    name = " ".join(re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', " ", name).split())[:100].strip(". ") or "route"
    return f"_{name}" if _RESERVED.match(name) else name


@dataclass(frozen=True, slots=True)
class _File:
    stamp: tuple[int, int]  # mtime_ns, size
    route: Route | None = None  # None for a note that is not a route
    error: str = ""


class RouteStore:
    """All routes in RAM. `routes` and `errors` are replaced, never changed, so any thread can read them."""

    def __init__(self, folder: str | os.PathLike[str]):
        self.folder = Path(folder)
        self.routes: list[Route] = []
        self.errors: dict[str, str] = {}  # file, relative to the folder -> problem
        self._files: dict[str, _File] = {}
        self._lock = threading.RLock()

    def load(self) -> None:
        """Read everything again. Creates the folder when it is missing."""
        with self._lock:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise RouteError(f"The route folder {self.folder} cannot be opened: {e.strerror}.") from e
            self._files = {}
            self.refresh()

    def refresh(self) -> bool:
        """Read files that changed since the last time. True when a route or an error changed."""
        with self._lock:
            problems: dict[str, str] = {}
            old, new = self._files, {}
            for path, stamp in sorted(self._scan(str(self.folder), problems)):
                known = old.get(path)
                new[path] = known if known and known.stamp == stamp else self._read(path, stamp)
            self._files = new
            routes = [f.route for f in new.values() if f.route]
            errors = problems | {self._label(p): f.error for p, f in new.items() if f.error}
            changed = routes != self.routes or errors != self.errors
            if changed:
                self.routes, self.errors = routes, errors
            return changed

    def save(self, route: Route) -> Path:
        """Write the route to its file, or to a new file when it has none. Keeps the user's own text."""
        with self._lock:
            path = Path(route.path) if route.path else self._free_path(safe_name(route.name))
            wanted = parse(dump(route), path)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                old, newline = read_text(path) if path.exists() else (_NEW_FILE, "\n")
                text = _merge(old, route)
                if parse(text, path) != wanted:
                    raise RouteError(f"{path.name}: the file has an unusual layout, so it was not changed.")
                write_atomic(path, text, newline)
            except (OSError, UnicodeError) as e:
                raise RouteError(f"{path.name} could not be saved: {e}.") from e
            self._files.pop(str(path), None)
            self.refresh()
            return path

    def _free_path(self, name: str) -> Path:
        names = itertools.chain([name], (f"{name} {n}" for n in itertools.count(2)))
        return next(path for n in names if not (path := self.folder / f"{n}.md").exists())

    def _label(self, path: str) -> str:
        return os.path.relpath(path, self.folder)

    def _scan(self, folder: str, problems: dict[str, str]) -> Iterator[tuple[str, tuple[int, int]]]:
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name.startswith("."):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        yield from self._scan(entry.path, problems)
                    elif entry.name.lower().endswith(".md"):
                        with contextlib.suppress(FileNotFoundError):  # removed a moment ago
                            stat = entry.stat()
                            yield entry.path, (stat.st_mtime_ns, stat.st_size)
        except OSError as e:
            problems[self._label(folder)] = f"this folder cannot be read: {e.strerror}."

    @staticmethod
    def _read(path: str, stamp: tuple[int, int]) -> _File:
        try:
            text, _ = read_text(Path(path))
            is_route = _COMMAND.search(_split(text)[0])
            return _File(stamp, _read_route(text, path) if is_route else None)
        except UnicodeDecodeError:
            return _File(stamp, error="the file is not saved as UTF-8 text.")
        except ValueError as e:
            return _File(stamp, error=f"{e}.")
        except OSError as e:  # perhaps locked right now, so the stamp makes the next refresh try again
            return _File((0, 0), error=f"the file cannot be read: {e.strerror}.")
