"""How Novex protocol threads become Agent Client Protocol messages, and the safety rules of editor approvals."""
import asyncio
import json
import subprocess
import sys

from acp.schema import (AllowedOutcome, DeniedOutcome, EmbeddedResourceContentBlock, RequestPermissionResponse,
                        ResourceContentBlock, TextContentBlock, TextResourceContents)

from voice_agent.presentation.acp import mapping
from voice_agent.presentation.acp.agent import NovexAgent, Turn
from voice_agent.presentation.protocol import projection
from voice_agent.presentation.protocol.client import CONFLICT, RemoteError


def view(state):
    """A session snapshot as the protocol shows it (a Thread)."""
    return projection.thread({"id": "s", "status": "done", "revision": 1, "sequence": 1, **state}).model_dump(mode="json")


class Client:
    """A protocol client that answers from a function of (method, params)."""

    def __init__(self, answer):
        self.answer, self.closed, self.sent = answer, False, []

    async def request(self, method, params=None, timeout=120):
        self.sent.append((method, params))
        return self.answer(method, params)


def agent_with(answer):
    client = Client(answer)

    async def connect():
        return client
    return NovexAgent(connect), client


def test_tool_kinds_titles_and_diffs(tmp_path):
    assert [mapping.tool_kind(n) for n in ("repo__read", "repo__edit", "repo__verify", "repo__search",
                                           "delegate_research", "github__create_issue")] == \
        ["read", "edit", "execute", "search", "think", "other"]
    assert mapping.title("repo__verify", {"check": "test"}) == "Verify in Docker: test"
    (tmp_path / "old.txt").write_text("before\n")
    write = mapping.diff(str(tmp_path), "repo__write", {"path": "old.txt", "text": "after\n"})
    assert write.old_text == "before\n" and write.new_text == "after\n"
    assert mapping.diff(str(tmp_path), "repo__write", {"path": "new.txt", "text": "x"}).old_text is None
    assert mapping.diff(None, "repo__edit", {"path": "a", "old_text": "1", "new_text": "2"}) is None, \
        "no local paths for a remote service"
    status, text = mapping.outcome(json.dumps({"declined": True, "error": "declined"}))
    assert status == "failed" and text.startswith("Skipped")
    assert mapping.outcome(json.dumps({"passed": False, "output": "1 failed"}))[0] == "failed"
    assert mapping.outcome(json.dumps({"x": "y" * 5000}))[1].endswith("characters)")


