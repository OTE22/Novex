import json
import subprocess
import sys
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Response

from tests.conftest import serve


def test_evaluation_exports_and_records_delivery(tmp_path):
    traces = []
    attempts = []
    sink = FastAPI()

    @sink.post("/traces")
    def receive(body: dict):
        attempts.append([item["id"] for item in body["traces"]])
        if len(attempts) == 1:
            return Response(status_code=503)
        traces.extend(body["traces"])
        return Response(status_code=204)

    with serve(sink) as base:
        config = tmp_path / "agent.json"
        config.write_text(json.dumps({"opik_endpoint": base + "/traces"}))
        report = tmp_path / "report.json"
        subprocess.run([sys.executable, "-m", "voice_agent.evaluation", "evals/regression/offline.json",
                        "--config", str(config), "--output", str(report)], check=True, timeout=30)
    saved = json.loads(report.read_bytes())
    assert saved["opik_export_complete"] is True
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert len(traces) == len(saved["cases"])
    assert {trace["project_name"] for trace in traces} == {"Novex"}
    assert all(trace["output"]["passed"] for trace in traces)
    for case in json.loads(Path("evals/regression/offline.json").read_bytes()):
        assert case["prompt"] not in json.dumps(traces)
    assert {trace["metadata"]["session"] for trace in traces} == {row["session"] for row in saved["cases"]}


def test_unacknowledged_export_preserves_local_scores(tmp_path):
    sink = FastAPI()

    @sink.post("/traces")
    def unavailable():
        return Response(status_code=503)

    with serve(sink) as base:
        config = tmp_path / "agent.json"
        config.write_text(json.dumps({"opik_endpoint": base + "/traces"}))
        report = tmp_path / "report.json"
        subprocess.run([sys.executable, "-m", "voice_agent.evaluation", "evals/regression/offline.json",
                        "--config", str(config), "--output", str(report)], check=True, timeout=30)
    saved = json.loads(report.read_bytes())
    assert saved["opik_export_complete"] is False
    assert all(row["passed"] for row in saved["cases"])


def test_runtime_commits_and_tool_results_share_one_project(tmp_path):
    from voice_agent.bootstrap import build_harness
    from voice_agent.presentation.api import create_app
    from fastapi.testclient import TestClient

    traces = []
    spans = {}
    sink = FastAPI()

    @sink.post("/traces")
    def receive(body: dict):
        traces.extend(body["traces"])
        return Response(status_code=204)

    @sink.post("/spans")
    def receive_spans(body: dict):
        spans.update((s["id"], s) for s in body["spans"])
        return Response(status_code=204)

    with serve(sink) as url:
        profile = tmp_path / "profile.json"
        profile.write_text(json.dumps({"chat_file_browsing": True, "opik_endpoint": url + "/traces", "opik_project": "Team"}))
        h = build_harness(tmp_path, profile)
        with TestClient(create_app(h, {"local":"x"*32}, worker=False)):
            sid = h.start("local", "UTC", "s")["id"]
            h.share_repository("local", sid, str(profile), 0, "share")
            h.share_repository("local", sid, str(profile), 0, "share")
            h.turn("local", sid, "/tool repo__read {}", 1, "read")
            assert h.dispatch_one() and h.dispatch_one()
    unique = {t["id"]: t for t in traces}
    assert {t["name"] for t in unique.values()} == {"started", "repository_selected", "Novex turn", "tool_requested", "tool_started", "tool_completed"}
    assert len(unique) == 6
    assert {t["project_name"] for t in traces} == {"Team"}
    assert {t["thread_id"] for t in traces} == {sid}
    assert len(spans) == 1
    span, = spans.values()
    assert span["type"] == "tool" and span["project_name"] == "Team" and span["name"] == "repo__read"
    assert UUID(span["id"]).version == UUID(span["trace_id"]).version == 7
    assert unique[span["trace_id"]]["name"] == "Novex turn" and unique[span["trace_id"]]["output"]["status"] == "done"
    assert span["end_time"] >= span["start_time"] and span["output"]["outcome"] == "completed"
    assert span["output"]["characters_read"] > 0 and span["metadata"]["call_id"]
    assert all(s not in json.dumps([traces, spans]) for s in [str(profile), "chat_file_browsing"])
    # Every committed event names the release, tool policy and routing policy that produced it.
    events = [t for t in unique.values() if t["name"] in {"started", "tool_requested", "tool_completed"}]
    assert events and all(t["metadata"]["harness_version"] and len(t["metadata"]["tool_policy"]) == 12
                          and "routing_policy" in t["metadata"] for t in events)
    assert len({t["metadata"]["tool_policy"] for t in events}) == 1


