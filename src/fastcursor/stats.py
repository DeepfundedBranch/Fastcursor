"""How often each route worked. Kept in RAM, written in the background, so a slow disk never delays a command."""

from __future__ import annotations

import contextlib
import json
import os
import threading
from pathlib import Path

from .vault import write_atomic


class RouteStats:
    def __init__(self, file: str | os.PathLike[str]):
        self._file = Path(file)
        self._data: dict[str, dict] = {}  # route name -> {"runs": 5, "ok": 4, "seconds": 12.3}
        self._dirty = False
        self._lock = threading.Lock()  # the data, held for microseconds
        self._writing = threading.Lock()  # the file, held while the disk works
        self._load()

    def record(self, name: str, ok: bool, seconds: float) -> None:
        with self._lock:
            entry = self._data.setdefault(name, {"runs": 0, "ok": 0, "seconds": 0.0})
            entry["runs"] += 1
            entry["ok"] += bool(ok)
            entry["seconds"] = round(entry["seconds"] + seconds, 3)
            self._dirty = True
        threading.Thread(target=self.flush, name="stats").start()

    def rate(self, name: str) -> float:
        """Smoothed share of runs that worked: 0.5 for a new route, then closer to the truth with every run."""
        with self._lock:
            entry = self._data.get(name, {"runs": 0, "ok": 0})
            return (entry["ok"] + 1) / (entry["runs"] + 2)

    def runs(self, name: str) -> int:
        with self._lock:
            return self._data.get(name, {"runs": 0})["runs"]

    def flush(self) -> None:
        """Write now if something changed. A failed write is tried again after the next run."""
        with self._writing:
            with self._lock:
                if not self._dirty:
                    return
                text = json.dumps(self._data, indent=1)
                self._dirty = False
            try:
                self._file.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(self._file, text)
            except OSError:
                with self._lock:
                    self._dirty = True

    def _load(self) -> None:
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            self._data = {
                name: {"runs": int(e["runs"]), "ok": int(e["ok"]), "seconds": float(e["seconds"])}
                for name, e in data.items()
            }
            if any(not 0 <= e["ok"] <= e["runs"] for e in self._data.values()):
                raise ValueError("impossible numbers")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            self._data = {}
            with contextlib.suppress(OSError):
                os.replace(self._file, self._file.with_name(self._file.name + ".bak"))
