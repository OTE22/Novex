"""Run Novex as an Agent Client Protocol agent over stdio, as one more client of the shared service.

Every request goes through the same HTTP API as the terminal: approvals are sent at the revision the editor was
shown, turns carry command IDs, and the session stays visible in the terminal and web workspace."""
import asyncio
import sys
from importlib.metadata import PackageNotFoundError, version
from uuid import uuid4

from acp import PROTOCOL_VERSION, Agent, RequestError, run_agent
from acp.schema import (AgentCapabilities, AgentMessageChunk, AgentThoughtChunk, AvailableCommandsUpdate,
                        CurrentModeUpdate, Implementation, InitializeResponse, LoadSessionResponse,
                        NewSessionResponse, PromptCapabilities, PromptResponse, SetSessionModeResponse,
                        TextContentBlock, ToolCallProgress)

from voice_agent.domain.entities.conversation_turn import MAX_TURN_CHARACTERS

from . import mapping

POLL = 0.25
TEXT_LIMIT = MAX_TURN_CHARACTERS
# Linked files read from the editor are inlined only while they fit comfortably inside one message.
BUFFER_FILES, BUFFER_CHARACTERS = 5, 20000


def release():
    try:
        return version("voice-agent")
    except PackageNotFoundError:
        return "dev"


def conflict(exc):
    return str(exc).startswith("HTTP 409:")


class Turn:
    """What has already been shown to the editor for one prompt, so nothing is sent twice."""

    def __init__(self, cursor):
        self.cursor = cursor
        self.announced, self.running, self.finished, self.asked = set(), set(), set(), None
        self.thinking, self.output = {}, {}
        self.plan = None
        self.messages = {}
        self.cancelled = False