def test_permission_answers_never_approve_by_accident():
    plain = mapping.permission_options({"id": "c"})
    assert [o.option_id for o in plain] == ["approve", "skip", "cancel"]
    upgrade = mapping.permission_options({"id": "c", "upgrade": "accept-edits"})
    assert upgrade[1].kind == "allow_always" and "accept-edits" in upgrade[1].name
    chosen = lambda option: RequestPermissionResponse(outcome=AllowedOutcome(outcome="selected", option_id=option))
    assert mapping.decision(chosen("approve"), plain) == "approve"
    assert mapping.decision(chosen("upgrade"), plain) == "skip", "an option that was not offered declines"
    assert mapping.decision(chosen("made-up"), upgrade) == "skip"
    assert mapping.decision(RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled")), upgrade) == "skip"


def test_prompts_stop_reasons_and_replay():
    blocks = [TextContentBlock(type="text", text="explain"),
              ResourceContentBlock(type="resource_link", name="a", uri="file:///C:/work/a.py"),
              EmbeddedResourceContentBlock(type="resource", resource=TextResourceContents(uri="file:///srv/b.py",
                                                                                         text="code"))]
    assert mapping.prompt_text(blocks) == "explain @C:/work/a.py\n\nFile /srv/b.py:\n```\ncode\n```"
    from acp.schema import ImageContentBlock
    picture = ImageContentBlock(type="image", data="aGk=", mime_type="image/png")
    assert mapping.prompt_images([picture, *blocks]) == [{"media_type": "image/png", "data": "aGk="}]
    assert mapping.stop_reason({"status": "cancelled"}) == "cancelled"
    assert mapping.stop_reason(view({"budget_paused": True})) == "max_turn_requests"
    assert mapping.stop_reason({"status": "failed"}) == "end_turn" and mapping.closing_note({"status": "failed",
                                                                                              "message": "boom"})
    history = [{"role": "user", "content": "hi"},
               {"role": "assistant", "content": "", "tool_calls": [
                   {"id": "c1", "function": {"name": "repo__read", "arguments": '{"path": "a"}'}}]},
               {"role": "tool", "tool_call_id": "c1", "content": '{"text": "x"}'},
               {"role": "assistant", "content": "done"}]
    kinds = [u.session_update for u in mapping.replay(view({"history": history})["items"])]
    assert kinds == ["user_message_chunk", "tool_call", "tool_call_update", "agent_message_chunk"]


class Connection:
    def __init__(self, option):
        self.option, self.updates = option, []

    async def session_update(self, session_id, update, **kwargs):
        self.updates.append(update)

    async def request_permission(self, session_id, tool_call, options, **kwargs):
        return RequestPermissionResponse(outcome=AllowedOutcome(outcome="selected", option_id=self.option))


def test_an_approval_for_a_changed_session_is_not_sent_again_but_shown_anew():
    current = view({"revision": 8, "status": "awaiting_approval", "pending": {"id": "c2", "tool": "repo__read"}})

    def answer(method, params):
        if method == "approval/respond":
            raise RemoteError(CONFLICT, "Session changed. Review the current revision.")
        return current

    agent, client = agent_with(answer)
    agent.conn = Connection("approve")
    turn = Turn(view({"revision": 7, "status": "awaiting_approval", "pending": {"id": "c1", "tool": "repo__read"}}))
    assert asyncio.run(agent.ask("s", turn)) is True
    sent = [params for method, params in client.sent if method == "approval/respond"]
    assert [p["revision"] for p in sent] == [7], "only the revision the editor saw"
    assert turn.asked is None and mapping.waiting(turn.thread())["id"] == "c2", \
        "the newer proposal will be asked about separately"


def test_streamed_answer_is_not_repeated_and_the_remainder_is_completed():
    final = view({"history": [{"role": "user", "content": "go"}, {"role": "assistant", "content": "Renamed the title."}]})
    agent, _ = agent_with(lambda method, params: final)
    agent.conn = Connection("approve")
    turn = Turn(final)
    turn.messages = {"call": "Renamed the"}
    asyncio.run(agent.answer("s", turn))
    assert [u.content.text for u in agent.conn.updates] == [" title."]
    turn.messages = {"call": "Renamed the title."}
    agent.conn.updates.clear()
    asyncio.run(agent.answer("s", turn))
    assert agent.conn.updates == []


def test_tool_calls_of_earlier_prompts_are_not_shown_again():
    history = [{"role": "user", "content": "hi"},
               {"role": "assistant", "content": "", "tool_calls": [
                   {"id": "old", "function": {"name": "repo__read", "arguments": '{"path": "a"}'}}]},
               {"role": "tool", "tool_call_id": "old", "content": '{"text": "x"}'}]
    agent, _ = agent_with(lambda method, params: None)
    agent.conn = Connection("approve")
    turn = Turn(view({"history": history}))
    turn.items["new"] = {"type": "toolCall", "id": "new", "tool": "repo__read", "arguments": {"path": "b"},
                         "status": "completed", "result": '{"text": "y"}'}
    asyncio.run(agent.show_tools("s", turn))
    assert [(u.session_update, u.tool_call_id) for u in agent.conn.updates] == [
        ("tool_call", "new"), ("tool_call_update", "new")], "a fast call that arrives finished is still shown"


def test_stdout_carries_only_protocol_messages(tmp_path):
    import os
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
    process = subprocess.Popen([sys.executable, "-m", "voice_agent.cli", "acp"], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=tmp_path,
                               env={**os.environ, "VOICE_AGENT_URL": "http://127.0.0.1:9",
                                    "VOICE_AGENT_TOKEN": "t" * 32})
    try:
        # An editor keeps the connection open while it waits, so the pipe stays open until the reply arrives.
        process.stdin.write(request + "\n")
        process.stdin.flush()
        first = process.stdout.readline()
        process.stdin.close()
        rest = process.stdout.read()
        process.wait(timeout=60)
    finally:
        process.kill()
    lines = [line for line in [first, *rest.splitlines()] if line.strip()]
    assert lines and all(json.loads(line)["jsonrpc"] == "2.0" for line in lines), lines
    reply = json.loads(lines[0])["result"]
    assert reply["protocolVersion"] == 1 and reply["agentCapabilities"]["loadSession"] is True
    assert reply["agentCapabilities"]["promptCapabilities"]["image"] is True


def test_helpers_become_the_editors_plan_with_what_each_is_doing():
    from voice_agent.presentation.acp import mapping
    assert mapping.plan(view({})) is None
    state = view({"helpers": {
        "old": {"call": "c0", "index": 1, "role": "old", "objective": "ignored", "status": "done"},
        "a": {"call": "c1", "index": 1, "role": "tests", "objective": "Run the  tests", "status": "working",
              "doing": {"tool": "repo__read", "target": "tests/test_app.py"}},
        "b": {"call": "c1", "index": 2, "role": "config", "objective": "Check config", "status": "working",
              "doing": "thinking"},
        "c": {"call": "c1", "index": 3, "role": "docs", "objective": "Read docs", "status": "failed", "error": "timed out"}}})
    update = mapping.plan(state)
    assert update.session_update == "plan"
    assert [(e.content, e.status) for e in update.entries] == [
        ("Helper 1 · tests: Run the tests — Read tests/test_app.py", "in_progress"),
        ("Helper 2 · config: Check config — thinking…", "in_progress"),
        ("Helper 3 · docs: Read docs — failed: timed out", "completed")]


def test_the_context_meter_and_title_follow_the_session():
    from voice_agent.presentation.acp import mapping
    assert mapping.usage(view({"context": {"used": 0.5}})) is None
    meter = mapping.usage(view({"context": {"used": 0.25, "window_tokens": 200000, "source": "characters"},
                                "usage": {"cost": 0.0123456789}}))
    assert (meter.used, meter.size, meter.cost.amount, meter.cost.currency) == (50000, 200000, 0.012346, "USD")
    measured = mapping.usage(view({"context": {"used": 0.9, "window_tokens": 1000, "source": "tokens",
                                               "prompt_tokens": 1200}}))
    assert (measured.used, measured.size, measured.cost) == (1000, 1000, None)
    assert mapping.session_title(view({})) is None
    assert mapping.session_title(view({"name": "Login fix"})).title == "Login fix"


def test_plan_meter_and_title_are_sent_only_when_they_change():
    sent = []
    agent, _ = agent_with(lambda method, params: None)
    agent.conn = type("Conn", (), {"session_update": lambda self, session_id, update: asyncio.sleep(0, sent.append(update))})()
    state = {"name": "Fix", "context": {"used": 0.1, "window_tokens": 1000},
             "helpers": {"a": {"call": "c", "index": 1, "role": "r", "objective": "o", "status": "working"}}}
    turn = Turn(view(state))

    async def run():
        await agent.extras("s", turn)
        await agent.extras("s", turn)
        state["helpers"]["a"]["status"] = "done"
        turn.status({"threadId": "s", **{k: v for k, v in view(state).items() if k != "items"}})
        await agent.extras("s", turn)

    asyncio.run(run())
    assert [u.session_update for u in sent] == ["plan", "usage_update", "session_info_update", "plan"]
    assert sent[-1].entries[0].status == "completed"


def test_the_connection_opens_on_first_use_only():
    opened = []

    async def connect():
        opened.append(1)
        return Client(lambda method, params: {"id": "s"})
    agent = NovexAgent(connect)

    async def run():
        await agent.initialize(1)
        assert opened == [], "initialize answers the editor without the service"
        await asyncio.gather(agent.rpc("thread/read", {}), agent.rpc("thread/read", {}))
    asyncio.run(run())
    assert opened == [1], "concurrent first requests share one connection"
