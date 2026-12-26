import json
from datetime import date, timedelta

import pytest

from fastcursor.model import Step, StepResult, Target
from fastcursor.steplog import StepLog, scrub


@pytest.fixture
def log(tmp_path):
    log = StepLog(tmp_path / "logs")
    yield log
    log.close()


def lines(log):
    log.close()
    text = (log._folder / f"{date.today()}.jsonl").read_text(encoding="utf-8")
    return text, [json.loads(line) for line in text.splitlines()]


def test_typed_text_is_never_in_the_log(log):
    step = Step("type", Target("edit", "Search", app="notepad.exe"), text="my secret\ntext")
    log.write(
        "route", StepResult(step, False, "Cannot set 'my secret\\ntext' or MY SECRET.", "set_value", {"act": 1.5})
    )
    text, [entry] = lines(log)
    assert "secret" not in text.casefold()
    assert (entry["length"], entry["role"], entry["name"], entry["app"]) == (14, "edit", "Search", "notepad.exe")
    assert (entry["source"], entry["action"], entry["ok"]) == ("route", "type", False)
    assert (entry["method"], entry["ms"]) == ("set_value", {"act": 1.5})
    assert entry["error"].startswith("Cannot set '[text]'")


@pytest.mark.parametrize("action", ["navigate", "open_app", "switch_window"])
def test_other_texts_from_the_command_are_only_a_length(log, action):
    log.write(
        "route", StepResult(Step(action, text="https://a.example/?q=cats"), False, "No https://a.example/?q=cats")
    )
    text, [entry] = lines(log)
    assert "cats" not in text and entry["length"] == 25


def test_shortcuts_are_readable_but_characters_are_not(log):
    for keys in ("ctrl+s", "enter", "x", "shift+X"):
        log.write("claude", StepResult(Step("key", text=keys), True))
    log.write("claude", StepResult(Step("scroll", text="down"), True))
    _, entries = lines(log)
    assert [e.get("text") for e in entries] == ["ctrl+s", "enter", None, None, "down"]


def test_events(log):
    log.event("protected_app", name="cs2.exe")
    _, [entry] = lines(log)
    assert entry["event"] == "protected_app" and entry["name"] == "cs2.exe" and entry["time"]


def test_close_twice_and_write_after_close(log):
    log.event("start")
    log.close()
    log.close()
    log.event("late")
    assert len(lines(log)[1]) == 1


def test_a_disk_error_does_not_end_the_log(tmp_path):
    (tmp_path / "logs").write_text("a file, not a folder")
    log = StepLog(tmp_path / "logs")
    log.event("one")
    log.event("two")
    log.close()
    assert not log._thread.is_alive()


def test_old_files_are_deleted_and_other_files_stay(tmp_path):
    old, recent = (tmp_path / f"{date.today() - timedelta(days=d)}.jsonl" for d in (31, 30))
    other = tmp_path / "notes.jsonl"
    for file in (old, recent, other):
        file.write_text("{}\n")
    StepLog(tmp_path).close()
    assert not old.exists() and recent.exists() and other.exists()


def test_scrub():
    assert scrub('No field "Anna" for anna.', ["Anna", ""]) == 'No field "[text]" for [text].'
    assert scrub("Nothing to hide", []) == "Nothing to hide"
    assert scrub('{"text": "a\\"b"}', ['a"b']) == '{"text": "[text]"}'
    assert scrub("No page ?q=black%20cats", ["black cats"]) == "No page ?q=[text]"
