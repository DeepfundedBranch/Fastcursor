"""The dialog window and the three questions it can ask. Each window shows one question, the next ones wait."""

from __future__ import annotations

import re
import threading
import time
import tkinter as tk
from collections import deque
from textwrap import shorten

from ..control import RunControl
from ..interfaces import RouteForm
from ..model import params_in
from ..numbers import place
from ..own import simple
from .window import ACCENT, BACKGROUND, BAD, BORDER, BUTTON, MUTED, TEXT, Fonts, Rows, Window, fit

WIDTH = 460
FORM_WIDTH = 600
WATCH_MS = 50
CONTROL_KEY = 0x4  # bit in event.state

# The dialog takes the keyboard while the user, or this app itself, may still be typing into another
# program. An answer in the first moment was therefore not meant for the dialog.
IGNORE_S = 0.3

# Answers by voice, as own.simple() writes them. Yes has to be meant, so it needs the wake word or the key.
YES = {"yes", "yes please", "yes do it", "confirm", "allow it", "allow"}
NO = {"no", "no thanks", "no thank you", "cancel", "stop", "don't", "do not", "don't do it"}
SAVE_IT = {"save", "save it", "yes", "yes please"}

PARAMETER = re.compile(r"[a-z][a-z0-9_]*")


class Question:
    """Something to ask. `answer` stays None unless the user answers."""

    def __init__(self) -> None:
        self.answer: object = None
        self.done = threading.Event()

    def build(self, dialog: Dialog, body: tk.Frame) -> tk.Widget:
        """Create the contents. Returns the widget that gets the keyboard."""
        raise NotImplementedError

    def key(self, dialog: Dialog, event: tk.Event) -> None:
        """A key other than Esc."""

    def hear(self, dialog: Dialog, words: str, sure: bool) -> bool:
        """Something that was said. True when it is an answer. `sure`: the user was speaking to fastcursor."""
        if words not in NO:
            return False
        dialog.answer(None)
        return True


class Dialog(Window):
    """With `control`, Stop closes the question. Without it, only the user's answer does."""

    def __init__(self, root: tk.Tk, fonts: Fonts, control: RunControl | None):
        super().__init__(root, fonts, borderless=False)
        self._control = control
        self._waiting: deque[Question] = deque()
        self._question: Question | None = None
        self._opened = 0.0
        self.wake = ""  # the wake word, when questions can be answered without a key
        self.top.protocol("WM_DELETE_WINDOW", lambda: self.answer(None))
        self.top.bind("<Escape>", lambda _: self.answer(None))
        self.top.bind("<Key>", self._key)

    def build(self, body: tk.Frame) -> None:
        body.configure(padx=self.px(20), pady=self.px(18))
        self._focus = self._question.build(self, body) if self._question else body

    def ask(self, question: Question) -> None:
        self._waiting.append(question)
        if not self._question:
            self._open_next()

    def answer(self, answer: object) -> None:
        """The user answered."""
        if self._question and time.monotonic() - self._opened >= IGNORE_S:
            self._finish(answer)

    def hear(self, words: str, sure: bool, since: float) -> bool:
        """Something that was said from `since` on. True when it was an answer to the question here."""
        if not self._question or since < self._opened:
            return False
        return self._question.hear(self, simple(words), sure)

    def spoken_hint(self, body: tk.Frame, *answers: str) -> None:
        """How to answer without a key."""
        if self.wake:
            said = " or ".join(f'"{self.wake}, {a}"' for a in answers)
            self.label(body, f"You can say {said}.", MUTED, size=12).pack(fill="x", pady=(self.px(10), 0))

    def _open_next(self) -> None:
        self._question = self._waiting.popleft()
        area = self.adapt(*self.top.winfo_pointerxy())
        self.rebuild()
        x = area.left + (area.width - self.top.winfo_reqwidth()) // 2
        y = area.top + (area.height - self.top.winfo_reqheight()) // 3
        self.show(x, max(y, area.top), self._focus)
        self._opened = time.monotonic()
        if self._control:
            self._watch(self._question)

    def _finish(self, answer: object) -> None:
        question, self._question = self._question, None
        self.hide()
        question.answer = answer
        question.done.set()
        if self._waiting:
            self._open_next()

    def _watch(self, question: Question) -> None:
        """Close the question when the user presses Stop."""
        if question is not self._question:
            return
        if self._control.stopped:
            self._finish(None)
        else:
            self.top.after(WATCH_MS, self._watch, question)

    def _key(self, event: tk.Event) -> None:
        if self._question:
            self._question.key(self, event)

    def buttons(self, body: tk.Frame) -> tk.Frame:
        """A row at the bottom right for the buttons."""
        row = self.frame(body)
        row.pack(anchor="e", pady=(self.px(18), 0))
        return row


