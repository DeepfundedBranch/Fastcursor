"""Find the saved route that a command means, and take the parameter values out of the command.

First the exact template. Then a fuzzy match: every literal word of the template gets a place in the
command, and the words that are left are the parameter values.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property, lru_cache
from itertools import groupby
from typing import Protocol

from rapidfuzz import fuzz

from .model import Route, params_in

_ARTICLES = {"the", "a", "an", "my", "me", "please"}
# These carry little meaning next to a parameter: "search cats youtube". Elsewhere they do: "turn on lights".
_LINKS = {"on", "in", "at", "for", "of"}
_IGNORED = _ARTICLES | {"", "can", "could", "you"}

_SMALL_WEIGHT = 0.2
_CLOSE_WORD = 0.72  # less similar words are different words
_SURE_WORD = 0.82
_MARGIN = 8  # points between a sure fuzzy match and the next route
_CLOSE_ROUTE = 65  # a lower score is not worth a question
_CLOSE_RANGE = 20
_ALIGN_LIMIT = 12  # routes that get the slow, full comparison


@dataclass(frozen=True, slots=True)
class RouteMatch:
    route: Route
    params: dict[str, str]
    score: float

    @property
    def complete(self) -> bool:
        return all(self.params.get(name) for name in self.route.params)


@dataclass(frozen=True, slots=True)
class Matches:
    sure: RouteMatch | None
    maybe: list[RouteMatch]


class Stats(Protocol):
    def rate(self, name: str) -> float: ...

    def runs(self, name: str) -> int: ...


@dataclass(frozen=True, slots=True)
class _Literal:
    text: str
    optional: bool = False


@dataclass(frozen=True, slots=True)
class _Hit:
    match: RouteMatch
    exact: bool
    good: bool  # may be a sure match
    used: frozenset[int]  # the command words that the template explains

    @property
    def rank(self) -> tuple[bool, bool, float, int]:
        return self.good, self.exact, self.match.score, len(self.used)


class _Template:
    """A template cut into literal words and parameter names (plain str)."""

    def __init__(self, text: str):
        self.text = text
        self.glued = False  # "{size}px": only an exact match can take the value out
        parts: list[str | _Literal] = []
        for token in text.split():
            if names := params_in(token):
                parts += names
                self.glued |= token != f"{{{names[0]}}}"
            elif word := _clean(token):
                parts.append(_Literal(word))
        for is_param, group in groupby(list(enumerate(parts)), key=lambda p: isinstance(p[1], str)):
            if not is_param:
                self._mark_optional(parts, [i for i, _ in group])
        self.parts = parts
        self.literals = [(i, p) for i, p in enumerate(parts) if isinstance(p, _Literal)]
        self.weights = [(p.text, _SMALL_WEIGHT if p.optional else 1.0) for _, p in self.literals]
        self.total = sum(w for _, w in self.weights)

    @staticmethod
    def _mark_optional(parts: list[str | _Literal], run: list[int]) -> None:
        words = [parts[i].text for i in run]
        if all(w in _ARTICLES | _LINKS for w in words):
            return  # the only thing that separates two values, or all that the template has
        ends = {run[0]} if run[0] > 0 else set()
        if run[-1] < len(parts) - 1:
            ends.add(run[-1])
        for i, word in zip(run, words, strict=True):
            if word in _ARTICLES or (word in _LINKS and i in ends):
                parts[i] = _Literal(word, optional=True)

    @cached_property
    def pattern(self) -> re.Pattern:
        """Values are as long as possible, except directly before another parameter: there one word."""
        seen: set[str] = set()

        def value(name: str, one_word: bool) -> str:
            if name in seen:
                return f"(?P={name})"
            seen.add(name)
            return rf"(?P<{name}>\S+)" if one_word else rf"(?P<{name}>\S(?:.*\S)?)"

        tokens = self.text.split()
        out = []
        for token, following in zip(tokens, [*tokens[1:], ""], strict=True):
            pieces = re.split(r"\{([a-z][a-z0-9_]*)\}", token)  # literal, name, literal, name, ..., literal
            one_word = pieces[-1] == "" and following.startswith("{") and bool(params_in(following))
            out.append("".join(value(p, one_word) if i % 2 else re.escape(p) for i, p in enumerate(pieces)))
        return re.compile(r"\s+".join(out), re.IGNORECASE | re.DOTALL)


_template = lru_cache(maxsize=8192)(_Template)


class _Command:
    """The words of the command, with the places where each literal word could be."""

    def __init__(self, text: str):
        self.text = text
        found = list(re.finditer(r"\S+", text))
        self.words = [_clean(m[0]) for m in found]
        self.spans = [m.span() for m in found]
        self._by_letter: dict[str, list[tuple[int, str]]] = {}
        for i, word in enumerate(self.words):
            self._by_letter.setdefault(word[:1], []).append((i, word))
        self._places: dict[str, dict[int, float]] = {}

    def places(self, literal: str) -> dict[int, float]:
        """Word index -> similarity (0..1), in order."""
        if (known := self._places.get(literal)) is None:
            # Typos keep the first letter. Without this rule "unsubscribe" is "subscribe" and "right" is "light".
            words = self._by_letter.get(literal[0], ())
            known = {i: s for i, w in words if (s := _similar(literal, w))}
            self._places[literal] = known
        return known

    def value(self, places: list[int]) -> str:
        """The original text from the first to the last of these words."""
        return self.text[self.spans[places[0]][0] : self.spans[places[-1]][1]]


def _clean(word: str) -> str:
    return word.casefold().strip(".,;:!?\"'()…")  # not all punctuation: "c++" is not "c#"


def _similar(literal: str, word: str) -> float:
    """1 for the same word, less for a typo, 0 for another word."""
    if literal == word:
        return 1
    if len(literal) < 4:
        return 0
    if sorted(literal) == sorted(word):  # "opne": two letters changed places
        return 0.9
    ratio = fuzz.ratio(literal, word) / 100
    return ratio if ratio >= _CLOSE_WORD else 0


def match(command: str, routes: Sequence[Route], stats: Stats) -> Matches:
    """`sure` can run without a question. Otherwise `maybe` holds at most 3 routes to ask about."""
    text = _Command(command.strip())
    candidates = []
    for route in routes:
        for source in route.templates:
            template = _template(source)
            cover = sum(w * max(text.places(word).values(), default=0) for word, w in template.weights)
            if template.total and cover >= template.total * _CLOSE_ROUTE / 100:
                candidates.append((cover / template.total, len(template.weights), route, template))
    candidates.sort(key=lambda c: c[:2], reverse=True)

    hits = [_exact(r, t, text) or _fuzzy(r, t, text) for _, _, r, t in candidates[:_ALIGN_LIMIT]]
    return _decide([h for h in hits if h], stats)


def _decide(hits: list[_Hit], stats: Stats) -> Matches:
    good = [h for h in hits if h.good]
    if good:
        # "play {song} on spotify" explains more of the command than "play {song}", so it wins.
        best = max((h for h in good if not any(h.used < g.used for g in good)), key=lambda h: h.rank)
        others = [h for h in hits if h.match.route is not best.match.route]
        if best.exact:
            rivals = [h for h in others if h.exact and len(h.used) >= len(best.used)]
        else:
            close = [h for h in others if h.match.score > best.match.score - _MARGIN]
            rivals = [h for h in close if h.exact or not h.used < best.used]
        if not rivals:
            return Matches(best.match, [])

    def rank(m: RouteMatch) -> tuple[float, int, float]:
        return stats.rate(m.route.name), stats.runs(m.route.name), m.score

    each = {id(h.match.route): h.match for h in sorted(hits, key=lambda h: h.rank)}.values()  # the best template wins
    limit = max((m.score for m in each), default=0) - _CLOSE_RANGE
    return Matches(None, sorted((m for m in each if m.score >= max(limit, _CLOSE_ROUTE)), key=rank, reverse=True)[:3])


def _exact(route: Route, template: _Template, command: _Command) -> _Hit | None:
    m = template.pattern.fullmatch(command.text)
    if not m:
        return None
    values = [m.span(name) for name in m.groupdict()]
    used = (i for i, (at, _) in enumerate(command.spans) if not any(a <= at < b for a, b in values))
    found = RouteMatch(route, m.groupdict(), 100)
    return _Hit(found, True, found.complete, frozenset(used))


def _fuzzy(route: Route, template: _Template, command: _Command) -> _Hit | None:
    if template.glued:
        return None
    place, moved = _place(template, command)
    params, extra = _values(template, command, place)
    missing = [p for p in template.parts if isinstance(p, str) and p not in params]
    if len(missing) == 1 and len(extra) == 1:  # "search youtube for cats"
        run = extra[0]
        while run and command.words[run[0]] in _LINKS:
            run = run[1:]
        if run:
            params[missing[0]], extra, moved = command.value(run), [], True
    if moved and sum(not p.optional for _, p in template.literals) == 1:
        return None  # one word anywhere says nothing: "what should I play" is not "play {song}"

    similar = {i: command.places(template.parts[i].text)[at] for i, at in place.items()}
    left = sum(command.words[i] not in _IGNORED for run in extra for i in run)
    cover = sum(s * (_SMALL_WEIGHT if template.parts[i].optional else 1) for i, s in similar.items())
    score = 100 * cover / (template.total + left) - 5 * moved
    found = RouteMatch(route, params, min(score, 99.0))
    words_fit = all(p.optional or similar.get(i, 0) >= _SURE_WORD for i, p in template.literals)
    return _Hit(found, False, words_fit and not left and found.complete, frozenset(place.values()))


def _place(template: _Template, command: _Command) -> tuple[dict[int, int], bool]:
    """Give the literal words a place: part index -> word index. True when the word order is another one."""
    parts = template.parts
    needed = [(i, command.places(p.text)) for i, p in template.literals if not p.optional]
    first_value = next((i for i, p in enumerate(parts) if isinstance(p, str)), len(parts))
    place: dict[int, int] = {}
    # Words before the first value as early as possible, the others as late as possible.
    # So a value can hold the same words: "search how to search on youtube".
    low, high = -1, len(command.words)
    for i, places in needed:
        if i < first_value and (at := next((p for p in places if p > low), None)) is not None:
            place[i] = low = at
    for i, places in reversed(needed):
        if i > first_value and (at := next((p for p in reversed(places) if low < p < high), None)) is not None:
            place[i] = high = at
    moved = False
    for i, places in needed:
        free = [p for p in places if p not in place.values()]
        if i not in place and len(free) == 1:
            place[i], moved = free[0], True

    # Small words count only next to the word that they belong to.
    small = [i for i, p in template.literals if p.optional]
    for order, step in ((small, -1), (small[::-1], 1)):
        for i in order:
            if i not in place and (beside := place.get(i + step)) is not None:
                at = beside - step
                if at in command.places(parts[i].text) and at not in place.values():
                    place[i] = at
    return place, moved


def _values(template: _Template, command: _Command, place: dict[int, int]) -> tuple[dict[str, str], list[list[int]]]:
    """The values of the parameters, and the runs of words that belong to none of them."""
    parts = template.parts
    part_at = {at: i for i, at in place.items()}
    params: dict[str, str] = {}
    extra: list[list[int]] = []
    before = -1  # the template part of the literal word before the run
    for free, group in groupby(range(len(command.words)), key=lambda i: i not in part_at):
        run = list(group)
        if not free:
            before = part_at[run[-1]]
            continue
        end = next((i for i in range(before + 1, len(parts)) if i in place), len(parts))
        slots = [i for i in range(before + 1, end) if isinstance(parts[i], str)]
        if len(slots) == 1 and slots[0] + 1 < end:
            # The small word after the value is not there. Another one can be: "search cats in youtube".
            while run and command.words[run[-1]] in _LINKS | _ARTICLES:
                run.pop()
        if not run:
            continue
        if slots and len(run) >= len(slots) and slots[-1] - slots[0] == len(slots) - 1:
            for i in slots[:-1]:  # values with nothing between them: one word each, the last takes the rest
                params[parts[i]] = command.value([run.pop(0)])
            params[parts[slots[-1]]] = command.value(run)
        elif any(command.words[i] not in _IGNORED for i in run):
            extra.append(run)
    return params, extra
