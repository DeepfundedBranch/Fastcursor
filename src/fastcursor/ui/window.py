"""What all windows share: colours, fonts, showing, hiding, and scaling for the monitor they are shown on."""

from __future__ import annotations

import bisect
import logging
import time
import tkinter as tk
from collections.abc import Callable
from tkinter import font as tkfont

from ..model import Rect
from . import win_style

BACKGROUND, FIELD, BORDER = "#202020", "#2d2d2d", "#5a5a5a"
BUTTON, BUTTON_HOVER = "#3d3d3d", "#4d4d4d"
TEXT, MUTED = "#ffffff", "#c5c5c5"
ACCENT, GOOD, WARNING, BAD = "#4cc2ff", "#6ccb5f", "#fce100", "#ff99a4"  # readable on BACKGROUND, and under BLACK
BLACK, RED = "#000000", "#c42b1c"

LARGEST = 700, 560  # width and height of the largest window at 100 %

FAMILIES = ("Segoe UI Variable Text", "Segoe UI", "DejaVu Sans")


log = logging.getLogger(__name__)


def new_root() -> tk.Tk:
    """The first window. On a test computer, Tcl sometimes could not read one of its own files, and then it could."""
    for _ in range(3):
        try:
            return tk.Tk()
        except tk.TclError as error:
            log.warning("Tk did not start, trying again: %s", error)
            time.sleep(0.05)
    return tk.Tk()


def fit(font: tkfont.Font, text: str, width: int, lines: int = 1) -> str:
    """Wrap text to at most `lines` lines of `width` pixels. An ellipsis marks what does not fit."""
    out: list[str] = []
    for paragraph in text.splitlines() if lines > 1 else [text]:
        rest = " ".join(paragraph.split())
        while rest and len(out) <= lines:
            end = _fitting(font, rest, width)
            if end < len(rest):
                end = max(rest.rfind(" ", 0, end + 1), 0) or end
            out.append(rest[:end])
            rest = rest[end:].lstrip()
    if len(out) > lines:
        out = out[:lines]
        out[-1] = out[-1][: _fitting(font, out[-1], width - font.measure("…"))] + "…"
    return "\n".join(out)


def _fitting(font: tkfont.Font, text: str, width: int) -> int:
    """How many characters fit in `width` pixels, at least 1."""
    if len(text) < width and font.measure(text) <= width:
        return len(text)
    lengths = range(1, min(len(text), max(width, 1)) + 1)
    return max(bisect.bisect_right(lengths, width, key=lambda n: font.measure(text[:n])), 1)


class Fonts:
    """One font per pixel size and weight. They stay alive: tkinter deletes a font when Python forgets it."""

    def __init__(self, root: tk.Tk):
        self._root = root
        self.larger = 1.0  # the size of the text that the user wants, times the scaling of the monitor
        self._made: dict[tuple[int, bool], tkfont.Font] = {}
        # Tk answers with another family when it does not have the one it was asked for.
        found = (f for f in FAMILIES if root.tk.call("font", "actual", (f, 12), "-family").casefold() == f.casefold())
        self._family = next(found, "TkDefaultFont")

    def monitor_at(self, x: int, y: int) -> tuple[Rect, float]:
        """Work area and scale of the monitor at, or nearest to, a screen point. The largest window still fits."""
        area, scale = win_style.monitor_at(self._root, x, y)
        most = min(area.width / LARGEST[0], area.height / LARGEST[1])
        return area, max(scale, min(scale * self.larger, most))

    def get(self, pixels: int, bold: bool = False) -> tkfont.Font:
        key = pixels, bold
        if key not in self._made:
            weight = "bold" if bold else "normal"
            self._made[key] = tkfont.Font(self._root, family=self._family, size=-pixels, weight=weight)
        return self._made[key]


