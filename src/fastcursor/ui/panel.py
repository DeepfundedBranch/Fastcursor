"""The status panel and the signs for recording and listening. None of them ever takes the keyboard."""

from __future__ import annotations

import time
import tkinter as tk
from collections.abc import Callable

from ..control import RunControl
from ..model import Status
from . import win_style
from .window import ACCENT, BACKGROUND, BAD, BLACK, GOOD, MUTED, TEXT, WARNING, Fonts, Window, fit

WIDTH = 380
MARGIN = 12
TICK_MS = 200
SHOW_MS = 3000  # how long a result stays readable
SHOW_MS_PER_CHARACTER = 60
ANSWER_LINES = 12

# state -> (word, background, text colour). Colour is never the only sign.
STATES = {
    "running": ("Running", BACKGROUND, ACCENT),
    "waiting": ("Waiting", BACKGROUND, WARNING),
    "recording": ("Recording", BACKGROUND, BAD),
    "paused": ("Paused", WARNING, BLACK),
    "done": ("Done", BACKGROUND, GOOD),
    "stopped": ("Stopped", BACKGROUND, TEXT),
    "failed": ("Failed", BAD, BLACK),
}
UNDER_WAY = {"running", "waiting", "paused"}
ACTIVE = UNDER_WAY | {"recording"}


def clock(seconds: float) -> str:
    return f"{seconds:.1f} s" if seconds < 60 else f"{int(seconds) // 60}:{int(seconds) % 60:02} min"


def reading_ms(text: str) -> int:
    return max(SHOW_MS, SHOW_MS_PER_CHARACTER * len(text), win_style.message_ms())


