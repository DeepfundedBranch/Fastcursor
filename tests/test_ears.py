import queue
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest

from fastcursor import ears
from fastcursor.config import Settings
from fastcursor.ears import FRAME_S, Ears, Room, WakeWord
from fastcursor.errors import FastcursorError
from fastcursor.voice import RATE


@pytest.mark.parametrize(
    ("heard", "command"),
    [
        ("Computer, open Notepad.", "open Notepad."),
        ("Hey computer open notepad", "open notepad"),
        ("Uh, okay, computer. Scroll down.", "Scroll down."),
        ("Computer.", ""),
        ("computer", ""),
        ("My computer is slow.", None),
        ("Computers are slow.", None),
        ("The film is over. Computer, stop!", "stop!"),
        ("Computer, open... Computer, open Paint.", "open Paint."),
        ("Computer, type my computer is slow", "type my computer is slow"),
        ("Hey Claude, what is on my screen?", "what is on my screen?"),
        ("Claude, stop", None),
        ("", None),
        ("...", None),
    ],
)
def test_the_wake_word(heard, command):
    assert WakeWord("computer, hey claude").after(heard) == command


@pytest.mark.parametrize(
    ("heard", "command"),
    [
        ("Hey Jarvis, open Notepad.", "open Notepad."),
        ("Hey, Jarvis. Open Notepad.", "Open Notepad."),
        ("Jarvis stop", "stop"),
        ("Hi, Jarvis!", ""),
        ("Hey Jervis, scroll down", "scroll down"),
        ("Hey Jarwis scroll down", "scroll down"),
        ("Hey, Charvis, yes", "yes"),
        ("Hey Jarweez, open notepad.", "open notepad."),
        ("Hey Jarvese, stop", "stop"),
        ("Hey Javis, stop", "stop"),
        ("Chavez, open the door.", None),
        ("Travis is here.", None),
        ("Service, please.", None),
        ("I have seen Jarvis.", None),
        ("Hey, open Notepad.", None),
    ],
)
def test_the_wake_word_from_the_settings(heard, command):
    wake = WakeWord(Settings(Path()).wake_word)
    assert wake.after(heard) == command
    assert command is None or wake.after(wake.without(heard)) is None


def test_the_start_of_a_cut_text_is_no_start_of_a_sentence():
    wake = WakeWord("computer")
    assert wake.after("computer is slow", cut=True) is None
    assert wake.after("is slow. Computer, stop", cut=True) == "stop"


def test_what_was_said_before_the_wake_word():
    wake = WakeWord("computer")
    assert wake.split("See you soon. Hey, Computer, stop.") == ("See you soon.", "stop.")
    assert wake.split("Computer, stop.") == ("", "stop.") and wake.split("My computer is slow.") is None


def test_our_own_voice_never_says_the_wake_word():
    wake = WakeWord("computer, hey claude")
    said = wake.without("Computer, yes. Hey, Claude! The computers of COMPUTER science.")
    assert wake.after(said) is None and "computer " not in said.casefold() and "computers" in said


WORDS = ["Computer,", "open", "Notepad.", "stop", "film", "talk", "Computer.", "Then."]


def say(*words, pause=0.1, seconds=0.3):
    """Sound in which the loudness of each part stands for a word."""
    parts = []
    for word in words:
        length = int(RATE * seconds)
        parts += [np.full(length, 0.1 + WORDS.index(word) / 100, np.float32), silence(pause)]
    return np.concatenate(parts)


def silence(seconds):
    return np.full(int(RATE * seconds), 0.0005, np.float32)


def listen(sound):
    """What the model does: the words of say(). A word with less than a third of its sound is lost."""
    found, last = [], ""
    numbers = np.round((sound - 0.1) * 100).astype(int)
    for start in range(0, len(numbers) - 800, 800):  # 0.05 s
        part = numbers[start : start + 800]
        word = WORDS[part[0]] if part[0] >= 0 and (part == part[0]).all() else ""
        if word and word != last:
            found.append(word)
        last = word
    return " ".join(found)


