import threading
import time

from fakes import FakeDesktop

from fastcursor import guard
from fastcursor.control import RunControl
from fastcursor.guard import GameGuard, PointerGuard

GAMES = frozenset({"cs2.exe", "league of legends.exe"})


def wait_for(condition):
    end = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.002)


def test_check_names_a_running_game():
    desktop = FakeDesktop()
    games = GameGuard(desktop, GAMES, print)
    assert games.check() is None
    desktop.processes.add("cs2.exe")
    assert games.check() == "cs2.exe"


def test_reports_a_game_once_and_ends(monkeypatch):
    monkeypatch.setattr(guard, "GAME_CHECK_S", 0.005)
    desktop, found = FakeDesktop(), []
    games = GameGuard(desktop, GAMES, found.append)
    games.start()
    time.sleep(0.02)
    assert not found
    desktop.processes.add("cs2.exe")
    wait_for(lambda: not games._thread.is_alive())
    assert found == ["cs2.exe"]


def test_a_failed_read_does_not_end_the_guard(monkeypatch):
    monkeypatch.setattr(guard, "GAME_CHECK_S", 0.005)
    desktop, found, reads = FakeDesktop(), [], iter([OSError("no list"), {"cs2.exe"}])

    def processes():
        result = next(reads)
        if isinstance(result, Exception):
            raise result
        return result

    desktop.running_processes = processes
    GameGuard(desktop, GAMES, found.append).start()
    wait_for(lambda: found)


def test_stop_is_quick_and_works_before_start_and_from_the_callback():
    desktop = FakeDesktop()
    games = GameGuard(desktop, GAMES, print)
    games.stop()

    games = GameGuard(desktop, GAMES, print)
    games.start()
    start = time.monotonic()
    games.stop()
    assert not games._thread.is_alive() and time.monotonic() - start < 0.5

    desktop.processes.add("cs2.exe")
    done = threading.Event()
    games = GameGuard(desktop, GAMES, lambda name: (games.stop(), done.set()))
    games.start()
    assert done.wait(2)


def test_moving_the_mouse_pauses():
    desktop, control = FakeDesktop(), RunControl()
    with PointerGuard(desktop, control, 12):
        time.sleep(0.04)
        assert not control.paused
        desktop.moved = True
        wait_for(lambda: control.paused)


def test_resume_takes_a_new_baseline_so_it_does_not_pause_again():
    desktop, control = FakeDesktop(), RunControl()
    with PointerGuard(desktop, control, 12):
        desktop.moved = True
        wait_for(lambda: control.paused)
        control.resume()
        wait_for(lambda: not desktop.moved)
        time.sleep(0.04)
        assert not control.paused
        desktop.moved = True
        wait_for(lambda: control.paused)


def test_a_pause_button_also_leads_to_a_new_baseline():
    desktop, control = FakeDesktop(), RunControl()
    with PointerGuard(desktop, control, 12):
        control.pause()
        desktop.moved = True
        time.sleep(0.04)
        control.resume()
        wait_for(lambda: not desktop.moved)
        assert not control.paused


def test_the_mouse_is_free_during_a_question_and_outside_the_guard():
    desktop, control = FakeDesktop(), RunControl()
    pointer = PointerGuard(desktop, control, 12)
    with pointer:
        with pointer.suspended():
            desktop.moved = True
            time.sleep(0.04)
        assert not desktop.moved
    desktop.moved = True
    time.sleep(0.04)
    assert not control.paused
    with pointer:  # can be used again
        assert not desktop.moved
