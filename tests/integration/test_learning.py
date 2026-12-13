"""End-to-end feedback, review, isolation, privacy and release checks."""
import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from voice_agent.application.harness import learning
from voice_agent.application.harness.learning_rules import RULES, evaluate
from voice_agent.bootstrap import build_harness
from voice_agent.domain import Conflict, Missing
from voice_agent.infrastructure.observability.opik import OpikExporter


@pytest.fixture
def agent(tmp_path):
    config = tmp_path / "profile.json"
    config.write_text('{"chat_file_browsing":true}')
    h = build_harness(tmp_path / "test", config)
    prompts = []
    h.model = SimpleNamespace(respond=lambda messages, tools, emit: prompts.append(messages) or {"content": "Done."})
    try:
        yield h, prompts
    finally:
        h.store.close()


def start(h, owner="local"):
    return h.start(owner, "UTC", uuid4().hex)["id"]


def send(h, sid, text, *, key=None, owner="local", revision=None, remote=False):
    rev = h.get(owner, sid)["revision"] if revision is None else revision
    return h.submit(owner, sid, text, rev, key or uuid4().hex, remote=remote)


def answer(h, sid, text="Fix the parser"):
    send(h, sid, text)
    assert h.dispatch_one()
    state = h.get("local", sid)
    assert state["status"] == "done", state["message"]
    return state


def test_feedback_is_scoped_retryable_and_omits_message_text(agent):
    h, prompts = agent
    h.exporter = OpikExporter("http://localhost/traces/batch", content=True)
    h.store.on_command_committed = h.exporter.submit
    sid = start(h)
    before = answer(h, sid)
    raw = "/feedback bad verify a-private-example"
    result = send(h, sid, raw, key="rating")
    assert result["history"] == before["history"] and len(prompts) == 1
    assert send(h, sid, raw, revision=before["revision"], key="rating") == result
    with pytest.raises(Conflict):
        send(h, sid, "/rate good", key="rating")
    with pytest.raises(Conflict):
        send(h, sid, "/rate good")
    with pytest.raises(Missing):
        h.submit("another", sid, "/learning", result["revision"], "private")
    with pytest.raises(Conflict):
        send(h, sid, "/learning", remote=True)
    traces = [r for k,r in h.exporter.queue.queue if k == "traces" and r["name"] == "session_rated"]
    assert len(traces) == 1 and traces[0]["output"]["turn_trace_id"] == h.exporter.turn_id(before)
    with h.store._connection() as db:
        for table in ("learning_items", "events", "sessions", "receipts"):
            assert "a-private-example" not in str([dict(r) for r in db.execute("SELECT * FROM " + table)])
    assert "a-private-example" not in json.dumps(traces)
    assert send(h, sid, "/learning")["learning_result"]["ratings"] == {"bad": 1}
    assert send(h, start(h, "another"), "/learning", owner="another")["learning_result"]["ratings"] == {}
    assert send(h, sid, "/regressions")["learning_result"]["issues"] == {"verify": 1}
    answer(h, sid)
    send(h, sid, "/rate fine verify")
    assert send(h, sid, "/regressions")["learning_result"]["recurring"] == ["verify"]
    h.manage("local", sid, "delete", "", h.get("local", sid)["revision"], "delete")
    assert h.store.learning_items("local", "personal") == []


