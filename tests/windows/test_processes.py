from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from fastcursor.win import processes, winapi

pytestmark = pytest.mark.windows
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)


def test_lists_this_process():
    names = processes.process_names()
    assert names[os.getpid()] == os.path.basename(sys.executable).lower(), names
    assert "python.exe" in processes.running_processes()


def test_rights():
    level = processes._own_integrity()
    print(f"own integrity {level:#x}, elevated {processes.is_elevated()}")
    assert level in (0x1000, 0x2000, 0x2100, 0x3000, 0x4000)
    assert processes.blocked_reason(os.getpid()) is None
    assert processes.blocked_reason(0) is None


def test_system_process_has_higher_rights():
    pid = next((pid for pid, name in processes.process_names().items() if name == "winlogon.exe"), 0)
    if not pid:
        pytest.skip("no winlogon.exe")
    assert processes.blocked_reason(pid) == processes.HIGHER_RIGHTS


def test_vanished_process():
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    pid = child.pid
    del child  # the last handle, after that Windows forgets the process
    assert processes.blocked_reason(pid) is None


def test_no_game_is_running():
    assert processes.fullscreen_game() is False


def test_blocked_reason_is_fast():
    processes.blocked_reason(os.getpid())
    start = time.perf_counter()
    for _ in range(100):
        processes.blocked_reason(os.getpid())
    ms = (time.perf_counter() - start) * 10
    print(f"blocked_reason: {ms:.3f} ms")
    assert ms < 2


def test_a_screen_reader_is_noticed():
    assert not processes.screen_reader()
    set_screen_reader = 0x47
    try:
        assert winapi.SystemParametersInfoW(set_screen_reader, 1, None, 0)
        assert processes.screen_reader()
    finally:
        winapi.SystemParametersInfoW(set_screen_reader, 0, None, 0)
    assert not processes.screen_reader()
