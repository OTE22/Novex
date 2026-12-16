"""An editor drives a real `novex acp` process over stdio, as Zed or JetBrains would, against a test service."""
import asyncio
import json
import os
import sys
from uuid import uuid4

from acp import spawn_agent_process
from acp.schema import AllowedOutcome, DeniedOutcome, RequestPermissionResponse, TextContentBlock

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app

TOKEN = "t" * 32


def call(name, arguments):
    return {"tool_calls": [{"id": uuid4().hex, "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)}}]}


EDIT = call("repo__edit", {"path": "app.js", "old_text": "'Old'", "new_text": "'New'"})


class Scripted:
    """Replies in order; the last reply repeats."""

    def __init__(self, *replies):
        self.replies = list(replies)

    def respond(self, messages, tools, on_text=None):
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


class Editor:
    """Records what the editor would display and answers permission requests with a chosen option."""

    def __init__(self, choice="approve", cancel=False):
        self.updates, self.asked, self.choice, self.cancel, self.conn = [], [], choice, cancel, None

    def on_connect(self, conn):
        self.conn = conn

    async def session_update(self, session_id, update, **kwargs):
        self.updates.append(update)

    async def request_permission(self, session_id, tool_call, options, **kwargs):
        self.asked.append((tool_call, options))
        if self.cancel:
            await self.conn.cancel(session_id=session_id)
            return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))
        return RequestPermissionResponse(outcome=AllowedOutcome(outcome="selected", option_id=self.choice))

    def kinds(self):
        return [u.session_update for u in self.updates]

    def said(self):
        return "".join(u.content.text for u in self.updates if u.session_update == "agent_message_chunk")


def project(tmp_path, model):
    tmp_path.mkdir(parents=True, exist_ok=True)
    config = tmp_path / "profile.json"
    config.write_text('{"chat_file_browsing":true,"chat_file_editing":true}')
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "app.js").write_text("const title = 'Old';\n")
    harness = build_harness(tmp_path / "data", config)
    harness.model = model
    return harness, folder


def drive(harness, folder, editor, script, capabilities=None):
    """Run `novex acp` against the service and hand the connection to an async script."""
    async def main(base):
        env = {**os.environ, "VOICE_AGENT_URL": base, "VOICE_AGENT_TOKEN": TOKEN, "NO_PROXY": "127.0.0.1"}
        async with spawn_agent_process(lambda agent: editor, sys.executable, "-m", "voice_agent.cli", "acp",
                                       env=env, cwd=str(folder)) as (conn, process):
            editor.conn = conn
            init = await conn.initialize(protocol_version=1, client_capabilities=capabilities)
            assert init.agent_capabilities.load_session and init.agent_info.name == "novex"
            session = await asyncio.wait_for(conn.new_session(cwd=str(folder), mcp_servers=[]), 30)
            return await asyncio.wait_for(script(conn, session), 60)

    # The same WebSocket message limit as `novex serve`, so a turn too large for one message is noticed.
    with serve(create_app(harness, {"local": TOKEN}), ws_max_size=65536) as base:
        return asyncio.run(main(base))


def ask(conn, session, text):
    return conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(type="text", text=text)])


def test_the_editor_reviews_a_diff_approves_it_and_gets_the_answer(tmp_path):
    harness, folder = project(tmp_path, Scripted(EDIT, {"content": "Renamed the title."}))
    editor = Editor("approve")

    async def script(conn, session):
        assert session.modes.current_mode_id == "manual"
        assert [m.id for m in session.modes.available_modes] == ["manual", "accept-edits", "plan", "auto"]
        return await ask(conn, session, "rename the title")

    result = drive(harness, folder, editor, script)
    assert result.stop_reason == "end_turn"
    assert (folder / "app.js").read_text() == "const title = 'New';\n"
    tool, options = editor.asked[0]
    assert [o.kind for o in options] == ["allow_once", "allow_always", "reject_once", "reject_once"]
    assert options[1].name == "Allow and switch to accept-edits mode", "'always' only as an existing mode upgrade"
    diff = tool.content[0]
    assert diff.type == "diff" and diff.old_text == "'Old'" and diff.new_text == "'New'"
    assert diff.path == str((folder / "app.js").resolve()) and tool.kind == "edit"
    updates = {u.session_update for u in editor.updates}
    assert {"available_commands_update", "tool_call", "tool_call_update"} <= updates
    finished = [u for u in editor.updates if u.session_update == "tool_call_update" and u.status == "completed"]
    assert finished and finished[-1].tool_call_id == tool.tool_call_id
    assert editor.said().strip() == "Renamed the title."
    sessions = harness.sessions("local")
    assert len(sessions) == 1 and sessions[0]["shared_path"]["path"] == str(folder), "same session as other clients"


