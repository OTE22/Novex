"""Transport-independent JSON-RPC handling of the Novex protocol for one authenticated connection.

The handler drives a *backend* with the harness's own entry points (``start``, ``submit``, ``decide``,
``manage``, ``get``, ``sessions``, ``events``): the in-process ``AgentHarness`` for the WebSocket endpoint, or
``HttpBackend`` (the service's HTTP API) for ``novex app-server`` on stdio. Either way a request enters the same
harness, with the same idempotency keys, ownership checks and revision-bound approvals as every other client.

Rules of the connection:
  * ``initialize`` must come first and name the same protocol MAJOR version, else -32002 / -32010.
  * At most ``MAX_IN_FLIGHT`` requests run at once; more are refused with -32001 "Server overloaded; retry
    later.", as Codex's app-server does, instead of queueing without bound.
  * A read-only connection (the viewer token) may only use the read methods.
  * Writes take an optional ``requestKey`` (with the ``revision`` they were based on); resending the same request
    with the same key after a dropped connection returns the first result instead of repeating it. Without one,
    the key is derived from this connection.
  * ``thread/subscribe`` streams notifications for a thread until ``thread/unsubscribe`` or disconnect."""
import asyncio
import json
import logging
from uuid import uuid4

from pydantic import ValidationError

from voice_agent.domain import Conflict, Missing
from voice_agent.presentation.protocol import models, projection

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL = -32700, -32600, -32601, -32602, -32603
OVERLOADED, NOT_INITIALIZED, FORBIDDEN, NOT_FOUND, CONFLICT, UNSUPPORTED = -32001, -32002, -32003, -32004, -32009, -32010
MAX_IN_FLIGHT = 16
MAX_SUBSCRIPTIONS = 32
MAX_MESSAGE = 1024 * 1024
POLL = 0.3
# With Redis, an idle subscription also reads the journal this often, in case a change notice was lost.
WAKE_TIMEOUT = 1.0
log = logging.getLogger(__name__)


class ProtocolError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def error_for(exc):
    """Map harness and transport failures onto protocol error codes without leaking internals."""
    if isinstance(exc, ProtocolError):
        return exc
    if isinstance(exc, ValidationError):
        return ProtocolError(INVALID_PARAMS, "Invalid params.", json.loads(exc.json(include_url=False)))
    if isinstance(exc, Conflict):
        return ProtocolError(CONFLICT, str(exc))
    if isinstance(exc, Missing):
        return ProtocolError(NOT_FOUND, str(exc))
    if isinstance(exc, PermissionError):
        return ProtocolError(FORBIDDEN, str(exc))
    if isinstance(exc, ValueError):
        return ProtocolError(INVALID_PARAMS, str(exc))
    text = str(exc)
    for status, code in (("HTTP 409", CONFLICT), ("HTTP 404", NOT_FOUND), ("HTTP 403", FORBIDDEN),
                         ("HTTP 400", INVALID_PARAMS), ("HTTP 422", INVALID_PARAMS), ("HTTP 429", OVERLOADED)):
        if text.startswith(status):
            return ProtocolError(code, text.partition(": ")[2] or text)
    log.warning("Protocol request failed (%s)", type(exc).__name__)
    return ProtocolError(INTERNAL, "Internal error.")


