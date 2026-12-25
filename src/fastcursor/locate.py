"""Find a saved target among the elements that are on the screen now. Shared by all surfaces."""

from __future__ import annotations

import re
from collections.abc import Iterable

from rapidfuzz import fuzz
from rapidfuzz.distance import OSA

from .model import Element, Target

# Roles that toolkits mix up. A saved "button" can come back as a "link" after an update.
_SAME = [
    {"button", "link", "menuitem", "splitbutton", "tab", "listitem", "treeitem", "option"},
    {"edit", "combobox", "document", "searchbox", "textbox"},
    {"checkbox", "switch", "togglebutton"},
]
_GENERATED = re.compile(r"^[:\d.\-_]*$|\d{4,}|:[a-z0-9]+:|[0-9a-f]{8,}", re.IGNORECASE)
MIN_NAME = 90
SAME = 250  # score: the ID fits, and the name too when the target has one
RENAMED = 200  # the ID fits, but the element has another name now
EXACT = 150  # the whole name fits

# Labels that a button changes between. The saved one and the one on the screen then do opposite things.
_OPPOSITES = {
    frozenset(pair.split())
    for pair in (
        "on off|in out|up down|play pause|play stop|start stop|start pause|start end|resume pause|record stop|"
        "show hide|expand collapse|open close|join leave|enter exit|add remove|accept decline|accept reject|"
        "allow block|allow deny|approve reject|more less|maximize restore|maximize minimize|encrypt decrypt|"
        "enable disable|"
        "włącz wyłącz|pokaż ukryj|rozwiń zwiń|odtwórz wstrzymaj|zablokuj odblokuj|dodaj usuń|dołącz opuść|"
        "ein aus|einschalten ausschalten|einblenden ausblenden|anzeigen ausblenden|blockieren freigeben|"
        "afficher masquer|activer désactiver|mostrar ocultar|activar desactivar"
    ).split("|")
}
_UNDOES = {"stop", "remove", "undo", "cancel", "end", "not", "don't"}  # "Share" -> "Stop sharing"


def stable_id(automation_id: str) -> str:
    """The ID when it looks hand-written, "" when it looks generated and will change."""
    return "" if not automation_id or _GENERATED.search(automation_id) else automation_id


def norm(text: str) -> str:
    """Lower case, single spaces, without '&' access keys, a trailing shortcut or dots."""
    text = text.replace("&", "").split("\t")[0]
    return " ".join(text.casefold().split()).rstrip(".… ")


def target_for(element: Element, point: tuple[float, float] | None = None) -> Target:
    """The locator to save for an element. The point is kept only when nothing better exists."""
    auto = stable_id(element.automation_id)
    weak = not (auto or element.name.strip())
    return Target(
        role=element.role,
        name=element.name.strip()[:200],
        automation_id=auto,
        window=element.window,
        app=element.app,
        surface=element.surface,
        point=point if weak else None,
    )


def role_fits(wanted: str, role: str) -> bool:
    return not wanted or wanted == role or any(wanted in s and role in s for s in _SAME)


def typo(a: str, b: str) -> bool:
    """One slip of the finger between two different words. Never sure, but never one of the usual other words.

    "unmute" for "mute", "martina" for "martin", "2025" for "2026", "close" for "clone": all of these are other words.
    """
    if min(len(a), len(b)) < 4 or a[0] != b[0] or a.startswith(b) or b.startswith(a):
        return False
    if any(map(str.isdigit, a + b)) or OSA.distance(a, b, score_cutoff=1) != 1:
        return False
    return len(a) != len(b) or sorted(a) == sorted(b)  # a letter too many, too few, or two that changed places


def _similar(wanted: str, name: str) -> bool:
    """The same label with a typo. Names of people and files must be exact: "Marina" is not "Martina"."""
    a, b = norm(wanted).split(), norm(name).split()
    if len(a) != len(b) or len(a) == 1 or fuzz.ratio(" ".join(a), " ".join(b)) < MIN_NAME:
        return False
    if any(w[0].isupper() or w[0] == "@" for text in (wanted, name) for w in text.split()[1:]):
        return False  # capitals after the first word: a name or a title, not a plain sentence
    return all(x == y or typo(x, y) for x, y in zip(a, b, strict=True))


def opposite(a: str, b: str) -> bool:
    """True when a button that changed its label from a to b does the reverse now, or did its work already."""
    old, new = set(norm(a).split()), set(norm(b).split())
    gone, added = old - new, new - old
    if any(len(words) > 1 and changed & _UNDOES for words, changed in ((old, gone), (new, added))):
        return True
    return any(_flips(x, y) or _flips(y, x) for x in gone for y in added)


def _flips(word: str, other: str) -> bool:
    if frozenset((word, other)) in _OPPOSITES or other in (f"{p}{word}" for p in ("un", "dis", "de", "non", "in")):
        return True
    return other.startswith(word) and other != f"{word}s"  # "Follow" -> "Following", but not "comment" -> "comments"


def score(target: Target, element: Element) -> float:
    """0 means no match. Higher is better: ID and name, ID alone, name alone, then a name with a typo."""
    if not role_fits(target.role, element.role):
        return 0
    same_role = 5 if target.role == element.role else 0
    wanted, name = norm(target.name), norm(element.name)
    if target.automation_id and target.automation_id == element.automation_id:
        if not wanted or wanted == name:
            return SAME + same_role
        return 0 if opposite(target.name, element.name) else RENAMED + same_role + fuzz.ratio(wanted, name) / 3
    if not wanted:
        # Without a name or ID only the role is left. best() accepts it when it is unique.
        return same_role and 1.0 if not target.automation_id else 0
    if wanted == name:
        return EXACT + same_role
    return fuzz.ratio(wanted, name) + same_role if _similar(target.name, element.name) else 0


def best(target: Target, elements: Iterable[Element]) -> Element | None:
    """The best match, or None when there is none or when a weak match is not unique."""
    ranked = sorted(((score(target, e), i, e) for i, e in enumerate(elements)), key=lambda r: (-r[0], r[1]))
    ranked = [r for r in ranked if r[0] > 0]
    renamed = [r for r in ranked if RENAMED <= r[0] < SAME]
    if len(renamed) > 1:  # rows of a list share one ID, so there only the name says which one it is
        ranked = [r for r in ranked if r not in renamed]
    if not ranked or (len(ranked) > 1 and ranked[0][0] < EXACT):
        return None
    return ranked[0][2]