def test_skip_leaves_the_file_and_cancel_stops_the_task(tmp_path):
    harness, folder = project(tmp_path, Scripted(EDIT, {"content": "Left it unchanged."}))
    editor = Editor("skip")
    result = drive(harness, folder, editor, lambda conn, session: ask(conn, session, "rename"))
    assert result.stop_reason == "end_turn" and "Left it unchanged." in editor.said()
    assert (folder / "app.js").read_text() == "const title = 'Old';\n"
    assert any(u.session_update == "tool_call_update" and u.status == "failed" for u in editor.updates)

    harness, folder = project(tmp_path / "cancel", Scripted(EDIT, {"content": "unused"}))
    editor = Editor(cancel=True)
    result = drive(harness, folder, editor, lambda conn, session: ask(conn, session, "rename"))
    assert result.stop_reason == "cancelled"
    assert (folder / "app.js").read_text() == "const title = 'Old';\n"
    assert harness.sessions("local")[0]["status"] == "cancelled"


def test_accept_edits_mode_runs_without_asking_and_a_session_reloads(tmp_path):
    harness, folder = project(tmp_path, Scripted(EDIT, {"content": "Done."}))
    editor = Editor()

    async def script(conn, session):
        await conn.set_session_mode(session_id=session.session_id, mode_id="accept-edits")
        result = await ask(conn, session, "rename")
        editor.updates.clear()
        loaded = await conn.load_session(cwd=str(folder), session_id=session.session_id, mcp_servers=[])
        return result, loaded

    result, loaded = drive(harness, folder, editor, script)
    assert result.stop_reason == "end_turn" and editor.asked == []
    assert (folder / "app.js").read_text() == "const title = 'New';\n"
    assert loaded.modes.current_mode_id == "accept-edits"
    replay = editor.kinds()
    assert replay[:1] == ["user_message_chunk"] and "tool_call" in replay and "agent_message_chunk" in replay
    texts = [u.content.text for u in editor.updates if u.session_update in {"user_message_chunk", "agent_message_chunk"}]
    assert "rename" in texts and "Done." in texts


class Streaming:
    """Streams thinking and answer text through the live progress channel, slower than the editor polls."""

    def respond(self, messages, tools, on_text=None, on_progress=None):
        from time import sleep
        on_progress({"thinking": "Reading the request. "})
        for piece in ("Renamed ", "the ", "title."):
            sleep(0.6)
            on_progress({"output": piece})
        sleep(0.6)
        return {"content": "Renamed the title."}


def test_thinking_and_answer_stream_live_without_repeating_the_answer(tmp_path):
    harness, folder = project(tmp_path, Streaming())
    editor = Editor()
    result = drive(harness, folder, editor, lambda conn, session: ask(conn, session, "rename"))
    assert result.stop_reason == "end_turn"
    chunks = [u for u in editor.updates if u.session_update == "agent_message_chunk"]
    assert len(chunks) >= 2, "the answer arrived in pieces while it was written"
    assert editor.said() == "Renamed the title.", "streamed once, never repeated at the end"
    assert any(u.session_update == "agent_thought_chunk" for u in editor.updates)