class Confirm(Question):
    """Yes needs a click, Y or Alt+Y. Enter and Esc mean No."""

    def __init__(self, question: str, detail: str):
        super().__init__()
        self._question, self._detail = question, detail

    def build(self, dialog: Dialog, body: tk.Frame) -> tk.Widget:
        px, width = dialog.px, dialog.px(WIDTH)
        dialog.frame(body, width=width).pack()
        for text, colour, bold, lines in ((self._question, TEXT, True, 6), (self._detail, MUTED, False, 16)):
            if text:
                label = dialog.label(body, colour=colour, bold=bold, size=16 if bold else 14)
                label.configure(text=fit(dialog.font(16 if bold else 14, bold), text, width, lines))
                label.pack(fill="x", pady=(0, px(6)))
        dialog.spoken_hint(body, "yes", "no")
        row = dialog.buttons(body)
        # Tab does not reach Yes, so that Enter and the space bar can never mean Yes.
        yes = dialog.button(row, "Yes", lambda: dialog.answer(True), underline=0, width=8, takefocus=False)
        no = dialog.button(row, "No", lambda: dialog.answer(None), main=True, underline=0, width=8)
        yes.pack(side="left", padx=(0, px(8)))
        no.pack(side="left")
        return no

    def key(self, dialog: Dialog, event: tk.Event) -> None:
        if event.state & CONTROL_KEY:
            return
        key = event.keysym.lower()
        if key == "y":
            dialog.answer(True)
        elif key in ("n", "return", "kp_enter"):
            dialog.answer(None)

    def hear(self, dialog: Dialog, words: str, sure: bool) -> bool:
        if sure and words in YES:
            dialog.answer(True)
            return True
        return super().hear(dialog, words, sure)


class Choose(Question):
    """A numbered list. The answer is an index."""

    VISIBLE = 9

    def __init__(self, question: str, options: list[str]):
        super().__init__()
        self._question, self._options = question, options
        self._selected = 0

    def build(self, dialog: Dialog, body: tk.Frame) -> tk.Widget:
        px, width = dialog.px, dialog.px(WIDTH)
        dialog.frame(body, width=width).pack()
        text = fit(dialog.font(16, True), self._question, width, 6)
        dialog.label(body, text, size=16, bold=True).pack(fill="x", pady=(0, px(10)))
        rows = dialog.frame(body)
        rows.pack(fill="x")
        self._rows = Rows(dialog, rows, WIDTH, lambda i: dialog.answer(self._first() + i))
        dialog.label(body, "Enter or a number chooses. Esc closes.", MUTED, size=12).pack(fill="x", pady=(px(10), 0))
        dialog.spoken_hint(body, "one", "cancel")
        self._draw()
        return body

    def key(self, dialog: Dialog, event: tk.Event) -> None:
        if event.keysym in ("Up", "Down"):
            step = 1 if event.keysym == "Down" else -1
            self._selected = min(max(self._selected + step, 0), len(self._options) - 1)
            self._draw()
        elif event.keysym in ("Return", "KP_Enter"):
            dialog.answer(self._selected)
        elif event.char.isdecimal() and 1 <= int(event.char) <= len(self._options):
            dialog.answer(int(event.char) - 1)

    def hear(self, dialog: Dialog, words: str, sure: bool) -> bool:
        if not sure or words in NO:
            return super().hear(dialog, words, sure)
        named = [i for i, option in enumerate(self._options) if simple(option) == words]
        index = named[0] if named else place(words)
        if index is None or index >= len(self._options):
            return False
        dialog.answer(index)
        return True

    def _first(self) -> int:
        return max(self._selected - self.VISIBLE + 1, 0)

    def _draw(self) -> None:
        first = self._first()
        lines = [f"{first + i + 1}. {o}" for i, o in enumerate(self._options[first : first + self.VISIBLE])]
        self._rows.show(lines, self._selected - first)


