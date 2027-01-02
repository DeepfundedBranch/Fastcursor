"""Dictation: every sentence that the user says goes as text into the field with the keyboard focus."""

from __future__ import annotations

import re

from .model import Step

SOURCE = "dictation"  # for the log and the rules
_BREAK = re.compile(r"(?:^|(?<=[.,:;!?]))\s*new (line|paragraph)\s*(?:[.,:;!?]+\s*|$)", re.IGNORECASE)


def steps(text: str) -> list[Step]:
    """ "Dear Sam, new line. Thank you." -> type "Dear Sam, ", Shift+Enter, type "Thank you. "

    Shift+Enter makes a new line where Enter alone would send. "New line" counts only between punctuation marks or
    alone, because "a new line of products" is text. Every text ends with a space for the next one.
    """
    found = []
    parts = _BREAK.split(" ".join(text.split()))
    for i, part in enumerate(parts):
        if i % 2:
            found += [Step("key", text="shift+enter")] * (2 if part.casefold() == "paragraph" else 1)
        elif part := part.strip():
            found.append(Step("type", text=f"{part} "))
    return found