class ProtocolConnection:
    """One client connection: parses messages, runs methods on the backend and queues outgoing messages."""

    def __init__(self, backend, actor, *, readonly=False, remote=False, server_version="dev", queue_size=1000):
        self.backend, self.actor, self.readonly, self.remote = backend, actor, readonly, remote
        self.server_version = server_version
        self.outgoing = asyncio.Queue(maxsize=queue_size)
        self.initialized = False
        self.connection_id = uuid4().hex
        self.in_flight = 0
        self.subscriptions = {}
        self.closed = False

    async def call(self, name, *args, **kwargs):
        return await asyncio.to_thread(getattr(self.backend, name), *args, **kwargs)

    async def send(self, message):
        """Queue a message for the transport; a client that stops reading is disconnected, not buffered forever."""
        try:
            self.outgoing.put_nowait(message)
        except asyncio.QueueFull:
            self.close()

    async def notify(self, method, params):
        await self.send({"jsonrpc": "2.0", "method": method, "params": params.model_dump(mode="json")})

    def close(self):
        self.closed = True
        for task in self.subscriptions.values():
            task.cancel()
        self.subscriptions.clear()
        try:
            self.outgoing.put_nowait(None)
        except asyncio.QueueFull:
            pass

    async def receive(self, raw):
        """Handle one incoming text frame or line; responses and notifications go to ``outgoing``."""
        if len(raw) > MAX_MESSAGE:
            return await self.reply(None, error=ProtocolError(INVALID_REQUEST, "Message too large."))
        try:
            message = json.loads(raw)
        except ValueError:
            return await self.reply(None, error=ProtocolError(PARSE_ERROR, "Parse error."))
        if isinstance(message, list):
            return await self.reply(None, error=ProtocolError(INVALID_REQUEST, "Batches are not supported."))
        if (not isinstance(message, dict) or not isinstance(message.get("method"), str)
                or message.get("jsonrpc", "2.0") != "2.0"):
            return await self.reply(message.get("id") if isinstance(message, dict) else None,
                                    error=ProtocolError(INVALID_REQUEST, "Invalid request."))
        ident = message.get("id")
        if "id" not in message:
            return None  # Client notifications are accepted and ignored in this version.
        if not isinstance(ident, (str, int)) or isinstance(ident, bool):
            return await self.reply(None, error=ProtocolError(INVALID_REQUEST, "The id must be a string or number."))
        if self.in_flight >= MAX_IN_FLIGHT:
            return await self.reply(ident, error=ProtocolError(OVERLOADED, "Server overloaded; retry later."))
        self.in_flight += 1
        try:
            result = await self.dispatch(message["method"], message.get("params") or {}, ident)
        except Exception as exc:
            return await self.reply(ident, error=error_for(exc))
        finally:
            self.in_flight -= 1
        return await self.reply(ident, result=result)

    async def reply(self, ident, *, result=None, error=None):
        if error is not None:
            body = {"code": error.code, "message": error.message}
            if error.data is not None:
                body["data"] = error.data
            await self.send({"jsonrpc": "2.0", "id": ident, "error": body})
        else:
            await self.send({"jsonrpc": "2.0", "id": ident, "result": result})

    def key(self, params, ident):
        return params.requestKey or f"protocol:{self.connection_id}:{ident}"

    async def dispatch(self, method, raw, ident):
        if method not in models.METHODS:
            raise ProtocolError(METHOD_NOT_FOUND, f"Method not found: {method}.")
        if not isinstance(raw, dict):
            raise ProtocolError(INVALID_PARAMS, "Params must be an object.")
        params = models.METHODS[method][0].model_validate(raw)
        if method == "initialize":
            return self.initialize(params)
        if not self.initialized:
            raise ProtocolError(NOT_INITIALIZED, "Send initialize first.")
        if self.readonly and method not in models.READ_METHODS:
            raise ProtocolError(FORBIDDEN, "Read-only access.")
        owner = self.actor
        if method == "thread/list":
            rows = await self.call("sessions", owner, params.archived)
            return [models.ThreadSummary(id=s["id"], title=s.get("name"), status=s["status"],
                                         revision=s["revision"]).model_dump(mode="json") for s in rows]
        if method == "thread/start":
            state = await self.call("start", owner, params.timezone, self.key(params, ident), remote=self.remote)
            return self.thread(state)
        if method == "thread/read":
            return self.thread(await self.call("get", owner, params.threadId))
        if method == "thread/subscribe":
            return await self.subscribe(params)
        if method == "thread/unsubscribe":
            task = self.subscriptions.pop(params.threadId, None)
            if task:
                task.cancel()
            return {}
        revision = params.revision
        if revision is None and params.requestKey:
            # A retry must repeat the original request exactly, including the revision it was based on.
            raise ProtocolError(INVALID_PARAMS, "Send the revision together with requestKey, so a retry is identical.")
        if revision is None:
            revision = (await self.call("get", owner, params.threadId))["revision"]
        key = self.key(params, ident)
        if method == "turn/start":
            share = getattr(self.backend, "share_request", None)
            if owner != "local" and share and share(params.text) is not None:
                raise ProtocolError(FORBIDDEN, "Only the local operator may share service files.")
            images = [{"media_type": i.mediaType, "data": i.data} for i in params.images] if params.images else None
            state = await self.call("submit", owner, params.threadId, params.text, revision, key, remote=self.remote,
                                    images=images)
        elif method == "turn/interrupt":
            state = await self.call("decide", owner, params.threadId, "cancel", revision, key)
        elif method == "approval/respond":
            state = await self.call("decide", owner, params.threadId, params.decision, revision, key)
        elif method == "mode/set":
            state = await self.call("manage", owner, params.threadId, "mode", params.mode, revision, key)
        return self.thread(state if isinstance(state, dict) and "history" in state
                           else await self.call("get", owner, params.threadId))

    def initialize(self, params):
        major = int(params.protocolVersion.split(".")[0])
        if major != models.SUPPORTED_MAJOR:
            raise ProtocolError(UNSUPPORTED, f"Unsupported protocol version {params.protocolVersion}.",
                                {"supported": [models.PROTOCOL_VERSION]})
        self.initialized = True
        return models.InitializeResult(
            protocolVersion=models.PROTOCOL_VERSION,
            serverInfo=models.ClientInfo(name="novex", version=self.server_version),
            capabilities={"methods": sorted(models.METHODS), "notifications": sorted(models.NOTIFICATIONS),
                          "readOnly": self.readonly, "maxInFlight": MAX_IN_FLIGHT}).model_dump(mode="json")

    @staticmethod
    def thread(state):
        return projection.thread(state).model_dump(mode="json")

    async def subscribe(self, params):
        state = await self.call("get", self.actor, params.threadId)
        if params.threadId not in self.subscriptions and len(self.subscriptions) >= MAX_SUBSCRIPTIONS:
            raise ProtocolError(OVERLOADED, "Too many subscriptions on this connection.")
        old = self.subscriptions.pop(params.threadId, None)
        if old:
            old.cancel()
        # From a known sequence, replay what happened after it; otherwise start from the state just returned.
        start, previous = (params.after, None) if params.after else (state["sequence"], state)
        self.subscriptions[params.threadId] = asyncio.create_task(self.follow(params.threadId, start, previous))
        return self.thread(state)

    async def follow(self, sid, cursor, previous):
        """Turn the thread's journal into notifications until cancelled or the thread disappears. While a model
        call streams, its new answer and thinking text go out as item/delta notifications."""
        sent, shown = {}, None
        opener = getattr(self.backend, "changes", None)
        wakeups = await opener(sid) if opener else None
        try:
            while not self.closed:
                try:
                    rows = await self.call("events", self.actor, sid, cursor)
                except Missing:
                    return
                except Exception as exc:
                    log.warning("Protocol subscription stopped (%s)", type(exc).__name__)
                    return
                for row in rows:
                    cursor = row["sequence"]
                    state = row["state"]
                    for method, params in projection.changes(previous, state):
                        await self.notify(method, params)
                    previous = state
                if not rows:
                    shown = await self.deltas(sid, sent, shown)
                    if shown is not None:
                        await asyncio.sleep(POLL / 2)  # a model call is streaming
                    elif wakeups is not None:
                        wakeups = await wakeups.wait(WAKE_TIMEOUT)
                    else:
                        await asyncio.sleep(POLL)
        except asyncio.CancelledError:
            pass
        finally:
            if wakeups is not None:
                await wakeups.close()


    async def deltas(self, sid, sent, shown):
        """Send the new text of the model call in flight; returns the progress version shown (None when idle)."""
        if not hasattr(self.backend, "progress"):
            return None
        try:
            live = await self.call("progress", self.actor, sid, not self.readonly)
        except Exception:
            return None
        if not live.get("active") or live.get("version") == shown:
            return live.get("version") if live.get("active") else None
        item = f"live-{live.get('started_at')}-{live.get('step')}"
        for key, kind in (("output", "text"), ("thinking", "reasoning")):
            total, tail = live.get(key + "_chars", 0) or 0, live.get(key) or ""
            new = total - sent.get((item, key), 0)
            if new <= 0 or not tail:
                continue
            sent[(item, key)] = total
            await self.notify("item/delta", models.ItemDelta(threadId=sid, itemId=item, kind=kind,
                                                             delta=tail[-new:] if new <= len(tail) else tail))
        return live.get("version")