def has_word(template: str) -> bool:
    """A command that is only parameters would match everything."""
    return bool(re.search(r"\w", re.sub(r"\{\w+\}", "", template)))


class TypedText:
    """One typed text in the save form, with the choice to make it a parameter."""

    def __init__(self, form: EditRoute, name: str, text: str):
        self._form, self.name, self.text = form, name, text
        self.used = False
        self._unticked = False  # by the user, so it is not proposed again
        self._placed = name  # the last valid name: the template holds {this}
        self._written = " ".join(text.split())  # what {this} replaced, as the user wrote it

    def build(self, dialog: Dialog, grid: tk.Frame, row: int) -> None:
        self.used = self.name in params_in(self._form.template)
        gap = dialog.px(3)
        text = dialog.label(grid, fit(dialog.font(), self.text, dialog.px(200)))
        text.grid(row=row, column=0, sticky="w", pady=gap)
        self._check = dialog.button(grid, "", self._toggle)
        self._check.grid(row=row, column=1, padx=dialog.px(10), pady=gap)
        self._entry = dialog.entry(grid)
        self._entry.insert(0, self.name)
        self._entry.grid(row=row, column=2, sticky="ew", pady=gap)
        self._entry.bind("<KeyRelease>", self._renamed)
        self._draw()

    def tick(self) -> None:
        self.used, self._unticked, self._placed = True, False, self.name
        self._draw()

    def propose(self) -> bool:
        """Make this a parameter when the command has the text, unless the user does not want it."""
        placed = self.used and self.name in params_in(self._form.template)
        if placed or self._unticked or self._form.name_problem(self) or not self._place():
            return False
        self.tick()
        return True

    def _place(self) -> bool:
        """Put {name} in the place of the text. Only whole words count: the text "a" is not part of "save"."""
        words = r"\s+".join(map(re.escape, self.text.split()))
        found = re.search(rf"(?<![\w{{]){words}(?![\w}}])", self._form.template, re.I) if words else None
        if not found:
            return False
        template = f"{found.string[: found.start()]}{{{self.name}}}{found.string[found.end() :]}"
        if not has_word(template):
            return False
        self._form.template, self._written = template, found[0]
        return True

    def _toggle(self) -> None:
        if self.used:
            self.used, self._unticked = False, True
            self._form.template = self._form.template.replace(f"{{{self._placed}}}", self._written)
            self._draw()
        else:
            if not self._form.name_problem(self):
                self._place()
            self.tick()
        self._form.changed()

    def _renamed(self, _event) -> None:
        self.name = self._entry.get().strip()
        if self.used and not self._form.name_problem(self):
            self._form.template = self._form.template.replace(f"{{{self._placed}}}", f"{{{self.name}}}")
            self._placed = self.name
        self._form.changed()

    def _draw(self) -> None:
        self._check.configure(text=("☑" if self.used else "☐") + "  Make it a parameter")
        self._entry.configure(state="normal" if self.used else "disabled")


