import json
import threading
import time
from datetime import date

import pytest

from fastcursor.claude import usage as usage_module
from fastcursor.claude.usage import Usage


def test_counts_per_tier_and_survives_a_restart(tmp_path):
    file = tmp_path / "usage.json"
    usage = Usage(file)
    for tier in ("haiku", "haiku", "opus"):
        usage.add(tier)
    again = Usage(file)
    assert usage.calls_today == again.calls_today == 3
    assert again.by_tier == {"haiku": 2, "opus": 1}


def test_starts_at_zero_after_midnight(tmp_path, monkeypatch):
    usage = Usage(tmp_path / "usage.json")
    usage.add("haiku")

    class Tomorrow(date):
        @classmethod
        def today(cls):
            return date.fromordinal(date.today().toordinal() + 1)

    monkeypatch.setattr(usage_module, "date", Tomorrow)
    assert usage.calls_today == 0
    assert Usage(tmp_path / "usage.json").calls_today == 0
    usage.add("haiku")
    assert usage.calls_today == 1


def test_limit_ends_by_itself_and_survives_a_restart(tmp_path):
    usage = Usage(tmp_path / "usage.json")
    assert not usage.limited()
    until = time.time() + 60
    usage.set_limit(until)
    assert Usage(tmp_path / "usage.json").limit_until == until
    assert usage.limited()
    usage.set_limit(time.time() - 1)
    assert not usage.limited()
    assert usage.limit_until is None


@pytest.mark.parametrize(
    "content", ["", "{", "[]", "null", '{"day": 1}', '{"day": "x", "calls": 3, "limit_until": "y"}']
)
def test_damaged_file_is_ignored(tmp_path, content):
    file = tmp_path / "usage.json"
    file.write_text(content)
    usage = Usage(file)
    assert usage.calls_today == 0
    usage.add("haiku")
    assert json.loads(file.read_text())["calls"] == {"haiku": 1}


def test_threads_lose_no_call(tmp_path):
    usage = Usage(tmp_path / "usage.json")
    threads = [threading.Thread(target=lambda: [usage.add("haiku") for _ in range(25)]) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert usage.calls_today == 200


def test_a_folder_that_cannot_be_written_does_not_break_a_call(tmp_path):
    usage = Usage(tmp_path / "missing" / "usage.json")
    usage.add("haiku")
    assert usage.calls_today == 1
