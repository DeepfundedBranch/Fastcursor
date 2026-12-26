"""The command box: one line to type a command, with suggestions and the history of this session."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable

from ..model import params_in
from .window import MUTED, WARNING, Fonts, Rows, Window

WIDTH = 640
SUGGESTIONS = 3
HINT = "Enter runs the command. Esc closes. Up shows earlier commands."
BUSY = "A command is still running."


class Box(Window):
    def __init__(
        self, root: tk.Tk, fonts: Fonts, on_command: Callable[[str], None], suggest: Callable[[str], list[str]]
    ):
        super().__init__(root, fonts)
        self._on_command, self._suggest = on_command, suggest
        self._history: list[str] = []
        self._suggestions: list[str] = []
        self._draft = ""  # what the user typed
        self._at = 0  # 0: the draft, 1 and up: a suggestion, -1 and down: an earlier command
        self._busy = False
        self.voice = False  # it is also listening while it is open
        self._on_close: Callable[[], object] | None = None
        self._text = tk.StringVar(root)
        self._text.trace_add("write", self._changed)
        self.top.bind("<Return>", self._submit)
        self.top.bind("<KP_Enter>", self._submit)
        self.top.bind("<Escape>", lambda _: self.hide())
        self.top.bind("<Up>", lambda _: self._move(self._at - 1))
        self.top.bind("<Down>", lambda _: self._move(self._at + 1))

    def build(self, body: tk.Frame) -> None:
        body.configure(padx=self.px(14), pady=self.px(14))
        self.frame(body, width=self.px(WIDTH)).pack()
        self._entry = self.entry(body, size=22, textvariable=self._text)
        self._entry.pack(fill="x")
        self._entry.bind("<FocusOut>", lambda _: self.hide())
        list_frame = self.frame(body)
        list_frame.pack(fill="x", pady=(self.px(6), 0))
        self._rows = Rows(self, list_frame, WIDTH, lambda i: self._move(i + 1))
        self._note = self.label(body, size=12)
        self._note.pack(fill="x", padx=self.px(10), pady=(self.px(6), 0))
        self._draw()

    def open(self, on_close: Callable[[], object] | None = None) -> None:
        self._on_close = on_close
        self._draw()
        area = self.adapt(*self.top.winfo_pointerxy())
        width = self.top.winfo_reqwidth()
        self.show(area.left + (area.width - width) // 2, area.top + area.height // 4, self._entry)

    def hide(self) -> None:
        super().hide()
        self._text.set("")
        on_close, self._on_close = self._on_close, None
        if on_close:
            on_close()

    def set_busy(self, busy: bool) -> None:
        if busy != self._busy:
            self._busy = busy
            self._draw()

    def _submit(self, _event) -> None:
        text = self._text.get().strip()
        if not text:
            return
        self.hide()
        if self._history[-1:] != [text]:
            self._history.append(text)
        self._on_command(text)

    def _changed(self, *_) -> None:
        """The user typed. Text that _move() puts in the box is no reason to look for suggestions again."""
        text = self._text.get()
        if text == self._chosen():
            return
        self._draft, self._at = text, 0
        self._suggestions = self._suggest(text)[:SUGGESTIONS] if text.strip() else []
        self._draw()

    def _chosen(self) -> str:
        if self._at < 0:
            return self._history[self._at]
        return self._suggestions[self._at - 1] if self._at else self._draft

    def _move(self, at: int) -> None:
        self._at = min(max(at, -len(self._history)), len(self._suggestions))
        self._text.set(self._chosen())
        self._entry.icursor("end")
        self._entry.xview_moveto(1)
        if names := params_in(self._chosen()):  # the next key replaces the first {parameter}
            hole = f"{{{names[0]}}}"
            start = self._chosen().index(hole)
            self._entry.selection_range(start, start + len(hole))
            self._entry.icursor(start + len(hole))
        self._draw()

    def _draw(self) -> None:
        self._rows.show(self._suggestions, self._at - 1 if self._at > 0 else None)
        hint = f"Type, or just speak. {HINT}" if self.voice else HINT
        self._note.configure(text=BUSY if self._busy else hint, fg=WARNING if self._busy else MUTED)
