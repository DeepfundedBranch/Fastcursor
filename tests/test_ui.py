"""The real tkinter interface. Needs a screen: on Linux run it with xvfb-run."""

import statistics
import sys
import threading
import time
import tkinter as tk

import pytest

from fastcursor.control import RunControl
from fastcursor.interfaces import RouteForm
from fastcursor.model import Mark, Rect, Status
from fastcursor.ui import marks, win_style, window
from fastcursor.ui.dialogs import IGNORE_S
from fastcursor.ui.tk_ui import TkUI

try:
    window.new_root().destroy()
except tk.TclError as error:
    if sys.platform == "win32":  # there is always a screen, so this is a real problem
        raise
    pytest.skip(f"no screen: {error}", allow_module_level=True)

# The method "thread": a hanging Tk main loop never runs the signal handler of the default method.
pytestmark = pytest.mark.timeout(30, method="thread")

SUGGESTIONS = ["open notepad", "open notepad and write {text}", "open paint", "never shown"]
_alive = []  # Tcl aborts the process when another thread frees an interpreter


def test_tk_gets_more_than_one_chance(monkeypatch):
    answers = [tk.TclError("Can't find a usable init.tcl"), tk.TclError("again"), "root"]

    def start():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(window.tk, "Tk", start)
    assert window.new_root() == "root"
    answers[:] = [tk.TclError("no screen")] * 4
    with pytest.raises(tk.TclError, match="no screen"):
        window.new_root()


def wait_for(condition, seconds=5.0):
    end = time.monotonic() + seconds
    while not (value := condition()):
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.002)
    return value


class Rig:
    """The test runs in its own thread and looks at the interface through the Tk thread."""

    def __init__(self):
        self.control = RunControl()
        self.commands: list[tuple[str, bool]] = []  # (text, was the box still visible)
        self.asked: list[str] = []
        self.ui = TkUI(self.control, self._command, self._suggest)
        self.box, self.panel, self.sign = self.ui._box, self.ui._panel, self.ui._sign
        self.dialog, self.form, self.marks = self.ui._dialog, self.ui._form, self.ui._marks
        _alive.append(self.ui)

    def _command(self, text):
        self.commands.append((text, self.box.visible))

    def _suggest(self, text):
        self.asked.append(text)
        return [s for s in SUGGESTIONS if s.startswith(text)]

    def tk(self, fn):
        """The result of fn in the Tk thread, after everything that was asked for before."""
        done, result = threading.Event(), []

        def work():
            self.ui._root.update()
            result.append(fn())
            done.set()

        self.ui.call(work)
        assert done.wait(5)
        return result[0]

    def key(self, window, *keys):
        for key in keys:
            self.tk(lambda key=key: window.top.focus_get().event_generate(f"<{key}>"))

    def type(self, window, text):
        self.key(window, *("Key-space" if c == " " else f"Key-{c}" for c in text))

    def texts(self, window):
        """Every visible text of a window."""

        def walk(widget):
            if isinstance(widget, tk.Label | tk.Button) and widget.winfo_ismapped():
                yield widget["text"]
            for child in widget.winfo_children():
                yield from walk(child)

        return self.tk(lambda: list(filter(None, walk(window.top))) if window.visible else [])

    def click(self, window, text):
        def find(widget):
            if isinstance(widget, tk.Button) and widget["text"].endswith(text):
                return widget
            return next(filter(None, map(find, widget.winfo_children())), None)

        self.tk(lambda: find(window.top).invoke())

    def ask(self, question, *args):
        """Start a question in another thread. Returns the list that gets the answer."""
        answer = []
        threading.Thread(target=lambda: answer.append(question(*args)), daemon=True).start()
        window = self.form if question == self.ui.edit_route else self.dialog
        wait_for(lambda: window.visible)
        self.tk(lambda: None)
        return answer

    def ready(self, window=None):
        """The dialog takes answers from now on."""
        self.tk(lambda: None)
        wait_for(lambda: time.monotonic() - (window or self.dialog)._opened > IGNORE_S)


@pytest.fixture
def run():
    """Runs a test body in a second thread while this one runs the interface."""

    def run(body, *args):
        rig, error = Rig(), []

        def driver():
            try:
                body(rig, *args)
            except BaseException as e:
                error.append(e)
            finally:
                rig.ui.close()

        thread = threading.Thread(target=driver)
        thread.start()
        rig.ui.mainloop()
        thread.join(5)
        if error:
            raise error[0]

    return run


# Threads


def test_call_works_from_many_threads_and_keeps_the_order(run):
    def body(rig):
        done = []

        def work(n):
            for i in range(200):
                rig.ui.call(lambda i=i: done.append((n, i)))

        threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        wait_for(lambda: len(done) == 1600)
        for n in range(8):
            assert [i for m, i in done if m == n] == list(range(200))

    run(body)


def test_an_error_in_the_tk_thread_does_not_stop_the_rest(run):
    def body(rig):
        rig.ui.call(lambda: 1 / 0)
        assert rig.tk(lambda: "alive") == "alive"

    run(body)