class Panel(Window):
    """Shows the last Status, below it a short message, and below that errors until the user clicks."""

    def __init__(self, root: tk.Tk, fonts: Fonts, control: RunControl):
        super().__init__(root, fonts, takes_focus=False)
        self._control = control
        self._status: Status | None = None
        self._started = 0.0  # identifies the command
        self._now = 0.0  # the end of the elapsed time
        self._shown = ""  # the state on the screen
        self._own_pause = False
        self._info = ""
        self._errors: list[str] = []
        self._timers: dict[str, str] = {}
        self.top.bind("<Button-1>", self._clicked)

    def build(self, body: tk.Frame) -> None:
        pad, gap = self.px(14), self.px(6)
        self.frame(body, width=self.px(WIDTH)).pack()
        self._head = self.frame(body, padx=pad, pady=gap)
        self._head.pack(fill="x")
        self._state = self.label(self._head, bold=True)
        self._state.pack(side="left")
        self._elapsed = self.label(self._head)
        self._elapsed.pack(side="right")
        self._count = self.label(self._head)
        self._count.pack(side="right", padx=pad)
        main = self.frame(body, padx=pad)
        main.pack(fill="x", pady=(0, self.px(10)))
        main.columnconfigure(0, weight=1)
        self._goal = self.label(main, bold=True)
        self._step = self.label(main, colour=MUTED)
        self._message = self.label(main)
        self._note = self.label(main)
        self._problem = self.label(main, colour=BAD)
        self._foot = self.frame(main)
        self._foot.columnconfigure(0, weight=1)
        for part in (self._goal, self._step, self._message, self._note, self._problem, self._foot):
            part.grid(sticky="ew", pady=(gap, 0))
        self._facts = self.label(self._foot, colour=MUTED, size=12)
        self._pause = self.button(self._foot, "Pause", self._toggle_pause, takefocus=False)
        self._stop = self.button(self._foot, "Stop", self._control.stop, takefocus=False)
        self._close = self.button(self._foot, "Close", self.dismiss, takefocus=False)
        for column, part in enumerate((self._facts, self._pause, self._stop, self._close)):
            part.grid(row=0, column=column, sticky="ew", padx=(gap if column else 0, 0))

    def set_status(self, status: Status) -> None:
        if status.state == "running" and status.started != self._started:  # the next command
            self._started = status.started
            self._errors.clear()
            self._info = ""
        self._status = status if status.state in STATES else None
        self._now = time.monotonic()
        finished = status.state in ("done", "stopped")
        self._after("status", reading_ms(status.message), self._forget_status if finished else None)
        self.render()

    def notify(self, text: str, error: bool) -> None:
        if not error:
            self._info = text
            self._after("info", reading_ms(text), self._forget_info)
        elif text not in self._errors:
            self._errors.append(text)
        self.render()

    def dismiss(self) -> None:
        """Clear errors and finished results. A command that is under way stays."""
        self._errors.clear()
        self._info = ""
        if self._status and self._status.state not in ACTIVE:
            self._status = None
        self.render()

    def _state_now(self) -> str:
        """The worker finds out about a pause at its next step, so the control is the first to know."""
        if not self._status:
            return ""
        paused = self._status.state in UNDER_WAY and self._control.paused
        return "paused" if paused else self._status.state

    def render(self) -> None:
        self._after("tick", 0, None)
        s, state = self._status or Status(), self._state_now()
        self._shown = state
        if not (state or self._info or self._errors):
            self.hide()
            return
        area = self.adapt(0, 0)  # the primary monitor holds the point (0, 0)
        no_command = ("Error", BAD, BLACK) if self._errors else ("fastcursor", BACKGROUND, ACCENT)
        word, back, ink = STATES[state] if state else no_command
        for part in (self._head, self._state, self._count, self._elapsed):
            part.configure(bg=back)
        self._state.configure(text=word, fg=ink)
        self._count.configure(text=f"{s.step_number}/{s.step_total}" if s.step_total > 0 else "")
        for part in (self._count, self._elapsed):
            part.configure(fg=BLACK if ink == BLACK else MUTED)
        self._show_time()

        message = s.message
        if state != "paused":
            self._own_pause = False
        elif not message and not self._own_pause:
            message = "You moved the mouse."  # the only other thing that pauses is the pointer guard
        self._message.configure(fg=BAD if state == "failed" else TEXT)
        self._fill(self._goal, s.goal if s.goal != word else "")
        self._fill(self._step, s.step)
        self._fill(self._message, message if message.rstrip(".") != word else "", lines=ANSWER_LINES)
        self._fill(self._note, self._info, lines=ANSWER_LINES)
        self._fill(self._problem, "\n".join(e for e in self._errors if e != message), lines=10)

        facts = f"{s.model}\nClaude calls today: {s.calls_today}".strip() if state else ""
        self._facts.configure(text=fit(self.font(12), facts, self.px(WIDTH // 2), 2))
        under_way = state in UNDER_WAY
        closable = not under_way and bool(self._errors or state == "failed")
        self._pause.configure(text="Resume" if state == "paused" else "Pause")
        self._show_if(self._pause, under_way)
        self._show_if(self._stop, under_way)
        self._show_if(self._close, closable)
        self._show_if(self._foot, bool(state) or closable)

        self.top.update_idletasks()
        margin = self.px(MARGIN)
        self.show(area.right - self.top.winfo_reqwidth() - margin, area.bottom - self.top.winfo_reqheight() - margin)

    def _fill(self, label: tk.Label, text: str, lines: int = 1) -> None:
        label.configure(text=fit(self.font(bold=label is self._goal), text, self.px(WIDTH - 28), lines))
        self._show_if(label, bool(text))

    def _show_if(self, part: tk.Widget, wanted: bool) -> None:
        part.grid() if wanted else part.grid_remove()

    def _tick(self) -> None:
        """Runs a few times per second while a command is under way."""
        if self._state_now() != self._shown:
            self.render()
        else:
            self._show_time()

    def _show_time(self) -> None:
        if self._shown in ACTIVE and self._shown != "paused":
            self._now = time.monotonic()
        started = self._status.started if self._status else 0
        self._elapsed.configure(text=clock(self._now - started) if started else "")
        self._after("tick", TICK_MS, self._tick if self._shown in ACTIVE else None)

    def _after(self, name: str, delay: int, action: Callable[[], None] | None) -> None:
        """Set one of the timers again, or only cancel it."""
        if timer := self._timers.pop(name, None):
            self.top.after_cancel(timer)
        if action:
            self._timers[name] = self.top.after(delay, action)

    def _forget_status(self) -> None:
        self._status = None
        self.render()

    def _forget_info(self) -> None:
        self._info = ""
        self.render()

    def _toggle_pause(self) -> None:
        self._own_pause = not self._control.paused
        if self._own_pause:
            self._control.pause()
        else:
            self._control.resume()
        self.render()

    def _clicked(self, event) -> None:
        if not isinstance(event.widget, tk.Button):
            self.dismiss()


class ListeningSign(Window):
    """At the top of the screen for as long as the microphone runs."""

    def __init__(self, root: tk.Tk, fonts: Fonts):
        super().__init__(root, fonts, takes_focus=False)

    def build(self, body: tk.Frame) -> None:
        body.configure(bg=ACCENT, padx=self.px(14), pady=self.px(6))
        self.label(body, "● Listening", bold=True, colour=BLACK).pack()

    def set(self, on: bool) -> None:
        if not on:
            self.hide()
            return
        area = self.adapt(0, 0)
        self.show(area.left + (area.width - self.top.winfo_reqwidth()) // 2, area.top)


class StopSign(Window):
    """At the top of the screen with a Stop button, for as long as a recording or a dictation runs."""

    def __init__(self, root: tk.Tk, fonts: Fonts, text: str, colour: str, ink: str = TEXT):
        self._text, self._colour, self._ink = text, colour, ink
        super().__init__(root, fonts, takes_focus=False)
        self._on_stop: Callable[[], object] | None = None

    def build(self, body: tk.Frame) -> None:
        body.configure(bg=self._colour, padx=self.px(14), pady=self.px(6))
        self.label(body, self._text, bold=True, colour=self._ink).pack(side="left", padx=(0, self.px(14)))
        self.button(body, "Stop", self._stopped, takefocus=False).pack(side="left")

    def set(self, on: bool, on_stop: Callable[[], object] | None) -> None:
        self._on_stop = on_stop
        if not on:
            self.hide()
            return
        area = self.adapt(0, 0)
        self.show(area.left + (area.width - self.top.winfo_reqwidth()) // 2, area.top)

    def _stopped(self) -> None:
        if self._on_stop:
            self._on_stop()