class Window:
    """A top-level window that exists from startup and is only shown and hidden, so that showing is fast.

    Sizes in the code are pixels at 100 % scaling. The contents are built again when the window moves to a
    monitor with another scaling, because Tk itself knows one scaling only.
    """

    def __init__(self, root: tk.Tk, fonts: Fonts, borderless: bool = True, takes_focus: bool = True):
        self.top = top = tk.Toplevel(root, bg=BACKGROUND)
        self._fonts, self._takes_focus = fonts, takes_focus
        self.scale = 0.0
        self.visible = False
        self._before = 0  # the window that had the keyboard before this one
        top.withdraw()
        top.title("fastcursor")
        top.resizable(False, False)
        top.attributes("-topmost", True)
        if borderless:
            top.overrideredirect(True)
            top.configure(highlightthickness=1, highlightbackground=BORDER, highlightcolor=BORDER)

    def warm(self) -> None:
        """Show the window once outside the screen, so that Windows creates it and our styles can be set."""
        self.top.geometry("+-32000+-32000")
        self.adapt(0, 0)
        self.top.deiconify()
        self.top.update()
        self.handle = win_style.handle(self.top)
        win_style.decorate(self.handle)
        if not self._takes_focus:
            win_style.never_activate(self.handle)
        self.top.withdraw()

    def build(self, body: tk.Frame) -> None:
        raise NotImplementedError

    def adapt(self, x: int, y: int) -> Rect:
        """Fit the contents to the monitor at a screen point. Returns its work area."""
        area, scale = self._fonts.monitor_at(x, y)
        if scale != self.scale:
            self.scale = scale
            self.rebuild()
        return area

    def rebuild(self) -> None:
        for child in self.top.winfo_children():
            child.destroy()
        body = tk.Frame(self.top, bg=BACKGROUND)
        body.pack(fill="both", expand=True)
        self.build(body)
        self.top.update_idletasks()  # winfo_reqwidth() and winfo_reqheight() are right from here on

    def show(self, x: int, y: int, focus: tk.Widget | None = None) -> None:
        self.top.geometry(f"+{x}+{y}")
        if self.visible and not focus:
            return
        if focus and win_style.foreground() != self.handle:
            self._before = win_style.foreground()
        self.visible = True
        self.top.deiconify()  # on Windows this also raises the window
        if focus:
            focus.focus_force()
            win_style.activate(self.handle)

    def hide(self) -> None:
        """Hide, and give the keyboard back first when this window has it."""
        if not self.visible:
            return
        self.visible = False
        if self._takes_focus and win_style.foreground() == self.handle:
            win_style.activate(self._before)
        self.top.withdraw()

    # Parts

    def px(self, size: float) -> int:
        return round(size * self.scale)

    def font(self, size: int = 14, bold: bool = False) -> tkfont.Font:
        return self._fonts.get(self.px(size), bold)

    def frame(self, parent: tk.Misc, colour: str = BACKGROUND, **options) -> tk.Frame:
        return tk.Frame(parent, bg=colour, **options)

    def label(
        self, parent: tk.Misc, text: str = "", colour: str = TEXT, size: int = 14, bold: bool = False
    ) -> tk.Label:
        font = self.font(size, bold)
        return tk.Label(parent, text=text, fg=colour, bg=parent["bg"], font=font, anchor="w", justify="left",
                        padx=0, pady=0, bd=0)  # fmt: skip

    def button(
        self, parent: tk.Misc, text: str, command: Callable[[], object], main: bool = False, **options
    ) -> tk.Button:
        colour, hover, ink = (ACCENT, "#7dd3ff", BLACK) if main else (BUTTON, BUTTON_HOVER, TEXT)
        b = tk.Button(parent, text=text, command=command, font=self.font(), bg=colour, fg=ink, activebackground=hover,
                      activeforeground=ink, relief="flat", bd=0, padx=self.px(14), pady=self.px(4), cursor="hand2",
                      highlightthickness=self.px(2), highlightbackground=parent["bg"], highlightcolor=TEXT,
                      default="normal", **options)  # fmt: skip
        b.bind("<Enter>", lambda _: b.configure(bg=hover))
        b.bind("<Leave>", lambda _: b.configure(bg=colour))
        # Windows draws the ring in highlightcolor around the default button only.
        b.bind("<FocusIn>", lambda _: b.configure(default="active"))
        b.bind("<FocusOut>", lambda _: b.configure(default="normal"))
        return b

    def entry(self, parent: tk.Misc, size: int = 14, **options) -> tk.Entry:
        return tk.Entry(parent, font=self.font(size), bg=FIELD, fg=TEXT, relief="flat", bd=self.px(6),
                        insertbackground=TEXT, insertwidth=self.px(2), insertofftime=0, selectbackground=ACCENT,
                        selectforeground=BLACK, disabledbackground=BACKGROUND, disabledforeground=MUTED,
                        highlightthickness=self.px(2), highlightbackground=BORDER, highlightcolor=ACCENT,
                        **options)  # fmt: skip


class Rows:
    """Short lines of text, one below the other, of which one can be selected."""

    def __init__(self, window: Window, parent: tk.Misc, width: int, on_click: Callable[[int], object]):
        self._window, self._parent, self._width, self._on_click = window, parent, width, on_click
        self._labels: list[tk.Label] = []

    def show(self, lines: list[str], selected: int | None) -> None:
        for i in range(len(self._labels), len(lines)):
            label = self._window.label(self._parent)
            label.configure(padx=self._window.px(10), pady=self._window.px(6), cursor="hand2")
            label.bind("<Button-1>", lambda _, i=i: self._on_click(i))
            self._labels.append(label)
        width = self._window.px(self._width - 20)
        for i, label in enumerate(self._labels):
            if i >= len(lines):
                label.pack_forget()
                continue
            colours = {"bg": ACCENT, "fg": BLACK} if i == selected else {"bg": BACKGROUND, "fg": TEXT}
            label.configure(text=fit(self._window.font(), lines[i], width), **colours)
            label.pack(fill="x")