class Looking:
    """Records whether the model was shown a picture."""

    def __init__(self):
        self.images = []

    def respond(self, messages, tools, on_text=None):
        self.images.append(sum(1 for m in messages if isinstance(m.get("content"), list)
                               for p in m["content"] if p.get("type") == "image_url"))
        return {"content": "The button overlaps the title."}


def test_an_image_and_a_selected_file_from_the_editor_reach_the_model(tmp_path):
    import base64
    from acp.schema import EmbeddedResourceContentBlock, ImageContentBlock, TextResourceContents
    model = Looking()
    harness, folder = project(tmp_path, model)
    editor = Editor()
    # Larger than one WebSocket message may be, so this turn goes through the HTTP turns endpoint.
    picture = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 200_000).decode()

    async def script(conn, session):
        return await conn.prompt(session_id=session.session_id, prompt=[
            TextContentBlock(type="text", text="what is wrong?"),
            ImageContentBlock(type="image", data=picture, mime_type="image/png"),
            EmbeddedResourceContentBlock(type="resource", resource=TextResourceContents(
                uri=(folder / "app.js").as_uri(), text="const title = 'Old';"))])

    result = drive(harness, folder, editor, script)
    assert result.stop_reason == "end_turn" and model.images == [1]
    asked = harness.sessions("local")[0]["history"]
    request = next(m["content"] for m in asked if m["role"] == "user" and "what is wrong?" in m["content"])
    assert "const title = 'Old';" in request and "```" in request
    assert "overlaps" in editor.said()


class Buffers(Editor):
    """An editor that holds an unsaved change and lets the agent read its open files."""

    def __init__(self, buffers):
        super().__init__()
        self.buffers, self.read = buffers, []

    async def read_text_file(self, session_id, path, line=None, limit=None, **kwargs):
        from acp.schema import ReadTextFileResponse
        self.read.append(path)
        return ReadTextFileResponse(content=self.buffers[path])


def test_a_linked_file_is_read_from_the_editor_with_its_unsaved_changes(tmp_path):
    from acp.schema import ClientCapabilities, FileSystemCapabilities, ResourceContentBlock
    model = Looking()
    harness, folder = project(tmp_path, model)
    outside = tmp_path / "elsewhere.js"
    outside.write_text("secret = 1\n")
    app = str((folder / "app.js").resolve())
    editor = Buffers({app: "const title = 'Unsaved';\n", str(outside.resolve()): "secret = 1\n"})

    async def script(conn, session):
        return await conn.prompt(session_id=session.session_id, prompt=[
            TextContentBlock(type="text", text="check the title in"),
            ResourceContentBlock(type="resource_link", uri=(folder / "app.js").as_uri(), name="app.js"),
            ResourceContentBlock(type="resource_link", uri=outside.as_uri(), name="elsewhere.js")])

    capabilities = ClientCapabilities(fs=FileSystemCapabilities(read_text_file=True, write_text_file=False))
    result = drive(harness, folder, editor, script, capabilities)
    assert result.stop_reason == "end_turn"
    # Only the file inside the shared folder is read from the editor; the one outside stays a plain mention.
    assert editor.read == [app]
    history = harness.sessions("local")[0]["history"]
    request = next(m["content"] for m in history if m["role"] == "user" and "check the title" in m["content"])
    assert "const title = 'Unsaved';" in request and "including unsaved changes" in request
    assert "secret = 1" not in request and "elsewhere.js" in request
    assert (folder / "app.js").read_text() == "const title = 'Old';\n"


def test_without_the_file_capability_a_link_stays_a_mention(tmp_path):
    from acp.schema import ResourceContentBlock
    model = Looking()
    harness, folder = project(tmp_path, model)
    editor = Buffers({})

    async def script(conn, session):
        return await conn.prompt(session_id=session.session_id, prompt=[
            TextContentBlock(type="text", text="look at"),
            ResourceContentBlock(type="resource_link", uri=(folder / "app.js").as_uri(), name="app.js")])

    drive(harness, folder, editor, script)
    assert editor.read == []

