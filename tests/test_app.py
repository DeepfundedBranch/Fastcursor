import threading
import time

import pytest
from fakes import FakeBackend, FakeBrowser, FakeDesktop, FakeUI, element

import fastcursor.app
from fastcursor import config
from fastcursor.app import App, SingleInstance
from fastcursor.claude.usage import Usage
from fastcursor.errors import FastcursorError
from fastcursor.interfaces import RouteForm
from fastcursor.model import AppEntry, Mark, RecordedEvent, Route, Step


class ShellUI(FakeUI):
    """FakeUI plus the window methods that only the app uses."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.boxes, self.recording, self.closed = 0, False, threading.Event()
        self.listening, self.dictating = [], False
        self.box_open, self.size, self.wake = False, 100, None
        self.question, self.said = None, []  # answer() gets one, and takes `question`

    def show_box(self, on_close=None):
        self.boxes += 1
        self.box_open = True

    def hide_box(self):
        self.box_open = False

    def answer(self, words, sure, since):
        self.said.append((words, sure))
        taken = self.question is not None and (sure or words == "no")
        self.question = None if taken else self.question
        return taken

    def set_voice(self, box, wake):
        self.wake = wake

    def set_text_size(self, percent):
        self.size = percent or 100

    def text_size(self):
        return self.size

    def set_recording(self, on, on_stop):
        self.recording = on

    def set_dictating(self, on, on_stop):
        self.dictating, self.stop_dictating = on, on_stop

    def set_listening(self, on):
        self.listening.append(on)

    def mainloop(self):
        self.closed.wait(10)

    def close(self):
        self.closed.set()


def wait_for(condition, limit=5):
    end = time.monotonic() + limit
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.005)


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(fastcursor.app, "TAP_S", 0)  # every press of the talk key counts as holding it
    apps = []

    def _make(backend=None, ui=None, voice=None, **desktop):
        settings = config.load(tmp_path / "data")
        ui = ui or ShellUI()
        desk = FakeDesktop(**desktop)
        app = App(
            settings, desk, FakeBrowser(), backend or FakeBackend(), Usage(settings.usage_file), lambda *a: ui, voice
        )
        app.browser.connected = False
        apps.append(app)
        return app

    yield _make
    for app in apps:
        app.close()


def test_builtin_command_runs_without_claude(make):
    app = make(apps=[AppEntry("Notepad", "notepad")])
    app.start()
    app.submit("open notepad")
    wait_for(lambda: not app._busy.is_set())
    assert ("launch", "Notepad") in app.desktop.log
    assert app.backend.calls == []


def test_hotkeys_open_the_box_and_stop(make):
    app = make()
    app.start()
    app.desktop.hotkeys[app.settings.hotkey]()
    assert app.ui.boxes == 1
    app.ui.mark(Mark("note", "Press Save"))
    app.desktop.hotkeys[app.settings.stop_hotkey]()
    assert app.control.stopped and app.ui.marks == []


def test_no_box_over_a_running_command(make):
    app = make()
    app.start()
    app._busy.set()
    app.open_box()
    assert app.ui.boxes == 0 and "still running" in app.ui.notes[-1]


def test_a_full_screen_game_ends_a_recording_and_sees_no_form(make):
    app = make(ui=ShellUI(form=RouteForm("Copy", "copy my notes", {})))
    app.start()
    app.start_recording()
    app.desktop.recording(RecordedEvent("key", keys="ctrl+c"))
    app.desktop.d3d_fullscreen = True
    app.guard._on_fullscreen()  # what the guard does at its next look
    assert app._events is None
    time.sleep(0.05)
    assert not app.ui.asked  # the form waits until the game has gone
    app.desktop.d3d_fullscreen = False
    wait_for(lambda: app.store.routes)


def test_an_open_chrome_is_found_at_the_start_and_with_the_box(make):
    app = make()
    looks = []

    def connect():
        looks.append(threading.current_thread().name)
        app.browser.connected = len(looks) == 2
        return app.browser.connected

    app.browser.connect_running = connect
    app.start()
    wait_for(lambda: len(looks) == 1)
    app.open_box()
    wait_for(lambda: len(looks) == 2)
    app.open_box()
    assert looks == ["find-chrome"] * 2  # never in the thread of the interface, and not when it is connected


def test_claude_success_can_be_saved_and_replayed_without_claude(make):
    save = element("button", "Save")
    ui = ShellUI(form=RouteForm("Save it", "store the file", {}))
    app = make(FakeBackend("click 1\ndone Saved."), ui, screen=[save])
    app.start()
    app.submit("store the file")
    wait_for(lambda: not app._busy.is_set())
    assert ("click", "Save", "left", 1) in app.desktop.log
    wait_for(lambda: app.store.routes)  # the form has its own thread
    assert [r.template for r in app.store.routes] == ["store the file"]
    app.desktop.log.clear()
    app.submit("store the file")
    wait_for(lambda: not app._busy.is_set())
    assert ("click", "Save", "left", 1) in app.desktop.log
    assert len(app.backend.calls) == 1


def test_does_not_start_as_administrator(make):
    app = make()
    app.desktop.elevated = True
    with pytest.raises(FastcursorError, match="administrator"):
        app.start()


def test_does_not_start_next_to_a_protected_game(make):
    app = make()
    app.desktop.processes.add("cs2.exe")
    with pytest.raises(FastcursorError, match="cs2.exe"):
        app.start()
    assert not app.desktop.hotkeys


def test_exits_when_a_game_starts(make):
    app = make()
    app.start()
    app.start_recording()
    app.desktop.processes.add("league of legends.exe")
    wait_for(app.ui.closed.is_set)
    assert app.desktop.closed and app.desktop.recording is None and not app.desktop.hotkeys


def test_run_returns_only_after_everything_is_closed(make):
    app = make()
    app.start()
    app.backend.close = lambda: time.sleep(0.3)
    flushed = threading.Event()
    app.stats.flush = flushed.set
    threading.Timer(0.05, app.close).start()  # like Quit in the tray menu, on another thread
    app.run()
    assert flushed.is_set()


def test_recording_becomes_a_route(make):
    field = element("edit", "Search", automation_id="search")
    ui = ShellUI(form=RouteForm("Find", "find {text}", {"text": "cats"}))
    app = make(ui=ui)
    app.start()
    app.submit("record route")
    assert ui.recording
    app.desktop.recording(RecordedEvent("text", field, before="", after="cats"))
    app.desktop.recording(RecordedEvent("key", keys="enter"))
    app.desktop.recording(RecordedEvent("key", keys="ctrl+alt+end"))  # the Stop hotkey itself
    app.stop()
    wait_for(lambda: app.store.routes)
    assert not ui.recording and app.desktop.recording is None
    route = app.store.routes[0]
    assert route.template == "find {text}"
    assert [s.text for s in route.steps] == ["{text}", "enter"]


def test_a_recording_survives_a_mistake_in_the_form(make):
    ui = ShellUI()
    forms = iter([RouteForm("Bad", "{text}", {}), RouteForm("Good", "press save", {})])
    ui.edit_route = lambda *a: ui.asked.append(a) or next(forms)
    app = make(ui=ui)
    app.start()
    app.start_recording()
    app.desktop.recording(RecordedEvent("key", keys="ctrl+s"))
    app.desktop.recording(RecordedEvent("text", element("edit", "Notes")))
    app.stop_recording()
    wait_for(lambda: app.store.routes)
    assert [r.template for r in app.store.routes] == ["press save"]
    assert ui.asked[1][:2] == ("Bad", "{text}")
    assert any("could not be read" in note for note in ui.notes)


def test_a_recording_after_a_stopped_command_can_replace_a_route(make):
    ui = ShellUI(form=RouteForm("New", "tidy up", {}))
    app = make(ui=ui)
    app.start()
    app.store.save(Route("Old", "tidy up", [Step("key", text="a")]))
    # Like the real one: after Stop only the question of the save form gets an answer.
    ui.confirm = lambda question, detail="", saving=False: saving or not app.control.stopped
    app.stop()
    app.start_recording()
    app.desktop.recording(RecordedEvent("key", keys="ctrl+s"))
    app.stop()
    wait_for(lambda: app.store.routes[0].steps[0].text == "ctrl+s")
    assert app.control.stopped and len(app.store.routes) == 1


def test_only_one_instance(tmp_path):
    first = SingleInstance(tmp_path / "lock")
    with pytest.raises(FastcursorError, match="already runs"):
        SingleInstance(tmp_path / "lock")
    first.release()
    SingleInstance(tmp_path / "lock").release()


class FakeVoice:
    """Hears `says` when the key comes up."""

    def __init__(self, says="", there=True):
        self.says, self.there, self.loaded, self.broken = says, there, 0, None
        self.free = None

    def available(self):
        return self.there

    def load(self):
        self.loaded += 1

    def record(self, held, show):
        if self.broken:
            raise self.broken
        show(True)
        while held():
            time.sleep(0.001)
        show(False)

    def ears(self, wake_word, pause_s, **callbacks):
        self.free = FakeEars(**callbacks)
        return self.free

    def text(self, sound):
        if isinstance(self.says, Exception):
            raise self.says
        return self.says


class FakeEars:
    """hear() is what someone near the microphone says, with the rules of the real ears about the sign."""

    def __init__(self, heard, sign, problem, allowed):
        self.heard, self.sign, self.problem, self.allowed = heard, sign, problem, allowed
        self.always, self.armed, self.closed, self.dictating = False, False, False, False

    def arm(self):
        self.armed = True

    def disarm(self):
        self.armed = False

    def close(self):
        self.closed = True

    def hear(self, text, sure=True):
        self.heard(text, sure, time.monotonic())


TALK = "ctrl+shift+space"


def hold_and_speak(app, says):
    app.voice.says = says
    app.desktop.held = True
    app.desktop.hotkeys[TALK]()
    wait_for(lambda: app.ui.listening[-1:] == [True] and app.desktop.kept == TALK)
    app.desktop.held = False
    wait_for(lambda: not app._listening.locked())
    assert app.ui.listening[-1] is False


def test_a_spoken_command_runs(make):
    app = make(voice=FakeVoice(), apps=[AppEntry("Notepad", "notepad")])
    app.start()
    assert app.voice.loaded == 1 and "Hold ctrl+shift+space to talk" in app.desktop.tray
    warmed = app.backend.warmed
    hold_and_speak(app, "Open Notepad")
    wait_for(lambda: ("launch", "Notepad") in app.desktop.log)
    assert app.backend.warmed == warmed + 1  # while the user spoke
    assert app.ui.boxes == 0 and not app.desktop.kept


def test_a_tap_opens_the_command_box(make, monkeypatch):
    monkeypatch.setattr(fastcursor.app, "TAP_S", 60)
    app = make(voice=FakeVoice("open notepad"))
    app.start()
    hold_and_speak(app, "open notepad")
    app.voice.broken = FastcursorError("The microphone does not work")
    app.desktop.hotkeys[TALK]()
    wait_for(lambda: app.ui.boxes == 2 and not app._listening.locked())
    assert app.ui.notes == [] and app.desktop.log == []


def test_two_different_keys(make):
    app = make(voice=FakeVoice())
    app.settings.voice_hotkey = "f9"
    app.start()
    assert "speak with f9" in app.desktop.tray
    app.desktop.hotkeys[app.settings.hotkey]()
    assert app.ui.boxes == 1 and app.ui.listening == []
    app.desktop.hotkeys["f9"]()
    wait_for(lambda: app.ui.listening == [True, False])


def test_the_command_waits_until_ctrl_and_shift_are_up(make):
    app = make(voice=FakeVoice(), apps=[AppEntry("Notepad", "notepad")])
    app.start()
    down = threading.Event()
    down.set()
    app.desktop.is_held = lambda keys, any_key=False: down.is_set() if any_key else app.desktop.held
    app.voice.says = "Open Notepad"
    app.desktop.hotkeys[TALK]()
    wait_for(lambda: app.ui.listening == [True, False])
    time.sleep(0.05)
    assert app.desktop.log == [] and app._listening.locked()
    down.clear()
    wait_for(lambda: ("launch", "Notepad") in app.desktop.log)


def test_the_voice_key_controls_a_running_command(make):
    app = make(voice=FakeVoice())
    app.start()
    app._busy.set()
    hold_and_speak(app, "Pause")
    assert app.control.paused
    hold_and_speak(app, "Continue")
    assert not app.control.paused
    hold_and_speak(app, "Open Notepad")
    assert "was not started" in app.ui.notes[-1] and app._work.empty()
    hold_and_speak(app, "Stop")
    assert app.control.stopped


def test_a_voice_problem_is_shown(make):
    app = make(voice=FakeVoice())
    app.start()
    hold_and_speak(app, FastcursorError("No words were recognised."))
    hold_and_speak(app, ValueError("a bug"))
    assert app.ui.notes[-2:] == ["No words were recognised.", "Unexpected error: ValueError: a bug"]


def test_no_microphone_during_a_recording_or_a_game(make):
    app = make(voice=FakeVoice())
    app.start()
    app.start_recording()
    app.desktop.hotkeys[TALK]()
    app.stop_recording()
    app.desktop.d3d_fullscreen = True
    app.desktop.hotkeys[TALK]()
    assert app.ui.listening == [] and "Stop the recording first." in app.ui.notes


def test_closing_ends_listening(make):
    app = make(voice=FakeVoice("open notepad"))
    app.start()
    app.desktop.held = True
    app.desktop.hotkeys[TALK]()
    wait_for(lambda: app.ui.listening == [True])
    app.close()
    wait_for(lambda: app.ui.listening == [True, False])
    wait_for(lambda: not app._listening.locked())
    assert not app._busy.is_set()


def test_without_the_model_the_shortcut_opens_the_box_at_once(make):
    app = make(voice=FakeVoice(there=False))
    app.start()
    app.desktop.hotkeys[TALK]()
    assert app.ui.boxes == 1 and app.ui.listening == []


def test_a_taken_voice_key_is_no_reason_not_to_start(make):
    app = make(voice=FakeVoice())
    add = app.desktop.add_hotkey

    def refuse(keys, callback):
        if keys == "f9":
            raise FastcursorError("Another program already uses the hotkey f9.")
        add(keys, callback)

    app.desktop.add_hotkey, app.settings.voice_hotkey = refuse, "f9"
    app.start()
    assert "voice_hotkey" in app.ui.notes[-1] and app.settings.hotkey in app.desktop.hotkeys


# Without a key


@pytest.fixture
def free(make):
    """An app that listens all the time."""
    app = make(voice=FakeVoice(), apps=[AppEntry("Notepad", "notepad")])
    app.start()
    assert app.ears.always and app.ui.wake == "Hey Jarvis"
    return app


def test_a_command_without_a_key(free):
    free.ears.hear("Open Notepad.")
    wait_for(lambda: ("launch", "Notepad") in free.desktop.log)
    assert free.ui.spoken and free.backend.calls == []


def test_other_talk_does_nothing(free):
    for text in ("Open Notepad.", "Stop.", "Yes.", "No, that is not right.", "Quit fastcursor."):
        free.ears.hear(text, sure=False)
    assert free._work.empty() and not free.control.stopped and not free.desktop.closed


def test_stop_needs_no_wake_word_while_a_command_runs(free):
    free._busy.set()
    free.ears.hear("Pause.", sure=False)
    assert not free.control.paused
    free.ears.hear("Pause.")
    assert free.control.paused
    free.ears.hear("Stop!", sure=False)
    assert free.control.stopped


def test_questions_are_answered_by_voice(free):
    free._busy.set()
    free.ui._ui.question = "Delete it?"
    free.ears.hear("Yes.", sure=False)
    assert free.ui.question
    free.ears.hear("Yes.")
    assert not free.ui.question and free.ui.said[-1] == ("Yes", True)
    free.ui._ui.question = "Delete it?"
    free.ears.hear("No.", sure=False)
    assert not free.ui.question and not free.control.stopped


def test_yes_does_not_count_while_the_app_itself_speaks(free):
    free._busy.set()
    free.ui._ui.question = "Delete it?"
    free.desktop.voice_until = float("inf")
    free.ears.hear("Yes.")
    assert free.ui.question and free.ui.said[-1] == ("Yes", False)
    free._busy.clear()
    free.ears.hear("Stop.", sure=False)  # no command runs, but the voice does
    assert free.control.stopped and free.desktop.said[-1] == ""


def test_a_page_that_is_read_aloud_gives_no_commands(free):
    free.desktop.voice_until = float("inf")
    free.ears.hear("Open Notepad.")
    assert free._work.empty() and not free._busy.is_set() and "again now" in free.ui.notes[-1]
    assert free.desktop.said[-1] == ""  # the reading ends, so it is only one repetition
    free.desktop.voice_until = 0.0
    free.ears.hear("Open Notepad.")
    wait_for(lambda: ("launch", "Notepad") in free.desktop.log)


def test_the_box_also_listens(free, monkeypatch):
    monkeypatch.setattr(fastcursor.app, "TAP_S", 60)
    free.desktop.hotkeys[TALK]()
    wait_for(lambda: free.ui.box_open and free.ears.armed)
    free.suggest("ope")  # the user types
    assert not free.ears.armed
    free.open_box()
    free.ears.hear("Open Notepad")
    wait_for(lambda: ("launch", "Notepad") in free.desktop.log)
    assert not free.ui.box_open


def test_hands_free_can_be_turned_off_and_on(free):
    free.ears.hear("Stop listening.")
    assert not free.ears.always and free.ui.wake == "" and "tray menu" in free.ui.notes[-1]
    assert not config.load(free.settings.data_dir).hands_free
    label, toggle = free.desktop.menu[2][0], free.desktop.menu[2][1]
    assert label() == "Turn hands-free on"
    toggle()
    assert free.ears.always and label() == "Turn hands-free off" and config.load(free.settings.data_dir).hands_free


def test_without_a_microphone_only_hands_free_tells(free):
    free.ears.problem("No device.")
    assert free.ui.notes == ["Hands-free does not work now. No device. It will try again."]
    free.settings.hands_free = False
    free.ears.problem("No device.")
    assert len(free.ui.notes) == 1


# Dictation


def typed(app):
    return [entry[1:3] for entry in app.desktop.log if entry[0] in ("type", "key", "press")]


@pytest.fixture
def dictating(free):
    free.desktop.screen = [element("edit", "Text", focused=True)]
    free.ears.hear("Dictation on.")
    assert free.ears.dictating and free.ui.dictating and "stop dictation" in free.ui.notes[-1]
    return free


def test_a_dictation_types_what_is_said(dictating):
    dictating.ears.hear("Hello there. How are you?", sure=False)
    dictating.ears.hear("Open Notepad.", sure=False)
    wait_for(lambda: len(typed(dictating)) == 2)
    assert "Hello there. How are you? " in str(typed(dictating)[0]) and "Open Notepad. " in str(typed(dictating)[1])
    assert dictating.backend.calls == [] and ("launch", "Notepad") not in dictating.desktop.log
    assert dictating.ui.statuses == []  # no panel for every sentence
    dictating.ears.hear("Open Notepad.")  # with the wake word it is a command
    wait_for(lambda: ("launch", "Notepad") in dictating.desktop.log)
    assert dictating.ears.dictating


@pytest.mark.parametrize(("words", "sure"), [("Stop dictation.", False), ("Dictation off.", True), ("Stop.", False)])
def test_a_dictation_ends_by_voice(dictating, words, sure):
    dictating.ears.hear(words, sure=sure)
    assert not dictating.ears.dictating and not dictating.ui.dictating and dictating.ears.always
    dictating.ears.hear("Hello.", sure=False)
    assert dictating._work.empty() and typed(dictating) == []


def test_other_ways_to_end_a_dictation(dictating):
    label, toggle = dictating.desktop.menu[3][:2]
    assert label() == "Turn dictation off"
    toggle()
    assert not dictating.ears.dictating and label() == "Turn dictation on"
    toggle()
    dictating.ui.stop_dictating()  # the button in the sign
    assert not dictating.ears.dictating
    toggle()
    dictating.desktop.hotkeys[dictating.settings.stop_hotkey]()
    assert not dictating.ears.dictating
    toggle()
    dictating.ears.hear("Stop listening.")
    assert not dictating.ears.dictating and not dictating.ears.always
    toggle()  # it needs no hands-free
    assert dictating.ears.dictating and not dictating.ears.always


def test_the_last_sentence_counts_but_not_after_stop(dictating, monkeypatch):
    done, gate = [], threading.Event()
    monkeypatch.setattr(dictating.router, "dictate", lambda text: (done.append(text), gate.wait(5)))
    dictating.ears.hear("One.", sure=False)
    dictating.ears.hear("Two.", sure=False)
    dictating.ears.hear("Stop dictation.")
    gate.set()
    wait_for(lambda: done == ["One.", "Two."])
    gate.clear()
    dictating.submit("dictation on")
    dictating.ears.hear("Three.", sure=False)
    wait_for(lambda: done[-1] == "Three.")
    dictating.ears.hear("Four.", sure=False)
    dictating.ears.hear("Stop.", sure=False)
    gate.set()
    wait_for(dictating._work.empty)
    time.sleep(0.05)
    assert done == ["One.", "Two.", "Three."]


def test_a_dictation_leaves_out_the_voice_of_the_app_and_waits_for_no_command(dictating):
    dictating.desktop.voice_until = float("inf")
    dictating.ears.hear("Delete it? Yes or no?", sure=False)
    dictating.desktop.voice_until = 0.0
    dictating._busy.set()
    dictating.ears.hear("Hello.", sure=False)
    assert dictating._work.empty() and typed(dictating) == [] and "was not typed" in dictating.ui.notes[-1]
    dictating.ui._ui.question = "Delete it?"
    dictating.ears.hear("No.", sure=False)
    assert not dictating.ui.question and dictating.ears.dictating


def test_a_dictation_is_off_after_a_restart_and_needs_a_microphone(make, free):
    free.submit("dictation on")
    assert not hasattr(config.load(free.settings.data_dir), "dictation")
    app = make()
    app.start()
    app.submit("dictation on")
    assert "Voice commands are off" in app.ui.notes[-1]


def test_a_dictation_needs_a_text_field(dictating):
    dictating.desktop.screen = [element("button", "Like", focused=True)]
    dictating.ears.hear("Hello.", sure=False)
    wait_for(lambda: "no text field" in dictating.ui.notes[-1])
    assert typed(dictating) == []


def test_a_recording_can_be_stopped_by_voice(free):
    free.start_recording()
    free.ears.hear("Open Notepad.")
    free.ears.hear("Stop.", sure=False)
    assert free._events is not None
    free.ears.hear("Stop recording.")
    assert free._events is None and free._work.empty()


def test_the_ears_close_with_the_app(free):
    free.ears.hear("Quit fastcursor.")
    assert free.ears.closed and free.desktop.closed


# Help and settings


def test_help(free):
    free.ears.hear("What can I say?")
    assert '"show numbers"' in free.ui.notes[-1] and 'Say "Hey Jarvis" first' in free.ui.notes[-1]
    assert free.desktop.said[-1] == free.ui.notes[-1].replace("Hey Jarvis", " ")


def test_settings_by_command(make):
    app = make()
    app.start()
    app.submit("read aloud on")
    assert app.settings.read_aloud == "on" and app.desktop.said[-1] == app.ui.notes[-1]
    app.submit("bigger text")
    assert app.ui.size == 125 and "125 %" in app.ui.notes[-1]
    app.submit("hands free on")
    assert "Voice commands are off" in app.ui.notes[-1]
    saved = config.load(app.settings.data_dir)
    assert (saved.read_aloud, saved.text_size) == ("on", 125)
    assert app.backend.calls == [] and app._work.empty()


def test_a_spoken_claude_command_is_saved_only_on_request(make):
    ui = ShellUI(form=RouteForm("Save", "save my work", {}))
    app = make(FakeBackend("key ctrl+s\ndone Saved."), ui, FakeVoice())
    app.start()
    app.submit("save this command")
    assert "nothing to save" in ui.notes[-1]
    app.ears.hear("Save my work")
    wait_for(lambda: not app._busy.is_set())
    assert 'say "save this command"' in ui.notes[-1] and ui.asked == []
    app.ears.hear("Save this command.")
    wait_for(lambda: app.store.routes)
    assert [q[0] for q in ui.asked] == ["edit_route"]
