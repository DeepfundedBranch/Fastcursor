import json
import os
import threading

import pytest

from fastcursor.stats import RouteStats


@pytest.fixture
def file(tmp_path):
    return tmp_path / "data" / "stats.json"


def wait_for_writers():
    for thread in threading.enumerate():
        if thread.name == "stats":
            thread.join()


def test_rate_is_smoothed(file):
    stats = RouteStats(file)
    assert stats.rate("new") == 0.5 and stats.runs("new") == 0
    for ok in (True, True, False):
        stats.record("a", ok, 1.0)
    assert stats.rate("a") == 3 / 5 and stats.runs("a") == 3
    assert stats.runs("new") == 0


def test_survives_a_restart(file):
    stats = RouteStats(file)
    stats.record("suche ü", True, 1.25)
    stats.record("suche ü", False, 0.5)
    stats.flush()
    assert RouteStats(file).rate("suche ü") == 0.5
    assert json.loads(file.read_text()) == {"suche ü": {"runs": 2, "ok": 1, "seconds": 1.75}}
    wait_for_writers()
    assert [p.name for p in file.parent.iterdir()] == ["stats.json"]


def test_is_written_in_the_background_without_flush(file):
    RouteStats(file).record("a", True, 1)
    wait_for_writers()
    assert RouteStats(file).runs("a") == 1


def test_a_slow_disk_does_not_delay_a_command(file, monkeypatch):
    stats, release = RouteStats(file), threading.Event()
    original = os.replace
    monkeypatch.setattr(os, "replace", lambda *a: release.wait(10) and original(*a))
    stats.record("a", True, 1)
    stats.record("a", True, 1)  # both return while the first write hangs
    assert stats.runs("a") == 2 and not file.exists()
    release.set()
    stats.flush()
    assert RouteStats(file).runs("a") == 2


def test_a_failed_write_is_tried_again(file, monkeypatch):
    stats = RouteStats(file)

    def fail(*args):
        raise PermissionError("in use")

    with monkeypatch.context() as m:
        m.setattr(os, "replace", fail)
        stats.record("a", True, 1)
        wait_for_writers()
    assert not file.exists()
    stats.flush()
    assert RouteStats(file).runs("a") == 1


@pytest.mark.parametrize(
    "text",
    ["", "{", "[1]", "null", '{"a": 1}', '{"a": {"runs": 1}}', '{"a": {"runs": 1, "ok": 2, "seconds": 0}}', "\x00\xff",
     '{"a": {"runs": 1e999, "ok": 0, "seconds": 0}}'],
)  # fmt: skip
def test_a_corrupt_file_is_kept_as_backup(file, text):
    file.parent.mkdir()
    file.write_bytes(text.encode("latin-1"))
    stats = RouteStats(file)
    assert stats.runs("a") == 0
    assert (file.parent / "stats.json.bak").read_bytes() == text.encode("latin-1")
    stats.record("a", True, 1)
    stats.flush()
    assert RouteStats(file).runs("a") == 1


def test_many_threads(file):
    stats = RouteStats(file)

    def work():
        for _ in range(50):
            stats.record("a", True, 0.01)
            stats.rate("a")

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stats.flush()
    assert stats.runs("a") == RouteStats(file).runs("a") == 400
