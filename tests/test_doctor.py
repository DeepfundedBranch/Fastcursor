import sys
import time

import pytest
from fakes import FakeDesktop, element

import fastcursor.chrome
from fastcursor import config, doctor
from fastcursor.__main__ import LOCK_FILE
from fastcursor.app import SingleInstance
from fastcursor.claude import sdk_backend
from fastcursor.claude.usage import Usage
from fastcursor.errors import ClaudeUnavailable, FastcursorError
from fastcursor.model import AppEntry

PAID_CREDENTIALS = sdk_backend.paid_credentials
PLAN = {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "pro"}


@pytest.fixture
def settings(tmp_path):
    return config.load(tmp_path / "data")


@pytest.fixture
def desktop():
    return FakeDesktop([element("button", "Save")], apps=[AppEntry("Notepad", "notepad")])


@pytest.fixture
def run(settings, desktop, monkeypatch, capsys):
    """Everything is in order, until a test changes it."""
    monkeypatch.setattr("fastcursor.win.screen.per_monitor_aware", lambda: True)
    monkeypatch.setattr(fastcursor.chrome, "find_chrome", lambda path: r"C:\chrome.exe")
    monkeypatch.setattr(sdk_backend, "find_claude", lambda settings: r"C:\claude.exe")
    monkeypatch.setattr(sdk_backend, "auth_status", lambda settings: PLAN)
    monkeypatch.setattr(sdk_backend, "paid_credentials", lambda environ: [])

    def _run(make_desktop=lambda: desktop):
        code = doctor.run_doctor(settings, make_desktop)
        out = capsys.readouterr().out
        assert out.endswith("Problems found. Correct the lines with PROBLEM.\n" if code else "\nReady.\n")
        assert ("[PROBLEM]" in out) == bool(code)
        return code, out

    return _run


def fail(error):
    def broken(*args, **kw):
        raise error

    return broken


def test_ready(run, desktop, settings):
    code, out = run()
    assert code == 0
    assert "Monitor 1: 2560x1440, scale 100%, at 0, 0, main" in out
    assert "Monitor 2: 1920x1080, scale 100%, at 2560, 0" in out
    assert "UI Automation: 1 elements in" in out and "Claude login: claude.ai, plan: pro" in out
    assert "ctrl+shift+space is free" in out and "ctrl+alt+end is free" in out
    assert desktop.closed
    assert sorted(p.name for p in settings.data_dir.iterdir()) == [
        "fastcursor.lock", "protected_games.txt", "settings.toml",
    ]  # fmt: skip


@pytest.mark.parametrize(
    "change, line",
    [
        ({"elevated": True}, "Rights: this window runs as administrator"),
        ({"add_hotkey": fail(FastcursorError("Another program already uses it."))}, "uses it. Change stop_hotkey in"),
    ],
)
def test_desktop_problems(run, desktop, change, line):
    for name, value in change.items():
        setattr(desktop, name, value)
    code, out = run()
    assert code == 1 and line in out


def test_wrong_scaling_is_a_problem(run, monkeypatch):
    monkeypatch.setattr("fastcursor.win.screen.per_monitor_aware", lambda: False)
    code, out = run()
    assert code == 1 and "[PROBLEM] Scaling" in out and sys.executable in out


def test_a_running_game_is_only_a_warning(run, desktop):
    desktop.processes |= {"cs2.exe"}
    code, out = run()
    assert code == 0 and "[warning] Protected games: cs2.exe runs now" in out


def test_hotkeys_of_the_running_app_are_fine(run, desktop, settings):
    desktop.add_hotkey = fail(FastcursorError("Another program already uses it."))
    lock = SingleInstance(settings.data_dir / LOCK_FILE)
    try:
        code, out = run()
    finally:
        lock.release()
    assert code == 0 and "Hotkeys: in use by fastcursor" in out


