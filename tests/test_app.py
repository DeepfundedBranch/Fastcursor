import threading
import time

import pytest
from fakes import FakeBackend, FakeBrowser, FakeDesktop, FakeUI, element

from fastcursor import config
from fastcursor.app import App, SingleInstance
from fastcursor.claude.usage import Usage
from fastcursor.errors import FastcursorError
from fastcursor.interfaces import RouteForm
from fastcursor.model import AppEntry, RecordedEvent, Route, Step


class ShellUI(FakeUI):
    """FakeUI plus the window methods that only the app uses."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.boxes, self.recording, self.closed = 0, False, threading.Event()
        self.listening = []

    def show_box(self):
        self.boxes += 1

    def set_recording(self, on, on_stop):
        self.recording = on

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
def make(tmp_path):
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
    app.desktop.hotkeys[app.settings.stop_hotkey]()
    assert app.control.stopped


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
        self.says, self.there, self.loaded = says, there, 0

    def available(self):
        return self.there

    def load(self):
        self.loaded += 1

    def listen(self, held, show):
        show(True)
        while held():
            time.sleep(0.001)
        show(False)
        if isinstance(self.says, Exception):
            raise self.says
        return self.says


def hold_and_speak(app, says):
    app.voice.says = says
    app.desktop.held = True
    app.desktop.hotkeys["f9"]()
    wait_for(lambda: app.ui.listening[-1:] == [True])
    app.desktop.held = False
    wait_for(lambda: not app._listening.locked())
    assert app.ui.listening[-1] is False


def test_a_spoken_command_runs(make):
    app = make(voice=FakeVoice(), apps=[AppEntry("Notepad", "notepad")])
    app.start()
    assert app.voice.loaded == 1 and "f9" in app.desktop.tray
    warmed = app.backend.warmed
    hold_and_speak(app, "Open Notepad")
    wait_for(lambda: ("launch", "Notepad") in app.desktop.log)
    assert app.backend.warmed == warmed + 1  # while the user spoke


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
    app.desktop.hotkeys["f9"]()
    app.stop_recording()
    app.desktop.d3d_fullscreen = True
    app.desktop.hotkeys["f9"]()
    assert app.ui.listening == [] and "Stop the recording first." in app.ui.notes


def test_closing_ends_listening(make):
    app = make(voice=FakeVoice("open notepad"))
    app.start()
    app.desktop.held = True
    app.desktop.hotkeys["f9"]()
    wait_for(lambda: app.ui.listening == [True])
    app.close()
    wait_for(lambda: app.ui.listening == [True, False])
    wait_for(lambda: not app._listening.locked())
    assert not app._busy.is_set()


def test_without_the_model_the_voice_key_stays_free(make):
    app = make(voice=FakeVoice(there=False))
    app.start()
    assert "f9" not in app.desktop.hotkeys


def test_a_taken_voice_key_is_no_reason_not_to_start(make):
    app = make(voice=FakeVoice())
    add = app.desktop.add_hotkey

    def refuse(keys, callback):
        if keys == "f9":
            raise FastcursorError("Another program already uses the hotkey f9.")
        add(keys, callback)

    app.desktop.add_hotkey = refuse
    app.start()
    assert "voice_hotkey" in app.ui.notes[-1] and app.settings.hotkey in app.desktop.hotkeys
