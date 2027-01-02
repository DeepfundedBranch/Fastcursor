"""Voice commands without a key: the wake word starts a command, a pause ends it.

Everything stays in RAM on this computer. Words without the wake word are forgotten at once. The only exceptions are
"stop" and "no", which the app may take while a command runs or asks something, and everything during a dictation.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING

from .errors import FastcursorError
from .voice import RATE, Line, until_released

if TYPE_CHECKING:
    import numpy as np

FRAME = 480  # samples
FRAME_S = FRAME / RATE  # 0.03 s
BEFORE_S = 0.3  # sound before the first loud moment: a word can begin with a quiet letter
STARTS = 3, 5  # so many loud frames among the last ones are speech, and not a click of the keyboard
CHECK_S = 1.5  # during speech, look for the wake word this often. It is shorter than this.
ARMED_S = 8.0  # after the wake word alone, or a tap of the key: time to begin the command
MAX_S = 30.0  # for one command
RETRY_S = 30.0  # without a microphone. Looking for a new one is not free.
ROOM_S = 5.0  # the noise of the room is the quietest tenth of this time
LOUDER, QUIETEST = 2.8, 0.002  # speech is this many times louder than the room, and at least this loud (of 1.0)

log = logging.getLogger(__name__)

# How the speech model writes names that are no English words, or that sound different with an accent.
SOUNDS = {"jarvis": "(?:(?:dj|j|ch|sh|g|y)[aeiou]+r[vw][aeiu]+[sz]+e?|jav[aeiu]+s+)"}
FILLERS = {
    "hey",
    "hay",
    "hej",
    "ey",
    "hi",
    "hello",
    "ok",
    "okay",
    "so",
    "and",
    "oh",
    "uh",
    "um",
    "well",
    "please",
    "now",
}
_WORD = re.compile(r"[\w'-]+")


class WakeWord:
    """One or more phrases, separated by commas."""

    def __init__(self, phrases: str):
        phrases = [words for p in phrases.casefold().split(",") if (words := _WORD.findall(p))]
        self._phrases = [[SOUNDS.get(w, re.escape(w)) for w in p] for p in sorted(phrases, key=len, reverse=True)]

    def after(self, heard: str, cut: bool = False) -> str | None:
        """What was said after the wake word: "Hey computer, open Paint." -> "open Paint.". None without the wake word.

        It counts at the start of a sentence only: "my computer is slow" is no command. `cut`: the text can begin in
        the middle of a sentence.
        """
        found = self.split(heard, cut)
        return found and found[1]

    def split(self, heard: str, cut: bool = False) -> tuple[str, str] | None:
        """Also what was said before the first wake word: "Bye. Computer, stop." -> ("Bye.", "stop.")."""
        words = list(_WORD.finditer(heard))
        plain = [w[0].casefold() for w in words]
        before = after = None
        for i in range(len(words)):
            begins = heard[words[i - 1].end() : words[i].start()] if i else "" if cut else "."
            if not re.search(r"[.!?]", begins):
                continue
            start = words[i].start()
            while i < len(words):
                if end := next((i + len(p) for p in self._phrases if _fits(p, plain[i:])), 0):
                    before = heard[:start].strip() if before is None else before
                    after = heard[words[end - 1].end() :].lstrip(" ,.:;!?-")
                if end or plain[i] not in FILLERS:
                    break
                i += 1
        return None if after is None else (before, after)

    def without(self, text: str) -> str:
        """For the app's own voice: the microphone hears it too."""
        for phrase in self._phrases:
            text = re.sub(rf"\b{r'\W+'.join(phrase)}\b", " ", text, flags=re.IGNORECASE)
        return text


def _fits(phrase: list[str], words: list[str]) -> bool:
    return len(words) >= len(phrase) and all(map(re.fullmatch, phrase, words))