def test_an_idle_interface_uses_no_processor_time(run):
    def body(rig):
        rig.ui.show_box()
        wait_for(lambda: rig.box.visible)
        rig.ui.status(Status(state="idle"))
        rig.tk(lambda: None)
        start = time.process_time()
        time.sleep(1)
        assert time.process_time() - start < 0.05

    run(body)


def test_the_box_shows_fast(run):
    def body(rig):
        times = []
        for _ in range(20):
            ready = threading.Event()
            start = time.perf_counter()
            rig.ui.show_box()
            rig.ui.call(ready.set)
            assert ready.wait(5)
            times.append((time.perf_counter() - start) * 1000)
            assert rig.tk(lambda: rig.ui._root.focus_get()) is rig.box._entry
            rig.tk(rig.box.hide)
        print(f"show_box: median {statistics.median(times):.1f} ms, slowest {max(times):.1f} ms")
        assert statistics.median(times) < 100  # 1 ms on Linux. The limit leaves room for a slow test computer.

    run(body)


@pytest.mark.parametrize("state", ["running", "done"])
def test_close_with_a_pending_timer_of_the_panel(run, state):
    def body(rig):
        rig.ui.status(Status("goal", state=state, started=time.monotonic()))
        assert rig.tk(lambda: set(rig.panel._timers)) == {{"running": "tick", "done": "status"}[state]}

    run(body)  # raises what mainloop() raises


def test_close_with_an_open_dialog(run):
    answer = []

    def body(rig):
        answer.append(rig.ask(rig.ui.confirm, "Sure?"))
        rig.ui.notify("Saved.")
        assert rig.tk(lambda: rig.ui._root.tk.call("after", "info"))

    run(body)
    wait_for(lambda: answer[0])
    assert answer == [[False]]


# Command box


def test_enter_hides_the_box_and_then_sends_the_command(run):
    def body(rig):
        rig.ui.show_box()
        rig.type(rig.box, "open x")
        rig.key(rig.box, "Return")
        assert rig.commands == [("open x", False)]
        rig.ui.show_box()
        assert rig.tk(rig.box._text.get) == ""

    run(body)


def test_enter_on_an_empty_box_and_esc_send_nothing(run):
    def body(rig):
        rig.ui.show_box()
        rig.key(rig.box, "space", "Return")
        assert rig.box.visible
        rig.key(rig.box, "Escape")
        assert not rig.box.visible and not rig.commands

    run(body)


def test_the_box_hides_when_another_window_takes_the_keyboard(run):
    def body(rig):
        rig.ui.show_box()
        rig.tk(lambda: None)
        rig.ask(rig.ui.confirm, "Sure?")
        wait_for(lambda: not rig.box.visible)

    run(body)


def test_suggestions_follow_the_text_and_can_be_selected(run):
    def body(rig):
        rig.ui.show_box()
        rig.type(rig.box, "op")
        assert rig.asked == ["o", "op"]
        assert rig.texts(rig.box)[:3] == SUGGESTIONS[:3]
        rig.key(rig.box, "Down")
        assert rig.tk(rig.box._text.get) == "open notepad"
        rig.key(rig.box, "Down")
        rig.type(rig.box, "hi")  # goes to the place of {text}
        assert rig.tk(rig.box._text.get) == "open notepad and write hi"
        rig.key(rig.box, "Return")
        assert rig.commands == [("open notepad and write hi", False)]

    run(body)


def test_moving_through_suggestions_does_not_ask_for_new_ones(run):
    def body(rig):
        rig.ui.show_box()
        rig.type(rig.box, "o")
        rig.key(rig.box, "Down", "Down", "Down", "Down", "Up", "Up", "Up")
        assert rig.tk(rig.box._text.get) == "o"
        assert rig.asked == ["o"]

    run(body)


def test_up_and_down_go_through_the_history(run):
    def body(rig):
        for command in ("a", "b", "b", "c"):
            rig.ui.show_box()
            rig.type(rig.box, command)
            rig.key(rig.box, "Return")
        rig.ui.show_box()
        rig.type(rig.box, "z")
        seen = []
        for key in ("Up", "Up", "Up", "Up", "Down", "Down", "Down"):
            rig.key(rig.box, key)
            seen.append(rig.tk(rig.box._text.get))
        assert seen == ["c", "b", "a", "a", "b", "c", "z"]

    run(body)


def test_the_box_tells_that_a_command_is_running(run):
    def body(rig):
        rig.ui.show_box()
        rig.ui.status(Status(state="running"))
        assert "A command is still running." in rig.texts(rig.box)
        rig.ui.status(Status(state="done"))
        assert "A command is still running." not in rig.texts(rig.box)

    run(body)


# Status panel


