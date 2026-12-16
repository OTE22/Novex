"""Run Novex as an Agent Client Protocol agent over stdio, as one more client of the shared service.

The agent speaks the Novex protocol (JSON-RPC over the service's /protocol WebSocket): turns, approvals and mode
changes carry the revision the editor was shown, progress arrives as thread notifications instead of polling,
and the session stays visible in the terminal and web workspace. The connection opens on the first session
request, so ``initialize`` answers the editor without contacting the service."""
import asyncio
import json
import os
import sys
from urllib.parse import quote
from uuid import uuid4

from acp import PROTOCOL_VERSION, Agent, RequestError, run_agent
from acp.schema import (AgentCapabilities, AgentMessageChunk, AgentThoughtChunk, AvailableCommandsUpdate,
                        CurrentModeUpdate, Implementation, InitializeResponse, LoadSessionResponse,
                        NewSessionResponse, PromptCapabilities, PromptResponse, SetSessionModeResponse,
                        TextContentBlock, ToolCallProgress)

from voice_agent.domain.entities.conversation_turn import MAX_TURN_CHARACTERS
from voice_agent.presentation.protocol.client import CONFLICT, INVALID_PARAMS, RemoteError, release

from . import mapping

POLL = 0.25
# Without any notification for this long, the thread is read again in case one was missed.
RESYNC = 5.0
TEXT_LIMIT = MAX_TURN_CHARACTERS
# The service refuses WebSocket messages over 64 KiB (it protects sockets that accept before signing in), so a
# turn bigger than this, with pictures or long linked files, is sent through the HTTP turns endpoint instead.
FRAME_BUDGET = 48 * 1024
# Linked files read from the editor are inlined only while they fit comfortably inside one message.
BUFFER_FILES, BUFFER_CHARACTERS = 5, 20000


def conflict(exc):
    return isinstance(exc, RemoteError) and exc.code == CONFLICT


