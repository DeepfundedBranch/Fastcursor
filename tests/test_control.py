import threading

import pytest

from fastcursor.control import RunControl
from fastcursor.errors import Stopped


def test_checkpoint_passes_when_running():
    assert RunControl().checkpoint() == 0


def test_stop_makes_the_checkpoint_raise_until_the_next_command():
    states = []
    control = RunControl(states.append)
    control.stop()
    assert control.stopped and control.is_stopped()
    with pytest.raises(Stopped):
        control.checkpoint()
    control.begin()
    assert control.checkpoint() == 0
    assert states == ["stopped"]


def test_pause_blocks_until_resume_and_reports_the_time():
    states = []
    control = RunControl(states.append)
    control.pause()
    control.pause()
    assert control.paused
    timer = threading.Timer(0.03, control.resume)
    timer.start()
    assert control.checkpoint() >= 0.02
    assert not control.paused
    assert states == ["paused", "running"]


def test_stop_wakes_a_paused_worker():
    control = RunControl()
    control.pause()
    threading.Timer(0.02, control.stop).start()
    with pytest.raises(Stopped):
        control.checkpoint()


def test_no_pause_after_stop():
    control = RunControl()
    control.stop()
    control.pause()
    assert not control.paused


def test_begin_ends_a_pause():
    control = RunControl()
    control.pause()
    control.begin()
    assert not control.paused
