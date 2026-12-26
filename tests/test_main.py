import io
import subprocess
import sys
import tkinter
from pathlib import Path
from tkinter import messagebox
from unittest.mock import Mock

import pytest

import fastcursor
from fastcursor import __main__ as cli
from fastcursor import app, bench, doctor, voice
from fastcursor.app import SingleInstance
from fastcursor.errors import FastcursorError

INSTALL = Path(__file__).parent.parent / "install.ps1"


class FakeApp:
    def __init__(self, problem=None):
        self.problem, self.calls = problem, []

    def start(self):
        self.calls.append("start")
        if self.problem:
            raise self.problem

    def run(self):
        self.calls.append("run")

    def close(self):
        self.calls.append("close")


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("FASTCURSOR_DATA", str(tmp_path / "data"))
    return tmp_path / "data"


@pytest.fixture
def start(monkeypatch):
    def _start(problem=None):
        fake = FakeApp(problem)
        monkeypatch.setattr(app, "build", lambda settings: fake)
        monkeypatch.setattr(cli, "_end_now", lambda: fake.calls.append("end"))
        return cli.main([]), fake.calls

    return _start


def test_run_and_end(start, data):
    assert start() == (0, ["start", "run", "end"])
    SingleInstance(data / cli.LOCK_FILE).release()  # free again


def test_a_hanging_thread_does_not_hold_the_process():
    code = """
import time
from concurrent.futures import ThreadPoolExecutor
from fastcursor.__main__ import _end_now
ThreadPoolExecutor(1).submit(time.sleep, 20)
_end_now()
"""
    assert subprocess.run([sys.executable, "-c", code], timeout=10).returncode == 0


def test_a_failed_start_ends_cleanly(start, data, capsys):
    assert start(FastcursorError("cs2.exe is running.")) == (1, ["start", "close"])
    assert capsys.readouterr().err == "cs2.exe is running.\n"
    SingleInstance(data / cli.LOCK_FILE).release()


def test_second_instance(start, data, capsys):
    lock = SingleInstance(data / cli.LOCK_FILE)
    assert start() == (1, [])
    assert "already runs" in capsys.readouterr().err
    lock.release()


def test_without_a_console_errors_are_shown_in_a_window(start, monkeypatch):
    """As under pythonw.exe."""
    shown = []
    monkeypatch.setattr(tkinter, "Tk", lambda: Mock())
    monkeypatch.setattr(messagebox, "showerror", lambda title, text, parent: shown.append(text))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert start(FastcursorError("cs2.exe is running."))[0] == 1
    assert start(ZeroDivisionError("a bug"))[0] == 1
    assert shown[0] == "cs2.exe is running."
    assert "Traceback" in shown[1] and "ZeroDivisionError: a bug" in shown[1]


def test_with_a_console_a_bug_keeps_its_traceback(start):
    with pytest.raises(ZeroDivisionError):
        start(ZeroDivisionError("a bug"))


def test_wrong_settings(data, capsys):
    data.mkdir()
    (data / "settings.toml").write_text("hotkey = 5")
    assert cli.main(["doctor"]) == 1
    assert "hotkey must be a str" in capsys.readouterr().err


def test_doctor_and_bench_return_their_exit_code(monkeypatch):
    seen = []
    monkeypatch.setattr(doctor, "run_doctor", lambda settings: 1)
    monkeypatch.setattr(bench, "run_bench", lambda settings, claude: seen.append(claude) or 0)
    assert [cli.main([c]) for c in ("doctor", "bench")] == [1, 0]
    assert cli.main(["bench", "--no-claude"]) == 0
    assert seen == [True, False]


def test_get_voice(monkeypatch, data, capsys):
    folders = []
    monkeypatch.setattr(voice, "installed", lambda folder: folder in folders)
    monkeypatch.setattr(voice, "download", Mock(side_effect=OSError("no connection")))
    assert cli.main(["get-voice"]) == 1 and "The download failed: no connection" in capsys.readouterr().err
    older = data / "speech-model"
    older.mkdir()
    (older / "vocab.txt").write_text("слово")
    monkeypatch.setattr(voice, "download", folders.append)
    assert cli.main(["get-voice"]) == cli.main(["get-voice"]) == 0
    assert folders == [data / "speech-model-en"] and "ready" in capsys.readouterr().out
    assert not older.exists() and (data / "settings.toml").exists()


def test_as_a_real_command():
    def fastcursor_command(*args):
        return subprocess.run([sys.executable, "-m", "fastcursor", *args], capture_output=True, text=True)

    assert fastcursor_command("--version").stdout.strip() == fastcursor.__version__
    assert fastcursor_command("unknown").returncode == 2


def test_a_title_that_the_output_cannot_show_does_not_stop_doctor(monkeypatch):
    monkeypatch.setattr(doctor, "run_doctor", lambda settings: print("\U0001f600"))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), "cp1252"))
    cli.main(["doctor"])
    sys.stdout.flush()
    assert sys.stdout.buffer.getvalue().strip() == b"?"


def test_install_script_is_ascii():
    """Windows PowerShell 5.1 does not read a file without a byte order mark as UTF-8."""
    assert INSTALL.read_bytes().isascii()


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows PowerShell")
def test_install_script_in_windows_powershell():
    options = ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", INSTALL, "-AllowElevated", "-Dir", r"Q:\my dir"]
    done = subprocess.run(["powershell", *options], capture_output=True, text=True)
    assert done.returncode == 1 and r"There is no drive Q:\ for Q:\my dir." in done.stdout
