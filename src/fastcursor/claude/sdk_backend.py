"""Claude through the Agent SDK and Claude Code's own login. No tools, no API key, no paid usage.

One CLI process holds one conversation. The next one waits, already started, so that a command
does not pay for a process start. An asyncio loop in its own thread owns the SDK client.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Coroutine, Mapping, Sequence
from concurrent import futures
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import Settings
from ..errors import ApiKeyPresent, ClaudeUnavailable, FastcursorError, LimitReached, Stopped
from ..interfaces import Reply
from .prompt import SYSTEM
from .usage import Usage

if TYPE_CHECKING:  # the real import takes half a second, so it happens in the Claude thread
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, RateLimitInfo

log = logging.getLogger(__name__)

MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-6", "opus": "claude-opus-5-6"}
EFFORT = "low"  # fixed when the process starts, so the same for all models
CALL_LIMIT_S = 60.0
STOP_CHECK_S = 0.02
FULL = 0.99  # share of a plan window from which the next call could be paid usage
FIVE_HOURS = 5 * 3600.0

# Each of these sends calls to a paid account or to another server instead of the plan.
_PAID = re.compile(
    r"ANTHROPIC_(\w*API_KEY|\w*AUTH_TOKEN|\w*BASE_URL|CUSTOM_HEADERS|PROFILE|FEDERATION_RULE_ID|UNIX_SOCKET)"
    r"|CLAUDE_CODE_USE_(BEDROCK|VERTEX|FOUNDRY|MANTLE|GATEWAY|ANTHROPIC_\w+)",
    re.IGNORECASE,
)

# What the CLI does not need to do here. Without the environment text a call is about 350 tokens shorter.
_QUIET = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CLAUDE_CODE_DISABLE_OFFICIAL_MARKETPLACE_AUTOINSTALL": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
    "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1",
    "CLAUDE_CODE_DISABLE_ENVIRONMENT_INFO": "1",
    "CLAUDE_CODE_DISABLE_CURRENT_DATE": "1",
    "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
    "CLAUDE_CODE_MAX_RETRIES": "2",
    "DISABLE_AUTOUPDATER": "1",
}


def paid_credentials(environ: Mapping[str, str]) -> list[str]:
    """Names, never values, of set variables that would make Claude Code leave the plan."""
    return sorted(name for name, value in environ.items() if value and _PAID.fullmatch(name))


def find_claude(settings: Settings) -> str | None:
    """The CLI to run. None means the copy inside the Agent SDK."""
    if settings.claude_path:
        return settings.claude_path
    path = shutil.which("claude")
    # npm installs a claude.cmd on Windows. The SDK refuses to run batch files.
    return None if path and path.lower().endswith((".cmd", ".bat")) else path


def auth_status(settings: Settings) -> dict[str, Any]:
    """The answer of `claude auth status`. It holds no token. "loggedIn" is always there, as a bool."""
    path = find_claude(settings)
    if not path:
        import claude_agent_sdk

        name = "claude.exe" if sys.platform == "win32" else "claude"
        path = str(Path(claude_agent_sdk.__file__).parent / "_bundled" / name)
    try:
        # Exit code 1 only means "not logged in", so the output decides.
        done = subprocess.run(
            [path, "auth", "status"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        status = json.loads(done.stdout)
        return {**status, "loggedIn": bool(status.get("loggedIn"))}
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ClaudeUnavailable(f"Claude Code cannot run ({path}): {e}") from e
    except (ValueError, TypeError, AttributeError) as e:
        raise ClaudeUnavailable(f"Claude Code gave no login status ({path}). Update it with 'claude update'.") from e


class _NoWindow:
    """Loop mixin: a console program that a windowless app starts must not open a console window."""

    async def subprocess_exec(self, *args: Any, **kwargs: Any) -> Any:
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | 0x08000000  # CREATE_NO_WINDOW
        return await super().subprocess_exec(*args, **kwargs)  # type: ignore[misc]


def _new_loop() -> asyncio.AbstractEventLoop:
    if sys.platform != "win32":
        return asyncio.new_event_loop()
    return type("NoWindowLoop", (_NoWindow, asyncio.ProactorEventLoop), {})()


def _run(loop: asyncio.AbstractEventLoop) -> None:
    loop.run_forever()
    loop.close()


class SdkBackend:
    """Implements Backend. `env` adds variables for the CLI; the tests use it to reach a local stub."""

    def __init__(self, settings: Settings, usage: Usage, env: Mapping[str, str] | None = None):
        self._settings, self._usage, self._env = settings, usage, dict(env or {})
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        # Below: only touched in the Claude thread.
        self._spare: asyncio.Task[ClaudeSDKClient] | None = None  # connected, no conversation yet
        self._client: ClaudeSDKClient | None = None  # the conversation
        self._tier = ""
        self._asking = False
        self._tasks: set[asyncio.Task] = set()  # keeps background tasks alive

    # Backend

    def warm(self) -> None:
        """End the finished conversation and have a new process ready. Returns at once."""
        with contextlib.suppress(Exception):
            self._submit(self._warm())

    def ask(
        self,
        prompt: str,
        *,
        tier: str,
        new: bool = False,
        images: Sequence[bytes] = (),
        stop: Callable[[], bool] | None = None,
    ) -> Reply:
        if until := self._usage.limit_until:
            raise LimitReached(
                "The Claude plan limit is reached or nearly reached, so more calls could be paid usage. "
                f"fastcursor calls Claude again after {_clock(until)}.",
                until,
            )
        future = self._submit(self._ask(prompt, tier, new, images))
        while not futures.wait([future], timeout=STOP_CHECK_S).done:
            if stop and stop():
                future.cancel()  # _ask interrupts Claude and drops the conversation
                raise Stopped("Stopped.")
        return future.result()

    def close(self) -> None:
        with self._lock:
            loop, self._loop = self._loop, None
        if loop:
            with contextlib.suppress(Exception):
                asyncio.run_coroutine_threadsafe(self._close(), loop).result(timeout=2)
            loop.call_soon_threadsafe(loop.stop)

    # The Claude thread

    def _submit(self, work: Coroutine[Any, Any, Any]) -> futures.Future:
        with self._lock:
            if self._loop is None:
                self._loop = _new_loop()
                threading.Thread(target=_run, args=(self._loop,), name="claude", daemon=True).start()
            return asyncio.run_coroutine_threadsafe(work, self._loop)

    def _background(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _warm(self) -> None:
        if not self._asking:
            self._drop()
            self._start_spare()

    def _start_spare(self) -> asyncio.Task[ClaudeSDKClient]:
        failed = self._spare and self._spare.done() and (self._spare.cancelled() or self._spare.exception())
        if self._spare is None or failed:
            self._spare = asyncio.create_task(self._connect())
            self._spare.add_done_callback(lambda task: task.cancelled() or task.exception())  # ask() reports it
        return self._spare

    async def _connect(self) -> ClaudeSDKClient:
        if names := paid_credentials(os.environ):
            are, them = ("is", "the variable") if len(names) == 1 else ("are", "the variables")
            raise ApiKeyPresent(
                f"{', '.join(names)} {are} set. fastcursor does not call Claude, because that would be paid usage. "
                f"Remove {them} and restart."
            )
        from claude_agent_sdk import ClaudeSDKClient

        client = ClaudeSDKClient(self._options())
        await client.connect()
        account = (await client.get_server_info() or {}).get("account") or {}
        if source := _paid_account(account):
            await client.disconnect()
            raise ApiKeyPresent(
                f"Claude Code would use {source}, which is paid usage, so fastcursor does not call Claude. "
                "Run 'claude auth login' and choose your Claude plan."
            )
        return client

    def _options(self) -> ClaudeAgentOptions:
        from claude_agent_sdk import ClaudeAgentOptions

        empty = self._settings.data_dir / "claude"  # so that no CLAUDE.md and no project is picked up
        empty.mkdir(parents=True, exist_ok=True)
        return ClaudeAgentOptions(
            cli_path=find_claude(self._settings),
            cwd=empty,
            model=MODELS["haiku"],
            effort=EFFORT,
            system_prompt=SYSTEM,
            tools=[],
            strict_mcp_config=True,
            setting_sources=[],
            skills=[],
            permission_mode="dontAsk",
            max_turns=1,
            verbatim_prompts=True,  # "@C:\file" in a window title must not attach that file
            settings=json.dumps({"crossSessionInbound": "refuse"}),  # other Claude sessions cannot write into this one
            extra_args={"no-session-persistence": None, "disable-slash-commands": None},
            # An empty folder for Console profiles: the CLI could fall back to one of them when the login expires.
            env={**_QUIET, "ANTHROPIC_CONFIG_DIR": str(empty), **self._env},
            stderr=log.debug,
        )

    async def _ask(self, prompt: str, tier: str, new: bool, images: Sequence[bytes]) -> Reply:
        from claude_agent_sdk import CLIConnectionError, CLINotFoundError, ProcessError

        self._asking = True
        try:
            async with asyncio.timeout(CALL_LIMIT_S):
                new = new or self._client is None
                try:
                    return await self._exchange(prompt, tier, new, images)
                except CLINotFoundError:
                    raise
                except (CLIConnectionError, ProcessError):
                    if not new:
                        raise
                    log.debug("the waiting process was gone, starting another", exc_info=True)
                    self._drop()
                    return await self._exchange(prompt, tier, new, images)
        except FastcursorError:
            raise
        except TimeoutError as e:
            self._drop()
            raise ClaudeUnavailable(f"Claude did not answer in {CALL_LIMIT_S:.0f} seconds.") from e
        except CLINotFoundError as e:
            raise ClaudeUnavailable("Claude Code was not found. Install it, or correct claude_path.") from e
        except asyncio.CancelledError:
            self._drop()
            raise
        except Exception as e:  # the SDK also raises plain Exception
            self._drop()
            raise ClaudeUnavailable(f"No connection to Claude: {e}") from e
        finally:
            self._asking = False

    async def _exchange(self, prompt: str, tier: str, new: bool, images: Sequence[bytes]) -> Reply:
        from claude_agent_sdk import AssistantMessage, RateLimitEvent, TextBlock

        start = time.perf_counter()
        if new:
            self._drop()
            spare = self._start_spare()
            try:
                self._client = await asyncio.shield(spare)
            finally:
                if spare.done():
                    self._spare = None
            self._tier = "haiku"
        client = self._client
        if tier != self._tier:
            await client.set_model(MODELS[tier])
            self._tier = tier
        await client.query(_with_images(prompt, images) if images else prompt)
        self._usage.add(tier)

        texts: list[str] = []
        model = error = ""
        limit: RateLimitInfo | None = None
        async for message in client.receive_response():
            if isinstance(message, RateLimitEvent):
                limit = message.rate_limit_info
            elif isinstance(message, AssistantMessage):
                texts += [block.text for block in message.content if isinstance(block, TextBlock)]
                model, error = message.model, message.error or error
        if limit:
            self._stop_before_paid_usage(limit)
        text = "\n".join(texts)
        if error:
            raise _error(error, text, limit)
        if not model:
            raise ClaudeUnavailable("Claude stopped without an answer.")
        return Reply(text, model, time.perf_counter() - start)

    def _stop_before_paid_usage(self, limit: RateLimitInfo) -> None:
        """Refuse the next calls when they are, or could become, paid usage credits.

        This sees paid usage only after the first paid call. Only turning usage credits off in the claude.ai
        settings rules it out completely. The server then reports overageStatus "rejected" and stops at the
        limit itself, so the last percent of the plan can be used.
        """
        raw = limit.raw
        paid = raw.get("isUsingOverage") or raw.get("overageInUse") or limit.rate_limit_type == "overage"
        if not paid and limit.overage_status == "rejected":
            return
        windows = raw.get("unifiedWindows") or {}
        full = [
            window.get("resetsAt")
            for name in ("five_hour", "seven_day")
            if (window := windows.get(name) or {}).get("utilization", 0) >= FULL
        ]
        if paid or full:
            until = max((t for t in full if t), default=None) or limit.resets_at or time.time() + FIVE_HOURS
            self._usage.set_limit(until)

    def _drop(self) -> None:
        """Leave the conversation. The process ends in the background."""
        client, self._client, self._tier = self._client, None, ""
        if client:
            self._background(self._end(client))

    async def _end(self, client: ClaudeSDKClient) -> None:
        # Without the interrupt the CLI would first finish the answer, for up to five seconds.
        with contextlib.suppress(Exception):
            async with asyncio.timeout(1):
                await client.interrupt()
        with contextlib.suppress(Exception):
            await client.disconnect()

    async def _close(self) -> None:
        self._drop()
        if self._spare:
            with contextlib.suppress(Exception):
                self._background(self._end(await self._spare))
        await asyncio.gather(*self._tasks, return_exceptions=True)


def _paid_account(account: Mapping[str, Any]) -> str:
    """What the CLI says it would bill, when that is not a Claude plan. Known before the first message is sent."""
    if (key := account.get("apiKeySource") or "none") != "none":
        return f"an API key ({key})"
    if (provider := account.get("apiProvider") or "firstParty") != "firstParty":
        return provider
    if (source := account.get("tokenSource") or "") in ("ANTHROPIC_AUTH_TOKEN", "apiKeyHelper"):
        return source
    return ""


def _error(kind: str, text: str, limit: RateLimitInfo | None) -> ClaudeUnavailable:
    text = " ".join(text.split())[:300].rstrip(". ")
    if kind == "authentication_failed":
        return ClaudeUnavailable("Claude Code is not logged in. Run 'claude' once and log in.")
    if kind == "billing_error":
        return LimitReached(f"Claude refused the call, because it needs paid usage: {text}.")
    if kind == "rate_limit" and limit and limit.resets_at:
        # A limit of one model leaves the other models usable, so only a plan limit gets a reset time.
        shared = limit.rate_limit_type in (None, "five_hour", "seven_day", "overage")
        return LimitReached(f"{text}.", limit.resets_at if shared else None)
    return ClaudeUnavailable(f"Claude could not answer: {text}.")


async def _with_images(prompt: str, images: Sequence[bytes]):
    sources = ({"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(i).decode()} for i in images)
    content = [*({"type": "image", "source": source} for source in sources), {"type": "text", "text": prompt}]
    yield {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}


def _clock(when: float) -> str:
    at = time.localtime(when)
    return time.strftime("%H:%M" if at[:3] == time.localtime()[:3] else "%d %B, %H:%M", at)
