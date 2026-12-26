"""A local stand-in for the Anthropic Messages API, so that tests can run the real CLI without a login.

It listens on 127.0.0.1 only and answers from a script. It never stores the credential it receives,
only whether that was the dummy one.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "test-token"


@dataclass
class Answer:
    text: str = ""
    status: int = 200
    error: str = ""  # Anthropic error type, for a status other than 200
    headers: dict[str, str] = field(default_factory=dict)
    delay: float = 0.0  # seconds before the text


class StubApi:
    """`script` holds Answer or plain text. When it is empty, the reply is "done ok"."""

    def __init__(self, *script: Answer | str):
        self.script = deque(script)
        self.requests: list[dict] = []  # bodies of /v1/messages, in order
        self.arrived: list[float] = []  # time.perf_counter() of each request
        self.answered: list[float] = []
        self.model_checks: list[dict] = []  # the CLI's own tiny requests that check a model name
        self.other_paths: list[str] = []
        self.dummy_credential_only = True
        self.closing = threading.Event()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"

    def __enter__(self) -> StubApi:
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self.closing.set()
        self._server.shutdown()
        self._server.server_close()

    def _handler(stub):
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True

            def log_message(self, *args) -> None: ...

            def _json(self, status: int, body: dict, headers: dict[str, str] | None = None) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                for name, value in {**(headers or {}), "content-type": "application/json"}.items():
                    self.send_header(name, value)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                stub.other_paths.append(self.path)
                self._json(404, {})

            do_HEAD = do_GET

            def do_POST(self) -> None:
                now = time.perf_counter()
                body = json.loads(self.rfile.read(int(self.headers["content-length"])) or "{}")
                if self.headers.get("authorization") != f"Bearer {TOKEN}" or self.headers.get("x-api-key"):
                    stub.dummy_credential_only = False
                if self.path.split("?")[0] != "/v1/messages":
                    stub.other_paths.append(self.path)
                    return self._json(404, {})
                if not body.get("stream"):
                    stub.model_checks.append(body)
                    return self._whole(body)
                stub.arrived.append(now)
                stub.requests.append(body)
                answer = stub.script.popleft() if stub.script else "done ok"
                if isinstance(answer, str):
                    answer = Answer(answer)
                if answer.status != 200:
                    error = {"type": answer.error, "message": answer.text}
                    return self._json(answer.status, {"type": "error", "error": error}, answer.headers)
                self._stream(answer, body)

            def _whole(self, body: dict) -> None:
                content = [{"type": "text", "text": "ok"}]
                usage = {"input_tokens": 1, "output_tokens": 1}
                message = {"id": "msg_check", "type": "message", "role": "assistant", "content": content}
                message |= {"model": body["model"], "stop_reason": "max_tokens", "stop_sequence": None, "usage": usage}
                self._json(200, message)

            def _stream(self, answer: Answer, body: dict) -> None:
                self.send_response(200)
                for name, value in {**answer.headers, "content-type": "text/event-stream"}.items():
                    self.send_header(name, value)
                self.send_header("connection", "close")
                self.end_headers()
                usage = {"input_tokens": 10, "output_tokens": 1}
                message = {"id": f"msg_{len(stub.requests)}", "type": "message", "role": "assistant", "content": []}
                message |= {"model": body["model"], "stop_reason": None, "stop_sequence": None, "usage": usage}
                self._event("message_start", message=message)
                if stub.closing.wait(answer.delay):
                    return
                self._event("content_block_start", index=0, content_block={"type": "text", "text": ""})
                self._event("content_block_delta", index=0, delta={"type": "text_delta", "text": answer.text})
                self._event("content_block_stop", index=0)
                self._event("message_delta", delta={"stop_reason": "end_turn", "stop_sequence": None}, usage=usage)
                self._event("message_stop")
                stub.answered.append(time.perf_counter())

            def _event(self, kind: str, **data) -> None:
                try:
                    self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())
                    self.wfile.flush()
                except OSError:
                    pass  # the CLI hung up, as it does after an interrupt

        return Handler


def clean_env(url: str, home: str) -> dict[str, str]:
    """The whole environment of the CLI under test: nothing is inherited, and no request can leave the machine."""
    dead_proxy = "http://127.0.0.1:9"
    return {
        "HOME": home,
        "USERPROFILE": home,
        "CLAUDE_CONFIG_DIR": home,
        "ANTHROPIC_BASE_URL": url,
        # The variable wins over a stored login, so a real login on this machine is never picked up.
        # The CLI treats it as a subscription, which makes it report the plan limits.
        "CLAUDE_CODE_OAUTH_TOKEN": TOKEN,
        "HTTPS_PROXY": dead_proxy,
        "HTTP_PROXY": dead_proxy,
        "NO_PROXY": "127.0.0.1",
    }