def test_the_panel_shows_the_facts_of_the_status(run):
    def body(rig):
        status = Status("write a letter", "Open Notepad", 3, 7, "haiku", 4, "running", "", time.monotonic() - 75)
        rig.ui.status(status)
        status.goal = "changed later"
        texts = rig.texts(rig.panel)
        assert {"Running", "3/7", "1:15 min", "write a letter", "Open Notepad", "haiku\nClaude calls today: 4"} <= {
            *texts
        }
        rig.ui.status(Status("write a letter", "Open Notepad", 3, 0, "", 0, "running"))
        assert rig.texts(rig.panel) == [
            "Running", "write a letter", "Open Notepad", "Claude calls today: 0", "Pause", "Stop"
        ]  # fmt: skip

    run(body)


def test_the_elapsed_time_runs_only_while_the_command_runs(run):
    def body(rig):
        rig.ui.status(Status(state="running", started=time.monotonic()))
        first = rig.tk(lambda: rig.panel._elapsed["text"])
        wait_for(lambda: rig.tk(lambda: rig.panel._elapsed["text"]) != first)
        rig.control.pause()
        wait_for(lambda: "Paused" in rig.texts(rig.panel))
        stopped = rig.tk(lambda: rig.panel._elapsed["text"])
        time.sleep(0.5)
        assert rig.tk(lambda: rig.panel._elapsed["text"]) == stopped

    run(body)


def test_pause_resume_and_stop_reach_the_control(run):
    def body(rig):
        rig.ui.status(Status(state="running"))
        rig.click(rig.panel, "Pause")
        assert rig.control.paused
        texts = rig.texts(rig.panel)
        assert "Paused" in texts and "You moved the mouse." not in texts
        rig.click(rig.panel, "Resume")
        assert not rig.control.paused and "Running" in rig.texts(rig.panel)
        rig.click(rig.panel, "Stop")
        assert rig.control.stopped

    run(body)


def test_a_pause_shows_its_reason(run):
    def body(rig):
        rig.ui.status(Status(state="running"))
        rig.control.pause()  # as the pointer guard does
        wait_for(lambda: "You moved the mouse." in rig.texts(rig.panel))
        rig.ui.status(Status(state="paused", message="Another window came to the front."))
        texts = rig.texts(rig.panel)
        assert "Another window came to the front." in texts and "You moved the mouse." not in texts

    run(body)


def test_a_result_hides_after_a_while_and_an_error_after_a_click(run, monkeypatch):
    monkeypatch.setattr("fastcursor.ui.panel.reading_ms", lambda text: 200)

    def body(rig):
        rig.ui.status(Status("goal", state="done", message="Done."))
        assert rig.texts(rig.panel)[:2] == ["Done", "goal"]
        wait_for(lambda: not rig.panel.visible)

        rig.ui.status(Status("goal", state="failed", message="It did not work."))
        rig.ui.notify("It did not work.", error=True)
        rig.ui.notify("Saved.")
        assert rig.texts(rig.panel).count("It did not work.") == 1
        wait_for(lambda: "Saved." not in rig.texts(rig.panel))
        assert "Failed" in rig.texts(rig.panel)
        rig.tk(lambda: rig.panel._goal.event_generate("<Button-1>"))
        assert not rig.panel.visible

    run(body)


def test_errors_add_up_until_the_next_command(run):
    def body(rig):
        rig.ui.status(Status(state="running", started=1))
        rig.ui.notify("first", error=True)
        rig.ui.notify("second", error=True)
        rig.ui.status(Status(state="running", started=1, step="next step"))
        assert "first\nsecond" in rig.texts(rig.panel)
        rig.ui.status(Status(state="running", started=2))
        assert "first\nsecond" not in rig.texts(rig.panel)

    run(body)


def test_the_panel_and_the_sign_leave_the_keyboard_alone(run):
    def body(rig):
        rig.ui.show_box()
        rig.ui.status(Status(state="running"))
        rig.ui.notify("text", error=True)
        rig.ui.set_recording(True, lambda: None)
        assert "● Recording" in rig.texts(rig.sign)
        rig.type(rig.box, "o")
        assert rig.box.visible and rig.tk(rig.box._text.get) == "o"

    run(body)


def test_the_recording_sign(run):
    def body(rig):
        stops = []
        rig.ui.set_recording(True, lambda: stops.append(1))
        assert rig.texts(rig.sign) == ["● Recording", "Stop"]
        rig.click(rig.sign, "Stop")
        assert stops == [1]
        rig.ui.set_recording(False)
        assert not rig.texts(rig.sign)

    run(body)


def test_the_dictating_sign(run):
    def body(rig):
        stops = []
        rig.ui.set_dictating(True, lambda: stops.append(1))
        assert rig.texts(rig.ui._dictating) == ["● Dictating", "Stop"]
        rig.click(rig.ui._dictating, "Stop")
        rig.ui.set_dictating(False)
        assert stops == [1] and not rig.texts(rig.ui._dictating)

    run(body)


def test_the_listening_sign(run):
    def body(rig):
        rig.ui.set_listening(True)
        assert rig.texts(rig.ui._listening) == ["● Listening"]
        rig.ui.set_listening(False)
        assert not rig.texts(rig.ui._listening)

    run(body)


# Marks


