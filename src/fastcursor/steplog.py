"""The step log: JSON lines, one file per day. A background thread writes, so the disk never delays an action."""

from __future__ import annotations

import json
import queue
import re
import threading
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from .model import StepResult

KEEP_DAYS = 30
CLOSE_LIMIT_S = 2.0
# The text of these actions is one of our own words. A single character key is not: it can be part of a password.
_OPEN_TEXT = {"key", "scroll", "window", "drag", "draw"}
_CHARACTER = re.compile(r"(?:shift\+)?.", re.IGNORECASE | re.DOTALL)


def scrub(text: str, secrets: Iterable[str]) -> str:
    """Remove every secret from an error message, also in the form that repr(), JSON or a web address gives it."""
    forms = set()
    for s in secrets:
        forms |= {s, *s.splitlines(), repr(s)[1:-1], json.dumps(s)[1:-1], quote(s, safe="", errors="replace")}
    forms = {form for form in forms if form.strip()}
    pattern = "|".join(map(re.escape, sorted(forms, key=len, reverse=True)))
    return re.sub(pattern, "[text]", text, flags=re.IGNORECASE) if pattern else text


class StepLog:
    """Holds the length of typed text, never the text."""

    def __init__(self, folder: Path):
        self._folder = Path(folder)
        self._queue: queue.SimpleQueue[dict | None] = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._run, name="log", daemon=True)
        self._thread.start()

    def write(self, source: str, result: StepResult) -> None:
        step, target = result.step, result.step.target
        entry = {"source": source, "action": step.action, "ok": result.ok, "method": result.method, "ms": result.ms}
        if target:
            entry |= {"role": target.role, "name": target.name, "app": target.app}
        if step.onto:
            entry["onto"] = step.onto.name
        shown = step.action in _OPEN_TEXT and not _CHARACTER.fullmatch(step.text)
        if shown:
            entry["text"] = step.text
        elif step.text:
            entry["length"] = len(step.text)
        if result.error:
            entry["error"] = result.error if shown else scrub(result.error, [step.text])
        self.event("step", **entry)

    def event(self, name: str, /, **data) -> None:
        now = datetime.now().astimezone().isoformat(timespec="milliseconds")
        self._queue.put({"time": now, "event": name, **data})

    def close(self) -> None:
        """Write what is left. Safe to call twice."""
        self._queue.put(None)
        self._thread.join(CLOSE_LIMIT_S)

    def _run(self) -> None:
        self._delete_old()
        while (entry := self._queue.get()) is not None:
            line = json.dumps(entry, ensure_ascii=False, default=str) + "\n"
            try:
                self._folder.mkdir(parents=True, exist_ok=True)
                with open(self._folder / f"{entry['time'][:10]}.jsonl", "a", encoding="utf-8") as file:
                    file.write(line)
            except (OSError, UnicodeError):
                pass  # a full disk or a locked file must not stop the commands

    def _delete_old(self) -> None:
        oldest = date.today() - timedelta(days=KEEP_DAYS)
        for file in self._folder.glob("*.jsonl"):
            try:
                if date.fromisoformat(file.stem) < oldest:
                    file.unlink()
            except (ValueError, OSError):
                pass  # not one of our files, or open in another program