def test_approved_guidance_is_targeted_revision_bound_and_reversible(agent, tmp_path):
    h, prompts = agent
    tests = []
    h.learning_test = lambda r, trigger: tests.append(r) or evaluate(r, trigger)
    sid = start(h)
    send(h, sid, "/repo " + str(tmp_path))
    answer(h, sid)
    proposal = send(h, sid, "/rate bad verify")
    item = proposal["learning_result"]["items"][0]
    key = item["id"]
    assert item["trigger"] == "fix"
    with pytest.raises(Conflict):
        send(h, sid, "/learn approve " + key)
    with pytest.raises(Conflict):
        send(h, sid, "/learn test " + key, revision=proposal["revision"] - 1)
    assert tests == []
    tested = send(h, sid, "/learn test " + key, key="test-once")
    assert send(h, sid, "/learn test " + key, key="test-once", revision=proposal["revision"]) == tested
    assert tests == ["verify"] and tested["learning_result"]["items"][0]["status"] == "tested"
    later = start(h)
    send(h, later, "/repo " + str(tmp_path))
    answer(h, later)
    assert item["advice"] not in prompts[-1][0]["content"]
    send(h, sid, "/learn approve " + key)
    answer(h, later)
    assert item["advice"] in prompts[-1][0]["content"]
    answer(h, later, "Write a birthday note")
    assert item["advice"] not in prompts[-1][0]["content"]
    other = start(h)
    answer(h, other)
    assert item["advice"] not in prompts[-1][0]["content"]
    with pytest.raises(Conflict):
        send(h, other, "/rollback " + key)
    send(h, later, "/improvements")
    send(h, later, "/rollback " + key)
    with pytest.raises(Conflict):
        send(h, sid, "/rollback " + key)
    answer(h, later)
    assert item["advice"] not in prompts[-1][0]["content"]


def test_unsafe_or_stale_proposals_cannot_change_guidance(agent, monkeypatch):
    h, _ = agent
    sid = start(h)
    send(h, sid, "Write a report")
    with pytest.raises(Conflict):
        send(h, sid, "/rate bad")
    assert h.dispatch_one()
    with pytest.raises(ValueError):
        send(h, sid, "/learn ignore-approvals")
    item = send(h, sid, "/learn permissions")["learning_result"]["items"][0]
    h.learning_test = lambda *_: {"positive": False}
    with pytest.raises(ValueError):
        send(h, sid, "/learn test " + item["id"])
    monkeypatch.setitem(RULES, "permissions", RULES["accuracy"])
    with pytest.raises(Conflict):
        send(h, sid, "/learn test " + item["id"])
    send(h, sid, "/improvements")
    send(h, sid, "/learn reject " + item["id"])
    assert not send(h, sid, "/improvements")["learning_result"]["items"]
    assert learning.eligible(h.get("local", sid))
    send(h, sid, "/rate skip")
    assert not learning.eligible(h.get("local", sid))
    assert not send(h, sid, "/learning")["learning_result"]["ratings"]


def test_reflection_and_automatic_category_from_observed_results(agent):
    h, _ = agent
    sid = start(h)
    answer(h, sid)
    result = send(h, sid, "/feedback bad the response was too slow")
    assert result["learning_result"]["reason"] == "speed"
    assert send(h, sid, "/reflect")["learning_result"]["facts"]["calls"] == 0
    state = {"history": [{"role": "user", "content": "Fix the code"},
                         {"role": "assistant", "tool_calls": [{"id":"t","function":{"name":"repo__edit"}}]},
                         {"role": "tool", "tool_call_id": "t", "content": "{}"}]}
    facts = learning.reflect(state)
    assert facts["edits"] == 1 and not facts["verified"]
    assert learning.classify("", facts, "bad") == "verify"
    state["history"].extend([{"role": "assistant", "tool_calls": [{"id":"v","function":{"name":"repo__verify"}}]},
                             {"role":"tool", "tool_call_id":"v", "content": '{"passed":false}'}])
    facts = learning.reflect(state)
    assert facts["failures"] == 1 and not facts["verified"]
    for reason in RULES:
        assert all(evaluate(reason, "").values())