def drawn(rig):
    """The texts of the marks, and how many circles and areas there are."""

    def look():
        areas, lines = (layer.canvas for layer in rig.marks.layers)
        kinds = [lines.type(i) for i in lines.find_all()]
        texts = [lines.itemcget(i, "text") for i in lines.find_all() if lines.type(i) == "text"]
        return texts, (kinds.count("oval") + kinds.count("polygon")) // 2, len(areas.find_all())

    return rig.tk(look)


def test_marks_are_shown_and_taken_away(run):
    def body(rig):
        rig.ui.mark(Mark("note", "Press Save"))
        rig.ui.mark(Mark("circle", "Here", Rect(100, 100, 180, 130)))
        rig.ui.mark(Mark("circle", "", Rect(100, 300, 500, 330)))  # long, so its ends are round
        rig.ui.mark(Mark("highlight", "", Rect(100, 400, 200, 430)))
        assert drawn(rig) == (["Claude", "Press Save", "Claude", "Here"], 2, 1)
        assert all(layer.visible for layer in rig.marks.layers)
        rig.ui.unmark(notes=False)
        assert drawn(rig) == (["Claude", "Press Save"], 0, 0)
        assert not rig.marks.layers[0].visible
        rig.ui.unmark()
        assert drawn(rig) == ([], 0, 0) and not any(layer.visible for layer in rig.marks.layers)

    run(body)


def test_the_window_of_the_marks_is_where_they_are(run):
    def body(rig):
        rig.ui.mark(Mark("highlight", "", Rect(100, 200, 300, 260)))
        layer = rig.marks.layers[0]
        place = rig.tk(lambda: (layer.top.winfo_rootx(), layer.top.winfo_rooty(), layer.top.winfo_width()))
        assert place == (95, 195, 210)
        # The same point on the canvas and on the screen.
        assert rig.tk(lambda: (layer.canvas.canvasx(5), layer.canvas.canvasy(5))) == (100, 200)

    run(body)


@pytest.mark.parametrize("area", [Rect(0, 0, 60, 20), Rect(900, 700, 1020, 766), Rect(0, 0, 1024, 768)])
def test_the_text_of_a_mark_stays_on_the_monitor(run, monkeypatch, area):
    monkeypatch.setattr(win_style, "monitor_at", lambda window, x, y: (Rect(0, 0, 1024, 728), 1.0))

    def body(rig):
        text = "A long text that needs more than one line, because it explains what this button does."
        for kind in ("circle", "highlight", "note"):
            box = rig.tk(lambda kind=kind: rig.marks._text(Mark(kind, text, area), area, 0, [])).box
            assert box.left >= 0 and box.top >= 0 and box.right <= 1024 and box.bottom <= 728

    run(body)


def test_texts_of_neighbours_do_not_cover_each_other(run):
    def body(rig):
        for x in (300, 340, 380):
            rig.ui.mark(Mark("circle", "One of three buttons", Rect(x, 300, x + 24, 324)))

        def frames():
            canvas = rig.marks.layers[1].canvas
            return [Rect(*map(int, canvas.coords(i))) for i in canvas.find_all() if canvas.type(i) == "rectangle"]

        one, two, three = rig.tk(frames)
        assert not any(marks._overlap(a, b) for a, b in ((one, two), (two, three), (one, three)))

    run(body)


def test_marks_go_away_by_themselves(run, monkeypatch):
    monkeypatch.setattr(marks, "SHOW_MS", 0)
    monkeypatch.setattr(marks, "reading_ms", lambda text: 150)

    def body(rig):
        rig.ui.mark(Mark("note", "Press Save"))
        assert drawn(rig)[0]
        wait_for(lambda: not rig.marks.shown)
        assert drawn(rig) == ([], 0, 0)

    run(body)


def test_marks_of_a_window_that_moves_go_away(run, monkeypatch):
    front = [(7, Rect(0, 0, 500, 500))]
    monkeypatch.setattr(marks, "_front", lambda: front[0])

    def body(rig):
        rig.ui.mark(Mark("note", "Press Save"))
        rig.ui.mark(Mark("circle", "", Rect(100, 100, 180, 130)))
        time.sleep(0.5)
        assert len(rig.marks.shown) == 2
        front[0] = (7, Rect(10, 0, 510, 500))
        wait_for(lambda: len(rig.marks.shown) == 1)
        assert rig.marks.shown == [Mark("note", "Press Save")]

    run(body)


@pytest.mark.parametrize("status", [Status(state="running", started=2.0), Status(state="stopped", started=1.0)])
def test_the_next_command_and_stop_take_the_marks_away(run, status):
    def body(rig):
        rig.ui.status(Status(state="running", started=1.0))
        rig.ui.mark(Mark("note", "Press Save"))
        rig.ui.status(Status(state="running", started=1.0, step="Click"))
        rig.ui.status(Status(state="done", started=1.0))
        assert drawn(rig)[0]
        rig.ui.status(status)
        assert drawn(rig) == ([], 0, 0)

    run(body)


# Questions