def test_tool_spans_only_start_on_execution_and_close_with_errors(tmp_path, provider):
    from voice_agent.bootstrap import build_harness
    from voice_agent.infrastructure.observability.opik import OpikExporter

    url, writes = provider
    profile = tmp_path / "config.json"
    profile.write_text(json.dumps({"chat_file_browsing": True, "servers": {
        "work": {"url": url, "tools": {"add_note": "confirm"}}}}))
    h = build_harness(tmp_path, profile)
    h.exporter = OpikExporter("http://localhost/traces/batch")
    try:
        sid = h.start("local", "UTC", "s")["id"]
        h.turn("local", sid, '/tool work__add_note {"text":"secret"}', 0, "first")
        h.dispatch_one()
        state = h.get("local", sid)
        assert state["status"] == "awaiting_approval"
        h.decide("local", sid, "cancel", state["revision"], "cancel")
        state = h.share_repository("local", sid, str(tmp_path), state["revision"], "share")
        h.turn("local", sid, '/tool repo__read {"path":"unavailable.txt"}', state["revision"], "second")
        assert h.dispatch_one() and h.dispatch_one()
        records = list(h.exporter.queue.queue)
        spans = [r for kind, r in records if kind == "spans"]
        assert len(spans) == 2 and len({s["id"] for s in spans}) == 1 and writes == []
        assert spans[-1]["name"] == "repo__read" and spans[-1]["output"]["outcome"] == "error"
        assert spans[-1]["error_info"] and "unavailable.txt" not in json.dumps(records)
    finally:
        h.store.close()


def test_delegated_reads_have_distinct_child_spans(tmp_path, provider):
    from unittest.mock import Mock
    from voice_agent.application.harness.subagent_manager import DelegatingRegistry
    from voice_agent.bootstrap import build_harness
    from voice_agent.infrastructure.observability.opik import OpikExporter

    url, calls = provider
    profile = tmp_path / "agent.json"
    profile.write_text(json.dumps({"servers": {"work": {"url": url, "tools": {"list_events": "read"}}}}))
    h = build_harness(tmp_path, profile)
    model = Mock()
    model.respond.side_effect = lambda messages, tools: ({"tool_calls": [{"id": "c", "type": "function",
        "function": {"name": "work__list_events", "arguments": '{"day":"Monday"}'}}]}
        if "work__list_events" in tools else {"content": "Done"})
    h.registry = DelegatingRegistry(h.registry, model)
    h.exporter = OpikExporter("http://localhost/traces/batch")
    try:
        sid = h.start("local", "UTC", "s")["id"]
        h.turn("local", sid, '/tool delegate_research {"objectives":["one","two"]}', 0, "turn")
        assert h.dispatch_one() and h.dispatch_one() and len(calls) == 2
        assert all(row["status"] == "done" for row in h.get("local", sid)["helpers"].values())
        closed = [r for kind, r in h.exporter.queue.queue if kind == "spans" and "end_time" in r]
        parent, = [r for r in closed if r["name"] == "delegate_research"]
        children = [r for r in closed if r["name"] == "work__list_events"]
        assert len({r["id"] for r in children}) == 2
        assert all(r["parent_span_id"] == parent["id"] and r["trace_id"] == parent["trace_id"] for r in children)
        # Each assistant's model requests are traced under the same delegation span.
        models = [r for r in closed if r["type"] == "llm"]
        assert len(models) == 4 and all(r["parent_span_id"] == parent["id"] for r in models)
    finally:
        h.store.close()


