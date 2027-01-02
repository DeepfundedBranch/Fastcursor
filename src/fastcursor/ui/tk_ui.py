"""The interface: command box, status panel, recording sign and dialogs, with tkinter in the main thread."""

from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import replace

from ..control import RunControl
from ..interfaces import RouteForm
from ..model import Mark, Rect, Status
from . import win_style
from .box import Box
from .dialogs import Choose, Confirm, Dialog, EditRoute, Question
from .marks import Marks, Numbers
from .panel import UNDER_WAY, ListeningSign, Panel, StopSign
from .window import ACCENT, BLACK, RED, Fonts, new_root

log = logging.getLogger(__name__)
ANSWER_S = 1.0  # the longest wait for the Tk thread


class TkUI:
    """Implements interfaces.UI. Create it and run mainloop() in the main thread. The rest works from any thread.

    `on_command`, `suggest` and `on_stop` are called in the Tk thread, so they must return quickly.
    """

    def __init__(self, control: RunControl, on_command: Callable[[str], None], suggest: Callable[[str], list[str]]):
        self._control = control
        self._thread = threading.get_ident()
        self._work: queue.SimpleQueue[Callable[[], object]] = queue.SimpleQueue()
        self._wake = threading.Event()
        self._questions: set[Question] = set()
        self._closed = False

        self._root = root = new_root()
        root.withdraw()
        root.report_callback_exception = lambda *error: log.error("Error in the interface", exc_info=error)
        self._run_work_command = root.register(self._run_work)
        fonts = Fonts(root)
        self._box = Box(root, fonts, on_command, suggest)
        self._panel = Panel(root, fonts, control)
        self._sign = StopSign(root, fonts, "● Recording", RED)
        self._dictating = StopSign(root, fonts, "● Dictating", ACCENT, BLACK)
        self._listening = ListeningSign(root, fonts)
        self._dialog = Dialog(root, fonts, control)
        self._marks = Marks(root, fonts)
        self._numbers = Numbers(root, fonts)
        self._fonts = fonts
        self._started = 0.0  # identifies the command
        # A window of its own: the next command, its questions and its Stop must not touch an unsaved route.
        self._form = Dialog(root, fonts, None)
        before = win_style.foreground()
        self._windows = (self._box, self._panel, self._sign, self._dictating, self._listening, self._dialog, self._form,
                         *self._marks.layers, self._numbers.layer)  # fmt: skip
        fonts.larger = win_style.text_scale()
        for window in self._windows:
            window.warm()
        win_style.activate(before)
        threading.Thread(target=self._wake_tk, name="tk-wake", daemon=True).start()

    # Threads

    def call(self, fn: Callable[[], object]) -> None:
        """Run fn in the Tk thread, soon and in order. Returns at once."""
        self._work.put(fn)
        self._wake.set()

    def _wake_tk(self) -> None:
        """Tcl passes calls from other threads on to the Tk thread and wakes it, which needs no polling.

        Such a call blocks until the Tk thread takes it. This thread does the blocking for all callers, so that
        none of them can wait for a Tk thread that waits for them.
        """
        while True:
            self._wake.wait()
            self._wake.clear()
            try:
                self._root.tk.call("after", 0, self._run_work_command)
            except (RuntimeError, tk.TclError):
                pass  # mainloop() does not run. It looks at the work itself when it starts.

    def _run_work(self) -> None:
        while not self._work.empty():
            try:
                self._work.get()()
            except Exception:
                log.exception("Error in the interface")

    def mainloop(self) -> None:
        """Blocks until close()."""
        self._root.after(0, self._run_work)
        try:
            self._root.mainloop()
        finally:
            self._release()
            # Not after_cancel(): it also deletes the command of the timer, and the window that owns the command
            # deletes it once more in destroy(), which is an error.
            for timer in self._root.tk.splitlist(self._root.tk.call("after", "info")):
                self._root.tk.call("after", "cancel", timer)
            self._root.destroy()

    def close(self) -> None:
        """End mainloop(). Open questions get the safe answer."""
        self._release()
        self.call(self._root.quit)

    def _release(self) -> None:
        self._closed = True
        for question in list(self._questions):
            question.done.set()

    # UI protocol

    def confirm(self, question: str, detail: str = "", saving: bool = False) -> bool:
        if saving:
            return self._ask(Confirm(question, detail), self._form) is True
        return not self._control.stopped and self._ask(Confirm(question, detail), self._dialog) is True

    def choose(self, question: str, options: list[str]) -> int | None:
        if self._control.stopped or not options:
            return None
        return self._ask(Choose(question, options), self._dialog)

    def edit_route(self, name: str, template: str, steps: list[str], typed: list[tuple[str, str]]) -> RouteForm | None:
        return self._ask(EditRoute(name, template, steps, typed), self._form)

    def notify(self, text: str, error: bool = False) -> None:
        self.call(lambda: self._panel.notify(text, error))

    def status(self, status: Status) -> None:
        shown = replace(status)  # the caller goes on changing its own object

        def show() -> None:
            self._panel.set_status(shown)
            self._box.set_busy(shown.state in UNDER_WAY)
            if shown.state == "stopped" or (shown.state == "running" and shown.started != self._started):
                self._started = shown.started
                self._marks.clear()

        self.call(show)

    def mark(self, mark: Mark) -> None:
        self.call(lambda: self._marks.add(mark))

    def numbers(self, places: Sequence[Rect]) -> None:
        self.call(lambda: self._numbers.show(places))

    def unmark(self, notes: bool = True) -> None:
        self.call(lambda: self._marks.clear(notes))

    def _ask(self, question: Question, window: Dialog):
        self._questions.add(question)
        try:
            if self._closed:  # looked at after add(), so that _release() cannot miss the question
                return None
            self.call(lambda: window.ask(question))
            if threading.get_ident() != self._thread:
                question.done.wait()
            while not question.done.is_set():
                self._root.tk.dooneevent()  # the Tk thread must keep working to get its own answer
            return question.answer
        finally:
            self._questions.discard(question)

    # The rest of the app

    def show_box(self, on_close: Callable[[], object] | None = None) -> None:
        """`on_close` is called in the Tk thread when the box goes away, for whatever reason."""
        self.call(lambda: self._box.open(on_close))

    def hide_box(self) -> None:
        self.call(self._box.hide)

    def answer(self, words: str, sure: bool, since: float) -> bool:
        """Something that was said from the time.monotonic() `since` on. True when it answered a question.

        `sure`: the user was speaking to fastcursor, with the wake word or the key. Only then it can mean Yes.
        """
        taken, done = [], threading.Event()

        def work() -> None:
            taken.append(any(dialog.hear(words, sure, since) for dialog in (self._dialog, self._form)))
            done.set()

        self.call(work)
        return done.wait(ANSWER_S) and taken[0]

    def set_voice(self, box: bool, wake: str) -> None:
        """What the windows say about voice commands. `wake` is "" when they need a key."""

        def work() -> None:
            self._box.voice = box
            self._dialog.wake = self._form.wake = wake

        self.call(work)

    def set_text_size(self, percent: int) -> None:
        """0: as large as Windows shows its own texts."""

        def work() -> None:
            self._fonts.larger = percent / 100 if percent else win_style.text_scale()
            self._box.adapt(0, 0)  # the others follow when they open
            self._panel.render()

        self.call(work)

    def text_size(self) -> int:
        return round(self._fonts.larger * 100)

    def set_recording(self, on: bool, on_stop: Callable[[], object] | None = None) -> None:
        self.call(lambda: self._sign.set(on, on_stop))

    def set_dictating(self, on: bool, on_stop: Callable[[], object] | None = None) -> None:
        self.call(lambda: self._dictating.set(on, on_stop))

    def set_listening(self, on: bool) -> None:
        self.call(lambda: self._listening.set(on))