@pytest.mark.parametrize(
    ("keys", "expected"),
    [(["Return"], False), (["Escape"], False), (["n"], False), (["Tab", "space"], False), (["Control-y"], None),
     (["y"], True), (["Y"], True), (["Alt-y"], True)],
)  # fmt: skip
def test_confirm_keys(run, keys, expected):
    def body(rig):
        answer = rig.ask(rig.ui.confirm, "Send it?", "To: everyone")
        rig.ready()
        rig.key(rig.dialog, *keys)
        if expected is None:
            assert rig.dialog.visible
        else:
            wait_for(lambda: answer)
            assert answer == [expected] and not rig.dialog.visible

    run(body)


def test_confirm_ignores_what_was_typed_when_it_opened(run):
    def body(rig):
        answer = rig.ask(rig.ui.confirm, "Send it?")
        rig.key(rig.dialog, "y", "Return", "Escape")
        early = time.monotonic() - rig.dialog._opened < IGNORE_S
        assert rig.dialog.visible or not early
        rig.ready()
        rig.click(rig.dialog, "Yes")
        wait_for(lambda: answer)
        assert answer == [True] or not early

    run(body)


@pytest.mark.parametrize(
    ("keys", "expected"),
    [(["Return"], 0), (["Down", "Down", "Up", "Return"], 1), (["Key-3"], 2), (["Key-9"], 8), (["Escape"], None),
     (["Down"] * 20 + ["Return"], 11), (["Key-0", "Up", "Return"], 0)],
)  # fmt: skip
def test_choose_keys(run, keys, expected):
    def body(rig):
        answer = rig.ask(rig.ui.choose, "Which one?", [f"option {n}" for n in range(1, 13)])
        rig.ready()
        rig.key(rig.dialog, *keys)
        wait_for(lambda: answer)
        assert answer == [expected]

    run(body)


def test_choose_by_click(run):
    def body(rig):
        answer = rig.ask(rig.ui.choose, "Which one?", ["a", "b", "c"])
        rig.ready()
        rig.tk(lambda: rig.dialog._question._rows._labels[1].event_generate("<Button-1>"))
        wait_for(lambda: answer)
        assert answer == [1]

    run(body)


def test_two_questions_are_asked_one_after_the_other(run):
    def body(rig):
        first = rig.ask(rig.ui.confirm, "First?")
        second = rig.ask(rig.ui.confirm, "Second?")
        assert "First?" in rig.texts(rig.dialog)
        rig.ready()
        rig.key(rig.dialog, "y")
        wait_for(lambda: first and "Second?" in rig.texts(rig.dialog))
        rig.ready()
        rig.key(rig.dialog, "n")
        wait_for(lambda: second)
        assert (first, second) == ([True], [False])

    run(body)


def test_a_question_from_the_tk_thread_does_not_lock_up(run):
    def body(rig):
        answer = []
        rig.ui.call(lambda: answer.append(rig.ui.confirm("Sure?")))
        wait_for(lambda: rig.dialog.visible)
        rig.ready()
        rig.key(rig.dialog, "y")
        wait_for(lambda: answer)
        assert answer == [True]

    run(body)


def test_stop_and_close_answer_open_questions(run):
    def body(rig):
        answer = rig.ask(rig.ui.confirm, "Sure?")
        rig.control.stop()
        wait_for(lambda: answer)
        assert answer == [False] and not rig.dialog.visible
        assert rig.ui.confirm("Again?") is False and rig.ui.choose("Which?", ["a"]) is None  # still stopped

        rig.control.begin()
        first, second = rig.ask(rig.ui.confirm, "Open"), rig.ask(rig.ui.confirm, "Waiting")
        rig.ui.close()
        wait_for(lambda: first and second)
        assert (first, second) == ([False], [False])
        assert rig.ui.confirm("After the end?") is False

    run(body)


def test_a_stop_while_the_question_opens_counts(run):
    def body(rig):
        show = rig.dialog.show
        rig.dialog.show = lambda *args: (rig.control.stop(), show(*args))
        assert rig.ui.confirm("Sure?") is False

    run(body)


# Save form

TYPED = [("query", "cats"), ("text2", "a")]


def form(rig, template, typed=TYPED):
    answer = rig.ask(rig.ui.edit_route, "", template, ["Open Notepad", "Type"], typed)
    rig.ready(rig.form)
    return answer, rig.form._question


def edit(rig, entry, text):
    def work():
        entry.focus_set()
        entry.update()
        entry.delete(0, "end")
        entry.insert(0, text)
        entry.event_generate("<KeyRelease>", keysym="a")

    rig.tk(work)


def test_the_form_makes_parameters(run):
    def body(rig):
        answer, question = form(rig, "Save Cats and a dog")
        query, a = question._typed
        rig.tk(query._toggle)
        assert rig.tk(lambda: question.template) == "Save {query} and a dog"
        rig.tk(a._toggle)  # the word, not the letter in "Save"
        assert rig.tk(lambda: question.template) == "Save {query} and {text2} dog"
        rig.tk(a._toggle)
        edit(rig, query._entry, "animal")
        assert rig.tk(lambda: question.template) == "Save {animal} and a dog"
        rig.key(rig.form, "Return")
        wait_for(lambda: answer)
        assert answer == [RouteForm("Save {animal} and a dog", "Save {animal} and a dog", {"animal": "cats"})]

    run(body)