class Rig:
    def __init__(self, **options):
        self.commands, self.signs, self.problems, self.checks = [], [], [], 0
        self.sent, self.broken, self.is_alive, self.opened, self.allowed = queue.SimpleQueue(), None, True, 0, True
        self.ears = Ears(
            self.words, self.stream, WakeWord("computer"), 0.6,
            heard=lambda text, sure, started: self.commands.append((text, sure)),
            sign=self.signs.append, problem=self.problems.append, allowed=lambda: self.allowed, **options,
        )  # fmt: skip

    def words(self, sound):
        self.checks += 1
        return listen(sound)

    @contextmanager
    def stream(self, received):
        if self.broken:
            raise self.broken
        self.opened += 1
        self.received, self.heard_until = received, 0.0
        yield self

    def now(self):
        return self.heard_until

    def alive(self):
        return self.is_alive

    def hear(self, *sounds):
        """Blocks of a length that does not fit the frames, as real sound cards send them."""
        sound = np.concatenate(sounds)
        for start in range(0, len(sound), 700):
            self.received(sound[start : start + 700])
        wait_for(lambda: self.ears._blocks.empty() or not self.ears.open)
        time.sleep(0.02)


def wait_for(condition, limit=5):
    end = time.monotonic() + limit
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.002)


@pytest.fixture
def rig():
    rig = Rig()
    yield rig
    rig.ears.close()


def start(rig):
    rig.ears.always = True
    wait_for(lambda: rig.ears.open)
    return rig


def test_a_command_after_the_wake_word(rig):
    start(rig).hear(silence(1), say("Computer,", "open", "Notepad."), silence(1))
    assert rig.commands == [("open Notepad.", True)]


def test_the_sign_comes_while_the_user_still_speaks(rig):
    start(rig).hear(silence(1), say("Computer,", "open", "Notepad.", "open", "Notepad."))
    assert rig.signs == [True] and rig.commands == []
    rig.hear(silence(1))
    assert rig.signs == [True, False] and rig.commands == [("open Notepad. open Notepad.", True)]


def test_the_wake_word_alone_waits_for_the_command(rig):
    start(rig).hear(silence(1), say("Computer."), silence(1))
    assert rig.signs == [True] and rig.commands == []
    rig.hear(silence(1), say("open", "Notepad."), silence(1))
    assert rig.signs == [True, False] and rig.commands == [("open Notepad.", True)]
    rig.hear(say("open", "film"), silence(1))
    assert rig.commands[1:] == [("open film", False)]


def test_nobody_says_anything_after_the_wake_word(rig, monkeypatch):
    monkeypatch.setattr(ears, "ARMED_S", 0.05)
    start(rig).hear(say("Computer."), silence(1))
    time.sleep(0.1)
    rig.hear(silence(0.1))
    assert rig.signs == [True, False]
    rig.hear(say("open"), silence(1))
    assert rig.commands == [("open", False)]


def test_words_without_the_wake_word_are_not_sure(rig):
    start(rig).hear(silence(1), say("stop"), silence(1), say("film", "open", "Notepad."), silence(1))
    assert rig.commands == [("stop", False), ("film open Notepad.", False)] and rig.signs == []


def test_a_film_costs_little_and_is_forgotten(rig):
    start(rig).hear(silence(1), *[say("film", "talk")] * 20)  # 14 s without a pause
    assert rig.commands == [] and 7 <= rig.checks <= 10
    assert len(rig.ears._sound) * FRAME_S <= 3.1
    rig.hear(say("Then.", "Computer,", "open", "Notepad."), silence(1))
    assert rig.commands == [("open Notepad.", True)] and rig.signs == [True, False]
    rig.hear(*[say("film", "talk")] * 10, say("stop"), silence(1))
    assert len(rig.commands) == 1  # the end of a long talk is no "stop"