class Room:
    """Knows how loud the room is, and tells speech from it."""

    def __init__(self) -> None:
        # It begins with a quiet moment, because the user can speak as soon as the microphone runs.
        self._levels: deque[float] = deque([0.0] * 5, maxlen=round(ROOM_S / FRAME_S))

    def loud(self, frame: np.ndarray) -> bool:
        level = float((frame.astype("float64") ** 2).mean() ** 0.5)
        self._levels.append(level)
        noise = sorted(self._levels)[len(self._levels) // 10]
        return level > max(noise * LOUDER, QUIETEST)


class Ears:
    """`heard(text, sure, started)` gets the words in the thread of the ears.

    `sure`: the wake word or arm() was before them. Otherwise it is anything that someone near the microphone said.
    `started` is the time.monotonic() at which they began. `sign(on)` tells whether a command is expected.
    """

    def __init__(
        self,
        words: Callable[[np.ndarray], str],
        stream: Callable[[Callable[[np.ndarray], object]], AbstractContextManager[Line]],
        wake: WakeWord,
        pause_s: float,
        heard: Callable[[str, bool, float], object],
        sign: Callable[[bool], object],
        problem: Callable[[str], object],
        allowed: Callable[[], bool] = lambda: True,
    ):
        self._words, self._stream, self._wake, self._heard = words, stream, wake, heard
        self._show, self._problem, self._allowed = sign, problem, allowed
        self._pause = max(round(pause_s / FRAME_S), 1)
        self._blocks: queue.SimpleQueue[tuple[float, np.ndarray | None]] = queue.SimpleQueue()
        self._always, self._dictating, self._closed = False, False, False
        self._armed_until = 0.0
        self._tap: list[np.ndarray] | None = None  # the sound for record()
        self._line: Line | None = None
        self._shown = False
        self._change = threading.Event()
        self._thread: threading.Thread | None = None
        self._forget()

    # From any thread

    @property
    def always(self) -> bool:
        return self._always

    @always.setter
    def always(self, on: bool) -> None:
        self._always = on
        self._wake_up()

    @property
    def dictating(self) -> bool:
        """heard() gets every sentence whole. Without the wake word it is not "sure"."""
        return self._dictating

    @dictating.setter
    def dictating(self, on: bool) -> None:
        self._dictating = on
        self._wake_up()

    @property
    def open(self) -> bool:
        """The microphone runs now."""
        return self._line is not None

    def arm(self) -> None:
        """The next words are a command, also without the wake word."""
        self._armed_until = time.monotonic() + ARMED_S
        self._shown = True
        self._show(True)
        self._wake_up()

    def disarm(self) -> None:
        self._armed_until = 0.0
        self._sign(False)

    def close(self) -> None:
        self._closed = True
        self._wake_up()

    def record(self, held: Callable[[], bool], on_open: Callable[[], object]) -> np.ndarray:
        """The sound while a key is down, as Microphone.record() gives it. Only while `open`."""
        import numpy as np

        line, self._tap = self._line, []
        self._blocks.put((0.0, None))  # what was said before has nothing to do with it
        try:
            on_open()
            if line:
                until_released(line, held)
            return np.concatenate([np.zeros(0, np.float32), *self._tap])
        finally:
            self._tap = None

    def _wake_up(self) -> None:
        self._change.set()
        if not self._thread and self._wanted() and not self._closed:
            self._thread = threading.Thread(target=self._run, name="ears", daemon=True)
            self._thread.start()

    def _wanted(self) -> bool:
        return not self._closed and (
            self._always or self._dictating or bool(self._armed_until) or self._sound is not None
        )

    def _sign(self, on: bool) -> None:
        if on != self._shown:
            self._shown = on
            self._show(on)

    # The thread of the ears

    def _run(self) -> None:
        told = ""
        while not self._closed:
            if not self._wanted():
                self._change.wait()
                self._change.clear()
                continue
            while not self._blocks.empty():
                self._blocks.get()  # from the last time
            try:
                with self._stream(self._received) as line:
                    self._line, told = line, ""
                    self._listen(line)
            except Exception as e:  # any error: someone without a keyboard cannot start the app again
                known = isinstance(e, FastcursorError)
                log.warning("The ears stopped: %s", e, exc_info=not known)
                self._line = None
                self.disarm()
                if (text := str(e) if known else f"{type(e).__name__}: {e}") != told:  # once, not twice a minute
                    told = text
                    self._problem(told)
                self._change.clear()
                self._change.wait(RETRY_S)
            finally:
                self._line = None
                self._forget()

    def _received(self, block: np.ndarray) -> None:
        if self._tap is not None:
            self._tap.append(block)
        else:
            self._blocks.put((time.monotonic(), block))

    def _listen(self, line: Line) -> None:
        import numpy as np

        room, rest = Room(), np.zeros(0, np.float32)
        while self._wanted():
            try:
                at, block = self._blocks.get(timeout=0.5)
            except queue.Empty:
                if self._tap is None and not line.alive():
                    raise FastcursorError("The microphone does not work any more.") from None
                self._expire(time.monotonic())
                continue
            if block is None:
                self._forget()
                rest = rest[:0]
                continue
            rest = np.concatenate([rest, block])
            whole = len(rest) // FRAME * FRAME
            for frame in rest[:whole].reshape(-1, FRAME):
                self._take(at, frame, room.loud(frame))
            rest = rest[whole:]
            self._expire(at)

    def _expire(self, now: float) -> None:
        if self._armed_until and now > self._armed_until and self._sound is None:
            self.disarm()

    def _forget(self) -> None:
        self._sound: list[np.ndarray] | None = None  # the words that are being said
        self._before: deque[tuple[np.ndarray, bool]] = deque(maxlen=round(BEFORE_S / FRAME_S))
        self._started, self._quiet, self._unchecked = 0.0, 0, 0
        self._woken, self._cut = False, False  # the wake word was in them; they had to be shortened

    def _take(self, at: float, frame: np.ndarray, loud: bool) -> None:
        if self._sound is None:
            self._before.append((frame, loud))
            needed, last = STARTS
            if sum(was for _, was in list(self._before)[-last:]) >= needed and self._allowed():
                self._sound, self._started = [f for f, _ in self._before], at - len(self._before) * FRAME_S
            return
        self._sound.append(frame)
        self._quiet = 0 if loud else self._quiet + 1
        self._unchecked += 1
        if self._quiet >= self._pause or len(self._sound) * FRAME_S >= MAX_S:
            self._end()
        elif not (self._woken or self._armed_until or self._dictating) and self._unchecked * FRAME_S >= CHECK_S:
            self._check()

    def _check(self) -> None:
        """In the middle of speech. Without the wake word only the last part stays, so a film costs little."""
        import numpy as np

        self._unchecked = 0
        if self._wake.after(self._words(np.concatenate(self._sound)), self._cut) is not None:
            self._woken = True
            self._sign(True)
        elif len(self._sound) > (keep := round(CHECK_S / FRAME_S)) + self._before.maxlen:
            del self._sound[:-keep]
            self._cut = True

    def _end(self) -> None:
        """A pause. Everything is forgotten here, except a command."""
        import numpy as np

        sound, started, cut, woken = np.concatenate(self._sound), self._started, self._cut, self._woken
        self._forget()
        if not self._allowed():
            self.disarm()
            return
        text = self._words(sound)
        before, command = self._wake.split(text, cut) or ("", None)
        sure = bool(self._armed_until) or woken
        if before and self._dictating and not sure:  # "... See you soon. Hey Jarvis, stop dictation."
            self._heard(before, False, started)
        if command is None and sure:
            command = text
        if command:
            self.disarm()
            self._heard(command, True, started)
        elif command is not None and (text or not self._armed_until):  # the wake word alone
            self.arm()
        elif not self._armed_until:
            self._sign(False)
            if text and not cut:
                self._heard(text, False, started)
