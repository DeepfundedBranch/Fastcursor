"""The voice of Windows. It reads texts aloud, and it speaks into a file for `bench` and the tests."""

from __future__ import annotations

import contextlib
import logging
import math
import queue
import threading
import time
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

_FORMAT_16_KHZ, _CREATE_FOR_WRITE = 18, 3
# The text comes from programs and pages. Without NOT_XML a tag in it could play any sound file.
_ASYNC, _PURGE, _NOT_XML = 1, 2, 16
_ENGLISH = "Language=409", "Language=809"  # US, GB. All texts of fastcursor are English.
_LOOK_MS = 50
_TAIL_S = 0.3  # the sound card is still playing when the voice says that it is done

log = logging.getLogger(__name__)


class Speaker:
    """Reads texts aloud, one after the other, in a thread of its own. Does nothing without a sound device."""

    def __init__(self) -> None:
        self._texts: queue.SimpleQueue[tuple[int, str] | None] = queue.SimpleQueue()
        self._waiting = 0  # texts that are not finished
        self._ended = 0.0
        self._turn = 0  # hush() starts a new one, and the texts of the old ones do not count any more
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def say(self, text: str) -> None:
        with self._lock:
            self._waiting += 1
            self._texts.put((self._turn, text))
            if not self._thread:
                self._thread = threading.Thread(target=self._run, name="speaker", daemon=True)
                self._thread.start()

    def hush(self) -> None:
        with self._lock:
            self._turn += 1

    def until(self) -> float:
        return math.inf if self._waiting else self._ended

    def close(self) -> None:
        self.hush()
        self._texts.put(None)

    def _run(self) -> None:
        import comtypes

        comtypes.CoInitializeEx()
        voice = None
        while item := self._texts.get():
            turn, text = item
            try:
                if turn != self._turn:
                    continue
                voice = voice or _english_voice()
                voice.Speak(text, _ASYNC | _NOT_XML)
                while not voice.WaitUntilDone(_LOOK_MS):
                    if turn != self._turn:
                        voice.Speak("", _ASYNC | _PURGE)
            except Exception as e:  # mostly COMError: no sound device. Without this thread, until() would never end.
                log.warning("The text cannot be read aloud: %s", e)
                voice = None
            finally:
                with self._lock:
                    self._ended = time.monotonic() + _TAIL_S
                    self._waiting -= 1


def beep() -> None:
    """A short tone. Returns at once."""
    import winsound

    threading.Thread(target=winsound.Beep, args=(880, 80), name="beep", daemon=True).start()


def _english_voice():
    """The voice that the user chose in Windows when it is English, else another English one."""
    import comtypes.client

    voice = comtypes.client.CreateObject("SAPI.SpVoice")
    for language in _ENGLISH:
        found = voice.GetVoices(language, "")
        if found.Count:
            ids = [found.Item(i).Id for i in range(found.Count)]
            if voice.Voice.Id not in ids:
                voice.Voice = found.Item(0)
            break
    return voice


def speak(text: str, voice_number: int | None = None) -> np.ndarray:
    """The text as sound with 16,000 samples per second. Without a number, in the voice that the user chose."""
    import comtypes.client

    with contextlib.suppress(OSError):  # this thread uses COM already
        comtypes.CoInitializeEx()
    voice = comtypes.client.CreateObject("SAPI.SpVoice")
    if voice_number is not None:
        voice.Voice = voice.GetVoices("", "").Item(voice_number)
    stream = comtypes.client.CreateObject("SAPI.SpFileStream")
    stream.Format.Type = _FORMAT_16_KHZ
    with TemporaryDirectory() as folder:
        file = str(Path(folder, "speech.wav"))
        stream.Open(file, _CREATE_FOR_WRITE)
        voice.AudioOutputStream = stream
        voice.Speak(text)
        stream.Close()
        with wave.open(file) as sound:
            return np.frombuffer(sound.readframes(sound.getnframes()), np.int16).astype(np.float32) / 32768
