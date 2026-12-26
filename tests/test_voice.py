import sys
from types import SimpleNamespace

import numpy as np
import pytest

from fastcursor import voice
from fastcursor.errors import FastcursorError

LOUD = np.full(voice.RATE, 0.1, np.float32)


@pytest.mark.parametrize(
    ("heard", "command"),
    [
        ("Open Notepad.", "Open Notepad"),
        (" Scroll  down three times. ", "Scroll down 3 times"),
        ("Press Tab one time", "Press Tab 1 time"),
        ("Go to github.com.", "Go to github.com"),
        ("Quit fast cursor.", "Quit fastcursor"),
        ("Quitfast cursor.", "Quit fastcursor"),
        ("Open Fast Cursor.", "Open fastcursor"),
        ("Type I called three times.", "Type I called three times"),
        ("Is this on?", "Is this on"),
        ("Open One Note", "Open One Note"),
        ("...", ""),
    ],
)
def test_clean(heard, command):
    assert voice.clean(heard) == command


@pytest.fixture
def library(monkeypatch):
    """onnx_asr with a scripted model."""
    letters = SimpleNamespace(_vocab=dict(enumerate([" wiz", "tree", "т", "é", "<blk>"])))
    letters._decode = lambda *args: (np.array([1, 2, 9, 5, 0], np.float32), 3, args)
    asr = SimpleNamespace(loads=[], hears="Open Notepad.", inside=letters)

    def load_model(name, path, **options):
        asr.loads.append((name, path, options["quantization"]))
        return SimpleNamespace(recognize=lambda sound: asr.hears, asr=asr.inside)

    asr.load_model = load_model
    monkeypatch.setitem(sys.modules, "onnx_asr", asr)
    return asr


def test_the_model_loads_once(library, tmp_path):
    recognizer = voice.Recognizer(tmp_path)
    recognizer.load()
    recognizer.load()
    assert recognizer.text(LOUD) == recognizer.text(LOUD) == "Open Notepad"
    assert library.loads == [(voice.MODEL, tmp_path, "int8")]


def test_only_english_letters_can_be_chosen(library, tmp_path):
    voice.Recognizer(tmp_path).text(LOUD)
    scores, step, state = library.inside._decode("tokens", "state")
    assert scores.argmax() == 1 and list(np.isinf(scores)) == [False, False, True, True, False]
    assert (step, state) == (3, ("tokens", "state"))


def test_no_command_without_words(library, tmp_path):
    recognizer = voice.Recognizer(tmp_path)
    for sound, problem in ((LOUD[:100], "too short"), (LOUD * 0, "gave no sound")):
        with pytest.raises(FastcursorError, match=problem):
            recognizer.text(sound)
    for noise in (" . ", "Mm-hmm.", "Okay."):
        library.hears = noise
        with pytest.raises(FastcursorError, match="No words"):
            recognizer.text(LOUD)


def test_a_broken_model_is_reported(library, tmp_path):
    del library.load_model
    with pytest.raises(FastcursorError, match="does not load: AttributeError"):
        voice.Recognizer(tmp_path).text(LOUD)


def test_installed_only_when_every_file_is_complete(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "FILES", {"a": 3, "b": 2})
    (tmp_path / "a").write_bytes(b"123")
    assert not voice.installed(tmp_path)
    (tmp_path / "b").write_bytes(b"1")
    assert not voice.installed(tmp_path)
    (tmp_path / "b").write_bytes(b"12")
    assert voice.installed(tmp_path)


class Sound:
    """sounddevice with one microphone. Each problem in `problems` breaks one attempt to open it."""

    class PortAudioError(Exception):
        pass

    def __init__(self, *problems):
        self.problems, self.resets, self.open = list(problems), 0, False

    def _terminate(self): ...

    def _initialize(self):
        self.resets += 1

    def InputStream(self, rate, *, channels, dtype, latency, callback):
        if self.problems:
            raise self.PortAudioError(self.problems.pop(0))
        self.callback, self.time, self.sent = callback, 0.0, 0
        return self

    def __enter__(self):
        self.open = True
        return self

    def __exit__(self, *_):
        self.open = False

    def send(self, value):
        """0.1 s of sound that arrives 0.1 s late."""
        frames = voice.RATE // 10
        at = SimpleNamespace(inputBufferAdcTime=self.sent * 0.1)
        self.callback(np.full((frames, 1), value, np.float32), frames, at, None)
        self.sent += 1


def test_the_last_word_is_recorded(monkeypatch):
    sound, shown = Sound(), []
    monkeypatch.setitem(sys.modules, "sounddevice", sound)
    looks = iter([True, True, False])

    def held():
        assert sound.open
        sound.send(0.1)
        sound.time += 0.1
        if more := next(looks):
            return more
        sound.time += 0.05  # the key comes up in the middle of the next block
        monkeypatch.setattr(voice.time, "sleep", lambda s: sound.send(0.5))
        return False

    monkeypatch.setattr(voice.time, "sleep", lambda s: None)
    recorded = voice.DefaultMicrophone().record(held, lambda: shown.append(sound.open))
    assert shown == [True] and not sound.open
    assert len(recorded) == voice.RATE * 4 // 10 and recorded[-1] == 0.5


def test_a_new_microphone_is_found(monkeypatch):
    sound = Sound("Invalid device")
    monkeypatch.setitem(sys.modules, "sounddevice", sound)
    assert len(voice.DefaultMicrophone().record(lambda: False, lambda: None)) == 0
    assert sound.resets == 1
    sound.problems = ["Invalid device"] * 2
    with pytest.raises(FastcursorError, match="microphone does not work: Invalid device"):
        voice.DefaultMicrophone().record(lambda: False, lambda: None)


def test_recording_always_takes_the_sign_away():
    shown = []

    class Broken:
        def record(self, held, on_open):
            on_open()
            raise FastcursorError("gone")

    with pytest.raises(FastcursorError, match="gone"):
        voice.Voice(None, Broken()).record(lambda: True, shown.append)
    assert shown == [True, False]
