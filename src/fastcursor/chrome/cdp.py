"""One WebSocket to Chrome: calls, answers and events."""

from __future__ import annotations

import itertools
import json
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from ..errors import ActionFailed, Stopped

CALL_LIMIT_S = 5.0
IDLE_S = 60.0
# Most events of a page that loads. Nobody needs them, and to parse them would delay the others.
_NOISE = tuple(
    f'{{"method":"Network.{name}'
    for name in ("dataReceived", "responseReceived", "resourceChangedPriority", "requestWillBeSentExtraInfo", "policy")
)


class ProtocolError(ActionFailed):
    """Chrome answered a call with an error."""


class ConnectionLost(ActionFailed):
    """The WebSocket is closed: Chrome ended, or something cut the connection."""


class Connection:
    """`on_event` runs in the reader thread and must not wait for answers. `changed` guards the state that it sets."""

    def __init__(self, port: int, path: str, on_event: Callable[[str, str, dict], None], on_idle: Callable[[], None]):
        # Windows retries a refused connection for two seconds, so a stale port needs its own short limit.
        sock = socket.create_connection(("127.0.0.1", port), timeout=0.25)
        sock.settimeout(None)
        self._ws = connect(
            f"ws://127.0.0.1:{port}{path}",
            sock=sock,
            proxy=None,
            compression=None,
            max_size=None,
            max_queue=None,  # a limit makes the two reading threads wait for each other when many events come
            ping_interval=None,
            open_timeout=CALL_LIMIT_S,
        ).__enter__()  # without it, websockets 17 warns; the reader thread ends the connection
        self.alive = True
        self.changed = threading.Condition()
        self._on_event, self._on_idle = on_event, on_idle
        self._used = time.monotonic()  # time of the last call
        self._ids = itertools.count(1)
        self._pending: dict[int, Future] = {}
        threading.Thread(target=self._read, name="chrome-reader", daemon=True).start()

    def send(self, method: str, params: dict[str, Any] | None = None, session: str = "") -> Future:
        """Send now, wait later or never. Chrome keeps the order of the calls of one session."""
        self._used = time.monotonic()
        number, future = next(self._ids), Future()
        message = {"id": number, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        self._pending[number] = future
        try:
            self._ws.send(json.dumps(message))
        except ConnectionClosed:
            if self._pending.pop(number, None):  # else the reader thread was faster
                future.set_exception(ConnectionLost("The connection to Chrome was lost."))
        return future

    def call(self, method: str, params: dict[str, Any] | None = None, session: str = "") -> dict:
        future = self.send(method, params, session)
        if not self.wait(future.done, CALL_LIMIT_S):
            raise ActionFailed(f"Chrome did not answer {method} in time.")
        return future.result()

    def wait(self, done: Callable[[], Any], limit: float, stop: Callable[[], bool] | None = None) -> bool:
        """Wait until done() is true. Looks after each message from Chrome, and every 50 ms. Raises Stopped."""
        end = time.monotonic() + limit
        with self.changed:
            while not done():
                left = end - time.monotonic()
                if left <= 0:
                    return False
                if stop and stop():
                    raise Stopped("Stopped.")
                self.changed.wait(min(left, 0.05))
        return True

    def close(self) -> None:
        self._ws.close()
        self.wait(lambda: not self.alive, CALL_LIMIT_S)

    def _read(self) -> None:
        try:
            while True:
                if time.monotonic() - self._used > IDLE_S:
                    self._on_idle()
                try:
                    text = self._ws.recv(IDLE_S)
                except TimeoutError:
                    continue
                if text.startswith(_NOISE):
                    continue
                message = json.loads(text)
                with self.changed:
                    if "method" in message:
                        self._on_event(message.get("sessionId", ""), message["method"], message["params"])
                    elif future := self._pending.pop(message["id"], None):
                        if "error" in message:
                            future.set_exception(ProtocolError(message["error"]["message"]))
                        else:
                            future.set_result(message["result"])
                    self.changed.notify_all()
        except ConnectionClosed:
            pass
        finally:
            with self.changed:
                self.alive = False
                while self._pending:
                    self._pending.popitem()[1].set_exception(ConnectionLost("The connection to Chrome was lost."))
                self.changed.notify_all()
