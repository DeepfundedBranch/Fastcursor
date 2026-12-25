"""Find a saved target among the elements that are on the screen now. Shared by all surfaces."""

from __future__ import annotations

import re
from collections.abc import Iterable

from rapidfuzz import fuzz

from .model import Element, Target

# Roles that toolkits mix up. A saved "button" can come back as a "link" after an update.
_SAME = [
    {"button", "link", "menuitem", "splitbutton", "tab", "listitem", "treeitem", "option"},
    {"edit", "combobox", "document", "searchbox", "textbox"},
    {"checkbox", "switch", "togglebutton"},
]
_GENERATED = re.compile(r"^[:\d.\-_]*$|\d{4,}|:[a-z0-9]+:|[0-9a-f]{8,}", re.IGNORECASE)
MIN_NAME = 90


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


def score(target: Target, element: Element) -> float:
    """0 means no match. Higher is better. Exact ID and exact name always win over fuzzy names."""
    if not role_fits(target.role, element.role):
        return 0
    same_role = 5 if target.role == element.role else 0
    wanted, name = norm(target.name), norm(element.name)
    if target.automation_id and target.automation_id == element.automation_id:
        # The same ID with another name is common for list rows, so the name still counts.
        return 200 + same_role + (fuzz.ratio(wanted, name) / 2 if wanted else 0)
    if not wanted:
        # Without a name or ID only the role is left. best() accepts it when it is unique.
        return same_role and 1.0 if not target.automation_id else 0
    if wanted == name:
        return 150 + same_role
    ratio = fuzz.ratio(wanted, name)
    return ratio + same_role if ratio >= MIN_NAME else 0


def best(target: Target, elements: Iterable[Element]) -> Element | None:
    """The best match, or None when there is none or when a weak match is not unique."""
    ranked = sorted(((score(target, e), i, e) for i, e in enumerate(elements)), key=lambda r: (-r[0], r[1]))
    ranked = [r for r in ranked if r[0] > 0]
    if not ranked:
        return None
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0] and ranked[0][0] < 100:
        return None
    return ranked[0][2]
