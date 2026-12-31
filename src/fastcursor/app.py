"""Puts the parts together: startup, one worker for commands, recording, and a clean exit."""

from __future__ import annotations

import contextlib
import os
import queue
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from . import keys, own, recording
from .aloud import Aloud
from .config import GAMES_FILE, Settings
from .control import RunControl
from .ears import Ears
from .errors import FastcursorError
from .executor import Executor
from .guard import GameGuard
from .interfaces import Backend, Browser, Desktop
from .model import RecordedEvent, Status
from .router import Router
from .stats import RouteStats
from .steplog import StepLog
from .vault import RouteStore
from .voice import Voice, clean

RECORD = {"record", "record route", "record a route", "start recording"}
QUIT = {"quit fastcursor", "exit fastcursor", "close fastcursor"}
# What a voice command can do while another command runs.
STOP, PAUSE, RESUME = {"stop", "stop it", "cancel"}, {"pause"}, {"continue", "resume", "go on"}
SAFE = STOP | {"no", "no thanks", "no thank you", "don't"}  # these also count without the wake word
STOP_RECORDING = STOP | {"stop recording", "stop the recording", "end recording"}
STILL_RUNNING = "A command is still running. Stop it first."
TAP_S = 0.3  # a shorter press of the shared hotkey opens the command box
KEYS_UP_S = 1.0  # the longest wait until Ctrl and Shift are up too
EXIT_LIMIT_S = 3.0  # a hung program must not keep fastcursor alive next to a game


class Work(NamedTuple):
    text: str
    spoken: bool = False
    dictation: int = 0  # not 0: only text to type, in the dictation with this number


