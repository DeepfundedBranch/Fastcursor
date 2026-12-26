"""Voice commands: hold a key, speak, release. Everything runs on this computer, and no sound is stored."""

from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from .errors import FastcursorError

if TYPE_CHECKING:
    import numpy as np

# NVIDIA Parakeet TDT 0.6B v2 (CC BY 4.0), English only, converted by istupakov. The revision never changes.
# v3 knows 25 languages and guesses one for each command, so a short name could come back in Russian.
MODEL = "nemo-parakeet-tdt-0.6b-v2"
REPO, REVISION = "istupakov/parakeet-tdt-0.6b-v2-onnx", "13288b36e8b7a7e90d46f10cae60d9c5ec7b1d45"
FILES = {  # name -> bytes
    "config.json": 221,
    "vocab.txt": 9_384,
    "decoder_joint-model.int8.onnx": 9_716_793,
    "encoder-model.int8.onnx": 636_386_400,
}
RATE = 16_000  # samples per second, what the model expects
MIN_S, MAX_S = 0.3, 60.0
TAIL_S = 0.5  # the longest wait for sound that was spoken before the key came up
SILENCE = 0.001  # of the full volume. Even a quiet room is louder.

_NUMBERS = "one two three four five six seven eight nine ten".split()
# What the model hears in half a second of noise.
_NOISE = {"yeah", "okay", "ok", "oh", "ah", "uh", "um", "mm", "hmm", "huh", "mhm", "mm-hmm", "uh-huh"}
_QUIT = re.compile(r"(quit|exit|close) ?(?:fast|best) ?cursor", re.IGNORECASE)
_COUNT = re.compile(rf"\b({'|'.join(_NUMBERS)})(?= times?$)", re.IGNORECASE)


class Microphone(Protocol):
    def record(self, held: Callable[[], bool], on_open: Callable[[], object]) -> np.ndarray:
        """Sound at RATE, from now until held() is False. `on_open` is called as soon as the microphone runs."""


def clean(text: str) -> str:
    """What the user would have typed: "Scroll down three times." -> "Scroll down 3 times"."""
    text = " ".join(text.split()).rstrip(" .,!?…")
    if quit_ := _QUIT.fullmatch(text):
        return f"{quit_[1]} fastcursor"
    text = re.sub(r"\bfast cursor\b", "fastcursor", text, flags=re.IGNORECASE)
    if text[:5].casefold() == "type ":
        return text
    return _COUNT.sub(lambda m: str(_NUMBERS.index(m[1].casefold()) + 1), text)


def installed(folder: Path) -> bool:
    """True when all files of the model are there and complete."""
    return all((folder / name).is_file() and (folder / name).stat().st_size == size for name, size in FILES.items())


def download(folder: Path) -> None:
    """Get the model, about 650 MB. A download that was interrupted goes on where it stopped."""
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"  # read when the module loads
    from huggingface_hub import snapshot_download

    # token=False: the files are public, so do not look for a login on this computer.
    snapshot_download(REPO, revision=REVISION, local_dir=folder, allow_patterns=list(FILES), token=False)
    if not installed(folder):
        raise FastcursorError(f"The speech model in {folder} is not complete. Delete the folder and try again.")


class DefaultMicrophone:
    """The microphone that Windows uses by default."""

    def record(self, held: Callable[[], bool], on_open: Callable[[], object]) -> np.ndarray:
        import sounddevice

        try:
            return self._record(held, on_open)
        except sounddevice.PortAudioError:  # the devices are only listed once, and this one can be unplugged
            refresh()
        try:
            return self._record(held, on_open)
        except sounddevice.PortAudioError as e:
            raise FastcursorError(f"The microphone does not work: {e.args[0]}") from e

    def _record(self, held: Callable[[], bool], on_open: Callable[[], object]) -> np.ndarray:
        import numpy as np
        import sounddevice

        blocks, heard_until = [np.zeros(0, np.float32)], 0.0

        def received(data, frames, at, status) -> None:
            nonlocal heard_until
            blocks.append(data[:, 0].copy())
            heard_until = at.inputBufferAdcTime + frames / RATE

        with sounddevice.InputStream(RATE, channels=1, dtype="float32", latency="low", callback=received) as stream:
            on_open()
            end = time.monotonic() + MAX_S
            while held() and time.monotonic() < end:
                time.sleep(0.01)
            released, end = stream.time, time.monotonic() + TAIL_S
            while heard_until < released and time.monotonic() < end:  # the last word is still on its way
                time.sleep(0.005)
        return np.concatenate(blocks)


def refresh() -> None:
    """Look for microphones again."""
    import sounddevice

    sounddevice._terminate()
    sounddevice._initialize()


def microphone_name() -> str:
    """Raises FastcursorError when there is none."""
    import sounddevice

    try:
        return sounddevice.query_devices(kind="input")["name"]
    except sounddevice.PortAudioError as e:
        raise FastcursorError("Windows has no microphone.") from e


def _only_english_letters(asr) -> None:
    """The English model also knows single Russian, Greek and accented letters. It can no longer choose them."""
    decode = asr._decode
    others = [number for number, token in asr._vocab.items() if not token.isascii()]

    def choose(*args):
        scores, step, state = decode(*args)
        scores[others] = float("-inf")
        return scores, step, state

    asr._decode = choose


class Recognizer:
    """Loads the model into RAM once, in the background, and then turns sound into text."""

    def __init__(self, folder: Path):
        self.folder = folder
        self._model: Future | None = None

    def load(self) -> None:
        """Returns at once."""
        if self._model is None:
            self._model = Future()
            threading.Thread(target=self._load, args=(self._model,), name="load-speech", daemon=True).start()

    def _load(self, result: Future) -> None:
        try:
            import numpy as np
            import onnx_asr
            import onnxruntime

            options = onnxruntime.SessionOptions()
            # Its threads would go on using the processor for a moment after each command.
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            model = onnx_asr.load_model(MODEL, self.folder, quantization="int8", sess_options=options)
            _only_english_letters(model.asr)
            model.recognize(np.zeros(RATE, np.float32))  # the first time is slower
            result.set_result(model)
        except Exception as e:
            result.set_exception(FastcursorError(f"The speech model does not load: {type(e).__name__}: {e}"))

    def text(self, sound: np.ndarray) -> str:
        """The spoken words. Raises FastcursorError when there cannot be any. Waits until the model is loaded."""
        if len(sound) < MIN_S * RATE:
            raise FastcursorError("That was too short. Hold the key while you speak.")
        if abs(sound).max() < SILENCE:
            raise FastcursorError(
                "The microphone gave no sound. Look at Windows Settings, Privacy & security, Microphone, "
                "and at the input device under System, Sound."
            )
        self.load()
        text = clean(self._model.result().recognize(sound))
        if text and text.casefold() not in _NOISE:
            return text
        raise FastcursorError("No words were recognised.")


class Voice:
    """One spoken command at a time."""

    def __init__(self, recognizer: Recognizer, microphone: Microphone | None = None):
        self.recognizer, self._microphone = recognizer, microphone or DefaultMicrophone()

    def available(self) -> bool:
        return installed(self.recognizer.folder)

    def load(self) -> None:
        self.recognizer.load()

    def record(self, held: Callable[[], bool], show: Callable[[bool], object]) -> np.ndarray:
        """show(True) when the microphone starts to run, show(False) when it is off again."""
        try:
            return self._microphone.record(held, lambda: show(True))
        finally:
            show(False)

    def text(self, sound: np.ndarray) -> str:
        return self.recognizer.text(sound)