class ScriptedModel:
    """Replies in order: an invalid tool call, a valid read, then an answer; each reports token usage."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def respond(self, messages, tools, emit=None):
        self.prompts.append(messages)
        return {**self.replies.pop(0), "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}}


def call(name, arguments):
    return {"tool_calls": [{"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}


def traced_turn(tmp_path, content):
    from voice_agent.bootstrap import build_harness
    from voice_agent.infrastructure.observability.opik import OpikExporter
    (tmp_path / "notes.txt").write_text("project codename: bluebird")
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"chat_file_browsing": True}))
    h = build_harness(tmp_path / "data", profile)
    h.model = ScriptedModel([call("repo__read", {"path": 7, "api_key": "sk-live-123"}),
                             call("repo__read", {"path": "notes.txt"}), {"content": "The codename is bluebird."}])
    h.exporter = OpikExporter("http://localhost/api/v1/private/traces/batch", content=content)
    sid = h.start("local", "UTC", "s")["id"]
    state = h.share_repository("local", sid, str(tmp_path), 0, "share")
    h.turn("local", sid, "What is the codename in notes.txt?", state["revision"], "ask")
    while h.dispatch_one():
        pass
    assert h.get("local", sid)["message"] == "The codename is bluebird."
    records = list(h.exporter.queue.queue)
    spans = {}
    for kind, record in records:
        if kind == "spans":
            spans[record["id"]] = {**spans.get(record["id"], {}), **record}
    h.store.close()
    return records, list(spans.values())


def test_every_model_call_and_every_proposed_tool_call_has_a_span(tmp_path):
    records, spans = traced_turn(tmp_path, content=False)
    models = [s for s in spans if s["type"] == "llm"]
    tools = [s for s in spans if s["type"] == "tool"]
    assert all(s["metadata"]["schema_characters"] > 0 and s["metadata"]["tools_sent"] > 0 for s in models)
    assert all("selected_skills" not in s["metadata"] for s in models)
    assert len(models) == 3 and all(s["usage"] == {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
                                    for s in models)
    assert [s["output"]["tool_calls"] for s in sorted(models, key=lambda s: s["start_time"])] == [["repo__read"], ["repo__read"], []]
    rejected, = [s for s in tools if s["output"]["outcome"] == "rejected"]
    ran, = [s for s in tools if s["output"]["outcome"] == "completed"]
    assert rejected["error_info"]["exception_type"] == "InvalidToolCall" and ran["name"] == "repo__read"
    # Model calls, the rejected call and the tool all belong to the one turn trace.
    turn = {r["id"] for kind, r in records if kind == "traces" and r["name"] == "Novex turn"}
    assert len(turn) == 1 and {s["trace_id"] for s in spans} == turn
    # By default nothing the user or tools said leaves the service.
    payload = json.dumps(records)
    assert "bluebird" not in payload and "codename" not in payload and "sk-live-123" not in payload


def test_content_capture_is_opt_in_bounded_and_redacts_secrets(tmp_path):
    from voice_agent.infrastructure.observability.opik import bounded
    records, spans = traced_turn(tmp_path, content=True)
    models = sorted([s for s in spans if s["type"] == "llm"], key=lambda s: s["start_time"])
    assert "What is the codename in notes.txt?" in json.dumps(models[0]["input"])
    assert models[-1]["output"]["content"] == "The codename is bluebird."
    ran, = [s for s in spans if s["type"] == "tool" and s["output"]["outcome"] == "completed"]
    assert ran["input"]["arguments"] == {"path": "notes.txt"} and "bluebird" in json.dumps(ran["output"]["result"])
    rejected, = [s for s in spans if s["output"].get("outcome") == "rejected"]
    assert rejected["input"]["arguments"]["api_key"] == "[redacted]" and "sk-live-123" not in json.dumps(records)
    assert len(bounded("x" * 10000)) < 4100 and bounded({"Authorization": "Bearer t"}) == {"Authorization": "[redacted]"}


def test_records_are_held_through_an_opik_outage_and_delivered(tmp_path):
    import time
    from voice_agent.infrastructure.observability.opik import OpikExporter
    received, calls = [], []
    sink = FastAPI()

    @sink.post("/api/v1/private/traces/batch")
    def traces(body: dict):
        calls.append(len(body["traces"]))
        if len(calls) <= 2:
            return Response(status_code=503)
        received.extend(body["traces"])
        return Response(status_code=204)

    with serve(sink) as base:
        exporter = OpikExporter(base + "/api/v1/private/traces/batch")
        exporter.thread.start()
        state = {"id": "s1", "status": "done", "sequence": 1, "message": "ok"}
        exporter.submit(state, "answered")
        deadline = time.monotonic() + 15
        while not received and time.monotonic() < deadline:
            time.sleep(0.1)
        exporter.stop.set()
        exporter.thread.join(5)
    assert len(calls) == 3 and len(received) == 1 and exporter.dropped == 0


def test_repeated_clock_ticks_preserve_invocations_and_their_parent(monkeypatch):
    from types import SimpleNamespace
    from voice_agent.domain.knowledge.models import KnowledgeEvent
    from voice_agent.infrastructure.observability import opik

    tick = 1_800_000_000_000_000_000
    monkeypatch.setattr(opik, "time_ns", lambda: tick)
    exporter = opik.OpikExporter("http://localhost/traces/batch")
    state = dict(id="s", turn_started_ns=tick, status="executing", sequence=7,
                 pending=dict(id="call", tool="delegate_research", arguments={}, policy="read"))
    parent = exporter.submit(state, "tool_started")
    tool = SimpleNamespace(name="propose_edit", policy="read")
    for kind in ("extracted", "extracted", "indexed", "complete"):
        exporter.knowledge_event(KnowledgeEvent(workspace="w", session="s", job="j", kind=kind), tick)
        exporter.model_call(state, tick, reply={"content": "ok"})
        exporter.rejected_tool(state, "read", {}, "refused")
        exporter.observe_child(parent, 0, tool, {}, lambda *_: {"ok": True})
        exporter.observe_child_model(parent, 0, lambda *_: {"content": "ok"}, [], {})
    exporter.finish_tool(parent, {}, "done")
    spans = [r for resource, r in exporter.queue.queue if resource == "spans"]
    closed = [r for r in spans if "end_time" in r]
    assert len(closed) == len({r["id"] for r in closed}) == 21
    assert {r["trace_id"] for r in spans} == {exporter.turn_id(state)}
    assert {r["id"] for r in spans if "end_time" not in r} == {
        r["id"] for r in closed if r["name"] in {"delegate_research", "propose_edit"}}
    assert {r["parent_span_id"] for r in closed if "child" in r["metadata"]} == {parent["id"]}
    other = exporter.submit({**state, "id": "other"}, "tool_started")
    assert other["id"] != parent["id"]


def test_direct_team_trace_stays_open_until_the_last_decision(tmp_path):
    from voice_agent.infrastructure.observability.opik import OpikExporter
    from tests.integration.test_delegation import AREAS, CHANGES, Proposer, editing_session, run_until_approval
    h, sid, _ = editing_session(tmp_path, Proposer(AREAS, CHANGES))
    h.exporter = OpikExporter("http://localhost/api/v1/private/traces/batch")
    h.store.on_command_committed = h.exporter.submit
    try:
        h.turn("local", sid, "/tool delegate_research " + json.dumps({"objectives": AREAS}), 1, "direct")
        state = run_until_approval(h, sid)
        records = h.exporter.queue.queue
        assert not any(r["name"] == "Novex turn" and "end_time" in r for _, r in records)
        closed = [r for kind, r in records if kind == "spans" and "end_time" in r]
        parent, = [r for r in closed if r["name"] == "delegate_research"]
        proposals = [r for r in closed if r["name"] in {"propose_edit", "propose_create"}]
        assert len(proposals) == 4 and len({r["id"] for r in proposals}) == 4
        assert all(r["parent_span_id"] == parent["id"] for r in proposals)
        for n in range(3):
            h.decide("local", sid, "skip", state["revision"], f"s{n}")
            state = run_until_approval(h, sid)
        root, = [r for kind, r in records if r["name"] == "Novex turn" and "end_time" in r]
        assert root["id"] == parent["trace_id"] and root["output"]["status"] == "done"
        assert not any(r["name"] in {"repo__write", "repo__edit"} for _, r in records)
    finally:
        h.store.close()


def test_local_opik_persists_a_complete_team_trace(tmp_path, monkeypatch):
    """Opt in with HARNESS_TEST_OPIK=1 to write and read back one synthetic Novex turn in local Opik."""
    import os
    from time import monotonic, sleep
    import httpx
    import pytest
    from tests.integration.test_delegation import Proposer, editing_session, run_until_approval
    from voice_agent.infrastructure.observability.opik import OpikExporter

    if os.environ.get("HARNESS_TEST_OPIK") != "1":
        pytest.skip("requires the local Opik API on port 5173 (HARNESS_TEST_OPIK=1)")
    for key in ("OPIK_API_KEY", "OPIK_WORKSPACE", "VOICE_AGENT_DATABASE_URL", "VOICE_AGENT_REDIS_URL"):
        monkeypatch.delenv(key, raising=False)
    api = "http://127.0.0.1:5173/api/v1/private"
    model = Proposer([{"objective": "title", "paths": ["web"]}, "api"],
        {"title": [("repo__read", {"path": "web/app.js"}),
                   ("propose_edit", {"path": "web/app.js", "old_text": "Old", "new_text": "New"})],
         "api": [("repo__read", {"path": "api/server.py"}), ("share_finding", {"text": "Port 80."})]})
    h, sid, _ = editing_session(tmp_path, model)
    exporter = h.exporter = OpikExporter(api + "/traces/batch", content=False)
    h.store.on_command_committed = exporter.submit
    try:
        h.turn("local", sid, "synthetic team trace", 1, "turn")
        state = run_until_approval(h, sid)
        assert state["status"] == "awaiting_approval"
        h.decide("local", sid, "approve", state["revision"], "approve")
        state = run_until_approval(h, sid)
        assert state["status"] == "done"
        root = exporter.turn_id(state)
        spans = {r["id"]: r for resource, r in exporter.queue.queue if resource == "spans" and "end_time" in r}
        assert {"repo__read", "delegate_research", "share_finding", "propose_edit", "repo__edit", "approval/approve"} <= {
            r["name"] for r in spans.values()}
        assert any(r["type"] == "llm" for r in spans.values())
        assert all(r["trace_id"] == root for r in spans.values())
        exporter.thread.start()
        exporter.stop.set()
        exporter.thread.join(60)
        assert not exporter.thread.is_alive() and not exporter.dropped
        pending = {f"traces/{root}": "Novex turn", **{f"spans/{key}": r["name"] for key, r in spans.items()}}
        deadline = monotonic() + 60
        with httpx.Client(timeout=20, trust_env=False) as client:
            while pending and monotonic() < deadline:
                for path, name in list(pending.items()):
                    response = client.get(f"{api}/{path}")
                    if response.status_code == 404:
                        continue
                    response.raise_for_status()
                    record = response.json()
                    assert record["name"] == name and record.get("end_time")
                    if path.startswith("spans/"):
                        assert record["trace_id"] == root
                    del pending[path]
                if pending:
                    sleep(1)
        assert not pending, pending
        print(f"Local Opik verified turn {root} with {len(spans)} spans.")
    finally:
        h.store.close()


def test_sandbox_evaluation_exports_linked_approval_and_execution_spans(tmp_path, monkeypatch):
    from voice_agent.evaluation import main
    from voice_agent.infrastructure.sandbox.server import SandboxJobs, create_worker
    traces, spans = {}, {}
    sink = FastAPI()

    @sink.post("/traces/batch")
    def trace(body: dict):
        traces.update({r["id"]: r for r in body["traces"]})
        return Response(status_code=204)

    @sink.post("/spans/batch")
    def span(body: dict):
        spans.update({r["id"]: r for r in body["spans"]})
        return Response(status_code=204)

    async def run(source, outputs=()):
        return {"exit_code": 0, "output": "55\n"}

    jobs = SandboxJobs(run)
    config, output = tmp_path / "profile.json", tmp_path / "report.json"
    with serve(sink) as base, serve(create_worker(jobs, backend="docker").streamable_http_app()) as url:
        config.write_text(json.dumps({"opik_endpoint": base + "/traces/batch", "opik_content": True,
            "everyday_tools": False, "servers": {"worker": {"url": url + "/mcp", "tools": {"run_python": "confirm"}}}}))
        monkeypatch.setattr(sys, "argv", ["evaluation", "evals/regression/sandbox.json", "--sandbox-check",
                                        "--config", str(config), "--output", str(output), "--require-opik"])
        assert main() == 0
    report = json.loads(output.read_bytes())
    assert report["opik_export_complete"] and report["opik_turns_complete"] and len(jobs.tasks) == 1
    for case in report["cases"]:
        root = case["turn_trace_id"]
        assert traces[root]["end_time"] and traces[root]["output"]["status"] == case["status"]
        evaluation, = [r for r in traces.values() if r["name"] == "evaluation/" + case["case"]]
        assert evaluation["metadata"]["turn_trace_id"] == root
        records = {r["name"]: r for r in spans.values() if r["trace_id"] == root}
        if case["status"] == "done":
            started = records["worker__run_python"]
            assert started["metadata"]["boundary"] == "docker"
            assert started["metadata"]["call_id"] == records["approval/approve"]["metadata"]["call_id"]
        else:
            assert "worker__run_python" not in records
            if case["status"] == "cancelled":
                assert "approval/cancel" in records
    assert "print(sum" not in json.dumps([traces, spans])


def test_required_opik_delivery_fails_the_gate_separately_from_case_scores(tmp_path, monkeypatch):
    from voice_agent.evaluation import main

    sink = FastAPI()

    @sink.post("/traces")
    def reject(body: dict):
        return Response(status_code=403)

    with serve(sink) as url:
        profile, output = tmp_path / "profile.json", tmp_path / "report.json"
        profile.write_text(json.dumps({"opik_endpoint": url + "/traces"}))
        monkeypatch.setattr(sys, "argv", ["evaluation", "evals/regression/offline.json",
                                        "--config", str(profile), "--output", str(output), "--require-opik"])
        assert main() == 1
        report = json.loads(output.read_bytes())
        assert not report["opik_export_complete"] and all(case["passed"] for case in report["cases"])