class SingleInstance:
    """A locked file. Windows releases it when the process ends, also after a crash."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(path, "a+b")  # noqa: SIM115 - stays open for the life of the app
        try:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._file.close()
            raise FastcursorError("fastcursor already runs. Look for its icon in the tray.") from None

    def release(self) -> None:
        self._file.close()


class App:
    """`make_ui` gives something with the UI protocol and the rest of the public methods in ui/tk_ui.py."""

    def __init__(
        self, settings: Settings, desktop: Desktop, browser: Browser, backend: Backend | None, usage, make_ui,
        voice: Voice | None = None,
    ):  # fmt: skip
        self.settings, self.desktop, self.browser, self.backend, self.usage = settings, desktop, browser, backend, usage
        self.voice = voice if voice and settings.voice_hotkey and voice.available() else None
        self.ears: Ears | None = None  # for voice commands without a key
        self._listening = threading.Lock()
        self.control = RunControl()
        self.log = StepLog(settings.log_dir)
        self.store = RouteStore(settings.routes_dir)
        self.stats = RouteStats(settings.stats_file)
        self.ui = Aloud(make_ui(self.control, self.submit, self.suggest), desktop, settings)
        self.executor = Executor(desktop, browser, self.ui, self.control, settings, self.log)
        agent = None
        if backend:
            from .claude.agent import ClaudeAgent

            agent = ClaudeAgent(backend, self.executor, self.ui, usage, desktop, browser, settings, self.log)
        self.router = Router(desktop, browser, self.store, self.stats, self.executor, agent, self.ui, self.control)
        self.guard = GameGuard(desktop, settings.games, self._game_found, self.stop_recording)
        self._work: queue.SimpleQueue[Work | None] = queue.SimpleQueue()
        self._dictation = 1  # Stop raises it, so that the sentences that still wait are not typed
        self._busy = threading.Event()
        self._events: list[RecordedEvent] | None = None
        self._closing, self._closed = threading.Lock(), threading.Event()
        self._worker = threading.Thread(target=self._run_worker, name="worker", daemon=True)

    # Start and exit

    def start(self, allow_elevated: bool = False) -> None:
        """Raises FastcursorError when the app must not run now. `allow_elevated` is for the Windows CI tests."""
        if self.desktop.is_elevated() and not allow_elevated:
            raise FastcursorError("fastcursor must not run as administrator. Start it normally.")
        if name := self.guard.check():
            games = self.settings.data_dir / GAMES_FILE
            raise FastcursorError(f"{name} is running, so fastcursor does not start. The list is in {games}.")
        # Python switches threads every 5 ms. Shorter turns show the command box faster while the worker is busy.
        sys.setswitchinterval(0.0005)
        self.desktop.start()
        self.guard.start()
        self.store.load()
        self._worker.start()
        one_key = self.voice and self.settings.one_hotkey
        self.desktop.add_hotkey(self.settings.hotkey, self.listen if one_key else self.open_box)
        self.desktop.add_hotkey(self.settings.stop_hotkey, self.stop)
        if self.settings.text_size:
            self.ui.set_text_size(self.settings.text_size)
        if self.voice:
            self._start_voice()
        voice = [(self._hands_free_label, self._toggle_hands_free), (self._dictation_label, self._toggle_dictation)]
        self.desktop.show_tray(
            f"fastcursor. Hold {self.settings.hotkey} to talk, tap it to type"
            if one_key
            else f"fastcursor ({self.settings.hotkey})"
            + (f", speak with {self.settings.voice_hotkey}" if self.voice else ""),
            [
                ("Command box", self.open_box),
                ("Record a route", self.start_recording),
                *(voice if self.ears else []),
                ("Quit", self.close),
            ],
        )
        if self.backend:
            self.backend.warm()
        self._find_chrome()
        self.log.event("start")
        for file, problem in self.store.errors.items():
            self.ui.notify(f"{file}: {problem}", error=True)

    def run(self) -> None:
        """Blocks in the interface until close() is called."""
        try:
            self.ui.mainloop()
        finally:
            self.close()
            self._closed.wait(EXIT_LIMIT_S)  # another thread may be in close(), and it ends with this one

    def close(self) -> None:
        """Hooks go first. The rest gets EXIT_LIMIT_S, then the process ends in any case."""
        if not self._closing.acquire(blocking=False):
            return
        watchdog = threading.Timer(EXIT_LIMIT_S, os._exit, (0,))
        watchdog.daemon = True
        watchdog.start()
        try:
            self.control.stop()
            if self.ears:
                self.ears.close()
            self.desktop.close()
        finally:
            self.guard.stop()
            self._work.put(None)
            for part in (self.ui, self.backend, self.browser, self.stats, self.log):
                with contextlib.suppress(Exception):  # one broken part must not keep the others open
                    (part.flush if part is self.stats else part.close)() if part else None
            watchdog.cancel()
            self._closed.set()

    def _game_found(self, name: str) -> None:
        self.log.event("protected_app", name=name)
        self.close()

    # Commands

    def open_box(self) -> None:
        if self._busy.is_set():  # the box would take the focus from the program that the command works in
            self.ui.notify(STILL_RUNNING, error=True)
            return
        self.desktop.hush()
        self.ui.show_box(self.ears.disarm if self.ears else None)
        if self.ears:  # typing ends it, see suggest()
            self.ears.arm()
        else:
            self._get_ready()

    def _get_ready(self) -> None:
        """While the user types or speaks."""
        if self.backend:
            self.backend.warm()  # does nothing when a session is ready
        self._find_chrome()

    def _find_chrome(self) -> None:
        """The dedicated Chrome stays open when fastcursor ends. Without a connection it is a window like any other."""
        if not self.browser.running():
            threading.Thread(target=self._connect_chrome, name="find-chrome", daemon=True).start()

    def _connect_chrome(self) -> None:
        with contextlib.suppress(FastcursorError):  # a command that needs Chrome tells what is wrong
            self.browser.connect_running()

    def suggest(self, text: str) -> list[str]:
        """The user types in the command box."""
        if self.ears:
            self.ears.disarm()
        return self.router.suggest(text)

    def stop(self) -> None:
        self.desktop.hush()
        if self._events is not None:
            self.stop_recording()
        else:
            self._dictation += 1
            self._set_dictation(False)
            self.control.stop()
            self.ui.unmark()

    def submit(self, command: str, spoken: bool = False) -> None:
        command = command.strip()
        if not command:
            return
        if command.casefold() in QUIT:
            self.close()
        elif own.simple(command) in own.HELP:
            self.ui.spoken = spoken
            self._tell(own.help_text(self.settings, bool(self.ears)))
        elif own.simple(command) in own.SAVE:
            if not self.router.save_last():
                self.ui.notify("There is nothing to save. Only a command that Claude carried out can be saved.")
        elif change := own.change(command, self.settings, self.ui.text_size()):
            self.ui.spoken = spoken
            self._change(change)
        elif command.casefold() in RECORD:
            self.start_recording()
        elif self._events is not None:
            self.ui.notify("Stop the recording first.", error=True)
        elif self._busy.is_set():
            self.ui.notify(STILL_RUNNING, error=True)
        else:
            self._busy.set()
            self.ui.spoken = spoken
            self._work.put(Work(command, spoken))

    def _tell(self, text: str) -> None:
        self.ui.notify(text)
        self.ui.say(text)

    def _change(self, change: own.Change) -> None:
        name, value, message = change
        if name in ("hands_free", "dictation") and not self.ears:
            self.ui.notify("Voice commands are off. fastcursor doctor tells why.", error=True)
            return
        if name == "dictation":
            self._set_dictation(value)
            self.ui.notify(message)
            return
        try:
            self.settings.change(name, value)
        except OSError as e:
            message += f" But settings.toml cannot be changed, so this ends with fastcursor: {e}"
        if name == "hands_free":
            self._set_hands_free()
        elif name == "text_size":
            self.ui.set_text_size(value)
        self._tell(message)

    def _run_worker(self) -> None:
        while work := self._work.get():
            start = time.perf_counter()
            try:
                if work.dictation:
                    if work.dictation == self._dictation:
                        self.router.dictate(work.text)
                    continue
                result = self.router.handle(work.text, work.spoken)
                self.log.event("command", outcome=result.outcome, steps=len(result.results),
                               ms=round((time.perf_counter() - start) * 1000, 1))  # fmt: skip
            except Exception as e:  # a bug in one command must not end the app
                self.log.event("crash", error=f"{type(e).__name__}: {e}")
                self.ui.notify(f"Unexpected error: {type(e).__name__}: {e}", error=True)
            finally:
                if not work.dictation:  # the command after it can be waiting already
                    self._busy.clear()

    # Voice

    def _start_voice(self) -> None:
        try:
            if not self.settings.one_hotkey:  # that one is there already
                self.desktop.add_hotkey(self.settings.voice_hotkey, self.listen)
        except FastcursorError as e:  # everything else works without it
            self.voice = None
            self.ui.notify(f"No voice commands: {e} Change voice_hotkey in settings.toml.", error=True)
            return
        self.voice.load()
        self.ears = self.voice.ears(
            self.settings.wake_word, self.settings.speech_pause, heard=self._heard, sign=self._expect,
            problem=self._no_microphone, allowed=lambda: not self.desktop.fullscreen_game(),
        )  # fmt: skip
        self._set_hands_free()

    def _set_hands_free(self) -> None:
        on = self.settings.hands_free
        self.ears.always = on
        if not on:  # "stop listening" means the whole microphone
            self._set_dictation(False)
        self.ui.set_voice(box=True, wake=own.first_wake_word(self.settings) if on else "")

    def _hands_free_label(self) -> str:
        return f"Turn hands-free {'off' if self.settings.hands_free else 'on'}"

    def _toggle_hands_free(self) -> None:
        self.submit(f"hands free {'off' if self.settings.hands_free else 'on'}")

    def _set_dictation(self, on: bool) -> None:
        if self.ears and on != self.ears.dictating:
            self.ears.dictating = on
            self.ui.set_dictating(on, self._toggle_dictation)

    def _dictation_label(self) -> str:
        return f"Turn dictation {'off' if self.ears.dictating else 'on'}"

    def _toggle_dictation(self) -> None:
        self.submit(f"dictation {'off' if self.ears.dictating else 'on'}")

    def _dictate(self, text: str, started: float) -> None:
        """One sentence of a dictation."""
        change = own.change(text, self.settings, 0)
        if change and change[:2] == ("dictation", False):  # also without the wake word: ending it does no harm
            self._change(change)
        elif self.desktop.spoke_until() >= started:
            return  # the app read something aloud, and the microphone heard it
        elif self._busy.is_set():
            self.ui.notify(f'"{text}" was not typed, because a command is running.')
        else:
            self._work.put(Work(text, dictation=self._dictation))

    def _expect(self, on: bool) -> None:
        """The ears wait for a command, or do not wait any more."""
        self.ui.set_listening(on)
        if on and not self._busy.is_set():
            self._get_ready()

    def _no_microphone(self, problem: str) -> None:
        if self.settings.hands_free or self.ears.dictating:  # otherwise the user only wanted to type
            self.ui.notify(f"Hands-free does not work now. {problem} It will try again.")

    def listen(self) -> None:
        """The voice key went down. The thread of the hotkeys must stay free for Stop."""
        if self._events is not None:
            self.ui.notify("Stop the recording first.", error=True)
        elif not self.desktop.fullscreen_game() and self._listening.acquire(blocking=False):
            threading.Thread(target=self._listen, name="listen", daemon=True).start()

    def _listen(self) -> None:
        key, start = self.settings.voice_hotkey, time.monotonic()

        def held() -> bool:
            return self.desktop.is_held(key) and not self._closing.locked()

        self.desktop.hush()
        if self.ears:
            self.ears.disarm()
        try:
            with ThreadPoolExecutor(1, "microphone") as helper:
                sound = helper.submit(self.voice.record, held, self.ui.set_listening)
                with self.desktop.keep_key(key):
                    if not self._busy.is_set():
                        self._get_ready()
                    while held():
                        time.sleep(0.005)
                if self.settings.one_hotkey and time.monotonic() - start < TAP_S:
                    if not self._closing.locked():
                        self.open_box()
                    return  # typing works without a microphone, so its problems do not matter
            command = self.voice.text(sound.result())
        except FastcursorError as e:
            self.ui.notify(str(e), error=True)
        except Exception as e:  # a bug here must not end the app
            self.log.event("crash", error=f"{type(e).__name__}: {e}")
            self.ui.notify(f"Unexpected error: {type(e).__name__}: {e}", error=True)
        else:
            if not self._closing.locked():
                self._spoken(command, start, held=True)
        finally:
            self._listening.release()

    def _heard(self, text: str, sure: bool, started: float) -> None:
        """The ears heard something. `sure`: with the wake word, or while the command box was open.

        Without that, it is for a question, or the word "stop", or a part of a dictation.
        """
        command = clean(text)
        said = command.casefold()
        if self._closing.locked() or not command:
            return
        if self._events is not None:
            if sure and said in STOP_RECORDING:
                self.stop_recording()
        elif sure:
            self._spoken(command, started)
        elif said in SAFE and self.ui.answer(said, sure=False, since=started):
            pass
        elif said in STOP and (self._busy.is_set() or self.desktop.spoke_until() > started or self.ears.dictating):
            self.stop()
        elif self.ears.dictating:
            self._dictate(text, started)

    def _spoken(self, command: str, started: float, held: bool = False) -> None:
        """`started` is when the user began to speak, and `held` means with the key."""
        said = command.casefold()
        # While the app reads aloud, the microphone hears that too, and a page could have such words in it. So then
        # only stop and no count.
        sure = held or self.desktop.spoke_until() < started
        if self.ui.answer(command, sure, started):
            return
        if said in STOP:
            self.stop()
        elif not sure:
            self.desktop.hush()
            self.ui.notify(f'"{command}" did not count, because a text was read aloud. Say it again now.')
        elif self._busy.is_set() and said in PAUSE:
            self.control.pause()
        elif self._busy.is_set() and said in RESUME:
            self.control.resume()
        elif self._busy.is_set():
            self.ui.notify(
                f'"{command}" was not started. Say "stop", "pause" or "continue" while a command runs.', error=True
            )
        elif not held:
            self.ui.hide_box()
            self.submit(command, spoken=True)
        else:
            # Word asks for its safe mode when Ctrl is down at its start, and Firefox does the same with Shift.
            end = time.monotonic() + KEYS_UP_S
            while self.desktop.is_held(self.settings.voice_hotkey, any_key=True) and time.monotonic() < end:
                time.sleep(0.005)
            self.submit(command, spoken=True)

    # Recording

    def start_recording(self) -> None:
        if self._busy.is_set() or self._events is not None:
            return
        events: list[RecordedEvent] = []
        self._events = events
        try:
            self.desktop.start_recording(events.append, self.browser if self.browser.running() else None)
        except FastcursorError as e:
            self._events = None
            self.ui.notify(str(e), error=True)
            return
        self.ui.set_recording(True, self.stop_recording)
        self.ui.status(Status(goal="Recording", state="recording", calls_today=self.usage.calls_today,
                              started=time.monotonic()))  # fmt: skip

    def stop_recording(self) -> None:
        events, self._events = self._events, None
        if events is None:
            return
        self.desktop.stop_recording()
        self.ui.set_recording(False, None)
        self.ui.status(Status(state="idle"))
        # The save form blocks, and this can be the hotkey or the interface thread.
        threading.Thread(target=self._save_later, args=(events,), name="save-recording", daemon=True).start()

    def _save_later(self, events: list[RecordedEvent]) -> None:
        while self.desktop.fullscreen_game():  # it ended the recording, and no form may open over it
            if self._closed.wait(1):
                return
        self._save_recording(events)

    def _save_recording(self, events: list[RecordedEvent]) -> None:
        # The recorder sees our own hotkeys too. A route that ends with Stop would stop itself.
        hotkeys = (self.settings.hotkey, self.settings.stop_hotkey, self.settings.voice_hotkey)
        own = {keys.normal(hotkey) for hotkey in hotkeys if hotkey}
        events = [e for e in events if not (e.kind == "key" and e.keys in own)]
        draft = recording.draft(events)
        # The recorder sends an empty text event when it cannot read a field.
        unread = sum(e.kind == "text" and not (e.before or e.after) for e in events)
        if unread:
            self.ui.notify(f"The text of {unread} field(s) could not be read. Add it to the route file.", error=True)
        if not draft.steps:
            self.ui.notify("Nothing was recorded.")
            return
        typed = [("text" if i == 0 else f"text{i + 1}", text) for i, text in enumerate(draft.typed)]
        self.router.saver.save(draft.steps, "", "", typed)


def build(settings: Settings) -> App:
    """The real app. The desktop comes first: it sets the scaling mode before any window exists."""
    from .chrome import Chrome
    from .claude.sdk_backend import SdkBackend
    from .claude.usage import Usage
    from .ui.tk_ui import TkUI
    from .voice import Recognizer
    from .win import create_desktop

    desktop = create_desktop()
    usage = Usage(settings.usage_file)
    browser = Chrome(settings.chrome_profile, settings.chrome_path)
    voice = Voice(Recognizer(settings.speech_model))
    return App(settings, desktop, browser, SdkBackend(settings, usage), usage, TkUI, voice)