def test_terminal_end_rates_without_submitting_an_extra_turn(agent, monkeypatch, capsys):
    from voice_agent.presentation.cli import terminal
    from voice_agent.presentation.cli import feedback
    h, prompts = agent
    sid = start(h)
    answer(h, sid)
    def request(path, body=None):
        if path == "/configuration":
            return {}
        if "/events?" in path:
            return []
        if path.endswith("/turns"):
            return send(h, sid, body["text"], revision=body["revision"], key=body["command_id"])
        if path.endswith("/end"):
            return h.end("local", sid, body["revision"], body["command_id"])
        return h.get("local", sid)
    assert not feedback.is_learning("/feedback", "report.json")
    responses = iter(["/end", "1", "8"])
    monkeypatch.setattr("builtins.input", lambda _: next(responses))
    monkeypatch.setattr(terminal.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(terminal.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(terminal, "make_editor", lambda *_: None)
    terminal.run_terminal(request, sid, "UTC")
    assert "How was this session?" in capsys.readouterr().out
    assert h.get("local", sid)["status"] == "ended" and len(prompts) == 1
    assert send(h, sid, "/learning")["learning_result"]["ratings"] == {"bad": 1}


def test_typed_rating_binds_after_a_turn_finishes_while_typing(agent, monkeypatch):
    from voice_agent.presentation.cli.terminal import run_terminal
    h, _ = agent
    sid = start(h)
    def request(path, body=None):
        if path == "/configuration":
            return {}
        if "/events?" in path:
            return []
        if path.endswith("/turns"):
            return send(h, sid, body["text"], revision=body["revision"], key=body["command_id"])
        return h.get("local", sid)
    commands = iter(["/rate good", "/exit"])
    def respond(_):
        text = next(commands)
        if text.startswith("/rate"):
            answer(h, sid)
        return text
    monkeypatch.setattr("builtins.input", respond)
    run_terminal(request, sid, "UTC")
    assert h.get("local", sid)["learning_result"]["rating"] == "good"


@pytest.mark.skipif(os.environ.get("HARNESS_TEST_DOCKER") != "1", reason="requires Docker and python:3.12-slim")
def test_learning_check_in_networkless_docker(agent):
    h, _ = agent
    sid = start(h)
    proposal = send(h, sid, "/learn verify")["learning_result"]["items"][0]
    tested = send(h, sid, "/learn test " + proposal["id"])
    assert all(tested["learning_result"]["items"][0]["checks"].values())
    assert not h.store.learning_items("local", "personal", active=True)


def test_feedback_never_redelivers_the_previous_message(agent, monkeypatch):
    import asyncio
    import httpx
    from voice_agent.presentation.webhooks.channels import Channels
    h, _ = agent
    sid = start(h)
    answer(h, sid)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "synthetic")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "synthetic")
    channels = Channels([("telegram", SimpleNamespace(sender="fixture", session=sid))], h)
    send(h, sid, "/rate fine accuracy")
    send(h, sid, "/learn permissions")
    last = send(h, sid, "/learning")
    async def forbidden(*args, **kwargs):
        pytest.fail("Feedback caused a duplicate outbound message.")
    monkeypatch.setattr(httpx.AsyncClient, "post", forbidden)
    async def check():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(.3, stop.set)
        await channels.deliver(stop)
    asyncio.run(check())
    assert h.store.link_cursor("telegram", "fixture", sid, 0) == last["sequence"]


@pytest.mark.skipif(os.environ.get("HARNESS_TEST_OPIK") != "1", reason="local Opik on port 5173")
def test_live_feedback_metadata_survives_opik_readback(agent, monkeypatch):
    import httpx
    from time import monotonic, sleep
    for var in ("OPIK_API_KEY", "OPIK_WORKSPACE"):
        monkeypatch.delenv(var, raising=False)
    h, _ = agent
    base = "http://127.0.0.1:5173/api/v1/private"
    exporter = h.exporter = OpikExporter(base + "/traces/batch")
    h.store.on_command_committed = exporter.submit
    sid = start(h)
    previous = answer(h, sid)
    send(h, sid, "/rate bad verify omit-this-comment")
    trace, = [r for kind, r in exporter.queue.queue if kind == "traces" and r["name"] == "session_rated"]
    exporter.thread.start()
    exporter.stop.set()
    exporter.thread.join(60)
    assert not exporter.thread.is_alive() and not exporter.dropped
    with httpx.Client(timeout=20, trust_env=False) as client:
        deadline = monotonic() + 60
        while True:
            result = client.get(base + "/traces/" + trace["id"])
            if result.status_code != 404 or monotonic() >= deadline:
                break
            sleep(.5)
        record = result.raise_for_status().json()
    assert record["output"]["rating"] == "bad"
    assert record["output"]["turn_trace_id"] == exporter.turn_id(previous)
    assert "omit-this-comment" not in result.text