class NovexAgent(Agent):
    """Answers ACP requests from an editor by driving Novex sessions through the service API.

    ``request(path, body=None)`` is the synchronous JSON client of the service; ``local`` says whether the service
    runs on this computer, which allows sharing the editor's folder and reading files for diffs."""

    def __init__(self, request, *, local=True, timezone="UTC"):
        self.request, self.local, self.timezone = request, local, timezone
        self.conn = None
        self.roots, self.turns, self.mcp_notice = {}, {}, set()
        self.reads_files = False
        self.shown = {}

    def on_connect(self, conn):
        self.conn = conn

    async def call(self, path, body=None, **kwargs):
        try:
            return await asyncio.to_thread(self.request, path, body, **kwargs)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc

    async def send(self, sid, update):
        await self.conn.session_update(session_id=sid, update=update)

    async def say(self, sid, text, message_id=None):
        await self.send(sid, AgentMessageChunk(session_update="agent_message_chunk", message_id=message_id,
                                               content=TextContentBlock(type="text", text=text)))

    @staticmethod
    def path(sid):
        from urllib.parse import quote
        return "/sessions/" + quote(sid, safe="")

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
        state = await self.call("/sessions", {"timezone": self.timezone, "command_id": uuid4().hex})
        sid = state["id"]
        if self.local and cwd:
            from voice_agent.presentation.cli.terminal import share_launch_folder
            state = await asyncio.to_thread(share_launch_folder, self.request, state, cwd)
        self.remember(state)
        if mcp_servers:
            self.mcp_notice.add(sid)
        # The command menu follows the session/new response, so the editor already knows the session.
        self.background(self.advertise(sid, delay=0.1))
        return NewSessionResponse(session_id=sid, modes=mapping.modes(state))

    async def load_session(self, cwd, session_id, mcp_servers=None, **kwargs):
        try:
            state = await self.call(self.path(session_id))
        except RuntimeError as exc:
            raise RequestError.invalid_params({"sessionId": str(exc)}) from None
        self.remember(state)
        for update in mapping.replay(state.get("history", []), self.roots.get(session_id)):
            await self.send(session_id, update)
        await self.advertise(session_id)
        return LoadSessionResponse(modes=mapping.modes(state))

    def remember(self, state):
        shared = state.get("shared_path") or {}
        root = shared.get("path") if self.local and shared.get("kind") == "folder" else None
        self.roots[state["id"]] = root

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
        """Switch the permission mode at the latest revision; a running tool finishes first."""
        for _ in range(240):
            state = await self.call(self.path(sid))
            if state["status"] == "executing":
                await asyncio.sleep(POLL)
                continue
            try:
                return await self.call(self.path(sid) + "/manage", {
                    "command_id": uuid4().hex, "revision": revision if revision is not None else state["revision"],
                    "action": "mode", "value": mode})
            except RuntimeError as exc:
                if not conflict(exc) or revision is not None:
                    raise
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

    async def extras(self, sid, turn, state):
        """Keep the editor's plan (helpers), context meter and chat title in step with the session."""
        shown = self.shown.setdefault(sid, {})
        helpers = mapping.plan(state)
        if helpers is not None:
            entries = [(entry.content, entry.status) for entry in helpers.entries]
            if entries != turn.plan:
                turn.plan = entries
                await self.send(sid, helpers)
        for key, update in (("usage", mapping.usage(state)), ("title", mapping.session_title(state))):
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
        from voice_agent.presentation.cli.terminal import submit_chat_text
        path = self.path(session_id)
        before = await self.call(path)
        turn = self.turns[session_id] = Turn(before["sequence"])
        try:
            body = {"command_id": uuid4().hex, "text": text, **({"images": images} if images else {})}
            try:
                state = await asyncio.to_thread(submit_chat_text, self.request, path, body)
            except RuntimeError as exc:
                if images and str(exc).startswith(("HTTP 400:", "HTTP 422:")):
                    raise RequestError.invalid_params({"prompt": str(exc).split(": ", 1)[-1]}) from None
                raise
            return await self.follow(session_id, turn, state)
        finally:
            self.turns.pop(session_id, None)

    async def follow(self, sid, turn, state):
        """Stream the turn's progress, tool calls and approvals until it finishes."""
        path, mode = self.path(sid), mapping.mode_of(state)
        while True:
            if turn.cancelled:
                return await self.stop(sid, turn)
            for event in await self.call(path + f"/events?after={turn.cursor}"):
                turn.cursor = event["sequence"]
                state = event["state"]
                await self.show_tools(sid, turn, state)
                await self.extras(sid, turn, state)
            if mapping.mode_of(state) != mode:
                mode = mapping.mode_of(state)
                await self.send(sid, CurrentModeUpdate(session_update="current_mode_update", current_mode_id=mode))
            if state["status"] in mapping.BUSY:
                await self.stream(sid, turn)
            elif state["status"] == "awaiting_approval":
                state = await self.ask(sid, turn, state) or state
                continue
            elif state["status"] in mapping.FINISHED and not state.get("pending"):
                await self.stream(sid, turn)
                await self.answer(sid, turn, state)
                return PromptResponse(stop_reason=mapping.stop_reason(state))
            await asyncio.sleep(POLL)

    async def show_tools(self, sid, turn, state):
        root, done = self.roots.get(sid), mapping.results(state.get("history", []))
        pending = state.get("pending")
        if pending and pending.get("id") not in turn.announced:
            turn.announced.add(pending["id"])
            await self.send(sid, mapping.start(root, pending))
        if pending and state["status"] == "executing" and pending["id"] not in turn.running:
            turn.running.add(pending["id"])
            await self.send(sid, ToolCallProgress(session_update="tool_call_update", tool_call_id=pending["id"],
                                                  status="in_progress"))
        for call_id in turn.announced - turn.finished:
            if call_id in done:
                turn.finished.add(call_id)
                await self.send(sid, mapping.finish(call_id, done[call_id]))

    async def stream(self, sid, turn):
        """Send the new part of the thinking and answer text of the model call in flight."""
        live = await self.call(self.path(sid) + "/progress")
        if not live.get("version"):
            return
        call = f"{live.get('started_at')}-{live.get('step')}"
        for key, kind, sent in (("thinking", AgentThoughtChunk, turn.thinking), ("output", AgentMessageChunk,
                                                                                  turn.output)):
            total, tail = live.get(key + "_chars", 0), live.get(key) or ""
            new = total - sent.get(call, 0)
            if new <= 0 or not tail:
                continue
            piece = tail[-new:] if new <= len(tail) else tail
            sent[call] = total
            if key == "output":
                turn.messages[call] = turn.messages.get(call, "") + piece
            session_update = "agent_thought_chunk" if kind is AgentThoughtChunk else "agent_message_chunk"
            await self.send(sid, kind(session_update=session_update, message_id=call,
                                      content=TextContentBlock(type="text", text=piece)))

    async def ask(self, sid, turn, state):
        """Ask the editor about the pending proposal once per revision and send the decision bound to it."""
        pending = state["pending"]
        if turn.asked == (pending["id"], state["revision"]):
            await asyncio.sleep(POLL)
            return None
        turn.asked = (pending["id"], state["revision"])
        await self.show_tools(sid, turn, state)
        options = mapping.permission_options(pending)
        call = mapping.start(self.roots.get(sid), pending)
        from acp.schema import ToolCallUpdate
        response = await self.conn.request_permission(
            session_id=sid, options=options, tool_call=ToolCallUpdate(
                tool_call_id=pending["id"], title=call.title, kind=call.kind, status="pending",
                content=call.content, locations=call.locations, raw_input=call.raw_input))
        action = "cancel" if turn.cancelled else mapping.decision(response, options)
        revision = state["revision"]
        try:
            if action == "upgrade":
                changed = await self.change_mode(sid, pending["upgrade"], revision)
                if changed["status"] != "awaiting_approval" or (changed.get("pending") or {}).get("id") != pending["id"]:
                    return changed
                revision, action = changed["revision"], "approve"
            return await self.call(self.path(sid) + "/decisions", {"command_id": uuid4().hex, "revision": revision,
                                                                   "action": action})
        except RuntimeError as exc:
            if not conflict(exc):
                raise
            # The session changed after the editor was shown the proposal: show the current one instead.
            turn.asked = None
            return await self.call(self.path(sid))

    async def stop(self, sid, turn):
        """Cancel the running task at the current revision and wait briefly until it is idle."""
        path = self.path(sid)
        for _ in range(40):
            state = await self.call(path)
            if state["status"] in mapping.FINISHED and not state.get("pending"):
                break
            try:
                await self.call(path + "/decisions", {"command_id": uuid4().hex, "revision": state["revision"],
                                                      "action": "cancel"})
            except RuntimeError as exc:
                if not conflict(exc) and "Nothing" not in str(exc):
                    break
            await asyncio.sleep(POLL)
        return PromptResponse(stop_reason="cancelled")

    async def answer(self, sid, turn, state):
        """Send the final answer unless it already streamed, plus any note the editor needs."""
        history = state.get("history", [])
        last_user = max((i for i, m in enumerate(history) if m.get("role") == "user"), default=-1)
        final = next((mapping.message_text(m) for m in reversed(history[last_user + 1:])
                      if m.get("role") == "assistant" and mapping.message_text(m)), "")
        if not final:
            # Commands the service runs itself (/learn, /repo...) report in the session message, not the chat.
            final = ((state.get("learning_result") or {}).get("summary")
                     or (state.get("message") if state.get("status") == "done" else "") or "")
        streamed = list(turn.messages.items())
        if final:
            if streamed and streamed[-1][1].strip() == final.strip():
                pass
            elif streamed and final.startswith(streamed[-1][1]):
                await self.say(sid, final[len(streamed[-1][1]):], streamed[-1][0])
            else:
                await self.say(sid, final, f"answer-{turn.cursor}")
        note = mapping.closing_note(state)
        if note:
            await self.say(sid, ("\n\n" if final else "") + note, f"note-{turn.cursor}")


def run(request, *, local=True, timezone="UTC"):
    """Serve ACP on stdin/stdout until the editor closes the connection. Logs go to stderr only."""
    import logging
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    asyncio.run(run_agent(NovexAgent(request, local=local, timezone=timezone)))