class Wakeups:
    """A Redis subscription to one session's change channel: wakes a subscription as soon as a worker commits
    a change, instead of after the polling interval. Any Redis failure falls back to polling."""

    def __init__(self, subscription):
        self.subscription = subscription

    async def wait(self, timeout):
        """Wait for a change notice or the timeout; returns self, or None once Redis failed (then poll)."""
        try:
            await self.subscription.get_message(ignore_subscribe_messages=True, timeout=timeout)
            return self
        except Exception:
            await self.close()
            return None

    async def close(self):
        try:
            await self.subscription.aclose()
        except Exception:
            pass


class LocalBackend:
    """The harness entry points in this process, for the /protocol WebSocket of the service."""

    def __init__(self, harness):
        self.harness = harness
        for name in ("start", "sessions", "get", "events", "submit", "decide", "manage", "share_request"):
            setattr(self, name, getattr(harness, name))

    def progress(self, owner, sid, include_thinking=True):
        self.harness.get(owner, sid)  # ownership check
        return self.harness.live.get(owner, sid, include_thinking=include_thinking)

    async def changes(self, sid):
        """Wakeups for sid when the service uses Redis, else None. Ownership was checked by thread/subscribe."""
        broker = getattr(self.harness, "redis", None)
        if not broker:
            return None
        from voice_agent.application.ports.event_bus import session_channel
        subscription = None
        try:
            subscription = broker.pubsub()
            await subscription.subscribe(session_channel(sid))
            return Wakeups(subscription)
        except Exception:
            if subscription is not None:
                await Wakeups(subscription).close()
            return None


