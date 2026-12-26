"""Runs the real Claude Code CLI against a local stub. No login, no request leaves the machine."""

import asyncio
import io
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import claude_agent_sdk
import pytest
from claude_agent_sdk import RateLimitInfo
from PIL import Image
from stub_api import Answer, StubApi, clean_env

from fastcursor.claude import sdk_backend
from fastcursor.claude.prompt import SYSTEM
from fastcursor.claude.sdk_backend import SdkBackend, auth_status, find_claude, paid_credentials
from fastcursor.claude.usage import Usage
from fastcursor.config import Settings
from fastcursor.errors import ApiKeyPresent, ClaudeUnavailable, LimitReached, Stopped

CLI = Path(claude_agent_sdk.__file__).parent / "_bundled" / ("claude.exe" if sys.platform == "win32" else "claude")
needs_cli = pytest.mark.skipif(not CLI.exists(), reason="this claude-agent-sdk wheel has no CLI")
KEEP = {"PATH", "PYTEST_CURRENT_TEST", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP"}


@pytest.fixture(autouse=True)
def nothing_inherited(monkeypatch):
    """The SDK gives the CLI our environment, and a developer's own Claude variables must not get there."""
    for name in list(os.environ):
        if name.upper() not in KEEP:
            monkeypatch.delenv(name)


class Kit:
    def __init__(self, folder, *script, env=None):
        self.api = StubApi(*script)
        home = folder / "home"
        home.mkdir()
        self.usage = Usage(folder / "usage.json")
        self.settings = Settings(data_dir=folder, claude_path=str(CLI))
        self.backend = SdkBackend(self.settings, self.usage, env={**clean_env(self.api.url, str(home)), **(env or {})})

    def ask(self, text="hello", tier="haiku", **kw):
        return self.backend.ask(text, tier=tier, **kw)

    def ready(self):
        """Warm up and wait for it, as the user's typing time does."""
        self.backend.warm()

        async def spare():
            return (await (await self.backend._spare).get_server_info())["pid"]

        return asyncio.run_coroutine_threadsafe(spare(), self.backend._loop).result(10)

    def pid(self):
        async def current():
            return (await self.backend._client.get_server_info())["pid"]

        return asyncio.run_coroutine_threadsafe(current(), self.backend._loop).result(10)


@pytest.fixture
def kit(tmp_path):
    made = []

    def make(*script, **kw):
        kit = Kit(tmp_path, *script, **kw)
        kit.api.__enter__()
        made.append(kit)
        return kit

    yield make
    for k in made:
        k.backend.close()
        k.api.__exit__()
        assert k.api.dummy_credential_only
        assert k.api.other_paths == []


def user_text(request):
    content = request["messages"][-1 if request["messages"][-1]["role"] == "user" else -2]["content"]
    return content if isinstance(content, str) else content[-1]["text"]


# The real CLI


@needs_cli
def test_request_holds_no_tools_and_only_our_prompt(kit):
    k = kit("click 1\ndone")
    secret = Path(k.settings.data_dir) / "secret.txt"
    secret.write_text("private")
    text = f"/model opus @{secret}\nä"
    reply = k.ask(text)
    assert (reply.text, reply.model) == ("click 1\ndone", "claude-haiku-5-5")
    [request] = k.api.requests
    assert request["tools"] == []
    assert request["model"] == "claude-haiku-5-5"
    assert request["output_config"]["effort"] == "low"
    assert user_text(request) == text  # no slash command and no file mention was expanded
    assert "private" not in json.dumps(request)
    system = [block["text"] for block in request["system"]]
    assert system[-1] == SYSTEM and sum(map(len, system[:-1])) < 200
    assert sum(len(json.dumps(m)) for m in request["messages"]) < len(text) + 400
    assert k.usage.by_tier == {"haiku": 1}


@needs_cli
def test_conversation_keeps_its_process_and_new_uses_the_warm_one(kit):
    k = kit("one", "two", "three")
    waiting = k.ready()
    k.ask("a", new=True)
    first = k.pid()
    k.ask("b")
    assert first == waiting == k.pid()
    assert len([m for m in k.api.requests[1]["messages"] if m["role"] == "assistant"]) == 1
    waiting = k.ready()
    k.ask("c", new=True)
    assert k.pid() == waiting != first
    assert not [m for m in k.api.requests[2]["messages"] if m["role"] == "assistant"]


@needs_cli
def test_tier_changes_the_model_in_the_same_conversation(kit):
    k = kit("one", "two", "three")
    assert [k.ask(tier=t).model for t in ("haiku", "sonnet", "opus")] == [
        "claude-haiku-5-5",
        "claude-sonnet-5-6",
        "claude-opus-5-6",
    ]
    assert [r["model"] for r in k.api.requests] == ["claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6"]
    assert len([m for m in k.api.requests[2]["messages"] if m["role"] == "assistant"]) == 2
    assert all(c["max_tokens"] == 1 for c in k.api.model_checks)
    print(f"\nextra model checks by the CLI: {len(k.api.model_checks)}")


@needs_cli
def test_images_arrive_unchanged(kit):
    k = kit()
    file = io.BytesIO()
    Image.effect_noise((1280, 720), 40).convert("RGB").save(file, "JPEG")
    k.ask("look at this", images=[file.getvalue(), file.getvalue()])
    image, second, text = k.api.requests[0]["messages"][0]["content"]
    assert second["source"] == image["source"]
    assert image["source"]["media_type"] == "image/jpeg" and text["text"] == "look at this"
    assert len(image["source"]["data"]) == (len(file.getvalue()) + 2) // 3 * 4


@needs_cli
def test_stop_is_quick_and_the_next_conversation_is_clean(kit):
    k = kit(Answer("too late", delay=20), "fresh")
    stopped = threading.Event()
    pressed = []

    def press():
        while not k.api.requests:
            time.sleep(0.005)
        pressed.append(time.perf_counter())
        stopped.set()

    threading.Thread(target=press).start()
    with pytest.raises(Stopped):
        k.ask(stop=stopped.is_set)
    seconds = time.perf_counter() - pressed[0]
    print(f"\nstop took {seconds * 1000:.0f} ms")
    assert seconds < 0.05
    assert k.ask("next", new=True).text == "fresh"
    assert "hello" not in json.dumps(k.api.requests[-1]["messages"])


@needs_cli
def test_silence_ends_with_a_message(kit, monkeypatch):
    monkeypatch.setattr(sdk_backend, "CALL_LIMIT_S", 0.5)
    k = kit()
    k.ready()
    k.api.script.append(Answer("late", delay=20))
    with pytest.raises(ClaudeUnavailable, match="did not answer"):
        k.ask()


@needs_cli
def test_a_waiting_process_that_died_is_replaced(kit):
    k = kit("back")
    pid = k.ready()
    os.kill(pid, 9)
    time.sleep(0.2)
    assert k.ask(new=True).text == "back"
    assert k.pid() != pid


RESET = int(time.time()) + 3600


def headers(status, share, overage="rejected", in_use="false", claim="five_hour"):
    base = "anthropic-ratelimit-unified-"
    values = {"status": status, "reset": RESET, "representative-claim": claim, "5h-utilization": share}
    values |= {"5h-reset": RESET, "overage-status": overage, "overage-in-use": in_use}
    return {base + k: str(v) for k, v in values.items()}


@needs_cli
def test_plan_limit(kit):
    k = kit(Answer("limit", 429, "rate_limit_error", headers("rejected", 1)))
    with pytest.raises(LimitReached, match="limit") as e:
        k.ask()
    assert e.value.resets_at == RESET
    assert len(k.api.requests) == 1  # no retry


@needs_cli
def test_paid_overage_stops_all_further_calls(kit):
    k = kit(Answer("click 1", headers=headers("rejected", 1, "allowed", "true")))
    assert k.ask().text == "click 1"  # this one is already paid
    assert k.usage.limit_until == RESET
    with pytest.raises(LimitReached, match="paid usage"):
        k.ask()
    assert len(k.api.requests) == 1


@needs_cli
def test_not_logged_in(kit):
    k = kit(*[Answer("invalid", 401, "authentication_error")] * 9)
    with pytest.raises(ClaudeUnavailable, match="Run 'claude' once and log in"):
        k.ask()


@needs_cli
def test_no_credit(kit):
    k = kit(Answer("Your credit balance is too low to access the Anthropic API.", 400, "invalid_request_error"))
    with pytest.raises(LimitReached, match="paid usage"):
        k.ask()


@needs_cli
@pytest.mark.parametrize(
    "env, name",
    [
        ({"ANTHROPIC_API_KEY": "test-key"}, "ANTHROPIC_API_KEY"),
        ({"ANTHROPIC_AUTH_TOKEN": "test-token"}, "ANTHROPIC_AUTH_TOKEN"),
        ({"CLAUDE_CODE_USE_BEDROCK": "1"}, "bedrock"),
    ],
)
def test_the_cli_itself_reports_a_paid_account(kit, env, name):
    """A second net: this also catches a key that `claude` stored itself."""
    k = kit(env=env)
    with pytest.raises(ApiKeyPresent, match=name):
        k.ask()
    assert k.api.requests == []


@needs_cli
def test_a_key_stored_by_a_console_login_is_refused(kit, tmp_path):
    k = kit()
    (tmp_path / "home" / ".claude.json").write_text(json.dumps({"primaryApiKey": "test-key"}))
    with pytest.raises(ApiKeyPresent, match="managed key"):
        k.ask()
    assert k.api.requests == []


@needs_cli
def test_overhead_per_call(kit):
    k = kit()
    start = time.perf_counter()
    k.ready()
    connect = time.perf_counter() - start
    before, after, warm = [], [], []
    for i in range(20):
        start = time.perf_counter()
        k.ask("x" * 3000, new=i == 0)
        end = time.perf_counter()
        before.append((k.api.arrived[-1] - start) * 1000)
        after.append((end - k.api.answered[-1]) * 1000)
    for _ in range(3):
        k.ready()
        start = time.perf_counter()
        k.ask(new=True)
        warm.append((k.api.arrived[-1] - start) * 1000)
    print(
        f"\nCLI start {connect * 1000:.0f} ms, per call {statistics.median(before):.1f} ms before the request leaves "
        f"and {statistics.median(after):.1f} ms after the answer, first call on a warm process {max(warm):.1f} ms"
    )
    assert statistics.median(before) + statistics.median(after) < 100


# Without the CLI


@pytest.mark.parametrize(
    "name",
    [
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_PROFILE",
        "ANTHROPIC_CUSTOM_HEADERS",
        "ANTHROPIC_FOUNDRY_API_KEY",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY",
        "CLAUDE_CODE_USE_ANTHROPIC_AWS",
    ],
)
def test_paid_variables_stop_everything_before_a_process_starts(tmp_path, monkeypatch, name):
    monkeypatch.setenv(name, "value-to-hide")
    monkeypatch.setattr(SdkBackend, "_options", lambda self: pytest.fail("a process would start"))
    backend = SdkBackend(Settings(data_dir=tmp_path), Usage(tmp_path / "usage.json"))
    backend.warm()
    with pytest.raises(ApiKeyPresent, match=f"^{name} is set.*Remove the variable") as e:
        backend.ask("hello", tier="haiku", new=True)
    assert "value-to-hide" not in str(e.value)
    backend.close()


def test_harmless_variables():
    names = ("ANTHROPIC_MODEL", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_POWERSHELL_TOOL", "ANTHROPIC_LOG", "PATH")
    assert paid_credentials(dict.fromkeys(names, "x")) == []
    assert paid_credentials({"ANTHROPIC_API_KEY": ""}) == []


@pytest.mark.parametrize(
    "raw, limited",
    [
        (
            {"overageStatus": "rejected", "unifiedWindows": {"five_hour": {"utilization": 1.0, "resetsAt": RESET}}},
            False,
        ),
        ({"overageStatus": "allowed", "unifiedWindows": {"five_hour": {"utilization": 0.98, "resetsAt": 9}}}, False),
        ({"overageStatus": "allowed", "unifiedWindows": {"seven_day": {"utilization": 0.99, "resetsAt": RESET}}}, True),
        ({"unifiedWindows": {"five_hour": {"utilization": 0.995, "resetsAt": RESET}}}, True),
        ({"overageStatus": "rejected", "isUsingOverage": True}, True),
        ({}, False),
    ],
)
def test_calls_stop_before_the_plan_is_used_up_unless_credits_are_off(tmp_path, raw, limited):
    usage = Usage(tmp_path / "usage.json")
    backend = SdkBackend(Settings(data_dir=tmp_path), usage)
    backend._stop_before_paid_usage(
        RateLimitInfo("allowed", resets_at=RESET, overage_status=raw.get("overageStatus"), raw=raw)
    )
    assert usage.limit_until == (RESET if limited else None)


def test_no_console_window_on_windows():
    seen = {}

    class Base:
        async def subprocess_exec(self, *args, **kwargs):
            seen.update(kwargs)

    loop = type("Loop", (sdk_backend._NoWindow, Base), {})()
    asyncio.run(loop.subprocess_exec(None, "claude", creationflags=1))
    assert seen["creationflags"] == 0x08000001


def test_find_claude(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path)
    monkeypatch.setattr(sdk_backend.shutil, "which", lambda name: r"C:\npm\claude.CMD")
    assert find_claude(settings) is None
    monkeypatch.setattr(sdk_backend.shutil, "which", lambda name: "/usr/bin/claude")
    assert find_claude(settings) == "/usr/bin/claude"
    settings.claude_path = "/own/claude"
    assert find_claude(settings) == "/own/claude"


@needs_cli
def test_auth_status_of_the_bundled_cli(tmp_path, monkeypatch):
    monkeypatch.setattr(sdk_backend.shutil, "which", lambda name: None)
    for name, value in clean_env("http://127.0.0.1:9", str(tmp_path)).items():
        monkeypatch.setenv(name, value)
    status = auth_status(Settings(data_dir=tmp_path))
    assert status["loggedIn"] is True and status["authMethod"] == "oauth_token"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    assert auth_status(Settings(data_dir=tmp_path))["authMethod"] == "api_key"


def test_auth_status_when_not_logged_in(tmp_path, monkeypatch):
    done = subprocess.CompletedProcess([], 1, b'{"loggedIn": false, "authMethod": "none"}', b"")
    monkeypatch.setattr(sdk_backend.subprocess, "run", lambda *a, **kw: done)
    assert auth_status(Settings(data_dir=tmp_path, claude_path="x")) == {"loggedIn": False, "authMethod": "none"}
    done.stdout = b"error: unknown command"
    with pytest.raises(ClaudeUnavailable, match="no login status"):
        auth_status(Settings(data_dir=tmp_path, claude_path="x"))


def test_missing_cli(tmp_path):
    settings = Settings(data_dir=tmp_path, claude_path=str(tmp_path / "missing.exe"))
    with pytest.raises(ClaudeUnavailable, match="cannot run"):
        auth_status(settings)
    backend = SdkBackend(settings, Usage(tmp_path / "usage.json"))
    with pytest.raises(ClaudeUnavailable, match="was not found"):
        backend.ask("hello", tier="haiku")
    backend.close()
