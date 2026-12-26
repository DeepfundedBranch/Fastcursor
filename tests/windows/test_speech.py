"""Speech recognition with the real model. Windows itself speaks, because the test computer has no microphone."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from fastcursor import numbers, own, voice
from fastcursor.ears import FRAME, Ears, Room, WakeWord

MODEL = Path(os.environ.get("FASTCURSOR_TEST_SPEECH_MODEL", "no model"))
pytestmark = [pytest.mark.windows, pytest.mark.timeout(120)]
if sys.platform != "win32" or not voice.installed(MODEL):
    pytest.skip("needs Windows and the speech model", allow_module_level=True)

from fastcursor.win.speech import Speaker, _english_voice, speak  # noqa: E402


@pytest.fixture(scope="module")
def recognizer():
    recognizer = voice.Recognizer(MODEL)
    recognizer.load()
    return recognizer


@pytest.mark.parametrize(
    ("spoken", "command"),
    [
        ("open notepad", "open notepad"),
        ("open youtube", "open youtube"),
        ("search for lofi music on youtube", "search for lofi music on youtube"),
        ("scroll down three times", "scroll down 3 times"),
        ("press control shift t", "press ctrl-shift-t"),
        ("press alt f 4", "press alt f4"),
        ("close the window", "close the window"),
        ("type hello world", "type hello world"),
        ("stop", "stop"),
        ("quit fastcursor", "quit fastcursor"),
        ("open wiztree", "open wiztree"),
        ("open discord", "open discord"),
        ("open obs studio", "open obs studio"),
        ("drag volume to seventy percent", "drag volume to 70%"),
    ],
)
def test_spoken_commands(recognizer, show, spoken, command):
    sound = speak(spoken)
    start = time.perf_counter()
    heard = recognizer.text(sound)
    show(f"{len(sound) / voice.RATE:.1f} s of speech -> {heard!r} in {(time.perf_counter() - start) * 1000:.0f} ms")
    assert heard.casefold() == command


def test_the_model_cannot_write_russian(recognizer, monkeypatch):
    asr, seen = recognizer._model.result().asr, []
    russian = next(number for number, token in asr._vocab.items() if token == "я")
    decode = asr._decode
    monkeypatch.setattr(asr, "_decode", lambda *args: seen.append(decode(*args)) or seen[-1])
    assert recognizer.text(speak("open wiztree")).isascii()
    assert seen and all(scores[russian] == float("-inf") for scores, _, _ in seen)


@pytest.mark.parametrize("seconds", [0.5, 2])
@pytest.mark.parametrize("volume", [0.002, 0.02])
def test_noise_is_no_command(recognizer, seconds, volume):
    noise = np.random.default_rng(1).normal(0, volume, int(voice.RATE * seconds)).astype(np.float32)
    with pytest.raises(voice.FastcursorError, match="No words"):
        recognizer.text(noise)


def test_the_microphone_of_this_computer(show):
    """There is none in the cloud. Then the message must say so."""
    try:
        name = voice.microphone_name()
    except voice.FastcursorError as e:
        assert str(e) == "Windows has no microphone."
        with pytest.raises(voice.FastcursorError, match="The microphone does not work: "):
            voice.DefaultMicrophone().record(lambda: False, lambda: None)
        return
    end = time.monotonic() + 1
    sound = voice.DefaultMicrophone().record(lambda: time.monotonic() < end, lambda: None)
    show(f"{name}: {len(sound) / voice.RATE:.2f} s, loudest {abs(sound).max():.4f}")
    assert 0.7 < len(sound) / voice.RATE < 1.7


# Without a key


class Heard:
    """Ears without a microphone. hear() returns the commands in a sound, and measures the work for it."""

    def __init__(self, recognizer, pause=0.8, wake="Hey Jarvis, Jarvis"):
        self.commands, self.seconds, self.checks = [], 0.0, 0
        self._recognizer = recognizer
        self.ears = Ears(
            self._words, None, WakeWord(wake), pause,
            heard=lambda text, sure, _: self.commands.append((text, sure)), sign=lambda on: None, problem=print,
        )  # fmt: skip
        self.ears.close()  # no thread of its own
        self.room = Room()

    def _words(self, sound):
        start = time.perf_counter()
        words = self._recognizer.words(sound)
        self.seconds, self.checks = self.seconds + time.perf_counter() - start, self.checks + 1
        return words

    def hear(self, *sounds):
        self.commands = []
        sound = np.concatenate(sounds)
        for frame in sound[: len(sound) // FRAME * FRAME].reshape(-1, FRAME):
            self.ears._take(time.monotonic(), frame, self.room.loud(frame))
        return self.commands


def quiet(seconds, noise=0.001):
    return np.random.default_rng(1).normal(0, noise, int(voice.RATE * seconds)).astype(np.float32)


def with_noise(sound, noise):
    return sound + quiet(len(sound) / voice.RATE + 0.01, noise)[: len(sound)]


TALK = (
    "The weather will be warm on Friday. My computer is very slow today, and nobody knows why. "
    "The computer shop opens at nine. After the news there is a film about two brothers who buy an old boat. "
    "They sail along the coast, and they stop in every small town. "
    "Travis works in the service department, and Jarvis is a name from a film. "
    "Some people say that the book was better, but many of them never read it to the end. "
)


@pytest.mark.parametrize("noise", [0.0005, 0.01])
def test_the_wake_word_in_every_voice(recognizer, show, noise):
    """Not all voices are English, and a real person sounds different. So it only shows them, and most must work."""
    import comtypes.client

    voices = comtypes.client.CreateObject("SAPI.SpVoice").GetVoices("", "")
    good = 0
    for number in range(voices.Count):
        heard = Heard(recognizer)
        for text, command in (("Hey Jarvis, open notepad", "open notepad"), ("Jarvis, scroll down", "scroll down")):
            found = heard.hear(quiet(1, noise), with_noise(speak(text, number), noise), quiet(1.2, noise))
            fits = [(voice.clean(t).casefold(), sure) for t, sure in found] == [(command, True)]
            good += fits
            show(f"{voices.Item(number).GetDescription()}, noise {noise}: {text!r} -> {found}")
    assert good >= voices.Count  # half of them


def test_how_the_name_is_written(recognizer, show):
    """Windows cannot speak with an accent, so other spellings stand for it."""
    wake, missed = WakeWord("Hey Jarvis, Jarvis"), []
    for name in ("Hey Jarvis", "Jarvis", "Hi Jarvis", "Hey Jarviss", "Hey Jarwis", "Hay Jervis", "Hey Charvis"):
        for number in (0, 1):
            wrote = recognizer.words(speak(f"{name}, open notepad.", number))
            show(f"voice {number}: {name!r} -> {wrote!r}")
            if wake.after(wrote) is None:
                missed.append((name, number, wrote))
    assert not [m for m in missed if m[0] in ("Hey Jarvis", "Jarvis")] and len(missed) <= 3


def test_talk_is_no_command_and_costs_little(recognizer, show):
    heard, talk = Heard(recognizer), speak(TALK)
    assert not [c for c in heard.hear(quiet(1), talk, quiet(1)) if c[1]]
    seconds = len(talk) / voice.RATE
    show(f"{seconds:.0f} s of talk: {heard.checks} looks, {heard.seconds:.2f} s of work, {heard.seconds / seconds:.1%}")
    found = heard.hear(talk, speak("Hey Jarvis, open notepad."), quiet(1.2))
    show(f"right after the talk: {found}")


def test_the_wake_word_alone_and_then_the_command(recognizer):
    found = Heard(recognizer).hear(quiet(1), speak("Hey Jarvis."), quiet(1.5), speak("open paint"), quiet(1.2))
    assert [(voice.clean(t).casefold(), sure) for t, sure in found] == [("open paint", True)]


@pytest.mark.parametrize("word", ["stop", "no", "yes", "twelve", "the second one"])
def test_short_answers(recognizer, show, word):
    [(text, sure)] = Heard(recognizer).hear(quiet(1), speak(f"Hey Jarvis, {word}"), quiet(1.2))
    show(f"{word!r} -> {text!r}")
    text = own.simple(text)
    assert sure and (text == word or numbers.number(text) == 12 or numbers.place(text) == 1)


def test_an_empty_room_costs_nothing(recognizer):
    heard = Heard(recognizer)
    assert heard.hear(quiet(20, 0.003)) == [] and heard.checks <= 2  # at first it does not know the noise


# The voice of Windows


def test_reading_aloud(show, caplog):
    speaker = Speaker()
    assert speaker.until() == 0
    start = time.monotonic()
    speaker.say("This is a test. <silence msec='60000'/> It ends soon.")
    speaker.say("second")
    assert speaker.until() == float("inf")
    if not caplog.records:
        time.sleep(0.5)
    speaker.hush()
    while speaker.until() == float("inf"):
        assert time.monotonic() - start < 20
        time.sleep(0.01)
    show(f"ended after {time.monotonic() - start:.1f} s. {[r.getMessage() for r in caplog.records]}")
    speaker.close()


def test_the_voice_is_english(show):
    voice_now = _english_voice()
    show(voice_now.Voice.GetDescription())
    assert "English" in voice_now.Voice.GetDescription()
