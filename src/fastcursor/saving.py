"""Save the steps of a recording or of Claude as a route: the form, the checks and the file."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path

from . import commands, recording
from .errors import FastcursorError
from .interfaces import UI, Desktop, RouteForm
from .model import AppEntry, Route, Step, fill, params_in
from .vault import RouteStore


class AppsOnly:
    """A desktop that knows the installed programs and never looks at the screen."""

    def __init__(self, desktop: Desktop):
        self._desktop = desktop

    def apps(self) -> list[AppEntry]:
        return self._desktop.apps()

    def windows(self) -> list:
        return []

    def elements(self) -> list:
        return []


class RouteSaver:
    def __init__(self, ui: UI, store: RouteStore, desktop: Desktop):
        self._ui, self._store, self._desktop = ui, store, desktop
        self._open = threading.Lock()  # one form at a time

    def save(
        self,
        steps: list[Step],
        name: str,
        template: str,
        typed: list[tuple[str, str]],
        old: Route | None = None,
    ) -> None:
        """Blocks until the route is saved or the user cancels. After a problem the form comes back with its values.

        `typed` is (suggested parameter name, text that was typed). `old` is the route that these steps repair.
        """
        shown = [step.describe() for step in steps]
        with self._open:
            while form := self._ui.edit_route(name, template, shown, typed):
                try:
                    if path := self._write(steps, form, old):
                        self._ui.notify(f"Saved {path.name}.")
                        return
                except (FastcursorError, OSError) as e:
                    self._ui.notify(str(e), error=True)
                name, template = form.name, form.template
                names = {text: name for name, text in form.params.items()}
                typed = [(names.get(text, suggested), text) for suggested, text in typed]

    def _write(self, steps: list[Step], form: RouteForm, old: Route | None) -> Path | None:
        """The file, or None when the user does not want to replace another route."""
        route = recording.build_route(form, steps)
        example = fill(route.template, {name: form.params.get(name) or "example" for name in route.params})
        if direct := commands.parse(example, AppsOnly(self._desktop)):
            raise FastcursorError(
                f'"{example}" is a built-in command ({direct.label}), and those come first, so this route would never '
                "run. Change the command."
            )
        self._store.refresh()
        others = [r for r in self._store.routes if not (old and r.path == old.path)]
        same = next((r for r in others if _twin(r, route.template)), None)
        if same:
            detail = f'It has the same command: "{_twin(same, route.template)}".'
            if not self._ui.confirm(f'Replace the route "{same.name}"?', detail, saving=True):
                return None
        if replaced := same or old:
            route = replace(route, path=replaced.path, aliases=_aliases(replaced, route))
        return self._store.save(route)


def _words(template: str) -> list[str]:
    """What the matching sees: the names of the parameters, capitals and spaces make no difference."""
    return fill(template, dict.fromkeys(params_in(template), "{}")).casefold().split()


def _twin(route: Route, template: str) -> str | None:
    """The command of the route that is the same as this one."""
    return next((t for t in route.templates if _words(t) == _words(template)), None)


def _aliases(old: Route, new: Route) -> list[str]:
    """The other commands of the old route, with the new parameter names."""
    gone = _twin(old, new.template) or old.template
    names = dict(zip(params_in(gone), new.params, strict=False))
    others = [fill(t, {n: f"{{{names.get(n, n)}}}" for n in params_in(t)}) for t in old.templates if t != gone]
    return [t for t in others if set(params_in(t)) == set(new.params)]