@pytest.mark.parametrize("name", ["running_processes", "monitors", "add_hotkey", "elements", "apps", "close"])
def test_one_broken_part_does_not_hide_the_others(run, desktop, name):
    setattr(desktop, name, fail(OSError("broken")))
    code, out = run()
    assert code == (name != "close")  # after close() nothing is checked any more
    for part in ("Rights:", "Protected games", "Scaling", "Hotkeys", "UI Automation", "Apps", "Chrome", "Claude login"):
        assert part in out
    assert out.count("OSError: broken") == (name != "close")


def test_without_a_desktop_the_rest_is_still_checked(run):
    code, out = run(fail(OSError("no COM")))
    assert code == 1 and "Windows: OSError: no COM" in out and "Chrome:" in out and "Claude login" in out


def test_voice(run, settings, monkeypatch):
    assert "Voice: off, because the speech model is missing. To get it, run: fastcursor get-voice" in run()[1]
    monkeypatch.setattr(doctor, "installed", lambda folder: folder == settings.speech_model)
    monkeypatch.setattr(doctor, "microphone_name", lambda: "Headset")
    code, out = run()
    assert code == 0 and "hold ctrl+shift+space and speak, or tap it to type. Microphone: Headset" in out
    assert out.count("ctrl+shift+space is free") == 1
    settings.voice_hotkey = "f9"
    out = run()[1]
    assert "Voice: hold f9 and speak. Microphone: Headset" in out and "Hotkeys: f9 is free" in out
    assert 'Hands-free: on, so the microphone is always open. Say "Hey Jarvis" and a command.' in out
    monkeypatch.setattr(doctor, "microphone_name", fail(FastcursorError("Windows has no microphone.")))
    code, out = run()
    assert code == 0 and "[warning] Voice: Windows has no microphone." in out
    settings.voice_hotkey = ""
    assert "Voice: off, because voice_hotkey" in run()[1]


def test_missing_chrome(run, monkeypatch):
    monkeypatch.setattr(fastcursor.chrome, "find_chrome", lambda path: None)
    code, out = run()
    assert code == 1 and "[PROBLEM] Chrome: not found" in out


@pytest.mark.parametrize(
    "status, line",
    [
        ({"loggedIn": False, "authMethod": "none"}, "not logged in"),
        ({"loggedIn": True, "authMethod": "api_key"}, "api_key is paid usage"),
        ({"loggedIn": True, "authMethod": "third_party"}, "third_party is paid usage"),
    ],
)
def test_login_problems(run, monkeypatch, status, line):
    monkeypatch.setattr(sdk_backend, "auth_status", lambda settings: status)
    code, out = run()
    assert code == 1 and line in out


def test_claude_that_does_not_run(run, monkeypatch):
    monkeypatch.setattr(sdk_backend, "auth_status", fail(ClaudeUnavailable("Claude Code cannot run.")))
    code, out = run()
    assert code == 1 and "[PROBLEM] Claude: Claude Code cannot run.\n" in out


def test_api_key_is_a_problem_and_never_printed(run, monkeypatch):
    monkeypatch.setattr(sdk_backend, "paid_credentials", PAID_CREDENTIALS)
    monkeypatch.setattr(sdk_backend, "auth_status", fail(AssertionError("must not run")))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    code, out = run()
    assert code == 1 and "paid usage are set: ANTHROPIC_API_KEY" in out and "sk-secret" not in out


def test_reached_limit(run, settings):
    Usage(settings.usage_file).set_limit(time.time() + 3600)
    code, out = run()
    assert code == 0 and "[warning] Claude limit: the plan limit is reached" in out


def test_routes(run, settings, tmp_path):
    settings.vault_dir = str(tmp_path / "vault")
    code, out = run()
    assert code == 1 and "vault does not exist. Correct vault_dir" in out
    assert not (tmp_path / "vault").exists()

    (tmp_path / "vault").mkdir()
    (tmp_path / "vault" / "bad.md").write_text("---\ncommand: do it\n---\n")
    code, out = run()
    assert code == 0 and "Routes: 0 usable" in out and "[warning] Routes: bad.md: " in out


def test_read_only_folder(run, monkeypatch):
    monkeypatch.setattr(doctor.tempfile, "TemporaryFile", fail(PermissionError(13, "Permission denied")))
    code, out = run()
    assert code == 1 and "is not writable: Permission denied" in out