class HttpBackend:
    """The harness entry points over the service's HTTP API, for ``novex app-server`` on stdio."""

    def __init__(self, request):
        self.request = request

    @staticmethod
    def path(sid):
        from urllib.parse import quote
        return "/sessions/" + quote(sid, safe="")

    def start(self, owner, timezone, key, remote=False):
        return self.request("/sessions", {"timezone": timezone, "command_id": key})

    def sessions(self, owner, archived=False):
        return self.request("/sessions" + ("?archived=true" if archived else ""))

    def get(self, owner, sid):
        return self.request(self.path(sid))

    def events(self, owner, sid, after):
        return self.request(f"{self.path(sid)}/events?after={int(after)}")

    def submit(self, owner, sid, text, revision, key, remote=False, images=None):
        body = {"text": text, "revision": revision, "command_id": key}
        if images:
            body["images"] = images
        return self.request(self.path(sid) + "/turns", body)

    def progress(self, owner, sid, include_thinking=True):
        return self.request(self.path(sid) + "/progress")

    def decide(self, owner, sid, action, revision, key):
        return self.request(self.path(sid) + "/decisions", {"action": action, "revision": revision, "command_id": key})

    def manage(self, owner, sid, action, value, revision, key):
        return self.request(self.path(sid) + "/manage", {"action": action, "value": value, "revision": revision,
                                                         "command_id": key})


async def serve_stdio(connection, reader, writer):
    """Newline-delimited JSON on a pair of async stream adapters (used by `novex app-server`)."""
    async def pump():
        while True:
            message = await connection.outgoing.get()
            if message is None:
                return
            await writer(json.dumps(message, ensure_ascii=False) + "\n")

    sender = asyncio.create_task(pump())
    tasks = set()
    try:
        while not connection.closed:
            line = await reader()
            if not line:
                break
            if line.strip():
                task = asyncio.create_task(connection.receive(line))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        connection.close()
        await sender