def same_folder(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


class Turn:
    """What has already been shown to the editor for one prompt, so nothing is sent twice, and the thread as the
    notifications have brought it up to date (``view`` without items, ``items`` by id)."""

    def __init__(self, thread):
        self.cursor = thread["sequence"]
        self.view, self.items = {}, {}
        self.announced, self.running, self.finished, self.asked = set(), set(), set(), None
        self.plan = None
        self.messages = {}
        self.cancelled = False
        self.load(thread)
        # Tool calls of earlier prompts are not shown again.
        self.before = set(self.items)

    def load(self, thread):
        """Take a whole thread (a method result) as the current view."""
        self.view = {key: value for key, value in thread.items() if key != "items"}
        self.items = {item["id"]: item for item in thread.get("items") or []}

    def status(self, params):
        """Apply a thread/status notification unless it is older than what is already known."""
        if params.get("sequence", 0) < self.view.get("sequence", 0):
            return False
        self.view.update({key: value for key, value in params.items() if key != "threadId"})
        return True

    def thread(self):
        return {**self.view, "items": list(self.items.values())}


class NovexAgent(Agent):
    """Answers ACP requests from an editor by driving Novex threads through the Novex protocol.

    ``connect()`` is an async factory returning an initialized ``ProtocolClient``; it is called on the first
    request that needs the service. ``upload(path, body)`` is the service's synchronous HTTP JSON client, used
    only for turns too large for one WebSocket message. ``local`` says whether the service runs on this computer, which allows
    sharing the editor's folder and reading files for diffs."""

    def __init__(self, connect, *, local=True, timezone="UTC", upload=None):
        self.connect, self.local, self.timezone, self.upload = connect, local, timezone, upload
        self.client = None
        self.opening = asyncio.Lock()
        self.conn = None
        self.roots, self.turns, self.mcp_notice = {}, {}, set()
        self.reads_files = False
        self.shown = {}

    def on_connect(self, conn):
        self.conn = conn

    async def rpc(self, method, params=None):
        """One protocol request, opening the connection first if needed."""
        async with self.opening:
            if self.client is None or self.client.closed:
                try:
                    self.client = await self.connect()
                except (OSError, RemoteError) as exc:
                    raise RuntimeError(f"Cannot reach the Novex service: {exc}") from None
        return await self.client.request(method, params or {})

    async def send(self, sid, update):
        await self.conn.session_update(session_id=sid, update=update)

    async def say(self, sid, text, message_id=None):
        await self.send(sid, AgentMessageChunk(session_update="agent_message_chunk", message_id=message_id,
                                               content=TextContentBlock(type="text", text=text)))

    async def initialize(self, protocol_version, client_capabilities=None, client_info=None, **kwargs):
        files = getattr(client_capabilities, "fs", None)
        # The editor can give us its copy of a file, with changes not yet saved to disk.
        self.reads_files = bool(self.local and files and getattr(files, "read_text_file", False))
        return InitializeResponse(
            protocol_version=min(protocol_version, PROTOCOL_VERSION),
            agent_capabilities=AgentCapabilities(load_session=True, prompt_capabilities=PromptCapabilities(
                image=True, audio=False, embedded_context=True)),
            agent_info=Implementation(name="novex", title="Novex", version=release()), auth_methods=[])

    async def new_session(self, cwd, additional_directories=None, mcp_servers=None, **kwargs):
        thread = await self.rpc("thread/start", {"timezone": self.timezone})
        sid = thread["id"]
        current = (thread.get("folder") or {}).get("path")
        if self.local and cwd and not (current and same_folder(current, cwd)):
            # Like the terminal, a new session starts with the editor's folder shared through /repo.
            try:
                thread = await self.rpc("turn/start", {"threadId": sid, "text": f'/repo "{cwd}"',
                                                       "revision": thread["revision"]})
            except (RemoteError, ConnectionError) as exc:
                print(f"Editor folder not shared ({exc}). Use /repo PATH to share one.", file=sys.stderr)
        self.remember(thread)
        if mcp_servers:
            self.mcp_notice.add(sid)
        # The command menu follows the session/new response, so the editor already knows the session.
        self.background(self.advertise(sid, delay=0.1))
        return NewSessionResponse(session_id=sid, modes=mapping.modes(thread))

    async def load_session(self, cwd, session_id, mcp_servers=None, **kwargs):
        try:
            thread = await self.rpc("thread/read", {"threadId": session_id})
        except RemoteError as exc:
            raise RequestError.invalid_params({"sessionId": exc.message}) from None
        self.remember(thread)
        for update in mapping.replay(thread.get("items") or [], self.roots.get(session_id)):
            await self.send(session_id, update)
        await self.advertise(session_id)
        return LoadSessionResponse(modes=mapping.modes(thread))

    def remember(self, thread):
        folder = thread.get("folder") or {}
        self.roots[thread["id"]] = folder.get("path") if self.local and folder.get("kind") == "folder" else None

    def background(self, job):
        task = asyncio.ensure_future(job)
        self.tasks = getattr(self, "tasks", set()) | {task}
        task.add_done_callback(self.tasks.discard)

    async def advertise(self, sid, delay=0):
        await asyncio.sleep(delay)
        await self.send(sid, AvailableCommandsUpdate(session_update="available_commands_update",
                                                     available_commands=mapping.commands()))

    async def set_session_mode(self, session_id, mode_id, **kwargs):
        if mode_id not in {mode for mode, _, _ in mapping.MODES}:
            raise RequestError.invalid_params({"modeId": "Choose manual, accept-edits, plan or auto."})
        await self.change_mode(session_id, mode_id)
        return SetSessionModeResponse()

    async def change_mode(self, sid, mode, revision=None):
        """Switch the permission mode at the latest revision; a running tool finishes first. Returns the thread."""
        for _ in range(240):
            thread = await self.rpc("thread/read", {"threadId": sid})
            if thread["status"] == "executing":
                await asyncio.sleep(POLL)
                continue
            try:
                return await self.rpc("mode/set", {"threadId": sid, "mode": mode,
                                                   "revision": thread["revision"] if revision is None else revision})
            except RemoteError as exc:
                if not conflict(exc) or revision is not None:
                    raise RuntimeError(exc.message) from None
        raise RuntimeError("The session stayed busy; the mode was not changed.")

    async def cancel(self, session_id, **kwargs):
        turn = self.turns.get(session_id)
        if turn:
            turn.cancelled = True

    async def editor_buffers(self, sid, prompt):
        """Linked files inside the shared folder as the editor holds them, including unsaved changes."""
        if not self.reads_files:
            return {}
        buffers, budget = {}, BUFFER_CHARACTERS
        for path in mapping.linked_files(prompt, self.roots.get(sid))[:BUFFER_FILES]:
            try:
                response = await self.conn.read_text_file(session_id=sid, path=path)
            except Exception:  # noqa: BLE001 - an unreadable buffer falls back to the file on disk
                continue
            text = getattr(response, "content", None)
            if isinstance(text, str) and len(text) <= budget:
                buffers[path] = text
                budget -= len(text)
        return buffers

    async def extras(self, sid, turn):
        """Keep the editor's plan (helpers), context meter and chat title in step with the thread."""
        shown, view = self.shown.setdefault(sid, {}), turn.view
        helpers = mapping.plan(view)
        if helpers is not None:
            entries = [(entry.content, entry.status) for entry in helpers.entries]
            if entries != turn.plan:
                turn.plan = entries
                await self.send(sid, helpers)
        for key, update in (("usage", mapping.usage(view)), ("title", mapping.session_title(view))):
            if update is not None:
                value = update.model_dump(exclude={"field_meta"})
                if shown.get(key) != value:
                    shown[key] = value
                    await self.send(sid, update)

    async def prompt(self, session_id, prompt, **kwargs):
        buffers = await self.editor_buffers(session_id, prompt)
        text, images = mapping.prompt_text(prompt, buffers), mapping.prompt_images(prompt)
        if images and not text:
            text = "Look at the attached image." if len(images) == 1 else "Look at the attached images."
        if not text:
            raise RequestError.invalid_params({"prompt": "Type a message."})
        if len(text) > TEXT_LIMIT:
            raise RequestError.invalid_params({"prompt": f"Keep a message under {TEXT_LIMIT} characters; "
                                                         "refer to large files with @path instead."})
        if session_id in self.mcp_notice:
            self.mcp_notice.discard(session_id)
            await self.say(session_id, "Note: Novex does not use MCP servers configured in the editor. Connect them "
                                       "with `novex mcp add NAME URL`.\n\n", "notice")
        # Subscribe before starting the turn, so no notification of it is missed.
        before = await self.rpc("thread/subscribe", {"threadId": session_id})
        updates = self.client.updates(session_id)
        while not updates.empty():
            updates.get_nowait()  # left over from an earlier prompt
        turn = self.turns[session_id] = Turn(before)
        try:
            params = {"threadId": session_id, "text": text,
                      **({"images": [{"mediaType": i["media_type"], "data": i["data"]} for i in images]}
                         if images else {})}
            for attempt in range(2):
                try:
                    thread = await self.start_turn(params)
                    break
                except RemoteError as exc:
                    # A worker can move the revision between reading and sending; the text is bound again.
                    if conflict(exc) and attempt == 0:
                        continue
                    if exc.code == INVALID_PARAMS:
                        raise RequestError.invalid_params({"prompt": exc.message}) from None
                    raise RuntimeError(exc.message) from None
            turn.load(thread)
            return await self.follow(session_id, turn, updates)
        finally:
            self.turns.pop(session_id, None)
            try:
                await self.rpc("thread/unsubscribe", {"threadId": session_id})
            except Exception:  # noqa: BLE001 - the connection may already be gone
                pass

    async def start_turn(self, params):
        """turn/start, or for a message too large for the socket the same submission over HTTP: the same
        harness entry point, bound to the same revision, with its own command ID."""
        if self.upload is None or len(json.dumps(params)) <= FRAME_BUDGET:
            return await self.rpc("turn/start", params)
        sid = params["threadId"]
        revision = params.get("revision")
        if revision is None:
            revision = (await self.rpc("thread/read", {"threadId": sid}))["revision"]
        body = {"text": params["text"], "revision": revision, "command_id": uuid4().hex}
        if params.get("images"):
            body["images"] = [{"media_type": i["mediaType"], "data": i["data"]} for i in params["images"]]
        try:
            await asyncio.to_thread(self.upload, "/sessions/" + quote(sid, safe="") + "/turns", body)
        except (RuntimeError, ValueError) as exc:
            text = str(exc)
            code = CONFLICT if text.startswith("HTTP 409") else INVALID_PARAMS if text.startswith(
                ("HTTP 400", "HTTP 413", "HTTP 422")) else None
            if code is None:
                raise RuntimeError(text) from None
            raise RemoteError(code, text.partition(": ")[2] or text) from None
        return await self.rpc("thread/read", {"threadId": sid})

    async def follow(self, sid, turn, updates):
        """Show the turn's notifications (tool calls, streamed text, approvals) until it finishes."""
        mode, quiet = mapping.mode_of(turn.view), 0.0
        await self.show_tools(sid, turn)
        while True:
            if turn.cancelled:
                return await self.stop(sid, turn)
            if mapping.mode_of(turn.view) != mode:
                mode = mapping.mode_of(turn.view)
                await self.send(sid, CurrentModeUpdate(session_update="current_mode_update", current_mode_id=mode))
            status = turn.view["status"]
            if status == "awaiting_approval":
                if await self.ask(sid, turn):
                    await self.show_tools(sid, turn)
                    await self.extras(sid, turn)
                    continue
            elif status in mapping.FINISHED and not mapping.waiting(turn.thread()):
                await self.answer(sid, turn)
                return PromptResponse(stop_reason=mapping.stop_reason(turn.view))
            try:
                message = await asyncio.wait_for(updates.get(), POLL)
            except asyncio.TimeoutError:
                quiet += POLL
                if quiet >= RESYNC:
                    quiet = 0.0
                    turn.load(await self.rpc("thread/read", {"threadId": sid}))
                    await self.show_tools(sid, turn)
                    await self.extras(sid, turn)
                continue
            quiet = 0.0
            if message is None:
                raise RuntimeError("The Novex service closed the connection.")
            await self.handle(sid, turn, *message)

    async def handle(self, sid, turn, method, params):
        if method == "thread/status":
            if turn.status(params):
                await self.extras(sid, turn)
        elif method in {"item/started", "item/completed"}:
            item = params.get("item") or {}
            if item.get("id"):
                turn.items[item["id"]] = item
                await self.show_tools(sid, turn)
        elif method == "item/delta":
            await self.stream(sid, turn, params)

    async def show_tools(self, sid, turn):
        """Announce each tool call once, mark it running, and send its result when it has one."""
        root = self.roots.get(sid)
        for item in turn.items.values():
            if item.get("type") != "toolCall" or item["id"] in turn.before:
                continue
            call_id, status = item["id"], item.get("status")
            if call_id not in turn.announced:
                turn.announced.add(call_id)
                await self.send(sid, mapping.start(root, item))
            if status == "running" and call_id not in turn.running:
                turn.running.add(call_id)
                await self.send(sid, ToolCallProgress(session_update="tool_call_update", tool_call_id=call_id,
                                                      status="in_progress"))
            if status in mapping.FINAL_ITEMS and item.get("result") is not None and call_id not in turn.finished:
                turn.finished.add(call_id)
                await self.send(sid, mapping.finish(call_id, item["result"]))

    async def stream(self, sid, turn, params):
        """Send a piece of the answer or thinking text of the model call in flight."""
        piece, item = params.get("delta") or "", params.get("itemId") or "live"
        if not piece:
            return
        if params.get("kind") == "reasoning":
            await self.send(sid, AgentThoughtChunk(session_update="agent_thought_chunk", message_id=item,
                                                   content=TextContentBlock(type="text", text=piece)))
            return
        turn.messages[item] = turn.messages.get(item, "") + piece
        await self.say(sid, piece, item)

    async def ask(self, sid, turn):
        """Ask the editor about the waiting tool call once per revision and send the decision bound to it.
        Returns True when the thread changed (so the caller looks again) and False to wait for notifications."""
        pending = mapping.waiting(turn.thread())
        if pending is None or turn.asked == (pending["id"], turn.view["revision"]):
            if pending is None:
                turn.load(await self.rpc("thread/read", {"threadId": sid}))
                return mapping.waiting(turn.thread()) is not None or turn.view["status"] != "awaiting_approval"
            return False
        revision = turn.view["revision"]
        turn.asked = (pending["id"], revision)
        await self.show_tools(sid, turn)
        options = mapping.permission_options(pending)
        call = mapping.start(self.roots.get(sid), pending)
        from acp.schema import ToolCallUpdate
        response = await self.conn.request_permission(
            session_id=sid, options=options, tool_call=ToolCallUpdate(
                tool_call_id=pending["id"], title=call.title, kind=call.kind, status="pending",
                content=call.content, locations=call.locations, raw_input=call.raw_input))
        action = "cancel" if turn.cancelled else mapping.decision(response, options)
        try:
            if action == "upgrade":
                changed = await self.change_mode(sid, pending["upgrade"], revision)
                turn.load(changed)
                if changed["status"] != "awaiting_approval" or (mapping.waiting(changed) or {}).get("id") != pending["id"]:
                    return True
                revision, action = changed["revision"], "approve"
            turn.load(await self.rpc("approval/respond", {"threadId": sid, "revision": revision, "decision": action}))
        except (RemoteError, RuntimeError) as exc:
            if not conflict(exc) and not (isinstance(exc, RuntimeError) and "changed" in str(exc).lower()):
                raise
            # The session changed after the editor was shown the proposal: show the current one instead.
            turn.asked = None
            turn.load(await self.rpc("thread/read", {"threadId": sid}))
        return True

    async def stop(self, sid, turn):
        """Interrupt the running task at the current revision and wait briefly until it is idle."""
        for _ in range(40):
            thread = await self.rpc("thread/read", {"threadId": sid})
            if thread["status"] in mapping.FINISHED and not mapping.waiting(thread):
                break
            try:
                await self.rpc("turn/interrupt", {"threadId": sid, "revision": thread["revision"]})
            except RemoteError as exc:
                if not conflict(exc) and "Nothing" not in exc.message:
                    break
            await asyncio.sleep(POLL)
        return PromptResponse(stop_reason="cancelled")

    async def answer(self, sid, turn):
        """Send the final answer unless it already streamed, plus any note the editor needs."""
        thread = await self.rpc("thread/read", {"threadId": sid})
        turn.load(thread)
        await self.show_tools(sid, turn)
        await self.extras(sid, turn)
        final = mapping.final_answer(thread)
        streamed = list(turn.messages.items())
        if final:
            if streamed and streamed[-1][1].strip() == final.strip():
                pass
            elif streamed and final.startswith(streamed[-1][1]):
                await self.say(sid, final[len(streamed[-1][1]):], streamed[-1][0])
            else:
                await self.say(sid, final, f"answer-{turn.cursor}")
        note = mapping.closing_note(thread)
        if note:
            await self.say(sid, ("\n\n" if final else "") + note, f"note-{turn.cursor}")


def run(connect, *, local=True, timezone="UTC", upload=None):
    """Serve ACP on stdin/stdout until the editor closes the connection. Logs go to stderr only.

    ``connect`` is an async factory for an initialized ``ProtocolClient`` to the Novex service; ``upload`` the
    HTTP JSON client for oversized turns."""
    import logging
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    asyncio.run(run_agent(NovexAgent(connect, local=local, timezone=timezone, upload=upload)))
