"""Counts Claude calls per day and remembers a reached limit, also after a restart."""

from __future__ import annotations

import json
import os
import threading
import time
from collections import Counter
from datetime import date
from pathlib import Path


class Usage:
    """Safe to use from any thread. A damaged or missing file means: start at zero."""

    def __init__(self, file: Path):
        self._file = Path(file)
        self._lock = threading.Lock()
        self._day = date.today().isoformat()
        self._calls: Counter[str] = Counter()
        self._until: float | None = None
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            if data["day"] == self._day:
                self._calls = Counter({str(tier): int(n) for tier, n in data["calls"].items()})
            self._until = float(data["limit_until"]) if data["limit_until"] else None
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass

    @property
    def calls_today(self) -> int:
        return sum(self.by_tier.values())

    @property
    def by_tier(self) -> dict[str, int]:
        with self._lock:
            self._roll()
            return dict(self._calls)

    @property
    def limit_until(self) -> float | None:
        """Unix time when calls are allowed again, None when they are allowed now."""
        return self._until if self._until and self._until > time.time() else None

    def limited(self) -> bool:
        return self.limit_until is not None

    def add(self, tier: str) -> None:
        with self._lock:
            self._roll()
            self._calls[tier] += 1
            self._save()

    def set_limit(self, until: float | None) -> None:
        with self._lock:
            self._until = until
            self._save()

    def _roll(self) -> None:
        """Start at zero after local midnight."""
        today = date.today().isoformat()
        if today != self._day:
            self._day = today
            self._calls.clear()

    def _save(self) -> None:
        temporary = self._file.with_suffix(".tmp")
        try:
            data = {"day": self._day, "calls": self._calls, "limit_until": self._until}
            temporary.write_text(json.dumps(data), encoding="utf-8")
            os.replace(temporary, self._file)
        except OSError:
            pass  # a virus scanner can hold the file; the next call saves again