def test_the_question_of_the_save_form_opens_after_stop_and_stays(run):
    def body(rig):
        rig.control.stop()  # the last command was stopped, and no new one started
        answer = []
        ask = lambda: answer.append(rig.ui.confirm("Replace it?", saving=True))  # noqa: E731
        threading.Thread(target=ask, daemon=True).start()
        wait_for(lambda: rig.form.visible)
        rig.ready(rig.form)
        time.sleep(0.2)
        assert rig.form.visible and not answer
        rig.key(rig.form, "y")
        wait_for(lambda: answer)
        assert answer == [True]

    run(body)


def test_the_next_command_and_its_stop_leave_the_form_alone(run):
    def body(rig):
        rig.control.stop()  # the Stop key also ends a recording, which opens the form
        answer, question = form(rig, "")
        edit(rig, question._template, "tidy up")
        rig.control.begin()
        sure = rig.ask(rig.ui.confirm, "Sure?")
        assert rig.dialog.visible and rig.form.visible
        rig.control.stop()
        wait_for(lambda: sure)
        time.sleep(0.2)
        assert sure == [False] and rig.form.visible and not answer
        rig.click(rig.form, "Save")
        wait_for(lambda: answer)
        assert answer[0].template == "tidy up"

    run(body)


def test_the_form_starts_with_the_parameters_of_the_template(run):
    def body(rig):
        answer, question = form(rig, "find {query}")
        edit(rig, question._name, "Find it")
        rig.click(rig.form, "Save")
        wait_for(lambda: answer)
        assert answer == [RouteForm("Find it", "find {query}", {"query": "cats"})]

    run(body)


def test_the_form_proposes_typed_text_when_the_user_leaves_the_command(run):
    def body(rig):
        answer, question = form(rig, "", [("text", "cats"), ("text2", "cats and dogs"), ("text3", "tube")])
        rig.type(rig.form, "search Cats and dogs on youtube")
        assert rig.tk(lambda: question.template) == "search Cats and dogs on youtube"  # not while typing
        rig.tk(question._name.focus_set)
        assert rig.tk(lambda: question.template) == "search {text2} on youtube"
        assert [t.used for t in question._typed] == [False, True, False]
        assert any("{text2}. Save, or clear" in t.replace("\n", " ") for t in rig.texts(rig.form))
        rig.click(rig.form, "Save")
        wait_for(lambda: answer)
        assert answer[0].params == {"text2": "cats and dogs"}

    run(body)


def test_the_first_save_shows_the_proposal_and_unticking_wins(run):
    def body(rig):
        answer, question = form(rig, "", [("text", "cats")])
        edit(rig, question._template, "search Cats on youtube")
        rig.key(rig.form, "Return")
        assert rig.tk(lambda: question.template) == "search {text} on youtube" and not answer
        rig.tk(question._typed[0]._toggle)
        assert rig.tk(lambda: question.template) == "search Cats on youtube"
        rig.tk(question._name.focus_set)
        rig.key(rig.form, "Return")
        wait_for(lambda: answer)
        assert (answer[0].template, answer[0].params) == ("search Cats on youtube", {})

    run(body)


def test_a_name_in_braces_ticks_its_text(run):
    def body(rig):
        answer, question = form(rig, "", [("text", "cats"), ("text2", "dogs")])
        edit(rig, question._template, "search {text} on youtube")
        assert [t.used for t in question._typed] == [True, False]
        edit(rig, question._template, "search cats on youtube")  # a change of mind: proposed again
        rig.key(rig.form, "Return")
        assert rig.tk(lambda: question.template) == "search {text} on youtube" and not answer
        rig.key(rig.form, "Return")
        wait_for(lambda: answer)
        assert answer[0].params == {"text": "cats"}

    run(body)


def test_the_form_does_not_propose_a_command_without_a_word(run):
    def body(rig):
        answer, question = form(rig, "", [("text", " cats")])
        edit(rig, question._template, "cats")
        rig.key(rig.form, "Return")
        wait_for(lambda: answer)
        assert (answer[0].template, answer[0].params) == ("cats", {})

    run(body)


def test_looking_at_another_window_changes_nothing_in_the_form(run):
    def body(rig):
        _, question = form(rig, "", [("text", "cats")])
        edit(rig, question._template, "search cats")
        rig.ask(rig.ui.confirm, "Sure?")  # takes the keyboard
        assert rig.tk(lambda: question.template) == "search cats"

    run(body)


