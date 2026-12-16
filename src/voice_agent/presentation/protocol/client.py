"""A client of the Novex protocol for Novex's own adapters (the editor's ACP server first; the terminal next).

``connect(base_url, token)`` opens the service's /protocol WebSocket with the bearer token, sends
``initialize`` and returns a ``ProtocolClient``. ``request`` sends one JSON-RPC request and returns its result,
or raises ``RemoteError`` with the protocol error code (``CONFLICT`` for a changed revision, ``NOT_FOUND`` ...).
Notifications are delivered per thread: ``updates(thread_id)`` is an asyncio.Queue of (method, params) that
``thread/subscribe`` starts filling; ``None`` in the queue means the connection closed."""
import asyncio
import itertools
import json

from voice_agent.presentation.protocol.models import PROTOCOL_VERSION

CONFLICT, NOT_FOUND, INVALID_PARAMS, OVERLOADED = -32009, -32004, -32602, -32001


class RemoteError(RuntimeError):
    """An error response from the service."""

    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class ProtocolClient:
    """Matches responses to requests by id and routes notifications to per-thread queues."""

    def __init__(self, send, close=None):
        self._send, self._close = send, close
        self._ids = itertools.count(1)
        self._pending = {}
        self._queues = {}
        self.closed = False
        self.server = None

    async def request(self, method, params=None, timeout=120):
        if self.closed:
            raise ConnectionError("The Novex service connection is closed.")
        ident = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._pending[ident] = future
        try:
            await self._send(json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}}))
            return await asyncio.wait_for(future, timeout)
        finally:
            self._pending.pop(ident, None)

    def updates(self, thread_id):
        return self._queues.setdefault(thread_id, asyncio.Queue())

    def deliver(self, text):
        """Handle one message from the service."""
        try:
            message = json.loads(text)
        except ValueError:
            return
        if "id" in message and ("result" in message or "error" in message):
            future = self._pending.get(message["id"])
            if future and not future.done():
                if "error" in message:
                    error = message["error"] or {}
                    future.set_exception(RemoteError(error.get("code"), error.get("message", "Error"),
                                                     error.get("data")))
                else:
                    future.set_result(message["result"])
        elif isinstance(message.get("method"), str):
            params = message.get("params") or {}
            thread = params.get("threadId")
            if thread:
                self.updates(thread).put_nowait((message["method"], params))

    def closed_by_peer(self):
        self.closed = True
        for future in self._pending.values():
            if not future.done():
                future.set_exception(ConnectionError("The Novex service closed the connection."))
        for queue in self._queues.values():
            queue.put_nowait(None)

    async def initialize(self, name, version=""):
        self.server = await self.request("initialize", {"protocolVersion": PROTOCOL_VERSION,
                                                        "clientInfo": {"name": name, "version": version}})
        return self.server

    async def close(self):
        self.closed = True
        if self._close:
            await self._close()


def websocket_url(base):
    if base.startswith("https://"):
        return "wss://" + base[len("https://"):].rstrip("/") + "/protocol"
    if base.startswith("http://"):
        return "ws://" + base[len("http://"):].rstrip("/") + "/protocol"
    raise ValueError(f"Not an http(s) service address: {base}")


async def connect(base, token, name, version=""):
    """Open /protocol on the service at base, initialize, and keep reading in the background."""
    from websockets.asyncio.client import connect as open_socket
    socket = await open_socket(websocket_url(base), additional_headers={"Authorization": "Bearer " + token},
                               max_size=64 * 1024 * 1024, open_timeout=10, proxy=None)

    async def close():
        reader.cancel()
        await socket.close()

    client = ProtocolClient(socket.send, close)

    async def read():
        try:
            async for text in socket:
                client.deliver(text)
        except Exception:
            pass
        finally:
            client.closed_by_peer()

    reader = asyncio.create_task(read())
    await client.initialize(name, version)
    return client


def release():
    """This Novex release, for clientInfo."""
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("voice-agent")
    except PackageNotFoundError:
        return "dev"


class ThreadFeed:
    """Blocking access to one thread's notifications, for clients that run in threads (the terminal).

    The protocol connection lives on its own event loop in a background thread and opens on first use.
    ``wait(thread_id, timeout)`` subscribes to the thread (switching from the previous one), then returns the
    notifications that arrived within ``timeout`` ([] when none did), or None when the feed is unavailable, so
    the caller falls back to polling. After a failure, the connection is tried again every ``RETRY`` seconds."""

    RETRY = 5.0

    def __init__(self, connect):
        import threading
        self.connect = connect
        self.loop = asyncio.new_event_loop()
        self.runner = threading.Thread(target=self.loop.run_forever, name="novex-protocol", daemon=True)
        self.runner.start()
        self.client, self.watched, self.retry_at = None, None, 0.0
        self.closed = False

    def run(self, job, timeout):
        return asyncio.run_coroutine_threadsafe(job, self.loop).result(timeout)

    def drop(self):
        client, self.client, self.watched = self.client, None, None
        if client is not None:
            try:
                self.run(client.close(), 5)
            except Exception:  # noqa: BLE001 - already gone
                pass

    def watch(self, thread_id):
        """Subscribe to thread_id on a working connection; False when that is not possible now."""
        import time
        if self.closed:
            return False
        if self.client is not None and not self.client.closed and self.watched == thread_id:
            return True
        if time.monotonic() < self.retry_at:
            return False
        try:
            if self.client is None or self.client.closed:
                self.drop()
                self.client = self.run(self.connect(), 15)
            elif self.watched:
                self.run(self.client.request("thread/unsubscribe", {"threadId": self.watched}), 15)
            self.watched = None
            self.run(self.client.request("thread/subscribe", {"threadId": thread_id}), 15)
            self.watched = thread_id
            return True
        except Exception:  # noqa: BLE001 - an old service, a proxy or a closed socket: poll instead
            self.drop()
            self.retry_at = time.monotonic() + self.RETRY
            return False

    def wait(self, thread_id, timeout):
        if not self.watch(thread_id):
            return None
        queue = self.client.updates(thread_id)

        async def take():
            try:
                found = [await asyncio.wait_for(queue.get(), timeout)]
            except asyncio.TimeoutError:
                return []
            while not queue.empty():
                found.append(queue.get_nowait())
            return found

        try:
            found = self.run(take(), timeout + 5)
        except Exception:  # noqa: BLE001
            found = [None]
        if None in found:
            self.drop()
            return None
        return found

    def close(self):
        """Close the connection, which also ends a wait in progress at once."""
        self.closed = True
        self.drop()
        self.loop.call_soon_threadsafe(self.loop.stop)
