"""Speech from Windows itself, to measure and test the speech recognition without a microphone."""

from __future__ import annotations

import contextlib
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

import comtypes
import comtypes.client
import numpy as np

_FORMAT_16_KHZ, _CREATE_FOR_WRITE = 18, 3


def speak(text: str) -> np.ndarray:
    """The text as sound with 16,000 samples per second."""
    with contextlib.suppress(OSError):  # this thread uses COM already
        comtypes.CoInitializeEx()
    voice = comtypes.client.CreateObject("SAPI.SpVoice")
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