def test_the_form_explains_what_is_wrong_and_does_not_save(run):
    def body(rig):
        answer, question = form(rig, "find something")
        query, a = question._typed

        def problem():
            rig.click(rig.form, "Save")
            assert not answer
            return rig.tk(lambda: question._problem["text"].replace("\n", " "))

        rig.tk(query._toggle)
        assert problem() == 'Write {query} in the command, at the place of "cats", or clear its check mark.'
        edit(rig, query._entry, "My query")
        assert "is not a parameter name" in problem()
        edit(rig, query._entry, "query")
        edit(rig, question._template, "{query}")
        assert "at least one word" in problem()
        edit(rig, question._template, "find {query} {other}")
        assert "{other}" in problem()
        edit(rig, question._template, "find {query} {query}")
        assert "once" in problem()
        edit(rig, question._template, " ")
        assert problem() == "Enter the command that starts this route."
        rig.tk(a._toggle)
        edit(rig, a._entry, "query")
        assert problem() == 'Two parameters have the name "query".'
        rig.key(rig.form, "Escape")
        wait_for(lambda: answer)
        assert answer == [None]

    run(body)


# Look


def test_long_text_gets_an_ellipsis(run):
    def body(rig):
        font = rig.tk(lambda: rig.panel.font())

        def check():
            for lines in (1, 3):
                text = window.fit(font, "several words " * 40 + "x" * 400, 200, lines)
                assert text.endswith("…") and len(text.split("\n")) == lines
                assert all(font.measure(line) <= 200 for line in text.split("\n"))
            assert window.fit(font, "short  text\nhere", 500) == "short text here"
            assert window.fit(font, "short  text\nhere", 500, 2) == "short text\nhere"
            assert window.fit(font, "x" * 400, 200, 50).replace("\n", "") == "x" * 400
            return True

        assert rig.tk(check)
        rig.ui.notify("word " * 1000, error=True)
        assert rig.tk(rig.panel.top.winfo_width) < 420

    run(body)


def test_the_box_adapts_to_the_monitor_with_the_pointer(run, monkeypatch):
    monitors = iter([(Rect(0, 0, 1000, 800), 1.0), (Rect(-900, 40, 0, 700), 1.5)])

    def body(rig):
        monkeypatch.setattr(win_style, "monitor_at", lambda *_: next(monitors))
        rig.ui.show_box()
        small = rig.tk(rig.box.top.winfo_width)
        rig.tk(rig.box.hide)
        rig.ui.show_box()
        wide = rig.tk(rig.box.top.winfo_width)
        assert wide == pytest.approx(small * 1.5, rel=0.01)
        assert rig.tk(rig.box.top.winfo_x) == pytest.approx(-450 - wide / 2, abs=2)

    run(body)


# Windows only


@pytest.mark.skipif(sys.platform != "win32", reason="window styles exist on Windows only")
def test_windows_get_their_styles_and_the_keyboard_goes_back(run):
    def body(rig):
        rig.ask(rig.ui.edit_route, "", "", [], [])  # some window that has the keyboard
        assert win_style.foreground() == rig.form.handle
        rig.ui.status(Status(state="running"))
        rig.ui.set_recording(True, None)
        rig.tk(lambda: None)
        assert win_style.foreground() == rig.form.handle
        for quiet in (rig.panel, rig.sign):
            style = win_style._get_long(quiet.handle, win_style.GWL_EXSTYLE)
            assert style & win_style.WS_EX_NOACTIVATE and style & win_style.WS_EX_TOOLWINDOW
            # What Windows asks before a click. Tk alone answers "activate", and Pause would take the keyboard.
            proc = win_style._get_long(quiet.handle, win_style.GWLP_WNDPROC)
            question = (proc, quiet.handle, win_style.WM_MOUSEACTIVATE, quiet.handle, 1)
            assert rig.tk(lambda question=question: win_style._call_proc(*question)) == win_style.MA_NOACTIVATE
        rig.ui.show_box()
        rig.tk(lambda: None)
        assert win_style.foreground() == rig.box.handle
        rig.tk(rig.box.hide)
        assert win_style.foreground() == rig.form.handle

    run(body)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_the_monitor_of_a_point():
    area, scale = win_style.monitor_at(None, 0, 0)
    assert area.width > 100 and area.height > 100 and scale >= 1


# Without hands, and with larger text


@pytest.mark.parametrize(
    ("words", "sure", "expected"),
    [
        ("Yes.", True, [True]),
        ("Yes, please", True, [True]),
        ("Yes.", False, []),  # somebody else in the room can say that
        ("Yes, that film was good", True, []),
        ("No.", False, [False]),
        ("Cancel", True, [False]),
        ("open notepad", True, []),
    ],
)
def test_confirm_by_voice(run, words, sure, expected):
    def body(rig):
        rig.ui.set_voice(True, "computer")
        answer = rig.ask(rig.ui.confirm, "Send it?", "To: everyone")
        assert 'You can say "computer, yes" or "computer, no".' in rig.texts(rig.dialog)
        assert not rig.ui.answer(words, sure, time.monotonic() - 60)  # said before the question came
        rig.ready()
        assert rig.ui.answer(words, sure, time.monotonic()) == bool(expected)
        if expected:
            wait_for(lambda: answer)
        assert answer == expected and rig.dialog.visible != bool(expected)

    run(body)


