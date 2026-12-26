"""Speech recognition with the real model. Windows itself speaks, because the test computer has no microphone."""

from __future__ import annotations

import os
import sys
import time
import unicodedata
from pathlib import Path

import pytest

from fastcursor import voice

MODEL = Path(os.environ.get("FASTCURSOR_TEST_SPEECH_MODEL", "no model"))
pytestmark = [pytest.mark.windows, pytest.mark.timeout(120)]
if sys.platform != "win32" or not voice.installed(MODEL):
    pytest.skip("needs Windows and the speech model", allow_module_level=True)

from fastcursor.win.speech import speak  # noqa: E402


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


def test_the_model_only_knows_english_letters():
    words = (MODEL / "vocab.txt").read_text("utf-8")
    assert "tree" in words and not [c for c in words if c.isalpha() and unicodedata.name(c)[:5] != "LATIN"]


@pytest.mark.parametrize("seconds", [0.5, 2])
@pytest.mark.parametrize("volume", [0.002, 0.02])
def test_noise_is_no_command(recognizer, seconds, volume):
    import numpy as np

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
