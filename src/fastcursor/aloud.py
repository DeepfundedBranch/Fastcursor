"""Reads questions, answers and errors aloud, for people who cannot see them or do not look at the screen.

`Aloud` stands in front of the interface: everything goes on to it, and some of it is also spoken.
"""

from __future__ import annotations

from collections.abc import Callable

from .config import Settings
from .ears import WakeWord
from .interfaces import UI, Desktop, RouteForm
from .model import Mark, Status
from .numbers import HINT

MAX_DETAIL = 200  # characters of the text next to a question
FINISHED = {"done": "Done.", "failed": "That did not work.", "stopped": "Stopped."}


class Aloud:
    def __init__(self, ui: UI, desktop: Desktop, settings: Settings):
        self._ui, self._desktop, self._settings = ui, desktop, settings
        self._wake = WakeWord(settings.wake_word)
        self.spoken = False  # the command now, or the last one, came by voice
        self._command, self._told = 0.0, ""

    def __getattr__(self, name: str):
        return getattr(self._ui, name)

    def _always(self) -> bool:
        mode = self._settings.read_aloud
        return mode == "on" or (mode == "auto" and self._desktop.screen_reader())

    def say(self, *texts: str) -> None:
        if self._always() or (self._settings.read_aloud == "auto" and self.spoken):
            # Without the wake word: the microphone hears this too.
            text = self._wake.without(
                " ".join(t if t.rstrip('"')[-1:] in tuple(".!?:") else f"{t}." for t in texts if t)
            )
            if text.strip():
                self._desktop.say(text)

    # The interface

    def confirm(self, question: str, detail: str = "", saving: bool = False) -> bool:
        short = detail if len(detail) <= MAX_DETAIL else f"{detail[:MAX_DETAIL]} ... The rest is on the screen"
        self.say(question, short, "Yes or no?")
        return self._ui.confirm(question, detail, saving)

    def choose(self, question: str, options: list[str]) -> int | None:
        self.say(question, *(f"{i}: {option}" for i, option in enumerate(options, 1)))
        return self._ui.choose(question, options)

    def edit_route(self, name: str, template: str, steps: list[str], typed: list[tuple[str, str]]) -> RouteForm | None:
        self.say("The form to save this command is open. Save or cancel?")
        return self._ui.edit_route(name, template, steps, typed)

    def notify(self, text: str, error: bool = False) -> None:
        if error and text != self._told:
            self._told = text
            self.say(text)
        self._ui.notify(text, error)

    def set_listening(self, on: bool) -> None:
        if on and self._always():  # a tone and no word, because the microphone hears it
            self._desktop.beep()
        self._ui.set_listening(on)

    def set_dictating(self, on: bool, on_stop: Callable[[], object] | None = None) -> None:
        if self._always():  # others see the sign, and could begin to speak at once
            self.say("Dictation is on." if on else "Dictation is off.")
        self._ui.set_dictating(on, on_stop)

    def mark(self, mark: Mark) -> None:
        self.say(mark.text)
        self._ui.mark(mark)

    def status(self, status: Status) -> None:
        self._ui.status(status)
        if status.state == "running" and status.started != self._command:  # the next command
            self._command, self._told = status.started, ""
            self._desktop.hush()
        elif status.state in FINISHED:
            text = status.message or FINISHED[status.state]
            seen = (text == FINISHED[status.state] or text.startswith(HINT)) and not self._always()
            if text != self._told and not seen:
                self._told = text
                self.say(text)