@pytest.mark.parametrize(
    ("words", "sure", "expected"),
    [("Two.", True, [1]), ("the first one", True, [0]), ("Mail", True, [2]), ("two", False, []), ("four", True, []),
     ("cancel", False, [None])],
)  # fmt: skip
def test_choose_by_voice(run, words, sure, expected):
    def body(rig):
        answer = rig.ask(rig.ui.choose, "Which one?", ["Maps", "Music", "Mail"])
        rig.ready()
        assert rig.ui.answer(words, sure, time.monotonic()) == bool(expected)
        if expected:
            wait_for(lambda: answer)
        assert answer == expected

    run(body)


def test_the_save_form_by_voice(run):
    def body(rig):
        answer = rig.ask(rig.ui.edit_route, "Mail", "open my mail", ["Open Mail"], [])
        rig.ready(rig.form)
        assert not rig.ui.answer("cancel", False, time.monotonic()) and rig.form.visible
        assert rig.ui.answer("Save it.", True, time.monotonic())
        wait_for(lambda: answer)
        assert answer == [RouteForm("Mail", "open my mail", {})]
        assert not rig.ui.answer("yes", True, time.monotonic())  # nothing is asked any more

    run(body)


def test_the_box_tells_when_it_closes(run):
    def body(rig):
        closed = []
        rig.ui.set_voice(True, "")
        rig.ui.show_box(lambda: closed.append(1))
        wait_for(lambda: rig.box.visible)
        assert any(text.startswith("Type, or just speak.") for text in rig.texts(rig.box)) and not closed
        rig.ui.hide_box()
        assert rig.tk(lambda: (rig.box.visible, closed)) == (False, [1])
        rig.ui.show_box()
        rig.tk(rig.box.hide)
        assert closed == [1]

    run(body)


def numbers_on(rig):
    layer = rig.ui._numbers.layer

    def look():
        canvas = layer.canvas
        texts = [canvas.itemcget(i, "text") for i in canvas.find_all() if canvas.type(i) == "text"]
        return texts, list(rig.ui._numbers.boxes), layer.visible

    return rig.tk(look)


def test_numbers(run):
    def body(rig):
        same = Rect(100, 100, 300, 130)
        rig.ui.numbers([Rect(10, 10, 60, 30), same, same, same, Rect(100, 300, 104, 304)])
        texts, boxes, visible = numbers_on(rig)
        assert texts == ["1", "2", "3", "4", "5"] and visible
        assert not any(marks._overlap(a, b) for i, a in enumerate(boxes) for b in boxes[:i])
        assert boxes[1].left == 100 and marks._overlap(boxes[4], Rect(100, 300, 104, 304))
        rig.ui.numbers([])
        assert numbers_on(rig) == ([], [], False)

    run(body)


def test_numbers_go_away_with_their_window(run, monkeypatch):
    front = [(1, Rect(0, 0, 500, 500))]
    monkeypatch.setattr(marks, "_front", lambda: front[0])

    def body(rig):
        rig.ui.numbers([Rect(10, 10, 60, 30)])
        assert numbers_on(rig)[2]
        front[0] = 1, Rect(50, 0, 550, 500)
        wait_for(lambda: not rig.ui._numbers.layer.visible)

    run(body)


def test_many_numbers_are_quick(run):
    def body(rig):
        places = [Rect(x * 40, y * 40, x * 40 + 30, y * 40 + 30) for y in range(12) for x in range(20)]
        start = time.perf_counter()
        rig.ui.numbers(places)
        assert len(numbers_on(rig)[0]) == 240 and time.perf_counter() - start < 1

    run(body)


def test_larger_text(run, monkeypatch):
    monkeypatch.setattr(win_style, "monitor_at", lambda *_: (Rect(0, 0, 1920, 1040), 1.0))

    def body(rig):
        rig.ui.set_text_size(100)
        rig.ui.notify("a message", error=True)
        rig.tk(lambda: None)
        normal = rig.panel.top.winfo_reqwidth()
        rig.ui.set_text_size(150)
        rig.tk(lambda: None)
        assert rig.ui.text_size() == 150 and rig.panel.top.winfo_reqwidth() == pytest.approx(normal * 1.5, rel=0.05)
        rig.ui.set_text_size(225)
        rig.tk(lambda: None)
        assert 1.5 < rig.panel.scale < 1.9  # the largest window must still fit
        rig.ui.set_text_size(0)
        rig.tk(lambda: None)
        assert rig.ui.text_size() == round(win_style.text_scale() * 100)

    run(body)


def test_a_long_answer_is_shown_whole(run):
    def body(rig):
        answer = "The page is about cats. " * 12
        rig.ui.status(Status(goal="what is this", state="done", message=answer))
        shown = " ".join(" ".join(rig.texts(rig.panel)).split())
        assert answer.strip() in shown and "…" not in shown

    run(body)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_the_accessibility_settings_of_windows():
    assert 1 <= win_style.text_scale() <= 2.25
    assert 1000 <= win_style.message_ms() <= 300_000