def test_a_dictation_gets_every_sentence_whole(rig):
    rig.ears.dictating = True
    start(rig).hear(silence(1), *[say("film", "talk")] * 8, silence(1))  # 6 s without a pause
    assert rig.commands == [(" ".join(["film talk"] * 8), False)] and rig.checks == 1
    rig.commands.clear()
    rig.hear(say("film", "Then.", "Computer,", "open", "Notepad."), silence(1))
    assert rig.commands == [("film Then.", False), ("open Notepad.", True)]
    rig.commands.clear()
    rig.hear(say("Computer."), silence(1), say("open", "Notepad."), silence(1))
    assert rig.commands == [("open Notepad.", True)]


def test_a_dictation_opens_and_closes_the_microphone(rig):
    rig.ears.dictating = True
    wait_for(lambda: rig.ears.open)
    rig.ears.dictating = False
    wait_for(lambda: not rig.ears.open)


def test_noise_is_nothing(rig):
    click = np.concatenate([np.full(400, 0.3, np.float32), silence(0.2)])
    start(rig).hear(silence(1), click, click, click, silence(1))
    assert rig.checks == 0


def test_a_loud_room():
    room, noise = Room(), np.random.default_rng(1).normal(0, 0.02, (200, 480)).astype(np.float32)
    assert sum(room.loud(frame) for frame in noise) * FRAME_S < 1.5  # it needs a moment to get to know the room
    assert not any(room.loud(frame) for frame in noise)
    assert room.loud(noise[0] * 4) and not room.loud(noise[1])


def test_the_key_uses_the_open_microphone(rig):
    start(rig).hear(silence(1), say("Computer,", "open"))
    down, shown = threading.Event(), []
    down.set()

    def held():
        if shown == [True] and len(sent) == 0:
            sent.append(1)
            rig.received(say("stop"))
            rig.heard_until = 1.0
        return bool(down.is_set() and not sent)

    sent = []
    sound = rig.ears.record(held, lambda: shown.append(True))
    assert listen(sound) == "stop" and rig.opened == 1
    rig.hear(say("Notepad."), silence(1))
    assert rig.commands == [("Notepad.", False)]  # the words from before the key are gone


def test_only_for_one_command(rig):
    rig.ears.arm()
    wait_for(lambda: rig.ears.open)
    assert rig.signs == [True]
    rig.hear(silence(0.3), say("open", "Notepad."), silence(1))
    assert rig.commands == [("open Notepad.", True)] and rig.signs == [True, False]
    wait_for(lambda: not rig.ears.open)
    rig.ears.arm()
    wait_for(lambda: rig.opened == 2 and rig.ears.open)
    rig.ears.disarm()
    wait_for(lambda: not rig.ears.open)


def test_nothing_is_heard_during_a_game(rig):
    rig.allowed = False
    start(rig).hear(silence(1), say("Computer,", "stop"), silence(1))
    assert rig.commands == [] and rig.checks == 0


def test_without_a_microphone(rig, monkeypatch):
    monkeypatch.setattr(ears, "RETRY_S", 0.02)
    rig.broken = FastcursorError("no microphone")
    rig.ears.always = True
    time.sleep(0.15)
    assert rig.problems == ["no microphone"] and not rig.ears.open
    rig.broken = None
    wait_for(lambda: rig.ears.open)
    rig.is_alive = False
    wait_for(lambda: rig.opened > 1)
    assert "does not work any more" in rig.problems[1]


def test_an_unexpected_error_does_not_end_it(rig, monkeypatch):
    monkeypatch.setattr(ears, "RETRY_S", 0.02)
    words, rig.ears._words = rig.ears._words, lambda sound: 1 / 0
    start(rig).hear(say("Computer,", "open", "Notepad."), silence(1))
    wait_for(lambda: rig.opened == 2 and rig.ears.open)
    assert rig.problems == ["ZeroDivisionError: division by zero"]
    rig.ears._words = words
    rig.hear(silence(1), say("Computer,", "open", "Notepad."), silence(1))
    assert rig.commands == [("open Notepad.", True)]


def test_off_means_off(rig):
    start(rig)
    rig.ears.always = False
    wait_for(lambda: not rig.ears.open)
    rig.ears.always = True
    wait_for(lambda: rig.opened == 2)