class EditRoute(Question):
    """The form to save a route. The answer is a RouteForm that can be saved: a mistake must not lose a recording."""

    STEPS = 8

    def __init__(self, name: str, template: str, steps: list[str], typed: list[tuple[str, str]]):
        super().__init__()
        self._start, self._steps = (template, name), steps
        self._typed = [TypedText(self, *t) for t in typed]

    def build(self, dialog: Dialog, body: tk.Frame) -> tk.Widget:
        px, width = dialog.px, dialog.px(FORM_WIDTH)
        dialog.frame(body, width=width).pack()

        def heading(text: str) -> None:
            dialog.label(body, text, MUTED).pack(fill="x", pady=(px(10), px(4)))

        def field(text: str, value: str) -> tk.Entry:
            heading(text)
            entry = dialog.entry(body)
            entry.insert(0, value)
            entry.bind("<KeyRelease>", lambda _: self.changed())
            entry.pack(fill="x")
            return entry

        dialog.label(body, "Save this route", size=18, bold=True).pack(fill="x")
        self._template = field("Command that starts it", self._start[0])
        self._template.bind("<FocusOut>", self._left_template)
        self._name = field("Name (when empty: the command)", self._start[1])
        heading(f"Steps ({len(self._steps)})")
        steps = tk.Listbox(body, height=min(len(self._steps), self.STEPS), font=dialog.font(), bg=BACKGROUND, fg=TEXT,
                           relief="flat", bd=0, activestyle="none", selectbackground=BUTTON, selectforeground=TEXT,
                           highlightthickness=px(2), highlightbackground=BORDER, highlightcolor=ACCENT)  # fmt: skip
        for i, step in enumerate(self._steps, 1):
            steps.insert("end", " " + fit(dialog.font(), f"{i}. {step}", width - px(16)))
        steps.pack(fill="x")
        if self._typed:
            heading("Typed text")
            grid = dialog.frame(body)
            grid.pack(fill="x")
            grid.columnconfigure(2, weight=1)
            for row, typed in enumerate(self._typed):
                typed.build(dialog, grid, row)
        self._problem = dialog.label(body, colour=BAD)
        self._problem.pack(fill="x", pady=(px(12), 0))
        self._show = lambda text, colour=BAD: self._problem.configure(
            text=fit(dialog.font(), text, width, 2), fg=colour
        )
        dialog.spoken_hint(body, "save", "cancel")
        row = dialog.buttons(body)
        self._save = lambda: self._submit(dialog)
        dialog.button(row, "Save", self._save, main=True, width=8).pack(side="left", padx=(0, px(8)))
        dialog.button(row, "Cancel", lambda: dialog.answer(None), width=8).pack(side="left")
        return self._template

    def key(self, dialog: Dialog, event: tk.Event) -> None:
        if event.keysym in ("Return", "KP_Enter"):
            event.widget.invoke() if isinstance(event.widget, tk.Button) else self._save()

    def hear(self, dialog: Dialog, words: str, sure: bool) -> bool:
        if sure and words in SAVE_IT:
            self._save()
            return True
        return sure and super().hear(dialog, words, sure)  # no stranger can close it and lose a recording

    @property
    def template(self) -> str:
        return self._template.get()

    @template.setter
    def template(self, text: str) -> None:
        self._template.delete(0, "end")
        self._template.insert(0, text)

    def changed(self) -> None:
        for t in self._typed:
            if not t.used and t.name in params_in(self.template) and not self.name_problem(t):
                t.tick()  # the user wrote {name}
        self._show(self._find_problem())

    def _left_template(self, _event) -> None:
        focus = self._template.focus_get()  # None: the user went to another program, maybe in the middle of typing
        if focus and focus.winfo_toplevel() is self._template.winfo_toplevel():
            self._propose()

    def _propose(self) -> bool:
        """Turn typed texts in the command into parameters. The user sees it before anything is saved."""
        self.changed()
        longest_first = sorted(self._typed, key=lambda t: -len(t.text))
        names = [f"{{{t.name}}}" for t in longest_first if t.propose()]
        if names and not self._find_problem():
            self._show(f"Typed text is now a parameter: {', '.join(names)}. Save, or clear its check mark.", TEXT)
        return bool(names)

    def _submit(self, dialog: Dialog) -> None:
        if not self._propose() and not self._find_problem():
            template = self.template.strip()
            params = {t.name: t.text for t in self._typed if t.used}
            dialog.answer(RouteForm(self._name.get().strip() or template, template, params))

    def name_problem(self, typed: TypedText) -> str:
        if not PARAMETER.fullmatch(typed.name):
            return f'"{typed.name}" is not a parameter name. Use small letters, digits and _, and start with a letter.'
        if any(t.used and t.name == typed.name for t in self._typed if t is not typed):
            return f'Two parameters have the name "{typed.name}".'
        return ""

    def _find_problem(self) -> str:
        used = [t for t in self._typed if t.used]
        if problem := next(filter(None, map(self.name_problem, used)), ""):
            return problem
        template = self.template
        if not template.strip():
            return "Enter the command that starts this route."
        found = params_in(template)
        for t in used:
            if t.name not in found:
                text = shorten(t.text, 40, placeholder="…")
                return f'Write {{{t.name}}} in the command, at the place of "{text}", or clear its check mark.'
        if extra := set(found) - {t.name for t in used}:
            return f"No typed text has the parameter name {{{min(extra)}}}. Remove it from the command."
        if template.count("{") != len(found) or template.count("}") != len(found):
            return "Write each parameter once, like {query}, and use { and } for nothing else."
        if not has_word(template):
            return "The command needs at least one word that is not a parameter."
        return ""
