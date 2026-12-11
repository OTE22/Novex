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
        "function": {"name": "work__list_events", "arguments": '{"day":"Monday"}'}}]} if tools else {"content": "Done"})
    h.registry = DelegatingRegistry(h.registry, model)
    h.exporter = OpikExporter("http://localhost/traces/batch")
    try:
        sid = h.start("local", "UTC", "s")["id"]
        h.turn("local", sid, '/tool delegate_research {"objectives":["one","two"]}', 0, "turn")
        assert h.dispatch_one() and h.dispatch_one() and len(calls) == 2
        closed = [r for kind, r in h.exporter.queue.queue if kind == "spans" and "end_time" in r]
        parent, = [r for r in closed if r["name"] == "delegate_research"]
        children = [r for r in closed if r["name"] == "work__list_events"]
        assert len({r["id"] for r in children}) == 2
        assert all(r["parent_span_id"] == parent["id"] and r["trace_id"] == parent["trace_id"] for r in children)
    finally:
        h.store.close()
